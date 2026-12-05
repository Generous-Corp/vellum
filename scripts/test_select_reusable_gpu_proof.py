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

    def select(self) -> int:
        return selector.select(
            repository=REPO, tree=TREE, head_sha=HEAD,
            api=self.api, download=self.download, now=lambda: NOW,
        )


class SelectorTests(unittest.TestCase):
    def assert_declines(self, github: FakeGitHub, fragment: str) -> None:
        with self.assertRaises(selector.Decline) as caught:
            github.select()
        self.assertIn(fragment, str(caught.exception))

    def test_reuses_a_successful_same_tree_pull_request_proof(self) -> None:
        self.assertEqual(FakeGitHub().select(), RUN_ID)

    def test_a_different_tree_is_never_reused(self) -> None:
        github = FakeGitHub()
        github.archives[7] = receipt_zip(tree="d" * 40)
        self.assert_declines(github, "receipt tree")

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
        for step in ("Record the tree this proof covered", "Upload the proven-tree receipt"):
            block = workflow.split(f"      - name: {step}\n", 1)[1].split("\n      - name:", 1)[0]
            self.assertIn("steps.depth.outputs.cheap != 'true'", block, step)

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


QUEUE_RUN = 42000
QUEUE_COMMIT = "d" * 40


class FakeQueueGitHub:
    """A merge-queue run that built a proof of TREE, and its receipt."""

    def __init__(self) -> None:
        self.runs = [self.run(QUEUE_RUN, QUEUE_COMMIT)]
        self.jobs = {QUEUE_RUN: self.proof_jobs(QUEUE_COMMIT)}
        self.artifacts = {QUEUE_RUN: [{
            "id": 9, "name": selector.RECEIPT_ARTIFACT, "expired": False,
            "workflow_run": {"id": QUEUE_RUN},
        }]}
        self.archives = {9: receipt_zip(
            event="merge_group", run_id=QUEUE_RUN, commit=QUEUE_COMMIT,
        )}
        self.queries: list[str] = []

    @staticmethod
    def run(run_id: int, commit: str) -> dict:
        return {
            "id": run_id,
            "run_attempt": ATTEMPT,
            "event": "merge_group",
            "path": selector.WORKFLOW_PATH,
            "head_sha": commit,
            "head_branch": f"gh-readonly-queue/main/pr-825-{'9' * 40}",
            "repository": {"full_name": REPO},
            "head_repository": {"full_name": REPO},
            "status": "completed",
            "conclusion": "success",
            "run_started_at": "2026-11-04T10:00:00Z",
        }

    @staticmethod
    def proof_jobs(commit: str) -> list:
        return [
            {"name": name, "conclusion": "success", "run_attempt": ATTEMPT, "head_sha": commit}
            for name in selector.PROOF_JOBS
        ]

    def api(self, path: str):
        self.queries.append(path)
        if "/actions/workflows/gpu-macos.yml/runs?" in path:
            for required in ("event=merge_group", "status=success",
                             "created=%3E%3D2026-11-04T06:00:00Z", "per_page=100"):
                assert required in path, path
            assert "head_sha" not in path, path
            page = int(re.search(r"[?&]page=(\d+)", path).group(1))
            return {"workflow_runs": self.runs[(page - 1) * 100:page * 100]}
        match = re.search(r"/actions/runs/(\d+)/(jobs|artifacts)\?", path)
        assert match, path
        run_id = int(match.group(1))
        if match.group(2) == "jobs":
            assert "filter=latest" in path, path
            return {"jobs": self.jobs.get(run_id, [])}
        return {"artifacts": self.artifacts.get(run_id, [])}

    def download(self, path: str) -> bytes:
        match = re.search(r"/actions/artifacts/(\d+)/zip$", path)
        assert match, path
        return self.archives[int(match.group(1))]

    def select(self) -> int:
        return selector.select_queue_proof(
            repository=REPO, tree=TREE, api=self.api, download=self.download,
            now=lambda: NOW,
        )


