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
# asks the question a person asks: does the panel look the same? Colour is
# compared in linear light, where blending averages, so an anti-aliased edge
# pixel sits near the true blend of its neighbours instead of far from both in
# gamma space. A pixel may match a neighbour within `slack` pixels so a one-pixel
# anti-aliasing shift is not an error while a moved element still is.

_SRGB_TO_LINEAR = tuple(
    (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    for c in (value / 255.0 for value in range(256)))
_DELTA_SCALE = 100.0 / 3 ** 0.5   # black against white is 100


def _delta_e(left: bytes, right: bytes) -> float:
    """Distance between two RGBA pixels in linear-light sRGB, 0 to 100.

    Alpha is ignored: both a browser screenshot and a native capture are
    opaque, and a transparent pixel has no colour to compare.
    """
    lin = _SRGB_TO_LINEAR
    return _DELTA_SCALE * (
        (lin[left[0]] - lin[right[0]]) ** 2
        + (lin[left[1]] - lin[right[1]]) ** 2
        + (lin[left[2]] - lin[right[2]]) ** 2) ** 0.5


def _modal_pixel(image: RgbaImage) -> bytes:
    counts: dict[bytes, int] = {}
    pixels = image.pixels
    for offset in range(0, len(pixels), 4):
        key = pixels[offset:offset + 3]
        counts[key] = counts.get(key, 0) + 1
    return max(counts, key=counts.__getitem__)


def score_panel(reference: RgbaImage, actual: RgbaImage, *, tolerance: float = 2.0,
                slack: int = 1) -> dict[str, Any]:
    """Score `actual` against `reference` over the whole image.

    Reports the fraction of pixels that match within `tolerance` (a pixel may
    match any reference pixel within `slack`), the median and mean distance,
    and `ink_coverage`: of the pixels the reference draws over its page colour,
    the fraction the actual also draws over its own. A blank render matches a
    plain page almost everywhere but covers none of its ink.
    """
    if reference.width != actual.width or reference.height != actual.height:
        raise PngError("Reference and actual image dimensions differ")
    if tolerance < 0 or isinstance(slack, bool) or slack < 0:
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

    best_distances: list[float] = []
    matched = 0
    total = 0.0
    ref_page, act_page = _modal_pixel(reference), _modal_pixel(actual)
    ink = covered = 0
    for row in range(height):
        start = row * stride
        same_row = ref[start:start + stride] == act[start:start + stride]
        for column in range(width):
            offset = start + column * 4
            mine = act[offset:offset + 4]
            theirs = ref[offset:offset + 4]
            if same_row or mine == theirs:
                best = 0.0
            else:
                best = distance(mine, theirs)
                if best > tolerance:
                    for dy in range(-slack, slack + 1):
                        y = row + dy
                        if not 0 <= y < height:
                            continue
                        for dx in range(-slack, slack + 1):
                            x = column + dx
                            if (dx or dy) and 0 <= x < width:
                                candidate = (y * width + x) * 4
                                best = min(best, distance(mine, ref[candidate:candidate + 4]))
                        if best <= tolerance:
                            break
            best_distances.append(best)
            total += best
            matched += best <= tolerance
            if theirs[:3] != ref_page[:3]:
                ink += 1
                covered += mine[:3] != act_page[:3]
    best_distances.sort()
    count = len(best_distances)
    return {
        "schema": "vellum.panel-score.v1",
        "dimensions": {"width": width, "height": height},
        "tolerance": tolerance, "slack": slack,
        "pixels": count,
        "matched_fraction": matched / count,
        "median_delta_e": best_distances[count // 2],
        "mean_delta_e": total / count,
        "ink_pixels": ink,
        "ink_coverage": (covered / ink) if ink else 1.0,
    }


def judge_panel(score: dict[str, Any], *, min_matched: float, max_median: float,
                min_coverage: float) -> list[str]:
    """Return the reasons a panel score fails, empty when it passes."""
    failures = []
    if score["matched_fraction"] < min_matched:
        failures.append(f"matched {score['matched_fraction']:.4f} < {min_matched}")
    if score["median_delta_e"] > max_median:
        failures.append(f"median {score['median_delta_e']:.3f} > {max_median}")
    if score["ink_coverage"] < min_coverage:
        failures.append(f"ink coverage {score['ink_coverage']:.4f} < {min_coverage}")
    return failures
