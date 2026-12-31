#!/usr/bin/env python3
"""Unit tests for the release-evidence collation behind --release-readiness."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))

from scratch_dir import scratch_dir

SCRIPT = HERE / "collect_release_evidence.py"
SPEC = importlib.util.spec_from_file_location("collect_release_evidence", SCRIPT)
assert SPEC and SPEC.loader
collector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collector)

import verify_authority_expansion as verifier  # noqa: E402


def sha(character: str) -> str:
    return character * 40


def check_run(name: str, repository: str, run_id: int, **extra: Any) -> dict[str, Any]:
    row = {
        "name": name,
        "details_url": f"https://github.com/{repository}/actions/runs/{run_id}/job/{run_id + 1}",
        "status": "completed",
        "conclusion": "success",
    }
    row.update(extra)
    return row


def pull(number: int, base: str, head: str) -> dict[str, Any]:
    return {"number": number, "base": {"sha": base}, "head": {"sha": head}}


def blob(path: str, object_sha: str, mode: str = "100644") -> dict[str, Any]:
    return {"path": path, "mode": mode, "type": "blob", "sha": object_sha}


def tree(rows: list[dict[str, Any]], *, truncated: Any = False) -> dict[str, Any]:
    value: dict[str, Any] = {"sha": sha("e"), "tree": rows}
    if truncated is not None:
        value["truncated"] = truncated
    return value


def write(path: Path, value: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def run_cli(*argv: str) -> str:
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        collector.main(list(argv))
    return stdout.getvalue()


REVIEWER_CONFIG = """[auto_merge]
reviewer_signers = ["pulp-review", "infra-review2"]
reviewer_stamp_sessions = ["fleet-pass-reviewer-*"]
"""


class SnapshotFixture:
    """The on-disk layout the workflow writes under open-pr-snapshot-input."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.checkouts = {}
        for repository in collector.OPEN_PR_REPOSITORIES:
            write(self.repository_root(repository) / "pulls.json", [])
            checkout = root.parent / "checkouts" / repository.replace("/", "__")
            (checkout / ".shipyard").mkdir(parents=True, exist_ok=True)
            (checkout / ".shipyard" / "config.toml").write_text(REVIEWER_CONFIG, encoding="utf-8")
            self.checkouts[repository] = checkout

    def repository_root(self, repository: str) -> Path:
        return self.root / repository.replace("/", "__")

    def add_pages(self, repository: str, pages: list[list[dict[str, Any]]]) -> None:
        write(self.repository_root(repository) / "pulls.json", pages)

    def add_pull(
        self,
        repository: str,
        listed: dict[str, Any],
        merge_base_tree: dict[str, Any],
        head_tree: dict[str, Any],
        *,
        merge_base: str = sha("c"),
        detail: dict[str, Any] | None = None,
    ) -> None:
        root = self.repository_root(repository)
        number = listed["number"]
        write(root / "details" / f"{number}.json", detail or listed)
        trees = root / "trees"
        write(trees / f"{number}-compare.json", {"merge_base_commit": {"sha": merge_base}})
        write(
            trees / f"{number}-merge-base-commit.json",
            {"sha": merge_base, "tree": {"sha": sha("1")}},
        )
        write(
            trees / f"{number}-head-commit.json",
            {"sha": listed["head"]["sha"], "tree": {"sha": sha("2")}},
        )
        write(trees / f"{number}-merge-base-tree.json", merge_base_tree)
        write(trees / f"{number}-head-tree.json", head_tree)


class RepositorySetTests(unittest.TestCase):
    def test_audited_repositories_come_from_the_verifier(self) -> None:
        self.assertEqual(
            set(collector.OPEN_PR_REPOSITORIES), verifier.RETIRED_OPEN_PR_REPOSITORIES
        )
        self.assertEqual(
            collector.OPEN_PR_REPOSITORIES, ("Generous-Corp/pulp", "Generous-Corp/vellum")
        )
        self.assertEqual(
            run_cli("repositories"), "Generous-Corp/pulp\nGenerous-Corp/vellum\n"
        )


class CheckRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = scratch_dir()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_paginated_pages_from_both_commits_merge_in_order(self) -> None:
        vellum_pages = [
            {"total_count": 3, "check_runs": [check_run("forbidden-deps", "Generous-Corp/vellum", 10)]},
            {"total_count": 3, "check_runs": [
                check_run("clean-release", "Generous-Corp/vellum", 11),
                check_run("product-quality", "Generous-Corp/vellum", 12),
            ]},
        ]
        pulp_pages = [
            {"total_count": 1, "check_runs": [
                check_run("vellum-routing-contract", "Generous-Corp/pulp", 20)
            ]},
        ]
        output = self.root / "raw.json"
        run_cli(
            "merge-check-runs",
            "--pages", str(write(self.root / "vellum.json", vellum_pages)),
            "--pages", str(write(self.root / "pulp.json", pulp_pages)),
            "--output", str(output),
        )
        expected = {
            "check_runs": [
                *vellum_pages[0]["check_runs"],
                *vellum_pages[1]["check_runs"],
                *pulp_pages[0]["check_runs"],
            ]
        }
        self.assertEqual(
            output.read_bytes(),
            (json.dumps(expected, sort_keys=True) + "\n").encode("utf-8"),
        )

    def test_empty_pages_produce_an_empty_check_run_list(self) -> None:
        output = self.root / "raw.json"
        run_cli(
            "merge-check-runs",
            "--pages", str(write(self.root / "vellum.json", [])),
            "--pages", str(write(self.root / "pulp.json", [{"total_count": 0}])),
            "--output", str(output),
        )
        self.assertEqual(output.read_text(encoding="utf-8"), '{"check_runs": []}\n')

    def test_run_selection_keeps_required_checks_and_successful_pulp_contract(self) -> None:
        rows = [
            check_run("clean-release", "Generous-Corp/vellum", 30),
            # A failed required Vellum check is still collected so the
            # verifier can reject it.
            check_run("gpu-macos-arm64", "Generous-Corp/vellum", 31, conclusion="failure"),
            check_run("unrelated", "Generous-Corp/vellum", 32),
            check_run("vellum-routing-contract", "Generous-Corp/pulp", 40),
            check_run("vellum-routing-contract", "Generous-Corp/pulp", 41, conclusion="failure"),
            check_run("vellum-routing-contract", "Generous-Corp/pulp", 42, status="in_progress"),
            check_run("clean-release", "someone/vellum", 50),
            {"name": "clean-release", "details_url": "https://example.com/x"},
            {"name": "clean-release"},
            # Two jobs of one run collapse to a single fetch.
            check_run("clean-release", "Generous-Corp/vellum", 30),
        ]
        raw = write(self.root / "raw.json", {"check_runs": rows})
        self.assertEqual(
            run_cli("parity-run-ids", "--check-runs", str(raw)),
            "Generous-Corp/pulp 40 vellum-routing-contract\n"
            "Generous-Corp/vellum 30 clean-release\n"
            "Generous-Corp/vellum 31 gpu-macos-arm64\n",
        )

    def test_check_run_evidence_partitions_receipts_by_kind(self) -> None:
        rows = [check_run("clean-release", "Generous-Corp/vellum", 30)]
        raw = write(self.root / "raw.json", {"check_runs": rows})
        runs = self.root / "runs"
        write(runs / "b.json", {"id": 2})
        write(runs / "a.json", {"id": 1})
        attestations = self.root / "attestations"
        (attestations / "empty-download").mkdir(parents=True)
        write(attestations / "x" / "receipt.json", {"kind": "vellum-parity-proof-execution", "n": 1})
        write(attestations / "y" / "nested" / "r.json", {"kind": "pulp-vellum-routing-contract-execution"})
        write(attestations / "z" / "other.json", {"kind": "something-else"})
        output = self.root / "check-runs.json"
        run_cli(
            "check-runs", "--check-runs", str(raw), "--workflow-runs", str(runs),
            "--execution-attestations", str(attestations), "--output", str(output),
        )
        self.assertEqual(
            json.loads(output.read_text(encoding="utf-8")),
            {
                "check_runs": rows,
                "workflow_runs": [{"id": 1}, {"id": 2}],
                "parity_proof_execution_receipts": [
                    {"kind": "vellum-parity-proof-execution", "n": 1}
                ],
                "pulp_router_contract_receipts": [
                    {"kind": "pulp-vellum-routing-contract-execution"}
                ],
            },
        )


class OpenPullRequestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = scratch_dir()
        self.root = Path(self.temporary.name)
        self.fixture = SnapshotFixture(self.root / "snapshot")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def snapshot(self) -> tuple[Any, Any]:
        output, cursor = self.root / "snapshot.json", self.root / "cursor.json"
        run_cli(
            "open-pr-snapshot", "--snapshot-root", str(self.fixture.root),
            "--output", str(output), "--cursor-output", str(cursor),
            "--vellum-checkout", str(self.fixture.checkouts["Generous-Corp/vellum"]),
            "--pulp-checkout", str(self.fixture.checkouts["Generous-Corp/pulp"]),
        )
        return (
            json.loads(output.read_text(encoding="utf-8")),
            json.loads(cursor.read_text(encoding="utf-8")),
        )

    def test_open_pr_numbers_merge_pages_and_refuse_duplicates(self) -> None:
        pulls = write(self.root / "pulls.json", [[pull(9, sha("a"), sha("b"))], [pull(3, sha("a"), sha("b"))]])
        self.assertEqual(run_cli("open-pr-numbers", "--pulls", str(pulls)), "3\n9\n")
        empty = write(self.root / "empty.json", [])
        self.assertEqual(run_cli("open-pr-numbers", "--pulls", str(empty)), "")
        duplicate = write(self.root / "dup.json", [[pull(3, sha("a"), sha("b"))], [pull(3, sha("a"), sha("b"))]])
        with self.assertRaisesRegex(SystemExit, "duplicate pull request numbers"):
            run_cli("open-pr-numbers", "--pulls", str(duplicate))

    def test_open_pr_refresh_selects_and_replaces_one_settled_listing(self) -> None:
        first = pull(3, sha("a"), sha("b"))
        settled = pull(3, sha("a"), sha("c"))
        pages = write(self.root / "pulls.json", [[first]])
        selected = self.root / "selected.json"
        run_cli(
            "open-pr-pull", "--pulls", str(pages), "--number", "3",
            "--output", str(selected),
        )
        self.assertEqual(json.loads(selected.read_text()), first)
        replacement = write(self.root / "replacement.json", settled)
        updated = self.root / "updated.json"
        run_cli(
            "replace-open-pr", "--pulls", str(pages), "--number", "3",
            "--replacement", str(replacement), "--output", str(updated),
        )
        self.assertEqual(json.loads(updated.read_text()), [[settled]])

    def test_coordinate_lookups_print_the_fields_the_shell_reads(self) -> None:
        detail = write(self.root / "detail.json", pull(3, sha("a"), sha("b")))
        self.assertEqual(
            run_cli("pull-coordinates", "--detail", str(detail)), f"{sha('a')} {sha('b')}\n"
        )
        compare = write(self.root / "compare.json", {"merge_base_commit": {"sha": sha("c")}})
        self.assertEqual(run_cli("merge-base-commit", "--compare", str(compare)), sha("c") + "\n")
        commit = write(self.root / "commit.json", {"sha": sha("c"), "tree": {"sha": sha("d")}})
        self.assertEqual(run_cli("commit-tree", "--commit", str(commit)), sha("d") + "\n")

    def test_changed_paths_cover_added_removed_and_mode_changes(self) -> None:
        listed = pull(7, sha("a"), sha("b"))
        before = tree([
            blob("same.txt", sha("1")),
            blob("edited.txt", sha("2")),
            blob("removed.txt", sha("3")),
            blob("script.sh", sha("4")),
            {"path": "dir", "mode": "040000", "type": "tree", "sha": sha("5")},
        ])
        after = tree([
            blob("same.txt", sha("1")),
            blob("edited.txt", sha("6")),
            blob("script.sh", sha("4"), mode="100755"),
            blob("dir/added.txt", sha("7")),
            {"path": "dir", "mode": "040000", "type": "tree", "sha": sha("8")},
            "not-an-entry",
        ])
        self.fixture.add_pages("Generous-Corp/vellum", [[listed]])
        self.fixture.add_pull("Generous-Corp/vellum", listed, before, after)
        snapshot, _ = self.snapshot()
        row = snapshot["repositories"][1]["pulls"][0]
        self.assertEqual(
            row["paths"], ["dir/added.txt", "edited.txt", "removed.txt", "script.sh"]
        )
        self.assertEqual(row["diff_path_count"], 4)
        self.assertEqual(row["merge_base_commit"], sha("c"))

    def test_paginated_snapshot_and_cursor_are_sorted_and_agree_with_live_cursor(self) -> None:
        pulls = [pull(12, sha("a"), sha("b")), pull(4, sha("a"), sha("d"))]
        pages = [[pulls[0]], [pulls[1]]]
        unchanged = tree([blob("a.txt", sha("1"))])
        self.fixture.add_pages("Generous-Corp/pulp", pages)
        for listed in pulls:
            self.fixture.add_pull("Generous-Corp/pulp", listed, unchanged, unchanged)
        snapshot, cursor = self.snapshot()
        self.assertEqual(snapshot["schema_version"], 3)
        self.assertEqual(snapshot["kind"], "github-open-pull-request-snapshot")
        # The signed snapshot says which of its rows were compared again.
        self.assertEqual(snapshot["unrouted_rows"], verifier.UNROUTED_ROWS_NOTE)
        self.assertEqual(
            [row["repository"] for row in snapshot["repositories"]],
            ["Generous-Corp/pulp", "Generous-Corp/vellum"],
        )
        self.assertEqual([row["number"] for row in snapshot["repositories"][0]["pulls"]], [4, 12])
        self.assertEqual(snapshot["repositories"][0]["pulls"][0]["paths"], [])
        self.assertEqual(snapshot["repositories"][1]["pulls"], [])
        self.assertEqual(
            cursor,
            [
                {"repository": "Generous-Corp/pulp", "pulls": [
                    {"number": 4, "base_commit": sha("a"), "head_commit": sha("d")},
                    {"number": 12, "base_commit": sha("a"), "head_commit": sha("b")},
                ]},
                {"repository": "Generous-Corp/vellum", "pulls": []},
            ],
        )
        # Identical pull requests must give identical cursors, or every
        # re-check would find a move.
        live_root = self.root / "live"
        write(live_root / "Generous-Corp__pulp.json", pages)
        write(live_root / "Generous-Corp__vellum.json", [])
        live = self.root / "live-cursor.json"
        run_cli("live-cursor", "--cursor-root", str(live_root), "--output", str(live))
        self.assertEqual(live.read_bytes(), (self.root / "cursor.json").read_bytes())

    def test_release_bump_evidence_records_each_vellum_head_and_patch(self) -> None:
        listed = pull(188, sha("a"), sha("b"))
        listed["head"] |= {"ref": "automation/version-bump", "repo": {"full_name": "Generous-Corp/vellum"}}
        listed["base"] |= {"ref": "main"}
        unchanged = tree([blob("a.txt", sha("1"))])
        self.fixture.add_pages("Generous-Corp/vellum", [[listed]])
        self.fixture.add_pull("Generous-Corp/vellum", listed, unchanged, unchanged)
        trees = self.fixture.repository_root("Generous-Corp/vellum") / "trees"
        bot = {"name": "vellum-version-at-land", "email": "vellum-version-at-land@users.noreply.github.com"}
        write(trees / "188-head-commit.json", {
            "sha": sha("b"), "tree": {"sha": sha("2")}, "parents": [{"sha": sha("a")}],
            "author": bot | {"date": "2026-11-08T00:00:00Z"},
            "committer": bot | {"date": "2026-11-08T00:00:00Z"}, "message": "chore(release): bump",
        })
        write(trees / "188-compare.json", {
            "merge_base_commit": {"sha": sha("c")},
            "files": [{"filename": "CMakeLists.txt", "status": "modified", "additions": 1,
                       "patch": "@@ -1 +1 @@\n-VERSION 0.1.10\n+VERSION 0.1.11"}],
        })
        output = self.root / "bump.json"
        run_cli("release-bump-evidence", "--snapshot-root", str(self.fixture.root),
                "--output", str(output))
        evidence = json.loads(output.read_text())
        self.assertEqual(evidence["schema"], "vellum.release-bump-evidence.v1")
        self.assertEqual(evidence["repository"], "Generous-Corp/vellum")
        self.assertEqual(evidence["pulls"], [{
            "number": 188, "base_commit": sha("a"), "base_ref": "main", "head_commit": sha("b"),
            "head_ref": "automation/version-bump", "head_repository": "Generous-Corp/vellum",
            "head_parents": [sha("a")], "head_author": bot, "head_committer": bot,
            "head_message": "chore(release): bump",
            "files": [{"filename": "CMakeLists.txt", "status": "modified",
                       "patch": "@@ -1 +1 @@\n-VERSION 0.1.10\n+VERSION 0.1.11"}],
        }])
        # A head commit that is not the detail's head is refused, not recorded.
        write(trees / "188-head-commit.json", {"sha": sha("9"), "parents": []})
        with self.assertRaises(SystemExit):
            run_cli("release-bump-evidence", "--snapshot-root", str(self.fixture.root),
                    "--output", str(output))

    def test_empty_snapshot_lists_every_repository(self) -> None:
        snapshot, cursor = self.snapshot()
        self.assertEqual(
            snapshot["repositories"],
            [{"repository": "Generous-Corp/pulp", "pulls": []},
             {"repository": "Generous-Corp/vellum", "pulls": []}],
        )
        self.assertEqual(cursor, snapshot["repositories"])

    def test_truncated_or_unstated_recursive_tree_fails_closed(self) -> None:
        listed = pull(5, sha("a"), sha("b"))
        complete = tree([blob("a.txt", sha("1"))])
        self.fixture.add_pages("Generous-Corp/pulp", [[listed]])
        for side, bad in (("head", True), ("merge-base", True), ("head", None)):
            with self.subTest(side=side, truncated=bad):
                broken = tree([blob("a.txt", sha("1"))], truncated=bad)
                if side == "head":
                    self.fixture.add_pull("Generous-Corp/pulp", listed, complete, broken)
                else:
                    self.fixture.add_pull("Generous-Corp/pulp", listed, broken, complete)
                with self.assertRaisesRegex(SystemExit, "recursive tree is truncated"):
                    self.snapshot()

    def test_detail_or_commit_lookup_drift_is_refused(self) -> None:
        listed = pull(5, sha("a"), sha("b"))
        complete = tree([])
        self.fixture.add_pages("Generous-Corp/pulp", [[listed]])
        self.fixture.add_pull(
            "Generous-Corp/pulp", listed, complete, complete,
            detail=pull(5, sha("a"), sha("f")),
        )
        with self.assertRaisesRegex(SystemExit, "list/detail head changed"):
            self.snapshot()
        self.fixture.add_pull("Generous-Corp/pulp", listed, complete, complete)
        write(
            self.fixture.repository_root("Generous-Corp/pulp") / "trees" / "5-compare.json",
            {"merge_base_commit": {"sha": sha("9")}},
        )
        with self.assertRaisesRegex(SystemExit, "commit lookup differs"):
            self.snapshot()

    def test_live_cursor_refuses_duplicate_numbers(self) -> None:
        live_root = self.root / "live"
        duplicate = [[pull(3, sha("a"), sha("b"))], [pull(3, sha("a"), sha("b"))]]
        write(live_root / "Generous-Corp__pulp.json", [])
        write(live_root / "Generous-Corp__vellum.json", duplicate)
        with self.assertRaisesRegex(SystemExit, "Generous-Corp/vellum: duplicate open PR numbers"):
            run_cli("live-cursor", "--cursor-root", str(live_root), "--output", str(self.root / "c.json"))


