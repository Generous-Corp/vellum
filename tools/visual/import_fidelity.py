#!/usr/bin/env python3
"""vellum-import-fidelity - surface visual deltas between a design reference PNG
and a Vellum render PNG, so iterating on the importer doesn't require the
user to eyeball Preview.

Usage:
  figma_import_diff.py <reference.png> <render.png> [--out <diff.png>]
                       [--grid 4x3] [--threshold 16]

Output is a single PNG containing four panels:
   ┌─────────────┬─────────────┐
   │  reference  │   render    │
   ├─────────────┼─────────────┤
   │ pixel-diff  │ region-grid │
   │  heatmap    │   scores    │
   └─────────────┴─────────────┘

Plus a stdout summary:
  - overall MSE + max region delta
  - top-K regions sorted by delta (so you see WHERE to look)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fidelity"))
from bitmap_font import draw_text  # noqa: E402
from fidelity_image import Image, open_image  # noqa: E402
from vellum_png import write_png  # noqa: E402


RgbImage = list[list[tuple[int, int, int]]]
DeltaImage = list[list[int]]


def rgb_rows(pixels: list[tuple[int, ...]], width: int) -> RgbImage:
    return [pixels[start:start + width] for start in range(0, len(pixels), width)]


def rgba_canvas(pixels: list[tuple[int, ...]], width: int, height: int) -> bytearray:
    return bytearray(Image(width, height, pixels, "RGB").to_rgba().pixels)


def canvas_rows(canvas: bytearray, width: int) -> RgbImage:
    return rgb_rows(list(zip(canvas[0::4], canvas[1::4], canvas[2::4])), width)


def load_rgb(path: Path) -> RgbImage:
    image = open_image(path, "RGB")
    return rgb_rows(image.getdata(), image.width)


def fit_to(arr: RgbImage, target_hw: tuple[int, int]) -> RgbImage:
    """Resize an RGB image to (h, w) using the repository's PNG resampler."""
    height, width = target_hw
    source = Image(len(arr[0]), len(arr), [pixel for row in arr for pixel in row], "RGB")
    resized = source.resize_lanczos((width, height))
    return rgb_rows(resized.getdata(), width)


def pixel_delta(a: RgbImage, b: RgbImage) -> DeltaImage:
    """Return per-pixel mean absolute difference in the range 0..255."""
    return [[sum(abs(x - y) for x, y in zip(left, right)) // 3
             for left, right in zip(row_a, row_b)]
            for row_a, row_b in zip(a, b)]


def heatmap(delta: DeltaImage) -> RgbImage:
    """Black to red to yellow to white heatmap from a uint8 delta map."""
    def channel(value: float, start: float) -> int:
        return max(0, min(255, int((value - start) * 3.0 * 255)))
    return [[(channel(value / 255.0, 0.0),
              channel(value / 255.0, 0.33),
              channel(value / 255.0, 0.66)) for value in row] for row in delta]


def region_scores(delta: DeltaImage, grid: tuple[int, int]) -> list[list[float]]:
    """Compute mean delta per grid cell."""
    rows, cols = grid
    h, w = len(delta), len(delta[0])
    out = [[0.0 for _ in range(cols)] for _ in range(rows)]
    for r in range(rows):
        for c in range(cols):
            y0 = (r * h) // rows
            y1 = ((r + 1) * h) // rows
            x0 = (c * w) // cols
            x1 = ((c + 1) * w) // cols
            values = [value for row in delta[y0:y1] for value in row[x0:x1]]
            out[r][c] = sum(values) / len(values)
    return out


def annotate_grid(base: RgbImage, scores: list[list[float]], grid: tuple[int, int]) -> RgbImage:
    """Overlay region scores onto a copy of `base`."""
    height, width = len(base), len(base[0])
    pixels = [pixel for row in base for pixel in row]
    rows, cols = grid
    h, w = height, width
    smax = max((max(row) for row in scores), default=0.0)
    smax = max(smax, 1.0)
    for r in range(rows):
        for c in range(cols):
            y0 = (r * h) // rows
            y1 = ((r + 1) * h) // rows
            x0 = (c * w) // cols
            x1 = ((c + 1) * w) // cols
            s = float(scores[r][c])
            alpha = int((s / smax) * 180)
            for x in range(x0, x1):
                for y in (y0, y1 - 1):
                    if 0 <= y < height:
                        pixels[y * width + x] = (255, 0, 0)
            for y in range(y0, y1):
                for x in (x0, x1 - 1):
                    if 0 <= x < width:
                        pixels[y * width + x] = (255, 0, 0)
            for y in range(y0 + 1, y1 - 1):
                for x in range(x0 + 1, x1 - 1):
                    old = pixels[y * width + x]
                    pixels[y * width + x] = tuple(
                        (old[channel] * (255 - alpha) + (255 if channel == 0 else 0) * alpha) // 255
                        for channel in range(3)
                    )
    canvas = rgba_canvas(pixels, width, height)
    for r in range(rows):
        for c in range(cols):
            draw_text(canvas, width, height, c * w // cols + 6, r * h // rows + 4,
                      f"{scores[r][c]:.0f}", (255, 255, 255), 2)
    return canvas_rows(canvas, width)


