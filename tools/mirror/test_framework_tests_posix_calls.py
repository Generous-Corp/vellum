"""Framework tests must not call POSIX-only environment or fifo functions on Windows."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

FRAMEWORK_TESTS = Path(__file__).resolve().parent.parent / "framework-tests"


POSIX_ONLY_CALLS = re.compile(r"::(?:setenv|unsetenv|mkfifo)\(")


def unguarded_posix_calls(text: str) -> list[int]:
    """Line numbers of setenv/unsetenv/mkfifo calls outside an `#ifndef _WIN32` block."""
    depth_guard = []
    bad = []
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("#if"):
            depth_guard.append(stripped.startswith("#ifndef _WIN32"))
        elif stripped.startswith("#endif") and depth_guard:
            depth_guard.pop()
        elif POSIX_ONLY_CALLS.search(line) and not any(depth_guard):
            bad.append(number)
    return bad


class PosixOnlyCallsTest(unittest.TestCase):
    def test_native_materializer_part4_guards_posix_only_calls(self) -> None:
        # Other tests that call these are registered off Windows (see their CMake guards).
        path = FRAMEWORK_TESTS / "native_materializer_part4_test.cpp"
        self.assertEqual(unguarded_posix_calls(path.read_text(encoding="utf-8")), [])

    def test_control_unguarded_setenv_is_flagged(self) -> None:
        self.assertEqual(unguarded_posix_calls('void f() {\n  ::setenv("A", "b", 1);\n}\n'), [2])
        self.assertEqual(unguarded_posix_calls('#ifndef _WIN32\n::mkfifo("p", 0600);\n#endif\n'), [])


if __name__ == "__main__":
    unittest.main()
