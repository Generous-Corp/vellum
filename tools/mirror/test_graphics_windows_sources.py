"""Vellum's graphics sources must not include POSIX-only headers outside a platform guard."""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
