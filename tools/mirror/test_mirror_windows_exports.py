"""A Windows mirror image must export its symbols, or no import library exists to link."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

CMAKE = Path(__file__).resolve().parent / "VellumMirror.cmake"


def image_exports_on_windows(text: str) -> bool:
    """Whether each unit image sets WINDOWS_EXPORT_ALL_SYMBOLS inside an if(WIN32) block."""
    block = re.search(r"if\(WIN32\)(?:(?!endif\(\)).)*WINDOWS_EXPORT_ALL_SYMBOLS ON(?:(?!endif\(\)).)*endif\(\)",
                      text, re.S)
    return bool(block) and '"${_image}"' in block.group(0)


class MirrorWindowsExportsTest(unittest.TestCase):
    def test_every_unit_image_exports_all_symbols_on_windows(self) -> None:
        self.assertTrue(image_exports_on_windows(CMAKE.read_text(encoding="utf-8")))

    def test_the_image_is_the_target_the_unit_loop_creates(self) -> None:
        text = CMAKE.read_text(encoding="utf-8")
        self.assertIn('add_library("${_library}" SHARED', text)
        self.assertLess(text.index('add_library("${_library}" SHARED'),
                        text.index("WINDOWS_EXPORT_ALL_SYMBOLS"))

    def test_the_check_refuses_an_image_without_the_property(self) -> None:
        # Control.
        self.assertFalse(image_exports_on_windows('if(WIN32)\n  set_target_properties("${_image}" PROPERTIES X ON)\nendif()'))
        self.assertFalse(image_exports_on_windows("add_library(a SHARED x.cpp)"))


if __name__ == "__main__":
    unittest.main()
