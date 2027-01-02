#!/usr/bin/env python3
"""Hold the Linux and Windows release legs to their producer run, digests and table."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path, PureWindowsPath
import re
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
from zipfile import ZipFile

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desktop_sdk_producer as producer
import sdk_release_matrix as release
from sdk_target_profile import ArtifactError

ROOT = Path(__file__).resolve().parents[1]
FINALIZER = ROOT / ".github/workflows/sdk-release.yml"
PRODUCER = ROOT / ".github/workflows/sdk-desktop-release.yml"
PLATFORMS = tuple(release.DESKTOP_RELEASE_LEGS)
# Every leg the producer run supplies: the desktop ones and the browser SDK.
PRODUCED = tuple(release.PRODUCER_LEGS)
REPOSITORY, TAG, SOURCE, RUN = "Generous-Corp/vellum", "dry-run/v0.2.13/7-1", "a" * 40, 41
GPU_RUN = 40
RUNS = f"repos/{REPOSITORY}/actions/runs/{RUN}"


def step_script(workflow: Path, title: str) -> str:
    lines = workflow.read_text().splitlines()
    start = next(index for index, line in enumerate(lines) if line.strip() == f"- name: {title}")
    run = next(index for index in range(start, len(lines)) if lines[index].strip() == "run: |")
    body = []
    for line in lines[run + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) < 10:
            break
        body.append(line[10:])
    return "\n".join(body) + "\n"


def matrix_of(*platforms: str) -> str:
    rows = [{"platform": "darwin-arm64", "source_artifact": "vellum-gpu-macos-arm64-evidence"}]
    rows += [{"platform": name, "source_artifact": f"vellum-gpu-{name}-evidence"} for name in platforms]
    return json.dumps({"include": rows}, separators=(",", ":"))


def producer_run(**changes) -> dict:
    return {"id": RUN, "name": "Desktop SDK producer", "path": ".github/workflows/sdk-desktop-release.yml",
            "event": "push", "head_branch": TAG, "head_sha": SOURCE, "status": "completed",
            "conclusion": "success", "run_attempt": 1, **changes}


def producer_job(platform: str, **changes) -> dict:
    return {"id": 52, "name": f"sdk-{platform}-release", "run_id": RUN, "run_attempt": 1, "head_sha": SOURCE,
            "status": "completed", "conclusion": "success", "workflow_name": "Desktop SDK producer",
            "created_at": "2026-12-24T01:00:00Z", "started_at": "2026-12-24T01:00:05Z",
            "completed_at": "2026-12-24T02:00:00Z", "runner_id": 7, "runner_name": "GitHub Actions 7",
            "labels": [release.PRODUCER_LEGS[platform]["runner"]], **changes}


class FakeApi(unittest.TestCase):
    """A `gh` on PATH that answers from files, so the shipped commands run as the workflow runs them."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.answers = self.root / "answers"
        self.answers.mkdir()
        tool = self.root / "bin/gh"
        tool.parent.mkdir()
        tool.write_text(f"#!{sys.executable}\nimport hashlib, sys\nfrom pathlib import Path\n"
                        f"path = Path({str(self.answers)!r}) / hashlib.sha256(sys.argv[-1].encode()).hexdigest()\n"
                        "sys.exit(f'no answer for {sys.argv[-1]}') if not path.is_file() else "
                        "sys.stdout.buffer.write(path.read_bytes())\n")
        tool.chmod(0o755)
        # The release source, which no checkout has, names each leg's runner in its own table.
        self.table = self.root / "table.py"
        self.source_table()
        git = tool.parent / "git"
        git.write_text(f'#!/bin/sh\nif [ "$*" = "show {SOURCE}:{release.DESKTOP_TABLE_SOURCE}" ]; then '
                       f"exec cat '{self.table}'; fi\nPATH=${{PATH#*:}} exec git \"$@\"\n")
        git.chmod(0o755)
        self.temp = self.root / "runner"
        self.temp.mkdir()
        self.env = {**os.environ, "PATH": f"{tool.parent}:{os.environ['PATH']}", "RUNNER_TEMP": str(self.temp),
                    "GITHUB_REPOSITORY": REPOSITORY, "RELEASE_TAG": TAG, "SOURCE_COMMIT": SOURCE,
                    "GITHUB_OUTPUT": str(self.root / "output"),
                    "SOURCE_RUN_ID": str(GPU_RUN), "DESKTOP_RUN_ID": str(RUN), "LEGACY_ONLY": "false"}

    def source_table(self, **runners: str) -> None:
        table = {name: {**row, "runner": runners.get(name.replace("-", "_"), row["runner"])}
                 for name, row in release.DESKTOP_RELEASE_LEGS.items()}
        self.table.write_text(f"DESKTOP_RELEASE_LEGS = {table!r}\nWEB_RELEASE_LEGS = {release.WEB_RELEASE_LEGS!r}\n")

    def answer(self, endpoint: str, value: object) -> None:
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        (self.answers / hashlib.sha256(endpoint.encode()).hexdigest()).write_bytes(data)

    def answer_run(self, run: dict, *jobs: dict) -> None:
        self.answer(RUNS, run)
        self.listing(run)
        self.answer(f"{RUNS}/jobs?per_page=100", [{"jobs": list(jobs)}])
        self.answer(f"{RUNS}/attempts/1/jobs?per_page=100", [{"jobs": list(jobs)}])

    def listing(self, *runs: dict) -> None:
        self.answer(f"repos/{REPOSITORY}/actions/workflows/sdk-desktop-release.yml/runs?event=push&head_sha={SOURCE}"
                    "&branch=dry-run%2Fv0.2.13%2F7-1&per_page=100", [{"workflow_runs": list(runs)}])

    def command(self, *args: str, script: str = "sdk_release_matrix.py", **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / script), *args],
                              cwd=ROOT, env={**self.env, **env}, capture_output=True, text=True)

    def refused(self, done: subprocess.CompletedProcess, message: str) -> None:
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertRegex(done.stderr, message)


class Selection(unittest.TestCase):
    """The release's own selection step, run on fixture commits."""

    TABLE = "scripts/sdk_target_profile.py"
    WORKFLOW = ".github/workflows/sdk-desktop-release.yml"

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "-q")
        self.commits = 0
        self.profile = (ROOT / self.TABLE).read_text()
        self.files = {name: (ROOT / name).read_text()
                      for name in (".github/workflows/gpu-macos.yml", self.WORKFLOW, self.TABLE)}

    def git(self, *args: str) -> str:
        return subprocess.check_output(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                        "-C", str(self.root), *args], text=True).strip()

    def enable(self, *platforms: str) -> str:
        """Return a fixture table with exactly the requested legs enabled."""
        text = self.profile
        for platform in PRODUCED:
            text, count = re.subn(rf'("{platform}": {{"enabled": )(?:True|False)',
                                  rf"\g<1>{platform in platforms}", text)
            self.assertEqual(count, 1)
        return text

    def select(self, **changes: str | None) -> subprocess.CompletedProcess:
        names = {"workflow": self.WORKFLOW, "table": self.TABLE}
        files = {**self.files, **{names[key]: value for key, value in changes.items()}}
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if text is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(text)
        self.git("add", "-A")
        # The number keeps two commits of one second apart: the same parent, files and message give the same SHA.
        self.commits += 1
        self.git("commit", "-q", "--allow-empty", "-m", f"fixture {self.commits}")
        output = self.root / ".git/output"
        output.write_text("")
        done = subprocess.run(["bash", "-e", "-c", step_script(FINALIZER, "Select release platforms")],
                              cwd=self.root, capture_output=True, text=True,
                              env={**os.environ, "SOURCE_COMMIT": self.git("rev-parse", "HEAD"),
                                   "GITHUB_OUTPUT": str(output), "GITHUB_WORKSPACE": str(ROOT)})
        self.output = output.read_text()
        return done

    def platforms(self) -> list[tuple[str, str]]:
        return release.legs(self.output.splitlines()[0].removeprefix("matrix="))

    def test_disabled_legs_leave_the_release_as_it_was_before_the_producer(self) -> None:
        done = self.select(table=re.sub(r'"enabled": True', '"enabled": False', self.profile))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([name for name, _ in self.platforms()], ["darwin-arm64", "darwin-x64", *release.ANDROID_PLATFORMS, *release.IOS_PLATFORMS])

    def test_only_a_source_proven_to_predate_the_policy_may_lack_it(self) -> None:
        def commit(start: str | None = None, **changes: str | None) -> str:
            if start:
                self.git("checkout", "-qf", start)
            self.select(**changes)
            return self.git("rev-parse", "HEAD")

        bare = {"workflow": None, "table": None}
        base, tip = commit(**bare), commit(**bare)
        with contextlib.chdir(self.root), mock.patch.object(release, "DESKTOP_HISTORICAL_TIP", tip):
            self.assertEqual([release.desktop_legs(source) for source in (base, tip)], [[], []])
            for start, anchor in ((tip, tip), (base, tip), (tip, "f" * 40)):  # Later, divergent, and a missing anchor.
                with mock.patch.object(release, "DESKTOP_HISTORICAL_TIP", anchor):
                    for changes in (bare, {"workflow": None}, {"table": None}):
                        source = commit(start, **changes)
                        with self.subTest(start=start, anchor=anchor, changes=changes), \
                                self.assertRaisesRegex(ValueError, "release source has no"):
                            release.desktop_legs(source)
                    source = commit(start, table=self.enable("linux-x64"))
                    self.assertEqual(release.desktop_legs(source), [("linux-x64", "vellum-gpu-linux-x64-evidence")])

    def test_the_pinned_history_holds_the_releases_made_before_the_policy(self) -> None:
        with contextlib.chdir(ROOT):  # v0.2.13, which was cut from a release branch.
            self.assertEqual(release.desktop_legs("b3a316e926cab262e3c41890e8393b795f0bad4d"), [])

    def test_only_a_source_proven_to_predate_the_web_table_may_lack_it(self) -> None:
        linux = [(name, f"vellum-gpu-{name}-evidence") for name in ("linux-x64", "linux-arm64")]
        with contextlib.chdir(ROOT), mock.patch.dict(release.WEB_RELEASE_LEGS["web-wasm32"], enabled=True):
            for source in ("c9a05abaebc79a7f26c1f8990b7ec7b4faee3a8f", "4f9b307a6b957877cef51d8df9247e3cad0e5024",
                           release.WEB_HISTORICAL_TIP):  # v0.2.14, v0.2.15, v0.2.16
                self.assertEqual([leg for leg in release.desktop_legs(source) if leg[0].startswith("linux")], linux)
                self.assertNotIn("web-wasm32", dict(release.desktop_legs(source)))
        table = re.sub(r"\nWEB_RELEASE_LEGS = \{.*?\n\}\n", "\n", self.enable("linux-x64"), flags=re.DOTALL)
        self.assertNotIn("WEB_RELEASE_LEGS =", table)
        self.select(table=table)
        tip = self.git("rev-parse", "HEAD")
        self.select(table=table)
        newer = self.git("rev-parse", "HEAD")
        with mock.patch.dict(release.WEB_RELEASE_LEGS["web-wasm32"], enabled=True):
            with mock.patch.object(release, "WEB_HISTORICAL_TIP", tip):
                self.assertEqual(release.desktop_legs(tip, self.root), linux[:1])
                with self.assertRaisesRegex(ValueError, "web release table does not mention web-wasm32"):
                    release.desktop_legs(newer, self.root)
            with mock.patch.object(release, "WEB_HISTORICAL_TIP", "f" * 40), \
                    self.assertRaisesRegex(ValueError, "web release table does not mention web-wasm32"):
                release.desktop_legs(tip, self.root)

    def test_each_enabled_leg_joins_the_release_matrix(self) -> None:
        for platforms in (*((name,) for name in PRODUCED), PRODUCED):
            with self.subTest(platforms=platforms):
                done = self.select(table=self.enable(*platforms))
                self.assertEqual(done.returncode, 0, done.stderr)
                desktop = [row for row in self.platforms() if row[0] in PRODUCED]
                self.assertEqual(desktop, [(name, f"vellum-gpu-{name}-evidence") for name in platforms])

    def test_the_checked_in_tables_release_every_producer_sdk(self) -> None:
        table = (ROOT / release.DESKTOP_TABLE_SOURCE).read_text(encoding="utf-8")
        expected = [(name, f"vellum-gpu-{name}-evidence")
                    for name in ("linux-x64", "linux-arm64", "windows-x64", "windows-arm64", "web-wasm32")]
        self.assertEqual(release.desktop_legs_from_table(table), expected)
        done = self.select(table=table)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([row for row in self.platforms() if row[0] in PRODUCED], expected)

    def test_a_tagged_table_must_name_every_leg_this_workflow_enables(self) -> None:
        with_all = {name: {**row, "enabled": name == "windows-arm64"} for name, row in release.DESKTOP_RELEASE_LEGS.items()}
        web_off = {name: {**row, "enabled": False} for name, row in release.WEB_RELEASE_LEGS.items()}
        with mock.patch.object(release, "DESKTOP_RELEASE_LEGS", with_all), \
                mock.patch.object(release, "WEB_RELEASE_LEGS", web_off):
            table = {name: {**row, "enabled": False} for name, row in with_all.items()}
            self.assertEqual(release.desktop_legs_from_table(f"DESKTOP_RELEASE_LEGS = {table}\n"), [])
            del table["linux-x64"]  # Not enabled here either, so the source may predate it.
            self.assertEqual(release.desktop_legs_from_table(f"DESKTOP_RELEASE_LEGS = {table}\n"), [])
            del table["windows-arm64"]
            with self.assertRaisesRegex(ValueError, "does not mention windows-arm64"):
                release.desktop_legs_from_table(f"DESKTOP_RELEASE_LEGS = {table}\n")

    def test_an_unreadable_or_inconsistent_source_is_refused(self) -> None:
        enabled = self.enable("linux-x64")
        for name, changes, message in (
                ("no table", {"table": "PROFILES = {}\n"}, "unreadable"),
                ("no profile file", {"table": None}, "release source has no"),
                ("a changed table", {"table": enabled + '\nDESKTOP_RELEASE_LEGS["x"] = {}\n'}, "nothing else uses"),
                ("a repeated field", {"table": enabled.replace('"enabled": True', '"enabled": False, "enabled": True')},
                 "repeats a key"),
                ("a computed table", {"table": 'DESKTOP_RELEASE_LEGS = dict(a=1)\n'}, "unreadable"),
                ("a second table", {"table": enabled + "\nDESKTOP_RELEASE_LEGS = {}\n"}, "unreadable"),
                ("an unknown platform", {"table": enabled.replace('"linux-x64": {"enabled"', '"beos-x64": {"enabled"')},
                 "unknown platform"),
                ("a repeated platform",
                 {"table": enabled.replace('"linux-arm64": {"enabled"', '"linux-x64": {"enabled"')}, "repeats a key"),
                ("another runner", {"table": enabled.replace('"runner": "ubuntu-22.04"}', '"runner": "mine"}')}, "malformed"),
                ("a word for enabled", {"table": enabled.replace('"enabled": True', '"enabled": "True"', 1)}, "malformed")):
            with self.subTest(name):
                done = self.select(**changes)
                self.assertNotEqual(done.returncode, 0)
                self.assertRegex(done.stderr, message)
                self.assertEqual(self.output, "")


