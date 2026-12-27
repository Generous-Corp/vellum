#!/usr/bin/env python3
"""Tests for the cheap lane's one retry and its three alarms."""

from __future__ import annotations

import glob
import importlib.util
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import yaml
except ImportError:  # the isolated lane has no PyYAML
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gpu_proof_guard", Path(__file__).with_name("gpu_proof_guard.py"))
assert SPEC and SPEC.loader
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)

REPO = "Generous-Corp/vellum"
FAILED_STEP = {"steps": [{"name": "Run native, capture, and sterile-consumer tests", "conclusion": "failure"}]}
NETWORK = "pulp-view-audio-archive: cannot download SHA256SUMS: <urlopen error timed out>\n##[error]Process completed with exit code 1.\n"
REAL = "FAIL: test_x (m.T)\nAssertionError: 1 != 2\n##[error]Process completed with exit code 1.\n"


def run(**overrides):
    base = {"path": guard.WORKFLOW_PATH, "event": "merge_group", "conclusion": "failure", "run_attempt": 1,
            "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}}
    return {**base, **overrides}


class RetryTests(unittest.TestCase):
    def attempt(self, run_json, jobs, logs):
        posted: list[str] = []

        def api(path):
            return {"jobs": jobs} if path.endswith("/jobs?per_page=100") else run_json

        outcome = guard.retry(repository=REPO, run_id=9, api=api, text=lambda path: logs[path.split("/")[-2]],
                              post=lambda path, payload: posted.append(path))
        return outcome, posted

    def test_a_run_whose_jobs_all_failed_on_infrastructure_is_retried_once(self) -> None:
        jobs = [{"id": 1, "name": "gpu-macos-arm64", "conclusion": "failure", **FAILED_STEP}]
        outcome, posted = self.attempt(run(), jobs, {"1": NETWORK})
        self.assertTrue(outcome.startswith("retried"), outcome)
        self.assertEqual(posted, [f"repos/{REPO}/actions/runs/9/rerun-failed-jobs"])

    def test_a_job_that_lost_its_runner_is_infrastructure(self) -> None:
        jobs = [{"id": 1, "name": "gpu-macos-arm64", "conclusion": "failure", "steps": [{"conclusion": "success"}]}]
        self.assertTrue(self.attempt(run(), jobs, {"1": ""})[0].startswith("retried"))

    def test_nothing_else_is_retried(self) -> None:
        good = [{"id": 1, "name": "gpu-macos-arm64", "conclusion": "failure", **FAILED_STEP}]
        for label, run_json, jobs, logs in (
            ("a real failure", run(), good, {"1": REAL}),
            ("one real failure among infrastructure failures", run(),
             [*good, {"id": 2, "name": "sterile-consumer", "conclusion": "failure", **FAILED_STEP}],
             {"1": NETWORK, "2": REAL}),
            ("a real defect that also mentions the network", run(), good, {"1": NETWORK.replace("##[error]", REAL)}),
            ("a second attempt", run(run_attempt=2), good, {"1": NETWORK}),
            ("a push", run(event="push"), good, {"1": NETWORK}),
            ("a fork", run(head_repository={"full_name": "x/y"}), good, {"1": NETWORK}),
            ("another workflow", run(path=".github/workflows/other.yml"), good, {"1": NETWORK}),
            ("a cancelled run", run(conclusion="cancelled"), good, {"1": NETWORK}),
            ("no failed job", run(), [], {}),
        ):
            with self.subTest(case=label):
                outcome, posted = self.attempt(run_json, jobs, logs)
                self.assertTrue(outcome.startswith("declined"), outcome)
                self.assertEqual(posted, [])

    def test_a_failed_helper_job_does_not_decline_the_retry(self) -> None:
        # decide is continue-on-error and changes nothing a proof concludes;
        # its own failure must not make an infrastructure retry look like a
        # failure on the change.
        jobs = [{"id": 1, "name": "gpu-macos-arm64", "conclusion": "failure", **FAILED_STEP},
                {"id": 2, "name": "decide", "conclusion": "failure", **FAILED_STEP}]
        outcome, posted = self.attempt(run(), jobs, {"1": NETWORK, "2": REAL})
        self.assertTrue(outcome.startswith("retried: 1 "), outcome)
        self.assertEqual(posted, [f"repos/{REPO}/actions/runs/9/rerun-failed-jobs"])
        # A failed helper alone is no failed proof job.
        outcome, posted = self.attempt(run(), jobs[1:], {"2": NETWORK})
        self.assertTrue(outcome.startswith("declined: no failed job"), outcome)
        self.assertEqual(posted, [])

    def test_an_unreadable_log_is_not_evidence(self) -> None:
        jobs = [{"id": 1, "name": "gpu-macos-arm64", "conclusion": "failure", **FAILED_STEP}]
        outcome, posted = self.attempt(run(), jobs, {})
        self.assertTrue(outcome.startswith("declined"), outcome)
        self.assertEqual(posted, [])

    def test_the_week_of_real_failures_has_three_infrastructure_logs_and_no_false_positive(self) -> None:
        # Logs of the 28 failed pull-request proofs (11-08 to 11-15) are kept outside the
        # repository; when present, exactly the three network failures must classify as infrastructure.
        logs = sorted(glob.glob(os.environ.get("VELLUM_PRGPU_LOGS", "") + "/*.log"))
        if not logs:
            self.skipTest("set VELLUM_PRGPU_LOGS to the directory of failed-proof logs")
        found = {os.path.basename(path)[:-4] for path in logs
                 if guard.is_infrastructure_failure(
                     FAILED_STEP, Path(path).read_text(encoding="utf-8", errors="replace"))}
        self.assertEqual(found, {"11120fb", "3abbba4", "e8babd7"})


def queue_run(number, conclusion):
    return {"id": number, "conclusion": conclusion, "path": guard.WORKFLOW_PATH}


class AlarmTests(unittest.TestCase):
    def evaluate(self, queue, main=(), jobs=None):
        return guard.evaluate(queue, list(main), lambda run_id: (jobs or {}).get(run_id, []))

    def test_a_quiet_day_raises_nothing(self) -> None:
        queue = [queue_run(n, "success") for n in range(1, 12)] + [queue_run(20, "cancelled")]
        self.assertEqual(self.evaluate(queue)["alarms"], [])

    def test_more_than_one_ejection_a_day_alarms(self) -> None:
        queue = [queue_run(n, "success") for n in range(1, 40)]
        self.assertEqual(self.evaluate(queue + [queue_run(50, "failure")])["alarms"], [])
        self.assertTrue(self.evaluate(queue + [queue_run(50, "failure"), queue_run(51, "failure")])["alarms"])

    def test_one_failure_in_ten_is_the_limit(self) -> None:
        nine = [queue_run(n, "success") for n in range(1, 10)]
        self.assertEqual(self.evaluate(nine + [queue_run(50, "failure")])["alarms"], [])
        report = self.evaluate(nine[:8] + [queue_run(50, "failure")])
        self.assertTrue(any("1 in 10" in line for line in report["alarms"]), report)
        # Too few runs to say anything about a rate.
        self.assertEqual(self.evaluate([queue_run(1, "success"), queue_run(2, "failure")])["alarms"],
                         [])

    def test_any_gpu_only_failure_alarms_on_its_own(self) -> None:
        queue = [queue_run(n, "success") for n in range(1, 40)] + [queue_run(50, "failure")]
        gpu = {50: [{"name": "gpu-macos-arm64", "conclusion": "failure", **FAILED_STEP}]}
        report = self.evaluate(queue, jobs=gpu)
        self.assertEqual(len(report["gpu_only_escapes"]), 1)
        self.assertTrue(report["alarms"])
        cheap = {50: [{"name": "gpu-macos-arm64", "conclusion": "failure",
                       "steps": [{"name": "Run the pr-fast tests", "conclusion": "failure"}]}]}
        self.assertEqual(self.evaluate(queue, jobs=cheap)["alarms"], [])
        sterile = {50: [{"name": "sterile-consumer", "conclusion": "failure", "steps": []}]}
        self.assertTrue(self.evaluate(queue, jobs=sterile)["gpu_only_escapes"])
        # A failed push to main is an escape too.
        main = [queue_run(60, "failure")]
        self.assertTrue(self.evaluate(queue[:-1], main=main, jobs={60: gpu[50]})["gpu_only_escapes"])

    def test_queue_failure_is_neutral_when_main_reported_the_same_failure(self) -> None:
        queue = [queue_run(n, "success") for n in range(1, 10)] + [queue_run(50, "failure")]
        failed = [{"name": "sterile-consumer", "conclusion": "failure", "steps": []}]
        report = self.evaluate(queue, main=[queue_run(60, "failure")],
                               jobs={50: failed, 60: failed})
        self.assertEqual(report["gpu_only_escapes"], ["run 60: sterile-consumer"])
        self.assertEqual(report["alarms"], ["a GPU-only failure reached the queue or main: run 60: sterile-consumer"])

    def test_a_main_failure_that_is_not_gpu_only_does_not_hide_a_queue_escape(self) -> None:
        queue = [queue_run(n, "success") for n in range(1, 10)] + [queue_run(50, "failure")]
        cheap = [{"name": "gpu-macos-arm64", "conclusion": "failure",
                  "steps": [{"name": "Run the pr-fast tests", "conclusion": "failure"}]}]
        gpu = [{"name": "gpu-macos-arm64", "conclusion": "failure", **FAILED_STEP}]
        report = self.evaluate(queue, main=[queue_run(60, "failure")], jobs={50: gpu, 60: cheap})
        self.assertEqual(len(report["gpu_only_escapes"]), 1)
        self.assertTrue(report["gpu_only_escapes"][0].startswith("run 50:"))

    def test_repeated_main_breaks_emit_one_alert_per_failure(self) -> None:
        queue = [queue_run(n, "success") for n in range(1, 10)]
        failed = [{"name": "sterile-consumer", "conclusion": "failure", "steps": []}]
        main = [queue_run(60, "failure"), queue_run(61, "failure")]
        report = self.evaluate(queue, main=main, jobs={60: failed, 61: failed})
        self.assertEqual(report["gpu_only_escapes"], ["run 60: sterile-consumer"])

    def test_different_gpu_only_steps_on_main_are_each_reported(self) -> None:
        queue = [queue_run(n, "success") for n in range(1, 10)]
        first = [{"name": "gpu-macos-arm64", "conclusion": "failure", **FAILED_STEP}]
        other = [{"name": "sterile-consumer", "conclusion": "failure", "steps": []}]
        report = self.evaluate(queue, main=[queue_run(60, "failure"), queue_run(61, "failure")],
                               jobs={60: first, 61: other})
        self.assertEqual(len(report["gpu_only_escapes"]), 2)

    STOPPED = {"name": "gpu-macos-arm64", "conclusion": "failure",
               "steps": [{"name": guard.DESTROYED_GROUP_STEP, "conclusion": "failure"}]}

    def test_a_proof_stopped_for_a_destroyed_group_is_counted_apart_from_ejections(self) -> None:
        queue = [queue_run(n, "success") for n in range(1, 9)] + [queue_run(50, "failure"),
                                                                 queue_run(51, "failure")]
        report = self.evaluate(queue, jobs={50: [self.STOPPED], 51: [self.STOPPED]})
        self.assertEqual((report["queue_runs"], report["ejected"], report["stopped"], report["alarms"]),
                         (8, 0, 2, []))
        # The control: the same runs failing at any other step are ejections.
        other = {"name": "gpu-macos-arm64", "conclusion": "failure",
                 "steps": [{"name": "Run the pr-fast tests", "conclusion": "failure"}]}
        report = self.evaluate(queue, jobs={50: [other], 51: [other]})
        self.assertEqual((report["ejected"], report["stopped"]), (2, 0))
        self.assertTrue(report["alarms"])
        # A run that also failed at another step, or in another job, is still an ejection.
        both = {**self.STOPPED, "steps": [*self.STOPPED["steps"],
                                          {"name": "Run the pr-fast tests", "conclusion": "failure"}]}
        self.assertEqual(self.evaluate(queue, jobs={50: [self.STOPPED], 51: [both]})["ejected"], 1)
        decide = {"name": "decide", "conclusion": "failure", "steps": []}
        self.assertEqual(self.evaluate(queue, jobs={50: [self.STOPPED, decide], 51: [self.STOPPED]})["ejected"], 1)

    def test_more_stops_than_the_limit_alarm(self) -> None:
        queue = [queue_run(n, "success") for n in range(1, 20)]
        limit = guard.STOPPED_LIMIT
        stops = [queue_run(100 + n, "failure") for n in range(limit + 1)]
        jobs = {run["id"]: [self.STOPPED] for run in stops}
        self.assertEqual(self.evaluate(queue + stops[:limit], jobs=jobs)["alarms"], [])
        report = self.evaluate(queue + stops, jobs=jobs)
        self.assertEqual(report["stopped"], limit + 1)
        self.assertTrue(any("stopped as destroyed merge groups" in line for line in report["alarms"]), report)

    @unittest.skipIf(yaml is None, "PyYAML is not installed")
    def test_the_gpu_only_steps_exist_in_the_workflow(self) -> None:
        workflow = yaml.safe_load((ROOT / ".github/workflows/gpu-macos.yml").read_text(encoding="utf-8"))
        names = {step["name"] for job in workflow["jobs"].values() for step in job["steps"]}
        self.assertEqual(sorted(guard.GPU_ONLY_STEPS - names), [])
        self.assertIn(guard.DESTROYED_GROUP_STEP, names)
        self.assertTrue(guard.GPU_ONLY_JOBS <= set(workflow["jobs"]))
        # None of them is a step the cheap lane runs.
        cheap = {"Verify the exact release source contract", "Build the cheap pull-request slice",
                 "Run the pr-fast tests"}
        self.assertEqual(sorted(guard.GPU_ONLY_STEPS & cheap), [])

    def test_the_tracking_issue_opens_updates_and_closes(self) -> None:
        posts: list[tuple[str, dict | None]] = []
        report = {"alarms": ["2 queue entries were ejected"], "ejected": 2}
        record = lambda path, payload: posts.append((path, payload))
        self.assertEqual(guard.sync_issue(REPO, report, lambda p: [], record), "opened an issue")
        self.assertEqual(posts[-1][0], f"repos/{REPO}/issues")
        existing = [{"number": 7, "title": guard.ISSUE_TITLE}, {"number": 8, "title": "other"},
                    {"number": 9, "title": guard.ISSUE_TITLE, "pull_request": {"url": "x"}}]
        self.assertEqual(guard.sync_issue(REPO, report, lambda p: existing, record), "updated issue 7")
        self.assertTrue(posts[-1][0].endswith("/issues/7/comments"))
        self.assertIn("no alarms", guard.sync_issue(REPO, {"alarms": []}, lambda p: existing, record))
        self.assertEqual(posts[-1], (f"repos/{REPO}/issues/7", {"state": "closed", "state_reason": "completed"}))

    def test_the_window_reads_only_recent_runs_of_this_workflow(self) -> None:
        seen: list[str] = []

        def api(path):
            seen.append(path)
            return {"workflow_runs": [queue_run(1, "success"), {**queue_run(2, "failure"), "path": "other"}]}

        report = guard.alarms(repository=REPO, hours=24, api=api,
                              now=datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(report["queue_runs"], 1)
        self.assertTrue(any("created=%3E%3D2026-11-15T12:00:00Z" in path for path in seen), seen)


@unittest.skipIf(yaml is None, "PyYAML is not installed")
class GuardWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = yaml.safe_load((ROOT / ".github/workflows/gpu-proof-guard.yml").read_text(encoding="utf-8"))

    def test_the_retry_job_is_gated_to_a_first_failed_attempt_of_this_repository(self) -> None:
        condition = self.workflow["jobs"]["retry-infrastructure-failure"]["if"]
        for fragment in ("conclusion == 'failure'", "run_attempt == 1", "'pull_request'", "'merge_group'",
                         "head_repository.full_name == github.repository"):
            self.assertIn(fragment, condition)
        self.assertEqual(self.workflow["jobs"]["retry-infrastructure-failure"]["permissions"],
                         {"actions": "write", "contents": "read"})
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})

    def test_the_alarm_job_cannot_rerun_or_cancel_anything(self) -> None:
        permissions = self.workflow["jobs"]["alarms"]["permissions"]
        self.assertEqual(permissions, {"actions": "read", "issues": "write", "contents": "read"})
        triggers = self.workflow.get("on") or self.workflow.get(True)
        self.assertIn("schedule", triggers)
        self.assertEqual(triggers["workflow_run"]["workflows"], ["Locked macOS GPU proof"])


NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def main_run(number, conclusion, *, hours_ago, sha=None, event="schedule", status="completed",
             actor="github-actions[bot]", branch="main"):
    created = NOW - timedelta(hours=hours_ago)
    return {"id": number, "conclusion": conclusion if status == "completed" else None, "status": status,
            "event": event, "head_branch": branch, "head_sha": sha or f"sha{number}",
            "path": guard.WORKFLOW_PATH, "created_at": f"{created:%Y-%m-%dT%H:%M:%SZ}",
            "html_url": f"https://github.com/{REPO}/actions/runs/{number}",
            "head_repository": {"full_name": REPO}, "triggering_actor": {"login": actor}}


class MainProofTests(unittest.TestCase):
    def evaluate(self, runs, gap=30):
        return guard.evaluate_main_proof(runs, repository=REPO, now=NOW, max_gap_hours=gap)

    def test_a_green_nightly_within_the_window_raises_nothing(self) -> None:
        report = self.evaluate([main_run(2, "success", hours_ago=3), main_run(1, "failure", hours_ago=27)])
        self.assertEqual(report["alarms"], [])
        self.assertIsNone(report["bad_range"])

    def test_a_failed_cancelled_or_timed_out_nightly_alarms_with_the_bad_range(self) -> None:
        for conclusion in ("failure", "cancelled", "timed_out", "startup_failure"):
            with self.subTest(conclusion=conclusion):
                runs = [main_run(3, conclusion, hours_ago=2, sha="bbb"), main_run(2, "failure", hours_ago=26, sha="aaa"),
                        main_run(1, "success", hours_ago=50, sha="ggg")]
                report = self.evaluate(runs)
                self.assertEqual(len(report["alarms"]), 1, report)
                self.assertIn(conclusion, report["alarms"][0])
                self.assertEqual(report["first_bad_sha"], "aaa")
                self.assertEqual(report["bad_range"], f"https://github.com/{REPO}/compare/ggg...aaa")
                self.assertEqual([run["id"] for run in report["failing_runs"]], [3, 2])

    def test_no_run_in_the_window_alarms_even_when_the_last_one_passed(self) -> None:
        report = self.evaluate([main_run(1, "success", hours_ago=31)])
        self.assertEqual(len(report["alarms"]), 1)
        self.assertIn("no full proof of main started", report["alarms"][0])
        self.assertTrue(self.evaluate([])["alarms"])
        # A periodic proof that yielded its Mac never ran: the gap still counts.
        self.assertTrue(self.evaluate([main_run(2, "cancelled", hours_ago=1, event="workflow_dispatch"),
                                       main_run(1, "success", hours_ago=40)])["alarms"])
        # A run still in progress counts as started.
        self.assertEqual(self.evaluate([main_run(2, None, hours_ago=1, status="in_progress"),
                                        main_run(1, "success", hours_ago=31)])["alarms"], [])

    def test_only_backstop_runs_count(self) -> None:
        green = main_run(1, "success", hours_ago=2)
        for label, other in (
            ("a person's dispatch", main_run(5, "failure", hours_ago=1, event="workflow_dispatch", actor="someone")),
            ("a push", main_run(5, "failure", hours_ago=1, event="push")),
            ("another branch", main_run(5, "failure", hours_ago=1, branch="dry-run/v1")),
            ("a fork", {**main_run(5, "failure", hours_ago=1), "head_repository": {"full_name": "x/y"}}),
            ("another workflow", {**main_run(5, "failure", hours_ago=1), "path": "other.yml"}),
            ("a periodic proof that yielded its Mac",
             main_run(5, "cancelled", hours_ago=1, event="workflow_dispatch")),
        ):
            with self.subTest(case=label):
                self.assertEqual(self.evaluate([green, other])["alarms"], [])
        # The control: the bot's own dispatch is a backstop run, and its failure alarms.
        bot = main_run(5, "failure", hours_ago=1, event="workflow_dispatch")
        self.assertTrue(self.evaluate([green, bot])["alarms"])

    def test_a_green_pull_request_cannot_clear_a_failed_main_proof(self) -> None:
        report = self.evaluate([main_run(2, "success", hours_ago=1, event="pull_request"),
                                main_run(1, "failure", hours_ago=2)])
        self.assertEqual(report["latest_run"], 1)
        self.assertTrue(report["alarms"])

    def test_the_issue_opens_comments_once_per_new_bad_run_and_closes_on_green(self) -> None:
        posts, patches = [], []
        post = lambda path, payload: posts.append((path, payload))
        patch = lambda path, payload: patches.append((path, payload))
        bad = self.evaluate([main_run(2, "failure", hours_ago=1, sha="bbb"), main_run(1, "success", hours_ago=25, sha="ggg")])
        self.assertEqual(guard.sync_main_proof_issue(REPO, bad, lambda p: [], post, patch), "opened an issue")
        self.assertEqual(posts[-1][0], f"repos/{REPO}/issues")
        self.assertEqual(posts[-1][1]["title"], guard.MAIN_PROOF_ISSUE_TITLE)
        body = posts[-1][1]["body"]
        for fragment in ("runs/2", "compare/ggg...bbb", "Last green", "<!-- main-proof-run: 2 failed -->"):
            self.assertIn(fragment, body)
        open_issue = [{"number": 7, "title": guard.MAIN_PROOF_ISSUE_TITLE, "body": body},
                      {"number": 9, "title": guard.MAIN_PROOF_ISSUE_TITLE, "body": ""},
                      {"number": 8, "title": guard.ISSUE_TITLE, "body": ""}]
        posts.clear()
        # The same bad run again: the body is refreshed, nobody is notified, the duplicate closes.
        self.assertEqual(guard.sync_main_proof_issue(REPO, bad, lambda p: open_issue, post, patch), "updated issue 7")
        self.assertEqual(posts, [])
        self.assertIn((f"repos/{REPO}/issues/9", {"state": "closed", "state_reason": "not_planned"}), patches)
        # A newer bad run comments.
        worse = self.evaluate([main_run(3, "failure", hours_ago=0.5), main_run(2, "failure", hours_ago=1, sha="bbb"),
                               main_run(1, "success", hours_ago=25, sha="ggg")])
        self.assertIn("commented", guard.sync_main_proof_issue(REPO, worse, lambda p: open_issue[:1], post, patch))
        self.assertEqual(posts[-1][0], f"repos/{REPO}/issues/7/comments")
        # A green run closes it, and never touches the cheap-lane alarm issue.
        patches.clear()
        healthy = self.evaluate([main_run(4, "success", hours_ago=0.2), main_run(3, "failure", hours_ago=0.5)])
        outcome = guard.sync_main_proof_issue(REPO, healthy, lambda p: open_issue[::2], post, patch)
        self.assertEqual(outcome, "main proof healthy; closed issue 7")
        self.assertEqual(patches, [(f"repos/{REPO}/issues/7", {"state": "closed", "state_reason": "completed"})])

    def test_its_issue_is_not_the_cheap_lane_alarm_issue(self) -> None:
        # sync_issue closes every open issue titled ISSUE_TITLE when the
        # cheap-lane alarms clear; sharing it would close this one silently.
        self.assertNotEqual(guard.MAIN_PROOF_ISSUE_TITLE, guard.ISSUE_TITLE)

    def test_it_reads_scheduled_and_dispatched_runs_of_main(self) -> None:
        seen: list[str] = []

        def api(path):
            seen.append(path)
            return {"workflow_runs": [main_run(1, "success", hours_ago=2)] if "schedule" in path else []}

        self.assertEqual(guard.main_proof(repository=REPO, max_gap_hours=30, api=api, now=NOW)["alarms"], [])
        self.assertEqual(len(seen), 2)
        self.assertTrue(all("branch=main" in path and guard.WORKFLOW_FILE in path for path in seen), seen)


