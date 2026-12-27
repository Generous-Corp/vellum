#!/usr/bin/env python3
"""Tests for the merge-queue GPU proof reuse selector and its workflow wiring."""

from __future__ import annotations

import copy
import importlib.util
import io
import json
import re
import subprocess
import tempfile
import unittest
import os
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "gpu-macos.yml"
SCRIPT = Path(__file__).with_name("select_reusable_gpu_proof.py")
SPEC = importlib.util.spec_from_file_location("select_reusable_gpu_proof", SCRIPT)
assert SPEC and SPEC.loader
selector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(selector)
REPORT_SCRIPT = Path(__file__).with_name("report_gpu_proof_reuse.py")
REPORT_SPEC = importlib.util.spec_from_file_location("report_gpu_proof_reuse", REPORT_SCRIPT)
assert REPORT_SPEC and REPORT_SPEC.loader
reporter = importlib.util.module_from_spec(REPORT_SPEC)
REPORT_SPEC.loader.exec_module(reporter)


REPO = "Generous-Corp/vellum"
HEAD = "a" * 40
TREE = "b" * 40
RUN_ID = 41000
ATTEMPT = 2
NOW = datetime(2026, 11, 4, 12, 0, 0, tzinfo=timezone.utc)


def receipt_zip(**changes) -> bytes:
    value = {
        "schema": selector.RECEIPT_SCHEMA,
        "event": "pull_request",
        "repository": REPO,
        "run_id": RUN_ID,
        "run_attempt": ATTEMPT,
        "commit": "c" * 40,
        "tree": TREE,
    }
    value.update(changes)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr(selector.RECEIPT_FILE, json.dumps(value))
    return buffer.getvalue()


class FakeGitHub:
    def __init__(self) -> None:
        self.runs = [{
            "id": RUN_ID,
            "run_attempt": ATTEMPT,
            "event": "pull_request",
            "path": selector.WORKFLOW_PATH,
            "head_sha": HEAD,
            "head_repository": {"full_name": REPO},
            "status": "completed",
            "conclusion": "success",
            "run_started_at": "2026-11-04T10:00:00Z",
        }]
        self.queries: list[str] = []
        self.jobs = {RUN_ID: [
            {"name": name, "conclusion": "success", "run_attempt": ATTEMPT}
            for name in selector.PROOF_JOBS
        ]}
        self.artifacts = {RUN_ID: [{
            "id": 7, "name": selector.RECEIPT_ARTIFACT, "expired": False,
            "workflow_run": {"id": RUN_ID},
        }]}
        self.archives = {7: receipt_zip()}

    def api(self, path: str):
        self.queries.append(path)
        if "/actions/workflows/gpu-macos.yml/runs?" in path:
            for required in (f"head_sha={HEAD}", "event=pull_request", "per_page=100"):
                assert required in path, path
            # GitHub would drop the failed and unfinished runs that must block reuse.
            assert "status=" not in path, path
            page = int(re.search(r"[?&]page=(\d+)", path).group(1))
            return {"workflow_runs": self.runs[(page - 1) * 100:page * 100]}
        match = re.search(r"/actions/runs/(\d+)/(jobs|artifacts)\?", path)
        assert match, path
        run_id = int(match.group(1))
        if match.group(2) == "jobs":
            # The latest attempt's jobs, not every attempt's.
            assert "filter=latest" in path, path
            return {"jobs": self.jobs.get(run_id, [])}
        return {"artifacts": self.artifacts.get(run_id, [])}

    def download(self, path: str) -> bytes:
        match = re.search(r"/actions/artifacts/(\d+)/zip$", path)
        assert match, path
        return self.archives[int(match.group(1))]

    def select(self, on_reason=None) -> int:
        return selector.select(
            repository=REPO, tree=TREE, head_sha=HEAD,
            api=self.api, download=self.download, now=lambda: NOW,
            on_reason=on_reason,
        )