class ProducerRun(FakeApi):
    def test_the_right_run_is_accepted_and_kept_as_evidence(self) -> None:
        self.answer_run(producer_run(), *(producer_job(name, id=index + 1) for index, name in enumerate(PRODUCED)))
        done = self.command("verify-desktop-run", RELEASE_MATRIX=matrix_of(*PRODUCED))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads((self.temp / "desktop-run.json").read_text()), producer_run())
        jobs = json.loads((self.temp / "desktop-run-jobs.json").read_text())
        self.assertEqual(len(jobs[0]["jobs"]), len(PRODUCED))
        self.assertEqual(json.loads((self.temp / "desktop-run-attempts.json").read_text()), [jobs])

    def test_the_release_source_names_the_image_its_leg_ran_on(self) -> None:
        old, new = "ubuntu-24.04", "ubuntu-22.04"
        for named, ran, message in ((new, new, None), (old, old, None), (new, old, f"hosted runner {new}"),
                                    (old, new, f"hosted runner {old}"), ("ubuntu-20.04", "ubuntu-20.04", "malformed")):
            with self.subTest(named=named, ran=ran):
                self.source_table(linux_x64=named)
                self.answer_run(producer_run(), producer_job("linux-x64", labels=[ran]))
                done = self.command("verify-desktop-run", RELEASE_MATRIX=matrix_of("linux-x64"))
                self.assertRegex(done.stderr, message or r"\A\Z")
                self.assertEqual(done.returncode == 0, message is None)
                shown = self.command("desktop-runner", "--platform", "linux-x64", "--source", SOURCE)
                self.assertEqual(shown.stdout, "" if message == "malformed" else f"{named}\n")
        self.table.write_text("DESKTOP_RELEASE_LEGS = {'linux-arm64': {'enabled': True, 'runner': 'ubuntu-24.04-arm'}}\n")
        self.refused(self.command("desktop-runner", "--platform", "linux-x64", "--source", SOURCE), "no linux-x64 row")
        self.refused(self.command("desktop-runner", "--platform", "linux-x64", "--source", "b" * 40), "cannot read")

    def test_a_partial_rerun_is_accepted_only_with_its_own_listing(self) -> None:
        ran = producer_job("linux-x64")
        copy = {**ran, "id": 60, "run_attempt": 2, "created_at": "2026-12-24T03:00:00Z"}
        for listed, first, message in (
                (copy, ran, None), (ran, ran, "attempt 2 has no successful"), ({**copy, "runner_id": 8}, ran, "not the one of"),
                ({**copy, "runner_id": 7.0}, ran, "attempt 2 has no successful"),
                (copy, {**ran, "labels": ["self-hosted"]}, "attempt 1 did not build on the hosted runner")):
            with self.subTest(listed=listed, first=first):
                self.answer_run(producer_run(run_attempt=2), first)
                self.answer(f"{RUNS}/jobs?per_page=100", [{"jobs": [listed]}])
                self.answer(f"{RUNS}/attempts/2/jobs?per_page=100", [{"jobs": [copy]}])
                done = self.command("verify-desktop-run", RELEASE_MATRIX=matrix_of("linux-x64"))
                self.assertRegex(done.stderr, message or r"\A\Z")
                self.assertEqual(done.returncode == 0, message is None)

    def test_a_wrong_producer_is_refused_for_each_platform(self) -> None:
        for platform in PRODUCED:
            other = next(name for name in PRODUCED if name != platform)
            good = producer_job(platform)
            runs = {"workflow path": {"path": ".github/workflows/gpu-macos.yml"}, "workflow name": {"name": "Linux"},
                    "manual run": {"event": "workflow_dispatch"}, "tag": {"head_branch": "v0.2.13"},
                    "commit": {"head_sha": "b" * 40}, "run": {"id": GPU_RUN}, "typed run": {"id": str(RUN)},
                    "failed": {"conclusion": "failure"}, "unfinished": {"status": "in_progress"}}
            for name, changes in runs.items():
                with self.subTest(platform=platform, run=name):
                    self.answer_run(producer_run(**changes), good)
                    self.refused(self.command("verify-desktop-run", RELEASE_MATRIX=matrix_of(platform)),
                                 "producer run .* differs")
            jobs = {"missing": [], "repeated": [good, good], "another platform's": [producer_job(other)],
                    "failed": [{**good, "conclusion": "failure"}], "skipped": [{**good, "conclusion": "skipped"}],
                    "another commit's": [{**good, "head_sha": "b" * 40}], "another run's": [{**good, "run_id": GPU_RUN}],
                    "self-hosted": [{**good, "labels": ["self-hosted"]}], "unnumbered": [{**good, "id": None}]}
            for name, rows in jobs.items():
                with self.subTest(platform=platform, job=name):
                    self.answer_run(producer_run(), *rows)
                    self.refused(self.command("verify-desktop-run", RELEASE_MATRIX=matrix_of(platform)), platform)
            with self.subTest(platform=platform, run="none selected"):
                self.refused(self.command("verify-desktop-run", RELEASE_MATRIX=matrix_of(platform), DESKTOP_RUN_ID=""),
                             "DESKTOP_RUN_ID is not a workflow run ID")
        self.assertFalse((self.temp / "desktop-run.json").exists())

    def test_a_release_without_desktop_legs_reads_no_producer_run(self) -> None:
        for command in ("verify-desktop-run", "await-desktop-run"):
            done = self.command(command, RELEASE_MATRIX=matrix_of(), DESKTOP_RUN_ID="")
            self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
        done = self.command("verify-desktop-run", "--platform", "darwin-arm64", RELEASE_MATRIX=matrix_of("linux-x64"))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.refused(self.command("verify-desktop-run", "--platform", "linux-arm64", RELEASE_MATRIX=matrix_of("linux-x64")),
                     "outside the release matrix")

    def test_both_linux_legs_require_the_same_unique_producer_at_finalization(self) -> None:
        platforms = ("linux-x64", "linux-arm64")
        self.answer_run(producer_run(), *(producer_job(name, id=index + 1) for index, name in enumerate(platforms)))
        for listed, error in (
                ([], "no longer listed"),
                ([producer_run(), producer_run(id=42)], "more than one"),
                ([producer_run(id=42)], "differs from selected run"),
                ([producer_run(conclusion="failure")], "no longer successful")):
            for platform in (*platforms, None):
                with self.subTest(platform=platform, error=error):
                    self.listing(*listed)
                    args = ("--platform", platform) if platform else ()
                    done = self.command("verify-selected-run", *args, script="desktop_sdk_producer.py",
                                        RELEASE_MATRIX=matrix_of(*platforms))
                    self.refused(done, error)
                    self.assertFalse((self.temp / "desktop-run.json").exists())
        self.listing(producer_run())
        done = self.command("verify-selected-run", script="desktop_sdk_producer.py",
                            RELEASE_MATRIX=matrix_of(*platforms))
        self.assertEqual(done.returncode, 0, done.stderr)
        done = self.command("verify-selected-run", script="desktop_sdk_producer.py", RELEASE_MATRIX=matrix_of())
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_locating_step_outputs_only_a_successful_run(self) -> None:
        output = self.temp / "output"
        for run, expected in ((producer_run(), f"run-id={RUN}\n"), (producer_run(conclusion="failure"), ""),
                              (producer_run(conclusion="cancelled"), "")):
            with self.subTest(conclusion=run["conclusion"]):
                self.listing(run)
                output.write_text("")
                done = subprocess.run(["bash", "-e", "-c", step_script(FINALIZER, "Locate the desktop SDK producer run")],
                                      cwd=ROOT, capture_output=True, text=True,
                                      env={**self.env, "RELEASE_MATRIX": matrix_of("linux-x64"), "GITHUB_OUTPUT": str(output)})
                self.assertEqual(done.returncode == 0, bool(expected), done.stderr)
                self.assertEqual(output.read_text(), expected)