def compose_quadrants(panels: list[RgbImage]) -> RgbImage:
    """Lay out four equal-size RGB panels in a 2×2 grid with thin separators."""
    assert len(panels) == 4
    h, w = len(panels[0]), len(panels[0][0])
    sep = 4
    out = [[(32, 32, 32) for _ in range(w * 2 + sep)] for _ in range(h * 2 + sep)]
    for panel, y, x in ((panels[0], 0, 0), (panels[1], 0, w + sep),
                        (panels[2], h + sep, 0), (panels[3], h + sep, w + sep)):
        for row in range(h):
            out[y + row][x:x + w] = panel[row]
    return out


def label_panel(arr: RgbImage, text: str) -> RgbImage:
    """Draw a black bar at the top of `arr` with the panel label."""
    height, width = len(arr), len(arr[0])
    pixels = [pixel for row in arr for pixel in row]
    bar_h = 36
    for y in range(min(bar_h, height)):
        for x in range(width):
            old = pixels[y * width + x]
            pixels[y * width + x] = tuple(value // 5 for value in old)
    canvas = rgba_canvas(pixels, width, height)
    draw_text(canvas, width, height, 10, 6, text, (255, 255, 255), 3)
    return canvas_rows(canvas, width)


def parse_grid(s: str) -> tuple[int, int]:
    parts = s.lower().split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"--grid must be like 4x3, got {s!r}")
    return int(parts[0]), int(parts[1])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="figma-import visual diff")
    ap.add_argument("reference", type=Path)
    ap.add_argument("render", type=Path)
    ap.add_argument(
        "--out",
        type=Path,
        default=Path("/tmp/vellum-import-fidelity.png"),
        help="output composite PNG (default /tmp/vellum-import-fidelity.png)",
    )
    ap.add_argument(
        "--grid",
        type=parse_grid,
        default=(4, 4),
        help="region grid rows x cols (default 4x4)",
    )
    ap.add_argument("--threshold", type=float, default=16.0,
                    help="region delta threshold to flag (default 16)")
    ap.add_argument("--top", type=int, default=6,
                    help="print top-K offending regions (default 6)")
    args = ap.parse_args(argv)

    if not args.reference.exists():
        print(f"reference not found: {args.reference}", file=sys.stderr)
        return 2
    if not args.render.exists():
        print(f"render not found: {args.render}", file=sys.stderr)
        return 2

    ref = load_rgb(args.reference)
    rnd = load_rgb(args.render)

    # Downscale to preserve alignment and avoid interpolation halos.
    target_h = min(len(ref), len(rnd))
    target_w = min(len(ref[0]), len(rnd[0]))
    ref_n = fit_to(ref, (target_h, target_w))
    rnd_n = fit_to(rnd, (target_h, target_w))

    delta = pixel_delta(ref_n, rnd_n)
    delta_values = [value for row in delta for value in row]
    overall = sum(delta_values) / len(delta_values)
    overall_max = float(max(delta_values))

    scores = region_scores(delta, args.grid)

    rows, cols = args.grid
    flat = [
        (float(scores[r][c]), r, c)
        for r in range(rows)
        for c in range(cols)
    ]
    flat.sort(reverse=True)

    print(f"vellum-import-fidelity: {args.reference.name} vs {args.render.name}")
    print(f"  normalized to {target_w}x{target_h}")
    print(f"  overall mean delta: {overall:.2f}  max: {overall_max:.0f}")
    print(f"  region grid {rows}x{cols}  threshold: {args.threshold}")
    print(f"  top {args.top} offending regions (row,col -> mean delta):")
    for s, r, c in flat[: args.top]:
        marker = "!" if s > args.threshold else " "
        print(f"   {marker} ({r},{c}) -> {s:6.2f}")

    panels = [
        label_panel(ref_n, "reference (reference)"),
        label_panel(rnd_n, "render (vellum)"),
        label_panel(heatmap(delta), f"pixel-diff (mean={overall:.1f})"),
        label_panel(annotate_grid(rnd_n, scores, args.grid),
                    f"region scores ({rows}x{cols})"),
    ]
    out = compose_quadrants(panels)
    height, width = len(out), len(out[0])
    image = Image(width, height, [pixel for row in out for pixel in row], "RGB")
    write_png(args.out, image.to_rgba())
    print(f"  wrote {args.out}")

    return 0 if overall <= args.threshold else 1


if __name__ == "__main__":
    sys.exit(main())
