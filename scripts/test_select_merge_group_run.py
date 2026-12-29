#!/usr/bin/env python3
"""Tests for the push-to-main reuse of a merge-queue Linux check run."""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import re
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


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
WORKFLOW = "provenance.yml"
JOB = "forbidden-deps"
STEP = "Verify active-source quarantine and forbidden dependencies"
OTHER_STEP = "Test active-source quarantine and forbidden dependencies"
STEPS = [OTHER_STEP, STEP]


def step(name: str, conclusion: str | None = "success", status: str = "completed") -> dict:
    return {"name": name, "status": status, "conclusion": conclusion}


def queue_run(run_id: int = RUN_ID, **fields) -> dict:
    run = {
        "id": run_id, "run_attempt": ATTEMPT, "event": "merge_group",
        "path": f".github/workflows/{WORKFLOW}", "head_sha": SHA,
        "head_branch": "gh-readonly-queue/main/pr-7-" + "b" * 40,
        "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
        "status": "completed", "conclusion": "success",
        "run_started_at": "2026-12-15T11:30:00Z",
    }
    run.update(fields)
    return run


def good_jobs() -> list[dict]:
    return [
        {"name": JOB, "status": "completed", "conclusion": "success", "run_attempt": ATTEMPT,
         "head_sha": SHA,
         "steps": [step("Classify the change against the base's rules"),
                   step(OTHER_STEP), step(STEP),
                   step("Prove a skipped job was allowed", "skipped")]},
        {"name": "provenance-verify", "status": "completed", "conclusion": "success",
         "run_attempt": ATTEMPT, "head_sha": SHA, "steps": [step("Set up job")]},
    ]


