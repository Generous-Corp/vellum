"""The Windows workflow bounds every test and runs the slow class apart from the fast tests."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
WORKFLOW = (ROOT / ".github" / "workflows" / "windows.yml").read_text(encoding="utf-8")
CLASSES = (ROOT / "scripts" / "ctest_classes.json").read_text(encoding="utf-8")


def ctest_calls(text: str) -> list[str]:
    """Each `ctest --test-dir build-windows ... ` command in the workflow, joined across continuations."""
    joined = re.sub(r"\\\n\s*", " ", text)
    return [line.strip() for line in joined.splitlines() if re.match(r"\s*ctest --test-dir build-windows", line)
            and "--show-only" not in line]


class CtestSplitTest(unittest.TestCase):
    def test_there_is_a_fast_call_and_a_slow_call(self) -> None:
        calls = ctest_calls(WORKFLOW)
        self.assertEqual(len(calls), 2, calls)
        fast = [c for c in calls if "--label-exclude" in c]
        slow = [c for c in calls if "--label-regex" in c]
        self.assertEqual((len(fast), len(slow)), (1, 1))
        self.assertIn("'^slow$'", fast[0])
        self.assertIn("'^slow$'", slow[0])

    def test_every_call_has_a_per_test_timeout(self) -> None:
        for call in ctest_calls(WORKFLOW):
            with self.subTest(call=call):
                self.assertRegex(call, r"--timeout \d+")

    def test_the_slow_timeout_is_longer_than_the_fast_one(self) -> None:
        fast, slow = [int(re.search(r"--timeout (\d+)", c).group(1)) for c in sorted(ctest_calls(WORKFLOW))]
        self.assertGreater(max(fast, slow), min(fast, slow))

    def test_the_job_budget_covers_the_slow_run(self) -> None:
        minutes = int(re.search(r"timeout-minutes: (\d+)", WORKFLOW).group(1))
        self.assertGreaterEqual(minutes, 90)

    def test_the_nested_install_test_is_in_the_slow_class(self) -> None:
        block = CLASSES[CLASSES.index('"slow": ['):]
        block = block[:block.index("]")]
        self.assertIn("vellum.install-consumer-nested-libdir", block)

    def test_control_a_workflow_with_one_unbounded_call_is_caught(self) -> None:
        text = "ctest --test-dir build-windows -C Release -R x\n"
        self.assertEqual(len(ctest_calls(text)), 1)
        self.assertIsNone(re.search(r"--timeout \d+", ctest_calls(text)[0]))


if __name__ == "__main__":
    unittest.main()