ROOT = HERE.parents[1]
APPROVER = "pulp-review"


def verdict_comment(
    head: str, *, login: str = "shipyard-local[bot]", user_type: str = "Bot",
    signer: str = APPROVER, session: str = "fleet-pass-reviewer-7", verdict: str = "APPROVE",
) -> dict[str, Any]:
    """A fleet reviewer's verdict comment, as `ghapp` posts it."""
    body = (
        f"Reviewed.\n\nreviewer: {signer}\n"
        f"<!-- session: m3/{session} agent: {signer} -->\n"
        f"verdict: {verdict} head:{head}\n"
    )
    return {"id": 1, "body": body, "user": {"login": login, "type": user_type}}


def queue_read(number: int, head: str, entry: Any) -> dict[str, Any]:
    return {"data": {"repository": {"pullRequest": {
        "number": number, "headRefOid": head, "mergeQueueEntry": entry,
    }}}}


class LandabilityTests(unittest.TestCase):
    """Only an open pull request that can land before the tag blocks a release."""

    REPOSITORY = "Generous-Corp/pulp"
    NUMBER = 12198
    HEAD = sha("b")

    def setUp(self) -> None:
        self.temporary = scratch_dir()
        self.root = Path(self.temporary.name)
        self.fixture = SnapshotFixture(self.root / "snapshot")
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text(encoding="utf-8"))
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text(encoding="utf-8"))
        self.matrix, self.amendment = matrix, amendment
        self.route = next(
            row["path"] for row in verifier.exact_route_rows(matrix, amendment)
            if row["repository"] == self.REPOSITORY
        )
        # An open pull request that changes one routed path among unrelated ones.
        listed = pull(self.NUMBER, sha("a"), self.HEAD)
        self.fixture.add_pages(self.REPOSITORY, [[listed]])
        self.fixture.add_pull(
            self.REPOSITORY, listed,
            tree([blob("docs/unrelated.md", sha("1"))]),
            tree([blob("docs/unrelated.md", sha("2")), blob(self.route, sha("3"))]),
        )
        self.reads = self.fixture.repository_root(self.REPOSITORY) / "landability"
        self.set_queue(None)
        self.set_comments([])

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def set_queue(self, entry: Any) -> None:
        write(self.reads / f"{self.NUMBER}-merge-queue.json", queue_read(self.NUMBER, self.HEAD, entry))

    def set_comments(self, comments: list[dict[str, Any]]) -> None:
        write(self.reads / f"{self.NUMBER}-comments.json", [comments])

    def snapshot(self) -> dict[str, Any]:
        output = self.root / "snapshot.json"
        run_cli(
            "open-pr-snapshot", "--snapshot-root", str(self.fixture.root),
            "--output", str(output), "--cursor-output", str(self.root / "cursor.json"),
            "--vellum-checkout", str(self.fixture.checkouts["Generous-Corp/vellum"]),
            "--pulp-checkout", str(self.fixture.checkouts["Generous-Corp/pulp"]),
        )
        return json.loads(output.read_text(encoding="utf-8"))

    def row(self) -> dict[str, Any]:
        return self.snapshot()["repositories"][0]["pulls"][0]

    def audit(self, accepted: list[dict[str, Any]] | None = None) -> list[str]:
        """The release readiness audit of the collected snapshot, as the tag run judges it."""
        acceptance = {"refresh": {"open_pr_rows": accepted or []}}
        return verifier.validate_open_pr_snapshot(
            self.snapshot(), acceptance, self.matrix, self.amendment, delivery_retired=True,
        )

    def assert_blocks(self) -> None:
        errors = self.audit()
        self.assertEqual(
            errors, [f"open PR snapshot: live overlap {self.REPOSITORY}#{self.NUMBER} is absent from acceptance"]
        )
        self.assertEqual(self.row()["landability"], "landable")

    def assert_does_not_block(self) -> None:
        self.assertEqual(self.audit(), [])
        self.assertEqual(self.row()["landability"], "not_landable")

    def test_an_unapproved_unqueued_pull_request_does_not_block(self) -> None:
        self.assert_does_not_block()
        self.assertEqual(
            self.row()["landability_reason"],
            f"not in the merge queue and no counted APPROVE names head {self.HEAD}",
        )

    def test_a_queued_pull_request_blocks(self) -> None:
        self.set_queue({"id": "MQE_1"})
        self.assert_blocks()
        self.assertEqual(self.row()["landability_reason"], "in the merge queue")

    def test_an_exact_head_counted_approve_blocks(self) -> None:
        self.set_comments([verdict_comment(self.HEAD)])
        self.assert_blocks()
        self.assertEqual(
            self.row()["landability_reason"], f"counted APPROVE of {self.HEAD} by {APPROVER}"
        )

    def test_an_approve_of_an_older_head_does_not_count(self) -> None:
        self.set_comments([verdict_comment(sha("9"))])
        self.assert_does_not_block()

    def test_an_approve_from_a_non_counted_author_does_not_count(self) -> None:
        for label, comment in {
            "the pull request's author": verdict_comment(self.HEAD, login="someone", user_type="User"),
            "an account named like the App": verdict_comment(self.HEAD, user_type="User"),
            "an unlisted signer": verdict_comment(self.HEAD, signer="pulp-author"),
            "an unscheduled session": verdict_comment(self.HEAD, session="interactive-3"),
        }.items():
            with self.subTest(author=label):
                self.set_comments([comment])
                self.assert_does_not_block()

    def test_a_comment_cannot_make_a_landable_pull_request_not_landable(self) -> None:
        # A HOLD, or a newer comment of any kind, is not consulted: no author
        # can withdraw their own pull request from the audit by commenting.
        hold = verdict_comment(self.HEAD, verdict="HOLD")
        self.set_comments([verdict_comment(self.HEAD), hold, {"id": 3, "body": "not landable", "user": {}}])
        self.assert_blocks()
        self.set_comments([hold])
        self.set_queue({"id": "MQE_1"})
        self.assert_blocks()

    def test_a_lookup_that_cannot_be_judged_blocks(self) -> None:
        queue = self.reads / f"{self.NUMBER}-merge-queue.json"
        comments = self.reads / f"{self.NUMBER}-comments.json"
        cases = {
            "the merge-queue read failed": lambda: queue.unlink(),
            "the merge-queue read returned errors": lambda: write(
                queue, {"errors": [{"message": "rate limited"}], "data": None}),
            "the merge-queue read names another head": lambda: write(
                queue, queue_read(self.NUMBER, sha("9"), None)),
            "the merge-queue read lacks the entry field": lambda: write(
                queue, {"data": {"repository": {"pullRequest": {
                    "number": self.NUMBER, "headRefOid": self.HEAD}}}}),
            "the merge-queue entry is malformed": lambda: write(
                queue, queue_read(self.NUMBER, self.HEAD, "queued")),
            "the comment read failed": lambda: comments.unlink(),
            "the comment read is not JSON": lambda: comments.write_text("{", encoding="utf-8"),
            "the comment read is not pages of comments": lambda: write(comments, {"message": "Not Found"}),
            "the reviewer policy is unreadable": lambda: (
                self.fixture.checkouts[self.REPOSITORY] / ".shipyard" / "config.toml").write_text(
                    "[auto_merge]\n", encoding="utf-8"),
        }
        for label, breaks in cases.items():
            with self.subTest(lookup=label):
                self.set_queue(None)
                self.set_comments([])
                (self.fixture.checkouts[self.REPOSITORY] / ".shipyard" / "config.toml").write_text(
                    REVIEWER_CONFIG, encoding="utf-8")
                self.assert_does_not_block()  # control: the same pull request, judged
                breaks()
                self.assert_blocks()
                self.assertIn("unknown", self.row()["landability_reason"])

    def test_the_acceptance_list_still_binds_every_open_overlap(self) -> None:
        accepted = {
            "repository": self.REPOSITORY, "pull_request": self.NUMBER,
            "merge_base_commit": sha("c"), "head_commit": self.HEAD, "paths": [self.route],
            "disposition": "audited exact-route overlap", "resolution": "pulp-retained",
        }
        for queued in (None, {"id": "MQE_1"}):
            with self.subTest(queued=queued is not None):
                self.set_queue(queued)
                self.assertEqual(self.audit([accepted]), [])
                self.assertEqual(
                    self.audit([accepted | {"head_commit": sha("9")}]),
                    [f"open PR snapshot: live overlap {self.REPOSITORY}#{self.NUMBER} head differs"],
                )
        self.fixture.add_pages(self.REPOSITORY, [])
        self.assertEqual(
            self.audit([accepted]),
            [f"open PR snapshot: accepted overlap {self.REPOSITORY}#{self.NUMBER} is not currently open"],
        )


