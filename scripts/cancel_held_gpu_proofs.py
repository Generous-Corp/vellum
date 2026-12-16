#!/usr/bin/env python3
"""Cancel the unfinished GPU proofs of pull-request heads that cannot land.

A proof queued on such a head keeps its place in the Mac queue and builds for
up to an hour, yet its result can never matter. A run is cancelled when:

- its head carries a HOLD: a HOLD naming a head makes it un-approvable, and
  only a new push, which gets its own proof, can land;
- its head is no longer its pull request's head. gpu-macos.yml's concurrency
  group usually cancels the older proof, but not always;
- its pull request is merged.

Only irreversible evidence cancels. A pull request that is closed without a
merge, or labelled `owner-decision`, `superseded` or `PARKED/*`, can be
reopened or relabelled with the same head, and nothing would restart its
proof, so such a run is kept.

A run's pull request comes from the run's `pull_requests` entry, or, when that
is empty, the pull request whose head is the run's branch. A branch name can be
reused, so a branch-found pull request counts only when its head is the run's
own head SHA; otherwise the run is kept. A run with no single such pull
request is kept, and a malformed `pull_requests` value or lookup answer aborts
the whole pass before anything is cancelled. Head and state are read from the
pull request itself, after the runs are listed, so a run started by a newer
push is never mistaken for a stale one. Mergeability (DIRTY) is not read: it
is computed lazily and is often unknown, and a merge push that repairs a
DIRTY pull request makes the old head stale anyway.

It reads every unfinished pull_request run of gpu-macos.yml in this
repository (never a fork's), and the `review-verdict` commit status of each
run's head. A head is held only when that status's latest state is `failure`
and its description begins "a HOLD naming head <first 12 of that head>",
the wording of the pinned Shipyard rule that review-verdict.yml runs.

In `shadow` mode, the default, it only prints what it would cancel. In
`enforce` mode it cancels. It decides the whole list before cancelling
anything; an error while deciding cancels nothing and exits 0 with a warning.
A cancel that fails is reported and the rest of the batch still runs, and a run
that already finished is skipped. This is not a required check and nothing
depends on it.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.parse
from typing import Any, Callable

WORKFLOW_PATH = ".github/workflows/gpu-macos.yml"
SHA = re.compile(r"^[0-9a-f]{40}$")
UNFINISHED = ("queued", "in_progress", "waiting", "pending", "requested")
CONTEXT = "review-verdict"


Api = Callable[[str], Any]
Cancel = Callable[[int], None]


class AlreadyFinished(Exception):
    """The run to cancel had already finished: nothing to do."""


def unfinished_pr_runs(api: Api, *, repository: str) -> list[dict[str, Any]]:
    found: dict[int, dict[str, Any]] = {}
    for status in UNFINISHED:
        for page in range(1, 11):
            batch = api(
                f"repos/{repository}/actions/workflows/gpu-macos.yml/runs"
                f"?event=pull_request&status={status}&per_page=100&page={page}"
            ).get("workflow_runs", [])
            for item in batch:
                run_id = item.get("id")
                if (type(run_id) is int and run_id > 0
                        and item.get("event") == "pull_request"
                        and item.get("path") == WORKFLOW_PATH
                        and item.get("status") == status
                        and (item.get("repository") or {}).get("full_name") == repository
                        and (item.get("head_repository") or {}).get("full_name") == repository
                        and isinstance(item.get("head_sha"), str)
                        and SHA.fullmatch(item["head_sha"])):
                    found[run_id] = item
            if len(batch) < 100:
                break
    return [found[run_id] for run_id in sorted(found)]


def is_held(api: Api, *, repository: str, sha: str) -> bool:
    """True only when the head's newest review-verdict status is a HOLD on it."""
    statuses = api(f"repos/{repository}/commits/{sha}/statuses?per_page=100")
    for status in statuses:  # newest first
        if status.get("context") != CONTEXT:
            continue
        description = status.get("description") or ""
        return (status.get("state") == "failure"
                and description.startswith(f"a HOLD naming head {sha[:12]}"))
    return False


def held_runs(api: Api, *, repository: str) -> list[dict[str, Any]]:
    verdicts: dict[str, bool] = {}
    held = []
    for item in unfinished_pr_runs(api, repository=repository):
        sha = item["head_sha"]
        if sha not in verdicts:
            verdicts[sha] = is_held(api, repository=repository, sha=sha)
        if verdicts[sha]:
            held.append(item)
    return held


def read_pull(api: Api, *, repository: str, number: int) -> dict[str, Any]:
    """The pull request's state, head and merge flag; a malformed answer raises."""
    pull = api(f"repos/{repository}/pulls/{number}")
    state = pull.get("state")
    sha = (pull.get("head") or {}).get("sha")
    merged = pull.get("merged")
    if (state not in ("open", "closed") or not isinstance(sha, str) or not SHA.fullmatch(sha)
            or not isinstance(merged, bool)):
        raise ValueError(f"pull request {number} answered without a state, head or merge flag")
    return {"number": number, "state": state, "head_sha": sha, "merged": merged}


