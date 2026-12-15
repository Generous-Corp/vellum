"""A Windows mirror image must export what its archives define, or no import library has anything in it."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

CMAKE = Path(__file__).resolve().parent / "VellumMirror.cmake"


FUNCTION = CMAKE.with_name("VellumWindowsExports.cmake")


def branch_calls_the_export_list(text: str, branch_start: str, branch_end: str, image: str) -> bool:
    """Whether the cmake between two markers asks for an export list for `image` inside if(WIN32)."""
    start = text.index(branch_start)
    body = text[start:text.index(branch_end, start)]
    return bool(re.search(r"if\(WIN32\)[^$]*?vellum_mirror_windows_export_def\(" + re.escape(image), body, re.S))


def mirror_branches(text: str) -> dict[str, bool]:
    return {
        "skia provider": branch_calls_the_export_list(text, "    elseif(_skia)", "    else()\n        target_link_libraries",
                                                      "vellum-skia-dawn-provider"),
        "unit image": branch_calls_the_export_list(text, "    else()\n        target_link_libraries",
                                                   "    # VELLUM_ENABLE_TRACING: the runtime target holds", '"${_image}"'),
    }


class MirrorWindowsExportsTest(unittest.TestCase):
    def test_every_unit_image_and_the_skia_provider_get_a_generated_export_list(self) -> None:
        self.assertEqual(mirror_branches(CMAKE.read_text(encoding="utf-8")),
                         {"skia provider": True, "unit image": True})

    def test_the_function_attaches_a_def_built_by_windows_exports(self) -> None:
        text = FUNCTION.read_text(encoding="utf-8")
        self.assertIn("windows_exports.py", text)
        self.assertIn('target_sources("${image}" PRIVATE "${export_def}")', text)

    def test_the_frontend_image_exports_its_anchor_on_windows(self) -> None:
        text = (CMAKE.parent / "unit_anchor.cpp").read_text(encoding="utf-8")
        self.assertRegex(text, r"_WIN32[\s\S]*__declspec\(dllexport\) void vellum_mirror_forwarding_anchor")

    def test_export_all_symbols_is_not_relied_on(self) -> None:
        # The image has no objects of its own, so that property exports nothing.
        self.assertNotIn("WINDOWS_EXPORT_ALL_SYMBOLS", CMAKE.read_text(encoding="utf-8"))

    def test_the_check_refuses_a_branch_without_the_generated_list(self) -> None:
        # Control: the Skia branch as it was before the fix.
        text = ("    elseif(_skia)\n        if(WIN32)\n        endif()\n    else()\n        target_link_libraries(a)\n"
                '        if(WIN32)\n            vellum_mirror_windows_export_def("${_image}" n)\n        endif()\n'
                "    # VELLUM_ENABLE_TRACING: the runtime target holds\n")
        self.assertEqual(mirror_branches(text), {"skia provider": False, "unit image": True})


if __name__ == "__main__":
    unittest.main()