class Waiting(unittest.TestCase):
    def wait(self, *answers: object) -> tuple[int, float]:
        """Run the wait on a fake clock; the last answer repeats."""
        now = [0.0]
        queue = list(answers)

        def answer(*_, timeout):
            value = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(value, Exception):
                raise value
            return [{"workflow_runs": value}]

        with mock.patch.object(release, "gh_json", side_effect=answer), contextlib.redirect_stderr(io.StringIO()):
            result = release.await_desktop_run(REPOSITORY, TAG, SOURCE, clock=lambda: now[0],
                                               sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        return result, now[0]

    def test_a_run_that_starts_late_or_finishes_later_is_waited_for(self) -> None:
        offline = subprocess.CalledProcessError(1, "gh")
        running = producer_run(status="in_progress", conclusion=None)
        self.assertEqual(self.wait([], offline, [running], [producer_run()]), (RUN, 180.0))

    def test_a_missing_failed_or_late_run_refuses_the_release(self) -> None:
        running = producer_run(status="queued", conclusion=None)
        for name, answer, message in (
                ("absent", [], "no desktop producer run started"),
                ("another tag's", [producer_run(head_branch="v0.2.13")], "no desktop producer run started"),
                ("late", [running], "did not finish in time"),
                ("unreadable", subprocess.CalledProcessError(1, "gh"), "did not finish in time"),
                ("failed", [producer_run(conclusion="failure")], "ended as failure"),
                ("timed out", [producer_run(conclusion="timed_out")], "ended as timed_out"),
                ("two runs", [producer_run(), producer_run(id=42)], "more than one")):
            with self.subTest(name), self.assertRaisesRegex(ValueError, message):
                self.wait(answer)

    def test_success_arriving_at_deadline_is_refused(self) -> None:
        clock = iter((0, 0, release.DESKTOP_RUN_TIMEOUT))  # The start, the turn, and after the answer.
        with mock.patch.object(release, "gh_json", return_value=[{"workflow_runs": [producer_run()]}]), \
                self.assertRaisesRegex(ValueError, "did not finish in time"):
            release.await_desktop_run(REPOSITORY, TAG, SOURCE, clock=lambda: next(clock))


class Artifacts(FakeApi):
    def publish(self, platform: str, *, run_id: int = RUN, digest: str | None = None) -> None:
        stream = io.BytesIO()
        with ZipFile(stream, "w") as bundle:
            bundle.writestr("SHA256SUMS", platform)
        data = stream.getvalue()
        self.row = {"id": 9, "name": f"vellum-gpu-{platform}-evidence-attempt-1", "expired": False, "created_at": "2026-12-24T01:30:00Z",
                    "digest": digest or f"sha256:{hashlib.sha256(data).hexdigest()}", "workflow_run": {"id": run_id}}
        self.answer(f"{RUNS}/artifacts?name={self.row['name']}&per_page=100", [{"artifacts": [self.row]}])
        self.answer(f"{RUNS}/artifacts?per_page=100", [{"artifacts": [self.row, {"name": "vellum-other"}]}])
        self.answer_run(producer_run(), producer_job(platform))
        self.answer(f"repos/{REPOSITORY}/actions/artifacts/9/zip", data)

    def download(self, platform: str, *extra: str) -> subprocess.CompletedProcess:
        return self.command("download-source", "--platform", platform, *extra, RELEASE_MATRIX=matrix_of(platform))

    def test_a_missing_foreign_or_altered_artifact_is_refused(self) -> None:
        for platform in PRODUCED:
            with self.subTest(platform=platform):
                self.publish(platform)
                self.answer(f"{RUNS}/artifacts?name={self.row['name']}&per_page=100", [{"artifacts": []}])
                self.refused(self.download(platform), "expected one active source artifact")
                self.publish(platform, run_id=GPU_RUN)
                self.refused(self.download(platform), "not bound to run 41")
                self.publish(platform, digest="sha256:" + "0" * 64)
                self.refused(self.download(platform), "digest mismatch")
                self.assertFalse((self.temp / "gpu").exists())

    def test_artifact_identity_types_are_strictly_bound(self) -> None:
        self.publish("linux-x64")
        self.answer(f"{RUNS}/artifacts?per_page=100", [{"artifacts": [{**self.row, "id": 9.0}]}])
        self.refused(self.download("linux-x64"), "changed after it was checked")

    def test_the_finalizer_takes_only_the_validated_artifact(self) -> None:
        for platform in PRODUCED:
            with self.subTest(platform=platform):
                trusted = release.trusted_leg(self.temp, platform)
                trusted.mkdir(parents=True)
                self.publish(platform)
                identity = {"id": 9, "name": self.row["name"], "digest": self.row["digest"], "source_run_id": RUN}
                for changes in ({"digest": "sha256:" + "0" * 64}, {"source_run_id": GPU_RUN},
                                 {"id": 8}, {"id": 9.0}, {"id": True}):
                    (trusted / "trusted-source-artifact.json").write_text(json.dumps({**identity, **changes}))
                    self.refused(self.download(platform, "--validated"), "identity differs")
                (trusted / "trusted-source-artifact.json").write_text(json.dumps(identity))
                done = self.download(platform, "--validated")
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual((self.temp / "gpu" / platform / "SHA256SUMS").read_text(), platform)

    def test_universal_validation_reads_only_the_two_mac_inputs(self) -> None:
        matrix = json.loads(matrix_of("linux-x64", "linux-arm64"))
        intel = {"platform": "darwin-x64", "source_artifact": "vellum-gpu-macos-intel-evidence"}
        matrix["include"].append(intel)
        run = step_script(FINALIZER, "Assemble and validate universal SDK")
        download = "python3 -I scripts/sdk_release_matrix.py download-validation"
        prefix, rest = run.split(download, 1)
        self.assertIn("select-validation", rest)

        def selected(value: str) -> subprocess.CompletedProcess:
            return subprocess.run(["bash", "-c", prefix + 'printf "%s" "$RELEASE_MATRIX"'], cwd=ROOT,
                                  env={**self.env, "RELEASE_MATRIX": value}, capture_output=True, text=True)

        done = selected(json.dumps(matrix))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {"include": [matrix["include"][0], intel]})
        self.refused(selected(matrix_of("linux-arm64")), "requires both macOS legs")

    def test_a_leg_without_a_validation_bundle_refuses_the_release(self) -> None:
        release.trusted_leg(self.temp, "darwin-arm64").with_name(
            "vellum-trusted-sdk-validation-darwin-arm64-attempt-1").mkdir(parents=True)
        for platform in PRODUCED:
            with self.subTest(platform=platform), \
                    self.assertRaisesRegex(ValueError, f"no validation bundle for {platform}"):
                release.select_validation(self.temp, [platform, "darwin-arm64"], 1)


class Reruns(FakeApi):
    """Which attempt's artifact `download-source` takes, for a macOS leg and a desktop leg."""

    LEGS = {"darwin-x64": ("sdk-intel-release", "Locked macOS GPU proof", GPU_RUN, "vellum-gpu-macos-intel-evidence"),
            "linux-x64": ("sdk-linux-x64-release", "Desktop SDK producer", RUN, "vellum-gpu-linux-x64-evidence"),
            "web-wasm32": ("sdk-web-wasm32-release", "Desktop SDK producer", RUN, "vellum-gpu-web-wasm32-evidence")}

    relisted: dict = {}  # What the listing by name says instead.

    def job(self, attempt: int, ran_in: int | None = None, **changes) -> dict:
        """The leg's row in `attempt`; a rerun that left it out copies the attempt it ran in."""
        ran = ran_in or attempt
        return {"name": self.name, "workflow_name": self.workflow, "run_id": self.run, "id": 100 + attempt,
                "run_attempt": attempt, "head_sha": SOURCE, "status": "completed", "conclusion": "success",
                "created_at": f"2026-12-24T{attempt:02}:00:00Z", "started_at": f"2026-12-24T{ran:02}:00:05Z",
                "completed_at": f"2026-12-24T{ran:02}:30:00Z", "runner_id": ran, "runner_name": f"runner {ran}",
                "labels": [release.PRODUCER_LEGS.get(self.platform, {"runner": "macos"})["runner"]], **changes}

    def take(self, jobs: list[dict], suffixes: list[str], *extra: str, **changes) -> subprocess.CompletedProcess:
        """Offer one artifact per suffix, each holding its own suffix, and download the leg's."""
        endpoint = f"repos/{REPOSITORY}/actions/runs/{self.run}"
        self.answer(endpoint, {"id": self.run, "run_attempt": len(jobs)})
        for number, row in enumerate(jobs, 1):
            self.answer(f"{endpoint}/attempts/{number}/jobs?per_page=100", [{"jobs": [{"name": "other"}]}, {"jobs": [row]}])
        self.rows = []
        for number, suffix in enumerate(suffixes, 1):
            stream = io.BytesIO()
            with ZipFile(stream, "w") as bundle:
                bundle.writestr("SHA256SUMS", suffix)
            built = suffix.removeprefix("-attempt-").rjust(2, "0")
            self.rows.append({"id": number, "name": self.artifact + suffix, "expired": False,
                              "created_at": f"2026-12-24T{built}:10:00Z",
                              "digest": f"sha256:{hashlib.sha256(stream.getvalue()).hexdigest()}",
                              "workflow_run": {"id": self.run}, **changes})
            self.answer(f"repos/{REPOSITORY}/actions/artifacts/{number}/zip", stream.getvalue())
        self.answer(f"{endpoint}/artifacts?per_page=100", [{"artifacts": self.rows}, {"artifacts": [{"name": "vellum-x"}]}])
        for row in self.rows:
            self.answer(f"{endpoint}/artifacts?name={row['name']}&per_page=100",
                        [{"artifacts": [{**other, **self.relisted} for other in self.rows if other["name"] == row["name"]]}])
        rows = [{"platform": "darwin-arm64", "source_artifact": "vellum-gpu-macos-arm64-evidence"},
                {"platform": self.platform, "source_artifact": self.artifact}]
        done = self.command("download-source", "--platform", self.platform, *extra,
                            RELEASE_MATRIX=json.dumps({"include": rows}))
        self.taken = None
        if done.returncode == 0:
            target = self.temp / "gpu"
            self.taken = (target / "SHA256SUMS").read_text()
            target.rename(self.root / f"taken-{len(list(self.root.iterdir()))}")
        return done

    def legs(self):
        for self.platform, (self.name, self.workflow, self.run, self.artifact) in self.LEGS.items():
            with self.subTest(platform=self.platform):
                yield self.platform

    def test_the_newest_attempt_that_ran_the_leg_supplies_it(self) -> None:
        failed = {"conclusion": "failure"}
        for _ in self.legs():
            for name, jobs, suffixes, expected in (
                    ("no rerun", [self.job(1)], ["-attempt-1"], "-attempt-1"),
                    ("another leg rerun", [self.job(1), self.job(2, 1), self.job(3, 1)], ["-attempt-1"], "-attempt-1"),
                    ("this leg rerun after a failure", [self.job(1, **failed), self.job(2)], ["-attempt-2"], "-attempt-2"),
                    ("this leg rerun after its upload", [self.job(1, **failed), self.job(2)],
                     ["-attempt-1", "-attempt-2"], "-attempt-2"),
                    ("all legs rerun", [self.job(1), self.job(2)], ["-attempt-1", "-attempt-2"], "-attempt-2"),
                    ("rerun, then left out", [self.job(1), self.job(2), self.job(3, 2)],
                     ["-attempt-1", "-attempt-2"], "-attempt-2")):
                with self.subTest(name):
                    done = self.take(jobs, suffixes)
                    self.assertEqual((done.returncode, self.taken), (0, expected), done.stderr)
                    identity = json.loads((self.temp / "trusted-source-artifact.json").read_text())
                    self.assertEqual(identity["name"], self.artifact + expected)
                    self.assertEqual((self.root / "output").read_text().splitlines()[-2:],
                                     [f"run-id={self.run}", f"run-attempt={expected.removeprefix('-attempt-')}"])

    def test_an_artifact_that_changed_after_its_check_is_refused(self) -> None:
        """The listing by name must show the artifact whose upload time was checked."""
        for _ in self.legs():
            for extra in ((), ("--validated",)):
                for changes in ({"id": 7}, {"digest": "sha256:" + "0" * 64}):
                    with self.subTest(extra=extra, changes=changes):
                        self.relisted = {}
                        self.assertEqual(self.take([self.job(1)], ["-attempt-1"]).returncode, 0)
                        other = {**self.rows[0], **changes}
                        trusted = release.trusted_leg(self.temp, self.platform)
                        trusted.mkdir(parents=True, exist_ok=True)
                        (trusted / "trusted-source-artifact.json").write_text(json.dumps(
                            {**{key: other[key] for key in ("id", "digest", "name")}, "source_run_id": self.run}))
                        self.relisted = changes
                        self.refused(self.take([self.job(1)], ["-attempt-1"], *extra), "changed after it was checked")

    def test_a_newer_failure_or_a_wrong_artifact_is_refused(self) -> None:
        for _ in self.legs():
            first, both = [self.job(1)], [self.job(1), self.job(2)]
            for name, jobs, suffixes, message in (
                    ("newer failure", [self.job(1), self.job(2, conclusion="failure")], ["-attempt-1"], "attempt 2 has no successful"),
                    ("newer cancellation", [self.job(1), self.job(2, conclusion="cancelled")], ["-attempt-1"],
                     "attempt 2 has no successful"),
                    ("only the older artifact", both, ["-attempt-1"], "exactly one source artifact .*-attempt-2"),
                    ("no artifact", first, [], "exactly one source artifact"),
                    ("an attempt that did not run it", [self.job(1), self.job(2, 1)], ["-attempt-1", "-attempt-2"],
                     "unexpected source artifact"),
                    ("a later attempt", first, ["-attempt-1", "-attempt-2"], "unexpected source artifact"),
                    ("an older tag", first, [""], "this tag predates attempt-numbered artifacts"),
                    ("no attempt number", first, ["", "-attempt-1"], "has no attempt number"),
                    ("a malformed attempt", first, ["-attempt-1", "-attempt-01"], "unexpected source artifact"),
                    ("a duplicate", first, ["-attempt-1", "-attempt-1"], "exactly one source artifact"),
                    ("an older duplicate", both, ["-attempt-1", "-attempt-1", "-attempt-2"], "exactly one source artifact"),
                    ("another run's job", [self.job(1, run_id=7)], ["-attempt-1"], "has no successful"),
                    ("another workflow's job", [self.job(1, workflow_name="Linux")], ["-attempt-1"], "has no successful"),
                    ("another commit's job", [self.job(1, head_sha="b" * 40)], ["-attempt-1"], "has no successful")):
                with self.subTest(name):
                    self.refused(self.take(jobs, suffixes), message)
            for changes, message in (*(({"created_at": when}, "was not uploaded while attempt 1 ran") for when in (
                                         "2026-12-24T01:00:04Z", "2026-12-24T01:30:01Z", "2026-02-30T01:10:00Z",
                                         "2026-12-24 01:10", None)),
                                     ({"workflow_run": {"id": 7}}, "not bound to run"),
                                     ({"expired": True}, "one active source artifact")):
                with self.subTest(changes=changes):
                    self.refused(self.take(first, ["-attempt-1"], **changes), message)
            jobs = [self.job(1, created_at="2026-02-28T22:00:00Z",
                             started_at="2026-02-28T23:00:00Z", completed_at="2026-03-01T01:00:00Z")]
            self.refused(self.take(jobs, ["-attempt-1"], created_at="2026-02-30T00:00:00Z"),
                         "was not uploaded while attempt 1 ran")

    def test_a_rerun_after_validation_refuses_the_validated_artifact(self) -> None:
        for platform in self.legs():
            self.assertEqual(self.take([self.job(1)], ["-attempt-1"]).returncode, 0)
            trusted = release.trusted_leg(self.temp, platform)
            trusted.mkdir(parents=True)
            (self.temp / "trusted-source-artifact.json").rename(trusted / "trusted-source-artifact.json")
            self.refused(self.take([self.job(1), self.job(2)], ["-attempt-1", "-attempt-2"], "--validated"),
                         "identity differs")


