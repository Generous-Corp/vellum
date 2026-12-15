"""The graphics tests that build on Windows must not include POSIX-only headers outside a platform guard."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
POSIX_ONLY = re.compile(r"^\s*#\s*include\s*<(unistd|sys/[a-z_]+|pthread|dlfcn|poll)\.h>")


def unguarded_posix_includes(text: str) -> list[str]:
    """POSIX includes outside any #if, or in the Windows branch of an #if defined(_WIN32)."""
    found: list[str] = []
    stack: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"#\s*if", stripped):
            stack.append(stripped)
        elif re.match(r"#\s*else\b", stripped) and stack:
            stack[-1] = "#else"
        elif re.match(r"#\s*endif\b", stripped) and stack:
            stack.pop()
        elif POSIX_ONLY.match(line):
            windows_branch = any("defined(_WIN32)" in branch and "!defined" not in branch for branch in stack)
            only_posix_branch = any(branch == "#else" or "!defined(_WIN32)" in branch or "__APPLE__" in branch
                                    for branch in stack)
            if not stack or (windows_branch and not only_posix_branch):
                found.append(stripped)
    return found


class GraphicsTestsWindowsSourcesTest(unittest.TestCase):
    def test_the_scene_capture_harness_test_includes_unistd_only_off_windows(self) -> None:
        text = (REPO / "graphics" / "tests" / "scene_capture_harness_test.cpp").read_text(encoding="utf-8")
        self.assertEqual(unguarded_posix_includes(text), [])
        self.assertIn("_putenv_s", text)

    def test_the_check_flags_an_unguarded_include(self) -> None:
        # Control.
        self.assertEqual(unguarded_posix_includes("#include <unistd.h>\n"), ["#include <unistd.h>"])
        self.assertEqual(unguarded_posix_includes("#if defined(_WIN32)\n#include <unistd.h>\n#endif\n"),
                         ["#include <unistd.h>"])
        self.assertEqual(unguarded_posix_includes("#if defined(_WIN32)\n#include <process.h>\n#else\n#include <unistd.h>\n#endif\n"), [])


if __name__ == "__main__":
    unittest.main()
