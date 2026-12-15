"""A Windows mirror image must export what its archives define, or no import library has anything in it."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

MIRROR = Path(__file__).resolve().parent
CMAKE = MIRROR / "VellumMirror.cmake"
FUNCTION = MIRROR / "VellumWindowsExports.cmake"


def unit_image_gets_the_list(text: str) -> bool:
    """Whether the non-Skia unit image asks for a generated export list inside if(WIN32)."""
    start = text.index("    else()\n        target_link_libraries")
    body = text[start:text.index("    # VELLUM_ENABLE_TRACING: the runtime target holds", start)]
    return bool(re.search(r'if\(WIN32\)[^$]*?vellum_mirror_windows_export_def\("\$\{_image\}"', body, re.S))


class MirrorWindowsExportsTest(unittest.TestCase):
    def test_every_non_skia_unit_image_gets_a_generated_export_list_on_windows(self) -> None:
        self.assertTrue(unit_image_gets_the_list(CMAKE.read_text(encoding="utf-8")))

    def test_the_function_attaches_a_def_built_by_windows_exports(self) -> None:
        text = FUNCTION.read_text(encoding="utf-8")
        self.assertIn("windows_exports.py", text)
        self.assertIn('target_sources("${image}" PRIVATE "${export_def}")', text)

    def test_a_unit_image_reserves_a_slot_for_its_exported_anchor(self) -> None:
        self.assertRegex(CMAKE.read_text(encoding="utf-8"),
                         r'vellum_mirror_windows_export_def\("\$\{_image\}"\s+"[^"]*" 1 ')

    def test_the_frontend_image_exports_its_anchor_on_windows(self) -> None:
        text = (MIRROR / "unit_anchor.cpp").read_text(encoding="utf-8")
        self.assertRegex(text, r"_WIN32[\s\S]*__declspec\(dllexport\) void vellum_mirror_forwarding_anchor")

    def test_export_all_symbols_is_not_relied_on(self) -> None:
        # The image has no objects of its own, so that property exports nothing.
        self.assertNotIn("WINDOWS_EXPORT_ALL_SYMBOLS", CMAKE.read_text(encoding="utf-8"))

    def test_the_check_refuses_an_image_without_the_generated_list(self) -> None:
        # Control.
        text = ("    else()\n        target_link_libraries(a)\n        if(WIN32)\n        endif()\n"
                "    # VELLUM_ENABLE_TRACING: the runtime target holds\n")
        self.assertFalse(unit_image_gets_the_list(text))


if __name__ == "__main__":
    unittest.main()
