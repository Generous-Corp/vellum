#!/usr/bin/env python3
"""scripts/timing_tests.py, and the two gpu-macos.yml steps that use it.

The step tests run the workflow's own step text, extracted by
scripts/extract_workflow_step.py, against a real merge commit, with a stand-in
`ctest` on PATH. The control is a planted flaky test: the stress step must fail
when a changed timing test fails one run in a hundred.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "timing_tests.py"
STRESS = ROOT / "scripts" / "stress_test.py"
EXTRACT = ROOT / "scripts" / "extract_workflow_step.py"
WORKFLOW = ROOT / ".github" / "workflows" / "gpu-macos.yml"
CHECK_STEP = "Check changed tests that read a clock"
STRESS_STEP = "Stress the changed timing tests"

TIMED = "tools/framework-tests/frame_pace_test.mm"
TIMED_NAME = "vellum.framework.frame-pace"
CLOCKED = "tools/framework-tests/clocked_test.mm"
CLOCKED_NAME = "vellum.framework.clocked"
CHEAP = "tools/framework-tests/cheap_clock_test.cpp"
OTHER = "tools/framework-tests/idle_rate_test.mm"
OTHER_NAME = "vellum.framework.idle-rate"


def manifest(timing: list[str] | None = None, gpu: list[str] | None = None) -> str:
    document = {"schema": "vellum.ctest-classes.v1",
                "classes": {"pr-fast": ["vellum.framework.cheap-clock"],
                            "gpu": gpu if gpu is not None else [TIMED_NAME, "vellum.framework.clocked"],
                            "slow": []}}
    if timing is not None:
        document["timing"] = timing
    return json.dumps(document)


CLOCK_SOURCE = "auto t = std::chrono::steady_clock::now();\n"
EXEMPT_SOURCE = "// timing-stress-exempt: only a deadline\n" + CLOCK_SOURCE

# Stands in for ctest. `-N -R` lists FAKE_TESTS; a run fails on the runs
# FAKE_FAIL names (1-based, counted in FAKE_STATE), the planted flake.
FAKE_CTEST = textwrap.dedent("""\
    import os, re, sys
    from pathlib import Path
    args = sys.argv[1:]
    pattern = args[args.index("-R") + 1] if "-R" in args else ""
    tests = [t for t in os.environ.get("FAKE_TESTS", "").split(",") if t and re.search(pattern, t)]
    if "-N" in args:
        print(f"Total Tests: {len(tests)}")
        sys.exit(0)
    with open(os.environ["FAKE_STATE"] + ".runs", "a") as runs:
        runs.write(",".join(tests) + "\\n")
    state = Path(os.environ["FAKE_STATE"])
    run = int(state.read_text()) + 1 if state.exists() else 1
    state.write_text(str(run))
    import time
    time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
    if str(run) in os.environ.get("FAKE_FAIL", "").split(","):
        print("/w/tools/framework-tests/frame_pace_test.mm:40: CHECK(gap >= refresh) failed")
        sys.exit(8)
    print("100% tests passed")
""")


class Repo:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir()
        self.git("init", "-q", "-b", "main")
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "t"),
                           ("commit.gpgsign", "false")):
            self.git("config", key, value)

    def git(self, *arguments: str) -> str:
        return subprocess.run(["git", "-C", str(self.root), *arguments], check=True,
                              text=True, capture_output=True).stdout.strip()

    def write(self, files: dict[str, str | None]) -> None:
        for path, content in files.items():
            target = self.root / path
            if content is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)

    def commit(self, files: dict[str, str | None], message: str = "c") -> None:
        self.write(files)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def merge(self, files: dict[str, str | None]) -> str:
        """A pull request with these changes, merged as GitHub's merge ref is."""
        self.git("checkout", "-q", "-b", "topic")
        self.commit(files, "topic")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "topic")
        return self.git("rev-parse", "HEAD")


class TimingTestsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def run_cli(self, command: str, paths: list[str], head: str, base: str | None = None,
                files: dict[str, str] | None = None, *extra: str):
        for path, content in (files or {}).items():
            target = self.dir / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        (self.dir / "head.json").write_text(head)
        (self.dir / "paths").write_bytes(b"\0".join(p.encode() for p in paths))
        argv = [sys.executable, "-I", str(SCRIPT), command, "--manifest", str(self.dir / "head.json"),
                "--files0-from", str(self.dir / "paths"), "--root", str(self.dir), *extra]
        if base is not None:
            (self.dir / "base.json").write_text(base)
            argv += ["--base-manifest", str(self.dir / "base.json")]
        return subprocess.run(argv, text=True, capture_output=True, timeout=60, check=False)

    def test_check_refuses_a_gpu_test_that_reads_a_clock_unmarked(self) -> None:
        # The planted fixture: the lint's control.
        result = self.run_cli("check", [CLOCKED], manifest([TIMED_NAME]), files={CLOCKED: CLOCK_SOURCE})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("clocked_test.mm (vellum.framework.clocked) reads a clock", result.stderr)

    def test_check_refuses_a_new_unclassed_test_that_reads_a_clock(self) -> None:
        path = "tools/framework-tests/brand_new_test.mm"
        result = self.run_cli("check", [path], manifest([]), files={path: CLOCK_SOURCE})
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_check_accepts_a_listed_exempt_cheap_or_clockless_test(self) -> None:
        cases = (
            ([TIMED], manifest([TIMED_NAME]), {TIMED: CLOCK_SOURCE}),
            ([CLOCKED], manifest([]), {CLOCKED: EXEMPT_SOURCE}),
            ([CHEAP], manifest([]), {CHEAP: CLOCK_SOURCE}),
            ([CLOCKED], manifest([]), {CLOCKED: "int x;\n"}),
            # Deleted by the change: nothing to read.
            ([CLOCKED], manifest([]), {}),
            # Not a test source.
            (["tools/framework-tests/framework_test.hpp"], manifest([]),
             {"tools/framework-tests/framework_test.hpp": CLOCK_SOURCE}),
        )
        for paths, head, files in cases:
            with self.subTest(paths=paths, files=list(files)):
                shutil.rmtree(self.dir / "tools", ignore_errors=True)
                result = self.run_cli("check", paths, head, files=files)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_an_exempt_marker_needs_a_reason(self) -> None:
        for marker in ("// timing-stress-exempt:\n", "// timing-stress-exempt: x\n",
                       "// timing-stress-exempt: a deadline\n"):
            with self.subTest(marker=marker):
                shutil.rmtree(self.dir / "tools", ignore_errors=True)
                result = self.run_cli("check", [CLOCKED], manifest([]),
                                      files={CLOCKED: marker + CLOCK_SOURCE})
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("at least three words", result.stderr)

    def test_moving_a_gpu_test_to_a_cheap_class_does_not_skip_the_check(self) -> None:
        # The head moves the clock-reading test out of gpu; the base still has it there.
        head = json.loads(manifest([], gpu=[]))
        head["classes"]["pr-fast"].append(CLOCKED_NAME)
        result = self.run_cli("check", [CLOCKED], json.dumps(head), manifest([]),
                              {CLOCKED: CLOCK_SOURCE})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(CLOCKED_NAME, result.stderr)

    def test_the_base_timing_list_still_counts(self) -> None:
        # The pull request drops its own test from the list; the base keeps it.
        result = self.run_cli("select", [TIMED], manifest([]), manifest([TIMED_NAME]))
        self.assertEqual(result.stdout.split(), [TIMED_NAME])
        result = self.run_cli("check", [TIMED], manifest([]), manifest([TIMED_NAME]),
                              {TIMED: CLOCK_SOURCE})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_select_names_only_changed_timing_tests(self) -> None:
        result = self.run_cli("select", [TIMED, CLOCKED, "docs/a.md"], manifest([TIMED_NAME]),
                              None, None, "--regex")
        self.assertEqual(result.stdout.strip(), r"^(vellum\.framework\.frame-pace)$")
        result = self.run_cli("select", [TIMED, OTHER], manifest([TIMED_NAME, OTHER_NAME]),
                              None, None, "--regex-each")
        self.assertEqual(result.stdout.splitlines(), [
            TIMED_NAME + "\t" + r"^(vellum\.framework\.frame-pace)$",
            OTHER_NAME + "\t" + r"^(vellum\.framework\.idle-rate)$"])
        result = self.run_cli("select", [CLOCKED], manifest([TIMED_NAME]), None, None, "--regex")
        self.assertEqual(result.stdout.strip(), "")

    def test_a_malformed_manifest_is_an_error(self) -> None:
        for head in ("not json", json.dumps({"schema": "other"}),
                     json.dumps({"schema": "vellum.ctest-classes.v1", "classes": {}, "timing": "x"})):
            with self.subTest(head=head):
                result = self.run_cli("select", [TIMED], head)
                self.assertEqual(result.returncode, 2, result.stdout)

    def test_the_repository_starts_green(self) -> None:
        listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "tools/framework-tests"],
                                check=True, capture_output=True).stdout
        (self.dir / "paths").write_bytes(listed)
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "check", "--manifest",
             str(ROOT / "scripts" / "ctest_classes.json"), "--files0-from", str(self.dir / "paths"),
             "--root", str(ROOT)], text=True, capture_output=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Control: the same instrument finds the clocks it is excused from.
        self.assertGreater(listed.count(b"_test."), 50)


