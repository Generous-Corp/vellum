"""Print how the design tool draws Pulp's two golden strings, at 1x and enlarged. Diagnostic only."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
import test_design_tool as t
case = t.DesignSceneTests("test_pulp_font_goldens"); case.setUp()
for index, size, ascent, descent in ((0, 14, 0.96875, 0.2412), (2, 12, 1.02, 0.3)):
    for family in (None, "Jost"):
        for scale in (1, 2, 8):
            document = json.loads(json.dumps(case.cases["fonts"]))
            node = document["root"]["children"][index]
            node["properties"]["layout"] = {"x": 4, "y": 22 - (20 + size * (ascent - descent)) / 2}
            node["properties"]["text"]["color"] = "#000000"
            if family: node["properties"]["text"]["fontFamily"] = family
            node["extensions"]["dev.vellum.figma-plugin.v1"]["unmaterialized"]["style"]["line_height"] = 20
            root = {**document["root"], "children": [node]}
            root["properties"] = {"layout": {"width": 128, "height": 32}, "paint": {"backgroundColor": "#ffffff"}}
            rows = case.draw({**document, "root": root}, "--scale", str(scale))[0].rows
            dark = [(x, y, p) for y, row in enumerate(rows) for x, p in enumerate(row) if p[0] < 255]
            xs = [d[0] for d in dark]; ys = [d[1] for d in dark]
            print(json.dumps({"platform": sys.platform, "text": node["text"], "family": family, "scale": scale,
                "ink": len(dark), "ink_per_1x": round(len(dark) / scale**2, 1),
                "darkness": sum(255 - d[2][0] for d in dark), "darkness_per_1x": round(sum(255 - d[2][0] for d in dark) / scale**2, 1),
                "coloured": sum(len(set(d[2][:3])) > 1 for d in dark),
                "box_1x": [round(v / scale, 2) for v in (min(xs), min(ys), max(xs) + 1, max(ys) + 1)]}))
            if scale == 1 and not family:
                for row in rows[8:27]:
                    print("".join(" .:-=+*#%@"[(255 - p[0]) * 9 // 255] for p in row[:88]).rstrip())
case.doCleanups()