class FakeGitHub:
    """The Actions REST API as the selector reads it: filtered, paginated, with total_count."""

    def __init__(self) -> None:
        self.runs = [queue_run()]
        self.jobs = {RUN_ID: good_jobs()}
        self.page_size = 100
        self.total_skew = 0

    def page(self, key: str, rows: list, query: dict) -> dict:
        size = min(int(query.get("per_page", ["30"])[0]), self.page_size)
        number = int(query.get("page", ["1"])[0])
        return {"total_count": len(rows) + self.total_skew,
                key: copy.deepcopy(rows[(number - 1) * size:number * size])}

    def api(self, path: str):
        parts = urlsplit(path)
        query = parse_qs(parts.query)
        if parts.path.endswith(f"/actions/workflows/{WORKFLOW}/runs"):
            assert query.get("event") == ["merge_group"] and query.get("head_sha") == [SHA], path
            rows = self.runs
            if "status" in query:  # GitHub's status filter also matches a conclusion.
                wanted = query["status"][0]
                rows = [run for run in rows if wanted in (run.get("status"), run.get("conclusion"))]
            return self.page("workflow_runs", rows, query)
        match = re.fullmatch(r".*/actions/runs/(\d+)/jobs", parts.path)
        if match and query.get("filter") == ["latest"]:
            return self.page("jobs", self.jobs.get(int(match.group(1)), []), query)
        raise AssertionError(path)

    def select(self, **overrides):
        arguments = dict(repository=REPO, sha=SHA, workflow=WORKFLOW, job=JOB, steps=list(STEPS),
                         api=self.api, now=lambda: NOW)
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
                             ("path", ".github/workflows/product-quality.yml"),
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
                             ("status", "in_progress"), ("status", None),
                             ("run_attempt", ATTEMPT - 1), ("head_sha", "c" * 40),
                             ("name", "forbidden-deps (old)")):
            with self.subTest(field=field, value=value):
                self.github = FakeGitHub()
                self.github.jobs[RUN_ID][0][field] = value
                self.declines()

    def test_declines_a_queue_job_that_skipped_its_checks_on_the_classifier(self) -> None:
        steps = self.github.jobs[RUN_ID][0]["steps"]
        steps[2]["conclusion"] = "skipped"
        steps[3]["conclusion"] = "success"
        self.assertIn("not one completed success", self.declines())

    def test_declines_a_duplicated_or_missing_job_or_step(self) -> None:
        self.github.jobs[RUN_ID].append(copy.deepcopy(self.github.jobs[RUN_ID][0]))
        self.assertIn("has 2 forbidden-deps jobs", self.declines())
        self.github = FakeGitHub()
        self.assertIn("not one completed success", self.declines(steps=[STEP, "A step that never ran"]))
        self.github = FakeGitHub()
        self.github.jobs[RUN_ID][0]["steps"].append(step(STEP))
        self.declines()

    # 1236-r1-f1: the newest queue run on the commit stands; no older run speaks for it.

    def test_a_later_good_run_wins_over_an_earlier_bad_one(self) -> None:
        self.github.runs.append(queue_run(RUN_ID - 1, head_branch="main", conclusion="failure"))
        self.assertEqual(self.github.select(), RUN_ID)

    def test_a_newer_failed_or_unfinished_queue_run_is_not_answered_by_an_older_success(self) -> None:
        for fields in ({"conclusion": "failure"}, {"conclusion": "cancelled"},
                       {"status": "in_progress", "conclusion": None},
                       {"status": "queued", "conclusion": None}):
            with self.subTest(fields=fields):
                self.github = FakeGitHub()
                self.github.runs.append(queue_run(RUN_ID + 1, **fields))
                self.github.jobs[RUN_ID + 1] = good_jobs()
                self.declines()

    def test_a_newer_unusable_run_does_not_fall_back_to_an_older_good_one(self) -> None:
        for fields in ({"head_branch": "main"}, {"run_started_at": "2026-12-14T11:00:00Z"}):
            with self.subTest(fields=fields):
                self.github = FakeGitHub()
                self.github.runs.append(queue_run(RUN_ID + 1, **fields))
                self.github.jobs[RUN_ID + 1] = good_jobs()
                self.declines()
        self.github = FakeGitHub()
        self.github.runs.append(queue_run(RUN_ID + 1))
        self.github.jobs[RUN_ID + 1] = good_jobs()
        self.github.jobs[RUN_ID + 1][0]["conclusion"] = "failure"
        self.declines()

    def test_a_run_without_a_usable_id_declines_rather_than_sorting_last(self) -> None:
        for bad in (None, 0, -1, "52001", 52001.0, True):
            with self.subTest(bad=bad):
                self.github = FakeGitHub()
                self.github.runs.append(queue_run(bad, conclusion="failure"))
                self.declines()

    def test_a_repeated_run_id_declines(self) -> None:
        self.github.runs.append(queue_run(RUN_ID, conclusion="failure"))
        self.assertIn("repeat an ID", self.declines())

    def test_a_malformed_run_page_is_never_read_as_the_last_page(self) -> None:
        # A newer failed run sits on page 2; a malformed or missing page must not
        # end the listing early and leave the older success standing.
        self.github.page_size = 1
        self.github.runs.append(queue_run(RUN_ID + 1, conclusion="failure"))
        self.declines()  # control: both pages read, the newest failed
        original = self.github.api
        for label, broken in (("no workflow_runs", {"total_count": 2}),
                              ("workflow_runs not a list", {"total_count": 2, "workflow_runs": None}),
                              ("not an object", []),
                              ("empty page short of total", {"total_count": 2, "workflow_runs": []}),
                              ("total_count missing", {"workflow_runs": []}),
                              ("total_count changes", {"total_count": 1, "workflow_runs": []}),
                              ("entry not an object", {"total_count": 2, "workflow_runs": ["x"]})):
            with self.subTest(label):
                def api(path, broken=broken):
                    if "/runs?" in path and "page=2" in path:
                        return copy.deepcopy(broken)
                    return original(path)
                self.github.api = api
                self.declines()
        self.github.api = original

    # 1236-r1-f3: the queue job's evidence must be complete and well formed.

    def test_every_job_page_is_read_before_the_job_is_judged_unique(self) -> None:
        self.github.page_size = 1
        self.assertEqual(self.github.select(), RUN_ID)  # control: two pages, one job
        self.github.jobs[RUN_ID].append(copy.deepcopy(self.github.jobs[RUN_ID][0]))
        self.assertIn("has 2 forbidden-deps jobs", self.declines())

    def test_a_listing_short_of_its_total_count_declines(self) -> None:
        self.github.total_skew = 1
        self.declines()

    def test_a_step_reported_success_before_it_completed_declines(self) -> None:
        self.github.jobs[RUN_ID][0]["steps"][2]["status"] = "in_progress"
        self.declines()

    def test_a_malformed_step_entry_declines_instead_of_being_dropped(self) -> None:
        for bad in ("Verify", None, {"name": STEP}, {"status": "completed", "conclusion": "success"},
                    {"name": 7, "status": "completed", "conclusion": "success"}):
            with self.subTest(bad=bad):
                self.github = FakeGitHub()
                self.github.jobs[RUN_ID][0]["steps"].insert(0, bad)
                self.declines()
        self.github = FakeGitHub()
        self.github.jobs[RUN_ID][0]["steps"] = "all good"
        self.declines()

    def test_every_step_the_push_skips_must_have_run_in_the_queue(self) -> None:
        self.github.jobs[RUN_ID][0]["steps"][1]["conclusion"] = "skipped"
        self.assertIn(repr(OTHER_STEP), self.declines())
        self.github = FakeGitHub()
        self.declines(steps=[])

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

    def commit(self, root: Path, path: str, text: str) -> str:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        self.git(root, "add", ".")
        self.git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                 "commit", "-q", "-m", path)
        return self.git(root, "rev-parse", "HEAD")

    def run_main(self, root: Path, sha: str, *extra: str) -> int:
        github = FakeGitHub()
        for run in github.runs:
            run["head_sha"] = sha
            run["run_started_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for row in github.jobs[RUN_ID]:
            row["head_sha"] = sha

        def api(path: str):
            return github.api(path.replace(sha, SHA))

        original = selector.gh_api
        selector.gh_api = api
        try:
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                return selector.main(["--repository", REPO, "--sha", sha, "--workflow", WORKFLOW,
                                      "--job", JOB, "--step", OTHER_STEP, "--step", STEP,
                                      "--root", str(root), *extra])
        finally:
            selector.gh_api = original

    def test_a_push_that_changes_a_platform_record_proves_it_live(self) -> None:
        # 1236-r1-f2: a new or changed platform closure record makes forbidden-deps
        # download Pulp's export artifact, which can expire after the queue run.
        live = "provenance/framework/platforms"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.git(root, "init", "-q")
            before = self.commit(root, "README.md", "x\n")
            unrelated = self.commit(root, "docs/notes.md", "y\n")
            self.assertEqual(self.run_main(root, unrelated, "--before", before, "--live-path", live), 0)
            changed = self.commit(root, f"{live}/macos/record.json", "{}\n")
            self.assertEqual(self.run_main(root, changed, "--before", before, "--live-path", live), 3)
            self.assertEqual(self.run_main(root, changed, "--before", unrelated, "--live-path", live), 3)
            for base in ("0" * 40, "c" * 40, "", "HEAD~1"):
                with self.subTest(before=base):
                    self.assertEqual(
                        self.run_main(root, unrelated, "--before", base, "--live-path", live), 3)
            self.assertEqual(self.run_main(root, unrelated, "--live-path", live), 3)

    def test_removed_new_or_renamed_platform_artifacts_each_force_the_full_run(self) -> None:
        # 1236-r1-f2: a deleted, added or moved platform file all leave the
        # push run to re-prove the closure live; only untouched records reuse.
        live = "provenance/framework/platforms"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.git(root, "init", "-q")
            self.commit(root, f"{live}/linux-x64/record.json", "{}\n")
            base = self.commit(root, f"{live}/index.json", "{}\n")
            untouched = self.commit(root, "docs/notes.md", "n\n")
            self.assertEqual(self.run_main(root, untouched, "--before", base, "--live-path", live), 0)
            added = self.commit(root, f"{live}/windows-x64/record.json", "{}\n")
            self.assertEqual(self.run_main(root, added, "--before", untouched, "--live-path", live), 3)
            self.git(root, "mv", f"{live}/linux-x64/record.json", f"{live}/linux-x64/moved.json")
            self.git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                     "commit", "-q", "-m", "move")
            moved = self.git(root, "rev-parse", "HEAD")
            self.assertEqual(self.run_main(root, moved, "--before", added, "--live-path", live), 3)
            self.git(root, "rm", "-q", f"{live}/windows-x64/record.json")
            self.git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                     "commit", "-q", "-m", "remove")
            removed = self.git(root, "rev-parse", "HEAD")
            self.assertEqual(self.run_main(root, removed, "--before", moved, "--live-path", live), 3)

    def test_an_expired_queue_run_declines_even_when_no_record_changed(self) -> None:
        # The queue run's artifacts expire with it: a stale run is never reused.
        github = FakeGitHub()
        self.assertEqual(github.select(), RUN_ID)  # control: fresh run reuses
        github.runs[0]["run_started_at"] = "2026-12-14T23:59:59Z"
        with self.assertRaises(selector.Decline):
            github.select()
        github.runs.clear()  # a run that is gone is no evidence either
        with self.assertRaises(selector.Decline):
            github.select()

    def test_the_live_path_is_the_platform_closure_root(self) -> None:
        # The workflow's --live-path must be the directory the verifier reads
        # its records from, or a changed record would slip past the guard.
        spec = importlib.util.spec_from_file_location(
            "platform_closures", ROOT / "tools" / "mirror" / "platform_closures.py")
        assert spec and spec.loader
        closures = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(closures)
        text = (ROOT / ".github/workflows/provenance.yml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"--live-path (\S+)", text), [closures.ROOT])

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

    def reuse_block(self, body: str) -> str:
        reuse = body.split("- name: Reuse the merge-queue run of this exact commit", 1)[1]
        return reuse.split("\n      - name:", 1)[0]

    def test_the_selector_requires_every_step_a_reuse_skips(self) -> None:
        # 1236-r1-f3: a step the push skips that the queue run did not prove is a
        # check nobody ran on this commit.
        for path, job, _target, _step in self.CASES:
            with self.subTest(job=job):
                body = self.job_text(path, job)
                required = re.findall(r'--step "([^"]+)"', self.reuse_block(body))
                skipped = []
                blocks = re.split(r"(?m)^(?=      - name: )", body)[1:]
                for index, block in enumerate(blocks):
                    name = block.split("\n", 1)[0].removeprefix("      - name: ")
                    condition = re.search(r"(?m)^        if: (.*)$", block)
                    if name == "Check out the exact source tree, second try":
                        # The checkout supplies the selector itself. A failed retry stops the job.
                        self.assertEqual(job, "forbidden-deps")
                        self.assertEqual(index, 1)
                        first = blocks[0]
                        self.assertTrue(first.startswith("      - name: Check out the exact source tree\n"))
                        self.assertNotIn("\n        if:", first)
                        self.assertIn("\n        id: source-checkout\n", first)
                        self.assertIn("\n        continue-on-error: true\n", first)
                        self.assertIn("\n        if: steps.source-checkout.outcome == 'failure'\n", block)
                        self.assertNotIn("\n        continue-on-error:", block)
                        continue
                    if name.endswith(", second try"):
                        # It runs only when the step it repeats failed, and that step is required.
                        self.assertIn(name.removesuffix(", second try"), required)
                        self.assertTrue(condition and condition.group(1).endswith(".outcome == 'failure'"))
                        continue
                    if condition and "steps.reuse.outputs.run_id == ''" in condition.group(1):
                        skipped.append(name)
                if job == "forbidden-deps" and "\n        continue-on-error:" in blocks[0]:
                    self.assertTrue(blocks[1].startswith("      - name: Check out the exact source tree, second try\n"))
                self.assertTrue(skipped)
                self.assertEqual(sorted(required), sorted(skipped))
                self.assertEqual(len(required), len(set(required)))

    def test_forbidden_deps_never_reuses_across_a_platform_record_change(self) -> None:
        reuse = self.reuse_block(self.job_text(".github/workflows/provenance.yml", "forbidden-deps"))
        self.assertIn("PUSH_BEFORE: ${{ github.event.before }}\n", reuse)
        self.assertIn('--before "$PUSH_BEFORE" --live-path provenance/framework/platforms', reuse)

    CASES = (
        (".github/workflows/provenance.yml", "forbidden-deps",
         "--workflow provenance.yml --job forbidden-deps",
         '--step "Verify active-source quarantine and forbidden dependencies"'),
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