def stress_step_limits(text: str) -> dict[str, int | None]:
    """The stress step's own numbers, read from the workflow text."""
    start = text.index(f"      - name: {STRESS_STEP}\n")
    end = text.index("\n      - name: ", start + 1)
    step = text[start:end]
    job_start = text.index("\n  gpu-macos-arm64:\n")
    job_head = text[job_start:text.index("\n    steps:\n", job_start)]

    def number(pattern: str, source: str) -> int | None:
        match = re.search(pattern, source)
        return int(match.group(1)) if match else None

    return {
        "max_tests": number(r"\n {10}max_tests=(\d+)\n", step),
        "budget": number(r'budget="\$\{TIMING_STRESS_BUDGET_SECONDS:-(\d+)\}"', step),
        "step_minutes": number(r"\n {8}timeout-minutes: (\d+)\n", step),
        "min_iterations": number(r"--min-iterations (\d+)", step),
        "job_minutes": number(r"\n {4}timeout-minutes: (\d+)\n", job_head),
    }


class StressStepLimitTests(unittest.TestCase):
    def test_the_step_timeout_covers_every_budget_it_can_spend(self) -> None:
        limits = stress_step_limits(WORKFLOW.read_text(encoding="utf-8"))
        self.assertIsNotNone(limits["max_tests"])
        self.assertIsNotNone(limits["budget"])
        self.assertIsNotNone(limits["step_minutes"])
        # A floor of runs, below the 100 attempted, so a slow test is stressed
        # as often as fits rather than failing on time alone.
        self.assertIsNotNone(limits["min_iterations"])
        self.assertTrue(1 <= limits["min_iterations"] < 100, limits["min_iterations"])
        # Every budget, plus room for burners to start and logs to write,
        # ends before the step's own timeout, so the budget message is what
        # a slow run reports.
        self.assertGreaterEqual(limits["step_minutes"] * 60,
                                limits["max_tests"] * limits["budget"] + 120)
        # The job's limit (GitHub's 360-minute default when unset) leaves
        # the rest of the proof, about 40 minutes, room beside the step.
        job = limits["job_minutes"] if limits["job_minutes"] is not None else 360
        self.assertGreaterEqual(job, limits["step_minutes"] + 90)

    def test_the_reader_sees_a_drift(self) -> None:
        # Control: the same reader flags a step whose timeout no longer
        # covers its budgets.
        text = WORKFLOW.read_text(encoding="utf-8").replace("          max_tests=4\n",
                                                            "          max_tests=9\n")
        limits = stress_step_limits(text)
        self.assertEqual(limits["max_tests"], 9)
        self.assertLess(limits["step_minutes"] * 60, limits["max_tests"] * limits["budget"] + 120)


class TimingStepTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.repo = Repo(self.dir / "repo")
        self.repo.commit({
            "scripts/timing_tests.py": SCRIPT.read_text(),
            "scripts/stress_test.py": STRESS.read_text(),
            "scripts/ctest_classes.json": manifest([TIMED_NAME]),
            TIMED: "int x;\n",
            "build-gpu/.keep": "",
        }, "base")
        self.temp = self.dir / "runner-temp"
        self.temp.mkdir()
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        fake = self.dir / "fake_ctest.py"
        fake.write_text(FAKE_CTEST)
        for name, body in (("ctest", f'exec "{sys.executable}" "{fake}" "$@"'),
                           ("sysctl", "echo 2")):
            tool = self.bin / name
            tool.write_text(f"#!/bin/sh\n{body}\n")
            tool.chmod(0o755)

    def step(self, name: str) -> Path:
        out = self.dir / (name.replace(" ", "-") + ".sh")
        subprocess.run([sys.executable, str(EXTRACT), "--workflow", str(WORKFLOW),
                        "--job", "gpu-macos-arm64", "--step", name, "--output", str(out)],
                       check=True, capture_output=True, text=True)
        return out

    def run_step(self, name: str, sha: str, fail: str = "", tests: str = TIMED_NAME,
                 extra_env: dict[str, str] | None = None):
        env = {**os.environ, **(extra_env or {}), "PATH": f"{self.bin}:{os.environ['PATH']}",
               "GITHUB_SHA": sha, "GITHUB_EVENT_NAME": (extra_env or {}).get("GITHUB_EVENT_NAME", "pull_request"),
               "RUNNER_TEMP": str(self.temp), "FAKE_TESTS": tests, "FAKE_FAIL": fail,
               "FAKE_STATE": str(self.dir / "ctest-runs")}
        return subprocess.run(["bash", str(self.step(name))], cwd=self.repo.root, env=env,
                              text=True, capture_output=True, timeout=600, check=False)

    def test_a_planted_flaky_timing_test_fails_the_stress_step(self) -> None:
        sha = self.repo.merge({TIMED: CLOCK_SOURCE + "// changed\n"})
        checked = self.run_step(CHECK_STEP, sha)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        # Fails one run in a hundred: the 63rd.
        stressed = self.run_step(STRESS_STEP, sha, fail="63")
        self.assertNotEqual(stressed.returncode, 0, stressed.stdout)
        self.assertIn("99 passed, 1 failed of 100 runs", stressed.stdout)
        self.assertIn("frame_pace_test.mm:40: CHECK(gap >= refresh) failed", stressed.stdout)

    def test_a_stable_timing_test_passes_after_a_hundred_runs(self) -> None:
        sha = self.repo.merge({TIMED: CLOCK_SOURCE + "// changed\n"})
        self.assertEqual(self.run_step(CHECK_STEP, sha).returncode, 0)
        stressed = self.run_step(STRESS_STEP, sha)
        self.assertEqual(stressed.returncode, 0, stressed.stdout + stressed.stderr)
        self.assertIn("100 passed, 0 failed of 100 runs", stressed.stdout)

    def test_a_stress_run_past_its_budget_fails_and_says_so(self) -> None:
        sha = self.repo.merge({TIMED: CLOCK_SOURCE + "// changed\n"})
        self.assertEqual(self.run_step(CHECK_STEP, sha).returncode, 0)
        stressed = self.run_step(STRESS_STEP, sha, extra_env={
            "TIMING_STRESS_BUDGET_SECONDS": "1", "FAKE_SLEEP": "0.3"})
        self.assertEqual(stressed.returncode, 1, stressed.stdout + stressed.stderr)
        self.assertIn("::error::stress budget exceeded", stressed.stdout)

    def test_a_slow_timing_test_passes_on_the_runs_that_fit_its_budget(self) -> None:
        # A test too slow for 100 runs in its budget still passes when at
        # least 10 ran and none failed, as the frame-driver test (54 s a run)
        # needs.
        sha = self.repo.merge({TIMED: CLOCK_SOURCE + "// changed\n"})
        self.assertEqual(self.run_step(CHECK_STEP, sha).returncode, 0)
        stressed = self.run_step(STRESS_STEP, sha, extra_env={
            "TIMING_STRESS_BUDGET_SECONDS": "4", "FAKE_SLEEP": "0.1"})
        self.assertEqual(stressed.returncode, 0, stressed.stdout + stressed.stderr)
        self.assertIn("at least the 10 required", stressed.stdout)
        runs = len((self.dir / "ctest-runs.runs").read_text().splitlines())
        self.assertGreaterEqual(runs, 10)
        self.assertLess(runs, 100)

    def test_two_changed_timing_tests_each_get_their_own_runs_and_budget(self) -> None:
        # Each test is stressed on its own: 100 runs of one, then 100 of the
        # other, each under its own budget, so two tests never share one.
        self.repo.commit({"scripts/ctest_classes.json": manifest([TIMED_NAME, OTHER_NAME],
                                                                [TIMED_NAME, OTHER_NAME]),
                          OTHER: "int y;\n"})
        sha = self.repo.merge({TIMED: CLOCK_SOURCE + "// changed\n",
                               OTHER: CLOCK_SOURCE + "// changed\n"})
        self.assertEqual(self.run_step(CHECK_STEP, sha).returncode, 0)
        both = f"{TIMED_NAME},{OTHER_NAME}"
        stressed = self.run_step(STRESS_STEP, sha, tests=both)
        self.assertEqual(stressed.returncode, 0, stressed.stdout + stressed.stderr)
        runs = (self.dir / "ctest-runs.runs").read_text().splitlines()
        self.assertEqual(runs, [TIMED_NAME] * 100 + [OTHER_NAME] * 100)
        self.assertEqual(stressed.stdout.count("100 passed, 0 failed of 100 runs"), 2)

    def test_a_failure_in_the_first_of_two_tests_still_stresses_the_second(self) -> None:
        self.repo.commit({"scripts/ctest_classes.json": manifest([TIMED_NAME, OTHER_NAME],
                                                                [TIMED_NAME, OTHER_NAME]),
                          OTHER: "int y;\n"})
        sha = self.repo.merge({TIMED: CLOCK_SOURCE + "// changed\n",
                               OTHER: CLOCK_SOURCE + "// changed\n"})
        self.assertEqual(self.run_step(CHECK_STEP, sha).returncode, 0)
        stressed = self.run_step(STRESS_STEP, sha, fail="7", tests=f"{TIMED_NAME},{OTHER_NAME}")
        self.assertEqual(stressed.returncode, 1, stressed.stdout)
        self.assertIn(f"::error::{TIMED_NAME} failed under stress", stressed.stdout)
        self.assertEqual(len((self.dir / "ctest-runs.runs").read_text().splitlines()), 200)

    def test_more_changed_timing_tests_than_the_step_allows_fail_before_running(self) -> None:
        names = [f"vellum.framework.rate-{i}" for i in range(5)]
        paths = [f"tools/framework-tests/rate_{i}_test.mm" for i in range(5)]
        self.repo.commit({"scripts/ctest_classes.json": manifest(names, names),
                          **{p: "int y;\n" for p in paths}})
        sha = self.repo.merge({p: CLOCK_SOURCE for p in paths})
        self.assertEqual(self.run_step(CHECK_STEP, sha).returncode, 0)
        stressed = self.run_step(STRESS_STEP, sha, tests=",".join(names))
        self.assertEqual(stressed.returncode, 1, stressed.stdout)
        self.assertIn("5 timing tests changed; a pull request may change at most 4", stressed.stdout)
        self.assertFalse((self.dir / "ctest-runs.runs").exists())

    def test_a_queue_run_checks_and_stresses_every_entry_of_its_group(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        condition = workflow.split(f"      - name: {STRESS_STEP}\n        if: ", 1)[1].splitlines()[0]
        self.assertIn(""" && contains(fromJSON('["pull_request","merge_group"]'), github.event_name)""", condition)
        queue = {"GITHUB_EVENT_NAME": "merge_group"}
        self.repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
        # The entry ahead changes the timing test; the last entry, which is the one built, does not.
        self.repo.merge({TIMED: CLOCK_SOURCE + "// changed\n"})
        self.repo.git("branch", "-D", "topic")
        last = self.repo.merge({"docs/a.md": "x\n"})
        self.assertEqual(self.run_step(CHECK_STEP, last, extra_env=queue).returncode, 0)
        self.assertNotEqual(self.run_step(STRESS_STEP, last, fail="5", extra_env=queue).returncode, 0)
        # A re-run after the group landed still has its own entry to judge.
        self.repo.git("update-ref", "refs/remotes/origin/main", last)
        self.assertEqual(self.run_step(CHECK_STEP, last, extra_env=queue).returncode, 0)
        self.assertEqual((self.temp / "timing-paths").read_text(), "docs/a.md\0")
        self.repo.git("branch", "-D", "topic")
        unmarked = self.repo.merge({CLOCKED: CLOCK_SOURCE})
        self.assertEqual(self.run_step(CHECK_STEP, unmarked, extra_env=queue).returncode, 1)
        # Without main's tip there is nothing to compare with.
        self.repo.git("update-ref", "-d", "refs/remotes/origin/main")
        self.assertEqual(self.run_step(CHECK_STEP, last, extra_env=queue).returncode, 1)

    def test_a_queue_run_shares_the_step_time_between_many_timing_tests(self) -> None:
        names = [f"vellum.framework.rate-{i}" for i in range(5)]
        paths = [f"tools/framework-tests/rate_{i}_test.mm" for i in range(5)]
        self.repo.commit({"scripts/ctest_classes.json": manifest(names, names), **{p: "int y;\n" for p in paths}})
        self.repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
        sha = self.repo.merge({p: CLOCK_SOURCE for p in paths})
        queue = {"GITHUB_EVENT_NAME": "merge_group"}
        self.assertEqual(self.run_step(CHECK_STEP, sha, extra_env=queue).returncode, 0)
        # Record the budgets instead of running 500 tests.
        budgets = self.dir / "budgets"
        (self.repo.root / "scripts/stress_test.py").write_text(
            f"import sys\nopen({str(budgets)!r}, 'a').write(sys.argv[sys.argv.index('--budget-seconds') + 1] + ' ')\n")
        self.assertEqual(self.run_step(STRESS_STEP, sha, tests=",".join(names), extra_env=queue).returncode, 0)
        self.assertEqual(budgets.read_text().split(), ["480"] * 5)

    def test_no_changed_timing_test_runs_nothing(self) -> None:
        sha = self.repo.merge({"docs/a.md": "x\n"})
        self.assertEqual(self.run_step(CHECK_STEP, sha).returncode, 0)
        stressed = self.run_step(STRESS_STEP, sha, fail="1")
        self.assertEqual(stressed.returncode, 0, stressed.stderr)
        self.assertIn("nothing to stress", stressed.stdout)
        self.assertFalse((self.dir / "ctest-runs").exists())

    def test_a_timing_test_the_build_lacks_fails_rather_than_passing_empty(self) -> None:
        sha = self.repo.merge({TIMED: CLOCK_SOURCE + "// changed\n"})
        self.assertEqual(self.run_step(CHECK_STEP, sha).returncode, 0)
        stressed = self.run_step(STRESS_STEP, sha, tests="")
        self.assertNotEqual(stressed.returncode, 0)

    def test_the_check_step_fails_an_unmarked_clock_reading_gpu_test(self) -> None:
        sha = self.repo.merge({CLOCKED: CLOCK_SOURCE})
        checked = self.run_step(CHECK_STEP, sha)
        self.assertEqual(checked.returncode, 1, checked.stderr)
        self.assertIn("reads a clock", checked.stderr)

    def test_dropping_a_test_from_the_list_still_stresses_it(self) -> None:
        sha = self.repo.merge({TIMED: CLOCK_SOURCE + "// changed\n",
                               "scripts/ctest_classes.json": manifest([])})
        self.assertEqual(self.run_step(CHECK_STEP, sha).returncode, 0)
        stressed = self.run_step(STRESS_STEP, sha, fail="5")
        self.assertNotEqual(stressed.returncode, 0, stressed.stdout)


if __name__ == "__main__":
    unittest.main()
