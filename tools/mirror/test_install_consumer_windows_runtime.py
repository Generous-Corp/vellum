"""The installed package copies the DLLs and ICU data an executable loads beside it on Windows."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
TEMPLATE = (ROOT / "cmake" / "VellumConfig.cmake.in").read_text(encoding="utf-8")
BLOCK = TEMPLATE.split("# BEGIN windows-runtime\n", 1)[1].split("# END windows-runtime", 1)[0]
CONSUMERS = ("apps/minimal-scene", "graphics/tests/legacy_install_consumer",
             "tools/mirror/js-bytecode-consumer")


def build(system: str = "Windows", icu: bool = True, call: bool = True) -> dict[str, str]:
    """Build an executable with the package block, as `system`; return the files beside it."""
    work = Path(tempfile.mkdtemp(prefix="windows-runtime-"))
    try:
        (work / "sdk").mkdir()
        if icu:
            (work / "sdk" / "icudtl.dat").write_text("ICU", encoding="utf-8")
        (work / "a.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")
        (work / "engine.dll").write_text("DLL", encoding="utf-8")
        # TARGET_RUNTIME_DLLS lists DLLs only in a Windows build, so elsewhere the
        # rule is checked with one stand-in path in its place.
        block = BLOCK.replace("@PACKAGE_CMAKE_INSTALL_BINDIR@", (work / "sdk").as_posix())
        block = block.replace("$<TARGET_RUNTIME_DLLS:${_vellum_target}>", (work / "engine.dll").as_posix())
        (work / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.25)\nproject(t CXX)\nadd_executable(app a.cpp)\n"
            "set_target_properties(app PROPERTIES RUNTIME_OUTPUT_DIRECTORY $<1:${CMAKE_BINARY_DIR}/app-dir>)\n"
            + block + f"set(CMAKE_SYSTEM_NAME {system})\n"
            + ("vellum_copy_windows_runtime(app)\n" if call else ""), encoding="utf-8")
        for command in (["cmake", "-S", str(work), "-B", str(work / "out")],
                        ["cmake", "--build", str(work / "out")]):
            done = subprocess.run(command, capture_output=True, text=True)
            if done.returncode != 0:
                raise AssertionError(done.stdout + done.stderr)
        found = {path.name: path for path in (work / "out" / "app-dir").iterdir()}
        return {name: path.read_text(encoding="utf-8") for name, path in found.items()
                if name.endswith((".dll", ".dat"))}
    finally:
        shutil.rmtree(work, ignore_errors=True)


@unittest.skipUnless(shutil.which("cmake"), "needs cmake")
class WindowsRuntimeBlockTest(unittest.TestCase):
    def test_the_dlls_and_icu_data_land_beside_the_executable(self) -> None:
        self.assertEqual(build(), {"engine.dll": "DLL", "icudtl.dat": "ICU"})

    def test_a_package_without_icu_data_copies_the_dlls_alone(self) -> None:
        self.assertEqual(build(icu=False), {"engine.dll": "DLL"})

    def test_other_systems_copy_nothing(self) -> None:
        self.assertEqual(build(system="Linux"), {})

    def test_control_without_the_call_nothing_is_copied(self) -> None:
        self.assertEqual(build(call=False), {})

    def test_the_rule_asks_cmake_for_the_dlls_the_target_loads(self) -> None:
        self.assertIn('"$<TARGET_RUNTIME_DLLS:${_vellum_target}>"', BLOCK)
        self.assertIn("COMMAND_EXPAND_LISTS", BLOCK)

    def test_the_root_project_fills_the_placeholder(self) -> None:
        cmake = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertRegex(cmake, r"PATH_VARS [^)]*CMAKE_INSTALL_BINDIR")

    def test_every_consumer_that_loads_a_vellum_dll_calls_it(self) -> None:
        for directory in CONSUMERS:
            with self.subTest(directory):
                text = (ROOT / directory / "CMakeLists.txt").read_text(encoding="utf-8")
                executable = re.search(r"add_executable\((\S+)", text).group(1)
                self.assertIn(f"vellum_copy_windows_runtime({executable})", text)


class NestedInstallConsumerTest(unittest.TestCase):
    def test_the_inner_ctest_names_the_configuration(self) -> None:
        # Visual Studio trees register no test for a ctest run without -C.
        text = (ROOT / "cmake" / "RunNestedInstallConsumer.cmake").read_text(encoding="utf-8")
        self.assertIn('list(APPEND _ctest_config_args -C "${TEST_CONFIG}")', text)
        run = text[text.index('COMMAND "${CMAKE_CTEST_COMMAND}"'):]
        self.assertIn("${_ctest_config_args}", run[:run.index("RESULT_VARIABLE")])


if __name__ == "__main__":
    unittest.main()
