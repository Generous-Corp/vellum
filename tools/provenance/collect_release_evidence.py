#!/usr/bin/env python3
"""Collate GitHub API pages into the evidence files the authority verifier reads.

The provenance workflow fetches every GitHub API response with `gh api` and
writes it to disk; this script only reshapes those recorded responses. It never
calls the network, so each collation is reproducible from the recorded pages.

`verify_authority_expansion.py --release-readiness` trusts the files written
here (`--check-runs-json`, `--open-pr-snapshot-json`). JSON is written with
sorted keys and a trailing newline.

Before and after the verifier runs, the open pull requests are listed again and
`open-pr-moves` says whether the snapshot still holds. Only a pull request that
changes an exact route, in the snapshot or now, can make it stale. One that is
new or has another head or base has its paths read again for that, and paths
that cannot be read count as a move.

Each open pull request in the snapshot is marked `landable` or `not_landable`.
Only a landable one (in the merge queue, or carrying a counted APPROVE of its
exact head) can block a release; the verifier ignores the rest unless the
acceptance names them. Counted reviewers are read from each repository's
checkout through scripts/counted_verdicts.py, which has no transport either.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

sys.path.append(str(Path(__file__).resolve().parent))  # -I drops the script dir; append keeps the standard library first
sys.path.append(str(Path(__file__).resolve().parents[2] / "scripts"))
from counted_verdicts import (  # noqa: E402
    ReviewerPolicy, ReviewerPolicyError, counted_approval, load_reviewer_policy,
)
from verify_authority_expansion import (  # noqa: E402
    BOUNDARY_AMENDMENT_PATH, MATRIX_PATH, RETIRED_OPEN_PR_REPOSITORIES, UNROUTED_ROWS_NOTE,
    routed_open_pr_paths,
)

# The verifier accepts exactly these repositories in the open-PR snapshot once
# the temporary delivery repository is retired, so the snapshot and the live
# cursor are collected for this set and nothing else. Sorted order is the
# order the snapshot and cursor list them in.
OPEN_PR_REPOSITORIES = tuple(sorted(RETIRED_OPEN_PR_REPOSITORIES))

REQUIRED_VELLUM_CHECKS = frozenset(
    {
        "clean-release", "forbidden-deps", "gpu-macos-arm64",
        "product-quality", "sterile-consumer",
    }
)
CHECK_RUN_DETAILS_URL = re.compile(
    r"https://github\.com/(Generous-Corp/(?:vellum|pulp))/actions/runs/([0-9]+)/job/[0-9]+"
)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def repository_slug(repository: str) -> str:
    return repository.replace("/", "__")


def merge_check_run_pages(page_sets: Iterable[list[Any]]) -> dict[str, Any]:
    """Flatten `gh api --paginate --slurp` check-run pages into one list."""
    pages = [page for page_set in page_sets for page in page_set]
    return {"check_runs": [row for page in pages for row in page.get("check_runs", [])]}


def parity_run_ids(check_runs: list[dict[str, Any]]) -> list[tuple[str, int, str]]:
    """Select the workflow runs whose metadata and receipts must be fetched.

    Vellum's required release checks are taken whatever their state, so the
    verifier can reject a failed one; Pulp's routing contract is taken only
    when it completed successfully.
    """
    ids = set()
    for row in check_runs:
        match = CHECK_RUN_DETAILS_URL.fullmatch(row.get("details_url", ""))
        if not match:
            continue
        repository = match.group(1)
        name = row.get("name")
        if (
            (
                repository == "Generous-Corp/pulp"
                and name == "vellum-routing-contract"
                and row.get("status") == "completed"
                and row.get("conclusion") == "success"
            )
            or (repository == "Generous-Corp/vellum" and name in REQUIRED_VELLUM_CHECKS)
        ):
            ids.add((repository, int(match.group(2)), name))
    return sorted(ids)


def check_runs_evidence(
    check_runs: list[Any], workflow_runs_dir: Path, attestations_dir: Path
) -> dict[str, Any]:
    runs = [read_json(path) for path in sorted(workflow_runs_dir.glob("*.json"))]
    receipts = [read_json(path) for path in sorted(attestations_dir.rglob("*.json"))]
    return {
        "check_runs": check_runs,
        "workflow_runs": runs,
        "parity_proof_execution_receipts": [
            row for row in receipts
            if row.get("kind") == "vellum-parity-proof-execution"
        ],
        "pulp_router_contract_receipts": [
            row for row in receipts
            if row.get("kind") == "pulp-vellum-routing-contract-execution"
        ],
    }


def open_pull_numbers(pages: list[list[dict[str, Any]]]) -> list[int]:
    numbers = sorted(pull["number"] for page in pages for pull in page)
    if len(numbers) != len(set(numbers)):
        raise SystemExit("open PR API returned duplicate pull request numbers")
    return numbers


def tree_leaves(tree: dict[str, Any]) -> dict[str, tuple[Any, Any, Any]]:
    return {
        row["path"]: (row.get("mode"), row.get("type"), row.get("sha"))
        for row in tree.get("tree", [])
        if isinstance(row, dict) and row.get("type") != "tree"
    }


def changed_paths(merge_base_tree: dict[str, Any], head_tree: dict[str, Any]) -> list[str]:
    """Paths whose blob identity differs between two recursive trees.

    A path counts as changed when it was added, removed, or changed mode,
    type or object id.
    """
    before, after = tree_leaves(merge_base_tree), tree_leaves(head_tree)
    return sorted(
        path for path in set(before) | set(after)
        if before.get(path) != after.get(path)
    )


LANDABLE = "landable"
NOT_LANDABLE = "not_landable"


class LandabilityUnknown(Exception):
    """A read that decides whether a pull request can land is missing or malformed."""


def merge_queue_entry(path: Path, number: int, head: str) -> bool:
    """Whether the recorded GraphQL read puts pull request `number` at `head` in the merge queue.

    REST `auto_merge` reads null for a queued pull request, so membership is
    read only from GraphQL `pullRequest.mergeQueueEntry`."""
    try:
        response = read_json(path)
    except (OSError, ValueError) as error:
        raise LandabilityUnknown(f"merge-queue read is unreadable: {error}") from error
    if not isinstance(response, dict) or response.get("errors"):
        raise LandabilityUnknown("merge-queue read returned errors")
    data = response.get("data")
    repository = data.get("repository") if isinstance(data, dict) else None
    pull = repository.get("pullRequest") if isinstance(repository, dict) else None
    if (
        not isinstance(pull, dict) or pull.get("number") != number
        or pull.get("headRefOid") != head or "mergeQueueEntry" not in pull
    ):
        raise LandabilityUnknown("merge-queue read does not name this pull request at its head")
    entry = pull["mergeQueueEntry"]
    if entry is None:
        return False
    if isinstance(entry, dict):
        return True
    raise LandabilityUnknown("merge-queue entry is malformed")


def issue_comments(path: Path) -> list[dict[str, Any]]:
    """The comments of a `gh api --paginate --slurp` read, every page whole."""
    try:
        pages = read_json(path)
    except (OSError, ValueError) as error:
        raise LandabilityUnknown(f"comment read is unreadable: {error}") from error
    if not isinstance(pages, list) or not all(
        isinstance(page, list) and all(isinstance(row, dict) for row in page) for page in pages
    ):
        raise LandabilityUnknown("comment read is not a list of comment pages")
    return [row for page in pages for row in page]


def landability(
    repository_root: Path, number: int, head: str, policy: ReviewerPolicy | str
) -> tuple[str, str]:
    """`(landable or not_landable, reason)` for an open pull request at `head`.

    A pull request is landable before the tag when it is in its repository's
    merge queue or carries a counted APPROVE naming its exact head
    (counted_verdicts.py, the rule `release-path-review` counts by). Anything
    that cannot be read makes it landable, so the audit fails closed. Nothing
    else is consulted: a HOLD or any other comment cannot make a pull request
    not landable, so no author can withdraw their own pull request from the
    audit by commenting on it."""
    reads = repository_root / "landability"
    try:
        if merge_queue_entry(reads / f"{number}-merge-queue.json", number, head):
            return LANDABLE, "in the merge queue"
    except LandabilityUnknown as error:
        return LANDABLE, f"merge-queue membership unknown: {error}"
    if isinstance(policy, str):
        return LANDABLE, f"approval unknown: {policy}"
    try:
        comments = issue_comments(reads / f"{number}-comments.json")
    except LandabilityUnknown as error:
        return LANDABLE, f"approval unknown: {error}"
    for comment in comments:
        approval = counted_approval(comment, head, policy)
        if approval is not None:
            return LANDABLE, f"counted APPROVE of {head} by {approval.signer}"
    return NOT_LANDABLE, f"not in the merge queue and no counted APPROVE names head {head}"


def reviewer_policies(checkouts: dict[str, Path]) -> dict[str, ReviewerPolicy | str]:
    """Each audited repository's counted reviewers, read from its default-branch
    checkout, or why they cannot be read."""
    policies: dict[str, ReviewerPolicy | str] = {}
    for repository in OPEN_PR_REPOSITORIES:
        checkout = checkouts.get(repository)
        if checkout is None:
            policies[repository] = "no reviewer policy checkout"
            continue
        try:
            policies[repository] = load_reviewer_policy(checkout)
        except ReviewerPolicyError as error:
            policies[repository] = f"reviewer policy unreadable: {error}"
    return policies


def pull_paths(repository: str, trees: Path, number: int, head: str) -> tuple[str, list[str]]:
    """The merge base of pull request `number` at `head`, and every path it changes since."""
    comparison = read_json(trees / f"{number}-compare.json")
    merge_base_commit = read_json(trees / f"{number}-merge-base-commit.json")
    head_commit = read_json(trees / f"{number}-head-commit.json")
    merge_base_sha = comparison.get("merge_base_commit", {}).get("sha")
    if (
        merge_base_commit.get("sha") != merge_base_sha
        or head_commit.get("sha") != head
    ):
        raise SystemExit(f"{repository}#{number}: commit lookup differs")
    merge_base_tree = read_json(trees / f"{number}-merge-base-tree.json")
    head_tree = read_json(trees / f"{number}-head-tree.json")
    # GitHub truncates large recursive trees; a truncated listing would make
    # the changed-path set silently incomplete, so anything but an explicit
    # `false` is refused.
    if merge_base_tree.get("truncated") is not False or head_tree.get("truncated") is not False:
        raise SystemExit(f"{repository}#{number}: recursive tree is truncated")
    return merge_base_sha, changed_paths(merge_base_tree, head_tree)


def snapshot_pull(
    repository: str, repository_root: Path, pull: dict[str, Any],
    policy: ReviewerPolicy | str,
) -> dict[str, Any]:
    number = pull["number"]
    detail = read_json(repository_root / "details" / f"{number}.json")
    if (
        detail.get("number") != number
        or detail.get("head", {}).get("sha") != pull["head"]["sha"]
        or detail.get("base", {}).get("sha") != pull["base"]["sha"]
    ):
        raise SystemExit(f"{repository}#{number}: list/detail head changed")
    merge_base_sha, paths = pull_paths(repository, repository_root / "trees", number, detail["head"]["sha"])
    state, reason = landability(repository_root, number, detail["head"]["sha"], policy)
    return {
        "number": number,
        "base_commit": detail["base"]["sha"],
        "merge_base_commit": merge_base_sha,
        "head_commit": detail["head"]["sha"],
        "paths": paths,
        "diff_path_count": len(paths),
        "landability": state,
        "landability_reason": reason,
    }


RELEASE_BUMP_REPOSITORY = "Generous-Corp/vellum"


def release_bump_evidence(snapshot_root: Path) -> dict[str, Any]:
    """Each open Vellum pull request's head commit and patch, from the snapshot's own reads.

    The authority verifier judges a release's version-bump pull request by its
    content (verify_authority_expansion.release_bump_problems); this records
    that content from the same API responses the snapshot was built from.
    """
    repository_root = snapshot_root / repository_slug(RELEASE_BUMP_REPOSITORY)
    pulls = [pull for page in read_json(repository_root / "pulls.json") for pull in page]
    rows = []
    for pull in sorted(pulls, key=lambda row: row["number"]):
        number = pull["number"]
        detail = read_json(repository_root / "details" / f"{number}.json")
        trees = repository_root / "trees"
        head = read_json(trees / f"{number}-head-commit.json")
        comparison = read_json(trees / f"{number}-compare.json")
        if head.get("sha") != detail["head"]["sha"]:
            raise SystemExit(f"{RELEASE_BUMP_REPOSITORY}#{number}: commit lookup differs")
        rows.append({
            "number": number,
            "base_commit": detail["base"]["sha"],
            "base_ref": detail["base"].get("ref"),
            "head_commit": detail["head"]["sha"],
            "head_ref": detail["head"].get("ref"),
            "head_repository": (detail["head"].get("repo") or {}).get("full_name"),
            "head_parents": [parent.get("sha") for parent in head.get("parents", [])],
            "head_author": {key: head.get("author", {}).get(key) for key in ("name", "email")},
            "head_committer": {key: head.get("committer", {}).get(key) for key in ("name", "email")},
            "head_message": head.get("message"),
            "files": [
                {"filename": row.get("filename"), "status": row.get("status"),
                 "patch": row.get("patch")}
                for row in comparison.get("files", [])
            ],
        })
    return {
        "schema": "vellum.release-bump-evidence.v1",
        "repository": RELEASE_BUMP_REPOSITORY,
        "pulls": rows,
    }


def open_pr_snapshot(snapshot_root: Path, checkouts: dict[str, Path]) -> dict[str, Any]:
    policies = reviewer_policies(checkouts)
    repositories = []
    for repository in OPEN_PR_REPOSITORIES:
        repository_root = snapshot_root / repository_slug(repository)
        pulls = [pull for page in read_json(repository_root / "pulls.json") for pull in page]
        rows = [
            snapshot_pull(repository, repository_root, pull, policies[repository])
            for pull in sorted(pulls, key=lambda row: row["number"])
        ]
        repositories.append({"repository": repository, "pulls": rows})
    return {
        "schema_version": 3,
        "kind": "github-open-pull-request-snapshot",
        "unrouted_rows": UNROUTED_ROWS_NOTE,
        "repositories": repositories,
    }


def snapshot_cursor(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "repository": row["repository"],
            "pulls": [
                {"number": pull["number"], "base_commit": pull["base_commit"],
                 "head_commit": pull["head_commit"]}
                for pull in row["pulls"]
            ],
        }
        for row in snapshot["repositories"]
    ]


def live_cursor(cursor_root: Path) -> list[dict[str, Any]]:
    repositories = []
    for repository in OPEN_PR_REPOSITORIES:
        pages = read_json(cursor_root / (repository_slug(repository) + ".json"))
        pulls = [pull for page in pages for pull in page]
        rows = sorted(
            ({"number": pull["number"], "base_commit": pull["base"]["sha"],
              "head_commit": pull["head"]["sha"]}
             for pull in pulls),
            key=lambda row: row["number"],
        )
        if len(rows) != len({row["number"] for row in rows}):
            raise SystemExit(f"{repository}: duplicate open PR numbers")
        repositories.append({"repository": repository, "pulls": rows})
    return repositories


def cursor_rows(cursor: Any) -> dict[str, dict[int, dict[str, Any]]]:
    rows = {row["repository"]: {pull["number"]: pull for pull in row["pulls"]} for row in cursor}
    if set(rows) != set(OPEN_PR_REPOSITORIES):
        raise SystemExit("the open-PR cursor does not cover the audited repositories")
    return rows


def moved_open_prs(snapshot: dict[str, Any], cursor: Any) -> list[tuple[str, dict[str, Any]]]:
    """Each live pull request that is new since the snapshot or has another head or base."""
    before, now = cursor_rows(snapshot_cursor(snapshot)), cursor_rows(cursor)
    return [
        (repository, pull)
        for repository in OPEN_PR_REPOSITORIES
        for number, pull in sorted(now[repository].items())
        if pull != before[repository].get(number)
    ]


def open_pr_moves(
    snapshot: dict[str, Any], cursor: Any, reads: Path, routed: dict[str, set[str]]
) -> list[str]:
    """Why the snapshot no longer stands for the live pull requests; empty when it still does.

    `reads` holds the path reads of every pull request `moved_open_prs` names."""
    snapshot_paths = {
        (row["repository"], pull["number"]): set(pull["paths"])
        for row in snapshot["repositories"] for pull in row["pulls"]
    }
    before, now = cursor_rows(snapshot_cursor(snapshot)), cursor_rows(cursor)
    moves = []
    for repository in OPEN_PR_REPOSITORIES:
        for number in sorted(before[repository].keys() | now[repository].keys()):
            pull = now[repository].get(number)
            if pull == before[repository].get(number):
                continue
            label = f"{repository}#{number}"
            if snapshot_paths.get((repository, number), set()) & routed[repository]:
                moves.append(f"{label} changes an exact route and " + ("closed" if pull is None else "moved"))
                continue
            if pull is None:
                continue
            try:
                _, paths = pull_paths(
                    repository, reads / repository_slug(repository), number, pull["head_commit"])
            except (SystemExit, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                moves.append(f"{label} moved and its paths cannot be read: {error}")
                continue
            if set(paths) & routed[repository]:
                moves.append(f"{label} now changes an exact route")
    return moves


def command_moved_open_prs(args: argparse.Namespace) -> None:
    for repository, pull in moved_open_prs(read_json(args.snapshot), read_json(args.cursor)):
        print(repository, pull["number"], pull["base_commit"], pull["head_commit"])


def command_open_pr_moves(args: argparse.Namespace) -> None:
    routed = routed_open_pr_paths(
        read_json(args.vellum_checkout / MATRIX_PATH),
        read_json(args.vellum_checkout / BOUNDARY_AMENDMENT_PATH),
    )
    moves = open_pr_moves(read_json(args.snapshot), read_json(args.cursor), args.reads, routed)
    args.output.write_text("".join(f"{move}\n" for move in moves), encoding="utf-8")


def command_repositories(_: argparse.Namespace) -> None:
    for repository in OPEN_PR_REPOSITORIES:
        print(repository)


def command_merge_check_runs(args: argparse.Namespace) -> None:
    write_json(args.output, merge_check_run_pages(read_json(path) for path in args.pages))


def command_parity_run_ids(args: argparse.Namespace) -> None:
    for repository, run_id, name in parity_run_ids(read_json(args.check_runs)["check_runs"]):
        print(repository, run_id, name)


def command_check_runs(args: argparse.Namespace) -> None:
    write_json(
        args.output,
        check_runs_evidence(
            read_json(args.check_runs)["check_runs"],
            args.workflow_runs,
            args.execution_attestations,
        ),
    )


def command_open_pr_numbers(args: argparse.Namespace) -> None:
    for number in open_pull_numbers(read_json(args.pulls)):
        print(number)


def command_open_pr_pull(args: argparse.Namespace) -> None:
    matches = [
        pull for page in read_json(args.pulls) for pull in page
        if pull.get("number") == args.number
    ]
    if len(matches) != 1:
        raise SystemExit(
            f"expected one open PR {args.number}, found {len(matches)}"
        )
    write_json(args.output, matches[0])


def command_replace_open_pr(args: argparse.Namespace) -> None:
    pages = read_json(args.pulls)
    replacement = read_json(args.replacement)
    count = 0
    for page in pages:
        for index, pull in enumerate(page):
            if pull.get("number") == args.number:
                page[index] = replacement
                count += 1
    if count != 1:
        raise SystemExit(
            f"expected one open PR {args.number} to replace, found {count}"
        )
    write_json(args.output, pages)


def command_pull_coordinates(args: argparse.Namespace) -> None:
    detail = read_json(args.detail)
    print(detail["base"]["sha"], detail["head"]["sha"])


def command_merge_base_commit(args: argparse.Namespace) -> None:
    print(read_json(args.compare)["merge_base_commit"]["sha"])


def command_commit_tree(args: argparse.Namespace) -> None:
    print(read_json(args.commit)["tree"]["sha"])


def command_open_pr_snapshot(args: argparse.Namespace) -> None:
    snapshot = open_pr_snapshot(args.snapshot_root, {
        "Generous-Corp/pulp": args.pulp_checkout,
        "Generous-Corp/vellum": args.vellum_checkout,
    })
    write_json(args.output, snapshot)
    write_json(args.cursor_output, snapshot_cursor(snapshot))


def command_release_bump_evidence(args: argparse.Namespace) -> None:
    write_json(args.output, release_bump_evidence(args.snapshot_root))


def command_live_cursor(args: argparse.Namespace) -> None:
    write_json(args.output, live_cursor(args.cursor_root))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = root.add_subparsers(dest="command", required=True)

    command = commands.add_parser(
        "repositories", help="print the repositories whose open PRs are audited"
    )
    command.set_defaults(handler=command_repositories)

    command = commands.add_parser(
        "merge-check-runs",
        help="flatten slurped check-run pages into {check_runs: [...]}",
    )
    command.add_argument("--pages", type=Path, action="append", required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(handler=command_merge_check_runs)

    command = commands.add_parser(
        "parity-run-ids",
        help="print 'repository run_id check_name' for runs to fetch",
    )
    command.add_argument("--check-runs", type=Path, required=True)
    command.set_defaults(handler=command_parity_run_ids)

    command = commands.add_parser(
        "check-runs", help="write the verifier's --check-runs-json evidence"
    )
    command.add_argument("--check-runs", type=Path, required=True)
    command.add_argument("--workflow-runs", type=Path, required=True)
    command.add_argument("--execution-attestations", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(handler=command_check_runs)

    command = commands.add_parser(
        "open-pr-numbers", help="print the open PR numbers from slurped pulls pages"
    )
    command.add_argument("--pulls", type=Path, required=True)
    command.set_defaults(handler=command_open_pr_numbers)

    command = commands.add_parser(
        "open-pr-pull", help="write one pull request from slurped pulls pages"
    )
    command.add_argument("--pulls", type=Path, required=True)
    command.add_argument("--number", type=int, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(handler=command_open_pr_pull)

    command = commands.add_parser(
        "replace-open-pr", help="replace one pull request in slurped pulls pages"
    )
    command.add_argument("--pulls", type=Path, required=True)
    command.add_argument("--number", type=int, required=True)
    command.add_argument("--replacement", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(handler=command_replace_open_pr)

    command = commands.add_parser(
        "pull-coordinates", help="print '<base sha> <head sha>' of a PR detail"
    )
    command.add_argument("--detail", type=Path, required=True)
    command.set_defaults(handler=command_pull_coordinates)

    command = commands.add_parser(
        "merge-base-commit", help="print the merge-base commit of a compare response"
    )
    command.add_argument("--compare", type=Path, required=True)
    command.set_defaults(handler=command_merge_base_commit)

    command = commands.add_parser(
        "commit-tree", help="print the tree SHA of a git commit response"
    )
    command.add_argument("--commit", type=Path, required=True)
    command.set_defaults(handler=command_commit_tree)

    command = commands.add_parser(
        "open-pr-snapshot",
        help="write the verifier's --open-pr-snapshot-json and its cursor",
    )
    command.add_argument("--snapshot-root", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--cursor-output", type=Path, required=True)
    command.add_argument(
        "--vellum-checkout", type=Path, required=True,
        help="Vellum checkout whose .shipyard/config.toml names the counted reviewers",
    )
    command.add_argument(
        "--pulp-checkout", type=Path, required=True,
        help="Pulp main checkout whose .shipyard/config.toml names the counted reviewers",
    )
    command.set_defaults(handler=command_open_pr_snapshot)

    command = commands.add_parser(
        "release-bump-evidence",
        help="write the verifier's --release-bump-evidence-json from a snapshot root",
    )
    command.add_argument("--snapshot-root", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(handler=command_release_bump_evidence)

    command = commands.add_parser(
        "live-cursor", help="write the open-PR cursor from freshly slurped pulls pages"
    )
    command.add_argument("--cursor-root", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(handler=command_live_cursor)

    command = commands.add_parser(
        "moved-open-prs",
        help="print 'repository number base head' of each open PR the snapshot does not have at that head and base",
    )
    command.add_argument("--snapshot", type=Path, required=True)
    command.add_argument("--cursor", type=Path, required=True)
    command.set_defaults(handler=command_moved_open_prs)

    command = commands.add_parser(
        "open-pr-moves", help="write one line for each reason the snapshot no longer holds; none when it does"
    )
    command.add_argument("--snapshot", type=Path, required=True)
    command.add_argument("--cursor", type=Path, required=True)
    command.add_argument("--reads", type=Path, required=True, help="path reads of the moved-open-prs")
    command.add_argument("--vellum-checkout", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(handler=command_open_pr_moves)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    args.handler(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
