#!/usr/bin/env python3
"""HTML import looks like Chrome: the whole native panel is scored against
Chrome's own screenshot of the page.

``test_html_import_geometry.py`` proves every box and selected material values.
This scores every pixel, so a missing shadow, font or gradient that moves no
box and no checked value still counts. The page is captured in Chrome, imported,
built, and painted by the app host at Chrome's viewport and device pixel ratio;
`vellum_image_compare.score_panel` then compares the two images in linear light
with a one-pixel slack, and the numbers are printed so a regression shows as a
number, not a pass.

Controls, each scored against the same Chrome screenshot:
- the design with its paint and text groups removed must fail the verdict the
  clean render passes;
- a blank page-coloured image must fail it (it matches most pixels but covers
  none of the ink);
- the clean render shifted four pixels right must score clearly below the
  clean render;
- the fixture with one element moved in its CSS, rendered natively, must score
  below the clean render by more than the noise. One small element is a
  fraction of a percent of the page, so the verdict itself still passes; the
  geometry test names the element.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_html_import_geometry as geometry  # noqa: E402
sys.path.pop(0)
sys.path.insert(0, str(geometry.REPO / "cli"))
from vellum_image_compare import _modal_colour, judge_panel, score_panel  # noqa: E402
from vellum_png import RgbaImage, decode_png_bytes  # noqa: E402
from vellum_web_backend import BackendFailure, chrome_path  # noqa: E402
sys.path.pop(0)

# Verdict thresholds. Measured on two hosts (local, CI): clean matched 0.982 and
# 0.984, edges 0.50; 4 px shift matched 0.971 and 0.974, edges 0.43; moved
# element 0.980 and 0.982. What remains below 1.0 is text anti-aliasing and
# gradient rasterisation that differ between Chrome and the native renderer, and
# it differs between hosts by more than a moved element changes the score, so
# the absolute bounds catch a shift (through the edge score) and gross failures,
# while the moved element is judged against the clean score of the same run.
THRESHOLDS = {"min_matched": 0.97, "min_edge_matched": 0.46, "min_coverage": 0.9}


def chrome_screenshot(envelope: dict) -> tuple[RgbaImage, dict, int]:
    """Chrome's own pixels for the settled page, its viewport and device pixel ratio."""
    evidence = envelope["root"]["properties"]["captureEvidence"]
    image = decode_png_bytes(base64.b64decode(evidence["screenshot"]["data"], validate=True))
    viewport = envelope["viewport"]
    scale, remainder = divmod(image.width, viewport["width"])
    assert remainder == 0 and scale in (1, 2), (image.width, viewport)
    assert image.height == viewport["height"] * scale, (image.height, viewport)
    return image, viewport, scale


def sized_to(design: Path, viewport: dict, work: Path) -> Path:
    """A copy of the design whose root is Chrome's viewport. The import leaves
    the root unsized (Chrome's window is not the project's viewport), so the
    native scene would otherwise be the default 800x600 and clip the page."""
    document = json.loads(design.read_text(encoding="utf-8"))
    layout = document["root"]["properties"].setdefault("layout", {})
    layout["width"], layout["height"] = viewport["width"], viewport["height"]
    # Two levels under the project root, as the bundler finds the design's
    # image files at <root>/assets/generated/<name>/files.
    target = design.parent.parent / "sized" / design.name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(document), encoding="utf-8")
    target.with_name("main.bindings.json").write_text(
        design.with_name("main.bindings.json").read_text(encoding="utf-8"), encoding="utf-8")
    return target


def native_capture(host: str, node: str, design: Path, work: Path, viewport: dict,
                   scale: int) -> RgbaImage:
    work.mkdir(parents=True, exist_ok=True)
    design = sized_to(design, viewport, work)
    entry = work / "main.jsx"
    entry.write_text(geometry.ENTRY, encoding="utf-8")
    bundle = work / "bundle.js"
    geometry.run([node, str(geometry.BUILD), str(entry), str(bundle), str(design)],
                 cwd=geometry.BUILD.parents[1])
    capture = work / "capture.png"
    geometry.run([host, "--bundle", str(bundle), "--no-window", "--capture", str(capture),
                  "--capture-scale", str(scale)])
    return geometry.read_png(capture)


def same_size(reference: RgbaImage, actual: RgbaImage, name: str) -> RgbaImage:
    assert (reference.width, reference.height) == (actual.width, actual.height), (
        f"{name}: native capture is {actual.width}x{actual.height}, "
        f"Chrome's screenshot is {reference.width}x{reference.height}")
    return actual


def without_material(design: Path) -> Path:
    document = json.loads(design.read_text(encoding="utf-8"))
    pending = [document["root"]]
    while pending:
        current = pending.pop()
        for group in ("paint", "text"):
            current["properties"].pop(group, None)
        pending.extend(current["children"])
    target = design.parent.parent / "no-material" / design.name
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(document), encoding="utf-8")
    (target.with_name("main.bindings.json")).write_text(
        design.with_name("main.bindings.json").read_text(encoding="utf-8"), encoding="utf-8")
    return target


def page_coloured(reference: RgbaImage) -> RgbaImage:
    return RgbaImage(reference.width, reference.height,
                     bytes((*_modal_colour(reference), 255)) * (reference.width * reference.height))


def shifted_right(image: RgbaImage, offset: int, fill: tuple[int, int, int]) -> RgbaImage:
    rows = []
    for row in range(image.height):
        line = image.pixels[row * image.width * 4:(row + 1) * image.width * 4]
        rows.append(bytes((*fill, 255)) * offset + line[:len(line) - offset * 4])
    return RgbaImage(image.width, image.height, b"".join(rows))


