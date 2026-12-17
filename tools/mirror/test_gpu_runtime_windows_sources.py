"""The gpu-runtime sources must compile on Windows as well as on POSIX hosts."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path, PurePath, PureWindowsPath

REPO = Path(__file__).resolve().parent.parent.parent
GPU_RUNTIME = REPO / "gpu-runtime"
# Only the sources the Windows target builds. The unload test dlopens a module and is built
# only under if(APPLE) in gpu-runtime/CMakeLists.txt.
APPLE_ONLY_SOURCES = {"gpu-runtime/tests/device_release_unload_test.cpp"}
# Headers MSVC does not have. A dependency list entry matches by name, found or not.
POSIX_ONLY_HEADER = re.compile(r"(?:^|/)(?:(?:unistd|pthread|dlfcn|poll)\.h|sys/[a-z_]+\.h)$")
# What the Windows build defines for gpu-runtime sources (see gpu-runtime/CMakeLists.txt).
WINDOWS_DEFINES = (
    'GPU_RUNTIME_VERSION="0"', 'GPU_RUNTIME_EXPECTED_VERSION="0"', "GPU_RUNTIME_HAS_DAWN=1",
    "GPU_RUNTIME_SKIA_MILESTONE=160", "GPU_RUNTIME_DEVICE_RELEASE_TEST_HOOKS=1",
)
INCLUDE_DIRS = (GPU_RUNTIME / "include", GPU_RUNTIME / "src")


def repo_relative(path: PurePath, root: PurePath) -> str:
    """The repo-relative path with forward slashes, whatever the host's path flavour."""
    return path.relative_to(root).as_posix()


def find_clang() -> str | None:
    return shutil.which("clang") or shutil.which("clang++")


def parse_make_dependencies(output: str) -> list[str]:
    """The prerequisites of the one rule `clang -M` prints (continuations and escaped spaces)."""
    rule = output.replace("\\\r\n", " ").replace("\\\n", " ")
    _, _, prerequisites = rule.partition(": ")
    return [name.replace("\\ ", " ") for name in re.split(r"(?<!\\)\s+", prerequisites.strip()) if name]


def windows_dependencies(source: Path, include_dirs=INCLUDE_DIRS, defines=WINDOWS_DEFINES) -> list[str]:
    """Every header the source pulls in when preprocessed for Windows.

    clang does the preprocessing, so comments, line splices, quoted includes, #elif chains and
    headers reached through repo headers are all resolved as the compiler sees them. -nostdinc
    with -MG keeps system headers in the list by name instead of failing on them. A missing
    clang or a preprocessing error fails the check: it never reports a clean tree it did not read.
    """
    clang = find_clang()
    if clang is None:
        raise AssertionError("clang is required to preprocess the Windows sources and was not found")
    command = [clang, "-x", "c++", "-std=c++20", "-target", "x86_64-pc-windows-msvc",
               "-nostdinc", "-M", "-MG"]
    command += [f"-I{directory}" for directory in include_dirs]
    command += [f"-D{define}" for define in defines] + [str(source)]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise AssertionError(f"clang could not preprocess {source} for Windows:\n{done.stderr}")
    return parse_make_dependencies(done.stdout)


def posix_only_includes(source: Path, **kwargs) -> list[str]:
    return sorted({d for d in windows_dependencies(source, **kwargs) if POSIX_ONLY_HEADER.search(d)})


_RETIRED_POSIX_INCLUDE = re.compile(r"^\s*#\s*include\s*<(unistd|sys/[a-z_]+|pthread|dlfcn|poll)\.h>")


# The line-based scanner this check replaced, kept so the controls can show it was wrong.
_RETIRED_DIRECTIVE = re.compile(r"^\s*#\s*(ifdef|ifndef|if|elif|else|endif)\b(.*)$")
# Conditions whose true arm provably excludes Windows. Anything else counts as Windows-active.
_RETIRED_EXCLUDES_WINDOWS = (
    re.compile(r"!\s*defined\s*\(\s*_WIN32\s*\)|!\s*defined\s+_WIN32"),
    re.compile(r"defined\s*\(\s*(?:__APPLE__|__linux__)\s*\)|defined\s+(?:__APPLE__|__linux__)"),
)
_RETIRED_IS_WINDOWS = re.compile(r"defined\s*\(\s*_WIN32\s*\)|defined\s+_WIN32")


def _retired_clean(rest: str) -> str:
    rest = re.sub(r"/\*.*?\*/", "", rest)
    return rest.split("//", 1)[0].strip()


