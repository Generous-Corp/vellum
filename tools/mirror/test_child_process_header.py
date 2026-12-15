"""The Windows child process source may use only what the shared header declares."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
PLATFORM = REPO / "framework" / "core" / "platform"
HEADER = PLATFORM / "include" / "vellum" / "platform" / "child_process.hpp"
WINDOWS_SOURCE = PLATFORM / "platform" / "win" / "child_process_win.cpp"
SHARED_NAMES = re.compile(r"\b(Retained[A-Z]\w+|CurrentProcessGroup|JoinedChild\w+)\b")


def undeclared(source: str, header: str) -> set[str]:
    """Names the source takes from the child process API that the header never declares."""
    used = set(SHARED_NAMES.findall(source))
    return {name for name in used
            if not re.search(rf"\b(?:struct|class|enum class)\s+{name}\b", header)}


class ChildProcessHeaderTest(unittest.TestCase):
    def test_the_windows_source_uses_only_declared_names(self) -> None:
        self.assertEqual(
            undeclared(WINDOWS_SOURCE.read_text(encoding="utf-8"), HEADER.read_text(encoding="utf-8")),
            set())

    def test_the_check_names_a_missing_declaration(self) -> None:
        # Control: an older header without the retained-custody types is refused.
        self.assertEqual(
            undeclared("RetainedProcessObservation o; CurrentProcessGroup g;", "class ChildProcess {};"),
            {"RetainedProcessObservation", "CurrentProcessGroup"})


if __name__ == "__main__":
    unittest.main()
