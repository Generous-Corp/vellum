#!/usr/bin/env python3
"""The helper that frees the screen of a hosted Windows machine."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clear_windows_screen as screen  # noqa: E402

HOSTED = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}


class ClearWindowsScreen(unittest.TestCase):
    def run_clear(self, programs: list[str]) -> tuple[bool, list]:
        """Show one program a second, the last one for good."""
        done: list = []
        shown = iter(enumerate(programs))
        last = [(0, "")]

        def middle() -> tuple[int, str]:
            last[0] = next(shown, last[0])
            return last[0]
        free = screen.clear(middle, lambda process: done.append(process), lambda: done.append("Escape"),
                            wait=lambda _: None)
        return free, done

    def test_the_page_is_ended_and_the_menu_closed(self) -> None:
        self.assertEqual(self.run_clear([screen.SIGN_IN, screen.START_MENU, "explorer.exe"]), (True, [0, "Escape"]))

    def test_a_free_screen_is_left_alone(self) -> None:
        self.assertEqual(self.run_clear(["conhost.exe"]), (True, []))

    def test_a_page_that_comes_late_is_still_ended(self) -> None:
        self.assertEqual(self.run_clear(["", "", screen.SIGN_IN, ""]), (True, [2]))

    def test_a_screen_that_stays_covered_is_reported(self) -> None:
        free, done = self.run_clear([screen.SIGN_IN])
        self.assertFalse(free)
        self.assertEqual(set(done), {0})

    def test_only_a_hosted_machine_is_touched(self) -> None:
        self.assertTrue(screen.hosted(HOSTED))
        for name in HOSTED:
            self.assertFalse(screen.hosted({**HOSTED, name: "self-hosted"}))
        with mock.patch.object(screen, "Desktop", side_effect=AssertionError("the screen was touched")), \
                mock.patch.object(screen.sys, "platform", "win32"), mock.patch.dict(screen.os.environ, clear=True):
            self.assertEqual(screen.main(), 0)


if __name__ == "__main__":
    unittest.main()
