#!/usr/bin/env python3
"""Tests for scripts/check_release_hooks.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("check_release_hooks", HERE / "check_release_hooks.py")
assert SPEC is not None and SPEC.loader is not None
hooks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hooks)

CLEAN = b"\0" + hooks.CONTROL.encode() + b"\0"


class ReleaseHooksTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_a_clean_library_passes_in_every_format(self) -> None:
        for magic in hooks.MAGICS:
            with self.subTest(magic=magic):
                self.write("lib/provider", magic + CLEAN)
                self.assertEqual(hooks.problems([self.root]), [])
                self.assertEqual(hooks.main([str(self.root / "lib/provider")]), 0)

    def test_each_marker_fails_as_a_string_and_as_part_of_a_symbol(self) -> None:
        for marker in hooks.MARKERS:
            for form in (f"\0{marker}\0", f"__ZN6vellum{marker}Ev"):
                with self.subTest(form=form):
                    self.write("lib/provider.so", b"\x7fELF" + CLEAN + form.encode())
                    self.assertEqual(hooks.problems([self.root]),
                                     [f"provider.so carries the development hook {marker}"])
                    self.assertEqual(hooks.main([str(self.root)]), 1)

    def test_a_hook_in_any_native_file_fails(self) -> None:
        self.write("lib/provider.so", b"\x7fELF" + CLEAN)
        self.write("lib/libhelper.a", b"!<arch>\n" + b"execAsync")
        self.assertEqual(hooks.problems([self.root]),
                         ["libhelper.a carries the development hook execAsync"])

    def test_headers_and_scripts_may_name_a_hook(self) -> None:
        self.write("lib/provider.so", b"\x7fELF" + CLEAN)
        self.write("include/reload.hpp", b"// execAsync")
        self.assertEqual(hooks.problems([self.root]), [])

    def test_a_scan_that_reads_no_script_code_fails(self) -> None:
        self.assertIn("not checked", hooks.problems([self.root])[0])
        self.write("lib/other.so", b"\x7fELF nothing")
        self.assertIn("not checked: none of 1", hooks.problems([self.root])[0])

    def test_the_list_keeps_pulps_markers(self) -> None:
        self.assertEqual(len(hooks.PULP_MARKERS), 18)
        self.assertLessEqual(set(hooks.PULP_MARKERS), set(hooks.MARKERS))


if __name__ == "__main__":
    unittest.main()
