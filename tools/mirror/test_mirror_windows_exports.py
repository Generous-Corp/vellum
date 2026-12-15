"""A Windows mirror image must export what its archives define, or no import library has anything in it."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

CMAKE = Path(__file__).resolve().parent / "VellumMirror.cmake"


def image_gets_a_generated_export_list(text: str) -> bool:
    """Whether the non-Darwin unit image gets a .def from windows_exports.py inside an if(WIN32) block."""
    block = re.search(r"if\(WIN32\)(?:(?!\n        endif\(\)).)*windows_exports\.py(?:(?!\n        endif\(\)).)*"
                      r'target_sources\("\$\{_image\}" PRIVATE "\$\{_vellum_export_def\}"\)', text, re.S)
    return bool(block)


class MirrorWindowsExportsTest(unittest.TestCase):
    def test_every_unit_image_gets_a_generated_export_list_on_windows(self) -> None:
        self.assertTrue(image_gets_a_generated_export_list(CMAKE.read_text(encoding="utf-8")))

    def test_export_all_symbols_is_not_relied_on(self) -> None:
        # The image has no objects of its own, so that property exports nothing.
        self.assertNotIn("WINDOWS_EXPORT_ALL_SYMBOLS", CMAKE.read_text(encoding="utf-8"))

    def test_the_check_refuses_an_image_without_the_generated_list(self) -> None:
        # Control.
        self.assertFalse(image_gets_a_generated_export_list("if(WIN32)\n  set_target_properties(a PROPERTIES X ON)\nendif()"))
        self.assertFalse(image_gets_a_generated_export_list("add_library(a SHARED x.cpp)"))


if __name__ == "__main__":
    unittest.main()