def nightly_jobs(*failed, step=None, **conclusions):
    """A nightly's jobs: the proof and the Intel leg, green but for `failed`."""
    names = {"gpu-macos-arm64": "success", "sterile-consumer": "success", "sdk-intel-release": "success",
             **dict.fromkeys(failed, "failure"), **{key.replace("_", "-"): value for key, value in conclusions.items()}}
    return [{"name": name, "conclusion": conclusion, "steps": [
        {"name": "Check out", "conclusion": "success"}, {"name": step or "Run it", "conclusion": conclusion}]}
        for name, conclusion in names.items()]


class NightlyVerdictTests(unittest.TestCase):
    """One failure, one issue: release-watchdog.yml reports the release legs and the reproducibility step."""

    CASES = (
        (nightly_jobs("sdk-intel-release"), "success"),
        (nightly_jobs("gpu-macos-arm64", step=guard.REPRODUCIBLE_STEP, sterile_consumer="skipped"), "neutral"),
        (nightly_jobs("gpu-macos-arm64", "sdk-intel-release", step=guard.REPRODUCIBLE_STEP,
                      sterile_consumer="skipped"), "neutral"),
        (nightly_jobs("gpu-macos-arm64", sterile_consumer="skipped"), None),
        (nightly_jobs("gpu-macos-arm64", "sdk-intel-release", sterile_consumer="skipped"), None),
        (nightly_jobs("sterile-consumer", "sdk-intel-release"), None),
        (nightly_jobs("sdk-intel-release", sterile_consumer="skipped"), None),
        # A failed job that is neither a leg nor the proof is not the watchdog's.
        (nightly_jobs("sdk-intel-release", other="failure"), None),
        (nightly_jobs("gpu-macos-arm64", step=guard.REPRODUCIBLE_STEP, sterile_consumer="skipped", other="failure"),
         None),
        (nightly_jobs(), None), ([], None))

    def test_the_verdict_is_the_proofs_own(self) -> None:
        spec = importlib.util.spec_from_file_location("gpu_proof_periodic", ROOT / "scripts/gpu_proof_periodic.py")
        periodic = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(periodic)
        for number, (jobs, verdict) in enumerate(self.CASES):
            with self.subTest(case=number):
                self.assertEqual(guard.nightly_verdict(jobs), verdict)
                self.assertEqual(periodic.nightly_verdict(jobs), verdict)
        for name in ("PROOF_JOBS", "RELEASE_LEG", "REPRODUCIBLE_STEP"):
            self.assertEqual(getattr(guard, name), getattr(periodic, name))
        self.assertIn(f"- name: {guard.REPRODUCIBLE_STEP}\n", (ROOT / ".github/workflows/gpu-macos.yml").read_text())

    def alarms(self, runs, jobs):
        def api(path):
            if "/jobs" in path:
                if isinstance(jobs, Exception):
                    raise jobs
                self.read.append(path)
                return {"jobs": jobs}
            return {"workflow_runs": [dict(row) for row in runs if f"event={row['event']}&" in path]}

        self.read = []
        return guard.main_proof(repository=REPO, max_gap_hours=30, api=api, now=NOW)

    def test_a_failure_the_watchdog_reports_opens_no_second_issue(self) -> None:
        runs = [main_run(3, "failure", hours_ago=2), main_run(1, "success", hours_ago=26)]
        for jobs, green in ((nightly_jobs("sdk-intel-release"), 3), (self.CASES[1][0], 1)):
            report = self.alarms(runs, jobs)
            self.assertEqual(report["alarms"], [])
            self.assertEqual(report["last_green"]["id"], green)
            self.assertEqual(len(self.read), 1)

    def sync(self, report, body):
        """What the watch does to an open issue with this body: its answer, the comments and the edits."""
        posts, patches = [], []
        issue = {"number": 7, "title": guard.MAIN_PROOF_ISSUE_TITLE, "body": body}
        outcome = guard.sync_main_proof_issue(REPO, report, lambda path: [issue],
                                              lambda path, payload: posts.append(payload),
                                              lambda path, payload: patches.append(payload))
        return outcome, posts, patches

    def test_nightlies_without_a_verdict_do_not_hide_the_gap(self) -> None:
        unproven = self.CASES[1][0]
        green = main_run(1, "success", hours_ago=50)
        runs = [main_run(3, "failure", hours_ago=2), main_run(2, "failure", hours_ago=26), green]
        report = self.alarms(runs, unproven)
        self.assertEqual(len(report["alarms"]), 1)
        self.assertIn("no full proof of main started since", report["alarms"][0])
        # Twenty of them, with an old green, one still running, and no green at all.
        nights = [main_run(100 - day, "failure", hours_ago=2 + 24 * day) for day in range(20)]
        running = main_run(200, None, hours_ago=1, status="in_progress")
        for name, case in {"old green": [*nights, main_run(1, "success", hours_ago=500)], "no green": nights,
                           "running": [running, *nights, main_run(1, "success", hours_ago=500)],
                           "running, no green": [running, *nights]}.items():
            with self.subTest(case=name):
                report = self.alarms(case, unproven)
                self.assertEqual(len(report["alarms"]), 1)
                outcome, _, patches = self.sync(report, "<!-- main-proof-run: 50 failed -->")
                self.assertNotIn("closed", outcome)
                self.assertNotIn("state", patches[0])
        # A first run still running is no alarm.
        self.assertEqual(self.alarms([running], unproven)["alarms"], [])

    def test_only_a_newer_green_proof_closes_the_issue(self) -> None:
        # The gap was reported against green run 1; a run that merely started does not answer it.
        gap = self.alarms([main_run(1, "success", hours_ago=31)], [])
        self.assertEqual(len(gap["alarms"]), 1)
        body = guard.main_proof_body(gap)
        started = [main_run(2, None, hours_ago=0.5, status="in_progress"), main_run(1, "success", hours_ago=31)]
        report = self.alarms(started, [])
        self.assertEqual(report["alarms"], [])
        outcome, posts, patches = self.sync(report, body)
        self.assertIn("stays open", outcome)
        self.assertEqual((posts, patches), ([], []))
        report = self.alarms([main_run(2, "success", hours_ago=0.5), main_run(1, "success", hours_ago=31)], [])
        self.assertIn("closed issue 7", self.sync(report, body)[0])
        # A failure is answered by a later green, or by its own re-run, and not by an older green.
        failed = guard.main_proof_body(self.alarms([main_run(5, "failure", hours_ago=2)], nightly_jobs("gpu-macos-arm64")))
        for number, closes in ((4, False), (5, True), (6, True)):
            report = self.alarms([main_run(number, "success", hours_ago=2)], [])
            with self.subTest(green=number):
                self.assertEqual("closed issue 7" in self.sync(report, failed)[0], closes)

    def test_a_failed_proof_an_unreadable_one_and_a_dispatch_still_alarm(self) -> None:
        failed = [main_run(3, "failure", hours_ago=2)]
        self.assertEqual(len(self.alarms(failed, nightly_jobs("gpu-macos-arm64"))["alarms"]), 1)
        for unreadable in (OSError("gh"), None, [None], {"message": "no"}):
            self.assertEqual(len(self.alarms(failed, unreadable)["alarms"]), 1)
        self.assertEqual(len(self.alarms([main_run(3, "cancelled", hours_ago=2)],
                                         nightly_jobs(sdk_intel_release="cancelled"))["alarms"]), 1)


