#!/usr/bin/env python3
"""Tests for the periodic full proof of main: dispatch, yield, report and bisect."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gpu_proof_periodic", Path(__file__).with_name("gpu_proof_periodic.py"))
assert SPEC and SPEC.loader
periodic = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(periodic)

REPO = "Generous-Corp/vellum"
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


def stamp(hours_ago: float) -> str:
    return f"{NOW - timedelta(hours=hours_ago):%Y-%m-%dT%H:%M:%SZ}"


def run(number, *, event="workflow_dispatch", status="completed", conclusion="success", hours_ago=1.0,
        sha=None, actor="github-actions[bot]", branch="main", finished_hours_ago=None):
    return {"id": number, "event": event, "status": status,
            "conclusion": conclusion if status == "completed" else None,
            "head_sha": sha or f"sha{number}", "head_branch": branch, "path": periodic.WORKFLOW_PATH,
            "created_at": stamp(hours_ago), "run_started_at": stamp(hours_ago),
            "updated_at": stamp(finished_hours_ago if finished_hours_ago is not None else max(hours_ago - 1, 0)),
            "html_url": f"https://github.com/{REPO}/actions/runs/{number}", "run_attempt": 1,
            "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
            "triggering_actor": {"login": actor}}


def mac_job(status, name="gpu-macos-arm64"):
    return {"name": name, "status": status, "labels": ["self-hosted", "macOS", "ARM64"]}


class DecideTests(unittest.TestCase):
    def decide(self, backstop, unfinished=(), jobs=None, main_sha="tip", mode="shadow", release_commit=False,
               previous_tick=None):
        return periodic.decide(now=NOW, backstop=periodic.newest_first(list(backstop)),
                               unfinished=list(unfinished), jobs_of=lambda run_id: (jobs or {}).get(run_id, []),
                               main_sha=main_sha, repository=REPO, interval=4 * HOUR, stale=8 * HOUR, mode=mode,
                               release_commit=release_commit, previous_tick=previous_tick)

    def test_a_due_proof_of_a_moved_main_is_dispatched(self) -> None:
        decision = self.decide([run(1, hours_ago=5, sha="old")])
        self.assertTrue(decision["dispatch"], decision)
        self.assertEqual(decision["cancel"], [])

    def test_it_holds_back_for_each_reason(self) -> None:
        last = run(1, hours_ago=5, sha="old")
        for label, kwargs, fragment in (
            ("not due", {"backstop": [run(1, hours_ago=3, sha="old")]}, "not due"),
            ("main has not moved", {"backstop": [last], "main_sha": "old"}, "has not moved"),
            ("main has not moved since the nightly",
             {"backstop": [last, run(2, event="schedule", hours_ago=2, sha="tip")]}, "has not moved"),
            ("a periodic proof is running",
             {"backstop": [last], "unfinished": [run(3, status="in_progress", hours_ago=4.5)]}, "still running"),
            ("a queue proof waits for a Mac",
             {"backstop": [last], "unfinished": [run(4, event="merge_group", status="queued")],
              "jobs": {4: [mac_job("queued")]}}, "merge-queue"),
            ("other proofs wait and the last one is fresh",
             {"backstop": [last], "unfinished": [run(5, event="pull_request", status="queued")],
              "jobs": {5: [mac_job("queued")]}}, "holding back"),
            ("switched off", {"backstop": [last], "mode": "off"}, "off"),
            ("main's tip is a release reconcile", {"backstop": [last], "release_commit": True}, "release-tag"),
        ):
            with self.subTest(case=label):
                decision = self.decide(**kwargs)
                self.assertFalse(decision["dispatch"], decision)
                self.assertIn(fragment, decision["reason"])

    def test_other_waiting_proofs_stop_holding_it_back_once_it_is_stale(self) -> None:
        decision = self.decide([run(1, hours_ago=9, sha="old")],
                               unfinished=[run(5, event="pull_request", status="queued")],
                               jobs={5: [mac_job("queued")]})
        self.assertTrue(decision["dispatch"], decision)
        # A queue proof waiting still wins, however stale.
        decision = self.decide([run(1, hours_ago=30, sha="old")],
                               unfinished=[run(4, event="merge_group", status="queued")],
                               jobs={4: [mac_job("queued")]})
        self.assertFalse(decision["dispatch"])

    def test_a_queue_job_on_a_linux_runner_is_not_waiting_for_a_mac(self) -> None:
        decision = self.decide([run(1, hours_ago=5, sha="old")],
                               unfinished=[run(4, event="merge_group", status="in_progress")],
                               jobs={4: [{"name": "decide", "status": "queued", "labels": ["ubuntu-24.04"]},
                                         mac_job("in_progress")]})
        self.assertTrue(decision["dispatch"], decision)

    def test_a_periodic_proof_yields_its_place_to_a_waiting_queue_proof(self) -> None:
        mine = run(3, status="queued", hours_ago=0.5)
        queue = run(4, event="merge_group", status="queued")
        decision = self.decide([run(1, hours_ago=5)], unfinished=[mine, queue],
                               jobs={3: [mac_job("queued")], 4: [mac_job("queued")]})
        self.assertEqual(decision["cancel"], [3])
        # Once its Mac job runs it finishes; nothing to yield without a waiting queue proof.
        for jobs in ({3: [mac_job("in_progress")], 4: [mac_job("queued")]},
                     {3: [mac_job("queued")], 4: [mac_job("in_progress")]}):
            self.assertEqual(self.decide([run(1, hours_ago=5)], unfinished=[mine, queue], jobs=jobs)["cancel"], [])
        # A person's dispatch and a nightly are never cancelled.
        theirs = run(6, status="queued", actor="someone")
        nightly = run(7, event="schedule", status="queued")
        decision = self.decide([], unfinished=[theirs, nightly, queue],
                               jobs={6: [mac_job("queued")], 7: [mac_job("queued")], 4: [mac_job("queued")]})
        self.assertEqual(decision["cancel"], [])
        self.assertEqual(self.decide([], unfinished=[mine, queue], mode="off",
                                     jobs={3: [mac_job("queued")], 4: [mac_job("queued")]})["cancel"], [])

    def test_a_yielded_proof_does_not_restart_the_interval(self) -> None:
        backstop = [run(2, conclusion="cancelled", hours_ago=1), run(1, hours_ago=5, sha="old")]
        self.assertTrue(self.decide(backstop)["dispatch"])
        # The control: a periodic proof that ran an hour ago does.
        self.assertFalse(self.decide([run(2, conclusion="failure", hours_ago=1), run(1, hours_ago=5, sha="old")])["dispatch"])

    def test_the_first_tick_after_a_failure_asks_for_its_bisect_report(self) -> None:
        failed = run(2, conclusion="failure", hours_ago=7, finished_hours_ago=6)
        before, after = NOW - 6.5 * HOUR, NOW - 5 * HOUR
        # However late the tick: the previous tick ran before the failure finished.
        self.assertEqual(self.decide([failed, run(1, hours_ago=12)], previous_tick=before)["bisect_run"], 2)
        nightly = {**failed, "event": "schedule", "triggering_actor": {"login": "x"}}
        self.assertEqual(self.decide([nightly], previous_tick=before)["bisect_run"], 2)
        # With no earlier tick, only a failure in the last hour.
        self.assertEqual(self.decide([run(2, conclusion="failure", finished_hours_ago=0.5)])["bisect_run"], 2)
        for label, runs, previous in (
            ("an earlier tick already saw it", [failed], after),
            ("no earlier tick and it is old", [failed], None),
            ("a later green run", [run(3, hours_ago=1, finished_hours_ago=0.1), failed], before),
            ("a cancelled run", [run(2, conclusion="cancelled", hours_ago=7, finished_hours_ago=6)], before),
            ("a person's dispatch", [{**failed, "triggering_actor": {"login": "someone"}}], before),
        ):
            with self.subTest(case=label):
                self.assertIsNone(self.decide(runs, previous_tick=previous)["bisect_run"])

    def test_the_previous_tick_is_the_newest_earlier_finished_run(self) -> None:
        ticks = {"workflow_runs": [{"id": 30, "created_at": stamp(0.1), "run_started_at": stamp(0.1)},
                                   {"id": 20, "created_at": stamp(2), "run_started_at": stamp(1.9)},
                                   {"id": 10, "created_at": stamp(5), "run_started_at": stamp(5)}]}
        seen = []
        api = lambda path: seen.append(path) or ticks
        self.assertEqual(periodic.previous_tick(api, REPO, 25), NOW - 1.9 * HOUR)
        self.assertIn("gpu-proof-periodic.yml/runs?status=success", seen[0])
        self.assertEqual(periodic.previous_tick(api, REPO, None), NOW - 0.1 * HOUR)
        self.assertIsNone(periodic.previous_tick(lambda path: {"workflow_runs": []}, REPO, 25))


class TickTests(unittest.TestCase):
    def test_it_dispatches_the_proof_workflow_on_main_with_the_queue_ctest_level(self) -> None:
        posts: list[tuple[str, object]] = []

        def api(path):
            if path.endswith("/commits/main"):
                return {"sha": "tip"}
            if "event=workflow_dispatch" in path:
                return {"workflow_runs": [run(1, hours_ago=5, sha="old")]}
            return {"workflow_runs": [], "jobs": []}

        decision = periodic.tick(repository=REPO, api=api, post=lambda p, b: posts.append((p, b)), now=NOW,
                                 interval_hours=4, stale_hours=8, ctest_parallel="split", mode="shadow")
        self.assertTrue(decision["dispatch"])
        self.assertEqual(posts, [(f"repos/{REPO}/actions/workflows/gpu-macos.yml/dispatches",
                                  {"ref": "main", "inputs": {"ctest_parallel": "split"}})])

    def test_a_nightly_that_failed_only_in_a_release_leg_starts_no_bisect(self) -> None:
        nightly = run(9, event="schedule", conclusion="failure", hours_ago=0.5, sha="tip")
        for proof, bisected in (("success", None), ("failure", 9)):
            def api(path, proof=proof):
                if path.endswith("/commits/main"):
                    return {"sha": "tip"}
                if "/runs/9/jobs" in path:
                    return {"jobs": [{"name": "gpu-macos-arm64", "conclusion": proof},
                                     {"name": "sterile-consumer", "conclusion": "success"},
                                     {"name": "sdk-intel-release", "conclusion": "failure"}]}
                return {"workflow_runs": [dict(nightly)] if "event=schedule" in path else [], "jobs": []}

            decision = periodic.tick(repository=REPO, api=api, post=lambda p, b: None, now=NOW, interval_hours=4,
                                     stale_hours=8, ctest_parallel="split", mode="shadow")
            self.assertEqual(decision["bisect_run"], bisected)
            self.assertEqual(decision["last_green_sha"], None if bisected else "tip")

    def test_it_never_dispatches_on_an_observatory_reconcile(self) -> None:
        posts: list[tuple[str, object]] = []

        def api(path):
            if path.endswith("/commits/main"):
                return {"sha": "tip", "files": [{"filename": periodic.RELEASE_CURSOR}]}
            if "event=workflow_dispatch" in path:
                return {"workflow_runs": [run(1, hours_ago=5, sha="old")]}
            return {"workflow_runs": [], "jobs": []}

        decision = periodic.tick(repository=REPO, api=api, post=lambda p, b: posts.append((p, b)), now=NOW,
                                 interval_hours=4, stale_hours=8, ctest_parallel="split", mode="shadow")
        self.assertFalse(decision["dispatch"])
        self.assertEqual(posts, [])

    def test_it_cancels_by_run_id_and_does_not_dispatch_while_yielding(self) -> None:
        posts: list[tuple[str, object]] = []
        mine, queue = run(3, status="queued", hours_ago=0.5), run(4, event="merge_group", status="queued")

        def api(path):
            if path.endswith("/commits/main"):
                return {"sha": "tip"}
            if "/jobs" in path:
                return {"jobs": [mac_job("queued")]}
            if "status=queued" in path:
                return {"workflow_runs": [mine, queue]}
            if "event=workflow_dispatch" in path:
                return {"workflow_runs": [mine, run(1, hours_ago=5, sha="old")]}
            return {"workflow_runs": []}

        decision = periodic.tick(repository=REPO, api=api, post=lambda p, b: posts.append((p, b)), now=NOW,
                                 interval_hours=4, stale_hours=8, ctest_parallel="split", mode="shadow")
        self.assertEqual(posts, [(f"repos/{REPO}/actions/runs/3/cancel", None)])
        self.assertFalse(decision["dispatch"])


class ReportTests(unittest.TestCase):
    def test_it_counts_only_recent_periodic_runs(self) -> None:
        runs = [run(1, hours_ago=2), run(2, conclusion="failure", hours_ago=6), run(3, hours_ago=24 * 9),
                run(4, event="schedule", conclusion="failure", hours_ago=3), run(5, actor="someone", hours_ago=1)]

        def api(path):
            event = "schedule" if "event=schedule" in path else "workflow_dispatch"
            return {"workflow_runs": [item for item in runs if item["event"] == event]}

        data = periodic.report(repository=REPO, api=api, now=NOW, days=7)
        self.assertEqual([row["id"] for row in data["rows"]], [1, 2])
        self.assertEqual(data["by_conclusion"], {"success": 1, "failure": 1})
        self.assertEqual(data["red_rate"], 0.5)
        self.assertIn("| conclusion |", periodic.report_markdown(data))


class BisectTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = self.scratch.name
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        classifier = Path(self.root, "scripts", "classify_gpu_proof.py")
        classifier.parent.mkdir()
        # A stand-in for the base's classifier: GPU paths are under gpu/.
        classifier.write_text(
            "import sys\n"
            "paths = open(sys.argv[-1], encoding='utf-8').read().split('\\0')\n"
            "print('early' if any(p.startswith('gpu/') for p in paths) else 'cheap')\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "base")
        self.good = self.head()
        self.merges = []
        for number, path in ((11, "docs/a.md"), (12, "gpu/b.cc"), (13, "docs/c.md"), (14, "gpu/d.cc")):
            self.git("checkout", "-q", "-b", f"pr{number}", self.head())
            Path(self.root, path).parent.mkdir(exist_ok=True)
            Path(self.root, path).write_text(str(number), encoding="utf-8")
            self.git("add", ".")
            self.git("commit", "-q", "-m", f"change {number}")
            self.git("checkout", "-q", "main")
            self.git("merge", "-q", "--no-ff", f"pr{number}", "-m",
                     f"Merge pull request #{number} from Generous-Corp/pr{number}")
            self.merges.append(self.head())

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, *args], check=True, capture_output=True, text=True).stdout

    def head(self):
        return self.git("rev-parse", "HEAD").strip()

    def api(self, proven):
        bad = run(9, conclusion="failure", hours_ago=1, sha=self.merges[-1])
        green = run(8, event="schedule", hours_ago=20, sha=self.good)

        def api(path):
            if path.endswith("/runs/9"):
                return bad
            if "event=workflow_dispatch" in path:
                return {"workflow_runs": [bad]}
            if "event=schedule" in path:
                return {"workflow_runs": [green]}
            if "head_sha=" in path:
                sha = path.split("head_sha=")[1].split("&")[0]
                if sha in proven:
                    return {"workflow_runs": [{**run(100 + self.merges.index(sha), event="merge_group", sha=sha)},
                                              run(200, event="push", sha=sha)]}
                return {"workflow_runs": [run(300, event="push", sha=sha)]}
            if "/runs/" in path and path.endswith("/jobs?per_page=100"):
                run_id = int(path.split("/runs/")[1].split("/")[0])
                ran = "success" if 100 <= run_id < 200 else "skipped"
                return {"jobs": [{"name": "gpu-macos-arm64",
                                  "steps": [{"name": periodic.FULL_PROOF_STEP, "conclusion": ran}]}]}
            raise AssertionError(path)
        return api

    def test_it_narrows_to_the_merges_after_the_last_proven_one_and_ranks_gpu_changes(self) -> None:
        data = periodic.bisect(repository=REPO, run_id=9, api=self.api({self.merges[0], self.merges[1]}),
                               git=periodic.git_in(self.root))
        self.assertEqual(data["good"], self.good)
        self.assertEqual([row["sha"] for row in data["proven"]], self.merges[:2])
        self.assertEqual([(row["pr"], row["classifier"]) for row in data["candidates"]],
                         [(13, "cheap"), (14, "early")])
        self.assertEqual(data["suspects"], [self.merges[3]])
        self.assertEqual(sorted(data["order"]), sorted(self.merges[2:]))
        text = periodic.bisect_markdown(data, REPO)
        self.assertIn("#14", text)
        self.assertIn("Report only", text)
        self.assertIn(periodic.BISECT_MARKER.format(9), text)

    def test_a_reused_or_skipped_proof_is_not_evidence(self) -> None:
        # Push runs that only reused a proof leave the full-proof step skipped.
        data = periodic.bisect(repository=REPO, run_id=9, api=self.api(set()), git=periodic.git_in(self.root))
        self.assertEqual(data["proven"], [])
        self.assertEqual(len(data["candidates"]), 4)

    def test_a_failing_commit_that_already_passed_points_at_a_flake(self) -> None:
        data = periodic.bisect(repository=REPO, run_id=9, api=self.api(set(self.merges)),
                               git=periodic.git_in(self.root))
        self.assertEqual(data["candidates"], [])
        self.assertIn("flake", data["note"])

    def test_bisect_order_visits_each_index_once_midpoint_first(self) -> None:
        self.assertEqual(periodic.bisect_order(5), [2, 0, 3, 1, 4])
        for count in range(0, 12):
            self.assertEqual(sorted(periodic.bisect_order(count)), list(range(count)))

    def test_the_report_is_posted_once_on_the_main_proof_issue(self) -> None:
        posts: list[tuple[str, object]] = []
        data = {"run": 9, "run_url": "u", "bad": "b" * 40, "good": "g" * 40, "candidates": [], "proven": [],
                "order": [], "note": "n"}
        issue = [{"number": 5, "title": periodic.ISSUE_TITLE}, {"number": 6, "title": "other"}]
        api = lambda path: issue if "/issues?" in path else []
        self.assertEqual(periodic.post_bisect(REPO, data, api, lambda p, b: posts.append((p, b))),
                         "commented on issue 5")
        already = lambda path: issue if "/issues?" in path else [{"body": periodic.BISECT_MARKER.format(9)}]
        self.assertIn("already", periodic.post_bisect(REPO, data, already, lambda p, b: posts.append((p, b))))
        self.assertEqual(len(posts), 1)
        self.assertIn("no open", periodic.post_bisect(REPO, data, lambda path: [], lambda p, b: posts.append((p, b))))


class WorkflowTests(unittest.TestCase):
    """Text checks, so they run (and fail) without PyYAML too."""

    def setUp(self) -> None:
        path = ROOT / ".github/workflows/gpu-proof-periodic.yml"
        self.assertTrue(path.exists(), "gpu-proof-periodic.yml is missing")
        self.text = path.read_text(encoding="utf-8")
        self.proof = (ROOT / ".github/workflows/gpu-macos.yml").read_text(encoding="utf-8")

    def test_it_dispatches_the_proof_workflow_unchanged_and_never_touches_it(self) -> None:
        self.assertIn("gpu_proof_periodic.py tick", self.text)
        # The input the dispatch passes exists, with the values the script allows.
        self.assertIn("ctest_parallel:", self.proof)
        self.assertIn("options: ['off', 'split', 'on']", self.proof)
        self.assertEqual(periodic.CTEST_PARALLEL, ("off", "split", "on"))
        # The queue's own ctest level when the variable is unset.
        self.assertIn("vars.VELLUM_CTEST_PARALLEL || 'split'", self.text)
        self.assertIn("vars.VELLUM_CTEST_PARALLEL || ((github.event_name == 'pull_request' || "
                      "github.event_name == 'merge_group') && 'split')", self.proof)
        # The evidence step the bisect reads is the full proof's own step.
        self.assertIn(f"- name: {periodic.FULL_PROOF_STEP}\n", self.proof)

    def test_it_runs_only_main_with_the_least_it_needs(self) -> None:
        self.assertIn("cron: '7,37 * * * *'", self.text)
        # Scheduled runs are delayed for hours, so the tick also follows main and the proofs.
        self.assertIn("on:\n  push:\n    branches: [main]\n", self.text)
        self.assertIn("    workflows: [Locked macOS GPU proof]\n    types: [requested, completed]\n", self.text)
        self.assertIn('--self-run-id "$GITHUB_RUN_ID"', self.text)
        self.assertEqual(self.text.count("if: github.ref == 'refs/heads/main'"), 2)
        self.assertIn("permissions:\n  contents: read\n", self.text)
        tick = self.text[self.text.index("  tick:"):self.text.index("  bisect:")]
        bisect = self.text[self.text.index("  bisect:"):]
        self.assertIn("      actions: write\n      contents: read\n", tick)
        self.assertNotIn("issues", tick)
        self.assertIn("      actions: read\n      issues: write\n      contents: read\n", bisect)
        self.assertNotIn("actions: write", bisect)
        self.assertEqual(self.text.count("persist-credentials: false"), 2)
        self.assertIn("vars.VELLUM_GPU_PERIODIC_PROOF == 'off'", self.text)
        self.assertIn("group: gpu-proof-periodic\n  cancel-in-progress: false", self.text)


if __name__ == "__main__":
    unittest.main()
