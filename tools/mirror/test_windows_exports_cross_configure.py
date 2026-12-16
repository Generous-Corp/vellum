"""Configuring the Windows mirror from a non-Windows host must not need dumpbin."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

MIRROR = Path(__file__).resolve().parent
FUNCTIONS = (MIRROR / "VellumWindowsExports.cmake").as_posix()


def configure(host_is_windows: bool, real_host_is_windows: bool = False) -> subprocess.CompletedProcess:
    root = Path(tempfile.mkdtemp(prefix="dumpbin-"))
    try:
        (root / "tools" / "mirror").mkdir(parents=True)
        (root / "tools" / "mirror" / "windows_exports.py").write_text("", encoding="utf-8")
        (root / "a.cpp").write_text("int a() { return 1; }\n", encoding="utf-8")
        pretend = f"set(CMAKE_HOST_WIN32 {'ON' if host_is_windows else 'OFF'})\n"
        (root / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.25)\nproject(t CXX)\n"
            "set(Python3_EXECUTABLE python3)\nset(CMAKE_LINKER /nonexistent/link.exe)\n" + pretend +
            "add_library(a STATIC a.cpp)\nadd_library(image SHARED a.cpp)\n"
            f'include("{FUNCTIONS}")\nvellum_mirror_windows_export_def(image image 1 a)\n',
            encoding="utf-8")
        # The cache value stands in for the machine running the test; the
        # explicit set() above must win over it in both directions.
        real = ["-DCMAKE_HOST_WIN32=ON"] if real_host_is_windows else []
        return subprocess.run(["cmake", "-S", str(root), "-B", str(root / "out")] + real,
                              capture_output=True, text=True, check=False)
    finally:
        shutil.rmtree(root, ignore_errors=True)


@unittest.skipUnless(shutil.which("cmake") and not shutil.which("dumpbin"), "needs cmake and no dumpbin")
class CrossConfigureTest(unittest.TestCase):
    def test_a_non_windows_host_configures_without_dumpbin(self) -> None:
        result = configure(host_is_windows=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_non_windows_case_ignores_a_real_windows_host(self) -> None:
        # Control: the real machine may be Windows; the fixture must not inherit it.
        result = configure(host_is_windows=False, real_host_is_windows=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_windows_host_without_dumpbin_is_refused(self) -> None:
        # Control: on a Windows host the missing tool must still stop configure.
        result = configure(host_is_windows=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dumpbin not found", result.stderr)


if __name__ == "__main__":
    unittest.main()
