#!/usr/bin/env python3
"""Tests for the push-to-main reuse of a merge-queue Linux check run."""

from __future__ import annotations

import copy
import importlib.util
import re
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).with_name("select_merge_group_run.py")
SPEC = importlib.util.spec_from_file_location("select_merge_group_run", SCRIPT)
assert SPEC and SPEC.loader
selector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(selector)

REPO = "Generous-Corp/vellum"
SHA = "a" * 40
RUN_ID = 52000
ATTEMPT = 2
NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
WORKFLOW = "product-quality.yml"
JOB = "product-quality"
STEPS = ("Verify CLI, installer, artifact, and agent contracts", "Verify DesignIR and UI packages")


class FakeGitHub:
    def __init__(self) -> None:
        self.runs = [{
            "id": RUN_ID, "run_attempt": ATTEMPT, "event": "merge_group",
            "path": f".github/workflows/{WORKFLOW}", "head_sha": SHA,
            "head_branch": "gh-readonly-queue/main/pr-7-" + "b" * 40,
            "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
            "status": "completed", "conclusion": "success",
            "run_started_at": "2026-12-15T11:30:00Z",
        }]
        self.jobs = {RUN_ID: [
            {"name": JOB, "status": "completed", "conclusion": "success", "run_attempt": ATTEMPT, "head_sha": SHA,
             "steps": [{"name": "Verify CLI, installer, artifact, and agent contracts", "status": "completed", "conclusion": "success"},
                       {"name": "Verify DesignIR and UI packages", "status": "completed", "conclusion": "success"},
                       {"name": "Prove a skipped job was allowed", "status": "completed", "conclusion": "skipped"}]},
            {"name": "provenance-verify", "conclusion": "success", "run_attempt": ATTEMPT,
             "head_sha": SHA, "steps": []},
        ]}

    def api(self, path: str):
        if f"/actions/workflows/{WORKFLOW}/runs?" in path:
            assert "event=merge_group" in path and "status=success" not in path
            assert f"head_sha={SHA}" in path
            return {"workflow_runs": self.runs}
        match = re.search(r"/actions/runs/(\d+)/jobs\?filter=latest", path)
        if match:
            return {"jobs": self.jobs.get(int(match.group(1)), [])}
        raise AssertionError(path)

    def select(self, **overrides):
        arguments = dict(repository=REPO, sha=SHA, workflow=WORKFLOW, job=JOB, steps=STEPS,
                         api=self.api, now=lambda: NOW)
        if "step" in overrides:
            overrides["steps"] = (overrides.pop("step"),)
        arguments.update(overrides)
        return selector.select(**arguments)


class SelectMergeGroupRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.github = FakeGitHub()

    def declines(self, **overrides) -> str:
        with self.assertRaises(selector.Decline) as caught:
            self.github.select(**overrides)
        return str(caught.exception)

    def test_reuses_the_queue_run_that_did_the_work_on_this_commit(self) -> None:
        self.assertEqual(self.github.select(), RUN_ID)

    def test_declines_any_run_that_is_not_this_commit_s_queue_run(self) -> None:
        for field, value in (("event", "push"), ("event", "pull_request"),
                             ("path", ".github/workflows/provenance.yml"),
                             ("head_sha", "c" * 40), ("head_branch", "main"),
                             ("head_branch", "v0.3.0"), ("conclusion", "failure"),
                             ("status", "in_progress"),
                             ("head_repository", {"full_name": "someone/vellum"}),
                             ("run_started_at", "2026-12-14T11:00:00Z"),
                             ("run_started_at", "2026-12-15T13:00:00Z"),
                             ("run_attempt", 0)):
            with self.subTest(field=field, value=value):
                self.github = FakeGitHub()
                self.github.runs[0][field] = value
                self.declines()

    def test_declines_when_the_job_did_not_succeed_in_the_latest_attempt(self) -> None:
        for field, value in (("conclusion", "skipped"), ("conclusion", "failure"),
                             ("run_attempt", ATTEMPT - 1), ("head_sha", "c" * 40),
                             ("name", "forbidden-deps (old)")):
            with self.subTest(field=field, value=value):
                self.github = FakeGitHub()
                self.github.jobs[RUN_ID][0][field] = value
                self.declines()

    def test_declines_a_queue_job_that_skipped_its_checks_on_the_classifier(self) -> None:
        steps = self.github.jobs[RUN_ID][0]["steps"]
        steps[1]["conclusion"] = "skipped"
        self.assertIn("is completed/skipped", self.declines())

    def test_declines_a_duplicated_or_missing_job_or_step(self) -> None:
        self.github.jobs[RUN_ID].append(copy.deepcopy(self.github.jobs[RUN_ID][0]))
        self.assertIn("has 2 product-quality jobs", self.declines())
        self.github = FakeGitHub()
        self.assertIn("concluded []", self.declines(step="A step that never ran"))

    def test_a_later_good_run_wins_over_an_earlier_bad_one(self) -> None:
        older = copy.deepcopy(self.github.runs[0])
        older["id"] = RUN_ID - 1
        older["head_branch"] = "main"
        self.github.runs.append(older)
        self.assertEqual(self.github.select(), RUN_ID)

    def test_a_newer_failed_run_never_falls_back_to_an_older_success(self) -> None:
        newer = copy.deepcopy(self.github.runs[0])
        newer["id"] = RUN_ID + 1
        newer["conclusion"] = "failure"
        self.github.runs.insert(0, newer)
        self.assertIn("is completed/failure", self.declines())

    def test_refuses_a_workflow_argument_that_is_not_a_bare_file_name(self) -> None:
        for workflow in ("../provenance.yml", ".github/workflows/provenance.yml", "Provenance.yml"):
            with self.subTest(workflow=workflow):
                self.declines(workflow=workflow)

    def test_no_merge_group_run_declines(self) -> None:
        self.github.runs = []
        self.assertIn("no merge_group run", self.declines())


