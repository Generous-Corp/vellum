"""The installed package config must give a consumer the runtime the libraries use."""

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
STATIC = "MultiThreaded$<$<CONFIG:Debug>:Debug>"


def runtime_after(block: str, preset: str, msvc: bool = True) -> str:
    """Run the block under cmake -P and return CMAKE_MSVC_RUNTIME_LIBRARY (or UNSET)."""
    work = Path(tempfile.mkdtemp(prefix="msvc-runtime-"))
    try:
        rendered = block.replace("@VELLUM_PACKAGE_MSVC_RUNTIME_LIBRARY@", STATIC)
        script = (f"set(MSVC {'1' if msvc else '0'})\n{preset}\n{rendered}\n"
                  'if(DEFINED CMAKE_MSVC_RUNTIME_LIBRARY)\n  message("RESULT=${CMAKE_MSVC_RUNTIME_LIBRARY}")\n'
                  'else()\n  message("RESULT=UNSET")\nendif()\n')
        path = work / "check.cmake"
        path.write_text(script, encoding="utf-8")
        done = subprocess.run(["cmake", "-P", str(path)], capture_output=True, text=True, check=True)
        return re.search(r"RESULT=(.*)", done.stderr + done.stdout).group(1).strip()
    finally:
        shutil.rmtree(work, ignore_errors=True)


@unittest.skipUnless(shutil.which("cmake"), "needs cmake")
class MsvcRuntimeBlockTest(unittest.TestCase):
    def test_a_consumer_without_a_choice_gets_the_library_runtime(self) -> None:
        self.assertEqual(runtime_after(BLOCK, ""), STATIC)

    def test_a_consumer_choice_is_kept(self) -> None:
        self.assertEqual(runtime_after(BLOCK, "set(CMAKE_MSVC_RUNTIME_LIBRARY MultiThreadedDLL)"), "MultiThreadedDLL")

    def test_other_compilers_are_left_alone(self) -> None:
        self.assertEqual(runtime_after(BLOCK, "", msvc=False), "UNSET")

    def test_control_without_the_block_the_consumer_stays_unset(self) -> None:
        self.assertEqual(runtime_after("", ""), "UNSET")

    def test_the_root_project_fills_the_placeholder(self) -> None:
        cmake = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn('set(VELLUM_PACKAGE_MSVC_RUNTIME_LIBRARY "${CMAKE_MSVC_RUNTIME_LIBRARY}")', cmake)


if __name__ == "__main__":
    unittest.main()
