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


_DIRECTIVE = re.compile(r"^\s*#\s*(ifdef|ifndef|if|elif|else|endif)\b(.*)$")
# Conditions whose true arm provably excludes Windows. Anything else counts as Windows-active.
_EXCLUDES_WINDOWS = (
    re.compile(r"!\s*defined\s*\(\s*_WIN32\s*\)|!\s*defined\s+_WIN32"),
    re.compile(r"defined\s*\(\s*(?:__APPLE__|__linux__)\s*\)|defined\s+(?:__APPLE__|__linux__)"),
)
_IS_WINDOWS = re.compile(r"defined\s*\(\s*_WIN32\s*\)|defined\s+_WIN32")


def _clean(rest: str) -> str:
    rest = re.sub(r"/\*.*?\*/", "", rest)
    return rest.split("//", 1)[0].strip()


def _excludes_windows(kind: str, rest: str) -> bool:
    """True only when the true arm of this condition provably never compiles on Windows."""
    rest = _clean(rest)
    if kind == "ifndef":
        return rest == "_WIN32"
    if kind == "ifdef":
        return rest in ("__APPLE__", "__linux__")
    return any(pattern.fullmatch(rest) for pattern in _EXCLUDES_WINDOWS)


def _is_windows(kind: str, rest: str) -> bool:
    """True when the true arm is exactly the Windows branch, so its #else excludes Windows."""
    rest = _clean(rest)
    return rest == "_WIN32" if kind == "ifdef" else kind == "if" and _IS_WINDOWS.fullmatch(rest) is not None


def posix_only_includes(text: str) -> list[str]:
    """Includes of POSIX-only headers in any branch MSVC can compile.

    Each open conditional keeps whether its current arm excludes Windows. An include is exempt
    only when some enclosing arm provably excludes Windows; every unknown condition is treated
    as Windows-active, so the check fails closed.
    """
    found: list[str] = []
    stack: list[list[bool]] = []  # per frame: [current arm excludes Windows, #else excludes Windows]
    for line in text.splitlines():
        directive = _DIRECTIVE.match(line)
        if directive:
            kind, rest = directive.groups()
            if kind in ("if", "ifdef", "ifndef"):
                stack.append([_excludes_windows(kind, rest), _is_windows(kind, rest)])
            elif kind == "elif" and stack:
                stack[-1][0] = _excludes_windows("if", rest)
            elif kind == "else" and stack:
                stack[-1][0] = stack[-1][1]
            elif kind == "endif" and stack:
                stack.pop()
        elif POSIX_ONLY_HEADERS.match(line) and not any(frame[0] for frame in stack):
            found.append(line.strip())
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

    def test_the_posix_check_exempts_only_branches_that_exclude_windows(self) -> None:
        inc = "#include <unistd.h>\n"
        for name, src in {
            "ifndef": f"#ifndef _WIN32\n{inc}#endif\n",
            "if !defined": f"#if !defined(_WIN32)\n{inc}#endif\n",
            "ifdef apple": f"#ifdef __APPLE__\n{inc}#endif\n",
            "ifdef linux": f"#ifdef __linux__\n{inc}#endif\n",
            "else of ifdef win": f"#ifdef _WIN32\n#else\n{inc}#endif\n",
            "else of if defined win": f"#if defined(_WIN32)\n#else\n{inc}#endif\n",
            "nested under apple": f"#ifdef __APPLE__\n#if FOO\n{inc}#endif\n#endif\n",
            "elif apple": f"#ifdef _WIN32\n#elif defined(__APPLE__)\n{inc}#endif\n",
            "trailing comment": f"#ifndef _WIN32 // posix\n{inc}#endif\n",
        }.items():
            with self.subTest(name):
                self.assertEqual(posix_only_includes(src), [])

    def test_the_posix_check_flags_includes_that_windows_compiles(self) -> None:
        inc = "#include <unistd.h>\n"
        for name, src in {
            "ifdef win": f"#ifdef _WIN32\n{inc}#endif\n",
            "else of ifndef win": f"#ifndef _WIN32\n#else\n{inc}#endif\n",
            "if defined win": f"#if defined(_WIN32)\n{inc}#endif\n",
            "else of ifdef apple": f"#ifdef __APPLE__\n#else\n{inc}#endif\n",
            "unknown condition": f"#if FOO\n{inc}#endif\n",
            "mixed condition": f"#if defined(__APPLE__) || defined(_WIN32)\n{inc}#endif\n",
            "nested win in posix": f"#ifndef _WIN32\n#endif\n#ifdef _WIN32\n#ifdef __APPLE__\n#endif\n{inc}#endif\n",
            "after endif of apple": f"#ifdef __APPLE__\n#endif\n{inc}",
            "elif unknown": f"#ifndef _WIN32\n#elif FOO\n{inc}#endif\n",
            "else after elif apple": f"#ifdef __APPLE__\n#elif defined(__linux__)\n#else\n{inc}#endif\n",
            "else of ifndef under apple": f"#ifdef __APPLE__\n#endif\n#ifndef _WIN32\n#else\n{inc}#endif\n",
        }.items():
            with self.subTest(name):
                self.assertEqual(posix_only_includes(src), ["#include <unistd.h>"])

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
