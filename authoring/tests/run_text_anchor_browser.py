#!/usr/bin/env python3
"""Imported centred and right-aligned labels stay where the browser puts them.

The page is captured by the importer's own browser capture, once as authored
and once per changed string. The captured design is then drawn natively with
that string changed, and the ink is compared with the box Chrome measured.

usage: run_text_anchor_browser.py <vellum-text-anchor-render> <node>
Exit 77 when no Chrome is installed.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "cli"))

from vellum_interaction import SCHEMA  # noqa: E402
import vellum_web_backend as web  # noqa: E402

VIEWPORT = {"width": 420, "height": 280}
# Ink sits inside its glyph box by the side bearings, which differ per glyph.
TOLERANCE = 1.75
LABELS = {
    # original: (alignment, shorter, longer)
    "Medium": ("center", "6%", "Very high"),
    "Play the keyboard": ("center", "Gong", "Gong struck at the deep centre of it"),
    "Ready": ("center", "On", "Waiting for a note"),
    "Shimmer": ("center", "Air", "Hammered tone"),
    "All": ("center", "A", "All of them"),
    "1 : 4 : 10": ("end", "1 : 4", "1 : 3.90 : 9.20"),
    "12 ms": ("end", "1 ms", "1250 ms"),
    "Padded value": ("end", "Pad", "Long padded value"),
    "Nested value": ("end", "Nest", "Long nested value"),
}


def page(texts: dict[str, str]) -> str:
    def label(original: str) -> str:
        return texts.get(original, original)

    column = "display:flex;flex-direction:column;align-items:center;position:absolute"
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
@font-face {{ font-family: Inter; src: url(Inter-Regular.ttf); }}
html, body {{ margin: 0; background: #101010; color: #ffffff; font: 12px Inter; }}
div {{ line-height: 16px; }}
.n {{ white-space: nowrap; }}
</style></head><body>
<div style="{column};left:20px;top:10px;width:96px"><div class="n">{label("Medium")}</div></div>
<div style="{column};left:20px;top:40px;width:360px"><div>{label("Play the keyboard")}</div></div>
<div style="position:absolute;left:120px;top:70px;width:200px;text-align:center">{label("Ready")}</div>
<div style="{column};left:300px;top:10px;width:96px"><div class="n">{label("Shimmer")}</div></div>
<div style="{column};left:150px;top:100px;width:120px"><div class="n"
 style="padding:0 10px;background:#333333">{label("All")}</div></div>
<div style="position:absolute;left:40px;top:130px;width:200px;text-align:right">{label("1 : 4 : 10")}</div>
<div style="position:absolute;left:40px;top:160px;width:240px;display:flex;justify-content:space-between">
<div>Bars</div><div class="n" style="width:100px;text-align:right">{label("12 ms")}</div></div>
<div style="position:absolute;left:20px;top:200px">Left stays put</div>
<div style="position:absolute;left:40px;top:225px;width:200px;padding:0 12px;text-align:right"
 class="n">{label("Padded value")}</div>
<div style="{column};align-items:flex-end;left:40px;top:250px;width:200px">
<div class="n"><span>{label("Nested value")}</span></div></div>
</body></html>"""


def capture(work: Path, name: str, texts: dict[str, str]) -> dict:
    tree = work / name
    tree.mkdir()
    shutil.copyfile(REPO / "framework/external/fonts/Inter-Regular.ttf", tree / "Inter-Regular.ttf")
    (tree / "index.html").write_text(page(texts), encoding="utf-8")
    captured: list[dict] = []
    lower = web.lower_dom_snapshot

    def keep(*args, **kwargs):
        root, assets, evidence = lower(*args, **kwargs)
        captured.append(root)
        return root, assets, evidence

    web.lower_dom_snapshot = keep
    try:
        web.run_html_interaction_capture(tree / "index.html", {
            "schema": SCHEMA, "name": name, "viewport": VIEWPORT,
            "steps": [{"action": "snapshot", "name": "settled"}]})
    finally:
        web.lower_dom_snapshot = lower
    return captured[-1]


