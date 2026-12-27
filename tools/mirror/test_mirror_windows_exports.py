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
    call = "vellum_mirror_windows_provider_export_def(vellum-skia-dawn-provider"
    skia = text[text.index("    elseif(_skia)"):text.index("    else()\n        target_link_libraries")]
    loop_end = text.index("endforeach()\n\n", text.index("    elseif(_skia)"))
    return {
        # Each Skia unit only collects its archives: a second add_custom_command
        # for the one provider output is a configure error (hosted run 49603163221).
        "skia units collect, never export": "vellum_mirror_windows_provider_collect(${_provider_whole})" in skia
        and "vellum_mirror_windows_export_def" not in skia and "provider_export_def" not in skia,
        "provider list made once after the loop": text.count(call) == 1 and text.index(call) > loop_end,
        "unit image": branch_calls_the_export_list(text, "    else()\n        target_link_libraries",
                                                   "    # VELLUM_ENABLE_TRACING: the runtime target holds", '"${_image}"'),
    }


class MirrorWindowsExportsTest(unittest.TestCase):
    def test_every_unit_image_and_the_skia_provider_get_a_generated_export_list(self) -> None:
        self.assertEqual(mirror_branches(CMAKE.read_text(encoding="utf-8")),
                         {"skia units collect, never export": True,
                          "provider list made once after the loop": True, "unit image": True})

    def test_the_provider_names_the_windows_system_libraries_its_skia_objects_use(self) -> None:
        text = CMAKE.read_text(encoding="utf-8")
        block = text[text.index("if(WIN32 AND TARGET vellum-skia-dawn-provider"):text.index("# Service discovery")]
        for name in ("d3dcompiler", "opengl32", "usp10", "dwmapi"):
            self.assertRegex(block, r"target_link_libraries\(vellum-skia-dawn-provider PRIVATE[^)]*\b" + name + r"\b")

    def test_the_function_attaches_a_def_built_by_windows_exports(self) -> None:
        text = FUNCTION.read_text(encoding="utf-8")
        self.assertIn("windows_exports.py", text)
        self.assertIn('target_sources("${image}" PRIVATE "${export_def}")', text)

    def test_the_frontend_image_exports_its_anchor_on_windows(self) -> None:
        text = (CMAKE.parent / "unit_anchor.cpp").read_text(encoding="utf-8")
        self.assertRegex(text, r"_WIN32[\s\S]*__declspec\(dllexport\) void vellum_mirror_forwarding_anchor")

    def test_the_provider_exports_vellum_names_only_and_never_export_all(self) -> None:
        # Export-all adds every symbol of the provider's own objects beside the list.
        text = CMAKE.read_text(encoding="utf-8")
        self.assertNotIn("WINDOWS_EXPORT_ALL_SYMBOLS", text)
        block = text[text.index("if(WIN32 AND TARGET vellum-skia-dawn-provider"):text.index("# Service discovery")]
        self.assertIn("set(_vellum_provider_namespaces vellum gpu_runtime", block)
        self.assertIn("OWN_NAMESPACES ${_vellum_provider_namespaces}", block)

    def test_the_provider_list_is_written_before_the_link_and_the_dll_is_read_back(self) -> None:
        text = FUNCTION.read_text(encoding="utf-8")
        for part in ('TARGET "${image}" PRE_LINK', 'TARGET "${image}" POST_BUILD', "--check-dll",
                     '"LINKER:/DEF:${export_def}"'):
            self.assertIn(part, text)

    def test_the_provider_export_rule_reads_a_provider_object_target(self) -> None:
        text = FUNCTION.read_text(encoding="utf-8")
        self.assertIn('add_library(vellum-skia-dawn-provider-objects OBJECT',
                      (CMAKE.parent.parent.parent / "cmake" / "VellumSkiaDawn.cmake").read_text(encoding="utf-8"))
        self.assertIn('TARGET_OBJECTS:${image}-objects', text)
        self.assertNotIn('TARGET_OBJECTS:${image}>', text)

    def test_the_check_refuses_the_per_unit_provider_call(self) -> None:
        # Control: the first repair called the function once per Skia unit.
        text = ("    elseif(_skia)\n        vellum_mirror_windows_provider_export_def(vellum-skia-dawn-provider x)\n"
                "    else()\n        target_link_libraries(a)\n        if(WIN32)\n"
                '            vellum_mirror_windows_export_def("${_image}" n)\n        endif()\n'
                "    # VELLUM_ENABLE_TRACING: the runtime target holds\nendforeach()\n\n# Service discovery\n")
        result = mirror_branches(text)
        self.assertFalse(result["skia units collect, never export"])
        self.assertFalse(result["provider list made once after the loop"])


if __name__ == "__main__":
    unittest.main()
