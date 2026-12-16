#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import order_queue_proofs as order  # noqa: E402

REPO = "Generous-Corp/vellum"
BASE = "b" * 40
MID = "c" * 40
TOP = "d" * 40
REF = f"refs/heads/gh-readonly-queue/main/pr-1179-{BASE}"


def runs_path(sha: str) -> str:
    return f"repos/{REPO}/actions/workflows/gpu-macos.yml/runs?event=merge_group&head_sha={sha}&per_page=20"


def jobs_path(run_id: int) -> str:
    return f"repos/{REPO}/actions/runs/{run_id}/jobs?filter=latest&per_page=100"


RUNS, JOBS = runs_path(BASE), jobs_path(77)


def queue_run(run_id: int = 77, head: str = BASE, ahead: str = MID, **overrides: Any) -> dict[str, Any]:
    run = {"id": run_id, "event": "merge_group", "path": order.WORKFLOW_PATH, "status": "in_progress",
           "head_sha": head, "head_branch": f"gh-readonly-queue/main/pr-{run_id}-{ahead}",
           "repository": {"full_name": REPO}}
    run.update(overrides)
    return run


def listed(*runs: dict[str, Any]) -> dict[str, Any]:
    return {"workflow_runs": list(runs)}


def jobs(*entries: tuple[str, str]) -> dict[str, Any]:
    return {"jobs": [{"name": name, "status": status} for name, status in entries]}


def decided(order_step: str, conclusion: str = "success") -> dict[str, Any]:
    """A completed decide whose queue-order step ended `order_step`."""
    return {"jobs": [{"name": "decide", "status": "completed", "conclusion": conclusion,
                      "steps": [{"name": order.ORDER_STEP, "conclusion": order_step}]},
                     {"name": "gpu-macos-arm64", "status": "queued"}]}


class ScriptedApi:
    """Successive answers per path, the last repeating; an Exception is raised.
    Each read advances the clock by `cost` seconds when one is given."""

    def __init__(self, answers: dict[str, list[Any]], clock: Clock | None = None, cost: float = 0) -> None:
        self.answers, self.clock, self.cost = answers, clock, cost
        self.paths: list[str] = []

    def __call__(self, path: str) -> Any:
        self.paths.append(path)
        if self.clock:
            self.clock.now += self.cost
        queue = self.answers[path]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def broken(_base: str) -> bool:
    raise OSError("git is missing")


def wait(api: ScriptedApi, *, ref: str = REF, event_base: str = BASE, landed: Any = False,
         max_wait: float = 600, interval: float = 15, clock: Clock | None = None) -> tuple[str, Clock, str]:
    clock, out = clock or Clock(), io.StringIO()
    if not callable(landed):
        landed = (lambda answer: lambda base: answer)(landed)
    with contextlib.redirect_stdout(out):
        reason = order.wait_for_predecessor(
            api, repository=REPO, ref=ref, event_base=event_base, landed=landed,
            max_wait=max_wait, interval=interval, clock=clock, sleep=clock.sleep)
    return reason, clock, out.getvalue()


class BaseChainTest(unittest.TestCase):
    def test_only_a_queue_ref_names_a_base(self) -> None:
        self.assertEqual(order.queue_base(REF), BASE)
        for ref in ("refs/heads/main", f"refs/heads/gh-readonly-queue/main/pr-0-{BASE}",
                    f"refs/heads/gh-readonly-queue/main/pr-12-{BASE[:39]}",
                    f"refs/heads/gh-readonly-queue/release/pr-12-{BASE}",
                    "refs/pull/12/merge", f"{REF}\n"):
            with self.subTest(ref=ref):
                self.assertIsNone(order.queue_base(ref))


class PredecessorLookupTest(unittest.TestCase):
    def test_finds_the_one_run_whose_head_is_the_base(self) -> None:
        api = ScriptedApi({RUNS: [listed(queue_run())]})
        self.assertEqual(order.predecessor_run(api, repository=REPO, base=BASE)["id"], 77)

    def test_ignores_well_formed_runs_that_are_not_this_workflows_queue_runs(self) -> None:
        strays = [queue_run(1, event="push"), queue_run(2, path=".github/workflows/linux.yml"),
                  queue_run(3, head=MID), queue_run(4, head_branch="main"),
                  queue_run(5, repository={"full_name": "fork/vellum"})]
        api = ScriptedApi({RUNS: [listed(*strays)]})
        self.assertIsNone(order.predecessor_run(api, repository=REPO, base=BASE))

    def test_a_malformed_record_or_two_candidates_are_ambiguous(self) -> None:
        for name, runs in {"two candidates": [queue_run(77), queue_run(78)],
                           "string id": [queue_run("6")], "no branch": [queue_run(head_branch=None)],
                           "not a record": [[]], "no repository": [queue_run(repository=None)]}.items():
            with self.subTest(name), self.assertRaises(order.Ambiguous):
                order.predecessor_run(ScriptedApi({RUNS: [listed(*runs)]}), repository=REPO, base=BASE)

    def test_proof_ahead_counts_as_queued_once_decide_completes_or_the_job_exists(self) -> None:
        cases = {
            "decide running": (jobs(("decide", "in_progress")), "in_progress", False),
            "decide queued": (jobs(("decide", "queued"), ("cancel-destroyed-groups", "completed")),
                              "in_progress", False),
            "decide waited": (decided("success"), "in_progress", True),
            "decide failed before waiting": (decided("skipped", "failure"), "in_progress", True),
            "proof without decide": (jobs(("gpu-macos-arm64", "in_progress")), "in_progress", True),
            "finished without decide": (jobs(), "completed", True),
        }
        for name, (answer, status, expected) in cases.items():
            with self.subTest(name):
                api = ScriptedApi({RUNS: [listed(queue_run(status=status))], JOBS: [answer]})
                ready, _ = order.ahead_queued(api, repository=REPO, base=BASE,
                                              landed=lambda base: False, known={})
                self.assertIs(ready, expected)


