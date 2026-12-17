#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import io
import sys
import unittest
import urllib.parse
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cancel_held_gpu_proofs as cancel  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "gpu-proof-hold-cancel.yml"
REPO = "Generous-Corp/vellum"
HELD = "a" * 40
OPEN = "b" * 40
NEWER = "c" * 40


def pr_run(run_id: int, sha: str = HELD, status: str = "queued", **overrides: Any) -> dict[str, Any]:
    # By default each run belongs to its own pull request, numbered like the run.
    item = {
        "id": run_id, "event": "pull_request", "path": cancel.WORKFLOW_PATH, "status": status,
        "head_sha": sha, "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
        "head_branch": f"topic-{run_id}", "pull_requests": [{"number": run_id}],
    }
    item.update(overrides)
    return item


def pull(number: int, sha: str, state: str = "open", labels: tuple[str, ...] = (),
         merged: bool = False) -> dict[str, Any]:
    return {"number": number, "state": state, "head": {"sha": sha}, "merged": merged,
            "labels": [{"name": name} for name in labels]}


def hold(sha: str) -> dict[str, str]:
    return {"context": "review-verdict", "state": "failure",
            "description": f"a HOLD naming head {sha[:12]} makes it un-approvable (held by r)"}


class FakeApi:
    """Answers the run, status and pull-request reads. A pull request not in
    `pulls` is open, unlabelled, and headed by the run that names it."""

    def __init__(self, runs: list[dict[str, Any]], statuses: dict[str, list[dict[str, str]]],
                 pulls: dict[int, Any] | None = None,
                 branches: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.runs, self.statuses = runs, statuses
        self.pulls, self.branches = pulls or {}, branches or {}

    def __call__(self, path: str) -> Any:
        if "/commits/" in path:
            sha = path.split("/commits/", 1)[1].split("/", 1)[0]
            return self.statuses.get(sha, [])
        if "/pulls?" in path:
            head = urllib.parse.unquote(path.split("head=", 1)[1].split("&", 1)[0])
            return self.branches.get(head, [])
        if "/pulls/" in path:
            number = int(path.rsplit("/", 1)[1])
            answer = self.pulls.get(number)
            if isinstance(answer, Exception):
                raise answer
            if answer is None:
                owner = next(r for r in self.runs
                             if any(p.get("number") == number for p in r.get("pull_requests") or []))
                answer = pull(number, owner["head_sha"])
            return answer
        assert "?event=pull_request&status=" in path
        status = path.split("status=", 1)[1].split("&", 1)[0]
        page = int(path.rsplit("page=", 1)[1])
        matching = [r for r in self.runs if r.get("status") == status]
        return {"workflow_runs": matching[(page - 1) * 100:page * 100]}


def run(runs, statuses, mode="enforce", pulls=None, branches=None) -> tuple[list[int], str]:
    cancelled: list[int] = []
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cancel.run(repository=REPO, mode=mode, api=FakeApi(runs, statuses, pulls, branches),
                   cancel=cancelled.append)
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


class DescopeTests(unittest.TestCase):
    """Only an exact-head HOLD cancels; pull requests are never read."""

    def test_pull_request_state_never_cancels_and_is_never_read(self):
        # Stale head, merged, closed and labelled pull requests: kept, and no
        # pulls/ read is made (GitHub's concurrency cancels a moved head).
        runs = [pr_run(1, sha=OPEN), pr_run(2, sha=OPEN), pr_run(3, sha=OPEN), pr_run(4, sha=OPEN)]
        pulls = {1: pull(1, NEWER), 2: pull(2, OPEN, state="closed", merged=True),
                 3: pull(3, OPEN, state="closed"), 4: pull(4, OPEN, labels=("owner-decision",))}
        api = FakeApi(runs, {}, pulls)
        seen: list[str] = []
        cancelled, out = [], io.StringIO()
        with contextlib.redirect_stdout(out):
            cancel.run(repository=REPO, mode="enforce",
                       api=lambda path: (seen.append(path), api(path))[1], cancel=cancelled.append)
        self.assertEqual(cancelled, [])
        self.assertFalse([path for path in seen if "/pulls" in path])
        self.assertIn("no unfinished GPU proof is on a held head", out.getvalue())

    def test_a_held_head_cancels_whatever_its_pull_request_association(self):
        omitted = pr_run(1)
        del omitted["pull_requests"]
        runs = [omitted, pr_run(2, pull_requests=[]), pr_run(3, pull_requests=[{"number": 8}, {"number": 9}])]
        self.assertEqual(run(runs, {HELD: [hold(HELD)]})[0], [1, 2, 3])

    def test_malformed_pull_request_list_aborts_the_pass(self):
        # A valid entry next to an invalid one, and falsy or non-list values,
        # cancel nothing: not a held run beside it, nor the held run itself.
        statuses = {HELD: [hold(HELD)]}
        bad_lists = {
            "no number": [{"number": 1}, {}],
            "bad number": [{"number": 1}, {"number": "2"}],
            "non-dict": [{"number": 1}, None],
            "bool number": [{"number": 1}, {"number": True}],
            "falsy none": None,
            "falsy zero": 0,
            "falsy empty string": "",
            "falsy empty dict": {},
            "truthy non-list": {"number": 1},
        }
        for name, value in bad_lists.items():
            for label, runs in (
                    ("other run", [pr_run(9, sha=HELD), pr_run(1, sha=OPEN, pull_requests=value)]),
                    ("held run itself", [pr_run(1, sha=HELD, pull_requests=value)])):
                with self.subTest(case=name, on=label):
                    cancelled: list[int] = []
                    with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()):
                        cancel.run(repository=REPO, mode="enforce",
                                   api=FakeApi(runs, statuses), cancel=cancelled.append)
                    self.assertEqual(cancelled, [])

    def test_malformed_run_list_and_status_answers_abort_the_pass(self):
        # Late follow-up: a missing workflow_runs list or a non-list status
        # answer must not read as "nothing to do".
        def aborts(api):
            cancelled: list[int] = []
            with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()):
                cancel.run(repository=REPO, mode="enforce", api=api, cancel=cancelled.append)
            self.assertEqual(cancelled, [])

        good = FakeApi([pr_run(1)], {HELD: [hold(HELD)]})
        for name, answer in {"missing key": {}, "null": {"workflow_runs": None},
                             "dict": {"workflow_runs": {}}, "not an object": []}.items():
            with self.subTest(runs=name):
                aborts(lambda path, answer=answer: answer if "/runs?" in path else good(path))
        for name, answer in {"empty object": {}, "null": None, "string": "x"}.items():
            with self.subTest(statuses=name):
                aborts(lambda path, answer=answer: answer if "/commits/" in path else good(path))

    def test_main_reports_a_malformed_answer_and_cancels_nothing(self):
        posts: list[list[str]] = []
        original_api, original_run = cancel.gh_api, cancel.subprocess.run
        cancel.gh_api = lambda path: {}
        cancel.subprocess.run = lambda args, **_: posts.append(args)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                self.assertEqual(cancel.main(["--repository", REPO, "--mode", "enforce"]), 0)
        finally:
            cancel.gh_api, cancel.subprocess.run = original_api, original_run
        self.assertEqual(posts, [])
        self.assertIn("::warning::", out.getvalue())