class MainProofWorkflowTests(unittest.TestCase):
    """Text checks, so they run (and fail) without PyYAML too."""

    def setUp(self) -> None:
        self.text = (ROOT / ".github/workflows/gpu-proof-guard.yml").read_text(encoding="utf-8")
        start = self.text.find("\n  main-proof-watch:\n")
        self.assertNotEqual(start, -1, "gpu-proof-guard.yml has no main-proof-watch job")
        self.job = self.text[start:]

    def test_the_watch_runs_on_the_schedule_and_on_completed_main_proofs(self) -> None:
        self.assertIn("cron: '23 */6 * * *'", self.text)
        for fragment in ("github.event_name != 'workflow_run'", "head_branch == 'main'",
                         "event == 'schedule'", "event == 'workflow_dispatch'",
                         "event == 'merge_group'", "event == 'push'",
                         "triggering_actor.login == 'github-actions[bot]'",
                         "head_repository.full_name == github.repository"):
            self.assertIn(fragment, self.job)
        self.assertIn("gpu_proof_guard.py main-proof", self.job)
        self.assertIn("--issue", self.job)

    def test_the_watch_can_only_read_runs_and_write_issues(self) -> None:
        self.assertIn("      actions: read\n      issues: write\n      contents: read\n", self.job)
        self.assertNotIn("actions: write", self.job)
        self.assertIn("group: gpu-proof-guard-main-proof", self.job)


if __name__ == "__main__":
    unittest.main()
