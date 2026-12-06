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
            for required in (f"head_sha={HEAD}", "event=pull_request", "status=success",
                             "per_page=100"):
                assert required in path, path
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
            "reason_code": "receipt_mismatch",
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

    def test_the_newest_matching_run_wins_and_older_failures_do_not_block(self) -> None:
        github = FakeGitHub()
        older = copy.deepcopy(github.runs[0])
        older.update(id=RUN_ID - 5, conclusion="failure")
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


class ReportTests(unittest.TestCase):
    def test_report_tallies_recent_merge_group_artifacts(self) -> None:
        payload = {
            "schema": reporter.TELEMETRY_SCHEMA,
            "event": "merge_group",
            "repository": REPO,
            "merge_group_sha": HEAD,
            "records": [
                {"candidate": RUN_ID, "decision": "decline", "reason_code": "receipt_missing"},
                {"candidate": RUN_ID, "decision": "accept", "reason_code": "reused"},
            ],
        }
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr(reporter.TELEMETRY_FILE, json.dumps(payload))
        queries = []
        def api(path):
            queries.append(path)
            if "workflows/gpu-macos.yml/runs" in path:
                return {"workflow_runs": [{"id": 99}]}
            return {"artifacts": [{
                "id": 12, "name": reporter.ARTIFACT_PREFIX + "decide", "expired": False,
            }]}
        result = reporter.report(repository=REPO, runs=1, api=api, download=lambda path: archive.getvalue())
        self.assertEqual(result["reason_codes"], {"receipt_missing": 1, "reused": 1})
        self.assertEqual(result["decisions"], {"accept": 1, "decline": 1})
        self.assertEqual(result["artifacts_read"], 1)
        self.assertTrue(any("event=merge_group" in query for query in queries))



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
    "(vars.VELLUM_STERILE_CONSUMER_MODE == 'shadow' || vars.VELLUM_STERILE_CONSUMER_MODE == 'proof-vm') "
    "&& (github.event_name == 'merge_group' || github.event_name == 'pull_request')"
)
STERILE_VM_LEADING_STEPS = (
    "Record the starting environment for the in-VM sterile journey",
    "Choose where the sterile-consumer journey runs",
)
STERILE_VM_TRAILING_STEPS = {
    "Retain the in-VM journey evidence": f"always() && {GPU_GATE} && steps.sterile-seal.outcome == 'success'",
    "Restore the sealed checkout and build outputs":
        f"always() && {GPU_GATE} && steps.sterile-seal.conclusion == 'success'",
    "Record where the sterile-consumer journey ran":
        f"always() && {GPU_GATE} && steps.sterile-mode.outputs.mode != ''",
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
    steps = steps[1:]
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
    test.assertEqual(names[2], "Classify the change against the base's rules")
    test.assertEqual(names[3], DEPTH_STEP)
    for name, condition in steps[reuse + 1:]:
        if name in UNGATED_GPU_STEPS:
            test.assertEqual(condition, "", name)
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
                             "&& steps.reuse.outputs.run_id == ''", name)
            continue
        if name == AGREE_STEP:
            # Compares the early decision with this job's; it proves nothing.
            test.assertEqual(condition, "needs.decide.result == 'success'", name)
            continue
        if name in SKIP_RECEIPT_STEPS:
            test.assertEqual(condition, SKIP_RECEIPT_IF, name)
            continue
        if name in CHEAP_ONLY_STEPS:
            test.assertEqual(condition, CHEAP_ONLY_STEPS[name], name)
            continue
        if name == JOIN_STEP:
            # Joined once per lane: the cheap lane's join, then the full proof's.
            test.assertIn(condition, (CHEAP_ONLY_STEPS["Build the cheap pull-request slice"], GPU_GATE), name)
            continue
        if name in CHEAP_KEPT_STEPS:
            test.assertEqual(condition, CHEAP_KEPT_GATE, name)
            continue
        if name == GUARD_STEP:
            test.assertEqual(condition, "always() && steps.classify.outputs.unaffected == 'true'", name)
            continue
        if name in STERILE_VM_TRAILING_STEPS:
            test.assertEqual(condition, STERILE_VM_TRAILING_STEPS[name], name)
            continue
        if name == "Upload retained GPU evidence":
            test.assertEqual(condition, f"always() && {GPU_GATE} && steps.destroyed-group.outcome != 'failure'", name)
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
            or condition.startswith(f"always() && {STERILE_GATE} && ")
            or condition in (STERILE_GATE, f"always() && {STERILE_GATE}"),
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
        "${{ runner.temp }}/sdk-second/*.tar.gz",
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
        guard = "    if: ${{ !cancelled() && needs.gpu-macos-arm64.result == 'success' && "
        self.assertEqual(text.count(guard), 1)
        mutated = text.replace(guard, guard + "needs.gpu-macos-arm64.outputs.reused_run == '' && ", 1)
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
        script: str = "select_reusable_gpu_proof.py",
    ) -> str:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(
                ["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=t",
                 "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "x"],
                check=True,
            )
            head = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()
            (root / "scripts").mkdir()
            (root / "scripts" / script).write_text(
                "import sys\n"
                f"sys.stdout.write({stdout!r})\n"
                f"sys.exit({status})\n"
            )
            output = root / "github_output"
            output.write_text("")
            environment = dict(
                os.environ, GITHUB_OUTPUT=str(output), GITHUB_SHA=head,
                GITHUB_EVENT_NAME=event, GITHUB_REPOSITORY=REPO, GITHUB_SERVER_URL="https://github.com",
            )
            completed = subprocess.run(
                ["bash", "-e", "-c", reuse_step_script(WORKFLOW.read_text(encoding="utf-8"))],
                cwd=root, env=environment, capture_output=True, text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            return output.read_text()

    def test_one_positive_id_is_the_only_reuse(self) -> None:
        self.assertEqual(self.run_wrapper("41000\n", 0), "run_id=41000\n")

    def test_a_push_asks_the_merge_group_selector_and_never_the_pull_request_one(self) -> None:
        pushed = dict(event="push", script="select_reusable_merge_group_proof.py")
        self.assertEqual(self.run_wrapper("41000\n", 0, **pushed), "run_id=41000\n")
        for stdout, status in (("", 0), ("41000\n", 3), ("garbage", 0), ("0\n", 0)):
            with self.subTest(stdout=stdout, status=status):
                self.assertEqual(self.run_wrapper(stdout, status, **pushed), "")
        # The pull-request selector is not consulted for a push: with only it
        # present, a push runs the full proof.
        self.assertEqual(self.run_wrapper("41000\n", 0, event="push"), "")

    def test_anything_else_runs_the_full_proof(self) -> None:
        for stdout, status in (
            ("", 0), ("\n", 0), ("garbage", 0), ("41000\n41001\n", 0), ("0\n", 0),
            ("041000\n", 0), ("-1\n", 0), ("41000 \n", 0), ("41000\n", 3),
            ("41000\n", 1), ("run_id=1\n", 0), ("1;echo run_id=2\n", 0),
        ):
            with self.subTest(stdout=stdout, status=status):
                self.assertEqual(self.run_wrapper(stdout, status), "")


if __name__ == "__main__":
    unittest.main()