class QueueProofTests(unittest.TestCase):
    def assert_declines(self, github: FakeQueueGitHub, fragment: str) -> None:
        with self.assertRaises(selector.Decline) as caught:
            github.select()
        self.assertIn(fragment, str(caught.exception))

    def test_reuses_a_queue_run_that_built_this_tree(self) -> None:
        self.assertEqual(FakeQueueGitHub().select(), QUEUE_RUN)

    def test_a_queue_run_of_another_tree_is_never_reused(self) -> None:
        github = FakeQueueGitHub()
        github.archives[9] = receipt_zip(event="merge_group", run_id=QUEUE_RUN,
                                         commit=QUEUE_COMMIT, tree="e" * 40)
        self.assert_declines(github, "receipt tree")

    def test_a_queue_run_that_did_not_build_is_never_reused(self) -> None:
        # Reused, classifier-skipped and cheap runs upload no tree receipt, so
        # a reuse can never be reused again.
        github = FakeQueueGitHub()
        github.artifacts[QUEUE_RUN] = []
        self.assert_declines(github, "uploaded no tree receipt")

    def test_the_receipt_must_bind_this_run_attempt_and_commit(self) -> None:
        cases = {
            "pull-request receipt": ({"event": "pull_request"}, "receipt event"),
            "other run": ({"run_id": QUEUE_RUN + 1}, "receipt run_id"),
            "other commit": ({"commit": "f" * 40}, "receipt commit"),
            "other repository": ({"repository": "someone/vellum"}, "receipt repository"),
            "other schema": ({"schema": "vellum.gpu-proof-tree.v0"}, "receipt schema"),
            "boolean run id": ({"run_id": True}, "receipt run_id"),
            "no commit": ({"commit": None}, "receipt commit"),
        }
        for name, (change, fragment) in cases.items():
            with self.subTest(case=name):
                github = FakeQueueGitHub()
                fields = {"event": "merge_group", "run_id": QUEUE_RUN, "commit": QUEUE_COMMIT}
                fields.update(change)
                github.archives[9] = receipt_zip(**fields)
                self.assert_declines(github, fragment)
        # A receipt from another attempt is not this attempt's receipt.
        github = FakeQueueGitHub()
        github.archives[9] = receipt_zip(event="merge_group", run_id=QUEUE_RUN,
                                         commit=QUEUE_COMMIT, run_attempt=ATTEMPT - 1)
        self.assert_declines(github, "uploaded no tree receipt")

    def test_only_a_successful_first_party_queue_run_qualifies(self) -> None:
        cases = {
            "pull request run": ({"event": "pull_request"}, "pull_request run"),
            "push run": ({"event": "push"}, "push run"),
            "other workflow": ({"path": ".github/workflows/other.yml"}, "other.yml"),
            "not a queue ref": ({"head_branch": "main"}, "not a main queue ref"),
            "other base queue": ({"head_branch": "gh-readonly-queue/release/pr-1-x"}, "not a main queue ref"),
            "no ref": ({"head_branch": None}, "not a main queue ref"),
            "fork repository": ({"repository": {"full_name": "someone/vellum"}}, "repository is outside"),
            "fork head": ({"head_repository": {"full_name": "someone/vellum"}}, "head_repository is outside"),
            "failure": ({"conclusion": "failure"}, "completed/failure"),
            "in progress": ({"status": "in_progress", "conclusion": None}, "in_progress"),
            "short commit": ({"head_sha": "d" * 39}, "no valid commit"),
            "boolean id": ({"id": True}, "invalid ID"),
            "boolean attempt": ({"run_attempt": True}, "invalid attempt"),
            "older than the bound": ({"run_started_at": "2026-11-04T05:59:59Z"}, "outside"),
            "from the future": ({"run_started_at": "2026-11-04T12:00:01Z"}, "outside"),
            "unparseable start": ({"run_started_at": "yesterday"}, "not a UTC timestamp"),
        }
        for name, (change, fragment) in cases.items():
            with self.subTest(case=name):
                github = FakeQueueGitHub()
                github.runs[0].update(change)
                self.assert_declines(github, fragment)

    def test_both_proof_jobs_must_succeed_on_that_commit_in_that_attempt(self) -> None:
        mutations = {
            "skipped proof": lambda jobs: jobs[0].update(conclusion="skipped"),
            "failed sterile": lambda jobs: jobs[1].update(conclusion="failure"),
            "older attempt": lambda jobs: jobs[0].update(run_attempt=ATTEMPT - 1),
            "other commit": lambda jobs: jobs[1].update(head_sha="f" * 40),
            "missing job": lambda jobs: jobs.pop(),
            "duplicate job": lambda jobs: jobs.append(dict(jobs[0])),
        }
        for name, mutate in mutations.items():
            with self.subTest(case=name):
                github = FakeQueueGitHub()
                mutate(github.jobs[QUEUE_RUN])
                with self.assertRaises(selector.Decline):
                    github.select()

    def test_the_newest_matching_queue_run_wins_and_others_do_not_block(self) -> None:
        github = FakeQueueGitHub()
        other = QUEUE_RUN - 5
        github.runs.append(FakeQueueGitHub.run(other, "e" * 40))
        github.jobs[other] = FakeQueueGitHub.proof_jobs("e" * 40)
        github.artifacts[other] = [{"id": 11, "name": selector.RECEIPT_ARTIFACT,
                                    "expired": False, "workflow_run": {"id": other}}]
        github.archives[11] = receipt_zip(event="merge_group", run_id=other,
                                          commit="e" * 40, tree="e" * 40)
        self.assertEqual(github.select(), QUEUE_RUN)
        github.artifacts[QUEUE_RUN] = []
        github.archives[11] = receipt_zip(event="merge_group", run_id=other, commit="e" * 40)
        self.assertEqual(github.select(), other)

    def test_no_runs_or_too_many_runs_decline(self) -> None:
        github = FakeQueueGitHub()
        github.runs = []
        self.assert_declines(github, "no successful queue run")
        github = FakeQueueGitHub()
        github.runs = [FakeQueueGitHub.run(QUEUE_RUN + n, QUEUE_COMMIT)
                       for n in range(selector.MAX_QUEUE_CANDIDATES + 1)]
        self.assert_declines(github, f"over {selector.MAX_QUEUE_CANDIDATES}")

    def test_main_falls_back_to_the_queue_proof_only_after_the_pull_request_path(self) -> None:
        calls: list[str] = []

        def pull(**_: object) -> int:
            calls.append("pull")
            raise selector.Decline("no pull_request run")

        def queue(**_: object) -> int:
            calls.append("queue")
            return QUEUE_RUN

        stdout = io.StringIO()
        from contextlib import redirect_stderr, redirect_stdout
        from unittest import mock
        with mock.patch.object(selector, "queue_commit", return_value=(TREE, HEAD)), \
                mock.patch.object(selector, "select", side_effect=pull), \
                mock.patch.object(selector, "select_queue_proof", side_effect=queue), \
                redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            status = selector.main(["--repository", REPO, "--merge-group-sha", HEAD])
        self.assertEqual((status, stdout.getvalue(), calls), (0, f"{QUEUE_RUN}\n", ["pull", "queue"]))

        def queue_declines(**_: object) -> int:
            raise selector.Decline("no successful queue run")

        stdout = io.StringIO()
        with mock.patch.object(selector, "queue_commit", return_value=(TREE, HEAD)), \
                mock.patch.object(selector, "select", side_effect=pull), \
                mock.patch.object(selector, "select_queue_proof", side_effect=queue_declines), \
                redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            status = selector.main(["--repository", REPO, "--merge-group-sha", HEAD])
        self.assertEqual((status, stdout.getvalue()), (selector.NO_REUSE, ""))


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
# Only a pull request or a merge-queue entry that built the proof records the
# tree it proved; a push, tag or dispatch never writes a reusable receipt.
RECEIPT_EVENTS = "contains(fromJSON('[\"pull_request\",\"merge_group\"]'), github.event_name)"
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