class SelectorTests(unittest.TestCase):
    def assert_declines(self, github: FakeGitHub, fragment: str) -> None:
        with self.assertRaises(selector.Decline) as caught:
            github.select()
        self.assertIn(fragment, str(caught.exception))

    def test_reuses_a_successful_same_tree_pull_request_proof(self) -> None:
        self.assertEqual(FakeGitHub().select(), RUN_ID)

    def test_a_deferred_run_blocks_reuse_even_with_a_usable_older_receipt(self) -> None:
        github = FakeGitHub()
        latest = RUN_ID + 1
        github.runs.insert(0, dict(github.runs[0], id=latest))
        github.jobs[latest] = [dict(job, steps=[
            {"name": "Report deferred Mac proof", "conclusion": "success"},
        ]) for job in github.jobs[RUN_ID]]
        self.assert_declines(github, "deferred Mac proof")
        self.assertFalse(any("/artifacts?" in query for query in github.queries))

    def test_a_later_deferred_rerun_blocks_a_higher_run_id(self) -> None:
        for start in ("2026-11-04T10:01:00Z", "2026-11-04T10:00:00Z"):
            with self.subTest(start=start):
                github = FakeGitHub()
                rerun = RUN_ID - 1
                github.runs.append(dict(github.runs[0], id=rerun, run_attempt=3,
                                        run_started_at=start))
                github.jobs[rerun] = [dict(job, run_attempt=3, steps=[
                    {"name": "Report deferred Mac proof", "conclusion": "success"},
                ]) for job in github.jobs[RUN_ID]]
                self.assert_declines(github, "deferred Mac proof")

    def test_telemetry_records_acceptance_and_each_declined_candidate(self) -> None:
        accepted = []
        self.assertEqual(FakeGitHub().select(accepted.append), RUN_ID)
        self.assertEqual(accepted, [{"candidate": RUN_ID, "decision": "accept", "reason_code": "reused"}])
        declined = FakeGitHub()
        declined.archives[7] = receipt_zip(tree="d" * 40)
        records = []
        with self.assertRaises(selector.Decline):
            declined.select(records.append)
        self.assertEqual(records, [{
            "candidate": RUN_ID,
            "decision": "decline",
            "reason_code": "receipt_tree_mismatch",
        }])

    def test_observability_preserves_fixture_decisions(self) -> None:
        fixtures = (FakeGitHub(), FakeGitHub())
        fixtures[1].archives[7] = receipt_zip(tree="d" * 40)
        for github in fixtures:
            before = None
            try:
                before = github.select()
            except selector.Decline as error:
                before = (error.code, str(error))
            after = None
            try:
                after = github.select(lambda record: None)
            except selector.Decline as error:
                after = (error.code, str(error))
            self.assertEqual(after, before)

    def test_a_different_tree_is_never_reused(self) -> None:
        github = FakeGitHub()
        github.archives[7] = receipt_zip(tree="d" * 40)
        self.assert_declines(github, "receipt tree")

    def test_decline_paths_have_stable_reason_codes(self) -> None:
        cases = {
            "fork": ({"head_repository": {"full_name": "someone/vellum"}}, "foreign_head_repository"),
            "wrong event": ({"event": "merge_group"}, "wrong_event"),
            "wrong workflow": ({"path": ".github/workflows/other.yml"}, "wrong_workflow"),
            "wrong head": ({"head_sha": "e" * 40}, "wrong_head"),
            "old": ({"run_started_at": "2026-11-04T05:59:59Z"}, "age_out_of_range"),
            "bad job": ({"conclusion": "failure"}, "run_not_successful"),
        }
        for name, (change, code) in cases.items():
            with self.subTest(case=name):
                github = FakeGitHub()
                github.runs[0].update(change)
                records = []
                with self.assertRaises(selector.Decline):
                    github.select(records.append)
                self.assertEqual(records[0]["reason_code"], code)


    def test_a_receipt_archive_with_extra_files_is_refused(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as bundle:
            bundle.writestr(selector.RECEIPT_FILE, "{}")
            bundle.writestr("other.json", "{}")
        github = FakeGitHub()
        github.archives[7] = buffer.getvalue()
        self.assert_declines(github, "receipt artifact holds")

    def test_a_newer_run_that_did_not_succeed_blocks_an_older_success(self) -> None:
        for state in (("completed", "failure"), ("completed", "cancelled"), ("in_progress", None), ("queued", None)):
            for start in ("2026-11-04T11:00:00Z", "2026-11-04T10:00:00Z"):
                for run_id in (RUN_ID - 1, RUN_ID + 1):
                    with self.subTest(state=state, start=start, run_id=run_id):
                        github = FakeGitHub()
                        newer = dict(github.runs[0], id=run_id, status=state[0], conclusion=state[1],
                                     run_started_at=start)
                        github.runs.append(newer)
                        self.assert_declines(github, "/".join(map(str, state)))
                        # Another repository's run on the same commit says nothing about ours.
                        newer["head_repository"] = {"full_name": "fork/vellum"}
                        self.assertEqual(github.select(), RUN_ID)

    def test_the_newest_matching_run_wins_and_older_failures_do_not_block(self) -> None:
        github = FakeGitHub()
        older = copy.deepcopy(github.runs[0])
        older.update(id=RUN_ID - 5, conclusion="failure", run_started_at="2026-11-04T09:59:59Z")
        github.runs.insert(0, older)
        self.assertEqual(github.select(), RUN_ID)

    def test_exactly_the_bound_is_still_reused(self) -> None:
        github = FakeGitHub()
        github.runs[0]["run_started_at"] = "2026-11-04T06:00:00Z"
        self.assertEqual(github.select(), RUN_ID)

    def test_other_runs_on_the_head_cannot_page_the_real_one_out(self) -> None:
        github = FakeGitHub()
        real = github.runs[0]
        forks = []
        for index in range(150):
            fork = copy.deepcopy(real)
            fork.update(id=RUN_ID + 1 + index, head_repository={"full_name": "fork/vellum"})
            forks.append(fork)
        github.runs = forks + [real]
        self.assertEqual(github.select(), RUN_ID)
        self.assertTrue(any("page=2" in query for query in github.queries))

    def test_no_runs_declines(self) -> None:
        github = FakeGitHub()
        github.runs = []
        self.assert_declines(github, "no pull_request run")


    def test_fork_heads_failed_or_unfinished_runs_are_refused(self) -> None:
        cases = {
            "fork": ({"head_repository": {"full_name": "someone/vellum"}}, "outside"),
            "no head repository": ({"head_repository": None}, "outside"),
            "failure": ({"conclusion": "failure"}, "completed/failure"),
            "in progress": ({"status": "in_progress", "conclusion": None}, "in_progress"),
            "merge queue run": ({"event": "merge_group"}, "merge_group run"),
            "other workflow": ({"path": ".github/workflows/other.yml"}, "other.yml"),
            "other head": ({"head_sha": "e" * 40}, "ran head"),
            "boolean id": ({"id": True}, "invalid ID"),
            "boolean attempt": ({"run_attempt": True}, "invalid attempt"),
            "float attempt": ({"run_attempt": 2.0}, "invalid attempt"),
            "older than the bound": ({"run_started_at": "2026-11-04T05:59:59Z"}, "outside"),
            "from the future": ({"run_started_at": "2026-11-04T12:00:01Z"}, "outside"),
            "unparseable start": ({"run_started_at": "yesterday"}, "not a UTC timestamp"),
            "missing start": ({"run_started_at": None}, "not a UTC timestamp"),
        }
        for name, (change, fragment) in cases.items():
            with self.subTest(case=name):
                github = FakeGitHub()
                github.runs[0].update(change)
                self.assert_declines(github, fragment)

    def test_both_proof_jobs_must_succeed_in_the_latest_attempt(self) -> None:
        for name in selector.PROOF_JOBS:
            for change, fragment in (
                ({"conclusion": "skipped"}, "skipped"),
                ({"conclusion": "failure"}, "failure"),
                ({"run_attempt": ATTEMPT - 1}, "attempt 1"),
            ):
                with self.subTest(job=name, change=change):
                    github = FakeGitHub()
                    for job in github.jobs[RUN_ID]:
                        if job["name"] == name:
                            job.update(change)
                    self.assert_declines(github, fragment)
            with self.subTest(job=name, change="missing"):
                github = FakeGitHub()
                github.jobs[RUN_ID] = [
                    job for job in github.jobs[RUN_ID] if job["name"] != name
                ]
                self.assert_declines(github, f"0 {name} jobs")
            with self.subTest(job=name, change="duplicated"):
                github = FakeGitHub()
                github.jobs[RUN_ID].append(dict(github.jobs[RUN_ID][0], name=name))
                self.assert_declines(github, f"2 {name} jobs")

    def test_receipt_must_come_from_this_run_and_attempt(self) -> None:
        cases = {
            "no artifact": (lambda g: g.artifacts.update({RUN_ID: []}), "no tree receipt"),
            "expired": (lambda g: g.artifacts[RUN_ID][0].update(expired=True), "no tree receipt"),
            "other run's artifact": (
                lambda g: g.artifacts[RUN_ID][0].update(workflow_run={"id": 1}),
                "no tree receipt",
            ),
            "earlier attempt only": (
                lambda g: g.archives.update({7: receipt_zip(run_attempt=ATTEMPT - 1)}),
                "no tree receipt",
            ),
            "other run id": (lambda g: g.archives.update({7: receipt_zip(run_id=1)}), "run_id"),
            "other repository": (
                lambda g: g.archives.update({7: receipt_zip(repository="x/y")}), "repository",
            ),
            "other event": (
                lambda g: g.archives.update({7: receipt_zip(event="merge_group")}), "event",
            ),
            "other schema": (lambda g: g.archives.update({7: receipt_zip(schema="v0")}), "schema"),
            "boolean run id": (
                lambda g: g.archives.update({7: receipt_zip(run_id=True)}), "run_id",
            ),
            "boolean attempt": (
                lambda g: g.archives.update({7: receipt_zip(run_attempt=True)}), "no tree receipt",
            ),
            "expired flag missing": (
                lambda g: g.artifacts[RUN_ID][0].pop("expired"), "no tree receipt",
            ),
        }
        for name, (mutate, fragment) in cases.items():
            with self.subTest(case=name):
                github = FakeGitHub()
                mutate(github)
                self.assert_declines(github, fragment)

    def test_a_cheap_lane_run_is_never_reused_as_a_gpu_proof(self) -> None:
        # The cheap pull-request lane succeeds in both proof jobs but writes no
        # tree receipt (its receipt steps skip), so the queue runs the full proof.
        github = FakeGitHub()
        github.artifacts[RUN_ID] = []
        self.assert_declines(github, "uploaded no tree receipt")
        workflow = WORKFLOW.read_text(encoding="utf-8")
        for step in ("Record the tree this pull-request proof covered", "Upload the proven-tree receipt"):
            block = workflow.split(f"      - name: {step}\n", 1)[1].split("\n      - name:", 1)[0]
            self.assertIn("steps.depth.outputs.cheap != 'true'", block, step)


def telemetry_zip(**changes) -> bytes:
    payload = {
        "schema": reporter.TELEMETRY_SCHEMA,
        "event": "merge_group",
        "repository": REPO,
        "merge_group_sha": HEAD,
        "run_id": 99,
        "run_attempt": 1,
        "job": "gpu-macos-arm64",
        "records": [
            {"candidate": RUN_ID, "decision": "decline", "reason_code": "receipt_missing"},
            {"candidate": RUN_ID, "decision": "accept", "reason_code": "reused"},
        ],
    }
    payload.update(changes)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(reporter.TELEMETRY_FILE, json.dumps(payload))
    return archive.getvalue()


class FakeReportGitHub:
    """Merge-group runs (newest first) paged like the real endpoint."""

    def __init__(self, runs, artifacts=None, archives=None) -> None:
        self.runs = runs
        self.artifacts = artifacts or {}
        self.archives = archives or {}
        self.queries: list[str] = []

    def api(self, path):
        self.queries.append(path)
        if "workflows/gpu-macos.yml/runs" in path:
            assert "event=merge_group" in path
            per_page = int(re.search(r"per_page=(\d+)", path).group(1))
            assert per_page <= 100, path
            page = int(re.search(r"[?&]page=(\d+)", path).group(1))
            return {"workflow_runs": self.runs[(page - 1) * per_page:page * per_page]}
        run_id = int(re.search(r"/runs/(\d+)/artifacts", path).group(1))
        found = self.artifacts.get(run_id, [])
        name = re.search(r"[?&]name=([^&]+)", path)
        if name:
            found = [a for a in found if a["name"] == name.group(1)]
        return {"artifacts": found}

    def download(self, path):
        return self.archives[int(re.search(r"/artifacts/(\d+)/zip", path).group(1))]

    def report(self, runs=1):
        return reporter.report(repository=REPO, runs=runs, api=self.api, download=self.download)


def merge_run(run_id=99, attempt=1):
    return {"id": run_id, "run_attempt": attempt, "head_sha": HEAD}


def telemetry_artifact(artifact_id, attempt=1, run_id=99, job=reporter.TELEMETRY_JOB):
    return {
        "id": artifact_id, "expired": False, "workflow_run": {"id": run_id},
        "name": f"{reporter.ARTIFACT_PREFIX}{job}-attempt-{attempt}",
    }


class ReportTests(unittest.TestCase):
    def test_report_tallies_recent_merge_group_artifacts(self) -> None:
        github = FakeReportGitHub(
            [merge_run()], {99: [telemetry_artifact(12)]}, {12: telemetry_zip()})
        result = github.report()
        self.assertEqual(result["reason_codes"], {"receipt_missing": 1, "reused": 1})
        self.assertEqual(result["decisions"], {"accept": 1, "decline": 1})
        self.assertEqual(result["artifacts_read"], 1)
        self.assertEqual(result["problems"], [])

    def test_a_window_larger_than_one_page_is_read_across_pages(self) -> None:
        runs = [merge_run(1000 - index) for index in range(250)]
        github = FakeReportGitHub(runs)
        result = github.report(runs=135)
        self.assertEqual(result["runs_read"], 135)
        self.assertEqual(result["run_ids"], [1000 - index for index in range(135)])
        run_queries = [q for q in github.queries if "workflows/gpu-macos.yml/runs" in q]
        self.assertEqual(len(run_queries), 2)
        self.assertIn("page=2", run_queries[1])

    def test_a_short_history_stops_paging(self) -> None:
        github = FakeReportGitHub([merge_run(1000 - index) for index in range(120)])
        self.assertEqual(github.report(runs=500)["runs_read"], 120)
        self.assertEqual(len([q for q in github.queries if "gpu-macos.yml/runs" in q]), 2)

    def test_a_rerun_that_changed_the_decision_counts_only_the_current_attempt(self) -> None:
        earlier = telemetry_zip(run_attempt=1, records=[
            {"candidate": RUN_ID, "decision": "decline", "reason_code": "receipt_missing"}])
        current = telemetry_zip(run_attempt=2, records=[
            {"candidate": RUN_ID, "decision": "accept", "reason_code": "reused"}])
        github = FakeReportGitHub(
            [merge_run(attempt=2)],
            {99: [telemetry_artifact(1, attempt=1), telemetry_artifact(2, attempt=2)]},
            {1: earlier, 2: current},
        )
        result = github.report()
        self.assertEqual(result["reason_codes"], {"reused": 1})
        self.assertEqual(result["decisions"], {"accept": 1})
        self.assertEqual(result["artifacts_not_current"], 0)

    def test_a_payload_for_another_repository_run_or_head_is_not_counted(self) -> None:
        for change in ({"repository": "x/y"}, {"run_id": 5}, {"merge_group_sha": "e" * 40},
                       {"run_attempt": None}, {"run_attempt": True}, {"run_id": True},
                       {"job": "decide"}, {"event": "pull_request"}):
            with self.subTest(change=change):
                github = FakeReportGitHub(
                    [merge_run()], {99: [telemetry_artifact(12)]}, {12: telemetry_zip(**change)})
                result = github.report()
                self.assertEqual(result["reason_codes"], {})
                self.assertEqual(result["artifacts_not_current"], 1)

    def test_a_malformed_record_or_artifact_is_named_and_does_not_abort(self) -> None:
        bad_records = telemetry_zip(records=[
            "text", {"decision": ["x"], "reason_code": "a"},
            {"decision": "decline", "reason_code": "receipt_missing", "candidate": "7"},
            {"candidate": RUN_ID, "decision": "accept", "reason_code": "reused"},
        ])
        github = FakeReportGitHub(
            [merge_run()],
            {99: [telemetry_artifact(12)], 98: [telemetry_artifact(13, run_id=98)],
             97: [telemetry_artifact(14, run_id=97)]},
            {12: bad_records, 13: b"not a zip", 14: telemetry_zip(run_id=97, records=[])},
        )
        github.runs = [merge_run(99), merge_run(98), merge_run(97)]
        result = github.report(runs=3)
        self.assertEqual(result["reason_codes"], {"reused": 1})
        self.assertEqual(
            sorted((p["artifact_id"], p.get("record")) for p in result["problems"]),
            [(12, 0), (12, 1), (12, 2), (13, None)],
        )

    def test_a_non_object_artifact_payload_is_a_named_problem(self) -> None:
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr(reporter.TELEMETRY_FILE, "[]")
        github = FakeReportGitHub([merge_run()], {99: [telemetry_artifact(12)]}, {12: archive.getvalue()})
        self.assertEqual([p["artifact_id"] for p in github.report()["problems"]], [12])


    def test_telemetry_beyond_the_first_artifact_page_is_still_found(self) -> None:
        # Run 99 holds 150 unrelated artifacts before the telemetry one; the
        # report asks for the exact current-attempt name, so it is found.
        noise = [{"id": 1000 + i, "name": f"other-{i}", "expired": False} for i in range(150)]
        github = FakeReportGitHub(
            [merge_run()], {99: noise + [telemetry_artifact(12)]}, {12: telemetry_zip()})
        result = github.report()
        self.assertEqual(result["reason_codes"], {"receipt_missing": 1, "reused": 1})
        self.assertEqual(result["runs_without_telemetry"], [])

    def test_a_run_without_current_telemetry_is_listed(self) -> None:
        github = FakeReportGitHub([merge_run(99), merge_run(98, attempt=2)], {
            99: [telemetry_artifact(12)], 98: [telemetry_artifact(13, attempt=1, run_id=98)]},
            {12: telemetry_zip(), 13: telemetry_zip(run_id=98)})
        result = github.report(runs=2)
        self.assertEqual(result["runs_without_telemetry"], [98])
        self.assertEqual(result["artifacts_read"], 1)

    def test_a_missing_collection_is_an_error_not_an_empty_tally(self) -> None:
        for broken in ("workflows/gpu-macos.yml/runs", "/artifacts"):
            with self.subTest(broken):
                github = FakeReportGitHub([merge_run()], {99: [telemetry_artifact(12)]}, {12: telemetry_zip()})
                original = github.api
                def api(path, original=original, broken=broken):
                    return {} if broken in path else original(path)
                with self.assertRaises(ValueError):
                    reporter.report(repository=REPO, runs=1, api=api, download=github.download)

    def test_a_duplicate_current_artifact_is_counted_for_neither(self) -> None:
        github = FakeReportGitHub(
            [merge_run()], {99: [telemetry_artifact(12), telemetry_artifact(13)]},
            {12: telemetry_zip(), 13: telemetry_zip()})
        result = github.report()
        self.assertEqual(result["reason_codes"], {})
        self.assertEqual(len(result["problems"]), 1)

    def test_an_unsupported_decision_is_a_named_problem(self) -> None:
        github = FakeReportGitHub([merge_run()], {99: [telemetry_artifact(12)]}, {12: telemetry_zip(records=[
            {"candidate": None, "decision": "maybe", "reason_code": "x"}])})
        result = github.report()
        self.assertEqual(result["decisions"], {})
        self.assertEqual([p["record"] for p in result["problems"]], [0])

    def test_a_boolean_run_id_candidate_is_emitted_as_null_and_reported(self) -> None:
        github = FakeGitHub()
        github.runs[0]["id"] = True
        records = []
        with self.assertRaises(selector.Decline):
            github.select(on_reason=records.append)
        self.assertEqual(records, [{"candidate": None, "decision": "decline", "reason_code": "invalid_run_id"}])
        stored = FakeReportGitHub([merge_run()], {99: [telemetry_artifact(12)]},
                                  {12: telemetry_zip(records=records)})
        result = stored.report()
        self.assertEqual(result["reason_codes"], {"invalid_run_id": 1})
        self.assertEqual(result["problems"], [])


class MainTelemetryTests(unittest.TestCase):
    """Telemetry is best effort: it can never change what the selector decides."""

    def run_main(self, github, telemetry, *, decline=False):
        from contextlib import redirect_stderr, redirect_stdout
        from unittest import mock
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = ["--repository", REPO, "--merge-group-sha", "f" * 40,
                "--run-id", "7", "--run-attempt", "2", "--job", "gpu-macos-arm64"]
        if telemetry is not None:
            argv += ["--telemetry-file", str(telemetry)]
        with mock.patch.object(selector, "queue_commit", return_value=(TREE, HEAD)), \
             mock.patch.object(selector, "gh_api", github.api), \
             mock.patch.object(selector, "gh_download", github.download), \
             mock.patch.object(selector, "datetime") as clock, \
             redirect_stdout(stdout), redirect_stderr(stderr):
            clock.now.return_value = NOW
            clock.strptime = datetime.strptime
            status = selector.main(argv)
        return status, stdout.getvalue()

    def fixtures(self):
        accept = FakeGitHub()
        declined = FakeGitHub()
        declined.archives[7] = receipt_zip(tree="d" * 40)
        return accept, declined

    def test_an_unwritable_telemetry_destination_keeps_status_and_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            blocked = Path(directory) / "missing-dir" / "t.json"
            for github, expected in zip(self.fixtures(), ((0, f"{RUN_ID}\n"), (selector.NO_REUSE, ""))):
                with self.subTest(expected=expected):
                    self.assertEqual(self.run_main(github, blocked), expected)
                    self.assertEqual(self.run_main(github, None), expected)
                    # A directory where the file should go is just as unwritable.
                    self.assertEqual(self.run_main(github, Path(directory)), expected)

    def test_telemetry_binds_the_run_attempt_and_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "t.json"
            self.assertEqual(self.run_main(FakeGitHub(), target), (0, f"{RUN_ID}\n"))
            payload = json.loads(target.read_text())
            self.assertEqual(
                (payload["run_id"], payload["run_attempt"], payload["job"], payload["repository"],
                 payload["merge_group_sha"]), (7, 2, "gpu-macos-arm64", REPO, "f" * 40))
            self.assertEqual(payload["records"][0]["reason_code"], "reused")

    def test_a_lost_candidate_and_operation_are_recorded_without_reuse(self) -> None:
        def failing(path, operation):
            github = FakeGitHub()
            original = github.api
            def api(value):
                if operation in value:
                    raise RuntimeError("boom")
                return original(value)
            github.api = api
            return github
        with tempfile.TemporaryDirectory() as directory:
            for fragment, operation in (("/jobs?", "list_jobs"), ("/artifacts?", "list_artifacts")):
                with self.subTest(operation=operation):
                    target = Path(directory) / f"{operation}.json"
                    self.assertEqual(self.run_main(failing(None, fragment), target), (selector.NO_REUSE, ""))
                    self.assertEqual(json.loads(target.read_text())["records"], [{
                        "candidate": RUN_ID, "decision": "decline",
                        "reason_code": "api_error", "operation": operation}])
            github = FakeGitHub()
            def download(path):
                raise OSError("down")
            github.download = download
            target = Path(directory) / "download.json"
            self.assertEqual(self.run_main(github, target), (selector.NO_REUSE, ""))
            self.assertEqual(json.loads(target.read_text())["records"], [{
                "candidate": RUN_ID, "decision": "decline",
                "reason_code": "api_error", "operation": "download_receipt"}])
            github = FakeGitHub()
            github.api = lambda path: (_ for _ in ()).throw(RuntimeError("down"))
            target = Path(directory) / "runs.json"
            self.assertEqual(self.run_main(github, target), (selector.NO_REUSE, ""))
            self.assertEqual(json.loads(target.read_text())["records"], [{
                "candidate": None, "decision": "decline",
                "reason_code": "api_error", "operation": "list_runs"}])

    def test_an_undecodable_receipt_is_not_reported_as_an_api_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            for name, archive in (("zip", b"not a zip"), ("json", zipped(selector.RECEIPT_FILE, b"{"))):
                with self.subTest(name):
                    github = FakeGitHub()
                    github.archives[7] = archive
                    target = Path(directory) / f"{name}.json"
                    self.assertEqual(self.run_main(github, target), (selector.NO_REUSE, ""))
                    self.assertEqual(json.loads(target.read_text())["records"], [{
                        "candidate": RUN_ID, "decision": "decline",
                        "reason_code": "receipt_undecodable", "operation": "decode_receipt"}])

    def test_a_lost_candidate_still_ends_the_selection_as_before(self) -> None:
        # Decision parity: an operation failure on the newest run must not let
        # an older run be accepted in its place.
        github = FakeGitHub()
        older_id = RUN_ID - 5
        older = copy.deepcopy(github.runs[0])
        older["id"] = older_id
        github.runs.append(older)
        github.jobs[older_id] = github.jobs[RUN_ID]
        # The older candidate has its own artifact and a receipt that names it.
        github.artifacts[older_id] = [
            dict(github.artifacts[RUN_ID][0], id=8, workflow_run={"id": older_id})]
        github.archives[8] = receipt_zip(run_id=older_id)
        # Positive control: with the newest run gone, the older one is accepted.
        newest = github.runs.pop(0)
        self.assertEqual(github.select(), older_id)
        github.runs.insert(0, newest)
        original = github.api
        checked: list[str] = []
        def api(path):
            checked.append(path)
            if f"/runs/{RUN_ID}/jobs" in path:
                raise RuntimeError("boom")
            return original(path)
        github.api = api
        with self.assertRaises(selector.OperationFailed):
            github.select()
        self.assertFalse(any(f"/runs/{older_id}/" in path for path in checked))


def zipped(name: str, data: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr(name, data)
    return buffer.getvalue()


QUEUE_CODES = {
    "git_error", "head_mismatch", "invalid_merge_group_sha", "malformed_object_id",
    "wrong_parent_count",
}


class ReasonCodeTests(unittest.TestCase):
    """Every way a reuse is refused names which key input differed."""

    def code_for(self, github) -> str:
        records = []
        with self.assertRaises((selector.Decline, selector.OperationFailed)):
            github.select(records.append)
        self.assertTrue(records)
        return records[-1]["reason_code"]

    def test_each_code_is_emitted_by_its_own_case(self) -> None:
        def mutate_run(**change):
            def apply(github):
                github.runs[0].update(change)
            return apply
        def mutate_receipt(**change):
            def apply(github):
                github.archives[7] = receipt_zip(**change)
            return apply
        def job(**change):
            def apply(github):
                github.jobs[RUN_ID][0].update(change)
            return apply
        cases = {
            "no_candidate": lambda g: g.runs.clear(),
            "invalid_run_id": mutate_run(id=True),
            "invalid_attempt": mutate_run(run_attempt=True),
            "invalid_start_time": mutate_run(run_started_at="yesterday"),
            "age_out_of_range": mutate_run(run_started_at="2026-11-04T05:59:59Z"),
            "wrong_event": mutate_run(event="merge_group"),
            "wrong_workflow": mutate_run(path=".github/workflows/other.yml"),
            "wrong_head": mutate_run(head_sha="e" * 40),
            "foreign_head_repository": mutate_run(head_repository={"full_name": "x/y"}),
            "run_not_successful": mutate_run(conclusion="failure"),
            "pr_mac_deferred": job(steps=[{"name": "Report deferred Mac proof", "conclusion": "success"}]),
            "proof_job_count": lambda g: g.jobs[RUN_ID].pop(),
            "proof_job_not_successful": job(conclusion="failure"),
            "receipt_missing": lambda g: g.artifacts.update({RUN_ID: []}),
            "receipt_shape": lambda g: g.archives.update({7: zipped("other.json", b"{}")}),
            "receipt_schema_mismatch": mutate_receipt(schema="v0"),
            "receipt_event_mismatch": mutate_receipt(event="merge_group"),
            "receipt_repository_mismatch": mutate_receipt(repository="x/y"),
            "receipt_run_id_mismatch": mutate_receipt(run_id=1),
            "receipt_tree_mismatch": mutate_receipt(tree="d" * 40),
            "receipt_undecodable": lambda g: g.archives.update({7: b"junk"}),
        }
        for code, mutate in cases.items():
            with self.subTest(code=code):
                github = FakeGitHub()
                mutate(github)
                self.assertEqual(self.code_for(github), code)
        # Every code the source can emit is exercised by a case here or in the
        # tests named below; a new or renamed code fails this until it is tested.
        elsewhere = {
            "api_error", "api_shape", "git_error", "head_mismatch", "invalid_merge_group_sha",
            "malformed_object_id", "no_reusable_proof", "too_many_candidates",
            "wrong_parent_count",
        }
        source = SCRIPT.read_text(encoding="utf-8")
        emitted = set(re.findall(r'decline\(\s*"([a-z_]+)"', source))
        emitted |= {f"receipt_{key}_mismatch" for key in ("schema", "event", "repository", "run_id", "tree")}
        emitted |= set(re.findall(r'code: str = "([a-z_]+)"', source))
        emitted |= set(re.findall(r'code="([a-z_]+)"', source))
        self.assertEqual(emitted - elsewhere, set(cases))
        self.assertEqual(elsewhere, QUEUE_CODES | {
            "api_error", "api_shape", "no_reusable_proof", "too_many_candidates"})

    def test_a_malformed_api_response_keeps_the_candidate_and_is_not_an_api_error(self) -> None:
        for name, mutate, operation in (
            ("jobs not an object", lambda g: g.jobs.update({RUN_ID: []}), "list_jobs"),
            ("job not an object", lambda g: g.jobs.update({RUN_ID: ["x"]}), "list_jobs"),
            ("artifacts not an object", lambda g: g.artifacts.update({RUN_ID: "x"}), "list_artifacts"),
        ):
            with self.subTest(name):
                github = FakeGitHub()
                mutate(github)
                original = github.api
                def api(path, original=original, github=github):
                    value = original(path)
                    if "/jobs?" in path and github.jobs[RUN_ID] == []:
                        return []
                    if "/artifacts?" in path and github.artifacts[RUN_ID] == "x":
                        return "x"
                    return value
                github.api = api
                records = []
                with self.assertRaises(selector.OperationFailed):
                    github.select(records.append)
                self.assertEqual(records, [{
                    "candidate": RUN_ID, "decision": "decline",
                    "reason_code": "api_shape", "operation": operation}])

    def test_a_malformed_run_listing_is_recorded_as_api_shape(self) -> None:
        github = FakeGitHub()
        github.runs = ["not a run"]
        records = []
        with self.assertRaises(selector.OperationFailed):
            github.select(records.append)
        self.assertEqual(records, [{
            "candidate": None, "decision": "decline",
            "reason_code": "api_shape", "operation": "list_runs"}])

    def test_too_many_candidates_is_a_code(self) -> None:
        github = FakeGitHub()
        github.runs = [dict(github.runs[0], id=RUN_ID + n) for n in range(1000)]
        records = []
        with self.assertRaises(selector.Decline) as caught:
            github.select(records.append)
        self.assertEqual(caught.exception.code, "too_many_candidates")
        self.assertEqual(records[-1]["reason_code"], "too_many_candidates")

    def test_a_single_decline_with_other_candidates_ends_in_no_reusable_proof(self) -> None:
        github = FakeGitHub()
        github.runs[0]["conclusion"] = "failure"
        with self.assertRaises(selector.Decline) as caught:
            github.select()
        self.assertEqual(caught.exception.code, "no_reusable_proof")


class QueueCommitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "test")
        self.git("config", "commit.gpgsign", "false")
        (self.root / "base").write_text("base\n")
        self.git("add", "base")
        self.git("commit", "-q", "-m", "base")
        self.git("checkout", "-q", "-b", "topic")
        (self.root / "topic").write_text("topic\n")
        self.git("add", "topic")
        self.git("commit", "-q", "-m", "topic")
        self.topic = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "main")
        (self.root / "main").write_text("main\n")
        self.git("add", "main")
        self.git("commit", "-q", "-m", "main")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def git(self, *arguments: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), *arguments],
            check=True, text=True, capture_output=True,
        ).stdout.strip()

    def test_merge_commit_yields_its_tree_and_second_parent(self) -> None:
        self.git("merge", "-q", "--no-ff", "-m", "queue", "topic")
        head = self.git("rev-parse", "HEAD")
        tree, pull_head = selector.queue_commit(self.root, head)
        self.assertEqual(tree, self.git("rev-parse", "HEAD^{tree}"))
        self.assertEqual(pull_head, self.topic)

    def test_a_non_merge_or_mismatched_head_declines(self) -> None:
        head = self.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(selector.Decline, "1 parents"):
            selector.queue_commit(self.root, head)
        with self.assertRaisesRegex(selector.Decline, "is not the merge-group commit"):
            selector.queue_commit(self.root, "f" * 40)
        with self.assertRaisesRegex(selector.Decline, "full lowercase SHA"):
            selector.queue_commit(self.root, "HEAD")

    def test_every_queue_commit_refusal_has_its_own_code(self) -> None:
        from unittest import mock
        head = self.git("rev-parse", "HEAD")
        def code(call) -> str:
            with self.assertRaises(selector.Decline) as caught:
                call()
            return caught.exception.code
        self.assertEqual(code(lambda: selector.queue_commit(self.root, "HEAD")), "invalid_merge_group_sha")
        self.assertEqual(code(lambda: selector.queue_commit(self.root, "f" * 40)), "head_mismatch")
        self.assertEqual(code(lambda: selector.queue_commit(self.root, head)), "wrong_parent_count")
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(code(lambda: selector.queue_commit(Path(empty), head)), "git_error")
        self.git("merge", "-q", "--no-ff", "-m", "queue", "topic")
        merged = self.git("rev-parse", "HEAD")
        real = selector.git
        def malformed(root, *arguments):
            return "zz" if arguments[:2] == ("rev-parse", "HEAD^{tree}") else real(root, *arguments)
        with mock.patch.object(selector, "git", malformed):
            self.assertEqual(code(lambda: selector.queue_commit(self.root, merged)), "malformed_object_id")

    def test_an_unexpected_error_is_recorded_as_api_error_and_runs_the_full_proof(self) -> None:
        from contextlib import redirect_stderr, redirect_stdout
        from unittest import mock
        target = self.root / "telemetry.json"
        stdout = io.StringIO()
        with mock.patch.object(selector, "queue_commit", side_effect=RuntimeError("boom")), \
             redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            status = selector.main([
                "--repository", REPO, "--merge-group-sha", "f" * 40,
                "--telemetry-file", str(target)])
        self.assertEqual((status, stdout.getvalue()), (selector.NO_REUSE, ""))
        self.assertEqual(json.loads(target.read_text())["records"], [{
            "candidate": None, "decision": "decline", "reason_code": "api_error"}])

    def test_main_declines_with_exit_3_and_prints_nothing(self) -> None:
        head = self.git("rev-parse", "HEAD")
        stdout = io.StringIO()
        from contextlib import redirect_stderr, redirect_stdout
        with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            status = selector.main([
                "--repository", REPO, "--merge-group-sha", head, "--root", str(self.root),
            ])
        self.assertEqual(status, selector.NO_REUSE)
        self.assertEqual(stdout.getvalue(), "")