def live_read_shell() -> str:
    """The workflow's own live re-check and its retry loop, without the collection and the judgment."""
    workflow = (ROOT / ".github/workflows/provenance.yml").read_text(encoding="utf-8")

    def part(start: str, end: str) -> str:
        begin = workflow.index(start)
        return workflow[begin:workflow.index(end, begin) + len(end)]

    return "\n".join((
        part("            read_open_pr_paths() {\n", "\n            }\n"),
        part("            write_live_open_pr_cursor() {\n", "\n            }\n"),
        part("            compare_live_open_prs() {\n", "\n            }\n"),
        part("            live_attempts=3\n", "\n            done\n"),
    ))


# Serves recorded responses: $FAKE_API/<call number of the list>/... for the
# pull request lists, $FAKE_API/<path> for everything else.
FAKE_GH = r"""#!/bin/bash
[[ "$1" == api ]] || exit 9
for argument in "$@"; do case "$argument" in repos/*) path="$argument";; esac; done
case "$path" in
  */pulls\?*)
    echo list >> "$FAKE_API/lists"
    name="${path%%/pulls*}"; name="${name#repos/}"; name="${name//\//__}"
    n=$(( ($(wc -l < "$FAKE_API/lists") + 1) / 2 ))
    while [[ ! -f "$FAKE_API/lists-$n/$name.json" ]]; do n=$((n - 1)); [[ "$n" -gt 0 ]] || exit 8; done
    cat "$FAKE_API/lists-$n/$name.json";;
  */git/ref/heads/main) echo main;;
  *)
    name="$(printf %s "$path" | tr '/?=.' '____')"
    [[ -f "$FAKE_API/$name" ]] || { echo '{"message": "Server Error"}'; exit 1; }
    cat "$FAKE_API/$name";;
esac
"""