def _retired_excludes_windows(kind: str, rest: str) -> bool:
    """True only when the true arm of this condition provably never compiles on Windows."""
    rest = _retired_clean(rest)
    if kind == "ifndef":
        return rest == "_WIN32"
    if kind == "ifdef":
        return rest in ("__APPLE__", "__linux__")
    return any(pattern.fullmatch(rest) for pattern in _RETIRED_EXCLUDES_WINDOWS)


def _retired_is_windows(kind: str, rest: str) -> bool:
    """True when the true arm is exactly the Windows branch, so its #else excludes Windows."""
    rest = _retired_clean(rest)
    return rest == "_WIN32" if kind == "ifdef" else kind == "if" and _RETIRED_IS_WINDOWS.fullmatch(rest) is not None


def retired_text_scan(text: str) -> list[str]:
    """Includes of POSIX-only headers in any branch MSVC can compile.

    Each open conditional keeps whether its current arm excludes Windows. An include is exempt
    only when some enclosing arm provably excludes Windows; every unknown condition is treated
    as Windows-active, so the check fails closed.
    """
    found: list[str] = []
    stack: list[list[bool]] = []  # per frame: [current arm excludes Windows, #else excludes Windows]
    for line in text.splitlines():
        directive = _RETIRED_DIRECTIVE.match(line)
        if directive:
            kind, rest = directive.groups()
            if kind in ("if", "ifdef", "ifndef"):
                stack.append([_retired_excludes_windows(kind, rest), _retired_is_windows(kind, rest)])
            elif kind == "elif" and stack:
                stack[-1][0] = _retired_excludes_windows("if", rest)
            elif kind == "else" and stack:
                stack[-1][0] = stack[-1][1]
            elif kind == "endif" and stack:
                stack.pop()
        elif _RETIRED_POSIX_INCLUDE.match(line) and not any(frame[0] for frame in stack):
            found.append(line.strip())
    return found




