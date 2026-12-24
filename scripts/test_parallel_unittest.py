#!/usr/bin/env python3
"""parallel_unittest_main must reach the verdict unittest would."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HELPERS = Path(__file__).resolve().parents[1] / "tools/provenance"

HEAD = f"""import os, sys, unittest
sys.path.insert(0, {str(HELPERS)!r})
from git_test_environment import parallel_unittest_main

class Cases(unittest.TestCase):
    def test_one(self):
        self.assertTrue(True)
    def test_two(self):
        self.assertTrue(True)
"""
TAIL = """
if __name__ == "__main__":
    parallel_unittest_main()
"""


class ParallelUnittest(unittest.TestCase):
    def run_cases(self, body: str, *args: str, workers: str = "2") -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "test_it.py"
            path.write_text(HEAD + body + TAIL, encoding="utf-8")
            return subprocess.run([sys.executable, "-I", str(path), *args], capture_output=True, text=True,
                                  timeout=120, env=dict(os.environ, VELLUM_TEST_WORKERS=workers), check=False)

    @unittest.skipIf((os.cpu_count() or 1) < 2, "one processor runs plain unittest")
    def test_every_case_runs_once_in_another_process(self) -> None:
        result = self.run_cases(f"""
    def test_where(self):
        self.assertNotEqual(os.getppid(), {os.getpid()})
    @unittest.skip("not here")
    def test_skipped(self):
        self.fail()
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stderr, r"Ran 4 tests in \S+ with 2 workers")
        self.assertIn("OK (skipped=1)", result.stderr)

    def test_a_failure_an_error_and_a_broken_fixture_each_fail_the_run(self) -> None:
        for name, body in (
            ("failure", "    def test_bad(self):\n        self.assertEqual(1, 2)\n"),
            ("error", "    def test_bad(self):\n        raise RuntimeError('1 != 2')\n"),
            ("subtest", "    def test_bad(self):\n        with self.subTest():\n            self.assertEqual(1, 2)\n"),
            ("fixture", "class Bad(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls):\n"
                        "        raise RuntimeError('1 != 2')\n    def test_bad(self):\n        pass\n"),
            ("unexpected success", "    @unittest.expectedFailure\n    def test_bad(self):\n        pass\n"),
        ):
            with self.subTest(name):
                result = self.run_cases(body)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("test_bad", result.stderr)
                if name != "unexpected success":
                    self.assertIn("1 != 2", result.stderr)

    @unittest.skipIf((os.cpu_count() or 1) < 2, "one processor runs plain unittest")
    def test_a_worker_that_dies_fails_the_run(self) -> None:
        result = self.run_cases("    def test_dies(self):\n        os._exit(0)\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BrokenProcessPool", result.stderr)

    def test_one_worker_or_a_named_test_is_plain_unittest(self) -> None:
        for args, workers, count in (((), "1", 2), (("Cases.test_two",), "2", 1)):
            with self.subTest(args=args):
                result = self.run_cases("", *args, workers=workers)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertRegex(result.stderr, rf"Ran {count} tests? in \S+\n")

    def test_a_bad_worker_count_is_refused(self) -> None:
        for workers in ("0", "-1", "two", "²"):
            with self.subTest(workers):
                result = self.run_cases("", workers=workers)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("VELLUM_TEST_WORKERS must be", result.stderr)


if __name__ == "__main__":
    unittest.main()
