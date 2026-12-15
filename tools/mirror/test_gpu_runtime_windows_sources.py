"""The gpu-runtime sources must compile on Windows as well as on POSIX hosts."""

from __future__ import annotations

import re
import unittest
from pathlib import Path, PurePath, PureWindowsPath

REPO = Path(__file__).resolve().parent.parent.parent
GPU_RUNTIME = REPO / "gpu-runtime"
# Built only under if(APPLE) in gpu-runtime/CMakeLists.txt (it dlopens a module).
APPLE_ONLY_SOURCES = {"gpu-runtime/tests/device_release_unload_test.cpp"}
POSIX_ONLY_HEADERS = re.compile(r"^\s*#\s*include\s*<(unistd|sys/[a-z_]+|pthread|dlfcn|poll)\.h>", re.M)


def repo_relative(path: PurePath, root: PurePath) -> str:
    """The repo-relative path with forward slashes, whatever the host's path flavour."""
    return path.relative_to(root).as_posix()


def posix_only_includes(text: str) -> list[str]:
    """Includes of POSIX-only headers that sit outside any #if block."""
    found, depth = [], 0
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"#\s*if", stripped):
            depth += 1
        elif re.match(r"#\s*endif", stripped):
            depth -= 1
        elif depth == 0 and POSIX_ONLY_HEADERS.match(line):
            found.append(stripped)
    return found


class GpuRuntimeWindowsSourcesTest(unittest.TestCase):
    def test_no_source_includes_a_posix_only_header_unguarded(self) -> None:
        offenders = {
            repo_relative(path, REPO): posix_only_includes(path.read_text(encoding="utf-8"))
            for path in sorted(GPU_RUNTIME.rglob("*.cpp"))
            if repo_relative(path, REPO) not in APPLE_ONLY_SOURCES
        }
        self.assertEqual({k: v for k, v in offenders.items() if v}, {})

    def test_the_apple_only_exclusion_matches_under_windows_path_semantics(self) -> None:
        root = PureWindowsPath("C:/repo")
        unload = root / "gpu-runtime" / "tests" / "device_release_unload_test.cpp"
        self.assertIn(repo_relative(unload, root), APPLE_ONLY_SOURCES)
        # Control: str() of a Windows path has backslashes and would not match.
        self.assertNotIn(str(unload.relative_to(root)), APPLE_ONLY_SOURCES)

    def test_the_posix_check_flags_an_unguarded_include(self) -> None:
        # Control: the check reports what it is meant to report.
        self.assertEqual(posix_only_includes("#include <unistd.h>\n"), ["#include <unistd.h>"])
        self.assertEqual(posix_only_includes("#ifndef _WIN32\n#include <unistd.h>\n#endif\n"), [])

    def test_a_source_calling_a_posix_only_function_includes_its_header(self) -> None:
        # _exit comes from <unistd.h>: dropping the include breaks the build where it is a call.
        for path in sorted(GPU_RUNTIME.rglob("*.cpp")):
            text = path.read_text(encoding="utf-8")
            if re.search(r"(?<![\w:])_exit\(", text) and "<unistd.h>" not in text:
                self.fail(f"{path.relative_to(REPO)} calls _exit without <unistd.h>; use std::_Exit")

    def test_a_source_that_calls_setenv_defines_a_windows_shim(self) -> None:
        # MSVC has no setenv/unsetenv.
        for path in sorted(GPU_RUNTIME.rglob("*.cpp")):
            text = path.read_text(encoding="utf-8")
            if re.search(r"(?<![\w:])(?:setenv|unsetenv)\(", text) and "_putenv_s" not in text:
                self.fail(f"{path.relative_to(REPO)} calls setenv without a Windows shim")

    def test_the_dawn_target_links_the_windows_libraries_dawn_d3d12_needs(self) -> None:
        text = (GPU_RUNTIME / "cmake" / "GpuRuntimeDawn.cmake").read_text(encoding="utf-8")
        branch = re.search(r"elseif\(WIN32\)(.*?)endif\(\)", text, re.S)
        self.assertIsNotNone(branch, "no WIN32 link branch on the Dawn target")
        self.assertRegex(branch.group(1), r"INTERFACE_LINK_LIBRARIES\s+dxguid onecore")

    def test_the_windows_surface_names_the_wide_module_call_and_includes_windows_h(self) -> None:
        text = (GPU_RUNTIME / "src" / "gpu_surface_dawn.cpp").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"\bGetModuleHandle\(")
        self.assertIn("GetModuleHandleW(nullptr)", text)
        self.assertRegex(text, r"#include <windows\.h>")


if __name__ == "__main__":
    unittest.main()
