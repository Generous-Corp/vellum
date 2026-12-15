"""The Windows build uses the static MSVC runtime the locked Skia and Dawn archives were built with."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent


def sets_static_runtime_before_targets(text: str) -> bool:
    """Whether CMake picks the static runtime before any target or subdirectory exists."""
    setting = re.search(
        r"if\(MSVC AND NOT DEFINED CMAKE_MSVC_RUNTIME_LIBRARY\)\s*set\(CMAKE_MSVC_RUNTIME_LIBRARY\s+"
        r'"MultiThreaded\$<\$<CONFIG:Debug>:Debug>"', text)
    first_target = re.search(r"^\s*(?:add_subdirectory|add_library|add_executable)\(", text, re.M)
    return bool(setting) and (first_target is None or setting.start() < first_target.start())


class WindowsMsvcRuntimeTest(unittest.TestCase):
    def test_the_top_level_build_selects_the_static_runtime(self) -> None:
        self.assertTrue(sets_static_runtime_before_targets(
            (REPO / "CMakeLists.txt").read_text(encoding="utf-8")))

    def test_the_check_refuses_a_build_with_no_runtime_choice(self) -> None:
        # Control: a file that adds a subdirectory first, or never sets it, fails.
        self.assertFalse(sets_static_runtime_before_targets("project(X)\nadd_subdirectory(a)\n"))
        self.assertFalse(sets_static_runtime_before_targets(
            "add_subdirectory(a)\nif(MSVC AND NOT DEFINED CMAKE_MSVC_RUNTIME_LIBRARY)\n"
            '    set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>"\n'))

    def test_the_locked_dawn_archive_is_the_static_runtime_prebuilt(self) -> None:
        # The policy exists for this archive: if the lock stops naming it, revisit the runtime.
        self.assertIn("dawn_combined", (REPO / "cmake" / "VellumSkiaDawn.cmake").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
