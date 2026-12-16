"""The scene capture harness test must build on Windows: unistd.h is POSIX-only."""

from __future__ import annotations

import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
HARNESS = REPO / "graphics" / "tests" / "scene_capture_harness_test.cpp"

# The include arms the harness must carry, spelled exactly: the Windows arm
# takes <process.h> and the POSIX arm takes <unistd.h>.
INCLUDE_ARMS = (
    "#if defined(_WIN32)\n"
    "#include <process.h>\n"
    "#else\n"
    "#include <unistd.h>\n"
    "#endif\n"
)


class SceneCaptureHarnessWindowsIncludeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = HARNESS.read_text(encoding="utf-8").replace("\r\n", "\n")

    def test_unistd_is_included_only_in_the_posix_arm_of_a_windows_guard(self) -> None:
        self.assertEqual(self.text.count("<unistd.h>"), 1, "unistd.h must be included exactly once")
        self.assertIn(INCLUDE_ARMS, self.text)

    def test_the_crt_shim_maps_the_posix_calls_onto_windows_names(self) -> None:
        for name in ("_putenv_s", "_getpid"):
            self.assertIn(name, self.text)


if __name__ == "__main__":
    unittest.main()