class BatchTests(unittest.TestCase):
    def test_a_failed_cancel_is_reported_and_the_batch_continues(self):
        # Note on 1257: one failed cancel stopped the batch.
        calls: list[int] = []

        def flaky(run_id: int) -> None:
            calls.append(run_id)
            if run_id == 1:
                raise RuntimeError("HTTP 502")
            if run_id == 2:
                raise cancel.AlreadyFinished("2")

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            done = cancel.run(repository=REPO, mode="enforce",
                              api=FakeApi([pr_run(1), pr_run(2), pr_run(3)], {HELD: [hold(HELD)]}),
                              cancel=flaky)
        self.assertEqual(calls, [1, 2, 3])
        self.assertEqual(done, [3])
        self.assertIn("::warning::could not cancel run 1", out.getvalue())
        self.assertIn("already finished", out.getvalue())
        self.assertNotIn("::warning::could not cancel run 2", out.getvalue())

    def test_gh_cancel_maps_http_409_to_already_finished(self):
        def post(args, **_):
            raise cancel.subprocess.CalledProcessError(1, args, stderr="gh: Cannot cancel a workflow run (HTTP 409)")
        fake = FakeApi([pr_run(1), pr_run(2)], {HELD: [hold(HELD)]})
        original_api, original_run = cancel.gh_api, cancel.subprocess.run
        cancel.gh_api = fake
        cancel.subprocess.run = post
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                self.assertEqual(cancel.main(["--repository", REPO, "--mode", "enforce"]), 0)
        finally:
            cancel.gh_api, cancel.subprocess.run = original_api, original_run
        self.assertEqual(out.getvalue().count("already finished"), 2)
        self.assertNotIn("::warning::", out.getvalue())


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

    def test_only_the_job_holds_the_write_token(self):
        code = "\n".join(line for line in self.text.splitlines() if not line.lstrip().startswith("#"))
        top, job = code.split("\njobs:\n", 1)
        self.assertIn("\npermissions:\n  contents: read\n\n", top)
        self.assertNotIn("write", top)
        self.assertIn("    permissions:\n      actions: write\n      contents: read\n"
                      "      statuses: read\n", job)
        self.assertEqual(code.count("write"), 1)

    def test_enforce_is_opt_in_through_a_repository_variable(self):
        self.assertIn("vars.VELLUM_GPU_HOLD_CANCEL == 'enforce' && 'enforce' || 'shadow'", self.text)


if __name__ == "__main__":
    unittest.main()