def job_steps(text: str, job: str) -> list[tuple[str, str]]:
    """Return (name, if-expression) for every step of one job."""
    body = re.search(rf"^  {re.escape(job)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", text, re.M | re.S)
    assert body, job
    steps = []
    for block in re.split(r"^      - ", body.group(1), flags=re.M)[1:]:
        name = re.match(r"name: (.*)", block)
        condition = re.search(r"^        if: (.*)$", block, re.M)
        steps.append((name.group(1) if name else "", condition.group(1) if condition else ""))
    return steps


def in_proof_job(text: str, old: str, new: str) -> str:
    """Replace the first `old` inside gpu-macos-arm64, not in decide's copy."""
    start = text.index("\n  gpu-macos-arm64:\n")
    position = text.index(old, start)
    return text[:position] + new + text[position + len(old):]


REUSE_IF = (
    "(github.event_name == 'merge_group' && steps.classify.outputs.unaffected != 'true') "
    "|| (github.event_name == 'push' && github.ref == 'refs/heads/main')"
)
GPU_GATE = (
    "steps.classify.outputs.unaffected != 'true' && steps.depth.outputs.cheap != 'true' "
    "&& steps.reuse.outputs.run_id == ''"
)
# The steps the cheap pull-request lane keeps (a pull request never reuses a proof,
# so these skip only on the classifier's verdict and the lane itself).
PR_MAC_GATE = "steps.pr-mac.outputs.skip != 'true'"
PR_MAC_EVIDENCE_GATE = PR_MAC_GATE + " && steps.pr-mac.outputs.failed != 'true'"
STERILE_DECISION_GATE = "needs.gpu-macos-arm64.outputs.mac_decision_failed != 'true'"
CHEAP_KEPT_GATE = "steps.classify.outputs.unaffected != 'true' && steps.reuse.outputs.run_id == ''"
CHEAP_KEPT_STEPS = {
    "Size builds to this runner",
    "Download and verify the locked Skia and Dawn archive",
    "Set up the authoring toolchain",
    "Start the exact release source contract",
    "Build the installed TypeScript and JSX Phase 3 fixture",
}
# Run only in a cheap pull-request lane, which is never a reused queue run.
JOIN_STEP = "Verify the exact release source contract"
CHEAP_ONLY_STEPS = {
    "Build the cheap pull-request slice": "steps.classify.outputs.unaffected != 'true' && steps.depth.outputs.cheap == 'true'",
    "Run the pr-fast tests": "steps.classify.outputs.unaffected != 'true' && steps.depth.outputs.cheap == 'true'",
    "Prove the cheap lane was allowed": "always() && steps.classify.outputs.unaffected != 'true' && steps.depth.outputs.cheap == 'true'",
}
DEPTH_STEP = "Choose the pull-request proof depth"
CLOCK_STEP = "Check changed tests that read a clock"
# test_ci_runner_policy.py holds this step to a byte-exact canonical text
# shared with the release finalizer, so it carries no condition. It only
# fetches and verifies a digest-pinned archive, so a reused run still passes it
# or fails closed.
UNGATED_GPU_STEPS = {"Fetch and verify the pinned Pulp view-audio archive"}
# Runs only when a proof is reused: the external-state checks the reused run
# performed against the world as it was then.
RECHECK_STEP = "Re-check the external state a reused proof read"
TELEMETRY_STEP = "Upload GPU proof reuse telemetry"
AGREE_STEP = "Agree with the early decision"
STERILE_GATE = (
    "needs.gpu-macos-arm64.outputs.unaffected != 'true' && "
    "needs.gpu-macos-arm64.outputs.cheap != 'true' && "
    "needs.gpu-macos-arm64.outputs.reused_run == ''"
)
# The in-VM sterile journey (VELLUM_STERILE_CONSUMER_MODE): two leading steps
# under the switch, and trailing steps that only keep evidence, restore the
# sealed tree or record the outcome. The seal, download and journey steps carry
# GPU_GATE like every proof step.
STERILE_VM_SCOPE = (
    f"{PR_MAC_GATE} && ((vars.VELLUM_STERILE_CONSUMER_MODE == 'shadow' || vars.VELLUM_STERILE_CONSUMER_MODE == 'proof-vm') "
    "&& (github.event_name == 'merge_group' || github.event_name == 'pull_request'))"
)
STERILE_VM_LEADING_STEPS = (
    "Record the starting environment for the in-VM sterile journey",
    "Choose where the sterile-consumer journey runs",
)
STERILE_VM_TRAILING_STEPS = {
    "Retain the in-VM journey evidence": f"always() && {PR_MAC_EVIDENCE_GATE} && {GPU_GATE} && steps.sterile-seal.outcome == 'success'",
    "Restore the sealed checkout and build outputs":
        f"always() && {PR_MAC_EVIDENCE_GATE} && {GPU_GATE} && steps.sterile-seal.conclusion == 'success'",
    "Record where the sterile-consumer journey ran":
        f"always() && {PR_MAC_EVIDENCE_GATE} && {GPU_GATE} && steps.sterile-mode.outputs.mode != ''",
}
# The classifier's own trailing guard (scripts/test_classify_gpu_proof.py).
GUARD_STEP = "Prove a skipped proof was allowed"
# Run only when the classifier skipped the proof (so never in a reused run) to
# record what a later push needs to prove it may report that skip.
SKIP_RECEIPT_STEPS = {
    "Record the classifier-skip equivalence receipt",
    "Upload the classifier-skip equivalence receipt",
}
SKIP_RECEIPT_IF = "steps.classify.outputs.unaffected == 'true' && github.event_name == 'merge_group'"
# Runs before the proof to avoid spending a runner on a destroyed merge group.
DESTROYED_GROUP_STEP = "Stop a proof whose merge group no longer exists"


