"""The Windows build copies Skia's icudtl.dat beside the executables that segment text."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
MODULE = (ROOT / "cmake" / "VellumWindowsIcuData.cmake").as_posix()
SKIA = (ROOT / "cmake" / "VellumSkiaDawn.cmake").read_text(encoding="utf-8")


def configure_and_build(layout: dict[str, str], include: bool = True) -> tuple[subprocess.CompletedProcess, Path]:
    work = Path(tempfile.mkdtemp(prefix="icu-stage-"))
    skia = work / "skia"
    for name, content in layout.items():
        (skia / name).parent.mkdir(parents=True, exist_ok=True)
        (skia / name).write_text(content, encoding="utf-8")
    (work / "a.cpp").write_text("int a() { return 1; }\n", encoding="utf-8")
    use = f'include("{MODULE}")\nvellum_windows_icu_data_stage("{skia.as_posix()}" icu-data anchor)\n' if include else ""
    (work / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.25)\nproject(t CXX)\nadd_library(anchor STATIC a.cpp)\n" + use,
        encoding="utf-8")
    done = subprocess.run(["cmake", "-S", str(work), "-B", str(work / "out")], capture_output=True, text=True)
    if done.returncode == 0:
        subprocess.run(["cmake", "--build", str(work / "out"), "--target", "icu-data"],
                       capture_output=True, text=True)
    return done, work


@unittest.skipUnless(shutil.which("cmake"), "needs cmake")
class IcuDataStagingTest(unittest.TestCase):
    def staged(self, work: Path) -> list[Path]:
        return list((work / "out").rglob("icudtl.dat"))

    def test_the_file_lands_beside_the_anchor_target(self) -> None:
        done, work = configure_and_build({"build/share/icudtl.dat": "ICU"})
        try:
            self.assertEqual(done.returncode, 0, done.stderr)
            found = self.staged(work)
            self.assertEqual([p.read_text(encoding="utf-8") for p in found], ["ICU"])
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_an_install_puts_the_file_in_the_package_bin_directory(self) -> None:
        done, work = configure_and_build({"build/share/icudtl.dat": "ICU"})
        try:
            self.assertEqual(done.returncode, 0, done.stderr)
            subprocess.run(["cmake", "--install", str(work / "out"), "--prefix", str(work / "sdk")],
                           capture_output=True, text=True, check=True)
            self.assertEqual((work / "sdk" / "bin" / "icudtl.dat").read_text(encoding="utf-8"), "ICU")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_an_archive_without_the_file_stops_configure(self) -> None:
        done, work = configure_and_build({"build/share/other.dat": "x"})
        try:
            self.assertNotEqual(done.returncode, 0)
            # CMake wraps a message at a column, so the path's length moves the break.
            self.assertIn("carries no icudtl.dat", " ".join(done.stderr.split()))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_control_without_the_staging_call_nothing_is_copied(self) -> None:
        done, work = configure_and_build({"build/share/icudtl.dat": "ICU"}, include=False)
        try:
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(self.staged(work), [])
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_the_windows_skia_build_calls_the_staging(self) -> None:
        start = SKIA.index("if(CMAKE_SYSTEM_NAME STREQUAL \"Windows\")\n    include(\"${CMAKE_CURRENT_LIST_DIR}/VellumWindowsIcuData.cmake\")")
        self.assertIn("vellum_windows_icu_data_stage(", SKIA[start:start + 400])
        self.assertIn("vellum-skia-dawn-provider", SKIA[start:start + 400])


LAYOUT = ROOT / "cmake" / "VellumWindowsRuntimeLayout.cmake"


@unittest.skipUnless(shutil.which("cmake"), "needs cmake")
class RuntimeLayoutTest(unittest.TestCase):
    def output_directory(self, preset: str, windows: bool) -> str:
        work = Path(tempfile.mkdtemp(prefix="layout-"))
        try:
            script = (f"set(WIN32 {'1' if windows else '0'})\nset(CMAKE_BINARY_DIR /bin-root)\n{preset}\n"
                      f'include("{LAYOUT.as_posix()}")\n'
                      'if(DEFINED CMAKE_RUNTIME_OUTPUT_DIRECTORY)\n  message("DIR=${CMAKE_RUNTIME_OUTPUT_DIRECTORY}")\n'
                      'else()\n  message("DIR=UNSET")\nendif()\n')
            (work / "check.cmake").write_text(script, encoding="utf-8")
            done = subprocess.run(["cmake", "-P", str(work / "check.cmake")], capture_output=True, text=True, check=True)
            return (done.stderr + done.stdout).split("DIR=")[1].split()[0]
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_windows_builds_everything_into_one_directory(self) -> None:
        self.assertEqual(self.output_directory("", True), "/bin-root/bin")

    def test_a_caller_choice_is_kept(self) -> None:
        self.assertEqual(self.output_directory("set(CMAKE_RUNTIME_OUTPUT_DIRECTORY /mine)", True), "/mine")

    def test_other_systems_are_left_alone(self) -> None:
        self.assertEqual(self.output_directory("", False), "UNSET")

    def test_the_root_project_includes_the_layout(self) -> None:
        root = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn("include(cmake/VellumWindowsRuntimeLayout.cmake)", root)
        self.assertLess(root.index("VellumWindowsRuntimeLayout.cmake"), root.index("\nadd_subdirectory("))


if __name__ == "__main__":
    unittest.main()
