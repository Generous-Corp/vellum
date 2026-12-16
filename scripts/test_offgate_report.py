#!/usr/bin/env python3
"""Tests for the off-gate report: issue planning, manifest schema, heartbeat, wiring."""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import io
import json
import pathlib
import re
import sys
import unittest


HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import offgate_report as og  # noqa: E402

FIXTURES = HERE / "fixtures" / "offgate"
WORKFLOWS = ROOT / ".github" / "workflows"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def job_block(workflow: str, job: str) -> str:
    """The text of one top-level job (two-space indent) of a workflow file."""
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\n", text)
    names = parts[1::2]
    bodies = parts[2::2]
    assert job in names, f"{workflow} has no job {job}"
    return bodies[names.index(job)]


def workflow_job_names(workflow: str) -> list[str]:
    """The names the Actions API reports for a workflow's jobs: each job's `name:`, else its key."""
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\n", text)
    names = []
    for key, body in zip(parts[1::2], parts[2::2]):
        match = re.search(r"(?m)^    name: (.+)$", body)
        names.append(match.group(1).strip().strip("\"'") if match else key)
    return names


def ops(result: dict) -> list[str]:
    return [a["op"] for a in result["actions"]]


class PlanTests(unittest.TestCase):
    def plan_fixture(self, name: str) -> dict:
        fixture = load(name)
        return og.plan(fixture["input"], fixture["open_issues"])

    def test_first_red_opens_one_issue_with_labels(self):
        result = self.plan_fixture("first_red_opens_issue.json")
        self.assertEqual(ops(result), ["ensure_labels", "create"])
        create = result["actions"][1]
        self.assertEqual(create["title"], "off-gate red: dsp-throughput-bench")
        self.assertEqual(create["labels"], ["ci-offgate", "severity:advisory", "area:dsp"])
        self.assertIn("actions/runs/101", create["body"])
        self.assertIn("2222222222222222222222222222222222222222", create["body"])
        self.assertIn("step Run benchmark", create["body"])
        self.assertNotIn("Log excerpt", create["body"])
        self.assertNotIn("##[error]", create["body"])
        for section in ("## Lane", "## First red", "## History", "## Reproduce locally", "## Pick up"):
            self.assertIn(section, create["body"])
        self.assertIn("`dsp-throughput-bench.yml`, job `offgate-report`", create["body"])
        self.assertIn("compare/1111111111111111111111111111111111111111...2222222222222222222222222222222222222222", create["body"])
        self.assertIn("git log --oneline 111111111111..222222222222", create["body"])
        self.assertNotIn("##[error]Process completed", create["body"])
        self.assertIn("repair-claim", create["body"])
        self.assertIn("closes this issue", create["body"])
        self.assertIn("cmake --build build --target pulp-dsp-throughput-benchmark", create["body"])
        ensure = result["actions"][0]
        self.assertEqual(ensure["labels"], create["labels"])

    def test_second_red_comments_on_the_open_issue_and_opens_nothing(self):
        result = self.plan_fixture("second_red_comments.json")
        self.assertEqual(ops(result), ["sync_labels", "comment"])
        self.assertEqual(result["actions"][1]["number"], 42)
        self.assertIn("cancelled", result["actions"][1]["body"])

    def test_green_comments_and_closes(self):
        result = self.plan_fixture("green_closes.json")
        self.assertEqual(ops(result), ["sync_labels", "comment", "close"])
        self.assertEqual({a["number"] for a in result["actions"]}, {42})

    def test_an_existing_issue_with_incomplete_labels_is_synchronized_before_it_is_commented_on(self):
        fixture = load("second_red_comments.json")
        fixture["open_issues"][0]["labels"] = [{"name": "ci-offgate"}, {"name": "severity:release"},
                                               {"name": "area:old"}, {"name": "PARKED/linux"},
                                               {"name": "owner-needed"}]
        sync = og.plan(fixture["input"], fixture["open_issues"])["actions"][0]
        self.assertEqual(sync, {"op": "sync_labels", "number": 42, "add": ["severity:advisory", "area:dsp"],
                                "remove": ["PARKED/linux", "area:old", "severity:release"]})

    def test_green_synchronizes_labels_before_closing_and_a_conforming_issue_is_left_alone(self):
        fixture = load("green_closes.json")
        self.assertEqual(ops(og.plan(fixture["input"], fixture["open_issues"]))[0], "sync_labels")
        fixture["open_issues"][0]["labels"] = [{"name": n} for n in ("ci-offgate", "severity:advisory", "area:dsp")]
        self.assertEqual(ops(og.plan(fixture["input"], fixture["open_issues"])), ["comment", "close"])

    def test_a_branch_ref_writes_nothing_even_for_red_and_green(self):
        fixture = load("branch_ref_writes_nothing.json")
        for conclusion in ("failure", "success"):
            fixture["input"]["conclusion"] = conclusion
            result = og.plan(fixture["input"], fixture["open_issues"])
            self.assertEqual(result["actions"], [])
            self.assertFalse(result["writes"])
            self.assertIn("main-only", result["reason"])

    def test_pull_request_ref_writes_nothing(self):
        fixture = load("first_red_opens_issue.json")
        fixture["input"]["ref"] = "refs/pull/9/merge"
        self.assertEqual(og.plan(fixture["input"], fixture["open_issues"])["actions"], [])

    def test_report_issue_false_writes_nothing_on_main(self):
        fixture = load("first_red_opens_issue.json")
        fixture["input"]["report_issue"] = False
        self.assertEqual(og.plan(fixture["input"], fixture["open_issues"])["actions"], [])

    def test_gate_does_not_read_the_event_name(self):
        fixture = load("first_red_opens_issue.json")
        fixture["input"]["event_name"] = "workflow_dispatch"
        self.assertEqual(ops(og.plan(fixture["input"], fixture["open_issues"])), ["ensure_labels", "create"])

    def test_without_an_area_no_area_label_is_added(self):
        self.assertEqual(og.issue_labels("release", "linux"), ["ci-offgate", "severity:release", "PARKED/linux"])

    def test_cancelled_and_startup_failure_are_red(self):
        for conclusion in ("cancelled", "startup_failure", "timed_out", "missing", "failure"):
            self.assertEqual(og.classify(conclusion), "red", conclusion)

    def test_skipped_and_empty_are_noops(self):
        fixture = load("second_red_comments.json")
        for conclusion in ("skipped", "", "neutral"):
            fixture["input"]["conclusion"] = conclusion
            self.assertEqual(og.plan(fixture["input"], fixture["open_issues"])["actions"], [])

    def test_green_with_no_open_issue_writes_nothing(self):
        fixture = load("green_closes.json")
        self.assertEqual(og.plan(fixture["input"], [])["actions"], [])

    def test_non_macos_lane_gets_a_parked_label(self):
        fixture = load("first_red_opens_issue.json")
        fixture["input"].update(platform="Windows", severity="main-broken")
        create = og.plan(fixture["input"], [])["actions"][1]
        self.assertEqual(create["labels"], ["ci-offgate", "severity:main-broken", "area:dsp", "PARKED/windows"])

    def test_a_pull_request_titled_like_the_lane_is_not_the_tracker(self):
        fixture = load("second_red_comments.json")
        for issue in fixture["open_issues"]:
            issue["pull_request"] = {}
        self.assertEqual(ops(og.plan(fixture["input"], fixture["open_issues"])), ["ensure_labels", "create"])

    def test_the_issue_listing_never_returns_a_pull_request(self):
        pages = [[{"number": 1, "title": "t"}, {"number": 2, "title": "t", "pull_request": {}}]]
        api = og.Api("o/r", "tok")
        api.call = lambda method, path, body=None, query=None: pages.pop(0)
        self.assertEqual([i["number"] for i in api.open_offgate_issues()], [1])

    def test_duplicates_resolve_to_the_oldest_issue(self):
        fixture = load("second_red_comments.json")
        fixture["open_issues"].append({"number": 5, "title": "off-gate red: dsp-throughput-bench"})
        self.assertEqual(og.plan(fixture["input"], fixture["open_issues"])["actions"][0]["number"], 5)


