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


class PullRequestStateTests(unittest.TestCase):
    """Runs on heads that cannot land for a reason other than a HOLD."""

    def test_cancels_a_proof_of_a_head_that_is_no_longer_the_pull_requests_head(self):
        cancelled, out = run([pr_run(1, sha=OPEN)], {}, pulls={1: pull(1, NEWER)})
        self.assertEqual(cancelled, [1])
        self.assertIn("stale head", out)

    def test_cancels_a_proof_of_a_merged_pull_request(self):
        cancelled, out = run([pr_run(1, sha=OPEN)], {},
                             pulls={1: pull(1, OPEN, state="closed", merged=True)})
        self.assertEqual(cancelled, [1])
        self.assertIn("merged pull request", out)

    def test_keeps_the_proof_of_every_reversible_state(self):
        # 1257-r1-f1: closed (unmerged), owner-decision, superseded and PARKED/*
        # can be undone with the same head, so no cancel call is made.
        states = {
            "closed": pull(1, OPEN, state="closed"),
            "owner-decision": pull(1, OPEN, labels=("owner-decision",)),
            "superseded": pull(1, OPEN, labels=("superseded",)),
            "parked": pull(1, OPEN, labels=("ci", "PARKED/upstream")),
        }
        for name, state in states.items():
            with self.subTest(state=name):
                cancelled, _ = run([pr_run(1, sha=OPEN)], {}, pulls={1: state})
                self.assertEqual(cancelled, [])

    def test_a_reopened_or_relabelled_head_still_has_its_proof(self):
        # Reactivation without a push: the proof was never cancelled.
        calls: list[int] = []
        item = pr_run(1, sha=OPEN)
        for state in (pull(1, OPEN, state="closed"), pull(1, OPEN, labels=("superseded",)), pull(1, OPEN)):
            with contextlib.redirect_stdout(io.StringIO()):
                cancel.run(repository=REPO, mode="enforce", api=FakeApi([item], {}, {1: state}),
                           cancel=calls.append)
        self.assertEqual(calls, [])

    def test_a_closed_pull_request_found_by_branch_is_kept(self):
        item = pr_run(1, sha=OPEN, pull_requests=[], head_branch="gone")
        branches = {"Generous-Corp:gone": [{"number": 7}]}
        self.assertEqual(run([item], {}, pulls={7: pull(7, OPEN, state="closed")}, branches=branches)[0], [])

    def test_a_merged_pull_request_with_the_runs_head_is_found_by_branch(self):
        item = pr_run(1, sha=OPEN, pull_requests=[], head_branch="gone")
        branches = {"Generous-Corp:gone": [{"number": 7}]}
        pulls = {7: pull(7, OPEN, state="closed", merged=True)}
        self.assertEqual(run([item], {}, pulls=pulls, branches=branches)[0], [1])

    def test_a_reused_branch_name_does_not_link_a_run_to_another_head(self):
        # 1257-r1-f2: the branch lookup finds one pull request, but its head
        # is not the run's head, so the association is unproven: keep the run.
        item = pr_run(1, sha=OPEN, pull_requests=[], head_branch="reused")
        branches = {"Generous-Corp:reused": [{"number": 7}]}
        for other in (pull(7, NEWER), pull(7, NEWER, state="closed", merged=True)):
            with self.subTest(other=other):
                self.assertEqual(run([item], {}, pulls={7: other}, branches=branches)[0], [])

    def test_run_named_pull_request_still_cancels_on_a_stale_head(self):
        self.assertEqual(run([pr_run(1, sha=OPEN)], {}, pulls={1: pull(1, NEWER)})[0], [1])

    def test_malformed_pull_request_list_aborts_the_pass(self):
        # 1257-r1-f3: a valid entry next to an invalid one, in either source,
        # and a falsy non-list value, cancel nothing, even a held run.
        held = pr_run(9, sha=HELD)
        statuses = {HELD: [hold(HELD)]}
        stale_pulls = {1: pull(1, NEWER)}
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
            with self.subTest(source="pull_requests", case=name):
                cancelled: list[int] = []
                with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()):
                    cancel.run(repository=REPO, mode="enforce",
                               api=FakeApi([held, pr_run(1, sha=OPEN, pull_requests=value)],
                                           statuses, stale_pulls),
                               cancel=cancelled.append)
                self.assertEqual(cancelled, [])
        for name, found in {"no number": [{"number": 1}, {}], "bad number": [{"number": 1}, {"number": 0}],
                            "non-dict": [{"number": 1}, "x"], "non-list": {"number": 1}}.items():
            with self.subTest(source="branch lookup", case=name):
                cancelled = []
                item = pr_run(1, sha=OPEN, pull_requests=[], head_branch="b")
                with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()):
                    cancel.run(repository=REPO, mode="enforce",
                               api=FakeApi([held, item], statuses, stale_pulls,
                                           {"Generous-Corp:b": found}),
                               cancel=cancelled.append)
                self.assertEqual(cancelled, [])

    def test_keeps_the_proof_of_a_current_unlabelled_head(self):
        pulls = {1: pull(1, OPEN, labels=("ci", "parked-not-really"))}
        cancelled, out = run([pr_run(1, sha=OPEN, status="in_progress")], {}, pulls=pulls)
        self.assertEqual(cancelled, [])
        self.assertIn("no unfinished GPU proof", out)

    def test_keeps_a_run_without_exactly_one_pull_request(self):
        none = pr_run(1, sha=OPEN, pull_requests=[], head_branch="orphan")
        two = pr_run(2, sha=OPEN, pull_requests=[], head_branch="reused")
        branches = {"Generous-Corp:reused": [{"number": 8}, {"number": 9}]}
        pulls = {8: pull(8, NEWER, state="closed", merged=True), 9: pull(9, NEWER, state="closed", merged=True)}
        self.assertEqual(run([none, two], {}, pulls=pulls, branches=branches)[0], [])

    def test_never_touches_merge_queue_runs_even_on_a_stale_or_labelled_head(self):
        runs = [pr_run(1, sha=OPEN, event="merge_group"), pr_run(2, sha=OPEN, event="merge_group")]
        pulls = {1: pull(1, NEWER), 2: pull(2, OPEN, state="closed", merged=True)}
        self.assertEqual(run(runs, {}, pulls=pulls)[0], [])

    def test_a_failed_pull_request_read_cancels_nothing_already_chosen(self):
        # Run 1 is stale and would be cancelled; reading run 2's pull request
        # then fails. The list is decided before any cancel, so none is made.
        runs = [pr_run(1, sha=OPEN), pr_run(2, sha=OPEN)]
        pulls = {1: pull(1, NEWER), 2: RuntimeError("HTTP 502")}
        with self.assertRaises(RuntimeError):
            run(runs, {}, pulls=pulls)

    def test_a_malformed_pull_request_cancels_nothing(self):
        runs = [pr_run(1, sha=OPEN), pr_run(2, sha=OPEN)]
        for broken in ({"state": "open", "merged": False}, {"state": "open", "head": {"sha": OPEN}},
                       {"head": {"sha": OPEN}, "merged": False},
                       {"state": "open", "head": {"sha": OPEN}, "merged": "false"}):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                run(runs, {}, pulls={1: pull(1, NEWER), 2: broken})

    def test_main_reports_a_mid_list_error_and_cancels_nothing(self):
        runs = [pr_run(1, sha=OPEN), pr_run(2, sha=OPEN)]
        fake = FakeApi(runs, {}, pulls={1: pull(1, NEWER), 2: RuntimeError("HTTP 502")})
        posts: list[list[str]] = []
        original_api, original_run = cancel.gh_api, cancel.subprocess.run
        cancel.gh_api = fake
        cancel.subprocess.run = lambda args, **_: posts.append(args)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                self.assertEqual(cancel.main(["--repository", REPO, "--mode", "enforce"]), 0)
        finally:
            cancel.gh_api, cancel.subprocess.run = original_api, original_run
        self.assertEqual(posts, [])
        self.assertIn("::warning::", out.getvalue())

    def test_negative_control_the_hold_rule_alone_misses_stale_and_merged_heads(self):
        # held_runs is the selection before pull-request state was read: with
        # no HOLD on either head it keeps both runs that cannot land.
        runs = [pr_run(1, sha=OPEN), pr_run(2, sha=OPEN), pr_run(3, sha=OPEN)]
        pulls = {1: pull(1, NEWER), 2: pull(2, OPEN, state="closed", merged=True), 3: pull(3, OPEN)}
        api = FakeApi(runs, {}, pulls)
        self.assertEqual(cancel.held_runs(api, repository=REPO), [])
        doomed = cancel.doomed_runs(api, repository=REPO)
        self.assertEqual([item["id"] for item, _ in doomed], [1, 2])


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
                      "      pull-requests: read\n      statuses: read\n", job)
        self.assertEqual(code.count("write"), 1)

    def test_enforce_is_opt_in_through_a_repository_variable(self):
        self.assertIn("vars.VELLUM_GPU_HOLD_CANCEL == 'enforce' && 'enforce' || 'shadow'", self.text)


if __name__ == "__main__":
    unittest.main()