def boxes(node: dict, x: float = 0.0, y: float = 0.0) -> dict[str, tuple[float, float, float, float]]:
    """Each text node's absolute box."""
    layout = node.get("properties", {}).get("layout", {})
    x, y = x + layout.get("x", 0), y + layout.get("y", 0)
    found = {}
    if node.get("kind") == "text" and "width" in layout:
        found[node["text"]] = (x, y, layout["width"], layout["height"])
    for child in node.get("children", []):
        found.update(boxes(child, x, y))
    return found


class Renderer:
    def __init__(self, tool: str, node: str, work: Path, root: dict) -> None:
        self.tool, self.node, self.work, self.count = tool, node, work, 0
        self.root = work / "root.json"
        self.root.write_text(json.dumps(root), encoding="utf-8")

    def draw(self, changes: dict[str, str], *flags: str) -> tuple[int, int, bytes]:
        self.count += 1
        stem = self.work / f"draw{self.count}"
        edits, tree, pixels = (Path(f"{stem}{suffix}") for suffix in (".changes", ".tree", ".rgba"))
        edits.write_text(json.dumps(changes), encoding="utf-8")
        script = REPO / "authoring/tests/text_anchor_tree.mjs"
        subprocess.run([self.node, str(script), str(self.root), str(edits), str(tree), *flags], check=True)
        subprocess.run([self.tool, str(tree), str(pixels)], check=True)
        width, height, data = pixels.read_bytes().split(b"\n", 2)
        return int(width), int(height), data

    def ink(self, original: str, text: str, *flags: str) -> tuple[float, float]:
        """The left and right edge of one label's ink, in CSS pixels."""
        width, height, shown = self.draw({original: text}, *flags)
        _, _, blank = self.draw({original: " "}, *flags)
        columns = [x for y in range(height) for x in range(width)
                   if shown[(y * width + x) * 4] - blank[(y * width + x) * 4] > 96]
        assert columns, f"{text!r} drew nothing"
        return min(columns) / 2, (max(columns) + 1) / 2


def main() -> int:
    tool, node = sys.argv[1:3]
    failures = []
    with tempfile.TemporaryDirectory(prefix="vellum-text-anchor-") as temporary:
        work = Path(temporary).resolve()
        try:
            original = capture(work, "original", {})
        except web.BackendFailure as error:
            if error.status == "capability_unavailable":
                print(f"skipped: {error}")
                return 77
            raise
        renderer = Renderer(tool, node, work, original)

        # Unchanged text draws byte for byte as a file without anchors does.
        if renderer.draw({}) != renderer.draw({}, "strip"):
            failures.append("unchanged text drew differently with anchors")

        for index, name in ((1, "shorter"), (2, "longer")):
            texts = {label: values[index] for label, values in LABELS.items()}
            expected = boxes(capture(work, name, texts))
            for label, values in LABELS.items():
                text = values[index]
                x, _, width, _ = expected[text]
                left, right = renderer.ink(label, text)
                if values[0] == "center":
                    off = (left + right) / 2 - (x + width / 2)
                else:
                    off = right - (x + width)
                print(f"{name:8} {values[0]:6} {text!r}: off by {off:+.2f}px")
                if abs(off) > TOLERANCE:
                    failures.append(f"{text!r} is {off:+.2f}px from the browser")
                if index == 2:
                    # Control: without its anchor the longer string drifts off.
                    left, right = renderer.ink(label, text, "strip")
                    drift = (left + right) / 2 - (x + width / 2) if values[0] == "center" \
                        else right - (x + width)
                    if abs(drift) <= TOLERANCE:
                        failures.append(f"{text!r} stays put without its anchor, so it proves nothing")
    for failure in failures:
        print("FAIL", failure)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