class ReportingOnlyChainTest(unittest.TestCase):
    """Three groups: TOP needs a Mac, MID only reports, BASE is right ahead of us."""

    def chain(self, top_jobs: dict[str, Any]) -> ScriptedApi:
        return ScriptedApi({RUNS: [listed(queue_run(77, BASE, MID))], JOBS: [decided("skipped")],
                            runs_path(MID): [listed(queue_run(78, MID, TOP))], jobs_path(78): [top_jobs]})

    def test_an_entry_that_only_reports_passes_the_wait_to_the_one_ahead(self) -> None:
        api = self.chain(jobs(("decide", "in_progress")))
        ready, ahead = order.ahead_queued(api, repository=REPO, base=BASE,
                                          landed=lambda base: False, known={})
        self.assertEqual((ready, ahead), (False, "run 78"))
        api = self.chain(decided("success"))
        self.assertTrue(order.ahead_queued(api, repository=REPO, base=BASE,
                                           landed=lambda base: False, known={})[0])

    def test_an_entry_that_only_reports_behind_main_is_ready(self) -> None:
        api = ScriptedApi({RUNS: [listed(queue_run(77, BASE, MID))], JOBS: [decided("skipped")]})
        self.assertTrue(order.ahead_queued(api, repository=REPO, base=BASE,
                                           landed=lambda base: base == MID, known={})[0])


class BoundedWaitTest(unittest.TestCase):
    def test_the_head_never_waits_or_reads(self) -> None:
        api = ScriptedApi({})
        reason, clock, _ = wait(api, landed=True)
        self.assertEqual((reason, clock.sleeps, api.paths), ("head", [], []))

    def test_waits_until_the_entry_ahead_queues_its_proof(self) -> None:
        api = ScriptedApi({RUNS: [listed(), listed(queue_run())],
                           JOBS: [jobs(("decide", "in_progress")), decided("success")]})
        reason, clock, _ = wait(api)
        self.assertEqual(reason, "ready")
        self.assertEqual(clock.sleeps, [15, 15])
        # The run is looked up until found, then only its jobs are read.
        self.assertEqual(api.paths, [RUNS, RUNS, JOBS, JOBS])

    def test_gives_up_at_the_bound(self) -> None:
        api = ScriptedApi({RUNS: [listed(queue_run())], JOBS: [jobs(("decide", "in_progress"))]})
        reason, clock, out = wait(api, max_wait=60, interval=15)
        self.assertEqual(reason, "timeout")
        self.assertEqual(clock.sleeps, [15, 15, 15, 15])
        self.assertIn("this proof queues now", out)
        # A run ahead that never appears is waited for only until the bound too.
        reason, clock, _ = wait(ScriptedApi({RUNS: [listed()]}), max_wait=30)
        self.assertEqual((reason, clock.now), ("timeout", 30))

    def test_slow_reads_spend_the_budget_and_none_starts_after_it(self) -> None:
        clock = Clock()
        api = ScriptedApi({RUNS: [listed(queue_run(77, BASE, MID))], JOBS: [decided("skipped")],
                           runs_path(MID): [listed(queue_run(78, MID, TOP))],
                           jobs_path(78): [jobs(("decide", "in_progress"))]}, clock=clock, cost=25)
        reason, clock, _ = wait(api, max_wait=60, interval=15, clock=clock)
        self.assertEqual(reason, "timeout")
        # Reads start at 0, 25 and 50; the fourth would start at 75, past the
        # 60-second budget, so it never does, even mid-walk along the chain.
        self.assertEqual(api.paths, [RUNS, JOBS, runs_path(MID)])
        self.assertEqual(clock.sleeps, [])


class FailOpenTest(unittest.TestCase):
    def test_proceeds_at_once_on_anything_unexpected(self) -> None:
        cases = {
            "read error": ({RUNS: [OSError("HTTP 403")]}, {}, "error"),
            "rate limited mid-wait": ({RUNS: [listed(queue_run())],
                                       JOBS: [jobs(("decide", "queued")), RuntimeError("HTTP 429")]},
                                      {}, "error"),
            "run list malformed": ({RUNS: [{"runs": []}]}, {}, "ambiguous"),
            "run record malformed": ({RUNS: [listed(queue_run(status=None))]}, {}, "ambiguous"),
            "job list malformed": ({RUNS: [listed(queue_run())], JOBS: [{"jobs": None}]}, {}, "ambiguous"),
            "two runs ahead": ({RUNS: [listed(queue_run(77), queue_run(78))]}, {}, "ambiguous"),
            "event and ref disagree": ({}, {"event_base": MID}, "ambiguous"),
            "not a queue ref": ({}, {"ref": "refs/heads/main"}, "not-queue-ref"),
            "main check fails": ({}, {"landed": broken}, "error"),
        }
        for name, (answers, overrides, expected) in cases.items():
            with self.subTest(name):
                reason, clock, _ = wait(ScriptedApi(answers), **overrides)
                self.assertEqual(reason, expected)
                self.assertLessEqual(len(clock.sleeps), 1)

    def test_a_git_error_is_not_a_negative_ancestry_answer(self) -> None:
        with self.assertRaises(RuntimeError):
            order.in_main("0" * 40)  # an unknown commit: git exits 128, not 1

    def test_main_always_exits_zero(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(order.main(["--repository", REPO, "--ref", "refs/heads/main"]), 0)


if __name__ == "__main__":
    unittest.main()
