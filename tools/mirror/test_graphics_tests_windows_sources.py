"""The graphics tests that build on Windows must not include POSIX-only headers where Windows reaches them."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
# Headers the MSVC toolchain does not ship. sys/stat.h and sys/types.h are
# deliberately absent: MSVC provides both.
POSIX_ONLY = re.compile(
    r"^\s*#\s*include\s*<(unistd\.h|pthread\.h|dlfcn\.h|poll\.h"
    r"|sys/(?:mman|socket|wait|un|select|ioctl|resource|utsname|time)\.h)>")

# What a Windows (MSVC) translation unit defines. Macros not named here are
# unknown, and a branch that depends on one is treated as reachable.
DEFINED = {"_WIN32": True, "_MSC_VER": True, "WIN32": None,
           "__APPLE__": False, "__linux__": False, "__unix__": False, "__unix": False,
           "__FreeBSD__": False, "__ANDROID__": False, "__EMSCRIPTEN__": False}
TOKEN = re.compile(r"\s*(defined|&&|\|\||!|\(|\)|[A-Za-z_]\w*|\d+)")


def _not(value):
    return None if value is None else not value


def _and(left, right):
    if left is False or right is False:
        return False
    return None if left is None or right is None else True


def _or(left, right):
    if left is True or right is True:
        return True
    return None if left is None or right is None else False


def evaluate(expression: str):
    """True, False or None (unknown) for a preprocessor condition on Windows."""
    expression = re.sub(r"/\*.*?\*/|//.*", "", expression)
    tokens = TOKEN.findall(expression)
    if "".join(tokens) != re.sub(r"\s+", "", expression):
        return None
    position = 0

    def peek():
        return tokens[position] if position < len(tokens) else None

    def take():
        nonlocal position
        position += 1
        return tokens[position - 1]

    def macro_defined(name):
        return DEFINED.get(name, None)

    def primary():
        token = take()
        if token == "(":
            value = disjunction()
            if peek() == ")":
                take()
            return value
        if token == "!":
            return _not(primary())
        if token == "defined":
            if peek() == "(":
                take()
                name = take()
                if peek() == ")":
                    take()
            else:
                name = take()
            return macro_defined(name)
        if token.isdigit():
            return int(token) != 0
        return None

    def conjunction():
        value = primary()
        while peek() == "&&":
            take()
            value = _and(value, primary())
        return value

    def disjunction():
        value = conjunction()
        while peek() == "||":
            take()
            value = _or(value, conjunction())
        return value

    try:
        return disjunction()
    except IndexError:
        return None


def windows_reachable_posix_includes(text: str) -> list[str]:
    """POSIX-only includes that a Windows build can reach (True or unknown branch)."""
    # Each frame: [parent_reachable, branch_taken_before, current_branch_value]
    frames: list[list] = []
    found: list[str] = []

    def reachable() -> bool:
        return all(frame[0] and frame[2] is not False for frame in frames)

    def open_frame(value) -> None:
        parent = reachable()
        frames.append([parent, value is True, value])

    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        directive = re.match(r"#\s*(ifdef|ifndef|if|elif|else|endif)\b(.*)", stripped)
        if not directive:
            if POSIX_ONLY.match(line) and reachable():
                found.append(f"{number}: {stripped}")
            continue
        kind, rest = directive.group(1), directive.group(2)
        if kind == "ifdef":
            open_frame(DEFINED.get(rest.strip().split()[0], None))
        elif kind == "ifndef":
            open_frame(_not(DEFINED.get(rest.strip().split()[0], None)))
        elif kind == "if":
            open_frame(evaluate(rest))
        elif kind == "elif" and frames:
            frame = frames[-1]
            value = evaluate(rest)
            if frame[1]:
                frame[2] = False
            else:
                frame[2] = value
                frame[1] = value is True
        elif kind == "else" and frames:
            frame = frames[-1]
            frame[2] = False if frame[1] else (_not(frame[2]) if frame[2] is not None else None)
            frame[1] = True
        elif kind == "endif" and frames:
            frames.pop()
    return found


class GraphicsTestsWindowsSourcesTest(unittest.TestCase):
    def test_the_scene_capture_harness_test_reaches_no_posix_include_on_windows(self) -> None:
        text = (REPO / "graphics" / "tests" / "scene_capture_harness_test.cpp").read_text(encoding="utf-8")
        self.assertEqual(windows_reachable_posix_includes(text), [])
        self.assertIn("_putenv_s", text)

    def test_controls_every_spelling_that_windows_can_reach_is_flagged(self) -> None:
        include = "#include <unistd.h>\n"
        for name, source in {
            "unguarded": include,
            "ifdef _WIN32": f"#ifdef _WIN32\n{include}#endif\n",
            "defined(_WIN32)": f"#if defined(_WIN32)\n{include}#endif\n",
            "else of ifndef _WIN32 reversed": f"#ifndef _WIN32\n#include <x.h>\n#else\n{include}#endif\n",
            "elif reaching Windows": f"#if defined(__APPLE__)\n#elif defined(_WIN32)\n{include}#endif\n",
            "nested under a Windows branch": f"#ifdef _WIN32\n#if 1\n{include}#endif\n#endif\n",
            "unknown macro": f"#if defined(SOMETHING_ELSE)\n{include}#endif\n",
            "or with Windows": f"#if defined(__linux__) || defined(_WIN32)\n{include}#endif\n",
        }.items():
            with self.subTest(name):
                self.assertEqual(len(windows_reachable_posix_includes(source)), 1, name)

    def test_controls_guards_that_exclude_windows_are_accepted(self) -> None:
        include = "#include <unistd.h>\n"
        for name, source in {
            "ifndef _WIN32": f"#ifndef _WIN32\n{include}#endif\n",
            "not defined": f"#if !defined(_WIN32)\n{include}#endif\n",
            "else of ifdef _WIN32": f"#ifdef _WIN32\n#include <process.h>\n#else\n{include}#endif\n",
            "else of defined": f"#if defined(_WIN32)\n#include <process.h>\n#else\n{include}#endif\n",
            "elif chain after Windows": f"#if defined(_WIN32)\n#elif defined(__linux__)\n{include}#endif\n",
            "apple only": f"#ifdef __APPLE__\n{include}#endif\n",
            "nested inside excluded": f"#ifndef _WIN32\n#if 1\n{include}#endif\n#endif\n",
            "and with not windows": f"#if !defined(_WIN32) && defined(__linux__)\n{include}#endif\n",
        }.items():
            with self.subTest(name):
                self.assertEqual(windows_reachable_posix_includes(source), [], name)

    def test_headers_the_msvc_toolchain_ships_are_not_flagged(self) -> None:
        self.assertEqual(windows_reachable_posix_includes("#include <sys/stat.h>\n#include <sys/types.h>\n"), [])
        self.assertEqual(len(windows_reachable_posix_includes("#include <sys/socket.h>\n")), 1)


if __name__ == "__main__":
    unittest.main()
