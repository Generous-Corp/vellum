"""The Windows build uses the static MSVC runtime the locked Skia and Dawn archives were built with.

The runtime default lives in cmake/VellumMsvcRuntime.cmake. The tests configure small
projects that include it, so they check the runtime a target gets, not the text of a file.
MSVC is faked with a normal variable: CMake copies CMAKE_MSVC_RUNTIME_LIBRARY into a
target's MSVC_RUNTIME_LIBRARY property at creation on any host.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
STATIC = "MultiThreaded$<$<CONFIG:Debug>:Debug>"
CMAKE = shutil.which("cmake")

PARENT = """\
cmake_minimum_required(VERSION 3.24)
project(Parent LANGUAGES CXX)
set(MSVC ON)
{caller}
file(WRITE "${{CMAKE_BINARY_DIR}}/empty.cpp" "")
add_library(parent_before STATIC "${{CMAKE_BINARY_DIR}}/empty.cpp")
add_subdirectory(vellum_like)
add_library(parent_after STATIC "${{CMAKE_BINARY_DIR}}/empty.cpp")
foreach(target parent_before vellum_target parent_after)
    get_target_property(runtime ${{target}} MSVC_RUNTIME_LIBRARY)
    message(STATUS "RUNTIME ${{target}}=[${{runtime}}]")
endforeach()
"""

VELLUM_LIKE = """\
include("${{RUNTIME_FILE}}")
add_library(vellum_target STATIC "${{CMAKE_BINARY_DIR}}/empty.cpp")
"""


def runtimes(runtime_file: Path, caller: str = "") -> dict[str, str]:
    """Configure a parent project that adds a Vellum-like subdirectory; return each target's runtime."""
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "vellum_like").mkdir()
        (root / "CMakeLists.txt").write_text(PARENT.format(caller=caller), encoding="utf-8")
        (root / "vellum_like" / "CMakeLists.txt").write_text(VELLUM_LIKE.format(), encoding="utf-8")
        done = subprocess.run(
            [CMAKE, "-S", str(root), "-B", str(root / "build"), f"-DRUNTIME_FILE={runtime_file}"],
            capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise AssertionError(f"configure failed:\n{done.stdout}\n{done.stderr}")
        found = dict(re.findall(r"RUNTIME (\w+)=\[(.*)\]", done.stdout))
        # An unset property reads back as "runtime-NOTFOUND".
        return {name: "" if value.endswith("-NOTFOUND") else value for name, value in found.items()}


def strip_cmake_comments(text: str) -> str:
    text = re.sub(r"#\[(=*)\[.*?\]\1\]", "", text, flags=re.S)
    return re.sub(r"#[^\n]*", "", text)


def top_level_commands(text: str) -> list[tuple[str, str, int]]:
    """(command, arguments, if-depth) for each command of a CMake file, comments removed."""
    depth, found = 0, []
    for match in re.finditer(r"^[ \t]*([A-Za-z_]\w*)[ \t]*\(([^)]*)\)", strip_cmake_comments(text), re.M):
        name = match.group(1).lower()
        if name in {"endif", "endforeach", "endfunction", "endmacro", "endwhile", "endblock"}:
            depth -= 1
        found.append((name, match.group(2).strip(), depth))
        if name in {"if", "foreach", "function", "macro", "while", "block"}:
            depth += 1
    return found


class WindowsMsvcRuntimeTest(unittest.TestCase):
    runtime_file = REPO / "cmake" / "VellumMsvcRuntime.cmake"

    @classmethod
    def setUpClass(cls) -> None:
        # A missing cmake fails the suite: skipping would let the runtime default go unchecked.
        if not CMAKE:
            raise AssertionError("cmake is required to check the MSVC runtime default")

    def test_vellum_targets_get_the_static_runtime(self) -> None:
        self.assertEqual(runtimes(self.runtime_file)["vellum_target"], STATIC)

    def test_a_parent_project_keeps_its_own_runtime(self) -> None:
        # The default is directory scoped: parent targets, made before or after the
        # subdirectory, are untouched.
        seen = runtimes(self.runtime_file)
        self.assertEqual(seen["parent_before"], "")
        self.assertEqual(seen["parent_after"], "")

    def test_a_runtime_the_caller_chose_is_respected(self) -> None:
        seen = runtimes(self.runtime_file, "set(CMAKE_MSVC_RUNTIME_LIBRARY MultiThreadedDLL)")
        self.assertEqual(seen["vellum_target"], "MultiThreadedDLL")
        self.assertEqual(seen["parent_after"], "MultiThreadedDLL")

    def test_the_checks_notice_a_default_that_is_missing_or_leaks(self) -> None:
        # Controls: with the assignment disabled the target keeps /MD, and with a CACHE
        # assignment (the earlier form) a parent target created later is switched too.
        source = self.runtime_file.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as temporary:
            disabled = Path(temporary) / "disabled.cmake"
            disabled.write_text(source.replace("if(MSVC AND", "if(FALSE AND", 1), encoding="utf-8")
            self.assertEqual(runtimes(disabled)["vellum_target"], "")
            leaking = Path(temporary) / "leaking.cmake"
            leaking.write_text(
                source.replace(f'"{STATIC}")', f'"{STATIC}" CACHE STRING "")', 1), encoding="utf-8")
            self.assertEqual(runtimes(leaking)["parent_after"], STATIC)

    def test_the_top_level_build_includes_the_default_before_any_target(self) -> None:
        commands = top_level_commands((REPO / "CMakeLists.txt").read_text(encoding="utf-8"))
        position = next((i for i, (name, args, depth) in enumerate(commands)
                         if name == "include" and args == "cmake/VellumMsvcRuntime.cmake"), None)
        self.assertIsNotNone(position, "CMakeLists.txt does not include the runtime default")
        self.assertEqual(commands[position][2], 0, "the include sits inside a conditional or loop")
        first_target = next((i for i, (name, _, _) in enumerate(commands)
                             if name in {"add_subdirectory", "add_library", "add_executable"}), None)
        self.assertTrue(first_target is None or position < first_target)

    def test_the_check_of_the_top_level_build_refuses_a_disabled_include(self) -> None:
        guarded = "project(X)\nif(FALSE)\n  include(cmake/VellumMsvcRuntime.cmake)\nendif()\n"
        commented = "project(X)\n# include(cmake/VellumMsvcRuntime.cmake)\n"
        for text in (guarded, commented):
            commands = top_level_commands(text)
            hits = [d for name, args, d in commands
                    if name == "include" and args == "cmake/VellumMsvcRuntime.cmake"]
            self.assertTrue(not hits or hits[0] != 0)

    def test_the_locked_dawn_archive_is_the_static_runtime_prebuilt(self) -> None:
        # The policy exists for this archive: if the lock stops naming it, revisit the runtime.
        self.assertIn("dawn_combined", (REPO / "cmake" / "VellumSkiaDawn.cmake").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