class RendererBinding(FakeApi):
    """What the producer records, judged by the finalizer's own step."""

    def produce(self, platform: str) -> dict:
        directory = self.temp / "gpu" / platform
        directory.mkdir(parents=True, exist_ok=True)
        renderer = self.root / "renderer.zip"
        renderer.write_bytes(platform.encode())
        self.lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text())
        self.lock["platforms"][platform]["sha256"] = producer.file_sha256(renderer)
        lock = self.temp / "release-source-renderer-lock/renderer-lock.json"
        lock.parent.mkdir(exist_ok=True)
        lock.write_text(json.dumps(self.lock))
        env = {"GITHUB_RUN_ID": str(RUN), "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": SOURCE, "GITHUB_REPOSITORY": REPOSITORY}
        with mock.patch.object(release, "gh_json", return_value=[{"jobs": [producer_job(platform)]}]), \
                mock.patch.object(producer, "LOCK", lock):
            producer.bind(platform, directory, renderer, env)
        self.binding = directory / "renderer-binding.json"
        return json.loads(self.binding.read_text())

    def finalize(self, platform: str, value: dict, job: dict | None = None,
                 earlier: tuple[dict, ...] = (), **listed) -> subprocess.CompletedProcess:
        self.binding.write_text(json.dumps(value))
        # Only the desktop run lists the producer's job; the GPU proof's list has another.
        (self.temp / "source-run-jobs.json").write_text(json.dumps([{"jobs": []}]))
        pages = [{"jobs": [job or producer_job(platform)]}]
        (self.temp / "desktop-run-jobs.json").write_text(
            json.dumps([{"jobs": [{**pages[0]["jobs"][0], **listed}]}]))
        (self.temp / "desktop-run-attempts.json").write_text(json.dumps([
            *([{"jobs": [row]}] for row in earlier), pages]))
        rows = json.dumps({"include": [{"platform": platform, "source_artifact": f"vellum-gpu-{platform}-evidence"}]})
        return subprocess.run(["bash", "-e", "-c", step_script(FINALIZER, "Bind each renderer leg to its source job")],
                              cwd=ROOT, env={**self.env, "RELEASE_MATRIX": rows}, capture_output=True, text=True)

    def test_only_the_locked_renderer_of_the_producer_job_is_accepted(self) -> None:
        for platform in PLATFORMS:
            value = self.produce(platform)
            done = self.finalize(platform, value)
            self.assertEqual(done.returncode, 0, done.stderr)
            macos = self.lock["platforms"]["macos-arm64"]["sha256"]
            for changes in ({"renderer_archive_sha256": macos}, {"renderer_archive_sha256": "0" * 64},
                            {"renderer_lock_sha256": "0" * 64}, {"source_run_id": GPU_RUN}, {"source_job_id": 53},
                            {"source_run_attempt": 2}, {"source_commit": "b" * 40}, {"platform": "darwin-arm64"},
                            {"source_job": "gpu-macos-arm64"}):
                with self.subTest(platform=platform, changes=changes):
                    self.refused(self.finalize(platform, {**value, **changes}), "does not match the tagged source")
            with self.subTest(platform=platform, job="gpu proof"):
                self.refused(self.finalize(platform, value, producer_job(platform, name="gpu-macos-arm64")),
                             "exactly one producer job")
            with self.subTest(platform=platform, binding="missing"):
                self.binding.unlink()
                self.refused(self.command("verify-renderer-binding", "--binding-root", str(self.binding.parent),
                                          "--platform", platform, "--source", SOURCE, "--legacy-only", "false",
                                          "--lock", str(self.temp / "release-source-renderer-lock/renderer-lock.json"),
                                          "--jobs", str(self.temp / "desktop-run-jobs.json"),
                                          "--attempts", str(self.temp / "desktop-run-attempts.json"),
                                          "--archive", os.devnull),
                             "missing or duplicated")

    def test_a_desktop_leg_that_a_producer_rerun_left_out_keeps_its_binding(self) -> None:
        for platform in PLATFORMS:
            value, ran = self.produce(platform), producer_job(platform)
            # GitHub's copy of the job in attempt 2, and the same job really run again.
            copy = {**ran, "id": 60, "run_attempt": 2, "created_at": "2026-12-24T03:00:00Z"}
            again = {**copy, "started_at": "2026-12-24T03:00:05Z", "completed_at": "2026-12-24T04:00:00Z", "runner_id": 8}
            with self.subTest(platform=platform):
                done = self.finalize(platform, value, copy, (ran,))
                self.assertEqual(done.returncode, 0, done.stderr)
                for listed, first, message in (
                        ({"runner_name": "other"}, ran, "listings differ"), ({"labels": ["other"]}, ran, "attempt 2 did not build"),
                        ({"runner_id": 7.0}, ran, "attempt 2 has no successful"),
                        ({}, {**ran, "labels": ["other"]}, "attempt 1 did not build")):
                    self.refused(self.finalize(platform, value, copy, (first,), **listed), message)
                rebuilt = {**value, "source_job_id": 60, "source_run_attempt": 2}
                self.refused(self.finalize(platform, rebuilt, copy, (ran,)), "does not match the tagged source")
                self.refused(self.finalize(platform, value, again, (ran,)), "does not match the tagged source")
                done = self.finalize(platform, rebuilt, again, ({**ran, "conclusion": "failure"},))
                self.assertEqual(done.returncode, 0, done.stderr)
                self.refused(self.finalize(platform, value, {**again, "conclusion": "failure"}, (ran,)),
                             "attempt 2 has no successful")
                # The GPU proof's run and workflow cannot vouch for a desktop leg.
                for changes in ({"run_id": GPU_RUN}, {"workflow_name": release.SOURCE_WORKFLOW_NAME}):
                    self.refused(self.finalize(platform, value, {**copy, **changes}, ({**ran, **changes},)),
                                 "attempt 2 has no successful")