def assert_reuse_wiring(test: unittest.TestCase, text: str) -> None:
    steps = job_steps(text, "gpu-macos-arm64")
    test.assertEqual(steps[0], (DESTROYED_GROUP_STEP, "github.event_name == 'merge_group'"))
    test.assertEqual(steps[1][0], "Validate the Mac routing decision")
    test.assertEqual(steps[2], ("Report deferred Mac proof", "steps.pr-mac.outputs.skip == 'true'"))
    steps = steps[3:]
    # The in-VM sterile journey's starting environment is recorded before
    # checkout, only under its switch; the steps prove nothing.
    for name, condition in steps[:len(STERILE_VM_LEADING_STEPS)]:
        test.assertEqual(condition, STERILE_VM_SCOPE, name)
    test.assertEqual([name for name, _ in steps[:len(STERILE_VM_LEADING_STEPS)]],
                     list(STERILE_VM_LEADING_STEPS))
    steps = steps[len(STERILE_VM_LEADING_STEPS):]
    names = [name for name, _ in steps]
    names = [name for name in names if name != TELEMETRY_STEP]
    reuse = names.index("Reuse an identical-tree proof")
    test.assertEqual(
        dict(steps)[names[reuse]],
        REUSE_IF,
    )
    # Checkout, the release identity, the classifier and the proof depth precede the decision.
    test.assertEqual(reuse, 4)
    # A deferred run checks out too, so the identity needs no guard the tag replay must model.
    test.assertEqual(steps[:2], [("Check out full preserved Vellum history without credentials", ""),
                                 ("Derive the release identity from CMakeLists.txt", "")])
    test.assertEqual(names[2], "Classify the change against the base's rules")
    test.assertEqual(names[3], DEPTH_STEP)
    for name, condition in steps[reuse + 1:]:
        if name in UNGATED_GPU_STEPS:
            test.assertEqual(condition, PR_MAC_GATE, name)
            continue
        if name == RECHECK_STEP:
            test.assertEqual(condition, "steps.reuse.outputs.run_id != ''", name)
            continue
        if name == TELEMETRY_STEP:
            test.assertEqual(
                condition,
                "always() && github.event_name == 'merge_group' && steps.classify.outputs.unaffected != 'true' && steps.depth.outputs.cheap != 'true'",
                name,
            )
            continue
        if name == "Refuse to build off a Mac":
            # Fails a build that would run off a Mac; it proves nothing.
            test.assertEqual(condition, "runner.os != 'macOS' && steps.classify.outputs.unaffected != 'true' "
                             f"&& steps.reuse.outputs.run_id == '' && {PR_MAC_GATE}", name)
            continue
        if name == AGREE_STEP:
            # Compares the early decision with this job's; it proves nothing.
            test.assertEqual(condition, f"needs.decide.result == 'success' && {PR_MAC_GATE} "
                             "&& needs.decide.outputs.pr_mac != 'full' && (vars.VELLUM_GPU_PREDECIDE == 'on' "
                             "|| needs.decide.outputs.pr_mac != '')", name)
            continue
        if name in SKIP_RECEIPT_STEPS:
            test.assertEqual(condition, SKIP_RECEIPT_IF, name)
            continue
        if name in CHEAP_ONLY_STEPS:
            expected = CHEAP_ONLY_STEPS[name]
            if name == "Prove the cheap lane was allowed":
                expected = expected.replace("always() && ", f"always() && {PR_MAC_GATE} && ")
            else:
                expected += f" && {PR_MAC_GATE}"
            test.assertEqual(condition, expected, name)
            continue
        if name == JOIN_STEP:
            # Joined once per lane: the cheap lane's join, then the full proof's.
            test.assertIn(condition, (f"{CHEAP_ONLY_STEPS['Build the cheap pull-request slice']} && {PR_MAC_GATE}", GPU_GATE), name)
            continue
        if name == CLOCK_STEP:
            test.assertEqual(condition, "github.event_name == 'pull_request' && "
                             f"(steps.pr-mac.outputs.skip == 'true' || ({CHEAP_KEPT_GATE}))", name)
            continue
        if name in CHEAP_KEPT_STEPS:
            test.assertEqual(condition, f"{CHEAP_KEPT_GATE} && {PR_MAC_GATE}", name)
            continue
        if name == GUARD_STEP:
            test.assertEqual(condition, f"always() && {PR_MAC_GATE} && steps.classify.outputs.unaffected == 'true'", name)
            continue
        if name in STERILE_VM_TRAILING_STEPS:
            test.assertEqual(condition, STERILE_VM_TRAILING_STEPS[name], name)
            continue
        if name == "Upload retained GPU evidence":
            test.assertEqual(condition, f"always() && {PR_MAC_EVIDENCE_GATE} && {GPU_GATE} && steps.destroyed-group.outcome != 'failure'", name)
            continue
        # No subTest here: a mutation test must see this failure raised.
        test.assertNotIn("||", condition, f"gpu-macos-arm64 {name!r}")
        test.assertTrue(
            condition.startswith(f"{GPU_GATE} && ") or condition in (
                GPU_GATE, f"always() && {GPU_GATE}"
            ),
            f"gpu-macos-arm64 {name!r} runs in a reused queue run: if: {condition!r}",
        )
    # The agreement check sits between the decision and the re-check.
    test.assertEqual(names[reuse + 1:reuse + 4], [AGREE_STEP, "Refuse to build off a Mac", RECHECK_STEP])
    test.assertIn("verify_extraction.py", text)
    receipt = dict(steps)["Record the tree this pull-request proof covered"]
    test.assertEqual(receipt, f"{GPU_GATE} && github.event_name == 'pull_request'")
    test.assertGreater(
        names.index("Record the tree this pull-request proof covered"),
        names.index("Prove installed HTML import through DesignIR and GPU capture"),
    )
    test.assertIn(
        "reused_run: ${{ steps.reuse.outputs.run_id }}", text,
    )
    sterile = job_steps(text, "sterile-consumer")
    test.assertEqual(sterile.pop(0), ("Refuse a failed Mac routing decision",
                                    "needs.gpu-macos-arm64.outputs.mac_decision_failed == 'true'"))
    test.assertEqual(
        sterile[0],
        ("Report the reused sterile-consumer proof",
         "needs.gpu-macos-arm64.outputs.reused_run != ''"),
    )
    test.assertEqual(sterile[1], ("Report a change the proof does not cover",
                                  "needs.gpu-macos-arm64.outputs.unaffected == 'true'"))
    test.assertEqual(sterile[2], (
        "Report the cheap pull-request lane",
        "needs.gpu-macos-arm64.outputs.unaffected != 'true' && needs.gpu-macos-arm64.outputs.cheap == 'true'"))
    for name, condition in sterile[3:]:
        test.assertNotIn("||", condition, f"sterile-consumer {name!r}")
        test.assertTrue(
            condition.startswith(f"{STERILE_GATE} && ")
            or condition.startswith(f"always() && {STERILE_DECISION_GATE} && {STERILE_GATE} && ")
            or condition in (STERILE_GATE, f"always() && {STERILE_DECISION_GATE} && {STERILE_GATE}"),
            f"sterile-consumer {name!r} runs in a reused queue run: if: {condition!r}",
        )


