#!/usr/bin/env python3
"""Negative controls for check_slice_names.py."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_slice_names as cs  # noqa: E402

ROW = ("render", "editor_frame", "src/host.mm")


class SliceNames(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = Path(self.dir.name)
        (self.repo / "src").mkdir()

    def write(self, text: str) -> None:
        (self.repo / "src" / "host.mm").write_text(text, encoding="utf-8")

    def test_a_present_slice_passes(self):
        self.write('VELLUM_TRACE_SPAN("render", "editor_frame");')
        self.assertEqual(cs.errors(self.repo, (ROW,)), [])

    def test_a_renamed_slice_fails(self):
        self.write('VELLUM_TRACE_SPAN("render", "editor_frame_x");')
        self.assertEqual(len(cs.errors(self.repo, (ROW,))), 1)

    def test_a_slice_under_another_category_fails(self):
        self.write('VELLUM_TRACE_SPAN("gpu", "editor_frame");')
        self.assertEqual(len(cs.errors(self.repo, (ROW,))), 1)

    def test_a_missing_source_file_fails(self):
        self.assertEqual(len(cs.errors(self.repo, (ROW,))), 1)

    def test_the_repository_rows_hold(self):
        repo = Path(__file__).resolve().parents[2]
        self.assertEqual(cs.errors(repo), [])


if __name__ == "__main__":
    unittest.main()
