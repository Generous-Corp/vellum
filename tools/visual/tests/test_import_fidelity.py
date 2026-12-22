#!/usr/bin/env python3
"""Proof for the source-reference versus render fidelity report."""

from __future__ import annotations

from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
import sys
sys.path.insert(0, str(ROOT / "tools" / "fidelity"))
sys.path.insert(0, str(ROOT / "tools" / "visual"))
from fidelity_image import Image, open_image  # noqa: E402
from vellum_png import write_png  # noqa: E402

import import_fidelity  # noqa: E402


def write_image(path: Path, pixels: list[list[tuple[int, int, int]]]) -> None:
    image = Image(len(pixels[0]), len(pixels), [pixel for row in pixels for pixel in row], "RGB")
    write_png(path, image.to_rgba())


class FidelityReportTests(unittest.TestCase):
    def test_font_provenance_resolves_to_packaged_faces(self) -> None:
        record = ROOT / "provenance/importers/import-fidelity-and-fonts.json"
        entries = json.loads(record.read_text(encoding="utf-8"))["files"]
        fonts = [entry for entry in entries if entry["pulp_path"].endswith(".ttf")]

        self.assertEqual(len(fonts), 5)
        for entry in fonts:
            with self.subTest(font=entry["pulp_path"]):
                font = ROOT / entry["vellum_path"]
                self.assertEqual(font.parent, ROOT / "assets/fonts")
                self.assertEqual(sha256(font.read_bytes()).hexdigest(), entry["pulp_sha256"])

    def test_identical_images_pass_and_write_a_four_panel_report(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pixels = [[(10, 20, 30) for _ in range(4)] for _ in range(4)]
            reference = root / "reference.png"
            rendered = root / "rendered.png"
            report = root / "report.png"
            write_image(reference, pixels)
            write_image(rendered, pixels)
            with redirect_stdout(StringIO()):
                result = import_fidelity.main([
                    str(reference), str(rendered), "--out", str(report), "--grid", "2x2"
                ])
            self.assertEqual(result, 0)
            self.assertEqual(open_image(report).size, (12, 12))

    def test_changed_pixel_fails_and_reports_the_top_region(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference = root / "reference.png"
            rendered = root / "rendered.png"
            report = root / "report.png"
            write_image(reference, [[(0, 0, 0)] * 4 for _ in range(4)])
            changed = [[(0, 0, 0)] * 4 for _ in range(4)]
            changed[3][3] = (255, 255, 255)
            write_image(rendered, changed)
            output = StringIO()
            with redirect_stdout(output):
                result = import_fidelity.main([
                    str(reference), str(rendered), "--out", str(report), "--grid", "2x2",
                    "--threshold", "0"
                ])
            self.assertEqual(result, 1)
            self.assertIn("(1,1)", output.getvalue())
            self.assertTrue(report.is_file())

    def test_report_draws_panel_labels_and_numeric_scores(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference = root / "reference.png"
            rendered = root / "rendered.png"
            report = root / "report.png"
            write_image(reference, [[(0, 0, 0)] * 256 for _ in range(64)])
            write_image(rendered, [[(120, 120, 120)] * 256 for _ in range(64)])
            with redirect_stdout(StringIO()):
                result = import_fidelity.main([
                    str(reference), str(rendered), "--out", str(report), "--grid", "2x1"
                ])
            self.assertEqual(result, 1)
            image = open_image(report, "RGB")
            pixels = image.getdata()
            white = (255, 255, 255)
            self.assertEqual(pixels[6 * image.width + 10], white)  # First stroke of R.
            grid_x, grid_y = 260, 68
            self.assertEqual(pixels[(grid_y + 36) * image.width + grid_x + 10], white)
            self.assertEqual(pixels[(grid_y + 36) * image.width + grid_x + 6], (215, 35, 35))

    def test_missing_input_is_an_error(self) -> None:
        with redirect_stdout(StringIO()):
            result = import_fidelity.main(["missing-reference.png", "missing-render.png"])
        self.assertEqual(result, 2)

    def test_grid_parser_rejects_malformed_values(self) -> None:
        with self.assertRaises(Exception):
            import_fidelity.parse_grid("3")

    def test_region_scores_cover_each_cell(self) -> None:
        scores = import_fidelity.region_scores([[0, 10], [20, 30]], (2, 2))
        self.assertEqual(scores, [[0.0, 10.0], [20.0, 30.0]])


if __name__ == "__main__":
    unittest.main()
