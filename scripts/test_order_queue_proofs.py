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
OTHER = "c" * 40
REF = f"refs/heads/gh-readonly-queue/main/pr-1179-{BASE}"
RUNS = f"repos/{REPO}/actions/workflows/gpu-macos.yml/runs?event=merge_group&head_sha={BASE}&per_page=20"
JOBS = f"repos/{REPO}/actions/runs/77/jobs?filter=latest&per_page=100"


def queue_run(run_id: int = 77, **overrides: Any) -> dict[str, Any]:
    run = {
        "id": run_id,
        "event": "merge_group",
        "path": order.WORKFLOW_PATH,
        "status": "in_progress",
        "head_sha": BASE,
        "head_branch": f"gh-readonly-queue/main/pr-1175-{OTHER}",
        "repository": {"full_name": REPO},
    }
    run.update(overrides)
    return run


class ScriptedApi:
    """Successive answers per path, the last repeating; an Exception is raised."""

    def __init__(self, answers: dict[str, list[Any]]) -> None:
        self.answers = answers
        self.paths: list[str] = []

    def __call__(self, path: str) -> Any:
        self.paths.append(path)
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
         max_wait: float = 600, interval: float = 15) -> tuple[str, Clock, str]:
    clock, out = Clock(), io.StringIO()
    with contextlib.redirect_stdout(out):
        reason = order.wait_for_predecessor(
            api, repository=REPO, ref=ref, event_base=event_base,
            landed=landed if callable(landed) else lambda base: landed,
            max_wait=max_wait, interval=interval, clock=clock, sleep=clock.sleep)
    return reason, clock, out.getvalue()


def jobs(*entries: tuple[str, str]) -> dict[str, Any]:
    return {"jobs": [{"name": name, "status": status} for name, status in entries]}


class BaseChainTest(unittest.TestCase):
    def test_only_a_queue_ref_names_a_base(self) -> None:
        self.assertEqual(order.queue_base(REF), BASE)
        for ref in ("refs/heads/main", f"refs/heads/gh-readonly-queue/main/pr-0-{BASE}",
                    f"refs/heads/gh-readonly-queue/main/pr-12-{BASE[:39]}",
                    f"refs/heads/gh-readonly-queue/release/pr-12-{BASE}",
                    f"refs/pull/12/merge", f"{REF}\n"):
            with self.subTest(ref=ref):
                self.assertIsNone(order.queue_base(ref))


class PredecessorLookupTest(unittest.TestCase):
    def test_finds_the_one_run_whose_head_is_the_base(self) -> None:
        api = ScriptedApi({RUNS: [{"workflow_runs": [queue_run()]}]})
        self.assertEqual(order.predecessor_run(api, repository=REPO, base=BASE)["id"], 77)

    def test_ignores_runs_that_are_not_this_workflows_queue_runs(self) -> None:
        strays = [queue_run(1, event="push"), queue_run(2, path=".github/workflows/linux.yml"),
                  queue_run(3, head_sha=OTHER), queue_run(4, head_branch="main"),
                  queue_run(5, repository={"full_name": "fork/vellum"}), queue_run("6")]
        api = ScriptedApi({RUNS: [{"workflow_runs": strays}]})
        self.assertIsNone(order.predecessor_run(api, repository=REPO, base=BASE))

    def test_two_candidate_runs_are_ambiguous(self) -> None:
        api = ScriptedApi({RUNS: [{"workflow_runs": [queue_run(77), queue_run(78)]}]})
        with self.assertRaises(order.Ambiguous):
            order.predecessor_run(api, repository=REPO, base=BASE)

    def test_proof_ahead_counts_as_queued_once_decide_completes_or_the_job_exists(self) -> None:
        cases = {
            "decide running": (jobs(("decide", "in_progress")), False),
            "decide queued": (jobs(("decide", "queued"), ("cancel-destroyed-groups", "completed")), False),
            "decide done": (jobs(("decide", "completed")), True),
            "proof queued": (jobs(("decide", "completed"), ("gpu-macos-arm64", "queued")), True),
            "proof without decide": (jobs(("gpu-macos-arm64", "in_progress")), True),
        }
        for name, (answer, expected) in cases.items():
            with self.subTest(name):
                api = ScriptedApi({JOBS: [answer]})
                self.assertIs(order.predecessor_queued(api, repository=REPO, run=queue_run()), expected)

    def test_a_finished_run_ahead_needs_no_job_read(self) -> None:
        api = ScriptedApi({})
        self.assertTrue(order.predecessor_queued(api, repository=REPO, run=queue_run(status="completed")))
        self.assertEqual(api.paths, [])


class BoundedWaitTest(unittest.TestCase):
    def test_the_head_never_waits_or_reads(self) -> None:
        api = ScriptedApi({})
        reason, clock, _ = wait(api, landed=True)
        self.assertEqual((reason, clock.sleeps, api.paths), ("head", [], []))

    def test_waits_until_the_entry_ahead_queues_its_proof(self) -> None:
        api = ScriptedApi({RUNS: [{"workflow_runs": []}, {"workflow_runs": [queue_run()]}],
                           JOBS: [jobs(("decide", "in_progress")), jobs(("decide", "completed"))]})
        reason, clock, _ = wait(api)
        self.assertEqual(reason, "ready")
        self.assertEqual(clock.sleeps, [15, 15])
        # The run is looked up until found, then only its jobs are read.
        self.assertEqual(api.paths, [RUNS, RUNS, JOBS, JOBS])

    def test_gives_up_at_the_bound(self) -> None:
        api = ScriptedApi({RUNS: [{"workflow_runs": [queue_run()]}],
                           JOBS: [jobs(("decide", "in_progress"))]})
        reason, clock, out = wait(api, max_wait=60, interval=15)
        self.assertEqual(reason, "timeout")
        self.assertEqual(clock.sleeps, [15, 15, 15, 15])
        self.assertIn("this proof queues now", out)
        # A run ahead that never appears is waited for only until the bound too.
        reason, clock, _ = wait(ScriptedApi({RUNS: [{"workflow_runs": []}]}), max_wait=30)
        self.assertEqual((reason, clock.now), ("timeout", 30))


class FailOpenTest(unittest.TestCase):
    def test_proceeds_at_once_on_anything_unexpected(self) -> None:
        cases = {
            "read error": ({RUNS: [OSError("HTTP 403")]}, {}, "error"),
            "rate limited mid-wait": ({RUNS: [{"workflow_runs": [queue_run()]}],
                                       JOBS: [jobs(("decide", "queued")), RuntimeError("HTTP 429")]},
                                      {}, "error"),
            "run list malformed": ({RUNS: [{"runs": []}]}, {}, "ambiguous"),
            "job list malformed": ({RUNS: [{"workflow_runs": [queue_run()]}], JOBS: [{"jobs": None}]},
                                   {}, "ambiguous"),
            "two runs ahead": ({RUNS: [{"workflow_runs": [queue_run(77), queue_run(78)]}]}, {}, "ambiguous"),
            "event and ref disagree": ({}, {"event_base": OTHER}, "ambiguous"),
            "not a queue ref": ({}, {"ref": "refs/heads/main"}, "not-queue-ref"),
            "main check fails": ({}, {"landed": broken}, "error"),
        }
        for name, (answers, overrides, expected) in cases.items():
            with self.subTest(name):
                api = ScriptedApi(answers)
                reason, clock, _ = wait(api, **overrides)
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