def scored(name: str, reference: RgbaImage, actual: RgbaImage) -> tuple[dict, list[str]]:
    score = score_panel(reference, actual)
    failures = judge_panel(score, **THRESHOLDS)
    print(f"{name}: matched={score['matched_fraction']:.4f} edges={score['edge_matched_fraction']:.4f} "
          f"channelMedian={score['channel_median_delta']} covered={score['ink_covered']:.4f} "
          f"inkRatio={score['ink_ratio']:.2f} "
          f"verdict={'FAIL: ' + '; '.join(failures) if failures else 'pass'}")
    return score, failures


def check_opacity_and_mask(host: str, node: str, work: Path) -> None:
    source = work / "source"
    source.mkdir(parents=True)
    # Separate swatches keep this flat-color fixture above the capture guard.
    swatches = "".join(
        f'<i style="left:{25 * index}px;background:rgb({16 * index},60,30)"></i>'
        for index in range(16)
    )
    (source / "index.html").write_text("""<!doctype html><style>
body { margin: 0; background: white; }
.group { position: absolute; left: 100px; top: 100px; width: 300px; height: 200px; opacity: 0.5; }
.red, .blue { position: absolute; width: 160px; height: 160px; top: 20px; }
.red { background: red; left: 20px; }
.blue { background: blue; left: 80px; }
.ring { position: absolute; left: 500px; top: 100px; width: 80px; height: 80px; border-radius: 50%;
        background: conic-gradient(#d24664 0deg, #d24664 180deg, #1e2832 180deg, #1e2832 360deg);
        mask: radial-gradient(farthest-side, transparent calc(100% - 6px), black calc(100% - 6px)); }
i { position: absolute; top: 350px; width: 23px; height: 23px; }
</style><div class="group"><div class="red"></div><div class="blue"></div></div>
<div class="ring"></div>""" + swatches,
        encoding="utf-8")
    envelope, design = geometry.capture_and_import(source, work / "import", node)
    reference, viewport, scale = chrome_screenshot(envelope)
    native = same_size(reference, native_capture(host, node, design, work / "native", viewport, scale),
                       "group-opacity")

    def sample(frame: RgbaImage, x: int, y: int) -> tuple[int, ...]:
        offset = (y * scale * frame.width + x * scale) * 4
        return tuple(frame.pixels[offset:offset + 4])

    for point in ((150, 150), (220, 150), (300, 150), (430, 150)):
        expected = sample(reference, *point)
        actual = sample(native, *point)
        assert max(abs(a - b) for a, b in zip(actual, expected, strict=True)) <= 1, (point, expected, actual)
    assert sample(reference, 220, 150) == sample(reference, 300, 150), (
        "overlap must composite at the parent's opacity")
    print("group opacity: overlap, single-child regions and page agree with Chrome")

    # A missing mask turns both halves into a solid disc. A missing fill
    # instead leaves the rim as white as the page. Check both cases locally.
    white = (255, 255, 255, 255)
    for point, color in (((540, 140), white), ((509, 140), white), ((571, 140), white),
                         ((503, 140), (30, 40, 50, 255)), ((577, 140), (210, 70, 100, 255)),
                         ((505, 105), white)):
        expected = sample(reference, *point)
        actual = sample(native, *point)
        assert expected == color, (point, expected, color)
        assert max(abs(a - b) for a, b in zip(actual, expected, strict=True)) <= 1, (point, expected, actual)
    print("radial mask: transparent center, both rim colors and outer corner agree with Chrome")


def main() -> int:
    host = sys.argv[1]
    node = sys.argv[2] if len(sys.argv) > 2 else "node"
    reason = geometry.live_browser_skip_reason()
    if reason is not None:
        print(f"SKIP: {reason}")
        return 77
    if not os.environ.get("VELLUM_CHROME_PATH"):
        try:
            chrome_path()
        except BackendFailure as error:
            print(f"SKIP: {error}")
            return 77
    with tempfile.TemporaryDirectory(prefix="vellum-html-pixels-") as temporary:
        work = Path(temporary)
        envelope, design = geometry.import_case("fixture", node, work)
        reference, viewport, scale = chrome_screenshot(envelope)
        native = same_size(
            reference, native_capture(host, node, design, work / "clean", viewport, scale), "clean")
        clean, failures = scored("clean", reference, native)
        assert not failures, (failures, clean)

        _, failures = scored("shifted", reference,
                             shifted_right(native, 4, _modal_colour(reference)))
        assert failures, "a 4 px shift must fail the verdict on its own"

        _, failures = scored("blank", reference, page_coloured(reference))
        assert any("ink coverage" in item for item in failures), failures

        _, failures = scored("no-material", reference, same_size(reference, native_capture(
            host, node, without_material(design), work / "no-material", viewport, scale), "no-material"))
        assert failures, "an import with no paint or text must not pass"

        _, moved_design = geometry.import_case("moved", node, work, css=geometry.MOVE_CSS)
        moved, _ = scored("moved", reference, same_size(reference, native_capture(
            host, node, moved_design, work / "moved", viewport, scale), "moved"))
        assert moved["matched_fraction"] < clean["matched_fraction"] - 0.0005, (moved, clean)
        check_opacity_and_mask(host, node, work / "group-opacity")
    return 0


if __name__ == "__main__":
    sys.exit(main())
