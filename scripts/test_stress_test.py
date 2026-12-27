#!/usr/bin/env python3
"""scripts/stress_test.py runs a ctest selection repeatedly and counts failures."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
from types import SimpleNamespace
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parent / "stress_test.py"
sys.path.insert(0, str(SCRIPT.parent))

import stress_test

# Stands in for ctest. `-N` lists FAKE_SELECTED tests; a run fails on the
# iterations FAKE_FAIL names (1-based, counted in a state file) and prints a
# check line like a framework test's. Every run takes at least FAKE_SLOW
# seconds, as a run on a loaded machine does.
FAKE_CTEST = textwrap.dedent("""\
    import os, sys, time
    from pathlib import Path
    if "-N" in sys.argv:
        print(f"Total Tests: {os.environ['FAKE_SELECTED']}")
        sys.exit(0)
    state = Path(os.environ["FAKE_STATE"])
    run = int(state.read_text() or "0") + 1 if state.exists() else 1
    state.write_text(str(run))
    import time
    time.sleep(float(os.environ.get("FAKE_SLOW", "0")))
    if str(run) in os.environ.get("FAKE_HANG", "").split(","):
        # Hang in a grandchild, as ctest's test binary would. It holds none of
        # the run's pipes, so the tool returns as soon as it has killed the
        # run, and it would outlive any wait for it: only killing the run's
        # whole process group ends it.
        import subprocess
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        Path(os.environ["FAKE_STATE"] + ".pid").write_text(str(child.pid))
        child.wait()
    time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
    if str(run) in os.environ.get("FAKE_FAIL", "").split(","):
        print("/w/tools/framework-tests/foo_test.mm:114: CHECK(most <= 1) failed")
        sys.exit(8)
    if os.environ.get("FAKE_SKIP"):
        print("1/1 Test #1: foo ......***Skipped   0.00 sec")
        sys.exit(0)
    print("100% tests passed")
