#!/usr/bin/env python3
"""scripts/background_lane.sh starts a command beside other steps and joins it."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parent / "background_lane.sh"


class BackgroundLaneTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = self._tmp.name
        self.env = {**os.environ, "BACKGROUND_LANE_STATE": self.state, "BACKGROUND_LANE_POLL": "1"}

    def run_script(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(SCRIPT), *args], env=self.env, text=True,
                              capture_output=True, timeout=60, check=False)

    def start(self, *command: str) -> None:
        started = self.run_script("start", "lane", self.state, "--", *command)
        self.assertEqual(started.returncode, 0, started.stderr)

    def test_a_passing_command_joins_with_its_output(self) -> None:
        self.start("sh", "-c", "echo hello-from-lane")
        joined = self.run_script("join", "lane")
        self.assertEqual(joined.returncode, 0, joined.stderr)
        self.assertIn("hello-from-lane", joined.stdout)

    def test_a_failing_command_fails_the_join_with_its_status_and_log(self) -> None:
        self.start("sh", "-c", "echo broke; exit 7")
        joined = self.run_script("join", "lane")
        self.assertEqual(joined.returncode, 7)
        self.assertIn("broke", joined.stdout)

    def test_the_command_runs_in_the_directory_it_was_given(self) -> None:
        self.start("pwd")
        self.assertIn(os.path.realpath(self.state), os.path.realpath(self.run_script("join", "lane").stdout.splitlines()[0]))

    def test_a_command_still_running_at_the_timeout_is_killed_and_fails(self) -> None:
        self.start("sleep", "30")
        joined = self.run_script("join", "lane", "2")
        self.assertEqual(joined.returncode, 124)

    def test_a_timed_out_lane_writes_no_status_after_the_join(self) -> None:
        # A slow pkill holds open the gap between stopping the command and stopping its wrapper.
        shims = Path(self.state, "shims")
        shims.mkdir()
        real = shutil.which("pkill")
        self.assertIsNotNone(real)
        (shims / "pkill").write_text(f'#!/bin/sh\n"{real}" "$@"\nsleep 0.5\n')
        (shims / "pkill").chmod(0o755)
        self.env["PATH"] = f"{shims}{os.pathsep}{self.env['PATH']}"
        self.start("sleep", "30")
        self.assertEqual(self.run_script("join", "lane", "1").returncode, 124)
        self.assertEqual(sorted(p.name for p in Path(self.state).glob("lane.status*")), [])

    def test_joining_a_lane_that_never_started_fails(self) -> None:
        self.assertEqual(self.run_script("join", "lane").returncode, 1)

    def test_a_missing_directory_fails_the_join(self) -> None:
        started = self.run_script("start", "lane", self.state, "--", "true")
        self.assertEqual(started.returncode, 0)
        self.run_script("join", "lane")
        bad = subprocess.run(["bash", str(SCRIPT), "start", "lane", self.state + "/absent", "--", "true"],
                             env=self.env, text=True, capture_output=True, check=False)
        self.assertEqual(bad.returncode, 2)

    def test_a_status_that_is_not_a_number_fails_closed(self) -> None:
        self.start("true")
        self.run_script("join", "lane")
        Path(self.state, "lane.status").write_text("oops\n")
        self.assertEqual(self.run_script("join", "lane").returncode, 1)


if __name__ == "__main__":
    unittest.main()
