#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cancel_held_gpu_proofs as cancel  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "gpu-proof-hold-cancel.yml"
REPO = "Generous-Corp/vellum"
HELD = "a" * 40
OPEN = "b" * 40


def pr_run(run_id: int, sha: str = HELD, status: str = "queued", **overrides: Any) -> dict[str, Any]:
    item = {
        "id": run_id, "event": "pull_request", "path": cancel.WORKFLOW_PATH, "status": status,
        "head_sha": sha, "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
    }
    item.update(overrides)
    return item


def hold(sha: str) -> dict[str, str]:
    return {"context": "review-verdict", "state": "failure",
            "description": f"a HOLD naming head {sha[:12]} makes it un-approvable (held by r)"}


class FakeApi:
    def __init__(self, runs: list[dict[str, Any]], statuses: dict[str, list[dict[str, str]]]) -> None:
        self.runs, self.statuses = runs, statuses

    def __call__(self, path: str) -> Any:
        if "/commits/" in path:
            sha = path.split("/commits/", 1)[1].split("/", 1)[0]
            return self.statuses.get(sha, [])
        assert "?event=pull_request&status=" in path
        status = path.split("status=", 1)[1].split("&", 1)[0]
        page = int(path.rsplit("page=", 1)[1])
        matching = [r for r in self.runs if r.get("status") == status]
        return {"workflow_runs": matching[(page - 1) * 100:page * 100]}


def run(runs, statuses, mode="enforce") -> tuple[list[int], str]:
    cancelled: list[int] = []
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cancel.run(repository=REPO, mode=mode, api=FakeApi(runs, statuses), cancel=cancelled.append)
    return cancelled, out.getvalue()


class CancelHeldTests(unittest.TestCase):
    def test_cancels_queued_and_running_proofs_of_a_held_head(self):
        cancelled, _ = run([pr_run(1), pr_run(2, status="in_progress"), pr_run(3, sha=OPEN)],
                           {HELD: [hold(HELD)], OPEN: []})
        self.assertEqual(cancelled, [1, 2])

    def test_shadow_mode_only_reports(self):
        cancelled, out = run([pr_run(1)], {HELD: [hold(HELD)]}, mode="shadow")
        self.assertEqual(cancelled, [])
        self.assertIn("would cancel run 1", out)

    def test_only_the_newest_verdict_counts(self):
        approved = {"context": "review-verdict", "state": "success", "description": "approved"}
        self.assertEqual(run([pr_run(1)], {HELD: [approved, hold(HELD)]})[0], [])

    def test_a_hold_must_name_this_head(self):
        self.assertEqual(run([pr_run(1)], {HELD: [hold(OPEN)]})[0], [])

    def test_pending_or_other_contexts_are_not_a_hold(self):
        pending = {"context": "review-verdict", "state": "pending", "description": "awaiting reviewer"}
        other = dict(hold(HELD), context="release-path-review")
        self.assertEqual(run([pr_run(1)], {HELD: [other, pending]})[0], [])

    def test_never_touches_forks_other_events_or_workflows(self):
        runs = [pr_run(1, head_repository={"full_name": "someone/fork"}),
                pr_run(2, event="merge_group"), pr_run(3, path=".github/workflows/linux.yml"),
                pr_run(4, head_sha="not-a-sha")]
        self.assertEqual(run(runs, {HELD: [hold(HELD)]})[0], [])

    def test_an_api_error_cancels_nothing_and_exits_zero(self):
        def broken(path: str) -> Any:
            raise RuntimeError("boom")
        cancel.gh_api, original = broken, cancel.gh_api
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cancel.main(["--repository", REPO, "--mode", "enforce"]), 0)
        finally:
            cancel.gh_api = original


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text()

    def test_runs_the_default_branch_definition_only(self):
        self.assertIn("workflow_run:", self.text)
        self.assertNotIn("pull_request", self.text.split("jobs:", 1)[0])

    def test_no_trigger_can_run_a_branch_copy_with_the_write_token(self):
        # workflow_dispatch (or any push or pull-request event) runs the chosen
        # ref's own definition, which could replace the script it executes.
        triggers = self.text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        names = [line.strip().rstrip(":") for line in triggers.splitlines() if line.startswith("  ") and not line.startswith("   ")]
        self.assertEqual(names, ["workflow_run", "schedule"])
        for forbidden in ("workflow_dispatch", "workflow_call", "push", "pull_request", "repository_dispatch"):
            self.assertNotIn(forbidden, triggers, forbidden)
        self.assertIn("    if: github.ref == 'refs/heads/main'\n", self.text)
        self.assertIn("          ref: main\n          persist-credentials: false\n", self.text)

    def test_enforce_is_opt_in_through_a_repository_variable(self):
        self.assertIn("vars.VELLUM_GPU_HOLD_CANCEL == 'enforce' && 'enforce' || 'shadow'", self.text)


if __name__ == "__main__":
    unittest.main()