class LiveReadTests(unittest.TestCase):
    """Which pull request movements restart the live read, run through the workflow's shell."""

    REPOSITORY = "Generous-Corp/pulp"

    def setUp(self) -> None:
        self.temporary = scratch_dir()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.api = self.root / "api"
        self.api.mkdir()
        self.runner = self.root / "runner"
        self.runner.mkdir()
        matrix = json.loads((ROOT / verifier.MATRIX_PATH).read_text(encoding="utf-8"))
        amendment = json.loads((ROOT / verifier.BOUNDARY_AMENDMENT_PATH).read_text(encoding="utf-8"))
        self.route = min(verifier.routed_open_pr_paths(matrix, amendment)[self.REPOSITORY])
        self.rows = [self.row(4, sha("4"), ["docs/a.md"]), self.row(7, sha("7"), [self.route])]
        binaries = self.root / "bin"
        binaries.mkdir()
        (binaries / "gh").write_text(FAKE_GH, encoding="utf-8")
        (binaries / "sleep").write_text("#!/bin/bash\n", encoding="utf-8")
        for tool in binaries.iterdir():
            tool.chmod(0o755)
        self.path = f"{binaries}:{os.environ['PATH']}"

    @staticmethod
    def row(number: int, head: str, paths: list[str]) -> dict[str, Any]:
        return {"number": number, "base_commit": sha("a"), "merge_base_commit": sha("a"), "head_commit": head,
                "paths": paths, "diff_path_count": len(paths), "landability": "not_landable",
                "landability_reason": "test"}

    def list_at(self, read: int, pulls: list[tuple[int, str]]) -> None:
        """What the live lists return from the `read`-th re-check on."""
        root = self.api / f"lists-{read}"
        write(root / "Generous-Corp__pulp.json", [[pull(number, sha("a"), head) for number, head in pulls]])
        write(root / "Generous-Corp__vellum.json", [])

    def serve_paths(self, head: str, paths: list[str]) -> None:
        def serve(path: str, value: Any) -> None:
            write(self.api / f"repos/{self.REPOSITORY}/{path}".translate(str.maketrans("/?=.", "____")), value)
        serve(f"compare/{sha('a')}...{head}", {"merge_base_commit": {"sha": sha("a")}})
        serve(f"git/commits/{sha('a')}", {"sha": sha("a"), "tree": {"sha": sha("1")}})
        serve(f"git/commits/{head}", {"sha": head, "tree": {"sha": sha("2")}})
        serve(f"git/trees/{sha('1')}?recursive=1", tree([]))
        serve(f"git/trees/{sha('2')}?recursive=1", tree([blob(path, sha("3")) for path in paths]))

    def run_live(self) -> tuple[int, int, str]:
        """Exit code, number of collections, and output. Every attempt collects `self.rows`."""
        snapshot = write(self.root / "collected.json", {
            "schema_version": 3, "kind": "github-open-pull-request-snapshot",
            "unrouted_rows": verifier.UNROUTED_ROWS_NOTE,
            "repositories": [{"repository": self.REPOSITORY, "pulls": self.rows},
                             {"repository": "Generous-Corp/vellum", "pulls": []}],
        })
        script = f"""set -euo pipefail
cd "$GITHUB_WORKSPACE"
open_pr_repositories=(Generous-Corp/pulp Generous-Corp/vellum)
collect_open_pr_snapshot() {{ cp '{snapshot}' "$RUNNER_TEMP/open-pr-snapshot.json"; echo COLLECTED; }}
bind_exact_boundary_pulp_to_live_main() {{ live_pulp_main=main; }}
judge_authority_expansion() {{ echo JUDGED; }}
{live_read_shell()}
"""
        done = subprocess.run(
            ["bash", "-c", script], text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False,
            env={**os.environ, "PATH": self.path, "FAKE_API": str(self.api), "RUNNER_TEMP": str(self.runner),
                 "GITHUB_WORKSPACE": str(ROOT)})
        return done.returncode, done.stdout.count("COLLECTED"), done.stdout

    def assert_reads(self, attempts: int, *, passes: bool = True) -> str:
        code, collected, output = self.run_live()
        self.assertEqual((code == 0, collected), (passes, attempts), output)
        return output

    STILL = [(4, "4"), (7, "7")]

    def still(self, *extra: tuple[int, str], without: int | None = None) -> list[tuple[int, str]]:
        return [(n, sha(h)) for n, h in self.STILL if n != without] + list(extra)

    def test_pull_requests_that_hold_still_need_one_read(self) -> None:
        self.list_at(1, self.still())
        output = self.assert_reads(1)
        self.assertEqual(output.count("JUDGED"), 1)
        self.assertNotIn("reading its paths", output)

    def test_movement_without_an_exact_route_does_not_restart(self) -> None:
        self.serve_paths(sha("5"), ["docs/a.md", "docs/b.md"])
        cases = {
            "push": self.still((4, sha("5")), without=4),
            "opened": self.still((9, sha("5"))),
            "closed": self.still(without=4),
        }
        for read in (1, 2):  # before the judgment, and only after it
            for name, pulls in cases.items():
                with self.subTest(name, read=read):
                    (self.api / "lists").unlink(missing_ok=True)
                    self.list_at(1, self.still())
                    self.list_at(2, self.still())
                    self.list_at(read, pulls)
                    self.assert_reads(1)

    def test_a_push_or_new_pull_request_that_adds_an_exact_route_restarts(self) -> None:
        self.serve_paths(sha("5"), ["docs/a.md", self.route])
        for read in (1, 2):
            for name, pulls in {
                "push": self.still((4, sha("5")), without=4), "opened": self.still((9, sha("5"))),
            }.items():
                with self.subTest(name, read=read):
                    (self.api / "lists").unlink(missing_ok=True)
                    self.list_at(1, self.still())
                    self.list_at(2, self.still())
                    self.list_at(read, pulls)
                    self.list_at(read + 1, self.still())  # the next attempt's snapshot agrees again
                    output = self.assert_reads(2)
                    self.assertIn("now changes an exact route", output)

    def test_a_pull_request_with_an_exact_route_restarts_whatever_it_does(self) -> None:
        self.serve_paths(sha("5"), ["docs/a.md"])  # the push even drops the route
        for name, pulls in {
            "push": self.still((7, sha("5")), without=7), "closed": self.still(without=7),
        }.items():
            with self.subTest(name):
                (self.api / "lists").unlink(missing_ok=True)
                self.list_at(1, pulls)
                self.list_at(2, self.still())
                self.assertIn("changes an exact route and", self.assert_reads(2))

    def test_an_unnoticed_approval_cannot_land_unnoticed(self) -> None:
        # The snapshot read pull request 7, which changes an exact route, as not landable. Its approval and its place in
        # the merge queue come later. The list then shows it as updated, at the same head and base.
        approved = [pull(number, sha("a"), head) for number, head in self.still()]
        approved[1] |= {"updated_at": "2026-12-31T00:00:00Z", "auto_merge": {"merge_method": "merge"}}
        for merged_at in (None, 1, 2):  # never, before the judgment, and while it runs
            with self.subTest(merged_at=merged_at):
                (self.api / "lists").unlink(missing_ok=True)
                for read in (1, 2, 3):
                    self.list_at(read, self.still())
                    write(self.api / f"lists-{read}/Generous-Corp__pulp.json", [approved])
                if merged_at is None:
                    self.assertEqual(self.assert_reads(1).count("JUDGED"), 1)
                    continue
                self.list_at(merged_at, self.still(without=7))
                self.list_at(merged_at + 1, self.still())  # the next attempt's snapshot agrees again
                output = self.assert_reads(2)
                self.assertIn(f"{self.REPOSITORY}#7 changes an exact route and closed", output)
                # The judgment made on the outdated row does not count: it is made again.
                self.assertEqual(output.count("JUDGED"), merged_at)

    def test_a_failed_path_read_restarts_and_never_passes(self) -> None:
        self.list_at(1, self.still((4, sha("5")), without=4))  # no paths served: every read fails
        output = self.assert_reads(3, passes=False)
        self.assertIn("reading its paths failed; it counts as a move", output)
        self.assertNotIn("JUDGED", output)
        self.assertIn("::error::the open PRs changed", output)

    def test_a_partial_path_read_restarts(self) -> None:
        self.serve_paths(sha("5"), ["docs/a.md"])
        self.list_at(1, self.still((4, sha("5")), without=4))
        self.assert_reads(1)  # control: with every read, it passes
        (self.api / f"repos/{self.REPOSITORY}/git/trees/{sha('2')}?recursive=1".translate(
            str.maketrans("/?=.", "____"))).unlink()
        (self.api / "lists").unlink()
        self.assert_reads(3, passes=False)


if __name__ == "__main__":
    unittest.main()
