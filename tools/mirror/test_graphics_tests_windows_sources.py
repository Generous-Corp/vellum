"""The scene capture harness test must build on Windows: unistd.h is POSIX-only.

The check preprocesses the harness source the way a Windows compiler would: it
strips comments, then evaluates the #if/#ifdef/#else chain with _WIN32 defined
and collects the includes and CRT wrappers that are actually active.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
HARNESS = REPO / "graphics" / "tests" / "scene_capture_harness_test.cpp"

_TOKEN = re.compile(r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'""", re.S)


def strip_comments(text: str) -> str:
    """Remove // and /* */ comments, keeping string literals and line count."""

    def repl(match: re.Match[str]) -> str:
        token = match.group(0)
        if token.startswith(("//", "/*")):
            return "\n" * token.count("\n") if token.startswith("/*") else ""
        return token

    return _TOKEN.sub(repl, text)


def _evaluate(expr: str, defined: set[str]) -> bool:
    expr = re.sub(r"defined\s*\(\s*(\w+)\s*\)", lambda m: "1" if m.group(1) in defined else "0", expr)
    expr = re.sub(r"defined\s+(\w+)", lambda m: "1" if m.group(1) in defined else "0", expr)
    expr = re.sub(r"[A-Za-z_]\w*", lambda m: "1" if m.group(0) in defined else "0", expr)
    expr = expr.replace("&&", " and ").replace("||", " or ")
    expr = re.sub(r"!(?!=)", " not ", expr)
    if not re.fullmatch(r"[\s\d()<>=!andornt]*", expr):
        raise ValueError(f"unsupported #if expression: {expr!r}")
    return bool(eval(expr, {"__builtins__": {}}, {}))  # noqa: S307 - charset-checked above


def active_lines(text: str, defined: set[str]) -> list[str]:
    """Return the source lines that survive preprocessing with `defined` macros."""
    text = strip_comments(text.replace("\r\n", "\n")).replace("\\\n", " ")
    out: list[str] = []
    # Each frame: (parent_active, branch_taken, this_branch_active)
    stack: list[tuple[bool, bool, bool]] = []
    active = True
    for line in text.split("\n"):
        m = re.match(r"\s*#\s*(\w+)\s*(.*)$", line)
        directive = m.group(1) if m else ""
        arg = m.group(2).strip() if m else ""
        if directive in ("if", "ifdef", "ifndef"):
            if directive == "if":
                cond = _evaluate(arg, defined) if active else False
            else:
                cond = (arg.split()[0] in defined) == (directive == "ifdef") if active else False
            stack.append((active, cond, active and cond))
            active = active and cond
        elif directive in ("elif", "else"):
            parent, taken, _ = stack.pop()
            cond = parent and not taken and (_evaluate(arg, defined) if directive == "elif" else True)
            stack.append((parent, taken or cond, cond))
            active = cond
        elif directive == "endif":
            parent, _, _ = stack.pop()
            active = parent
        elif active and line.strip():
            out.append(line.strip())
    if stack:
        raise ValueError("unterminated #if block")
    return out


def active_includes(text: str, defined: set[str]) -> list[str]:
    found = []
    for line in active_lines(text, defined):
        m = re.match(r'#\s*include\s*([<"][^>"]+[>"])', line)
        if m:
            found.append(m.group(1)[1:-1])
    return found


def windows_problems(text: str) -> list[str]:
    """Return what is wrong with the harness source under Windows preprocessing."""
    problems = []
    win = active_includes(text, {"_WIN32"})
    if "unistd.h" in win:
        problems.append("unistd.h is included on Windows")
    if "process.h" not in win:
        problems.append("process.h is not included on Windows")
    if "unistd.h" not in active_includes(text, set()):
        problems.append("unistd.h is not included on POSIX")
    code = "\n".join(active_lines(text, {"_WIN32"}))
    wrappers = {
        "setenv": r"int\s+setenv\s*\([^)]*\)\s*\{\s*return\s+_putenv_s\s*\(\s*name\s*,\s*value\s*\)\s*;",
        "unsetenv": r"int\s+unsetenv\s*\([^)]*\)\s*\{\s*return\s+_putenv_s\s*\(\s*name\s*,\s*\"\"\s*\)\s*;",
        "getpid": r"int\s+getpid\s*\(\s*\)\s*\{\s*return\s+_getpid\s*\(\s*\)\s*;",
    }
    for name, pattern in wrappers.items():
        if not re.search(pattern, code):
            problems.append(f"Windows {name} wrapper is missing or wrong")
    return problems


GOOD = """\
#include <string>
#if defined(_WIN32)
#include <process.h>
#else
#include <unistd.h>
#endif
#if defined(_WIN32)
namespace {
int setenv(const char* name, const char* value, int) { return _putenv_s(name, value); }
int unsetenv(const char* name) { return _putenv_s(name, ""); }
int getpid() { return _getpid(); }
}
#endif
"""


class SceneCaptureHarnessWindowsTest(unittest.TestCase):
    def test_harness_source_is_clean_under_windows_preprocessing(self) -> None:
        text = HARNESS.read_text(encoding="utf-8")
        self.assertEqual(windows_problems(text), [])

    # Regression controls: each broken variant must be rejected.
    def test_control_good_fixture_passes(self) -> None:
        self.assertEqual(windows_problems(GOOD), [])

    def test_control_commented_out_include_block_is_rejected(self) -> None:
        block = "#if defined(_WIN32)\n#include <process.h>\n#else\n#include <unistd.h>\n#endif\n"
        bad = GOOD.replace(block, "/*\n" + block + "*/\n#include <unistd.h>\n")
        self.assertIn("unistd.h is included on Windows", windows_problems(bad))
        commented_only = GOOD.replace(block, "/*\n" + block + "*/\n")
        self.assertTrue(windows_problems(commented_only))

    def test_control_quoted_unistd_include_is_rejected(self) -> None:
        bad = GOOD.replace("#include <string>\n", '#include <string>\n#include "unistd.h"\n')
        self.assertIn("unistd.h is included on Windows", windows_problems(bad))

    def test_control_each_crt_wrapper_is_required(self) -> None:
        for line in GOOD.splitlines():
            if re.match(r"int (setenv|unsetenv|getpid)\(", line):
                name = re.match(r"int (\w+)\(", line).group(1)
                bad = GOOD.replace(line + "\n", "")
                self.assertIn(f"Windows {name} wrapper is missing or wrong", windows_problems(bad))

    def test_control_wrong_mapping_is_rejected(self) -> None:
        bad = GOOD.replace('_putenv_s(name, "")', "_putenv_s(name, value)")
        self.assertIn("Windows unsetenv wrapper is missing or wrong", windows_problems(bad))


if __name__ == "__main__":
    unittest.main()