class ProducerHelper(unittest.TestCase):
    def test_a_tag_builds_the_enabled_legs_and_a_manual_run_the_named_one(self) -> None:
        table = {"linux-x64": {"enabled": True, "runner": "a"}, "windows-x64": {"enabled": False, "runner": "b"}}
        web_off = {"web-wasm32": {"enabled": False, "runner": "a"}}
        with mock.patch.object(producer, "DESKTOP_RELEASE_LEGS", table), \
                mock.patch.object(producer, "WEB_RELEASE_LEGS", web_off):
            self.assertEqual(producer.select("push", ""), ["linux-x64"])
            self.assertEqual(producer.select("workflow_dispatch", "windows-x64"), ["windows-x64"])
            self.assertEqual(producer.select("workflow_dispatch", "web-wasm32"), ["web-wasm32"])
            with mock.patch.object(producer, "WEB_RELEASE_LEGS", {"web-wasm32": {"enabled": True, "runner": "a"}}):
                for event, requested, lines in (("push", "", 'platforms=["linux-x64"]\nweb=true\n'),
                                                ("workflow_dispatch", "web-wasm32", "platforms=[]\nweb=true\n"),
                                                ("workflow_dispatch", "linux-x64", 'platforms=["linux-x64"]\nweb=false\n')):
                    printed = io.StringIO()
                    with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": event}), contextlib.redirect_stdout(printed):
                        self.assertEqual(producer.main(["select", "--platform", requested]), 0)
                    self.assertEqual(printed.getvalue(), lines)
            for event, platform in (("workflow_dispatch", ""), ("workflow_dispatch", "darwin-arm64"),
                                    ("pull_request", "linux-x64")):
                with self.subTest(event=event, platform=platform), self.assertRaises(ValueError):
                    producer.select(event, platform)

    def test_the_locked_renderer_is_the_pinned_builders_own_asset(self) -> None:
        lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text())
        for platform in PLATFORMS:
            row = lock["platforms"][platform]
            url, digest = producer.renderer_coordinates(lock, platform)
            self.assertEqual(url, f"https://github.com/danielraffel/skia-builder/releases/download/{row['release']}/{row['asset']}")
            self.assertEqual(digest, row["sha256"])
            for changes in ({"asset": lock["platforms"]["macos-arm64"]["asset"]}, {"release": "chrome/m1-attested.1"},
                            {"release": "main"}, {"sha256": "0"}):
                bad = {**lock, "platforms": {**lock["platforms"], platform: {**row, **changes}}}
                with self.subTest(platform=platform, changes=changes), self.assertRaisesRegex(ValueError, "unexpected"):
                    producer.renderer_coordinates(bad, platform)
        with self.assertRaisesRegex(ValueError, "unexpected"):
            producer.renderer_coordinates({**lock, "builder": {"repository": "https://example.invalid/x"}}, "linux-x64")

    def test_a_download_with_other_bytes_is_refused(self) -> None:
        def wrong_bytes(args, **kwargs):
            Path(args[args.index("--output") + 1]).write_bytes(b"x")
            return subprocess.CompletedProcess(args, 0, "200")
        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(subprocess, "run", side_effect=wrong_bytes):
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                producer.fetch_renderer("windows-x64", Path(temp) / "renderer")
            self.assertEqual(list((Path(temp) / "renderer").iterdir()), [])

    def image(self, platform: str) -> bytes:
        if platform.startswith("windows-"):
            data = bytearray(1024)
            data[:2] = b"MZ"
            struct.pack_into("<I", data, 0x3c, 128)
            data[128:132] = b"PE\0\0"
            struct.pack_into("<HHIIIHH", data, 132, {"windows-x64": 0x8664, "windows-arm64": 0xaa64}[platform], 1, 0, 0, 0, 240, 0x2022)
            struct.pack_into("<H", data, 152, 0x20b)
            return bytes(data)
        data = bytearray(128)
        data[:6] = b"\x7fELF\x02\x01"
        struct.pack_into("<H", data, 18, {"linux-x64": 62, "linux-arm64": 183}[platform])
        struct.pack_into("<Q", data, 40, 64)
        struct.pack_into("<HH", data, 58, 64, 1)
        return bytes(data)

    def archive(self, directory: Path, platform: str, *images: bytes) -> Path:
        path = directory / f"vellum-sdk-0.2.13-{platform}.tar.gz"
        with tarfile.open(path, "w:gz") as package:
            for index, data in enumerate(images):
                member = tarfile.TarInfo(f"sdk/lib/image{index}")
                member.size = len(data)
                package.addfile(member, io.BytesIO(data))
        return path

    def test_an_archive_for_another_machine_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for platform in PLATFORMS:
                system, _, machine = platform.partition("-")
                other = f"{system}-{'arm64' if machine == 'x64' else 'x64'}"
                with self.subTest(platform=platform):
                    self.assertEqual(
                        producer.check_architecture(platform, self.archive(root, platform, self.image(platform))), 1)
                    with self.assertRaises(ArtifactError):
                        producer.check_architecture(platform, self.archive(root, platform, self.image(other)))
            with self.assertRaisesRegex(ValueError, "foreign native image"):
                producer.check_architecture("windows-x64", self.archive(root, "windows-x64", self.image("linux-x64")))

    def test_a_foreign_image_beside_a_right_one_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            for foreign in (self.image("windows-x64"), bytes.fromhex("cffaedfe"), bytes.fromhex("cafebabe")):
                archive = self.archive(Path(temp), "linux-x64", self.image("linux-x64"), foreign)
                with self.subTest(foreign[:4]), self.assertRaisesRegex(ValueError, "foreign native image"):
                    producer.check_architecture("linux-x64", archive)

    def test_archive_paths_reject_windows_aliases_before_extraction(self) -> None:
        for members in (("CON.txt",), ("a/con .h",), ("COM\u00b9",), ("folder/name. ",), ("folder/a", "FOLDER/A")):
            with self.subTest(members=members), self.assertRaises(ValueError):
                release.safe_archive_members(list(members))

    def test_staged_checksums_are_the_ones_the_release_requires(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = self.archive(root, "windows-x64", b"x")
            receipt = root / "receipt.json"
            receipt.write_text("{}")
            producer.stage("windows-x64", root, receipt)
            names = (archive.name, "install.sh", "install_core.py")
            self.assertEqual((root / "SHA256SUMS").read_bytes().decode(),
                             "".join(sorted(f"{producer.file_sha256(root / name)}  {name}\n" for name in names)))
            self.assertTrue((root / "pulp-view-audio-archive.json").is_file())
            scripts = root / "scripts"
            scripts.mkdir()
            for name in ("install.sh", "install_core.py", "INSTALLER_SHA256SUMS"):
                (scripts / name).write_bytes((ROOT / "scripts" / name).read_bytes())
            (scripts / "install.sh").write_text("changed")
            with self.assertRaisesRegex(ValueError, "do not match INSTALLER_SHA256SUMS"):
                producer.stage("windows-x64", root, receipt, scripts)

    def test_a_manual_run_checks_the_installed_sdk_on_its_own_machine(self) -> None:
        import sdk_installed_consumer

        good = {"target": "linux-arm64", "claims": {"gpu_renderer": True}, "sha256": "d" * 64}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = self.archive(root, "linux-arm64", b"x")
            receipt = root / "receipt.json"
            receipt.write_text(json.dumps({"archive": "/pinned/view-audio"}))

            def check(value: dict, machine: str = "aarch64") -> mock.Mock:
                done = mock.Mock(stdout=json.dumps(value))
                consumer = root / f"consumer-{len(list(root.iterdir()))}"
                with mock.patch.object(producer.host, "machine", return_value=machine), \
                        mock.patch.object(producer.subprocess, "run", return_value=done) as run, \
                        mock.patch.object(sdk_installed_consumer, "validate_gpu_mirror_sdk",
                                          return_value={"ok": True}) as validate:
                    producer.validate_installed("linux-arm64", root, receipt, consumer)
                self.assertIn(str(root / "SHA256SUMS"), run.call_args.args[0])
                self.assertIs(run.call_args.kwargs["check"], True)
                return validate

            called = check(good).call_args
            self.assertEqual(called.args[:2], (good, archive))
            self.assertEqual(called.kwargs["view_audio_archive"], Path("/pinned/view-audio"))
            self.assertEqual(called.kwargs["forbid_path"], ROOT)
            self.assertEqual(json.loads((root / "sdk-installed-validation.json").read_text()), {"ok": True})
            for value, machine, message in ((good, "x86_64", "cannot be checked"),
                                            ({**good, "target": "linux-x64"}, "aarch64", "is not a linux-arm64 SDK"),
                                            ({**good, "claims": {"gpu_renderer": False}}, "aarch64", "claims its GPU")):
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    check(value, machine)
        self.assertEqual(set(producer.MACHINES), set(PLATFORMS))
        self.assertEqual(set(producer.MSVC_TOOLS), {name for name in PLATFORMS if name.startswith("windows-")})

    def test_the_developer_shell_adds_only_its_compiler_variables(self) -> None:
        listing = "\n".join((r"Path=C:\vs\bin;C:\Windows", r"INCLUDE=C:\vs\include", r"LIB=C:\vs\lib",
                             r"VCToolsInstallDir=C:\vs", "SECRET=x"))
        variables, entries = producer.developer_environment({"PATH": r"c:\windows"}, listing)
        self.assertEqual(entries, [r"C:\vs\bin"])
        self.assertEqual(set(variables), {"INCLUDE", "LIB", "VCToolsInstallDir"})
        with self.assertRaisesRegex(ValueError, "no compiler environment"):
            producer.developer_environment({}, r"Path=C:\Windows")


class Binding(unittest.TestCase):
    """The record a leg writes names its own job and only the locked renderer."""

    def test_a_binding_needs_the_locked_renderer_and_exactly_one_job(self) -> None:
        env = {"GITHUB_RUN_ID": "41", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": SOURCE,
               "GITHUB_REPOSITORY": "Generous-Corp/vellum"}
        for platform in PLATFORMS:
            job = {"id": 52, "name": f"sdk-{platform}-release", "head_sha": SOURCE}
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                renderer, lock_path = root / "renderer.zip", root / "renderer-lock.json"
                renderer.write_bytes(platform.encode())
                lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text())
                lock["platforms"][platform]["sha256"] = producer.file_sha256(renderer)
                lock_path.write_text(json.dumps(lock))

                def bind(*jobs: dict) -> None:
                    with mock.patch.object(release, "gh_json", return_value=[{"jobs": list(jobs)}]), \
                            mock.patch.object(producer, "LOCK", lock_path):
                        producer.bind(platform, root, renderer, env)

                bind(job, {**job, "name": "another"})
                value = json.loads((root / "renderer-binding.json").read_text())
                self.assertEqual((value["platform"], value["source_job"], value["source_job_id"], value["source_commit"]),
                                 (platform, job["name"], 52, SOURCE))
                for jobs in ((), (job, job), ({**job, "head_sha": "b" * 40},), ({**job, "name": "gpu-macos-arm64"},)):
                    with self.assertRaisesRegex(ValueError, "exactly one"):
                        bind(*jobs)
                renderer.write_bytes(b"other")
                with self.assertRaisesRegex(ValueError, "does not match its lock row"):
                    bind(job)


class Receipts(unittest.TestCase):
    def test_a_windows_receipt_is_read_by_windows_path_rules_only_for_windows(self) -> None:
        import fetch_view_audio_archive as fetch

        descriptor = {"source_sha": SOURCE, "archive": {"name": "a.a", "sha256": "b" * 64},
                      "manifest": {"name": "m.json"}, "workflow_run_id": 7}
        directory = PureWindowsPath(r"D:\a\_temp\pulp-view-audio")
        record = fetch.fetch_receipt(descriptor, "c" * 64, directory)
        for platform in ("windows-x64", "windows-arm64"):
            release.check_view_audio_receipt(record, descriptor, "c" * 64, None, platform)
        cases = [(record, "linux-x64"),
                 (fetch.fetch_receipt(descriptor, "c" * 64, Path("/tmp/pulp-view-audio")), "windows-x64"),
                 (fetch.fetch_receipt(descriptor, "c" * 64, PureWindowsPath(r"D:\a\other")), "windows-x64"),
                 (fetch.fetch_receipt(descriptor, "c" * 64, PureWindowsPath(r"D:\a\other")), "windows-arm64"),
                 (fetch.fetch_receipt(descriptor, "c" * 64, PureWindowsPath(r"D:\a\..\pulp-view-audio")), "windows-x64"),
                 ({**record, "archive_sha256": "0" * 64}, "windows-x64")]
        for value, platform in cases:
            with self.subTest(archive=value["archive"], platform=platform), self.assertRaises(ValueError):
                release.check_view_audio_receipt(value, descriptor, "c" * 64, None, platform)