def assert_sdk_mismatch_wiring(test: unittest.TestCase, text: str) -> None:
    job = text.split("\n  gpu-macos-arm64:\n", 1)[1].split("\n  sterile-consumer:\n", 1)[0]
    blocks = re.split(r"^      - name: ", job, flags=re.M)[1:]
    steps = {block.split("\n", 1)[0]: block for block in blocks}
    proof_name = "Prove the installed SDK artifact is reproducible"
    upload_name = "Keep both SDK builds when they differ"
    test.assertIn(proof_name, steps)
    test.assertIn(upload_name, steps)
    proof, upload = steps[proof_name], steps[upload_name]
    test.assertRegex(proof, r"(?m)^        id: sdk-reproducible$")
    test.assertLess(list(steps).index(proof_name), list(steps).index(upload_name))
    test.assertEqual(
        dict(job_steps(text, "gpu-macos-arm64"))[upload_name],
        f"{GPU_GATE} && failure() && steps.sdk-reproducible.outcome == 'failure'",
    )
    test.assertRegex(upload, r"(?m)^        uses: actions/upload-artifact@[0-9a-f]{40}$")
    test.assertIn("          name: vellum-sdk-reproducibility-mismatch\n", upload)
    paths = re.search(r"(?m)^          path: \|\n((?:            .+\n)+)", upload)
    test.assertIsNotNone(paths)
    test.assertEqual([line.strip() for line in paths.group(1).splitlines()], [
        "${{ runner.temp }}/sdk-first/*.tar.gz",
        "${{ runner.temp }}/sdk-first/*-provider.dSYM.zip",
        "${{ runner.temp }}/sdk-second/*.tar.gz",
        "${{ runner.temp }}/sdk-second/*-provider.dSYM.zip",
    ])
    for build in ("first", "second"):
        test.assertIn(f'{build}="$RUNNER_TEMP/sdk-{build}"', proof)
    test.assertIn("          retention-days: 7\n", upload)