def pull_numbers(api: Api, *, repository: str, item: dict[str, Any]) -> tuple[list[int], bool]:
    """The run's candidate pull requests and whether they came from a branch lookup.

    The whole candidate list is validated before it is used: any malformed
    entry, or a `pull_requests` that is not a list, raises.
    """
    entries = item.get("pull_requests", [])
    if not isinstance(entries, list):
        raise ValueError(f"run {item.get('id')} has a malformed pull_requests value")
    if entries:
        return _validated_numbers(entries, f"run {item.get('id')} pull_requests"), False
    branch = item.get("head_branch")
    if not isinstance(branch, str) or not branch:
        return [], True
    owner = repository.split("/", 1)[0]
    head = urllib.parse.quote(f"{owner}:{branch}", safe="")
    found = api(f"repos/{repository}/pulls?state=all&head={head}&per_page=100")
    if not isinstance(found, list):
        raise ValueError(f"pull request lookup for {branch} did not answer a list")
    return _validated_numbers(found, f"pull request lookup for {branch}"), True


def _validated_numbers(entries: list[Any], what: str) -> list[int]:
    numbers = []
    for entry in entries:
        number = entry.get("number") if isinstance(entry, dict) else None
        if type(number) is not int or number <= 0:
            raise ValueError(f"{what} has an entry without a valid pull request number")
        numbers.append(number)
    return numbers


def pull_reason(pull: dict[str, Any], sha: str) -> str | None:
    """Why the proof is moot, from irreversible evidence only.

    A closed (unmerged) pull request or a skip label is reversible, so it is
    not a reason: reopening or relabelling would find no proof for the head.
    """
    if pull["merged"]:
        return "merged pull request"
    if pull["head_sha"] != sha:
        return f"stale head (pull request head is {pull['head_sha'][:12]})"
    return None


def doomed_runs(api: Api, *, repository: str) -> list[tuple[dict[str, Any], str]]:
    """Every run to cancel, with the reason, decided before anything is cancelled."""
    verdicts: dict[str, bool] = {}
    pulls: dict[int, dict[str, Any]] = {}
    doomed = []
    for item in unfinished_pr_runs(api, repository=repository):
        sha = item["head_sha"]
        if sha not in verdicts:
            verdicts[sha] = is_held(api, repository=repository, sha=sha)
        if verdicts[sha]:
            doomed.append((item, f"held head {sha[:12]}"))
            continue
        numbers, from_branch = pull_numbers(api, repository=repository, item=item)
        if len(numbers) != 1:
            continue  # no single pull request to judge by: keep the run
        number = numbers[0]
        if number not in pulls:
            pulls[number] = read_pull(api, repository=repository, number=number)
        if from_branch and pulls[number]["head_sha"] != sha:
            continue  # a reused branch name does not link this run: keep it
        reason = pull_reason(pulls[number], sha)
        if reason:
            doomed.append((item, f"head {sha[:12]} of #{number}: {reason}"))
    return doomed


def run(*, repository: str, mode: str, api: Api, cancel: Cancel) -> list[int]:
    doomed = doomed_runs(api, repository=repository)
    done = []
    for item, reason in doomed:
        line = f"run {item['id']} ({item['status']}) on {reason}"
        if mode == "enforce":
            try:
                cancel(item["id"])
            except AlreadyFinished:
                print(f"already finished, nothing to cancel: {line}")
                continue
            except Exception as error:  # noqa: BLE001 - keep going through the batch.
                print(f"::warning::could not cancel {line}: {type(error).__name__}: {error}")
                continue
            print(f"cancelled {line}")
            done.append(item["id"])
        else:
            print(f"::notice title=gpu-hold-cancel::would cancel {line}")
    if not doomed:
        print("no unfinished GPU proof is on a head that cannot land")
    return done


def gh_api(path: str) -> Any:
    return json.loads(subprocess.run(
        ["gh", "api", path], check=True, text=True, capture_output=True,
    ).stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--mode", default="shadow",
                        help="`enforce` cancels; anything else only reports")
    args = parser.parse_args(argv)
    mode = "enforce" if args.mode == "enforce" else "shadow"

    def gh_cancel(run_id: int) -> None:
        try:
            subprocess.run(
                ["gh", "api", "--method", "POST",
                 f"repos/{args.repository}/actions/runs/{run_id}/cancel"],
                check=True, text=True, capture_output=True,
            )
        except subprocess.CalledProcessError as error:
            # GitHub answers 409 for a run that is no longer cancellable.
            if "HTTP 409" in f"{error.stderr}{error.stdout}":
                raise AlreadyFinished(str(run_id)) from error
            raise

    try:
        run(repository=args.repository, mode=mode, api=gh_api, cancel=gh_cancel)
    except Exception as error:  # noqa: BLE001 - cleanup never fails a run.
        print(f"::warning::could not check GPU proofs, cancelled nothing more: {type(error).__name__}: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