""")


class StressTestTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        fake = self.dir / "fake_ctest.py"
        fake.write_text(FAKE_CTEST)
        self.ctest = self.dir / "ctest"
        self.ctest.write_text(f"#!/bin/sh\nexec {sys.executable} {fake} \"$@\"\n")
        self.ctest.chmod(0o755)

    def run_script(self, iterations: int, selected: int = 1, fail: str = "",
                   extra: tuple[str, ...] = (), hang: str = "",
                   sleep: float = 0, slow: float = 0, skip: str = "") -> subprocess.CompletedProcess[str]:
        env = {"FAKE_SELECTED": str(selected), "FAKE_FAIL": fail, "FAKE_HANG": hang,
               "FAKE_SLEEP": str(sleep), "FAKE_SLOW": str(slow), "FAKE_SKIP": skip,
               "FAKE_STATE": str(self.dir / "state"), "PATH": "/usr/bin:/bin"}
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--build-dir", str(self.dir), "--regex", "foo",
             "--iterations", str(iterations), "--load", "1", "--ctest", str(self.ctest),
             "--log-dir", str(self.dir / "logs"), *extra],
            env=env, text=True, capture_output=True, timeout=120, check=False)

    def test_every_run_passing_exits_zero(self) -> None:
        result = self.run_script(3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("3 passed, 0 failed of 3 runs", result.stdout)

    def test_failing_runs_are_counted_by_check_line_and_logged(self) -> None:
        result = self.run_script(5, fail="2,4")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("3 passed, 2 failed of 5 runs", result.stdout)
        self.assertIn("2  foo_test.mm:114: CHECK(most <= 1) failed", result.stdout)
        self.assertEqual(sorted(p.name for p in (self.dir / "logs").iterdir()),
                         ["run-0002.log", "run-0004.log"])

    def test_keep_all_keeps_passing_runs_output_too(self) -> None:
        result = self.run_script(3, fail="2", extra=("--keep-all",))
        self.assertEqual(result.returncode, 1, result.stderr)
        logs = sorted((self.dir / "logs").iterdir())
        self.assertEqual([p.name for p in logs], ["run-0001.log", "run-0002.log", "run-0003.log"])
        self.assertIn("tests passed", logs[0].read_text())

    def test_logs_from_an_earlier_run_are_cleared(self) -> None:
        logs = self.dir / "logs"
        logs.mkdir()
        (logs / "run-0009.log").write_text("an earlier run's failure")
        (logs / "notes.txt").write_text("not a run log")
        result = self.run_script(3, fail="2")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(sorted(p.name for p in logs.iterdir()), ["notes.txt", "run-0002.log"])

    def test_a_hung_run_times_out_as_a_failure(self) -> None:
        # The timeout must separate a hung run from a slow one whatever the
        # machine's load: every run here takes 2 s, longer than a stand-in
        # takes to start on a loaded host, and the timeout leaves a wide margin
        # over that. Only the run that never ends reaches it.
        result = self.run_script(3, hang="2", slow=2, extra=("--timeout", "15"))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("2 passed, 1 failed of 3 runs", result.stdout)
        self.assertIn("timed out after 15 s", result.stdout)
        self.assertIn("timed out after 15 s", (self.dir / "logs" / "run-0002.log").read_text())
        # The hung grandchild was killed with its run, not left running: it is
        # gone as soon as the tool returns, given a moment to be reaped.
        hung = int((self.dir / "state.pid").read_text())
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                os.kill(hung, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            os.kill(hung, 9)
            self.fail(f"the hung test process {hung} outlived its timed-out run")

    def test_a_hung_run_is_cut_at_the_budget_not_its_own_timeout(self) -> None:
        result = self.run_script(3, hang="1", extra=("--budget-seconds", "1", "--timeout", "60"))
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("stress budget exceeded: 0 of 3 runs", result.stdout)

    def test_a_hang_after_the_minimum_runs_fails_instead_of_passing(self) -> None:
        # Two clean runs reach --min-iterations; run 3 then hangs until the
        # budget cuts it off. It ran far longer than any clean run, so it is a
        # hang and fails the step, not a discarded over-budget run.
        result = self.run_script(5, hang="3", extra=("--budget-seconds", "6", "--min-iterations", "2",
                                                      "--hang-floor", "2", "--timeout", "60"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("2 passed, 1 failed", result.stdout)
        self.assertIn("timed out after", result.stdout)

    def test_a_skipped_test_is_not_a_passing_run(self) -> None:
        result = self.run_script(2, skip="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("0 passed, 2 failed", result.stdout)

    def test_a_run_that_outlasts_its_budget_stops_and_says_so(self) -> None:
        result = self.run_script(50, extra=("--budget-seconds", "1"), sleep=0.3)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("stress budget exceeded", result.stdout)
        self.assertNotIn("50 passed", result.stdout)

    def test_budget_timeout_falls_back_when_killing_the_process_group_is_denied(self) -> None:
        with mock.patch.object(stress_test.os, "killpg", side_effect=PermissionError):
            result = self.run_script(50, extra=("--budget-seconds", "1"), sleep=0.3)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("stress budget exceeded", result.stdout)

    def test_budget_timeout_survives_a_reap_timeout(self) -> None:
        now = 0.0
        child = mock.Mock(pid=123, returncode=None)
        child.communicate.side_effect = [
            subprocess.TimeoutExpired("ctest", 1),
            subprocess.TimeoutExpired("ctest", 1, output=b"partial", stderr=b"err")
        ]
        ctest = SimpleNamespace(run=subprocess.run, Popen=mock.Mock(return_value=child),
                                PIPE=subprocess.PIPE, TimeoutExpired=subprocess.TimeoutExpired)
        stdout = io.StringIO()
        with (mock.patch.dict(os.environ, FAKE_SELECTED="1"),
              mock.patch.object(stress_test, "time",
                                SimpleNamespace(monotonic=lambda: now + 2)),
              mock.patch.object(stress_test.os, "killpg", side_effect=PermissionError),
              mock.patch.object(stress_test, "subprocess", ctest),
              redirect_stdout(stdout)):
            status = stress_test.main([
                "--build-dir", str(self.dir), "--regex", "foo", "--ctest", str(self.ctest),
                "--load", "0", "--iterations", "2", "--budget-seconds", "1",
            ])

        output = stdout.getvalue()
        self.assertEqual(status, 3, output)
        self.assertIn("stress budget exceeded", output)
        child.kill.assert_called_once_with()
        child.wait.assert_called_once_with()

    def test_a_failure_within_the_budget_still_reads_as_a_failure(self) -> None:
        # On a clock of its own: a loaded host may start no run at all within a real second.
        now = 0.0

        def complete_run(*, timeout: float) -> tuple[str, str]:
            nonlocal now
            now += 0.3
            child.returncode = 8 if now == 0.3 else 0
            return "", ""

        child = mock.Mock(communicate=mock.Mock(side_effect=complete_run))
        ctest = SimpleNamespace(run=subprocess.run, Popen=mock.Mock(return_value=child),
                                PIPE=subprocess.PIPE, TimeoutExpired=subprocess.TimeoutExpired)
        stdout = io.StringIO()
        with (mock.patch.dict(os.environ, FAKE_SELECTED="1"),
              mock.patch.object(stress_test, "time", SimpleNamespace(monotonic=lambda: now)),
              mock.patch.object(stress_test, "subprocess", ctest), redirect_stdout(stdout)):
            status = stress_test.main([
                "--build-dir", str(self.dir), "--regex", "foo", "--ctest", str(self.ctest),
                "--load", "0", "--iterations", "50", "--budget-seconds", "1",
            ])

        output = stdout.getvalue()
        self.assertEqual(status, 1, output)
        self.assertIn("3 passed, 1 failed of 50 runs", output)
        self.assertIn("stress budget exceeded: 4 of 50 runs", output)

    def test_a_budget_that_allows_the_minimum_runs_passes(self) -> None:
        now = 0.0

        def complete_run(*, timeout: float) -> tuple[str, str]:
            nonlocal now
            now += 0.5
            return "100% tests passed\n", ""

        child = mock.Mock(returncode=0, communicate=mock.Mock(side_effect=complete_run))
        ctest = SimpleNamespace(run=subprocess.run, Popen=mock.Mock(return_value=child),
                                PIPE=subprocess.PIPE, TimeoutExpired=subprocess.TimeoutExpired)
        stdout = io.StringIO()
        with (mock.patch.dict(os.environ, FAKE_SELECTED="1"),
              mock.patch.object(stress_test, "time", SimpleNamespace(monotonic=lambda: now)),
              mock.patch.object(stress_test, "subprocess", ctest), redirect_stdout(stdout)):
            status = stress_test.main([
                "--build-dir", str(self.dir), "--regex", "foo", "--ctest", str(self.ctest),
                "--load", "0", "--iterations", "50", "--budget-seconds", "1", "--min-iterations", "2",
            ])

        output = stdout.getvalue()
        self.assertEqual(status, 0, output)
        self.assertEqual(ctest.Popen.call_count, 2)
        self.assertIn("2 passed, 0 failed of 50 runs", output)
        self.assertIn("the budget (1 s) allowed 2 of 50 runs, at least the 2 required", output)

    def test_a_budget_that_allows_fewer_than_the_minimum_fails(self) -> None:
        result = self.run_script(50, extra=("--budget-seconds", "1", "--min-iterations", "20"),
                                 sleep=0.3)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("stress budget exceeded", result.stdout)

    def test_a_minimum_needs_a_budget_and_a_sane_count(self) -> None:
        for extra in (("--min-iterations", "2"),
                      ("--budget-seconds", "5", "--min-iterations", "0"),
                      ("--budget-seconds", "5", "--min-iterations", "51")):
            with self.subTest(extra=extra):
                self.assertEqual(self.run_script(50, extra=extra).returncode, 2)

    def test_a_run_inside_its_budget_passes(self) -> None:
        result = self.run_script(3, extra=("--budget-seconds", "60"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_selection_of_no_test_is_an_error_not_a_pass(self) -> None:
        result = self.run_script(3, selected=0)
        self.assertEqual(result.returncode, 2)
        self.assertIn("selects no test", result.stderr)


if __name__ == "__main__":
    unittest.main()