class SourcePin(unittest.TestCase):
    """The release checks each desktop SDK against the archive its own source commit pins."""

    def setUp(self) -> None:
        import platform_closures as records
        import fetch_view_audio_archive as fetch
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo, self.pin = self.root / "repo", self.root / "release-source-pin"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        receipts = json.loads((ROOT / fetch.INDEX_PATH).read_text())
        self.export = fetch.newest_receipt_path(receipts)
        self.files = {fetch.INDEX_PATH: json.dumps(receipts), self.export: "{}", fetch.DESCRIPTOR_PATH: "darwin"}
        self.index = records.INDEX
        listed = {name: f"{records.ROOT}/{name}/record.json" for name in PLATFORMS}
        self.files[self.index] = json.dumps({"platforms": listed})
        for name in PLATFORMS:
            self.files |= {listed[name]: f"record {name}", fetch.descriptor_path(name): f"pin {name}"}

    def materialize(self, platform: str | None = None, matrix: str | None = None) -> subprocess.CompletedProcess:
        for name, text in self.files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run([*git, "add", "-A"], cwd=self.repo, check=True)
        subprocess.run([*git, "commit", "-qm", "fixture", "--allow-empty"], cwd=self.repo, check=True)
        env = {**os.environ, "RUNNER_TEMP": str(self.root),
               "SOURCE_COMMIT": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()}
        env |= {name: value for name, value in (("RELEASE_PLATFORM", platform), ("RELEASE_MATRIX", matrix)) if value}
        return subprocess.run([sys.executable, "-I", str(ROOT / "scripts/sdk_release_matrix.py"), "materialize-pin"],
                              cwd=self.repo, env=env, capture_output=True, text=True)

    def copied(self) -> set[str]:
        return {path.relative_to(self.pin).as_posix() for path in self.pin.rglob("*.json")}

    def test_a_job_copies_only_the_pins_of_the_platforms_it_checks(self) -> None:
        import fetch_view_audio_archive as fetch
        darwin = {fetch.INDEX_PATH, self.export, fetch.DESCRIPTOR_PATH}
        self.assertEqual(self.materialize("darwin-arm64").returncode, 0)
        self.assertEqual(self.copied(), darwin)
        done = self.materialize("windows-arm64")
        self.assertEqual(done.returncode, 0, done.stderr)
        own = {self.index, fetch.descriptor_path("windows-arm64"), self.index.replace("index", "windows-arm64/record")}
        self.assertEqual(self.copied(), darwin | own)
        self.assertEqual(self.materialize(matrix=matrix_of(*PLATFORMS)).returncode, 0)
        self.assertLessEqual({fetch.descriptor_path(name) for name in PLATFORMS}, self.copied())

    def test_a_missing_record_or_pin_refuses_the_release(self) -> None:
        import fetch_view_audio_archive as fetch
        name = fetch.descriptor_path("linux-x64")
        del self.files[name]
        self.assertNotEqual(self.materialize("linux-x64").returncode, 0)
        for listed in ({}, {"linux-x64": "provenance/framework/platforms/linux-arm64/record.json"}):
            self.files |= {name: "pin", self.index: json.dumps({"platforms": listed})}
            with self.subTest(listed=listed):
                self.assertIn("no linux-x64 closure record", self.materialize("linux-x64").stderr)

    def test_each_desktop_leg_fetches_its_own_archive_and_the_others_the_mac_one(self) -> None:
        wanted = {**{name: name for name in PLATFORMS}, "darwin-arm64": "darwin-arm64", "darwin-x64": "darwin-arm64",
                  "android-arm64": "darwin-arm64"}
        for platform, archive in wanted.items():
            done = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/sdk_release_matrix.py"), "view-audio-platform"],
                                  env={**os.environ, "RELEASE_PLATFORM": platform}, capture_output=True, text=True, check=True)
            self.assertEqual(done.stdout, f"{archive}\n")

    def test_the_archive_path_comes_from_this_jobs_receipt(self) -> None:
        fetched = self.root / "pulp-view-audio"
        fetched.mkdir()
        archive, receipt = fetched / "pulp-view-audio.lib", self.root / "pulp-view-audio-archive.json"
        archive.write_bytes(b"x")
        receipt.write_text(json.dumps({"archive": str(archive)}))
        self.assertEqual(release.view_audio_archive(self.root), archive.as_posix())
        (self.root / "other.lib").write_bytes(b"x")
        for named in (self.root / "other.lib", fetched / "missing.lib"):
            receipt.write_text(json.dumps({"archive": str(named)}))
            with self.subTest(named=named.name), self.assertRaisesRegex(ValueError, "names no archive"):
                release.view_audio_archive(self.root)

    def test_the_linux_check_records_the_software_driver(self) -> None:
        script = (ROOT / "scripts/install_linux_sdk_deps.sh").read_text()
        self.assertIn(f"printf '{json.dumps(release.LINUX_RENDERING)}\\n'", script)
        self.assertIn("lvp_icd*.json", script)


