"""The installed package hands consumers the library's runtime without changing anyone's default."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
TEMPLATE = (ROOT / "cmake" / "VellumConfig.cmake.in").read_text(encoding="utf-8")
BLOCK = TEMPLATE.split("# BEGIN msvc-runtime\n", 1)[1].split("# END msvc-runtime", 1)[0]
BUILT_WITH = "MultiThreaded$<$<CONFIG:Debug>:Debug>"
STATIC = "MultiThreaded"
CONSUMERS = ("apps/minimal-scene", "foundation/tests/value/install_consumer",
             "graphics/tests/legacy_install_consumer", "tools/mirror/value-consumer")


def configure(block: str, body: str, msvc: bool = True, debug_libraries: bool = False) -> dict[str, str]:
    """Run the package block and a consumer body in a project; return what the body printed as KEY=VALUE."""
    work = Path(tempfile.mkdtemp(prefix="msvc-runtime-"))
    try:
        rendered = block.replace("@VELLUM_PACKAGE_MSVC_RUNTIME_LIBRARY@", BUILT_WITH)
        if debug_libraries:
            (work / "VellumTargets-debug.cmake").touch()
        (work / "a.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")
        (work / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.25)\nproject(t CXX)\n"
            f"set(MSVC {'1' if msvc else '0'})\n"
            "add_executable(before a.cpp)\n" + rendered +
            "add_executable(after a.cpp)\nadd_executable(linked a.cpp)\n" + body, encoding="utf-8")
        done = subprocess.run(["cmake", "-S", str(work), "-B", str(work / "out")],
                              capture_output=True, text=True, check=True)
        return dict(re.findall(r"^(\w+)=(.*)$", done.stdout + done.stderr, re.M))
    finally:
        shutil.rmtree(work, ignore_errors=True)


PRINT = ('foreach(t before after linked)\n  get_target_property(v ${t} MSVC_RUNTIME_LIBRARY)\n'
         '  message("${t}=${v}")\nendforeach()\nmessage("DEFAULT=${CMAKE_MSVC_RUNTIME_LIBRARY}")\n')


@unittest.skipUnless(shutil.which("cmake"), "needs cmake")
class MsvcRuntimeBlockTest(unittest.TestCase):
    def test_importing_the_package_changes_no_defaults(self) -> None:
        seen = configure(BLOCK, PRINT)
        self.assertEqual(seen["DEFAULT"], "")
        for name in ("before", "after", "linked"):
            self.assertNotEqual(seen[name], STATIC, name)

    def test_the_function_applies_the_runtime_to_the_named_targets_only(self) -> None:
        seen = configure(BLOCK, "vellum_use_msvc_runtime(linked)\n" + PRINT)
        self.assertEqual(seen["linked"], STATIC)
        self.assertNotEqual(seen["before"], STATIC)
        self.assertNotEqual(seen["after"], STATIC)

    def test_a_debug_consumer_gets_the_debug_runtime_only_from_a_package_with_debug_libraries(self) -> None:
        # The SDK has release libraries alone. With the debug runtime a consumer's Debug build
        # does not match them: it fails to link, or runs with two C++ runtimes that disagree.
        body = "vellum_use_msvc_runtime(linked)\n" + PRINT + 'message("STATED=${Vellum_MSVC_RUNTIME_LIBRARY}")\n'
        for debug_libraries, runtime in ((False, "MultiThreaded"), (True, BUILT_WITH)):
            with self.subTest(debug_libraries=debug_libraries):
                seen = configure(BLOCK, body, debug_libraries=debug_libraries)
                self.assertEqual((seen["linked"], seen["STATED"]), (runtime, runtime))

    def test_the_function_does_nothing_off_msvc(self) -> None:
        seen = configure(BLOCK, "vellum_use_msvc_runtime(linked)\n" + PRINT, msvc=False)
        self.assertNotEqual(seen["linked"], STATIC)

    def test_control_without_the_block_the_function_does_not_exist(self) -> None:
        with self.assertRaises(subprocess.CalledProcessError):
            configure("", "vellum_use_msvc_runtime(linked)\n")

    def test_a_package_without_the_helper_still_configures_the_consumer_guard(self) -> None:
        # A stub package from before the helper: the guarded call must be skipped, not fail.
        seen = configure("", "if(COMMAND vellum_use_msvc_runtime)\n  vellum_use_msvc_runtime(linked)\nendif()\n" + PRINT)
        self.assertEqual(seen["DEFAULT"], "")
        self.assertNotEqual(seen["linked"], STATIC)

    def test_the_guarded_call_applies_with_the_current_package(self) -> None:
        seen = configure(BLOCK, "if(COMMAND vellum_use_msvc_runtime)\n  vellum_use_msvc_runtime(linked)\nendif()\n" + PRINT)
        self.assertEqual(seen["linked"], STATIC)

    def test_the_runtime_survives_an_import_inside_a_function(self) -> None:
        body = ("vellum_use_msvc_runtime(linked)\n" + PRINT)
        # The function and its variable live in the wrapper; the helper is defined there too,
        # so call it in the wrapper after the import and read the property it set.
        seen = configure(BLOCK, "function(wrapper)\n  # variable gone after return\nendfunction()\nwrapper()\nunset(Vellum_MSVC_RUNTIME_LIBRARY)\n" + body)
        self.assertEqual(seen["linked"], STATIC)

    def test_the_root_project_fills_the_placeholder(self) -> None:
        cmake = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn('set(VELLUM_PACKAGE_MSVC_RUNTIME_LIBRARY "${CMAKE_MSVC_RUNTIME_LIBRARY}")', cmake)

    def test_every_installed_package_consumer_applies_it_to_its_executable(self) -> None:
        for directory in CONSUMERS:
            with self.subTest(directory):
                text = (ROOT / directory / "CMakeLists.txt").read_text(encoding="utf-8")
                executable = re.search(r"add_executable\((\S+)", text).group(1)
                self.assertIn(f"if(COMMAND vellum_use_msvc_runtime)\n  vellum_use_msvc_runtime({executable})\nendif()", text)
                self.assertLess(text.index("find_package(Vellum"), text.index("vellum_use_msvc_runtime("))


if __name__ == "__main__":
    unittest.main()
