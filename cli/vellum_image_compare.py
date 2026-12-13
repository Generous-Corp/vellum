#!/usr/bin/env python3
"""Deterministic, dependency-free PNG comparison for visual proof."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vellum_png import PngError, RgbaImage, read_png, write_png


@dataclass(frozen=True)
class Crop:
    x: int
    y: int
    width: int
    height: int


def _validate_crop(crop: Crop, image: RgbaImage) -> None:
    if any(isinstance(value, bool) for value in (crop.x, crop.y, crop.width, crop.height)):
        raise PngError("Comparison crop coordinates must be integers")
    if crop.x < 0 or crop.y < 0 or crop.width <= 0 or crop.height <= 0:
        raise PngError("Comparison crop must be positive and non-negative")
    if crop.x + crop.width > image.width or crop.y + crop.height > image.height:
        raise PngError("Comparison crop exceeds image dimensions")


def _pixel(image: RgbaImage, x: int, y: int) -> bytes:
    offset = (y * image.width + x) * 4
    return image.pixels[offset:offset + 4]


def compare_images(reference: RgbaImage, actual: RgbaImage, *, threshold: int = 0,
                   crop: Crop | None = None) -> tuple[dict[str, Any], RgbaImage]:
    if reference.width != actual.width or reference.height != actual.height:
        raise PngError("Reference and actual image dimensions differ")
    if isinstance(threshold, bool) or threshold < 0 or threshold > 255:
        raise PngError("Comparison threshold must be between 0 and 255")
    selected = crop or Crop(0, 0, reference.width, reference.height)
    _validate_crop(selected, reference)
    _validate_crop(selected, actual)

    differing = 0
    total_error = 0
    maximum = 0
    diff = bytearray(selected.width * selected.height * 4)
    for row in range(selected.height):
        for column in range(selected.width):
            left = _pixel(reference, selected.x + column, selected.y + row)
            right = _pixel(actual, selected.x + column, selected.y + row)
            errors = [abs(a - b) for a, b in zip(left, right)]
            peak = max(errors)
            total_error += sum(errors)
            maximum = max(maximum, peak)
            destination = (row * selected.width + column) * 4
            if peak > threshold:
                differing += 1
                # Keep alpha-only differences visible in the RGB diagnostic.
                # A transparent/black pixel is indistinguishable from the
                # unchanged marker in common PNG viewers.
                rgb_error = errors[:3]
                if not any(rgb_error) and errors[3]:
                    rgb_error = [errors[3]] * 3
                diff[destination:destination + 4] = bytes((*rgb_error, 255))
            else:
                diff[destination:destination + 4] = b"\0\0\0\xff"

    pixels = selected.width * selected.height
    channels = pixels * 4
    mean_error = total_error / channels
    similarity = 1.0 - (mean_error / 255.0)
    report = {
        "schema": "vellum.pixel-comparison.v1",
        "dimensions": {"width": reference.width, "height": reference.height},
        "crop": {"x": selected.x, "y": selected.y, "width": selected.width, "height": selected.height},
        "compared_pixels": pixels,
        "differing_pixels": differing,
        "mean_absolute_error": mean_error,
        "max_channel_error": maximum,
        "similarity": similarity,
        "threshold": threshold,
        "passed": differing == 0,
    }
    return report, RgbaImage(selected.width, selected.height, bytes(diff))


def compare_paths(reference_path, actual_path, *, threshold: int = 0,
                  crop: Crop | None = None, diff_path=None) -> dict[str, Any]:
    reference = read_png(reference_path)
    actual = read_png(actual_path)
    report, diff = compare_images(reference, actual, threshold=threshold, crop=crop)
    if diff_path is not None:
        write_png(diff_path, diff)
        report["diff_png"] = str(diff_path)
    return report


# ---------------------------------------------------------------------------
# Whole-panel score: a native render against a browser screenshot.
#
# `compare_images` asks whether two images are identical. A native render of a
# browser page is never byte-identical (glyph rasterisation differs), so this
# asks the question a person asks: does the panel look the same? Distance is
# CIE76 delta-E computed from linear-light sRGB, where blending averages, so an
# anti-aliased edge pixel sits near the true blend of its neighbours. A pixel
# is forgiven only if it has a close match within `slack` pixels in BOTH
# directions, so a one-pixel edge shift is not an error, a moved element is,
# and a hairline present on one side only is not forgiven.
#
# Three checks, because each catches what the others cannot:
#   matched   most pixels agree (a blank page still matches a mostly flat one)
#   edge_matched  the pixels on the reference's edges agree, which a mostly
#             flat page cannot hide: a shifted render moves every edge
#   calibration  the per-channel median signed difference is zero, so the
#             colour pipeline is not offset (no tolerance absorbs it)
#   coverage  the render drew ink where the reference did, and not everywhere

_SRGB_TO_LINEAR = tuple(
    (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    for c in (value / 255.0 for value in range(256)))
_D65 = (0.95047, 1.0, 1.08883)
_EPSILON, _KAPPA = 216.0 / 24389.0, 24389.0 / 27.0
_INK_THRESHOLD = 8
_lab_cache: dict[bytes, tuple[float, float, float]] = {}


def _lab(pixel: bytes) -> tuple[float, float, float]:
    """CIE Lab (D65) of an RGBA pixel's colour; alpha is ignored because a
    browser screenshot and a native capture are both opaque."""
    key = pixel[:3]
    found = _lab_cache.get(key)
    if found is None:
        r, g, b = (_SRGB_TO_LINEAR[value] for value in key)
        xyz = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b,
               0.2126729 * r + 0.7151522 * g + 0.0721750 * b,
               0.0193339 * r + 0.1191920 * g + 0.9503041 * b)
        fx, fy, fz = ((t ** (1 / 3) if t > _EPSILON else (_KAPPA * t + 16.0) / 116.0)
                      for t in (xyz[0] / _D65[0], xyz[1] / _D65[1], xyz[2] / _D65[2]))
        found = _lab_cache[key] = (116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz))
    return found


def _delta_e(left: bytes, right: bytes) -> float:
    a, b = _lab(left), _lab(right)
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5


def _modal_colour(image: RgbaImage) -> tuple[int, int, int]:
    """The most common colour, found on 5-bit buckets and averaged, so the
    page colour is stable under a gradient or noise."""
    counts: dict[tuple[int, int, int], list[int]] = {}
    pixels = image.pixels
    for offset in range(0, len(pixels), 4):
        bucket = (pixels[offset] >> 3, pixels[offset + 1] >> 3, pixels[offset + 2] >> 3)
        entry = counts.setdefault(bucket, [0, 0, 0, 0])
        entry[0] += 1
        entry[1] += pixels[offset]
        entry[2] += pixels[offset + 1]
        entry[3] += pixels[offset + 2]
    top = max(counts.values(), key=lambda entry: entry[0])
    return (top[1] // top[0], top[2] // top[0], top[3] // top[0])


def _is_ink(pixel: bytes, page: tuple[int, int, int]) -> bool:
    return max(abs(pixel[0] - page[0]), abs(pixel[1] - page[1]),
               abs(pixel[2] - page[2])) > _INK_THRESHOLD


def _median_signed_delta(reference: RgbaImage, actual: RgbaImage) -> list[int]:
    medians = []
    for channel in range(3):
        counts = [0] * 511
        for offset in range(channel, len(reference.pixels), 4):
            counts[actual.pixels[offset] - reference.pixels[offset] + 255] += 1
        half, seen = (len(reference.pixels) // 4) // 2, 0
        for index, count in enumerate(counts):
            seen += count
            if seen > half:
                medians.append(index - 255)
                break
    return medians


def score_panel(reference: RgbaImage, actual: RgbaImage, *, tolerance: float = 2.0,
                slack: int = 1) -> dict[str, Any]:
    """Score `actual` against the browser screenshot `reference`.

    Returns the fraction of pixels matching within `tolerance` delta-E (with
    `slack`), the per-channel median signed difference, and ink coverage: of
    the reference pixels that differ from its page colour, the fraction the
    actual also draws over that same page colour (`ink_covered`), and the
    actual's ink as a multiple of the reference's (`ink_ratio`).
    """
    if reference.width != actual.width or reference.height != actual.height:
        raise PngError("Reference and actual image dimensions differ")
    if tolerance < 0 or isinstance(slack, bool) or not isinstance(slack, int) or slack < 0:
        raise PngError("Score tolerance and slack must be non-negative")
    width, height = reference.width, reference.height
    stride = width * 4
    ref, act = reference.pixels, actual.pixels
    cache: dict[tuple[bytes, bytes], float] = {}

    def distance(left: bytes, right: bytes) -> float:
        key = (left, right)
        found = cache.get(key)
        if found is None:
            found = cache[key] = _delta_e(left, right)
        return found

    def nearest(source: bytes, target: bytes, row: int, column: int, fixed: bytes) -> float:
        """Smallest distance from `fixed` to `source` pixels within the slack."""
        best = float("inf")
        for y in range(max(0, row - slack), min(height, row + slack + 1)):
            for x in range(max(0, column - slack), min(width, column + slack + 1)):
                offset = (y * width + x) * 4
                best = min(best, distance(fixed, source[offset:offset + 4]))
            if best <= tolerance:
                break
        return best

    page = _modal_colour(reference)
    matched = ink = covered = flooded = edges = edges_matched = 0
    for row in range(height):
        start = row * stride
        same_row = ref[start:start + stride] == act[start:start + stride]
        below = ref[start + stride:start + 2 * stride] if row + 1 < height else None
        for column in range(width):
            offset = start + column * 4
            mine, theirs = act[offset:offset + 4], ref[offset:offset + 4]
            agrees = True
            if not same_row and mine != theirs and distance(mine, theirs) > tolerance:
                worst = max(nearest(ref, act, row, column, mine),
                            nearest(act, ref, row, column, theirs))
                agrees = worst <= tolerance
            matched += agrees
            # An edge pixel differs from the reference pixel to its right or below.
            if ((column + 1 < width and theirs != ref[offset + 4:offset + 8]) or
                    (below is not None and theirs != below[column * 4:column * 4 + 4])):
                edges += 1
                edges_matched += agrees
            reference_ink = _is_ink(theirs, page)
            actual_ink = _is_ink(mine, page)
            ink += reference_ink
            covered += reference_ink and actual_ink
            flooded += actual_ink
    pixels = width * height
    return {
        "schema": "vellum.panel-score.v1",
        "dimensions": {"width": width, "height": height},
        "tolerance": tolerance, "slack": slack,
        "pixels": pixels,
        "matched_fraction": matched / pixels,
        "edge_pixels": edges,
        "edge_matched_fraction": (edges_matched / edges) if edges else 1.0,
        "channel_median_delta": _median_signed_delta(reference, actual),
        "reference_page_rgb": list(page),
        "ink_pixels": ink,
        "ink_covered": (covered / ink) if ink else 1.0,
        "ink_ratio": (flooded / ink) if ink else (0.0 if not flooded else float("inf")),
    }


def judge_panel(score: dict[str, Any], *, min_matched: float, min_edge_matched: float = 0.0,
                max_median: int = 0, min_coverage: float,
                max_ink_ratio: float = 2.0) -> list[str]:
    """Return the reasons a panel score fails, empty when it passes."""
    failures = []
    if score["matched_fraction"] < min_matched:
        failures.append(f"matched {score['matched_fraction']:.4f} < {min_matched}")
    if score["edge_matched_fraction"] < min_edge_matched:
        failures.append(f"edges {score['edge_matched_fraction']:.4f} < {min_edge_matched}")
    if any(abs(value) > max_median for value in score["channel_median_delta"]):
        failures.append(f"calibration: channel median delta {score['channel_median_delta']}")
    if score["ink_covered"] < min_coverage:
        failures.append(f"ink coverage {score['ink_covered']:.4f} < {min_coverage}")
    if score["ink_ratio"] > max_ink_ratio:
        failures.append(f"ink ratio {score['ink_ratio']:.2f} > {max_ink_ratio}")
    return failures