class PinnedCompiler(unittest.TestCase):
    """select_gcc13.sh on fake commands: only the files the reviewed list names are installed."""

    LOCK = ROOT / "scripts/linux_x64_gcc13.sha256"

    def test_the_list_names_every_package_by_a_permanent_address(self) -> None:
        rows = self.LOCK.read_text().splitlines()
        self.assertEqual(len(rows), len(set(rows)))
        for row in rows:
            self.assertRegex(row, r"\A[0-9a-f]{64}  https://launchpadlibrarian\.net/[0-9]+/[a-z0-9+.~_-]+_(amd64|all)\.deb\Z")
        names = {row.rsplit("/", 1)[1].split("_")[0] for row in rows}
        self.assertLessEqual({"gcc-13", "g++-13", "libstdc++-13-dev", "libgcc-13-dev", "libstdc++6", "libgcc-s1"}, names)

    def install(self, served: dict[str, bytes], rows: str) -> tuple[subprocess.CompletedProcess, str]:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bin").mkdir()
            (root / "served").mkdir()
            for name, data in served.items():
                (root / "served" / name).write_bytes(data)
            (root / "linux_x64_gcc13.sha256").write_text(rows)
            (root / "os-release").write_text('ID=ubuntu\nVERSION_ID="22.04"\n')
            (root / "release_download.py").write_bytes((ROOT / "scripts/release_download.py").read_bytes())
            script = (ROOT / "scripts/select_gcc13.sh").read_text()
            self.assertEqual(script.count(". /etc/os-release"), 1)
            (root / "select.sh").write_text(script.replace(". /etc/os-release", f'. "{root}/os-release"'))
            for name, body in (
                    ("sudo", 'exec "$@"'), ("apt-get", ":"), ("update-alternatives", ":"), ("dpkg-query", ":"),
                    ("dpkg", f'for file in "$@"; do echo "${{file##*/}}" >> "{root}/installed"; done'),
                    # The helper ends its curl call with `--output FILE --url ADDRESS`.
                    ("curl", f'echo 200; address="${{@: -1}}"; cp "{root}/served/${{address##*/}}" "${{@: -3:1}}"'),
                    ("cc", "echo 13.4.0"), ("c++", "echo 13.4.0"),
                    ("sha256sum", "exec shasum -a 256 --check --status")):
                (root / "bin" / name).write_text(f"#!/bin/bash\n{body}\n")
                (root / "bin" / name).chmod(0o755)
            done = subprocess.run(["bash", str(root / "select.sh")], capture_output=True, text=True,
                                  env={**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}"})
            log = root / "installed"
            return done, log.read_text() if log.exists() else ""

    def test_a_file_with_another_hash_stops_before_anything_is_installed(self) -> None:
        good = {"a_1_amd64.deb": b"one", "b_1_amd64.deb": b"two"}
        rows = "".join(f"{hashlib.sha256(data).hexdigest()}  https://launchpadlibrarian.net/1/{name}\n"
                       for name, data in good.items())
        done, installed = self.install(good, rows)
        self.assertEqual((done.returncode, installed), (0, "--install\na_1_amd64.deb\nb_1_amd64.deb\n"), done.stderr)
        done, installed = self.install({**good, "b_1_amd64.deb": b"changed"}, rows)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(installed, "")
        done, installed = self.install(good, "")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(installed, "")


class Workflows(unittest.TestCase):
    def test_each_leg_runs_on_its_reviewed_runner(self) -> None:
        for workflow in (FINALIZER, PRODUCER):
            line = next(line for line in workflow.read_text().splitlines()
                        if "runs-on:" in line and "matrix.platform == 'linux-x64'" in line)
            for platform, row in release.DESKTOP_RELEASE_LEGS.items():
                if workflow == FINALIZER and platform == "linux-x64":
                    # This one is checked in containers, on a runner that gets no foreign package.
                    row = {"runner": "ubuntu-24.04"}
                with self.subTest(workflow=workflow.name, platform=platform):
                    if workflow == PRODUCER and platform == "windows-arm64":
                        self.assertIn(f"""|| '["{row['runner']}"]')""", line)
                    else:
                        self.assertIn(f"""matrix.platform == '{platform}' && '["{row['runner']}"]'""", line)

    def test_the_validator_names_each_leg_the_way_a_required_job_does(self) -> None:
        job = FINALIZER.read_text().split("\n  validate-sdk-artifacts:\n", 1)[1].split("\n    steps:\n", 1)[0]
        name, = re.findall(r"(?m)^    name: (.+)$", job)
        self.assertIn("      matrix: ${{ fromJSON(needs.release-platforms.outputs.matrix) }}\n", job)
        # GitHub fills `matrix.platform` from the row `legs` accepts.
        names = [name.replace("${{ matrix.platform }}", platform) for platform, _ in release.legs(matrix_of(*PLATFORMS))]
        self.assertEqual(names, [f"validate-sdk-artifacts ({platform})" for platform in ("darwin-arm64", *PLATFORMS)])

    def test_the_producer_is_the_one_the_release_expects(self) -> None:
        text = PRODUCER.read_text()
        self.assertEqual(str(PRODUCER.relative_to(ROOT)), release.DESKTOP_WORKFLOW)
        self.assertTrue(text.startswith(f"name: {release.DESKTOP_WORKFLOW_NAME}\n"))
        self.assertIn("    tags: ['v[0-9]*', 'dry-run/**']\n", text)
        self.assertIn(f"    name: {release.desktop_job('${{ matrix.platform }}')}\n", text)
        self.assertIn("          name: vellum-gpu-${{ matrix.platform }}-evidence-attempt-${{ github.run_attempt }}\n",
                      text)
        self.assertIn(f"options: [{', '.join(PRODUCED)}]", text)
        self.assertNotIn("continue-on-error", text)
        self.assertNotIn("secrets.", text)
        self.assertIn("permissions:\n  actions: read\n  contents: read\n", text)
        self.assertNotIn("inputs.ref", text)

    def step(self, name: str) -> str:
        return PRODUCER.read_text().split(f"      - name: {name}\n", 1)[1].split("\n      - name: ", 1)[0]

    def test_windows_runtime_uses_the_native_toolchain_and_retained_directory(self) -> None:
        name = "Build and check the Windows GPU runtime"
        step = self.step(name)
        self.assertTrue(step.startswith("        if: startsWith(matrix.platform, 'windows-')\n"))
        self.assertIn('desktop_sdk_producer.py windows-runtime --platform "$SDK_PLATFORM"', step)
        self.assertIn('--directory "$RUNNER_TEMP/sdk" --renderer "$VELLUM_SKIA_ARCHIVE"', step)
        text = PRODUCER.read_text()
        self.assertLess(text.index("export-msvc"), text.index(name))
        self.assertLess(text.index(name), text.index("Retain the SDK and its release evidence"))
        self.assertIn("path: ${{ runner.temp }}/sdk/*", self.step("Retain the SDK and its release evidence"))

    def test_windows_runtime_runs_twice_and_rejects_different_archives(self) -> None:
        import build_release_companions as companions
        for target in ("windows-x64", "windows-arm64"):
            for version, different in (("0.2.17", False), ("0.2.18", False), ("0.2.18", True)):
                with self.subTest(target=target, version=version, different=different), \
                        tempfile.TemporaryDirectory() as directory, \
                        mock.patch.object(companions, "vellum_version", return_value=version), \
                        mock.patch.object(producer.host, "machine", return_value=producer.MACHINES[target]):
                    output = Path(directory)
                    calls = []

                    def run(command, *, check):
                        self.assertTrue(check)
                        calls.append(command)
                        if "--output-dir" in command:
                            path = Path(command[command.index("--output-dir") + 1])
                            name = f"vellum-gpu-runtime-{version}-{target}.tar.gz"
                            (path / name).write_bytes(b"other" if different and len(calls) == 2 else b"same")

                    with mock.patch.object(companions.subprocess, "run", side_effect=run):
                        if different:
                            with self.assertRaisesRegex(ValueError, "repeated builds differ"):
                                producer.windows_runtime(target, output, Path("renderer"), SOURCE)
                            self.assertEqual(len(calls), 2)
                            continue
                        producer.windows_runtime(target, output, Path("renderer"), SOURCE)
                    if version == "0.2.17":
                        self.assertEqual(calls, [])
                        continue
                    self.assertEqual([Path(cmd[1]).name for cmd in calls], [
                        "build_gpu_runtime_artifact.py", "build_gpu_runtime_artifact.py",
                        "verify_gpu_runtime_artifact.py", "scan_sdk_builder_paths.py"])
                    for cmd in calls[:2]:
                        self.assertEqual(cmd[cmd.index("--source-commit") + 1], SOURCE)
                        self.assertEqual(cmd[cmd.index("--target") + 1], target)
                    self.assertIn("--consumer", calls[2])
                    self.assertIn("--require-adapter", calls[2])
                    self.assertTrue((output / "vellum-gpu-runtime.sha256").is_file())

    def test_a_manual_run_builds_a_commit_on_main(self) -> None:
        manual = "        if: github.event_name == 'workflow_dispatch'"
        ancestry = self.step("Require a manual run's commit to be on main")
        self.assertTrue(ancestry.startswith(f"{manual}\n"))
        self.assertIn("git fetch --no-tags origin main", ancestry)
        self.assertIn('git merge-base --is-ancestor "$GITHUB_SHA" FETCH_HEAD', ancestry)

    def test_every_run_checks_the_installed_sdk_before_it_is_kept(self) -> None:
        build = PRODUCER.read_text().split("\n  build:\n", 1)[1]
        # The job itself runs on a tag push as well as by hand.
        self.assertEqual(re.findall(r"(?m)^    if: (.+)$", build), ["needs.select.outputs.platforms != '[]'"])
        self.assertNotIn("github.event_name", build)
        for system, script in (("Linux", "install_linux_sdk_deps.sh"), ("Windows", "export-msvc")):
            step = self.step(f"Prepare the {system} check of the installed SDK")
            self.assertTrue(step.startswith(f"        if: startsWith(matrix.platform, '{system.lower()}-')\n"), step)
            self.assertIn(script, step)
        check = self.step("Install and check the SDK")
        self.assertIn("validate-installed", check)
        self.assertNotRegex(check, r"(?m)^        (if|continue-on-error):")
        names = re.findall(r"(?m)^      - name: (.+)$", build)
        self.assertLess(names.index("Install and check the SDK"), names.index("Retain the SDK and its release evidence"))

    def test_each_leg_verifies_its_renderer_and_fetches_its_own_view_audio_archive(self) -> None:
        self.assertIn('verify_sdk_renderer_platform.sh gpu-runtime/renderer-lock.json "$SDK_PLATFORM"',
                      self.step("Verify the renderer's build attestation"))
        fetch = self.step("Fetch and verify the pinned Pulp view-audio archive")
        self.assertIn("python3 -I tools/mirror/fetch_view_audio_archive.py", fetch)
        self.assertIn('--platform "$SDK_PLATFORM" ', fetch)
        self.assertNotIn("--check", fetch)

    def test_linux_runtime_is_built_after_driver_setup_and_kept_with_the_sdk(self) -> None:
        steps = yaml.safe_load(PRODUCER.read_text())["jobs"]["build"]["steps"]
        names = [step["name"] for step in steps]
        title = "Build and check the Linux GPU runtime"
        self.assertEqual(names.count(title), 1)
        index = names.index(title)
        self.assertLess(names.index("Prepare the Linux check of the installed SDK"), index)
        upload = names.index("Retain the SDK and its release evidence")
        self.assertLess(index, upload)
        self.assertEqual(steps[upload]["with"]["path"], "${{ runner.temp }}/sdk/*")
        step = steps[index]
        self.assertEqual(step["if"], "startsWith(matrix.platform, 'linux-')")
        self.assertEqual(step["shell"], "bash")
        self.assertEqual(step["env"], {"CCACHE_DISABLE": "1"})
        self.assertNotIn("continue-on-error", step)

    def test_linux_runtime_step_uses_the_pinned_renderer_and_checks_both_builds(self) -> None:
        import build_release_companions as companions

        step = step_script(PRODUCER, "Build and check the Linux GPU runtime")
        for target in ("linux-x64", "linux-arm64"):
            with self.subTest(target=target), tempfile.TemporaryDirectory(prefix="sdk job ") as tmp:
                root = Path(tmp).resolve()
                renderer = root / "locked renderer.tar.gz"
                output = root / "sdk"
                env = dict(os.environ, RUNNER_TEMP=str(root), VELLUM_SKIA_ARCHIVE=str(renderer),
                           SDK_PLATFORM=target, GITHUB_SHA=SOURCE)
                # Exercise the workflow's actual argument expansion, including spaces in paths.
                shell = r"""python3() { printf '%s\0' "$@"; }""" + "\n" + step
                args = subprocess.run(["bash", "-c", shell], env=env, capture_output=True,
                                      check=True).stdout.decode().split("\0")[:-1]
                self.assertEqual(args[:2], ["-I", "scripts/build_release_companions.py"])
                commands = []

                def run(command, *, check):
                    self.assertTrue(check)
                    commands.append(command)
                    if "--output-dir" in command:
                        directory = Path(command[command.index("--output-dir") + 1])
                        (directory / name).write_bytes(b"runtime")

                with mock.patch.object(companions.subprocess, "run", side_effect=run):
                    for version in ("0.2.16", "0.2.18"):
                        name = f"vellum-gpu-runtime-{version}-{target}.tar.gz"
                        with mock.patch.object(companions, "vellum_version", return_value=version):
                            companions.main(args[2:])
                        if version == "0.2.16":
                            self.assertEqual(commands, [])
                            self.assertFalse(output.exists())
                self.assertEqual([Path(cmd[1]).name for cmd in commands], [
                    "build_gpu_runtime_artifact.py", "build_gpu_runtime_artifact.py",
                    "verify_gpu_runtime_artifact.py", "scan_sdk_builder_paths.py"])
                for cmd in commands[:2]:
                    self.assertEqual(cmd[cmd.index("--target") + 1], target)
                    self.assertEqual(cmd[cmd.index("--source-commit") + 1], SOURCE)
                for cmd in commands[:3]:
                    self.assertEqual(cmd[cmd.index("--renderer-archive") + 1], str(renderer))
                verify = commands[2]
                self.assertIn("--consumer", verify)
                self.assertIn("--require-adapter", verify)
                self.assertEqual(verify[verify.index("--archive") + 1], str(output / name))
                self.assertEqual(verify[verify.index("--output") + 1],
                                 str(output / "gpu-runtime-verification.json"))
                self.assertEqual((output / "vellum-gpu-runtime.sha256").read_text(),
                                 release.checksum_line(output / name))
                self.assertIn(str(output / name), commands[3])

    def test_linux_runtime_step_rejects_different_archives_and_failed_verification(self) -> None:
        import build_release_companions as companions

        for fault, error in (("repeat", ValueError), ("verify", subprocess.CalledProcessError)):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp).resolve()
                archive = "vellum-gpu-runtime-0.2.18-linux-x64.tar.gz"

                def run(command, *, check):
                    self.assertTrue(check)
                    if Path(command[1]).name == "verify_gpu_runtime_artifact.py":
                        self.assertEqual(fault, "verify")
                        raise subprocess.CalledProcessError(1, command)
                    directory = Path(command[command.index("--output-dir") + 1])
                    changed = fault == "repeat" and directory != output
                    (directory / archive).write_bytes(b"different" if changed else b"runtime")

                with mock.patch.object(companions, "vellum_version", return_value="0.2.18"), \
                        mock.patch.object(companions.subprocess, "run", side_effect=run), \
                        self.assertRaises(error) as caught:
                    companions.main(["--if-available", "--output-dir", str(output), "--target", "linux-x64",
                                     "--source-commit", SOURCE, "--renderer-archive", "renderer"])
                if fault == "repeat":
                    self.assertIn("repeated builds differ", str(caught.exception))
                self.assertFalse((output / "vellum-gpu-runtime.sha256").exists())

    def test_linux_runs_natively_without_browser_setup_and_retains_validation(self) -> None:
        workflow = FINALIZER.read_text()
        job = workflow.split("\n  validate-sdk-artifacts:\n", 1)[1].split("\n  validate-universal-sdk:\n", 1)[0]
        for platform, runner in (("linux-x64", "ubuntu-24.04"), ("linux-arm64", "ubuntu-24.04-arm")):
            with self.subTest(platform=platform):
                self.assertIn(f"""matrix.platform == '{platform}' && '["{runner}"]'""", job)
                self.assertTrue(release.DESKTOP_RELEASE_LEGS[platform]["enabled"])
                self.assertTrue(producer.DESKTOP_RELEASE_LEGS[platform]["enabled"])
        for name in ("Install the pinned Chrome browser", "Export the pinned Chrome browser path"):
            step = job.split(f"      - name: {name}\n", 1)[1].split("\n      - name: ", 1)[0]
            self.assertIn("!startsWith(matrix.platform, 'linux-')", step)
        setup = job.split("      - name: Prepare the Linux SDK check\n", 1)[1].split("\n      - name: ", 1)[0]
        self.assertIn('install_linux_sdk_deps.sh "$RELEASE_PLATFORM" --validate', setup)
        self.assertLess(job.index("Bind the artifact run to an owner-signed tag"),
                        job.index("Download the exact source-run GPU artifact"))
        retained = job.split("      - name: Retain trusted SDK validation\n", 1)[1]
        for name in ("trusted-source-artifact.json", "trusted-sdk-verification.json",
                     "trusted-sdk-installed-validation.json", "trusted-installed-rendering.json",
                     "validation-release-trust.json"):
            self.assertIn(name, retained)

    def test_the_validator_checks_each_linux_generation_its_own_way(self) -> None:
        # From the journey: which check runs for the image that the release source names.
        script = step_script(FINALIZER, "Rebuild trusted controls and run the complete installed journey")
        choice = script[script.index("built_on=\n"):script.index("\nfi\n", script.index('if [ "$built_on" = ')) + 4]
        for platform, image, expected in (("linux-x64", "ubuntu-22.04", "bash scripts/check_linux_x64_sdk.sh"),
                                          ("linux-x64", "ubuntu-24.04", "python3 /sterile/validate.py"),
                                          ("linux-arm64", "ubuntu-22.04", "python3 /sterile/validate.py")):
            with self.subTest(platform=platform, image=image), tempfile.TemporaryDirectory() as temp:
                fakes = ('python3() { case "$*" in *desktop-runner*) echo "$IMAGE" ;; *) echo "python3 $*" >&2 ;; esac; }\n'
                         'bash() { echo "bash $*" >&2; }\n')
                done = subprocess.run(["bash", "-euo", "pipefail", "-c", fakes + choice], capture_output=True, text=True,
                                      env={**os.environ, "RELEASE_PLATFORM": platform, "IMAGE": image, "RUNNER_TEMP": temp,
                                           "SOURCE_COMMIT": SOURCE, "RELEASE_ARCHIVE": "a.tar.gz", "input": "/gpu",
                                           "GITHUB_WORKSPACE": "/work", "view_audio": "/va.a",
                                           "validator": "/sterile/validate.py"})
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(len(done.stderr.splitlines()), 1, done.stderr)
                self.assertTrue(done.stderr.startswith(expected), done.stderr)

    def test_only_an_android_sdk_is_checked_with_the_ndk(self) -> None:
        from sdk_installed_consumer import ANDROID_NDK_VERSION

        script = step_script(FINALIZER, "Rebuild trusted controls and run the complete installed journey")
        choice = script[script.index("ndk=\n"):script.index("\nfi\n", script.index('if [ "$built_on" = ')) + 4]
        ndk = f"/sdk root/ndk/{ANDROID_NDK_VERSION}"
        for platform, installed, passed in ((release.ANDROID_PLATFORMS[0], ndk, True), (release.ANDROID_PLATFORMS[1], ndk, True),
                                            (release.ANDROID_PLATFORMS[0], "", None), ("darwin-arm64", "", False),
                                            ("ios-device-arm64", "", False), ("linux-arm64", "", False)):
            with self.subTest(platform=platform, installed=installed), tempfile.TemporaryDirectory() as temp:
                done = subprocess.run(["bash", "-euo", "pipefail", "-c", 'python3() { printf "[%s]\\n" "$@" >&2; }\n' + choice],
                                      capture_output=True, text=True,
                                      env={**os.environ, "RELEASE_PLATFORM": platform, "VELLUM_RELEASE_NDK": installed,
                                           "RUNNER_TEMP": temp, "RELEASE_ARCHIVE": "a.tar.gz", "input": "/gpu",
                                           "GITHUB_WORKSPACE": "/work", "view_audio": "/va.a", "validator": "/validate.py"})
                self.assertEqual(done.returncode == 0, passed is not None, done.stderr)
                if passed is None:
                    self.assertIn("no NDK was installed", done.stderr)
                else:
                    options = f"[--android-ndk]\n[{ndk}]\n[--android-abi]\n[{platform.removeprefix('android-')}]\n"
                    self.assertEqual(options in done.stderr, passed)
                    self.assertEqual("--android-" in done.stderr, passed)
        # The job installs the version that the check accepts.
        job = FINALIZER.read_text().split("\n  validate-sdk-artifacts:\n", 1)[1]
        install = job.split("      - name: Install the pinned NDK that checks an Android SDK\n", 1)[1].split("\n      - name: ", 1)[0]
        self.assertIn("        if: startsWith(matrix.platform, 'android-')\n", install)
        self.assertIn(f"          ANDROID_NDK_VERSION: {ANDROID_NDK_VERSION}\n", install)
        self.assertIn("printf 'VELLUM_RELEASE_NDK=%s\\n' \"$ndk\" >> \"$GITHUB_ENV\"", install)

    def test_no_foreign_compiler_reaches_the_release_runner(self) -> None:
        # The validator's setup leaves out GCC 13, and the containers get no network, root or credential.
        setup = (ROOT / "scripts/install_linux_sdk_deps.sh").read_text()
        guard = next(line for line in setup.splitlines() if "VERSION_ID" in line)
        self.assertIn('"${2:-}" != --validate', guard)
        self.assertNotIn("select_gcc13", FINALIZER.read_text())
        check = (ROOT / "scripts/check_linux_x64_sdk.sh").read_text()
        run = check[check.index("contained=("):check.index(")\n", check.index("--volume \"$scripts/check"))]
        for option in ("--network none", "--cap-drop ALL", "--security-opt no-new-privileges", "--read-only",
                       '--user "$(id -u):$(id -g)"'):
            self.assertIn(option, run)
        self.assertNotRegex(check, r"docker\.sock|--privileged|GH_TOKEN|GITHUB_TOKEN")
        self.assertEqual(re.findall(r'--volume "\$[1-9]:\$[1-9]"', check), [])
        image = (ROOT / "scripts/linux_x64_sdk_check.Dockerfile").read_text()
        before_setup = image.split("bash /setup/install_linux_sdk_deps.sh")[0]
        self.assertRegex(before_setup, r"(?m)^COPY .*release_download.py /setup/$")
        self.assertIn("ln -s /usr/bin/python3.11 /usr/local/bin/python3", before_setup)
        self.assertRegex(image, r"(?m)^FROM ubuntu:22\.04@sha256:[0-9a-f]{64} AS untouched$")

    def test_the_container_check_covers_the_producer_too(self) -> None:
        step = self.step("Check the SDK on an untouched Ubuntu 22.04")
        self.assertTrue(step.startswith("        if: matrix.platform == 'linux-x64'\n"))
        self.assertIn("bash scripts/check_linux_x64_sdk.sh ", step)
        self.assertNotIn("continue-on-error", step)

    def test_every_validator_step_names_bash(self) -> None:
        # A Windows runner's default shell is PowerShell.
        job = FINALIZER.read_text().split("\n  validate-sdk-artifacts:\n", 1)[1].split("\n  validate-universal-sdk:\n", 1)[0]
        for step in job.split("\n      - name: ")[1:]:
            if re.search(r"(?m)^        run:", step) and "Export the pinned Chrome" not in step:
                with self.subTest(step=step.splitlines()[0]):
                    self.assertIn("\n        shell: bash\n", step)

    def test_the_validator_unpacks_the_sterile_bundle_below_a_windows_path(self) -> None:
        script = step_script(FINALIZER, "Rebuild trusted controls and run the complete installed journey")
        start = script.index('mkdir "$RUNNER_TEMP/trusted-sterile"\n')
        unpack = script[start:script.index("view_audio=", start)]
        with tempfile.TemporaryDirectory() as directory:
            temp, commands = Path(directory) / r"D:\a\_temp", Path(directory) / "bin"
            temp.mkdir()
            commands.mkdir()
            with tarfile.open(temp / "trusted-sterile-acceptance.tar.gz", "w:gz") as bundle:
                bundle.addfile(tarfile.TarInfo("vellum-sterile-acceptance/validate.py"), io.BytesIO())
            # GNU tar reads a drive letter as a host name and a backslash as an escape.
            fake = commands / "tar"
            fake.write_text("#!/bin/sh\ncase \"$*\" in *:*|*\\\\*) echo \"tar: $*: Cannot open\" >&2; exit 2;; esac\n"
                            "PATH=${PATH#*:} exec tar \"$@\"\n")
            fake.chmod(0o755)
            done = subprocess.run(["bash", "-euo", "pipefail", "-c", unpack], capture_output=True, text=True,
                                  env={**os.environ, "RUNNER_TEMP": str(temp), "PATH": f"{commands}:{os.environ['PATH']}"})
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue((temp / "trusted-sterile/vellum-sterile-acceptance/validate.py").is_file())

    def test_the_finalizer_verifies_every_desktop_renderer_signature(self) -> None:
        script = step_script(FINALIZER, "Require renderer release eligibility at the release source")
        case = next(line for line in script.splitlines() if "android-x86_64" in line and line.rstrip().endswith(")"))
        self.assertLessEqual(set(PLATFORMS), set(case.strip().rstrip(")").split("|")))
        # Run the loop against a source whose evidence differs from this checkout's.
        loop = script[script.index('legs="$(python3 -I scripts/sdk_release_matrix.py legs)"'):]
        loop = loop[:loop.index('done <<< "$legs"\n') + len('done <<< "$legs"\n')]
        fakes = ('git() { [ "$1 $2" = "show $SOURCE_COMMIT:provenance/renderer-platform-evidence.json" ] || return 1; '
                 'echo "tagged evidence"; }\n'
                 'python3() { case "$*" in *renderer_platform_evidence.py*) '
                 'while [ "$1" != --evidence ]; do shift; done; cat "$2" >> "$RUNNER_TEMP/seen" ;; '
                 '*) command python3 "$@" ;; esac; }\n')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "renderer-lock.json").write_text((ROOT / "gpu-runtime/renderer-lock.json").read_text())
            done = subprocess.run(["bash", "-euo", "pipefail", "-c", fakes + loop], cwd=ROOT, capture_output=True,
                                  text=True, env={**os.environ, "lock_root": directory, "RUNNER_TEMP": directory,
                                                  "SOURCE_COMMIT": SOURCE, "RELEASE_MATRIX": matrix_of(*PRODUCED)})
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual((root / "seen").read_text(), "tagged evidence\n" * len(PRODUCED))
        source = step_script(FINALIZER, "Bind the exact successful build run and signed tag")
        self.assertIn("desktop_sdk_producer.py verify-selected-run\n", source)
        download = step_script(FINALIZER, "Download the exact source-run GPU artifact")
        self.assertLess(download.index("verify-selected-run"), download.index("download-source"))
        for platform in (*PRODUCED, "darwin-arm64"):
            with self.subTest(platform=platform):
                done = subprocess.run(["bash", "-c", 'python3() { echo "$3"; }\n' + download], capture_output=True,
                                      text=True, env={**os.environ, "RELEASE_PLATFORM": platform})
                self.assertEqual(done.stdout.split(), ["verify-selected-run"] * (platform in PRODUCED) + ["download-source"])

    def test_the_finalizer_binds_every_renderer_leg_but_the_browsers(self) -> None:
        # The browser SDK's receipt names its renderer, and verify-sdk checks that against the tagged lock.
        fake = ('python3() { case "$*" in *verify-renderer-binding*) while [ "$1" != --platform ]; do shift; done; '
                'echo "$2" ;; *) command python3 "$@" ;; esac; }\n')
        done = subprocess.run(["bash", "-euo", "pipefail", "-c",
                               fake + step_script(FINALIZER, "Bind each renderer leg to its source job")], cwd=ROOT,
                              capture_output=True, text=True, env={
                                  **os.environ, "RUNNER_TEMP": "/x", "SOURCE_COMMIT": SOURCE, "LEGACY_ONLY": "false",
                                  "RELEASE_MATRIX": matrix_of(*PRODUCED)})
        self.assertEqual((done.returncode, done.stdout.split()), (0, ["darwin-arm64", *PLATFORMS]), done.stderr)

    def test_enabled_desktop_validation_prepares_dependencies_before_installed_validation(self) -> None:
        steps = yaml.safe_load(FINALIZER.read_text())["jobs"]["validate-sdk-artifacts"]["steps"]
        names = [step.get("name") for step in steps]
        journey = names.index("Rebuild trusted controls and run the complete installed journey")
        linux, windows = (f"startsWith(matrix.platform, '{system}-')" for system in ("linux", "windows"))
        for name, condition, command in (
                ("Prepare the Linux SDK check", linux, 'install_linux_sdk_deps.sh "$RELEASE_PLATFORM" --validate'),
                ("Prepare the Windows SDK check", windows, 'export-msvc --platform "$RELEASE_PLATFORM"'),
                ("Check the machine type of a desktop SDK", f"{linux} || {windows}", "producer.py check-architecture")):
            with self.subTest(name):
                step = steps[names.index(name, 0, journey)]
                self.assertEqual((step.get("if"), step.get("continue-on-error")), (condition, None))
                self.assertIn(command, step["run"])
        self.assertEqual(steps[journey]["if"], "matrix.platform != 'web-wasm32'")
        self.assertRegex(steps[journey]["run"], r"linux-\*\|windows-\*\) python3 -I scripts/desktop_sdk_producer.py "
                         r'check-machine --platform "\$RELEASE_PLATFORM" ;;[\s\S]*validate_installed_sdk')


if __name__ == "__main__":
    unittest.main()