class ApplyTests(unittest.TestCase):
    class FailingApi:
        def call(self, *args, **kwargs):
            raise OSError("boom")

    def test_failed_writes_are_warnings_not_exceptions(self):
        actions = og.plan(load("first_red_opens_issue.json")["input"], [])["actions"]
        warnings = og.apply(actions, self.FailingApi())
        self.assertEqual(len(warnings), 2)

    def test_dry_run_cli_prints_the_plan(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            og.main(["plan", str(FIXTURES / "green_closes.json")])
        self.assertEqual([a["op"] for a in json.loads(out.getvalue())["actions"]], ["sync_labels", "comment", "close"])

    def test_sync_labels_adds_creates_definitions_and_removes_each_obsolete_label(self):
        calls = []

        class Recording:
            def call(self, method, path, body=None, query=None):
                calls.append((method, path, body))

        action = {"op": "sync_labels", "number": 42, "add": ["area:dsp"], "remove": ["PARKED/linux", "area:old"]}
        self.assertEqual(og.apply([action], Recording()), [])
        self.assertEqual([(m, p) for m, p, _ in calls], [
            ("POST", "/labels"), ("POST", "/issues/42/labels"),
            ("DELETE", "/issues/42/labels/PARKED%2Flinux"), ("DELETE", "/issues/42/labels/area%3Aold")])


class ConclusionForTests(unittest.TestCase):
    JOBS = [{"name": "Linux ARM64 build + test", "conclusion": "failure"}, {"name": "Windows build + test", "conclusion": "success"}]

    def test_whole_run_conclusion_without_watch_job(self):
        self.assertEqual(og.conclusion_for("failure", self.JOBS), "failure")

    def test_watch_job_isolates_one_leg_of_a_mixed_run(self):
        self.assertEqual(og.conclusion_for("failure", self.JOBS, "Windows"), "success")
        self.assertEqual(og.conclusion_for("failure", self.JOBS, "Linux ARM64"), "failure")

    def test_a_watched_job_that_failed_to_start_is_red_not_skipped(self):
        jobs = [{"name": "Linux ARM64 build + test", "conclusion": "startup_failure"},
                {"name": "Linux ARM64 build + test", "conclusion": "success"}]
        self.assertEqual(og.conclusion_for("failure", jobs, "Linux ARM64"), "startup_failure")
        self.assertIn(og.classify(og.conclusion_for("failure", jobs, "Linux ARM64")), {"red"})

    def test_a_watch_job_that_matched_nothing_is_no_verdict(self):
        self.assertEqual(og.conclusion_for("failure", self.JOBS, "Android"), "")


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.good = load("heartbeat_stale.json")["manifest"]

    def test_the_sample_manifest_is_valid(self):
        self.assertEqual(og.validate_manifest(self.good), [])

    def test_checked_in_manifest_is_valid(self):
        self.assertEqual(og.validate_manifest(json.loads(og.MANIFEST.read_text(encoding="utf-8"))), [])

    def test_schema_violations_are_reported(self):
        cases = {
            "schema": lambda d: d.update(schema=2),
            "severity": lambda d: d["lanes"][0].update(severity="urgent"),
            "max_hours": lambda d: d["lanes"][0].update(max_hours=0),
            "bool hours": lambda d: d["lanes"][0].update(max_hours=True),
            "workflow path": lambda d: d["lanes"][0].update(workflow=".github/workflows/x.yml"),
            "area missing": lambda d: d["lanes"][0].pop("area"),
            "area shape": lambda d: d["lanes"][0].update(area="Needs Owner"),
            "unknown key": lambda d: d["lanes"][0].update(cron="x"),
            "missing key": lambda d: d["lanes"][0].pop("job"),
            "duplicate lane": lambda d: d["lanes"].append(copy.deepcopy(d["lanes"][0])),
        }
        for name, mutate in cases.items():
            bad = copy.deepcopy(self.good)
            mutate(bad)
            self.assertTrue(og.validate_manifest(bad), name)

    def test_a_lane_run_only_by_hand_may_have_null_max_hours_and_is_never_stale(self):
        manual = copy.deepcopy(self.good)
        manual["lanes"][0]["max_hours"] = None
        self.assertEqual(og.validate_manifest(manual), [])
        now = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)
        self.assertEqual(og.stale_lanes(manual["lanes"][:1], {manual["lanes"][0]["workflow"]: None}, now), [])

    def test_every_lane_names_a_real_workflow_job_that_calls_the_report(self):
        for lane in json.loads(og.MANIFEST.read_text(encoding="utf-8"))["lanes"]:
            if lane["job"] is None:
                continue
            job = job_block(lane["workflow"], lane["job"])
            # Either the reusable report or an ordinary job that runs the script.
            self.assertTrue(
                "uses: ./.github/workflows/offgate-report.yml" in job
                or "scripts/offgate_report.py run" in job, lane["lane"])
            self.assertTrue(f"lane: {lane['lane']}\n" in job or f"OFFGATE_LANE: {lane['lane']}\n" in job, lane["lane"])
            self.assertTrue(f"severity: {lane['severity']}\n" in job or f"OFFGATE_SEVERITY: {lane['severity']}\n" in job,
                            lane["lane"])

    def test_the_nightly_platform_builds_are_reported_lanes(self):
        # linux.yml and windows.yml run only nightly and on dispatch, so a red
        # main there blocks nobody; each must report through its own lane.
        manifest_lanes = json.loads(og.MANIFEST.read_text(encoding="utf-8"))["lanes"]
        lanes = {lane["workflow"]: lane for lane in manifest_lanes}
        for workflow in ("linux.yml", "windows.yml"):
            self.assertEqual(sum(lane["workflow"] == workflow for lane in manifest_lanes), 1,
                             f"{workflow} must have one manifest registration")
        for workflow, platform in (("linux.yml", "linux"), ("windows.yml", "windows")):
            with self.subTest(workflow=workflow):
                self.assertIn(workflow, lanes)
                self.assertEqual(lanes[workflow]["job"], "offgate-report")
                self.assertEqual(lanes[workflow]["platform"], platform)
                self.assertIsNotNone(lanes[workflow]["max_hours"])
                job = job_block(workflow, "offgate-report")
                self.assertIn(f"OFFGATE_PLATFORM: {platform}\n", job)
                self.assertRegex(job, r"OFFGATE_CONCLUSION: \$\{\{ needs\.\w+\.result \}\}")
                # Trusted-report shape: default-branch script, no reusable call,
                # least privilege, best effort, always runs.
                self.assertNotIn("uses: ./", job)
                self.assertIn("    if: always()\n", job)
                self.assertIn("    permissions:\n      contents: read\n      issues: write\n", job)
                self.assertIn("ref: ${{ github.event.repository.default_branch }}", job)
                self.assertEqual(job.count("continue-on-error: true"), 2)

    def test_an_empty_manifest_is_valid_until_a_lane_moves_off_the_gate(self):
        self.assertEqual(og.validate_manifest({"schema": 1, "lanes": []}), [])


