#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest


CHECKER_PATH = Path(__file__).with_name("check_no_root_next.py")
SPEC = importlib.util.spec_from_file_location("check_no_root_next", CHECKER_PATH)
assert SPEC and SPEC.loader
check_no_root_next = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check_no_root_next)


class RootNextTests(unittest.TestCase):
    def test_clean_root_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(check_no_root_next.errors(Path(directory)), [])

    def test_root_next_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "NEXT.md").write_text("scratch\n", encoding="utf-8")
            self.assertEqual(
                check_no_root_next.errors(root),
                ["root NEXT.md is not allowed; put live follow-ups under docs/"],
            )


if __name__ == "__main__":
    unittest.main()