class GpuRuntimeWindowsSourcesTest(unittest.TestCase):
    def test_no_windows_source_reaches_a_posix_only_header(self) -> None:
        offenders = {}
        for path in sorted(GPU_RUNTIME.rglob("*.cpp")):
            if repo_relative(path, REPO) in APPLE_ONLY_SOURCES:
                continue
            found = posix_only_includes(path)
            if found:
                offenders[repo_relative(path, REPO)] = found
        self.assertEqual(offenders, {})

    def test_the_apple_only_exclusion_matches_under_windows_path_semantics(self) -> None:
        root = PureWindowsPath("C:/repo")
        unload = root / "gpu-runtime" / "tests" / "device_release_unload_test.cpp"
        self.assertIn(repo_relative(unload, root), APPLE_ONLY_SOURCES)
        # Control: str() of a Windows path has backslashes and would not match.
        self.assertNotIn(str(unload.relative_to(root)), APPLE_ONLY_SOURCES)

    def test_the_apple_only_source_really_reaches_a_posix_header(self) -> None:
        # Control: the exclusion hides a real finding, so the scan is not vacuous.
        unload = REPO / "gpu-runtime" / "tests" / "device_release_unload_test.cpp"
        self.assertTrue(posix_only_includes(unload))

    def test_the_scan_fails_closed_without_clang(self) -> None:
        with mock.patch(f"{__name__}.find_clang", return_value=None):
            with self.assertRaisesRegex(AssertionError, "clang is required"):
                posix_only_includes(REPO / "gpu-runtime" / "src" / "host_hooks.cpp")

    def test_the_scan_fails_closed_when_preprocessing_fails(self) -> None:
        with self.assertRaisesRegex(AssertionError, "could not preprocess"):
            self.scan({"main.cpp": "#error broken\n"})

    def scan(self, files: dict[str, str]) -> list[str]:
        """posix_only_includes over a fixture tree; main.cpp is the translation unit."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, text in files.items():
                (root / name).write_text(text, encoding="utf-8")
            return posix_only_includes(root / "main.cpp", include_dirs=(root,), defines=())

    def test_windows_active_includes_are_found(self) -> None:
        inc = "#include <unistd.h>\n"
        for name, src in {
            "ifdef win": f"#ifdef _WIN32\n{inc}#endif\n",
            "else of ifndef win": f"#ifndef _WIN32\n#else\n{inc}#endif\n",
            "unguarded": inc,
            "sys header": "#include <sys/mman.h>\n",
        }.items():
            with self.subTest(name):
                self.assertTrue(self.scan({"main.cpp": src}))

    def test_includes_that_exclude_windows_are_not_findings(self) -> None:
        inc = "#include <unistd.h>\n"
        for name, src in {
            "ifndef win": f"#ifndef _WIN32\n{inc}#endif\n",
            "apple": f"#ifdef __APPLE__\n{inc}#endif\n",
            "else of ifdef win": f"#ifdef _WIN32\n#else\n{inc}#endif\n",
            "commented out": f"/* {inc.strip()} */\n// {inc}",
            "windows header": "#include <windows.h>\n",
        }.items():
            with self.subTest(name):
                self.assertEqual(self.scan({"main.cpp": src}), [])

    # Each case: the compiler sees the header (or, for the chain, does not), and the retired
    # line scanner got it wrong, so the control separates the two scanners.
    HIDDEN_FROM_THE_LINE_SCANNER = {
        "directive inside a block comment": "/*\n#ifndef _WIN32\n*/\n#include <unistd.h>\n",
        "line-spliced include": "#include \\\n<unistd.h>\n",
        "line-spliced directive": "#inc\\\nlude <unistd.h>\n",
        "quoted include": '#include "unistd.h"\n',
    }

    def test_what_the_line_scanner_missed_is_found(self) -> None:
        for name, src in self.HIDDEN_FROM_THE_LINE_SCANNER.items():
            with self.subTest(name):
                self.assertEqual(retired_text_scan(src), [], "negative control: retired scan is clean")
                self.assertEqual(self.scan({"main.cpp": src}), ["unistd.h"])

    def test_a_posix_include_reached_through_a_repo_header_is_found(self) -> None:
        files = {"main.cpp": '#include "posix.hpp"\n', "posix.hpp": "#include <unistd.h>\n"}
        self.assertEqual(retired_text_scan(files["main.cpp"]), [], "negative control: .cpp-only scan")
        self.assertEqual(self.scan(files), ["unistd.h"])

    def test_the_apple_windows_fallback_chain_has_no_false_positive(self) -> None:
        chain = (
            "#ifdef __APPLE__\n#include <dlfcn.h>\n"
            "#elif defined(_WIN32)\n#include <windows.h>\n"
            "#else\n#include <unistd.h>\n#endif\n"
        )
        self.assertEqual(retired_text_scan(chain), ["#include <unistd.h>"], "negative control")
        self.assertEqual(self.scan({"main.cpp": chain}), [])
        # The same chain on a host whose Windows arm is missing still flags the Windows arm.
        no_windows = chain.replace("#elif defined(_WIN32)\n#include <windows.h>\n", "")
        self.assertEqual(self.scan({"main.cpp": no_windows}), ["unistd.h"])

    def test_smoke_a_source_calling_a_posix_only_function_includes_its_header(self) -> None:
        # Smoke test: raw text, not a compile. A commented or inactive line can satisfy it.
        # _exit comes from <unistd.h>: dropping the include breaks the build where it is a call.
        for path in sorted(GPU_RUNTIME.rglob("*.cpp")):
            text = path.read_text(encoding="utf-8")
            if re.search(r"(?<![\w:])_exit\(", text) and "<unistd.h>" not in text:
                self.fail(f"{path.relative_to(REPO)} calls _exit without <unistd.h>; use std::_Exit")

    def test_smoke_a_source_that_calls_setenv_defines_a_windows_shim(self) -> None:
        # Smoke test: raw text, not a compile. A commented or inactive line can satisfy it.
        # MSVC has no setenv/unsetenv.
        for path in sorted(GPU_RUNTIME.rglob("*.cpp")):
            text = path.read_text(encoding="utf-8")
            if re.search(r"(?<![\w:])(?:setenv|unsetenv)\(", text) and "_putenv_s" not in text:
                self.fail(f"{path.relative_to(REPO)} calls setenv without a Windows shim")

    def test_smoke_the_dawn_target_links_the_windows_libraries_dawn_d3d12_needs(self) -> None:
        # Smoke test: raw text, not a compile. A commented or inactive line can satisfy it.
        text = (GPU_RUNTIME / "cmake" / "GpuRuntimeDawn.cmake").read_text(encoding="utf-8")
        branch = re.search(r"elseif\(WIN32\)(.*?)endif\(\)", text, re.S)
        self.assertIsNotNone(branch, "no WIN32 link branch on the Dawn target")
        self.assertRegex(branch.group(1), r"INTERFACE_LINK_LIBRARIES\s+dxguid onecore")

    def test_smoke_the_windows_surface_names_the_wide_module_call_and_includes_windows_h(self) -> None:
        # Smoke test: raw text, not a compile. A commented or inactive line can satisfy it.
        text = (GPU_RUNTIME / "src" / "gpu_surface_dawn.cpp").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"\bGetModuleHandle\(")
        self.assertIn("GetModuleHandleW(nullptr)", text)
        self.assertRegex(text, r"#include <windows\.h>")


if __name__ == "__main__":
    unittest.main()
