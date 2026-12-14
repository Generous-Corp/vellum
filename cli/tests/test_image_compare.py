from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vellum_image_compare import Crop, compare_images, judge_panel, score_panel  # noqa: E402
from vellum_png import PngError, RgbaImage  # noqa: E402


class ImageComparisonTests(unittest.TestCase):
    def image(self, pixels: bytes, width: int = 2, height: int = 1) -> RgbaImage:
        return RgbaImage(width, height, pixels)

    def test_exact_match_is_zero_error(self) -> None:
        image = self.image(bytes((10, 20, 30, 255, 40, 50, 60, 255)))
        report, diff = compare_images(image, image)
        self.assertTrue(report["passed"])
        self.assertEqual(report["differing_pixels"], 0)
        self.assertEqual(report["mean_absolute_error"], 0.0)
        self.assertEqual(diff.pixels, bytes((0, 0, 0, 255)) * 2)

    def test_difference_reports_metrics_and_diff_pixel(self) -> None:
        reference = self.image(bytes((10, 20, 30, 255, 40, 50, 60, 255)))
        actual = self.image(bytes((15, 20, 40, 255, 40, 50, 60, 255)))
        report, diff = compare_images(reference, actual)
        self.assertFalse(report["passed"])
        self.assertEqual(report["differing_pixels"], 1)
        self.assertEqual(report["max_channel_error"], 10)
        self.assertEqual(diff.pixels[:4], bytes((5, 0, 10, 255)))
        self.assertEqual(diff.pixels[4:], bytes((0, 0, 0, 255)))

    def test_threshold_and_crop_are_explicit(self) -> None:
        reference = self.image(bytes((10, 20, 30, 255, 40, 50, 60, 255)))
        actual = self.image(bytes((15, 20, 30, 255, 40, 50, 60, 255)))
        report, _ = compare_images(reference, actual, threshold=5, crop=Crop(1, 0, 1, 1))
        self.assertTrue(report["passed"])
        self.assertEqual(report["compared_pixels"], 1)

    def test_alpha_only_difference_is_visible_in_diff(self) -> None:
        reference = self.image(bytes((20, 30, 40, 255)), width=1)
        actual = self.image(bytes((20, 30, 40, 200)), width=1)
        report, diff = compare_images(reference, actual)
        self.assertFalse(report["passed"])
        self.assertEqual(report["differing_pixels"], 1)
        self.assertEqual(diff.pixels, bytes((55, 55, 55, 255)))

    def test_crop_must_fit_both_images(self) -> None:
        image = self.image(bytes((0, 0, 0, 255)) * 2)
        with self.assertRaisesRegex(PngError, "exceeds image"):
            compare_images(image, image, crop=Crop(1, 0, 2, 1))


class PanelScoreTests(unittest.TestCase):
    WIDTH, HEIGHT = 120, 90
    PAGE = (240, 240, 232, 255)
    PANEL = (255, 255, 255, 255)
    INK = (180, 83, 9, 255)

    def render(self, *, panel=PANEL, offset=0, ink=INK) -> RgbaImage:
        """A page with a panel and a striped block of ink, shifted by `offset` px."""
        pixels = bytearray(bytes(self.PAGE) * (self.WIDTH * self.HEIGHT))

        def fill(x0: int, y0: int, x1: int, y1: int, colour, stripe: int = 0) -> None:
            for y in range(y0, y1):
                for x in range(x0 + offset, x1 + offset):
                    if stripe and ((x - x0 - offset) // stripe) % 2:
                        continue
                    index = (y * self.WIDTH + x) * 4
                    pixels[index:index + 4] = bytes(colour)

        fill(10, 10, 90, 70, panel)
        fill(20, 20, 70, 40, ink, stripe=3)
        return RgbaImage(self.WIDTH, self.HEIGHT, bytes(pixels))

    def score(self, actual: RgbaImage) -> dict:
        return score_panel(self.render(), actual)

    def failures(self, score: dict) -> list[str]:
        return judge_panel(score, min_matched=0.97, min_edge_matched=0.9, min_coverage=0.9)

    def test_identical_render_passes_every_check(self) -> None:
        score = self.score(self.render())
        self.assertEqual(score["matched_fraction"], 1.0)
        self.assertEqual(score["ink_covered"], 1.0)
        self.assertEqual(self.failures(score), [])

    def test_one_pixel_shift_is_inside_the_slack(self) -> None:
        score = self.score(self.render(offset=1))
        self.assertGreater(score["matched_fraction"], 0.99, score)
        self.assertEqual(self.failures(score), [])

    def test_a_shifted_render_fails(self) -> None:
        score = self.score(self.render(offset=4))
        self.assertLess(score["matched_fraction"], 0.97, score)
        self.assertTrue(any("edges" in item for item in self.failures(score)))

    def test_a_blank_render_fails_coverage_though_most_pixels_match(self) -> None:
        score = self.score(self.render(panel=self.PAGE, ink=self.PAGE))
        self.assertEqual(score["ink_covered"], 0.0)
        self.assertGreater(score["matched_fraction"], 0.5)
        self.assertTrue(any("ink coverage" in item for item in self.failures(score)))

    def test_wrong_material_fails_though_the_ink_is_all_there(self) -> None:
        score = self.score(self.render(panel=(30, 40, 60, 255)))
        self.assertEqual(score["ink_covered"], 1.0)
        self.assertTrue(any("matched" in item for item in self.failures(score)))

    def test_size_mismatch_and_bad_options_are_refused(self) -> None:
        with self.assertRaises(PngError):
            score_panel(self.render(), RgbaImage(1, 1, bytes(4)))
        with self.assertRaises(PngError):
            score_panel(self.render(), self.render(), slack=-1)

    def test_a_colour_offset_fails_calibration_even_when_the_page_is_flat(self) -> None:
        offset = RgbaImage(self.WIDTH, self.HEIGHT, bytes(
            min(255, value + 3) if index % 4 < 3 else value
            for index, value in enumerate(self.render().pixels)))
        score = self.score(offset)
        self.assertEqual(score["channel_median_delta"], [3, 3, 3])
        self.assertTrue(any("calibration" in item for item in self.failures(score)))

    def test_a_flood_of_ink_fails_though_the_ink_is_covered(self) -> None:
        flood = RgbaImage(self.WIDTH, self.HEIGHT, bytes(self.INK) * (self.WIDTH * self.HEIGHT))
        score = self.score(flood)
        self.assertEqual(score["ink_covered"], 1.0)
        self.assertTrue(any("ink ratio" in item for item in self.failures(score)))

    def test_distance_is_cie76_in_linear_light(self) -> None:
        from vellum_image_compare import _delta_e
        self.assertAlmostEqual(_delta_e(bytes((0, 0, 0, 255)), bytes((255, 255, 255, 255))), 100.0, places=2)
        self.assertEqual(_delta_e(bytes((9, 8, 7, 255)), bytes((9, 8, 7, 0))), 0.0)
        # sRGB red against white, from the published Lab values of both.
        self.assertAlmostEqual(_delta_e(bytes((255, 0, 0, 255)), bytes((255, 255, 255, 255))),
                               114.53, places=1)


if __name__ == "__main__":
    unittest.main()
