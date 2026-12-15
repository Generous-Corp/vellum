"""Vellum's graphics sources must not include POSIX-only headers outside a platform guard."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
POSIX_ONLY = re.compile(r"^\s*#\s*include\s*<(unistd|sys/[a-z_]+|pthread|dlfcn|poll)\.h>")


def unguarded_posix_includes(text: str) -> list[str]:
    found, depth = [], 0
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"#\s*if", stripped):
            depth += 1
        elif re.match(r"#\s*endif", stripped):
            depth -= 1
        elif depth == 0 and POSIX_ONLY.match(line):
            found.append(stripped)
    return found


PORTS_LIST = REPO / "tools" / "mirror" / "skia_windows_ports_headers.json"
LOCK = REPO / "gpu-runtime" / "renderer-lock.json"
PORTS_INCLUDE = re.compile(r'#\s*include\s*"include/ports/([A-Za-z0-9_]+\.h)"')


def windows_ports_includes(text: str) -> list[str]:
    """include/ports headers named inside a branch that is taken on Windows."""
    stack: list[str] = []
    found: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"#\s*(if|ifdef|ifndef)\b", stripped):
            stack.append(stripped)
        elif re.match(r"#\s*elif\b", stripped) and stack:
            stack[-1] = stripped
        elif re.match(r"#\s*else\b", stripped) and stack:
            stack[-1] = "#else"
        elif re.match(r"#\s*endif\b", stripped) and stack:
            stack.pop()
        else:
            match = PORTS_INCLUDE.match(stripped)
            if match and any("defined(_WIN32)" in branch and "!defined(_WIN32)" not in branch
                             for branch in stack):
                found.append(match.group(1))
    return found


WIDE_PATH_CSTR = re.compile(r"makeFromFile\(\s*[A-Za-z_][A-Za-z0-9_]*\.c_str\(\)")


def wide_path_file_loads(text: str) -> list[str]:
    """makeFromFile calls fed path.c_str(), which is wchar_t on Windows."""
    return WIDE_PATH_CSTR.findall(text)


class GraphicsWindowsSourcesTest(unittest.TestCase):
    def test_no_graphics_source_includes_a_posix_header_unguarded(self) -> None:
        offenders = {
            str(path.relative_to(REPO)): unguarded_posix_includes(path.read_text(encoding="utf-8"))
            for path in sorted((REPO / "graphics" / "src").glob("*.cpp"))
        }
        self.assertEqual({k: v for k, v in offenders.items() if v}, {})

    def test_the_check_flags_an_unguarded_include(self) -> None:
        # Control.
        self.assertEqual(unguarded_posix_includes("#include <unistd.h>\n"), ["#include <unistd.h>"])
        self.assertEqual(unguarded_posix_includes("#if !defined(_WIN32)\n#include <unistd.h>\n#endif\n"), [])

    def test_the_recorded_header_list_is_for_the_locked_windows_archive(self) -> None:
        listed = json.loads(PORTS_LIST.read_text(encoding="utf-8"))
        platform = json.loads(LOCK.read_text(encoding="utf-8"))["platforms"]["windows-x64"]
        # The lock's digest is read only from the lock (the drift check forbids copies),
        # so the list is tied to the lock's release and asset names.
        self.assertEqual((listed["archive_release"], listed["archive_asset"]),
                         (platform["release"], platform["asset"]))

    def test_windows_graphics_sources_include_only_ports_headers_the_archive_ships(self) -> None:
        shipped = set(json.loads(PORTS_LIST.read_text(encoding="utf-8"))["include_ports"])
        missing = {}
        for path in sorted((REPO / "graphics" / "src").glob("*.cpp")):
            absent = [name for name in windows_ports_includes(path.read_text(encoding="utf-8"))
                      if name not in shipped]
            if absent:
                missing[str(path.relative_to(REPO))] = absent
        self.assertEqual(missing, {})

    def test_the_ports_check_names_a_header_the_archive_lacks(self) -> None:
        # Control: the name that broke hosted Windows run 49567763648.
        text = '#if defined(__APPLE__)\n#include "include/ports/SkFontMgr_mac_ct.h"\n#elif defined(_WIN32)\n#include "include/ports/SkFontMgr_directwrite.h"\n#endif\n'
        self.assertEqual(windows_ports_includes(text), ["SkFontMgr_directwrite.h"])

    def test_font_files_are_loaded_from_a_narrow_string(self) -> None:
        text = (REPO / "graphics" / "src" / "text_paragraph.cpp").read_text(encoding="utf-8")
        self.assertEqual(wide_path_file_loads(text), [])
        self.assertIn("makeFromFile(path.string().c_str())", text)

    def test_the_font_load_check_flags_a_native_path_string(self) -> None:
        # Control.
        self.assertEqual(len(wide_path_file_loads("m->makeFromFile(path.c_str());")), 1)
        self.assertEqual(wide_path_file_loads("m->makeFromFile(path.string().c_str());"), [])


if __name__ == "__main__":
    unittest.main()
