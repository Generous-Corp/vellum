"""The Skia provider's export list is one build rule, however many Skia units contribute archives."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

MIRROR = Path(__file__).resolve().parent


def configure(calls: str) -> subprocess.CompletedProcess:
    """Configure a scratch project that calls vellum_mirror_windows_export_def as `calls` says."""
    root = Path(tempfile.mkdtemp(prefix="provider-def-", dir=MIRROR.parent.parent / "build" if
                                 (MIRROR.parent.parent / "build").is_dir() else None))
    try:
        (root / "tools" / "mirror").mkdir(parents=True)
        (root / "tools" / "mirror" / "windows_exports.py").write_text("", encoding="utf-8")
        (root / "a.cpp").write_text("int a() { return 1; }\n", encoding="utf-8")
        (root / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.25)\nproject(t CXX)\n"
            f'include("{(MIRROR / "VellumWindowsExports.cmake").as_posix()}")\n'
            "set(Python3_EXECUTABLE python3)\nset(VELLUM_DUMPBIN dumpbin CACHE FILEPATH \"\")\n"
            "add_library(a STATIC a.cpp)\nadd_library(b STATIC a.cpp)\nadd_library(c STATIC a.cpp)\n"
            "add_library(provider SHARED a.cpp)\n" + calls, encoding="utf-8")
        return subprocess.run(["cmake", "-S", str(root), "-B", str(root / "out")],
                              capture_output=True, text=True, check=False)
    finally:
        shutil.rmtree(root, ignore_errors=True)


@unittest.skipUnless(shutil.which("cmake"), "cmake is required")
class ProviderExportDefTest(unittest.TestCase):
    def test_two_skia_units_share_one_provider_export_rule(self) -> None:
        # The provider's archives are collected across units, then listed once.
        result = configure(
            "set(all)\nlist(APPEND all a b)\nlist(APPEND all b c)\nlist(REMOVE_DUPLICATES all)\n"
            "vellum_mirror_windows_export_def(provider provider ${all})\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_rule_per_unit_is_refused_by_cmake(self) -> None:
        # Control: the first repair called the function once per Skia unit.
        result = configure(
            "vellum_mirror_windows_export_def(provider provider a b)\n"
            "vellum_mirror_windows_export_def(provider provider b c)\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already has a custom rule", result.stderr)


if __name__ == "__main__":
    unittest.main()
