#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cancel_merged_queue_proofs as cancel  # noqa: E402

REPO = "Generous-Corp/vellum"
TIP = "f" * 40
MERGED = "a" * 40
UNMERGED = "b" * 40


def queue_run(run_id: int, sha: str = MERGED, status: str = "queued", **overrides: Any) -> dict[str, Any]:
    item = {
        "id": run_id,
        "event": "merge_group",
        "path": cancel.WORKFLOW_PATH,
        "status": status,
        "head_sha": sha,
        "head_branch": f"gh-readonly-queue/main/pr-{run_id}-{sha}",
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
    }
    item.update(overrides)
    return item


class FakeApi:
    """Serves runs by status and ancestry by a table of compare results."""

    def __init__(self, runs: list[dict[str, Any]], ancestry: dict[str, str] | None = None) -> None:
        self.runs = runs
        self.ancestry = {MERGED: "ahead", UNMERGED: "diverged", **(ancestry or {})}
        self.paths: list[str] = []

    def __call__(self, path: str) -> dict[str, Any]:
        self.paths.append(path)
        if "/compare/" in path:
            base = path.split("/compare/", 1)[1].split("...", 1)[0]
            assert path.endswith(f"...{TIP}?per_page=1")
            if base not in self.ancestry:
                raise RuntimeError("unknown commit")
            return {"status": self.ancestry[base]}
        assert path.startswith(f"repos/{REPO}/actions/workflows/gpu-macos.yml/runs?event=merge_group&status=")
        status = path.split("status=", 1)[1].split("&", 1)[0]
        page = int(path.rsplit("page=", 1)[1])
        matching = [item for item in self.runs if item.get("status") == status]
        return {"workflow_runs": matching[(page - 1) * 100:page * 100]}


def run(runs: list[dict[str, Any]], api: FakeApi | None = None) -> list[int]:
    cancelled: list[int] = []
    with contextlib.redirect_stdout(io.StringIO()):
        result = cancel.run(repository=REPO, tip=TIP, api=api or FakeApi(runs), cancel=cancelled.append)
    assert result == cancelled
    return cancelled


class CancelTests(unittest.TestCase):
    def test_cancels_unfinished_runs_whose_commit_is_an_ancestor_of_main(self) -> None:
        runs = [queue_run(401, status="queued"), queue_run(402, status="in_progress"),
                queue_run(403, status="waiting"), queue_run(404, status="pending"),
                queue_run(405, status="requested")]
        self.assertEqual(run(runs), [401, 402, 403, 404, 405])

    def test_a_group_that_has_not_merged_is_left_alone(self) -> None:
        for relation in ("diverged", "behind", "identical", "", "unexpected"):
            with self.subTest(relation=relation):
                api = FakeApi([queue_run(410, UNMERGED)], {UNMERGED: relation})
                self.assertEqual(run([], api), [])
        # Control: the same run is cancelled once GitHub reports its commit merged.
        self.assertEqual(run([], FakeApi([queue_run(410, UNMERGED)], {UNMERGED: "ahead"})), [410])

    def test_the_run_on_the_pushed_commit_itself_is_left_alone(self) -> None:
        api = FakeApi([queue_run(420, TIP)], {TIP: "ahead"})
        self.assertEqual(run([], api), [])
        # It is not even compared: identity is decided without a read.
        self.assertFalse([path for path in api.paths if "/compare/" in path])

    def test_runs_that_are_not_queue_proofs_of_this_repository_are_left_alone(self) -> None:
        runs = [
            queue_run(430, event="push"),
            queue_run(431, event="pull_request"),
            queue_run(432, path=".github/workflows/provenance.yml"),
            queue_run(433, repository={"full_name": "someone/vellum"}),
            queue_run(434, head_repository={"full_name": "someone/vellum"}),
            queue_run(435, head_branch="main"),
            queue_run(436, head_branch=f"gh-readonly-queue/other/pr-436-{MERGED}"),
            queue_run(437, head_branch=f"gh-readonly-queue/main/pr-437-{MERGED}-x"),
            queue_run(438, head_branch=None),
            queue_run(439, head_sha="not-a-sha"),
            queue_run(440, head_sha=None),
            queue_run(441, status="completed"),
            queue_run(True),
            queue_run("442"),
            queue_run(0),
        ]
        self.assertEqual(run(runs), [])
        # Control: a genuine merged group among them is cancelled.
        self.assertEqual(run([*runs, queue_run(450)]), [450])

    def test_reads_every_page(self) -> None:
        runs = [queue_run(100 + index, UNMERGED) for index in range(150)] + [queue_run(400)]
        self.assertEqual(run(runs), [400])

    def test_an_error_cancels_nothing_at_all(self) -> None:
        # The second run's comparison fails: the first, already known merged,
        # is not cancelled either, because every read finishes before any cancel.
        api = FakeApi([queue_run(460), queue_run(461, "c" * 40)])
        cancelled: list[int] = []
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError):
            cancel.run(repository=REPO, tip=TIP, api=api, cancel=cancelled.append)
        self.assertEqual(cancelled, [])

    def test_a_tip_that_is_not_a_commit_reads_and_cancels_nothing(self) -> None:
        api = FakeApi([queue_run(470)])
        cancelled: list[int] = []
        with contextlib.redirect_stdout(io.StringIO()):
            cancel.run(repository=REPO, tip="main", api=api, cancel=cancelled.append)
        self.assertEqual((cancelled, api.paths), ([], []))

    def test_main_warns_and_exits_zero_on_an_error(self) -> None:
        original = cancel.gh_api

        def broken(path: str) -> Any:
            raise RuntimeError("API down")

        cancel.gh_api = broken
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cancel.main(["--repository", REPO, "--sha", TIP])
        finally:
            cancel.gh_api = original
        self.assertEqual(code, 0)
        self.assertIn("::warning::could not cancel merged queue proofs: RuntimeError: API down", out.getvalue())


if __name__ == "__main__":
    unittest.main()