class WorkflowWiringTests(unittest.TestCase):
    def test_sdk_mismatch_keeps_both_archives_only_after_a_failed_proof(self) -> None:
        assert_sdk_mismatch_wiring(self, WORKFLOW.read_text(encoding="utf-8"))

    def test_sdk_mismatch_wiring_mutations_fail(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        upload = text.split("      - name: Keep both SDK builds when they differ\n", 1)[1]
        upload = "      - name: Keep both SDK builds when they differ\n" + upload.split("\n      - name:", 1)[0]
        mutations = {"removed upload": text.replace(upload, "", 1)}
        for old, new in (
            ("id: sdk-reproducible", "id: wrong-proof"),
            ("failure()", "success()"),
            ("steps.sdk-reproducible.outcome == 'failure'", "steps.sdk-reproducible.outcome == 'skipped'"),
            ("steps.sdk-reproducible.outcome", "steps.other-proof.outcome"),
            ("steps.classify.outputs.unaffected != 'true' && ", ""),
            ("steps.depth.outputs.cheap != 'true' && ", ""),
            ("steps.reuse.outputs.run_id == '' && ", ""),
            ("${{ runner.temp }}/sdk-first/*.tar.gz", "${{ runner.temp }}/wrong-first/*.tar.gz"),
            ("${{ runner.temp }}/sdk-second/*.tar.gz", "${{ runner.temp }}/wrong-second/*.tar.gz"),
        ):
            if old.startswith("id:"):
                mutations[old] = text.replace(old, new, 1)
            else:
                self.assertIn(old, upload)
                mutations[old] = text.replace(upload, upload.replace(old, new, 1), 1)
        for name, mutated in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual(mutated, text)
                with self.assertRaises(AssertionError):
                    assert_sdk_mismatch_wiring(self, mutated)

    def test_a_telemetry_upload_failure_cannot_fail_the_proof_job(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assert_telemetry_upload_is_nonblocking(text)
        mutated = text.replace(
            "        # Telemetry only: an upload failure must never fail the proof job.\n"
            "        continue-on-error: true\n", "", 1)
        self.assertNotEqual(mutated, text)
        with self.assertRaises(AssertionError):
            self.assert_telemetry_upload_is_nonblocking(mutated)

    def assert_telemetry_upload_is_nonblocking(self, text: str) -> None:
        block = text.split(f"      - name: {TELEMETRY_STEP}\n", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("\n        continue-on-error: true\n", "\n" + block)
        self.assertIn("name: vellum-gpu-proof-reuse-${{ github.job }}-attempt-${{ github.run_attempt }}", block)

    def test_neither_reuse_step_runs_the_selector_from_the_candidate_checkout(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("python3 -I scripts/select_reusable_gpu_proof.py", text)
        self.assertEqual(text.count('git show "$tip:scripts/select_reusable_gpu_proof.py"'), 2)

    def test_every_proof_step_is_skipped_only_by_a_reuse_decision(self) -> None:
        assert_reuse_wiring(self, WORKFLOW.read_text(encoding="utf-8"))

    def test_wiring_mutations_fail(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        mutations = {
            "ungated build": text.replace(
                f"      - name: Build the release GPU slice\n        if: {GPU_GATE}\n",
                "      - name: Build the release GPU slice\n", 1,
            ),
            "reuse on pull requests": in_proof_job(
                text, f"        if: {REUSE_IF}\n",
                "        if: github.event_name != 'push'\n",
            ),
            "reuse on tags and dispatches": in_proof_job(
                text, f"        if: {REUSE_IF}\n",
                "        if: github.event_name != 'pull_request'\n",
            ),
            "ungated sterile journey": text.replace(
                "        id: journey\n"
                f"        if: {STERILE_GATE} && needs.gpu-macos-arm64.outputs.sterile_in_proof_vm != 'true'\n",
                "        id: journey\n", 1,
            ),
            "ungated in-VM sterile journey": text.replace(
                f"        if: {GPU_GATE} && steps.sterile-input.outcome == 'success'\n",
                "        if: steps.sterile-input.outcome == 'success'\n", 1,
            ),
            "in-VM journey outside its switch": text.replace(
                f"        if: {STERILE_VM_SCOPE}\n", "        if: github.event_name != 'push'\n", 1,
            ),
            "no external-state re-check": text.replace(
                f"      - name: {RECHECK_STEP}\n", "      - name: Re-check nothing\n", 1,
            ),
            "receipt on every event": text.replace(
                f"        if: {GPU_GATE} && github.event_name == 'pull_request'\n"
                "        shell: bash",
                f"        if: {GPU_GATE}\n        shell: bash", 1,
            ),
        }
        for name, mutated in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual(mutated, text)
                with self.assertRaises(AssertionError):
                    assert_reuse_wiring(self, mutated)

    def test_the_proof_jobs_are_never_skipped_by_job_condition(self) -> None:
        # A job skipped by its own `if` reports a passing required check, so
        # the reuse decision must stay at step level. Other job keys (such as
        # sterile-consumer's runner selection) may read the reuse outputs.
        def job_conditions(text: str, job: str) -> str:
            body = re.search(rf"^  {job}:\n(.*?)\n    steps:", text, re.M | re.S).group(1)
            return "\n".join(line for line in body.splitlines() if line.startswith("    if:"))

        text = WORKFLOW.read_text(encoding="utf-8")
        for job in selector.PROOF_JOBS:
            conditions = job_conditions(text, job)
            self.assertTrue(conditions, job)  # control: the guard is found
            for word in ("reuse", "unaffected", "classify"):
                self.assertNotIn(word, conditions, job)
        # Negative control: a reuse decision in sterile-consumer's guard is caught.
        guard = "    if: ${{ !cancelled() && (needs.gpu-macos-arm64.result == 'success' || "
        self.assertEqual(text.count(guard), 1)
        mutated = text.replace(guard, guard + "needs.gpu-macos-arm64.outputs.reused_run == '' || ", 1)
        self.assertIn("reuse", job_conditions(mutated, "sterile-consumer"))


def reuse_step_script(text: str) -> str:
    block = text.split("      - name: Reuse an identical-tree proof\n", 1)[1]
    body = block.split("        run: |\n", 1)[1]
    lines = []
    for line in body.splitlines():
        if line and not line.startswith("          "):
            break
        lines.append(line[10:])
    return "\n".join(lines).strip() + "\n"


class WrapperTests(unittest.TestCase):
    """The bash around the selector must turn anything but one ID into a full proof."""

    def run_wrapper(
        self, stdout: str, status: int, event: str = "merge_group",
        script: str = "select_reusable_gpu_proof.py", trusted: bool = True,
        tip: str = "ancestor", trusted_body: str | None = None,
    ) -> tuple[str, dict]:
        """Run the reuse step; return (GITHUB_OUTPUT, details).

        A merge-group selector is read from main's tip. The checkout's own
        copy always prints a different ID, so a run that used it is visible.
        """
        def fake(identifier: str, body_status: int, extra: str = "") -> str:
            return (
                "import json, os, sys\n"
                f"{extra}\n"
                "open(os.environ['ARGV_LOG'], 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                f"sys.stdout.write({identifier!r})\n"
                f"sys.exit({body_status})\n"
            )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            temp = Path(directory) / "runner-temp"
            root.mkdir()
            temp.mkdir()

            def git(*arguments: str) -> str:
                return subprocess.run(
                    ["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=t",
                     "-c", "commit.gpgsign=false", *arguments],
                    check=True, text=True, capture_output=True,
                ).stdout.strip()

            git("init", "-q")
            (root / "scripts").mkdir()
            trusted_text = trusted_body if trusted_body is not None else fake(stdout, status)
            (root / "scripts" / script).write_text(trusted_text if trusted else "pass\n")
            git("add", "-A")
            git("commit", "-q", "-m", "main tip")
            main_tip = git("rev-parse", "HEAD")
            if tip != "missing":
                git("update-ref", "refs/remotes/origin/main", main_tip)
            if event == "merge_group":
                # The candidate's own checkout carries a different selector.
                (root / "scripts" / script).write_text(fake("999\n", 0))
                git("add", "-A")
            git("commit", "-q", "--allow-empty", "-m", "candidate")
            if tip == "equal":
                git("update-ref", "refs/remotes/origin/main", git("rev-parse", "HEAD"))
            elif tip == "unrelated":
                git("checkout", "-q", "--orphan", "other")
                git("commit", "-q", "--allow-empty", "-m", "other")
                git("update-ref", "refs/remotes/origin/main", git("rev-parse", "HEAD"))
                git("checkout", "-q", "-f", "master" if git("branch", "--list", "master") else "main")
            head = git("rev-parse", "HEAD")
            output = temp / "github_output"
            output.write_text("")
            log = temp / "argv.log"
            environment = dict(
                os.environ, GITHUB_OUTPUT=str(output), GITHUB_SHA=head, RUNNER_TEMP=str(temp),
                GITHUB_EVENT_NAME=event, GITHUB_REPOSITORY=REPO, GITHUB_SERVER_URL="https://github.com",
                GITHUB_JOB="gpu-macos-arm64", GITHUB_RUN_ID="55", GITHUB_RUN_ATTEMPT="3",
                ARGV_LOG=str(log),
            )
            completed = subprocess.run(
                ["bash", "-e", "-c", reuse_step_script(WORKFLOW.read_text(encoding="utf-8"))],
                cwd=root, env=environment, capture_output=True, text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            telemetry = temp / "gpu-proof-reuse.json"
            return output.read_text(), {
                "argv": [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else [],
                "telemetry": json.loads(telemetry.read_text()) if telemetry.exists() else None,
                "stdout": completed.stdout,
            }

    def test_one_positive_id_is_the_only_reuse(self) -> None:
        self.assertEqual(self.run_wrapper("41000\n", 0)[0], "run_id=41000\n")

    def test_the_selector_comes_from_main_not_the_candidate_checkout(self) -> None:
        # The checkout's copy prints 999; only main's copy may decide.
        self.assertEqual(self.run_wrapper("41000\n", 0)[0], "run_id=41000\n")
        self.assertEqual(self.run_wrapper("", 3)[0], "")

    def test_without_a_verified_main_tip_the_full_proof_runs(self) -> None:
        for tip in ("missing", "equal", "unrelated"):
            with self.subTest(tip=tip):
                output, details = self.run_wrapper("41000\n", 0, tip=tip)
                self.assertEqual(output, "")
                self.assertEqual(details["argv"], [])
                self.assertEqual(
                    [r["reason_code"] for r in (details["telemetry"] or {"records": []})["records"]],
                    ["trusted_selector_unavailable"])
                self.assertEqual(details["telemetry"]["run_attempt"], 3)
                self.assertEqual(details["telemetry"]["run_id"], 55)

    def test_telemetry_flags_are_passed_only_to_a_selector_that_has_them(self) -> None:
        _, old = self.run_wrapper("41000\n", 0)
        self.assertEqual(len(old["argv"]), 1)
        self.assertNotIn("--telemetry-file", old["argv"][0])
        body = (
            "import json, os, sys\n"
            "# accepts --telemetry-file --run-id --run-attempt --job\n"
            "open(os.environ['ARGV_LOG'], 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "sys.stdout.write('41000\\n')\n"
        )
        output, new = self.run_wrapper("", 0, trusted_body=body)
        self.assertEqual(output, "run_id=41000\n")
        argv = new["argv"][0]
        for flag, value in (("--run-id", "55"), ("--run-attempt", "3"), ("--job", "gpu-macos-arm64")):
            self.assertEqual(argv[argv.index(flag) + 1], value)
        self.assertTrue(argv[argv.index("--telemetry-file") + 1].endswith("gpu-proof-reuse.json"))

    def test_a_push_asks_the_merge_group_selector_and_never_the_pull_request_one(self) -> None:
        pushed = dict(event="push", script="select_reusable_merge_group_proof.py")
        self.assertEqual(self.run_wrapper("41000\n", 0, **pushed)[0], "run_id=41000\n")
        for stdout, status in (("", 0), ("41000\n", 3), ("garbage", 0), ("0\n", 0)):
            with self.subTest(stdout=stdout, status=status):
                self.assertEqual(self.run_wrapper(stdout, status, **pushed)[0], "")
        # The pull-request selector is not consulted for a push: with only it
        # present, a push runs the full proof.
        self.assertEqual(self.run_wrapper("41000\n", 0, event="push")[0], "")

    def test_anything_else_runs_the_full_proof(self) -> None:
        for stdout, status in (
            ("", 0), ("\n", 0), ("garbage", 0), ("41000\n41001\n", 0), ("0\n", 0),
            ("041000\n", 0), ("-1\n", 0), ("41000 \n", 0), ("41000\n", 3),
            ("41000\n", 1), ("run_id=1\n", 0), ("1;echo run_id=2\n", 0),
        ):
            with self.subTest(stdout=stdout, status=status):
                self.assertEqual(self.run_wrapper(stdout, status)[0], "")


if __name__ == "__main__":
    unittest.main()