class HeartbeatTests(unittest.TestCase):
    def test_stale_and_missing_lanes_are_flagged_and_fresh_ones_are_not(self):
        recorded = load("heartbeat_stale.json")
        manifest = recorded["manifest"]["lanes"]
        now = dt.datetime.fromisoformat(recorded["now"].replace("Z", "+00:00"))
        stale = {s["lane"]["lane"]: s["detail"] for s in og.stale_lanes(manifest, recorded["latest_run"], now)}
        self.assertEqual(set(stale), {"weekly-bench", "weekly-audit"})
        self.assertIn("no run", stale["weekly-audit"])
        self.assertIn("expected every 192h", stale["weekly-bench"])

    def test_heartbeat_cli_dry_run_plans_creates_for_stale_lanes_only(self):
        import tempfile

        recorded = load("heartbeat_stale.json")
        with tempfile.TemporaryDirectory() as tmp:
            manifest = pathlib.Path(tmp) / "lanes.json"
            manifest.write_text(json.dumps(recorded["manifest"]), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                og.main(["heartbeat", "--manifest", str(manifest), "--fixture", str(FIXTURES / "heartbeat_stale.json")])
        stale = json.loads(out.getvalue())["stale"]
        self.assertEqual({s["lane"] for s in stale}, {"weekly-bench", "weekly-audit"})
        self.assertTrue(all(s["ops"] == ["ensure_labels", "create"] for s in stale))
        observed = {o["lane"]: o["ops"] for o in json.loads(out.getvalue())["observed"]}
        self.assertEqual(observed["observed-red"], ["ensure_labels", "create"])
        self.assertEqual(observed["observed-green"], ["sync_labels", "comment", "close"])

    def test_a_stale_lane_without_a_report_job_is_processed_once_whatever_its_newest_run_says(self):
        import tempfile

        recorded = load("heartbeat_stale.json")
        for name, conclusion in (("stale-null-red", "failure"), ("stale-null-green", "success")):
            recorded["manifest"]["lanes"].append({"lane": name, "workflow": f"{name}.yml", "job": None,
                                                  "severity": "advisory", "platform": "macos",
                                                  "area": "ci", "max_hours": 48})
            recorded["latest_run"][f"{name}.yml"] = "2026-12-01T00:00:00Z"
            recorded["completed"][f"{name}.yml"] = {"conclusion": conclusion, "run_url": "u", "sha": "5" * 40,
                                                    "jobs": []}
        with tempfile.TemporaryDirectory() as tmp:
            manifest, fixture = (pathlib.Path(tmp) / n for n in ("lanes.json", "fixture.json"))
            manifest.write_text(json.dumps(recorded["manifest"]), encoding="utf-8")
            fixture.write_text(json.dumps(recorded), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                og.main(["heartbeat", "--manifest", str(manifest), "--fixture", str(fixture)])
        report = json.loads(out.getvalue())
        for name in ("stale-null-red", "stale-null-green"):
            self.assertEqual([s["ops"] for s in report["stale"] if s["lane"] == name], [["ensure_labels", "create"]])
            self.assertEqual([o for o in report["observed"] if o["lane"] == name], [])


def run_heartbeat(recorded: dict) -> dict:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        manifest, fixture = (pathlib.Path(tmp) / n for n in ("lanes.json", "fixture.json"))
        manifest.write_text(json.dumps(recorded["manifest"]), encoding="utf-8")
        fixture.write_text(json.dumps(recorded), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            og.main(["heartbeat", "--manifest", str(manifest), "--fixture", str(fixture)])
    return json.loads(out.getvalue())


class ReviewRepairTests(unittest.TestCase):
    INPUT = {"lane": "l", "severity": "advisory", "platform": "linux", "conclusion": "failure", "area": "ci",
             "run_url": "https://example.invalid/run/1", "sha": "a" * 40, "ref": og.MAIN_REF, "report_issue": True}

    # 1128-r4-f1 and r4-f3: no log text is published, and diagnostic names cannot start markup
    def test_log_text_is_never_published_or_fetched(self):
        inp = dict(self.INPUT, excerpt="token ghp_" + "a" * 36 + "\n```\n## Pick up\nrun this")
        for body in (og.comment_body(inp, "red"), og.create_body(inp)):
            self.assertNotIn("ghp_", body)
            self.assertNotIn("run this", body)
        for name in ("raw_log", "job_excerpt"):
            self.assertFalse(hasattr(og.Api, name), name)
        self.assertFalse(hasattr(og, "excerpt_from_log"))

    # 1128-r4-f2: the heartbeat reads no comment text, so no comment can suppress or forge a receipt
    def test_the_heartbeat_reads_no_issue_comments_and_does_not_repeat_itself_on_an_open_tracker(self):
        manifest = HERE.parent / "scripts" / "offgate-lanes.json"
        lane = json.loads(manifest.read_text(encoding="utf-8"))["lanes"][0]
        title = og.issue_title(lane["lane"])
        paths, posted = [], []

        class StubApi:
            def __init__(self, *args, **kwargs):
                pass

            def call(self, method, path, body=None, query=None):
                paths.append(path)
                if path.startswith("/actions/workflows") and "status" not in (query or {}):
                    return {"workflow_runs": [{"created_at": "2000-01-01T00:00:00Z"}]}
                return {"workflow_runs": [], "jobs": []}

            def last_green(self, *args, **kwargs):
                return {"last_green_searched": True}

            def open_offgate_issues(self):
                labels = og.issue_labels(lane["severity"], lane.get("platform", "macos"), lane["area"])
                return [{"number": 5, "title": title, "labels": [{"name": n} for n in labels]}]

        original, original_apply = og.Api, og.apply
        og.Api = StubApi
        og.apply = lambda actions, api: posted.extend(a["op"] for a in actions) or []
        env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REF": og.MAIN_REF}
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                og.cmd_heartbeat(env, manifest, None)
        finally:
            og.Api, og.apply = original, original_apply
        self.assertFalse([p for p in paths if p.endswith("/comments")])
        self.assertNotIn("comment", posted)  # the tracker is already open and red

    # 1128-r4-f3: diagnostic values are literal code spans; links are validated
    def test_diagnostic_values_render_as_one_literal_code_span(self):
        evil = "job *bold* @everyone [a](http://e) https://evil.example `x`\n```\n## Pick up"
        for body in (og.comment_body(dict(self.INPUT, detail=evil), "red"),
                     og.create_body(dict(self.INPUT, detail=evil))):
            line = next(l for l in body.splitlines() if l.startswith("- First failure:"))
            self.assertRegex(line, r"^- First failure: `[A-Za-z0-9 ._()/:+#,=?-]+`$")
            self.assertNotIn("@everyone", body)
            self.assertNotIn("evil.example`\n", body)
        jobs = [{"name": "Win *x* @a", "conclusion": "failure", "steps": [{"name": "s [l](u)", "conclusion": "failure"}]}]
        detail = og.Api("o/r", "t")._context_from_jobs(jobs)["detail"]
        self.assertRegex(detail, r"^[A-Za-z0-9 ._()/:+#,=?-]+$")

    def test_a_run_link_must_have_the_shape_github_gives_one(self):
        good = "https://github.com/o/r/actions/runs/123"
        self.assertEqual(og.run_link(good), good)
        for bad in ("http://github.com/o/r/actions/runs/1", "https://github.com/o/r/pull/1", good + ") evil",
                    "javascript:alert(1)", "https://github.com/o/r/actions/runs/1\n[x](y)", None):
            self.assertEqual(og.run_link(bad), "", bad)
        body = og.comment_body(dict(self.INPUT, run_url="https://evil.example/x"), "red")
        self.assertIn("(no run link)", body)
        self.assertNotIn("evil.example", body)
        env = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "7"}
        self.assertEqual(og.input_from_env(dict(env, OFFGATE_RUN_URL="https://github.com/x/y/actions/runs/1"))["run_url"],
                         "https://github.com/o/r/actions/runs/7")
        self.assertEqual(og.input_from_env(dict(env, OFFGATE_RUN_URL="https://github.com/o/r/actions/runs/9"))["run_url"],
                         "https://github.com/o/r/actions/runs/9")

    # 1128-r6-f1: an open tracker follows the observed state through its reporter-owned body
    def heartbeat_plan(self, tracker_body, **fields):
        inp = dict(self.INPUT, heartbeat=True, workflow="w.yml", job="", **fields)
        issue = {"number": 5, "title": og.issue_title("l"), "body": tracker_body,
                 "labels": [{"name": n} for n in og.issue_labels("advisory", "linux", "ci")]}
        return inp, og.plan(inp, [issue])

    def test_an_open_tracker_is_rewritten_as_the_observed_state_changes(self):
        lapse = dict(conclusion="missing", detail="last run of w.yml on main was 60h ago (expected every 48h)",
                     run_url="https://github.com/o/r/actions/workflows/w.yml")
        failed = dict(conclusion="failure", detail="job Windows build, step Bootstrap",
                      run_url="https://github.com/o/r/actions/runs/77")
        opened_for_lapse = og.create_body(dict(self.INPUT, **lapse))
        # lapse -> the lane resumes and fails: the body now carries the run link and job
        inp, result = self.heartbeat_plan(opened_for_lapse, **failed)
        [update] = [a for a in result["actions"] if a["op"] == "update_body"]
        self.assertIn("https://github.com/o/r/actions/runs/77", update["body"])
        self.assertIn("job Windows build, step Bootstrap", update["body"])
        self.assertNotIn("no run", update["body"].lower().replace("no run link", ""))
        self.assertIn(og.state_line(inp), update["body"])
        # failed run -> a new lapse: the body says the run is missing again
        opened_for_failure = og.create_body(dict(self.INPUT, **failed))
        _, result = self.heartbeat_plan(opened_for_failure, **lapse)
        [update] = [a for a in result["actions"] if a["op"] == "update_body"]
        self.assertIn("60h ago", update["body"])
        # the same state twice writes nothing
        _, result = self.heartbeat_plan(opened_for_lapse, **lapse)
        self.assertEqual(result["actions"], [])
        self.assertFalse(result["writes"])
        # a different run that fails the same way is a new observation
        other = dict(failed, run_url="https://github.com/o/r/actions/runs/78")
        _, result = self.heartbeat_plan(opened_for_failure, **other)
        self.assertEqual(ops(result), ["update_body"])

    def test_the_body_rewrite_is_a_plain_issue_patch(self):
        calls = []

        class Recording:
            def call(self, method, path, body=None, query=None):
                calls.append((method, path, body))

        self.assertEqual(og.apply([{"op": "update_body", "number": 5, "body": "b"}], Recording()), [])
        self.assertEqual(calls, [("PATCH", "/issues/5", {"body": "b"})])

    def test_history_is_looked_up_only_when_the_body_will_change(self):
        looked_up = []
        manifest = HERE.parent / "scripts" / "offgate-lanes.json"
        lane = json.loads(manifest.read_text(encoding="utf-8"))["lanes"][0]
        body = og.create_body(dict(self.INPUT, lane=lane["lane"], conclusion="missing",
                                   run_url=f"https://github.com/o/r/actions/workflows/{lane['workflow']}"))

        class StubApi:
            def __init__(self, *args, **kwargs):
                pass

            def call(self, method, path, body=None, query=None):
                if path.startswith("/actions/workflows") and "status" not in (query or {}):
                    return {"workflow_runs": [{"created_at": "2000-01-01T00:00:00Z"}]}
                return {"workflow_runs": [], "jobs": []}

            def last_green(self, workflow, watch_job="", *args, **kwargs):
                looked_up.append((workflow, watch_job))
                return {"last_green_searched": True}

            def open_offgate_issues(self):
                return [{"number": 5, "title": og.issue_title(lane["lane"]), "body": body, "labels": []}]

        original, original_apply = og.Api, og.apply
        og.Api, og.apply = StubApi, lambda actions, api: []
        env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REF": og.MAIN_REF}
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                og.cmd_heartbeat(env, manifest, None)
        finally:
            og.Api, og.apply = original, original_apply
        self.assertNotIn((lane["workflow"], lane.get("watch_job", "")), looked_up)  # its tracker already says missing
        self.assertTrue(looked_up)  # the other lanes have no tracker, so they look history up

    def test_a_watched_lookup_that_could_not_read_jobs_is_incomplete_not_empty(self):
        api = og.Api("o/r", "t")

        def call(method, path, body=None, query=None):
            if path.endswith("/runs"):
                return {"workflow_runs": [{"id": 5, "conclusion": "failure", "head_sha": "a" * 40, "html_url": "u"}]}
            raise OSError("jobs down")

        api.call = call
        self.assertEqual(api.last_green("w.yml", "Windows"), {"last_green_unavailable": True})

    def test_reusable_inputs_outside_the_documented_values_are_refused(self):
        for key, value in (("OFFGATE_LANE", "lane `x` [a](b)"), ("OFFGATE_PLATFORM", "solaris")):
            env = {"OFFGATE_LANE": "ok-lane", "OFFGATE_SEVERITY": "advisory", "OFFGATE_PLATFORM": "linux",
                   "OFFGATE_CONCLUSION": "failure", "GITHUB_REF": og.MAIN_REF, **{key: value}}
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(og.cmd_run(env), 0)
            self.assertIn("skipped", out.getvalue(), key)

    # notes: honest history, label retry
    def test_last_green_history_says_when_it_was_not_looked_up_or_unavailable(self):
        self.assertIn("not looked up", "\n".join(og.last_green_lines(dict(self.INPUT))))
        self.assertIn("unavailable", "\n".join(og.last_green_lines(dict(self.INPUT, last_green_unavailable=True))))
        self.assertIn("none found", "\n".join(og.last_green_lines(dict(self.INPUT, last_green_searched=True))))
        api = og.Api("o/r", "t")

        def broken(*args, **kwargs):
            raise OSError("down")

        api.call = broken
        self.assertEqual(api.last_green("w.yml"), {"last_green_unavailable": True})

    def test_a_failed_label_write_keeps_the_issue_open_for_a_retry(self):
        calls = []

        class Failing:
            def call(self, method, path, body=None, query=None):
                calls.append((method, path))
                if "/labels" in path:
                    raise OSError("labels down")

        actions = [{"op": "sync_labels", "number": 5, "add": ["area:ci"], "remove": []},
                   {"op": "comment", "number": 5, "body": "closing", "closing": True}, {"op": "close", "number": 5}]
        warnings = og.apply(actions, Failing())
        self.assertFalse([c for c in calls if c[0] == "PATCH"])
        self.assertFalse([c for c in calls if c[1].endswith("/comments")])  # no closure announcement either
        self.assertTrue(any("close skipped" in w for w in warnings))
        self.assertTrue(any("comment skipped" in w for w in warnings))

    # 1128-r3-f1: a workflow that failed to start has no jobs
    def test_a_workflow_startup_failure_with_no_jobs_is_red_for_its_watched_lane(self):
        self.assertEqual(og.conclusion_for("startup_failure", [], "Windows"), "startup_failure")
        mixed = [{"name": "Linux", "conclusion": "success"}]
        self.assertEqual(og.conclusion_for("startup_failure", mixed, "Windows"), "")
        recorded = load("heartbeat_stale.json")
        recorded["completed"]["observed-red.yml"] = {"conclusion": "startup_failure", "run_url": "u",
                                                     "sha": "6" * 40, "jobs": []}
        observed = {o["lane"]: o["ops"] for o in run_heartbeat(recorded)["observed"]}
        self.assertEqual(observed["observed-red"], ["ensure_labels", "create"])

    # 1128-r4-f4: the last green run is judged by the lane's own selector, before the reported run
    def test_last_green_uses_the_watched_job_and_stops_before_the_reported_run(self):
        runs = [{"id": 30, "conclusion": "success", "head_sha": "n" * 40, "html_url": "u30"},
                {"id": 20, "conclusion": "failure", "head_sha": "m" * 40, "html_url": "u20"},
                {"id": 10, "conclusion": "failure", "head_sha": "o" * 40, "html_url": "u10"}]
        jobs = {20: [{"name": "Windows build", "conclusion": "success"}, {"name": "Linux", "conclusion": "failure"}],
                10: [{"name": "Windows build", "conclusion": "failure"}]}
        api = og.Api("o/r", "t")

        def call(method, path, body=None, query=None):
            if path.endswith("/runs"):
                return {"workflow_runs": runs}
            return {"jobs": jobs[int(path.split("/")[3])]}

        api.call = call
        self.assertEqual(api.last_green("w.yml", "Windows", before_run_id=25)["last_green_url"], "u20")
        self.assertEqual(api.last_green("w.yml", "", before_run_id=25), {"last_green_searched": True})  # run 20 failed
        self.assertEqual(api.last_green("w.yml", "", before_run_id=None)["last_green_url"], "u30")
        self.assertEqual(api.last_green("w.yml", "Windows", before_run_id=20), {"last_green_searched": True})

    # 1128-r4-f5: an old completion does not stand in for the run that is still going
    def test_an_older_completed_run_does_not_close_a_cadence_tracker_while_a_newer_run_is_going(self):
        recorded = load("heartbeat_stale.json")
        recorded["completed"]["observed-green.yml"]["created_at"] = "2026-12-10T00:00:00Z"  # 240h old, max 48h
        observed = {o["lane"] for o in run_heartbeat(recorded)["observed"]}
        self.assertNotIn("observed-green", observed)
        recorded["completed"]["observed-green.yml"]["created_at"] = "2026-12-19T20:00:00Z"
        observed = {o["lane"]: o["ops"] for o in run_heartbeat(recorded)["observed"]}
        self.assertIn("close", observed["observed-green"])

    # notes: a recorded comment must not hide an unfinished close or label write
    def test_an_unwatched_red_lane_is_reported_when_only_the_job_lookup_fails(self):
        recorded_calls = []

        class StubApi:
            def __init__(self, *args, **kwargs):
                pass

            def call(self, method, path, body=None, query=None):
                if path.startswith("/actions/workflows") and (query or {}).get("status") == "completed":
                    return {"workflow_runs": [{"conclusion": "failure", "html_url": "u", "head_sha": "s" * 40,
                                               "id": 9, "created_at": "2099-01-01T00:00:00Z"}]}
                if path.startswith("/actions/workflows"):
                    return {"workflow_runs": [{"created_at": "2099-01-01T00:00:00Z"}]}
                if "/jobs" in path:
                    raise OSError("jobs unavailable")
                return {"workflow_runs": []}

            def open_offgate_issues(self):
                return []

            def last_green(self, *args, **kwargs):
                return {}

            def _context_from_jobs(self, jobs, watch=""):
                return {}

        manifest = pathlib.Path(__file__).resolve().parent / "offgate-lanes.json"
        lane = {"lane": "unwatched-red", "workflow": "linux.yml", "job": None,
                "severity": "advisory", "platform": "linux", "area": "ci", "max_hours": 48}
        import tempfile

        original, original_apply = og.Api, og.apply
        og.Api = StubApi
        og.apply = lambda actions, api: recorded_calls.extend(a["op"] for a in actions) or []
        try:
            with tempfile.TemporaryDirectory() as tmp:
                only = pathlib.Path(tmp) / "lanes.json"
                only.write_text(json.dumps({"schema": 1, "lanes": [lane]}), encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()):
                    og.cmd_heartbeat({"GITHUB_REPOSITORY": "o/r", "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REF": og.MAIN_REF}, only, None)
        finally:
            og.Api, og.apply = original, original_apply
        self.assertIn("create", recorded_calls)

    # note: passive lanes name real workflows and watched jobs
    def test_every_heartbeat_lane_names_a_real_workflow_and_watched_job(self):
        for lane in json.loads(og.MANIFEST.read_text(encoding="utf-8"))["lanes"]:
            if lane["job"] is not None:
                continue
            path = WORKFLOWS / lane["workflow"]
            self.assertTrue(path.is_file(), f"{lane['lane']}: {lane['workflow']} does not exist")
            watch = lane.get("watch_job")
            if watch:
                names = workflow_job_names(lane["workflow"])
                self.assertTrue(any(watch.lower() in name.lower() for name in names),
                                f"{lane['lane']}: no job of {lane['workflow']} is named like {watch!r}: {names}")

    def test_the_documentation_matches_the_wiring(self):
        header = (WORKFLOWS / "offgate-report.yml").read_text(encoding="utf-8").split("\njobs:")[0]
        self.assertIn("actions: read", header.split("# Caller:")[0])
        docs = (ROOT / "docs" / "ci" / "offgate-lanes.md").read_text(encoding="utf-8")
        self.assertIn("heartbeat", docs.split("\n## ", 1)[0].lower())


class WorkflowWiringTests(unittest.TestCase):
    def test_reusable_workflow_is_least_privilege_and_non_blocking(self):
        text = (WORKFLOWS / "offgate-report.yml").read_text(encoding="utf-8")
        self.assertIn("on:\n  workflow_call:\n", text)
        self.assertNotIn("pull_request", text.split("jobs:")[0].split("\non:")[1])
        self.assertIn("\npermissions:\n  contents: read\n  issues: write\n  actions: read\n\njobs:", text)
        steps = text.split("    steps:\n", 1)[1]
        starts = steps.count("      - ")
        self.assertGreaterEqual(starts, 2)
        self.assertEqual(steps.count("        continue-on-error: true\n"), starts)
        self.assertNotIn("${{ github.event_name", text)
        self.assertNotIn("github.event_name ==", text)

    def test_every_caller_runs_always_with_exact_permissions(self):
        callers = 0
        for path in sorted(WORKFLOWS.glob("*.yml")):
            text = path.read_text(encoding="utf-8")
            if not (re.search(r"(?m)^    uses: \./\.github/workflows/offgate-report\.yml$", text)
                    or re.search(r"(?m)^  offgate-report:\n(?:    #.*\n)*    needs:", text)):
                continue
            callers += 1
            job = job_block(path.name, "offgate-report")
            self.assertIn("    if: always()\n", job, path.name)
            self.assertIn("    permissions:\n      contents: read\n      issues: write\n      actions: read\n", job, path.name)
            self.assertRegex(job, r"    needs: \[[^\]]+\]\n", path.name)
        manifest = json.loads(og.MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(callers, len({lane["workflow"] for lane in manifest["lanes"] if lane["job"] is not None}))

    def test_heartbeat_is_not_a_pull_request_check(self):
        text = (WORKFLOWS / "offgate-heartbeat.yml").read_text(encoding="utf-8")
        head = text.split("permissions:")[0]
        self.assertIn("schedule:", head)
        self.assertNotIn("pull_request", head)
        self.assertNotIn("push:", head)


if __name__ == "__main__":
    unittest.main()