class TreeGuardTests(unittest.TestCase):
    def git(self, root: Path, *arguments: str) -> str:
        return subprocess.run(["git", "-C", str(root), *arguments], check=True, text=True,
                              capture_output=True).stdout.strip()

    def test_a_parity_completion_record_forces_the_full_push_run(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.git(root, "init", "-q")
            (root / "README.md").write_text("x\n", encoding="utf-8")
            self.git(root, "add", "README.md")
            self.git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                     "commit", "-q", "-m", "one")
            sha = self.git(root, "rev-parse", "HEAD")
            selector.head_commit(root, sha)
            selector.require_no_push_only_trigger(root, sha)  # control: no record, no decline
            with self.assertRaises(selector.Decline):
                selector.head_commit(root, "b" * 40)
            record = root / selector.PUSH_ONLY_TRIGGERS[0]
            record.parent.mkdir(parents=True)
            record.write_text("{}\n", encoding="utf-8")
            self.git(root, "add", ".")
            self.git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                     "commit", "-q", "-m", "two")
            with self.assertRaises(selector.Decline):
                selector.require_no_push_only_trigger(root, self.git(root, "rev-parse", "HEAD"))


class WorkflowShapeTests(unittest.TestCase):
    """Each reusing job keeps running on every event and reuses only on a push to main."""

    CASES = (
        (".github/workflows/product-quality.yml", "product-quality",
         "--workflow product-quality.yml --job product-quality",
         '--step "Verify CLI, installer, artifact, and agent contracts"'),
    )

    def job_text(self, path: str, job: str) -> str:
        text = (ROOT / path).read_text(encoding="utf-8")
        start = text.index(f"\n  {job}:\n")
        following = re.search(r"\n  [a-z0-9-]+:\n", text[start + 1:])
        return text[start:start + 1 + following.start()] if following else text[start:]

    def test_the_job_runs_on_every_event_and_reuses_only_on_a_push_to_main(self) -> None:
        for path, job, target, step in self.CASES:
            with self.subTest(job=job):
                body = self.job_text(path, job)
                header = body.split("    steps:", 1)[0]
                self.assertNotRegex(header, r"(?m)^    if:")
                reuse = body.split("- name: Reuse the merge-queue run of this exact commit", 1)[1]
                reuse = reuse.split("\n      - name:", 1)[0]
                self.assertIn("if: github.event_name == 'push' && github.ref == 'refs/heads/main'\n", reuse)
                self.assertIn("python3 -I scripts/select_merge_group_run.py", reuse)
                self.assertIn(target, reuse)
                self.assertIn(step, reuse)
                self.assertIn('--step "Verify DesignIR and UI packages"', reuse)
                self.assertNotIn("GITHUB_ENV", reuse)
                # The step the selector requires of the queue job runs whenever
                # nothing was reused.
                name = step.split('"')[1]
                gated = body.split(f"- name: {name}\n", 1)[1].split("\n", 1)[0]
                self.assertIn("steps.reuse.outputs.run_id == ''", gated)

    def test_the_selector_can_read_runs(self) -> None:
        for path, _job, _target, _step in self.CASES:
            with self.subTest(path=path):
                text = (ROOT / path).read_text(encoding="utf-8")
                permissions = text[text.index("\npermissions:\n"):].split("\n\n", 1)[0]
                self.assertIn("actions: read", permissions)


if __name__ == "__main__":
    unittest.main()