def assert_reuse_wiring(test: unittest.TestCase, text: str) -> None:
    steps = job_steps(text, "gpu-macos-arm64")
    # The in-VM sterile journey's starting environment is recorded before
    # checkout, only under its switch; the steps prove nothing.
    for name, condition in steps[:len(STERILE_VM_LEADING_STEPS)]:
        test.assertEqual(condition, STERILE_VM_SCOPE, name)
    test.assertEqual([name for name, _ in steps[:len(STERILE_VM_LEADING_STEPS)]],
                     list(STERILE_VM_LEADING_STEPS))
    steps = steps[len(STERILE_VM_LEADING_STEPS):]
    names = [name for name, _ in steps]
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
    receipt = dict(steps)["Record the tree this proof covered"]
    test.assertEqual(receipt, f"{GPU_GATE} && {RECEIPT_EVENTS}")
    test.assertEqual(dict(steps)["Upload the proven-tree receipt"], f"{GPU_GATE} && {RECEIPT_EVENTS}")
    test.assertGreater(
        names.index("Record the tree this proof covered"),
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
                f"        if: {GPU_GATE} && {RECEIPT_EVENTS}\n"
                "        shell: bash",
                f"        if: {GPU_GATE}\n        shell: bash", 1,
            ),
            "receipt on pushes too": text.replace(
                f"        if: {GPU_GATE} && {RECEIPT_EVENTS}\n"
                "        shell: bash",
                f"        if: {GPU_GATE} && contains(fromJSON('[\"pull_request\",\"merge_group\",\"push\"]'), github.event_name)\n"
                "        shell: bash", 1,
            ),
            "receipt from a reused run": text.replace(
                f"        if: {GPU_GATE} && {RECEIPT_EVENTS}\n"
                "        shell: bash",
                "        if: steps.classify.outputs.unaffected != 'true' && steps.depth.outputs.cheap != 'true' "
                f"&& {RECEIPT_EVENTS}\n        shell: bash", 1,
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
