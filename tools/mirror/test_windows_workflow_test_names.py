"""The Windows workflow's test-name check must accept the names the build registers."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
WORKFLOW = (ROOT / ".github" / "workflows" / "windows.yml").read_text(encoding="utf-8")
ROOT_CMAKE = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
CHECK = re.search(r're\.fullmatch\(r"(\[[^"]+\]\+)", n\)', WORKFLOW)


def accepts(pattern: str, name: str) -> bool:
    return re.fullmatch(pattern, name) is not None


def gpu_fixture_names() -> list[str]:
    names: list[str] = []
    for block in re.findall(r"foreach\(_vellum_fixture IN ITEMS(.*?)\)", ROOT_CMAKE, re.S):
        names.extend(f"vellum.gpu.{word}" for word in block.split())
    return names


class WorkflowTestNameCheckTest(unittest.TestCase):
    def test_the_check_is_present(self) -> None:
        self.assertIsNotNone(CHECK)

    def test_every_gpu_fixture_name_passes(self) -> None:
        names = gpu_fixture_names()
        self.assertGreater(len(names), 20)
        self.assertIn("vellum.gpu.per_corner_radii", names)
        self.assertEqual([n for n in names if not accepts(CHECK.group(1), n)], [])

    def test_names_that_need_escaping_are_still_refused(self) -> None:
        for name in ("a b", "a(b)", "a|b", "a$b", "a+b"):
            self.assertFalse(accepts(CHECK.group(1), name), name)

    def test_control_the_old_pattern_refused_an_underscore_name(self) -> None:
        self.assertFalse(accepts(r"[A-Za-z0-9.-]+", "vellum.gpu.per_corner_radii"))


if __name__ == "__main__":
    unittest.main()
