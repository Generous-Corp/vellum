#!/usr/bin/env python3
"""Tests for scripts/flake_exoneration.py.

scripts/fixtures/flake/unit.json holds real gpu-macos-arm64 job-log lines and
GitHub API answers for five of the
vellum.framework.plugin-view-host-reentrant-paint ejections of 2026-12-04, the
pull_request runs that failed the same way and the merge-group runs that
proved main's tips, with each suite trimmed to the tests around its failures.
Every control mutates one real input and must come out not excused.
scripts/test_flake_replay.py runs the same history checks over the untrimmed
captures of all eight ejections.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flake_exoneration as fx  # noqa: E402
import flake_policy  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures/flake"
UNIT = json.loads((FIXTURES / "unit.json").read_text(encoding="utf-8"))
EVIDENCE = UNIT["evidence"]
LOGS = UNIT["logs"]
REPO = EVIDENCE["repository"]
WORKSPACE = EVIDENCE["workspace"]
TEST = "vellum.framework.plugin-view-host-reentrant-paint"
REENTRANT = fx.Signature(TEST, "tools/framework-tests/plugin_view_host_reentrant_paint_test.mm", 114,
                         "CHECK(most_in_one_turn <= 1)",
                         "a_view_that_repaints_from_paint_attaches_without_recursing")
# What the rule decides for each real ejection in the fixture: the corroborating
# pull requests, or not excused (47294219960 also failed another test).
# scripts/test_flake_replay.py replaces these with all eight.
WOULD_EXCUSE = {"47309585773": [990, 997], "47318600741": [990, 997], "47416266583": [990, 997],
                "47427265715": [997, 1014]}
NOT_EXCUSED = {"47294219960": "2 failed CHECK lines"}
# The PR base the fake API reports for every pull request's tested head.
RECORDED_BASE = "2212eae2660821a59aee1b2f747591c6dcc68ca5"
# What each pull request's tested head changed against that base. A copy, so a
# test can change the pull request's current file list without changing it.
TESTED_HEAD_FILES = json.loads(json.dumps(EVIDENCE["pr_files"]))


def log(run: str, kind: str) -> str:
    return LOGS[f"{run}.{kind}"]


def group(run: str) -> dict[str, Any]:
    return EVIDENCE["groups"][run]


class FakeApi(fx.Api):
    """Serves the captured API answers; any path it does not know reads as unreadable."""

    def __init__(self, overrides: dict[str, Any] | None = None, *, pr_runs: dict[str, Any] | None = None,
                 groups: dict[str, Any] | None = None) -> None:
        super().__init__(REPO, deadline_seconds=60)
        self.overrides = overrides or {}
        self.pr_runs = EVIDENCE["pr_runs"] if pr_runs is None else pr_runs
        self.groups = EVIDENCE["groups"] if groups is None else groups
        self.calls: list[str] = []

    def suite_log(self, job: dict, conclusion: str) -> str | None:
        # Historical excerpts exercise the decision algorithm. The archive
        # reader has separate tests with complete, step-scoped API fixtures.
        if fx.step_conclusion(job, fx.FULL_SUITE_STEP) != conclusion:
            return None
        return self.job_log(job.get("id"))

    def answer(self, path: str) -> Any:
        url = urlparse(path)
        query = parse_qs(url.query)
        route = url.path.removeprefix(f"repos/{REPO}/")
        if route == "actions/workflows/gpu-macos.yml/runs" and query.get("event") == ["pull_request"]:
            if query.get("page") != ["1"]:
                return {"workflow_runs": []}
            runs = [dict(v, id=int(k), repository={"full_name": v["repository"]},
                         head_repository={"full_name": v["head_repository"]})
                    for k, v in self.pr_runs.items()]
            runs.sort(key=lambda r: r["created_at"], reverse=True)
            return {"workflow_runs": runs}
        if route == "actions/workflows/gpu-macos.yml/runs" and query.get("event") == ["merge_group"]:
            sha = query["head_sha"][0]
            run = EVIDENCE["main_proofs"].get(sha)
            return {"workflow_runs": [] if run is None else [main_proof_run(run, sha)]}
        m = re.fullmatch(r"actions/runs/(\d+)/jobs", route)
        if m:
            run = m.group(1)
            if run in self.pr_runs:
                steps = self.pr_runs[run]["steps"]
            elif run in EVIDENCE["main_proofs"].values():
                steps = [{"name": fx.FULL_SUITE_STEP, "conclusion": "success"},
                         {"name": fx.CHEAP_STEP, "conclusion": "skipped"}]
            else:
                return None
            return {"jobs": [{"name": fx.JOB_NAME, "id": int(run), "steps": steps}]}
        m = re.fullmatch(r"actions/jobs/(\d+)/logs", route)
        if m:
            return LOGS.get(f"{m.group(1)}.joblog")
        m = re.fullmatch(r"commits/([0-9a-f]{40})/pulls", route)
        if m:
            for v in self.pr_runs.values():
                if v["head_sha"] == m.group(1):
                    return [dict(p, base={"ref": "main", "sha": RECORDED_BASE})
                            for p in v["commit_pulls"]]
            return None
        m = re.fullmatch(r"pulls/(\d+)/files", route)
        if m:
            return EVIDENCE["pr_files"].get(m.group(1))
        m = re.fullmatch(r"compare/([0-9a-f]{40}|main)\.\.\.([0-9a-f]{40})", route)
        if m:
            base, head = m.groups()
            for v in self.groups.values():
                if v["head_sha"] == head and v["main_sha"] == base:
                    return v["compare"]
            for v in self.pr_runs.values():
                if v["head_sha"] == head:
                    if base == RECORDED_BASE:
                        # The tested head against the base its run recorded. A head
                        # that main has since absorbed still compares ahead of that
                        # base, with the pull request's own files.
                        if v["head_compare_status"] == "behind":
                            pr = str(v["commit_pulls"][0]["number"])
                            return {"status": "ahead", "files": TESTED_HEAD_FILES[pr],
                                    "commits": [], "total_commits": 0}
                        return {"status": v["head_compare_status"], "files": v["head_files"],
                                "commits": [], "total_commits": 0}
                    status = v["carries"].get(base)
                    return None if status is None else {"status": status}
        return None

    def raw(self, path: str) -> str | None:
        self.calls.append(path)
        value = self.overrides[path] if path in self.overrides else self.answer(path)
        if value is None:
            return None
        return value if isinstance(value, str) else json.dumps(value)


def main_proof_run(run: str, sha: str) -> dict[str, Any]:
    return {"id": int(run), "head_sha": sha, "event": "merge_group", "path": fx.WORKFLOW_PATH,
            "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}}


def args(run: str, temp: Path, *, suite: str | None = None, status: str = "serial 8\ncomplete\n",
         event: str = "merge_group", policy: dict | None = None, quarantines: dict | None = None) -> argparse.Namespace:
    g = group(run) if run in EVIDENCE["groups"] else None
    (temp / "suite.txt").write_text(log(run, "suite") if suite is None else suite, encoding="utf-8")
    (temp / "status").write_text(status, encoding="utf-8")
    (temp / "policy.json").write_text(json.dumps(policy or json.loads(
        (Path(__file__).resolve().parent / "flake_policy.json").read_text(encoding="utf-8"))), encoding="utf-8")
    qpath = None
    if quarantines is not None:
        qpath = temp / "quarantines.json"
        qpath.write_text(json.dumps(quarantines), encoding="utf-8")
    return argparse.Namespace(
        repo=REPO, event=event, merge_sha=g["head_sha"] if g else EVIDENCE["pr_runs"][run]["head_sha"],
        main_sha=g["main_sha"] if g else "2212eae2660821a59aee1b2f747591c6dcc68ca5", workspace=WORKSPACE,
        status_file=str(temp / "status"), output=[f"serial={temp / 'suite.txt'}"],
        quarantines=str(qpath) if qpath else None, policy=str(temp / "policy.json"),
        record_out=str(temp / "record.json"), run_id=run, run_attempt="1", now=None)


def judged_at(run: str) -> dt.datetime:
    source = EVIDENCE["groups"].get(run) or EVIDENCE["pr_runs"][run]
    return fx.parse_time(source["judged_at"])


def judge(run: str, api: fx.Api | None = None, now: dt.datetime | None = None, **kw: Any) -> dict[str, Any]:
    """The verdict on a captured run, as of the moment its suite failed."""
    with tempfile.TemporaryDirectory() as d:
        return fx.judge(args(run, Path(d), **kw), api=api or FakeApi(), now=now or judged_at(run))


class ParserTests(unittest.TestCase):
    def test_every_real_ejection_parses_into_one_consistent_run(self) -> None:
        for run in [*WOULD_EXCUSE, *NOT_EXCUSED, "47426831457"]:
            with self.subTest(run=run):
                runs = fx.parse_ctest(log(run, "suite"))
                self.assertEqual(len(runs), 1)
                self.assertIsNone(fx.consistency(runs[0]))
                failures = runs[0].failures()
                self.assertIn(TEST, [r.name for r in failures])

    def test_the_real_failure_yields_the_exact_signature(self) -> None:
        for run in WOULD_EXCUSE:
            with self.subTest(run=run):
                (result,) = fx.parse_ctest(log(run, "suite"))[0].failures()
                sig, why = fx.signature_of(result, WORKSPACE)
                self.assertEqual((sig, why), (REENTRANT, ""))

    def test_a_job_log_names_its_workspace_and_signature(self) -> None:
        seen = fx.read_job_log(log("47294358172", "joblog"))
        self.assertEqual(seen.workspace, WORKSPACE)
        self.assertEqual(seen.signatures, {REENTRANT})
        proof = fx.read_job_log(log(EVIDENCE["main_proofs"][group("47309585773")["main_sha"]], "joblog"))
        self.assertIn(TEST, proof.passed)
        self.assertNotIn(TEST, proof.not_passed)

    def test_ctest_stderr_inside_the_failed_list_is_tolerated(self) -> None:
        # The real 47416266583 log prints "Errors while running CTest" between
        # the list header and its one item.
        text = log("47416266583", "suite")
        self.assertIn("The following tests FAILED:\nErrors while running CTest\n", text)
        self.assertIsNone(fx.consistency(fx.parse_ctest(text)[0]))

    def test_failed_list_statuses_must_match_the_result(self) -> None:
        text = log("47309585773", "suite").replace("(Failed) framework gpu", "(Timeout) framework gpu")
        self.assertIn("failed-test statuses disagree", fx.consistency(fx.parse_ctest(text)[0]))

    def test_duplicate_failed_list_entries_are_rejected(self) -> None:
        text = log("47309585773", "suite")
        marker = "\t300 - vellum.framework.plugin-view-host-reentrant-paint (Failed) framework gpu\n"
        self.assertIn(marker, text)
        self.assertIn("printed a failed test more than once", fx.consistency(fx.parse_ctest(text.replace(marker, marker * 2))[0]))


class RealHistoryTests(unittest.TestCase):
    def test_the_corroborated_ejections_would_be_excused(self) -> None:
        for run, prs in WOULD_EXCUSE.items():
            with self.subTest(run=run):
                result = judge(run)
                self.assertTrue(result["excused"], result)
                self.assertFalse(result["acted"], "shadow mode must never act")
                self.assertEqual(result["tests"][0]["other_prs"], prs)
                self.assertEqual(result["tests"][0]["excused_by"], "corroboration")

    def test_the_other_ejections_would_not_be_excused(self) -> None:
        for run, why in NOT_EXCUSED.items():
            with self.subTest(run=run):
                result = judge(run)
                self.assertFalse(result["excused"])
                self.assertTrue(any(why in t["reason"] for t in result["tests"]), result["tests"])

    def test_a_pull_request_run_is_never_excused(self) -> None:
        result = judge("47426831457", event="pull_request")
        self.assertFalse(result["excused"])
        self.assertIn("only merge-group runs are judged, not 'pull_request'", result["run_reasons"])

    def test_a_pull_request_that_touches_the_test_never_corroborates(self) -> None:
        # Real: pull request #1019 changes a script that names the test.
        files = fx.changed_files(EVIDENCE["pr_files"]["1019"])
        self.assertIsNotNone(fx.touches(REENTRANT, files))

    def test_the_judge_reads_the_queue_once_and_stops_when_corroborated(self) -> None:
        api = FakeApi()
        judge("47309585773", api=api)
        self.assertLessEqual(api.logs_read, 4)


class ControlTests(unittest.TestCase):
    """A real failure is never excused."""

    def assert_not_excused(self, result: dict[str, Any]) -> None:
        self.assertFalse(result["excused"], result)
        self.assertFalse(result["acted"])

    def test_a_different_assertion_in_the_same_test(self) -> None:
        suite = log("47309585773", "suite").replace("CHECK(most_in_one_turn <= 1)", "CHECK(max_depth <= 1)")
        result = judge("47309585773", suite=suite)
        self.assert_not_excused(result)
        self.assertEqual(result["tests"][0]["signature"]["assertion"], "CHECK(max_depth <= 1)")
        self.assertEqual(result["tests"][0]["other_prs"], [])

    def test_the_same_assertion_on_a_different_line(self) -> None:
        suite = log("47309585773", "suite").replace("paint_test.mm:114:", "paint_test.mm:115:")
        self.assert_not_excused(judge("47309585773", suite=suite))

    def test_the_same_assertion_in_a_different_case(self) -> None:
        suite = log("47309585773", "suite").replace(
            "FAIL a_view_that_repaints_from_paint_attaches_without_recursing", "FAIL an_idle_view_stops")
        self.assert_not_excused(judge("47309585773", suite=suite))

    def test_a_second_failure_in_the_same_test(self) -> None:
        suite = log("47309585773", "suite").replace(
            "CHECK(most_in_one_turn <= 1) failed\n",
            "CHECK(most_in_one_turn <= 1) failed\n"
            f"  {WORKSPACE}/tools/framework-tests/plugin_view_host_reentrant_paint_test.mm:120: CHECK(depth <= 1) failed\n")
        result = judge("47309585773", suite=suite)
        self.assert_not_excused(result)
        self.assertIn("2 failed CHECK lines", result["tests"][0]["reason"])

    def test_an_exception_timeout_or_crash_is_never_a_flake(self) -> None:
        base = log("47309585773", "suite")
        for status in ("***Timeout", "***Exception: SegFault", "***Not Run"):
            with self.subTest(status=status):
                suite = base.replace("....................***Failed    2.70 sec",
                                     f"....................{status}    2.70 sec")
                self.assert_not_excused(judge("47309585773", suite=suite))
        thrown = base.replace("FAIL a_view", "  unexpected exception: boom\nFAIL a_view")
        self.assert_not_excused(judge("47309585773", suite=thrown))

    def test_a_check_outside_the_workspace(self) -> None:
        suite = log("47309585773", "suite").replace(WORKSPACE, "/tmp/elsewhere")
        self.assert_not_excused(judge("47309585773", suite=suite))

    def test_corroboration_only_from_merge_group_runs(self) -> None:
        # The other ejections all failed the same way, but as merge-group runs.
        runs = {}
        for run, g in EVIDENCE["groups"].items():
            if run == "47309585773":
                continue
            source = EVIDENCE["pr_runs"]["47294358172"]
            runs[run] = dict(source, event="merge_group", head_sha=g["head_sha"],
                             created_at="2026-12-04T09:00:00Z", updated_at="2026-12-04T09:30:00Z")
            self.assertIn(f"{run}.joblog", LOGS)
        result = judge("47309585773", api=FakeApi(pr_runs=runs))
        self.assert_not_excused(result)
        self.assertEqual(result["tests"][0]["other_prs"], [])

    def test_corroboration_only_from_the_groups_own_pull_request(self) -> None:
        runs = {k: dict(v, commit_pulls=[{"number": 986, "base": {"ref": "main"}}], pull_requests=[])
                for k, v in EVIDENCE["pr_runs"].items()}
        result = judge("47309585773", api=FakeApi(pr_runs=runs))
        self.assert_not_excused(result)

    def test_corroboration_from_pull_requests_inside_a_multi_entry_group(self) -> None:
        # The 47318600741 group carries #983, #984 and #992; relabel the real
        # corroborating runs as two of them.
        relabel = {990: 983, 997: 984}
        runs = {k: dict(v, commit_pulls=[{"number": relabel.get(v["commit_pulls"][0]["number"], 1), "base": {"ref": "main"}}],
                        pull_requests=[]) for k, v in EVIDENCE["pr_runs"].items()}
        result = judge("47318600741", api=FakeApi(pr_runs=runs))
        self.assert_not_excused(result)
        self.assertEqual(result["tests"][0]["other_prs"], [])
        # The pure rule refuses them too, whatever collected the candidates.
        now = judged_at("47318600741")
        cands = [fx.Candidate(str(i), pr, "f" * 40, now, {REENTRANT}, False, ()) for i, pr in enumerate((983, 984))]
        self.assertEqual(fx.corroborating_prs(REENTRANT, cands, {983, 984, 992}, now), {})
        self.assertEqual(sorted(fx.corroborating_prs(REENTRANT, cands, {992}, now)), [983, 984])

    def test_an_unread_main_proof_blocks_even_with_corroboration(self) -> None:
        g = group("47309585773")
        base = dict(event="merge_group", statuses={"serial": 8}, status_reason="",
                    outputs={"serial": log("47309585773", "suite")}, workspace=WORKSPACE,
                    scope=fx.scope_from_compare(g["compare"]), corroboration={REENTRANT: {990: "1", 997: "2"}},
                    quarantined=set())
        self.assertTrue(fx.verdict(fx.Evidence(main_passed={TEST: True}, **base))["excused"])
        for passed in (None, False):
            with self.subTest(passed=passed):
                self.assertFalse(fx.verdict(fx.Evidence(main_passed={TEST: passed}, **base))["excused"])

    def test_corroboration_uses_the_tested_head_scope_not_mutable_pr_files(self) -> None:
        # A later PR update can erase the current file list, but the historical
        # run's head compare remains the scope used by the judge.
        saved = dict(EVIDENCE["pr_files"])
        try:
            EVIDENCE["pr_files"]["990"] = []
            EVIDENCE["pr_files"]["997"] = []
            result = judge("47309585773")
        finally:
            EVIDENCE["pr_files"].clear()
            EVIDENCE["pr_files"].update(saved)
        self.assertTrue(result["excused"], result)

    def test_corroboration_from_copies_of_a_group_entry(self) -> None:
        # #990 and #997 rebuilt as copies of the group's #986: each tested head
        # carries the group's own change to the plug-in editor host.
        g = group("47309585773")
        copied = [f for f in g["compare"]["files"] if f["filename"].endswith("gpu_plugin_editor_host_mac.mm")]
        copied = [dict(copied[0], changed_lines="+    host.acceptsFirstMouse = YES;  // first press reaches the editor")]
        groups = {"47309585773": json.loads(json.dumps(g))}
        groups["47309585773"]["compare"]["files"] = [
            f if not f["filename"].endswith("gpu_plugin_editor_host_mac.mm") else copied[0]
            for f in g["compare"]["files"]]
        saved_files = json.loads(json.dumps(TESTED_HEAD_FILES))
        saved_runs = json.loads(json.dumps(EVIDENCE["pr_runs"]))
        try:
            TESTED_HEAD_FILES["990"] = TESTED_HEAD_FILES["990"] + copied
            for v in EVIDENCE["pr_runs"].values():
                if v["commit_pulls"][0]["number"] == 997:
                    v["head_files"] = v["head_files"] + copied
            result = judge("47309585773", api=FakeApi(groups=groups))
        finally:
            TESTED_HEAD_FILES.clear()
            TESTED_HEAD_FILES.update(saved_files)
            EVIDENCE["pr_runs"].clear()
            EVIDENCE["pr_runs"].update(saved_runs)
        self.assert_not_excused(result)
        # Control: the same group with the real, unrelated #990 and #997 is excused.
        self.assertTrue(judge("47309585773", api=FakeApi(groups=groups))["excused"])

    def test_a_tested_head_already_in_its_recorded_base_has_no_readable_scope(self) -> None:
        api = FakeApi()
        head = next(v["head_sha"] for v in EVIDENCE["pr_runs"].values() if v["head_compare_status"] == "behind")
        api.overrides[f"repos/{REPO}/compare/{RECORDED_BASE}...{head}"] = {
            "status": "behind", "files": [], "commits": [], "total_commits": 0}
        self.assertIsNone(fx.pr_change_files(api, 990, head, RECORDED_BASE))
        api.overrides[f"repos/{REPO}/compare/{RECORDED_BASE}...{head}"] = {
            "status": "identical", "files": [], "commits": [], "total_commits": 0}
        self.assertEqual(fx.pr_change_files(api, 990, head, RECORDED_BASE), ())

    def test_what_counts_as_a_shared_change(self) -> None:
        f = fx.ChangedFile
        manifest_a = f("scripts/ctest_classes.json", None, '+      "vellum.framework.first-mouse",\n+    ],')
        manifest_b = f("scripts/ctest_classes.json", None, '+      "vellum.provider-dead-strip",\n+    ],')
        self.assertIsNone(fx.shares_change([manifest_a], [manifest_b]), "different entries, one shared bracket")
        self.assertIsNotNone(fx.shares_change([manifest_a], [manifest_a]))
        self.assertIsNotNone(fx.shares_change([f("x.cpp", None, None)], [f("x.cpp", None, "+ anything at all here")]))
        renamed = f("y.cpp", "x.cpp", "+ the same moved line of code")
        self.assertIsNotNone(fx.shares_change([renamed], [f("x.cpp", None, "- the same moved line of code")]))
        self.assertIsNone(fx.shares_change([f("x.cpp", None, "+ a")], [f("z.cpp", None, "+ a")]))

    def test_corroboration_from_one_other_pull_request_is_not_enough(self) -> None:
        runs = {k: v for k, v in EVIDENCE["pr_runs"].items() if v["commit_pulls"][0]["number"] == 990}
        result = judge("47309585773", api=FakeApi(pr_runs=runs))
        self.assert_not_excused(result)
        self.assertEqual(result["tests"][0]["other_prs"], [990])

    def test_corroborating_heads_that_carry_a_group_pull_request(self) -> None:
        runs = {k: dict(v, carries={h: "ahead" for h in v["carries"]}) for k, v in EVIDENCE["pr_runs"].items()}
        self.assert_not_excused(judge("47309585773", api=FakeApi(pr_runs=runs)))

    def test_corroboration_whose_independence_is_unreadable(self) -> None:
        runs = {k: dict(v, carries={}) for k, v in EVIDENCE["pr_runs"].items()}
        self.assert_not_excused(judge("47309585773", api=FakeApi(pr_runs=runs)))

    def test_corroboration_outside_the_window(self) -> None:
        late = fx.parse_time("2026-12-05T12:00:00Z")
        self.assert_not_excused(judge("47309585773", now=late))
        early = fx.parse_time("2026-12-04T09:40:00Z")  # before #997's run finished
        result = judge("47309585773", now=early)
        self.assert_not_excused(result)

    def test_corroboration_ignores_matching_output_outside_the_suite(self) -> None:
        api = FakeApi()
        api.suite_log = lambda _job, _conclusion: None
        g = group("47309585773")
        candidates = fx.collect_candidates(api, {REENTRANT}, fx.scope_from_compare(g["compare"]),
                                           judged_at("47309585773"))
        self.assertEqual(candidates, [])

    def test_main_proof_ignores_matching_output_outside_the_suite(self) -> None:
        api = FakeApi()
        api.suite_log = lambda _job, _conclusion: None
        self.assertEqual(fx.main_tip_passed(api, group("47309585773")["main_sha"], [TEST]), {TEST: None})

    def test_a_pull_request_run_that_ran_only_the_cheap_lane(self) -> None:
        runs = {k: dict(v, steps=[{"name": fx.FULL_SUITE_STEP, "conclusion": "skipped"},
                                  {"name": fx.CHEAP_STEP, "conclusion": "failure"}])
                for k, v in EVIDENCE["pr_runs"].items()}
        self.assert_not_excused(judge("47309585773", api=FakeApi(pr_runs=runs)))

    def test_a_deferred_run_cannot_corroborate_a_queue_failure(self) -> None:
        runs = {k: dict(v, steps=[*v["steps"], {"name": "Report deferred Mac proof", "conclusion": "success"}])
                for k, v in EVIDENCE["pr_runs"].items()}
        self.assert_not_excused(judge("47309585773", api=FakeApi(pr_runs=runs)))

    def test_a_group_that_names_the_test_in_a_changed_line(self) -> None:
        g = json.loads(json.dumps(group("47309585773")))
        g["compare"]["files"][0]["changed_lines"] = "+    vellum_add_framework_test(plugin-view-host-reentrant-paint"
        result = judge("47309585773", api=FakeApi(groups={"47309585773": g}))
        self.assert_not_excused(result)
        self.assertIn("the group touches the test", result["tests"][0]["reason"])

    def test_a_group_file_without_a_patch(self) -> None:
        g = json.loads(json.dumps(group("47309585773")))
        g["compare"]["files"][0]["changed_lines"] = None
        self.assert_not_excused(judge("47309585773", api=FakeApi(groups={"47309585773": g})))

    def test_an_unreadable_or_truncated_change_scope(self) -> None:
        g = group("47309585773")
        path = f"repos/{REPO}/compare/{g['main_sha']}...{g['head_sha']}"
        self.assert_not_excused(judge("47309585773", api=FakeApi({path: None})))
        truncated = dict(g["compare"], total_commits=g["compare"]["total_commits"] + 1)
        self.assert_not_excused(judge("47309585773", api=FakeApi({path: truncated})))

    def test_main_tip_proof_unreadable_or_failing(self) -> None:
        g = group("47309585773")
        proof = EVIDENCE["main_proofs"][g["main_sha"]]
        self.assert_not_excused(judge("47309585773", api=FakeApi({f"repos/{REPO}/actions/jobs/{proof}/logs": None})))
        failing = log(proof, "joblog").replace("   Passed    2.70 sec", "***Failed    2.70 sec")
        result = judge("47309585773", api=FakeApi({f"repos/{REPO}/actions/jobs/{proof}/logs": failing}))
        self.assert_not_excused(result)
        self.assertIn("did not pass in the run that proved main's tip", result["tests"][0]["reason"])

    def test_every_github_read_failing(self) -> None:
        class Dead(FakeApi):
            def raw(self, path: str) -> str | None:
                return None
        self.assert_not_excused(judge("47309585773", api=Dead()))

    def test_a_status_file_that_is_missing_incomplete_or_odd(self) -> None:
        for status in ("", "serial 8\n", "serial 1\ncomplete\n", "serial 0\ncomplete\n",
                       "serial 8\nserial 8\ncomplete\n", "serial eight\ncomplete\n",
                       "serial 8\nother 8\ncomplete\n", "gpu 8\ncomplete\n",
                       "gpu 8\nother 8\ncomplete\ncomplete\n", "gpu 8\nother 8\n"):
            with self.subTest(status=status):
                self.assert_not_excused(judge("47309585773", status=status))

    def test_output_that_disagrees_with_its_summary(self) -> None:
        base = log("47309585773", "suite")
        dropped = re.sub(r"(?m)^299/333 Test #299: .*\n", "", base)
        self.assert_not_excused(judge("47309585773", suite=dropped))
        self.assert_not_excused(judge("47309585773", suite=base.replace("1 tests failed", "2 tests failed")))
        self.assert_not_excused(judge("47309585773", suite=base + base))

    def test_a_judge_crash_reports_no_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            a = args("47309585773", Path(d))
            argv = ["flake_exoneration.py", "judge", "--repo", REPO, "--event", "merge_group",
                    "--merge-sha", a.merge_sha, "--main-sha", a.main_sha, "--workspace", WORKSPACE,
                    "--status-file", a.status_file, "--output", a.output[0], "--policy", "/nonexistent",
                    "--record-out", str(Path(d) / "out/record.json")]
            original = fx.judge
            fx.judge = lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom"))
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(fx.main(argv), 1)
            finally:
                fx.judge = original


class ShadowJudgeTests(unittest.TestCase):
    """flake-shadow-judge.yml judges the uploaded suite after the gate has finished."""

    def input_dir(self, temp: Path, *, meta: Any = None, status: str = "serial 8\ncomplete\n") -> Path:
        root = temp / "input"
        (root / "flake/ctest").mkdir(parents=True)
        g = group("47309585773")
        meta = {"main_sha": g["main_sha"], "workspace": WORKSPACE} if meta is None else meta
        (root / "flake/meta.json").write_text(json.dumps(meta), encoding="utf-8")
        (root / "flake/ctest/status").write_text(status, encoding="utf-8")
        (root / "flake/ctest/serial.out").write_text(log("47309585773", "suite"), encoding="utf-8")
        return root

    def shadow_args(self, temp: Path, root: Path, policy: dict | None = None) -> argparse.Namespace:
        path = temp / "policy.json"
        path.write_text(json.dumps(policy) if policy else (Path(__file__).resolve().parent / "flake_policy.json")
                        .read_text(encoding="utf-8"), encoding="utf-8")
        return argparse.Namespace(repo=REPO, input=str(root), merge_sha=group("47309585773")["head_sha"],
                                  run_id="47309585773", run_attempt="1",
                                  now=fx.iso(judged_at("47309585773")), policy=str(path),
                                  record_out=str(temp / "record.json"), cmd="shadow")

    def test_the_uploaded_suite_gets_the_same_verdict_and_never_acts(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            temp = Path(d)
            a = self.shadow_args(temp, self.input_dir(temp), policy=ModeTests().enforce_policy(8))
            result = fx.shadow(a, api=FakeApi())
        self.assertTrue(result["excused"])
        self.assertEqual(result["tests"][0]["other_prs"], [990, 997])
        self.assertEqual((result["mode"], result["acted"]), ("shadow", False))

    def test_a_bad_input_is_not_excused_and_never_fails_the_workflow(self) -> None:
        cases = {"no workspace": {"main_sha": group("47309585773")["main_sha"]},
                 "a short main sha": {"main_sha": "2212eae", "workspace": WORKSPACE}}
        for name, meta in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                temp = Path(d)
                a = self.shadow_args(temp, self.input_dir(temp, meta=meta))
                original = fx.Api
                fx.Api = lambda repo: FakeApi()  # type: ignore[assignment]
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        code = fx.main(["flake_exoneration.py", "shadow", "--repo", REPO, "--input", a.input,
                                        "--merge-sha", a.merge_sha, "--run-id", a.run_id, "--now", a.now,
                                        "--policy", a.policy, "--record-out", a.record_out])
                finally:
                    fx.Api = original  # type: ignore[assignment]
                self.assertEqual(code, 0)
                record = Path(a.record_out)
                if record.is_file():
                    self.assertFalse(json.loads(record.read_text(encoding="utf-8"))["excused"])


class SuiteLogTests(unittest.TestCase):
    PASS = "1/1 Test #1: vellum.framework.x .... Passed 1.0 sec\n100% tests passed, 0 tests failed out of 1\n"
    FAIL = ("1/1 Test #1: vellum.framework.x ....***Failed 1.0 sec\n"
            "0% tests passed, 1 tests failed out of 1\nThe following tests FAILED:\n"
            "  1 - vellum.framework.x (Failed)\n")

    MARK = fx.FULL_SUITE_MARKER + "\n"

    def read(self, suite: str | None, conclusion: str = "success", **overrides: Any) -> str | None:
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(f"{fx.JOB_NAME}/7_Unrelated step.txt", self.PASS)
            if suite is not None:
                z.writestr(f"{fx.JOB_NAME}/8_{fx.FULL_SUITE_STEP}.txt", suite)
        api = fx.Api(REPO)
        paths = []
        def raw(path: str) -> bytes:
            paths.append(path)
            return buf.getvalue()
        api.raw_bytes = raw
        job = {"run_id": 11, "run_attempt": 2, "steps": [
            {"name": fx.FULL_SUITE_STEP, "conclusion": conclusion, "number": 8}], **overrides}
        result = api.suite_log(job, conclusion)
        if paths:
            self.assertEqual(paths, [f"repos/{REPO}/actions/runs/11/attempts/2/logs"])
        return result

    def test_exact_success_and_failure_step_logs_are_read(self) -> None:
        self.assertEqual(self.read(self.MARK + self.PASS), self.PASS)
        self.assertEqual(self.read(self.MARK + self.FAIL, "failure"), self.FAIL)

    def test_a_run_first_failure_cannot_stand_for_the_full_suite(self) -> None:
        # The run-first ctest failed and the step exited before the marker.
        self.assertIsNone(self.read(self.FAIL, "failure"))
        # Two markers (a test printing the line) are not one suite boundary.
        self.assertIsNone(self.read(self.MARK + self.FAIL + self.MARK, "failure"))
        # A run-first failure never reaches the suite's own failure list.
        first = self.FAIL.replace("vellum.framework.x", "vellum.first.y")
        log = self.read(first + self.MARK + self.FAIL, "failure")
        self.assertEqual(log, self.FAIL)
        self.assertNotIn("vellum.first.y", log or "")
        # A run-first failure plus a passing remainder is not a failed suite.
        self.assertIsNone(self.read(first + self.MARK + self.PASS, "failure"))

    def test_other_steps_and_inconsistent_suite_logs_are_rejected(self) -> None:
        for suite in (None, "no tests ran", self.PASS.replace("out of 1", "out of 2"),
                      self.PASS.split("100%")[0], self.FAIL):
            with self.subTest(suite=suite):
                self.assertIsNone(self.read(None if suite is None else self.MARK + suite))
        self.assertIsNone(self.read(self.MARK + self.PASS, "failure"))
        self.assertIsNone(self.read(self.MARK + self.PASS, run_attempt=None))
        self.assertIsNone(self.read(self.MARK + self.PASS, steps=[]))
        step = {"name": fx.FULL_SUITE_STEP, "conclusion": "success", "number": 8}
        self.assertIsNone(self.read(self.MARK + self.PASS, steps=[step, step]))


class VerdictRecordTests(unittest.TestCase):
    """Only main's separate judge may publish verdict records."""

    RUN = "47309585773"

    def api(self, producer: dict | None, record: dict | None = None) -> FakeApi:
        import zipfile
        name = fx.verdict_artifact(self.RUN)
        producer_id = (producer or {}).get("id", int(self.RUN))
        rec = record or {"schema": fx.RECORD_SCHEMA, "repository": REPO, "run_id": self.RUN, "excused": True,
                         "evidence_authority": "authenticated-suite"}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(fx.VERDICT_FILE, json.dumps(rec))
        overrides: dict[str, Any] = {
            f"repos/{REPO}/actions/runs/{self.RUN}": main_proof_run(self.RUN, "a" * 40),
            f"repos/{REPO}/actions/artifacts?name={name}&per_page=10": {"artifacts": [
                {"id": 5, "name": name, "expired": False, "workflow_run": {"id": producer_id}}]}}
        if producer:
            overrides[f"repos/{REPO}/actions/runs/{producer_id}"] = producer
        api = FakeApi(overrides)
        api.raw_bytes = lambda path: buf.getvalue()  # type: ignore[method-assign]
        return api

    def shadow_run(self, **kw: Any) -> dict:
        return {"id": 9, "status": "completed", "conclusion": "success", "path": fx.SHADOW_JUDGE_PATH, "event": "workflow_run", "head_branch": "main",
                "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}, **kw}

    def test_a_same_run_artifact_is_not_a_trusted_verdict(self) -> None:
        self.assertFalse(fx.trusted_producer(self.api(None),
                         {"workflow_run": {"id": int(self.RUN)}}, self.RUN))
        self.assertIsNone(fx.read_verdict_record(self.api(None), self.RUN))

    def test_trusted_writers(self) -> None:
        self.assertIsNotNone(fx.read_verdict_record(self.api(self.shadow_run()), self.RUN))

    def test_other_writers_and_records_are_refused(self) -> None:
        cases = {
            "failed producer": self.api(self.shadow_run(conclusion="failure")),
            "unfinished producer": self.api(self.shadow_run(status="in_progress")),
            "unattested old record": self.api(self.shadow_run(), {
                "schema": fx.RECORD_SCHEMA, "repository": REPO, "run_id": self.RUN, "excused": True}),
            "observation from main": self.api(self.shadow_run(), {
                "schema": fx.OBSERVATION_SCHEMA, "repository": REPO, "run_id": self.RUN,
                "excused": True, "evidence_authority": "observation-only"}),
            "another workflow": self.api(self.shadow_run(path=".github/workflows/rmlui.yml")),
            "a pull_request run": self.api(self.shadow_run(event="pull_request")),
            "a branch other than main": self.api(self.shadow_run(head_branch="feature")),
            "a fork": self.api(self.shadow_run(head_repository={"full_name": "someone/vellum"})),
            "a record for another run": self.api(None, {"schema": fx.RECORD_SCHEMA, "repository": REPO,
                                                         "run_id": "1", "excused": True}),
        }
        for name, api in cases.items():
            with self.subTest(name):
                self.assertIsNone(fx.read_verdict_record(api, self.RUN))


class ModeTests(unittest.TestCase):
    def enforce_policy(self, confirmed: int, days: int = 6) -> dict[str, Any]:
        now = judged_at("47309585773")
        since = now - dt.timedelta(days=days)
        return {"schema": flake_policy.SCHEMA, "mode": "enforce", "shadow_since": fx.iso(since),
                "confirmed": [{"run_id": 100 + i, "confirming_run_id": 200 + i, "pr": 1, "head_sha": "a" * 40,
                               "test": TEST, "decided_at": fx.iso(since + dt.timedelta(hours=1 + i)),
                               "confirmed_at": fx.iso(since + dt.timedelta(hours=2 + i))}
                              for i in range(confirmed)], "false_excusals": []}

    def test_shadow_records_the_would_excuse_verdict_and_does_not_act(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            a = args("47309585773", Path(d))
            result = fx.judge(a, api=FakeApi(), now=judged_at("47309585773"))
        self.assertEqual((result["mode"], result["excused"], result["acted"]), ("shadow", True, False))

    def test_even_a_graduated_policy_cannot_act_without_authenticated_evidence(self) -> None:
        acted = judge("47309585773", policy=self.enforce_policy(8))
        self.assertEqual((acted["mode"], acted["acted"]), ("shadow", False))
        self.assertEqual(acted["schema"], fx.OBSERVATION_SCHEMA)
        self.assertEqual(acted["evidence_authority"], "observation-only")
        self.assertIn(flake_policy.AUTHENTICATED_EVIDENCE_REQUIRED, acted["mode_reasons"])
        for policy in (self.enforce_policy(7), self.enforce_policy(8, days=4)):
            with self.subTest(policy=len(policy["confirmed"])):
                result = judge("47309585773", policy=policy)
                self.assertEqual((result["mode"], result["acted"]), ("shadow", False))

    def test_enforce_never_acts_on_a_failure_that_is_not_excused(self) -> None:
        result = judge("47294219960", policy=self.enforce_policy(8))
        self.assertEqual((result["mode"], result["acted"]), ("shadow", False))

    def test_main_exits_zero_only_when_it_acts(self) -> None:
        for policy, code in ((None, 1), (self.enforce_policy(8), 1)):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as d:
                a = args("47309585773", Path(d), policy=policy)
                argv = ["flake_exoneration.py", "judge", "--repo", REPO, "--event", "merge_group",
                        "--merge-sha", a.merge_sha, "--main-sha", a.main_sha, "--workspace", WORKSPACE,
                        "--status-file", a.status_file, "--output", a.output[0], "--policy", a.policy,
                        "--record-out", a.record_out, "--run-id", "47309585773"]
                original_api = fx.Api
                fx.Api = lambda repo: FakeApi()  # type: ignore[assignment]
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        got = self.run_at(argv)
                finally:
                    fx.Api = original_api  # type: ignore[assignment]
                self.assertEqual(got, code)
                record = json.loads(Path(a.record_out).read_text(encoding="utf-8"))
                self.assertEqual(record["schema"], fx.OBSERVATION_SCHEMA)
                self.assertTrue(record["excused"])

    def run_at(self, argv: list[str]) -> int:
        original = fx.judge
        fx.judge = lambda a: original(a, now=judged_at("47309585773"))  # type: ignore[assignment]
        try:
            return fx.main(argv)
        finally:
            fx.judge = original


if __name__ == "__main__":
    unittest.main()
