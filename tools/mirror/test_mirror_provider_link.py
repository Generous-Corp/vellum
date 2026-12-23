"""The Skia provider names each unit archive once, however many units need it."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

FUNCTIONS = (Path(__file__).resolve().parent / "VellumProviderLink.cmake").as_posix()


def link_list(body: str) -> str:
    """Configure a provider that runs `body` and return the libraries declared on it.

    The declared list is the same on every host. The macOS link command is not
    evidence: CMake drops repeated archives there, while GNU ld receives them all.
    """
    with tempfile.TemporaryDirectory(prefix="provider-link-") as temporary:
        root = Path(temporary)
        (root / "a.cpp").write_text("int a() { return 1; }\n", encoding="utf-8")
        (root / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.25)\nproject(t CXX)\n"
            f'include("{FUNCTIONS}")\n'
            "foreach(n canvas render view)\n  add_library(${n} STATIC a.cpp)\nendforeach()\n"
            "add_library(provider SHARED a.cpp)\n" + body +
            "get_target_property(declared provider LINK_LIBRARIES)\n"
            'file(WRITE "${CMAKE_BINARY_DIR}/declared.txt" "${declared}")\n', encoding="utf-8")
        result = subprocess.run(["cmake", "-G", "Unix Makefiles", "-S", str(root), "-B", str(root / "out")],
                                capture_output=True, text=True, check=False)
        if result.returncode:
            raise AssertionError(result.stderr)
        return (root / "out/declared.txt").read_text(encoding="utf-8")


def count(declared: str, archive: str) -> int:
    return len(re.findall(rf"\b{archive}\b", declared))


@unittest.skipUnless(shutil.which("cmake"), "cmake is required")
class ProviderLinkTest(unittest.TestCase):
    def test_each_archive_is_linked_once_across_units(self) -> None:
        # The lists the unit loop passes: each unit repeats the ones before it.
        declared = link_list("vellum_mirror_provider_link_whole(provider canvas)\n"
                             "vellum_mirror_provider_link_whole(provider render canvas)\n"
                             "vellum_mirror_provider_link_whole(provider view canvas render)\n")
        self.assertEqual({name: count(declared, name) for name in ("canvas", "render", "view")},
                         {"canvas": 1, "render": 1, "view": 1}, declared)

    def test_a_unit_with_nothing_new_adds_nothing(self) -> None:
        declared = link_list("vellum_mirror_provider_link_whole(provider canvas render)\n"
                             "vellum_mirror_provider_link_whole(provider render canvas canvas)\n")
        self.assertEqual((count(declared, "canvas"), count(declared, "render")), (1, 1), declared)

    def test_linking_per_unit_without_the_rule_repeats_archives(self) -> None:
        # Control: the calls this rule replaced name canvas twice.
        declared = link_list('target_link_libraries(provider PRIVATE "$<LINK_LIBRARY:WHOLE_ARCHIVE,canvas>")\n'
                             'target_link_libraries(provider PRIVATE "$<LINK_LIBRARY:WHOLE_ARCHIVE,render,canvas>")\n')
        self.assertEqual(count(declared, "canvas"), 2, declared)


if __name__ == "__main__":
    unittest.main()
