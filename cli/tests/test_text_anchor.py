"""Which captured labels the browser importer keeps centred or right-aligned."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vellum_web_backend import anchor_text_alignment, unclear_alignment  # noqa: E402


def text(value: str, x: float, y: float, width: float, height: float = 14, **styles: str) -> dict:
    return {"kind": "text", "name": "#text", "text": value, "children": [], "properties": {
        "layout": {"x": x, "y": y, "width": width, "height": height},
        "computedStyles": {"font-size": "11px", **styles}}}


def view(x: float, y: float, width: float, height: float, *children: dict,
         paint: dict | None = None, **styles: str) -> dict:
    properties = {"layout": {"x": x, "y": y, "width": width, "height": height},
                  "computedStyles": {key.replace("_", "-"): value for key, value in styles.items()}}
    if paint:
        properties["paint"] = paint
    return {"kind": "view", "name": "div", "children": list(children), "properties": properties}


def anchor(*children: dict, **styles: str) -> tuple[dict | None, list]:
    """The anchor of the last text under a 96px box, and what stayed unclear."""
    root = {"kind": "view", "name": "html", "children": [view(0, 0, 96, 95, *children, **styles)],
            "properties": {}}
    anchor_text_alignment(root)
    found = None
    pending = [root]
    while pending:
        node = pending.pop()
        if node["kind"] == "text":
            found = node["properties"].get("text", {}).get("anchor", found)
        pending.extend(node["children"])
    return found, unclear_alignment(root)


def wrapped_label(value: str, x: float, width: float, **styles: str) -> dict:
    """A label in the shrink-wrapped block and span a browser capture records."""
    return view(x, 80, width, 14, view(0, 0, width, 14, text(value, 0, 0, width, **styles)))


class TextAnchorTests(unittest.TestCase):
    def test_a_flex_column_centres_its_dial_value(self) -> None:
        found, unclear = anchor(wrapped_label("Medium", 27.0469, 41.8906, **{"white-space": "nowrap"}),
                                display="flex", flex_direction="column", align_items="center")
        self.assertEqual(found["align"], "center")
        # In the text node's parent, the shrink-wrapped span: its own centre.
        self.assertAlmostEqual(found["x"] + found["width"] / 2, 41.8906 / 2, places=3)
        self.assertEqual((found["width"], found["text"], unclear), (96.0, "Medium", []))
        self.assertEqual((found["boxX"], found["boxWidth"]), (0, 41.8906))

    def test_nested_padded_alignment_stays_in_the_parent_space(self) -> None:
        for align, align_items, wrapper_x in (("center", "center", 27.0547),
                                             ("end", "flex-end", 49.1094),
                                             ("end", "flow-end", 49.1094)):
            for height in (14, 28):
                with self.subTest(align=align, height=height):
                    label = text("Value", 0, 0, 41.8906, height)
                    span = view(3, 0, 41.8906, height, label)
                    wrapper = view(wrapper_x - 3, 0, 41.8906, height, span)
                    container = view(20, 0, 96, height, wrapper, display="flex",
                                     flex_direction="column", align_items=align_items,
                                     padding_left="5px", padding_right="5px")
                    root = view(10, 0, 200, height, container)
                    anchor_text_alignment(root)
                    found = label["properties"]["text"]["anchor"]
                    parent_x = sum(node["properties"]["layout"]["x"]
                                   for node in (root, container, wrapper, span))
                    self.assertEqual(found["align"], align)
                    self.assertAlmostEqual(found["x"] + parent_x, 35, places=4)
                    self.assertAlmostEqual(found["x"] + parent_x + found["width"],
                                           121, places=4)

    def test_an_empty_sibling_does_not_stop_the_climb(self) -> None:
        value = view(27, 80, 42, 14, view(0, 0, 42, 14, text("Medium", 0, 0, 42)), view(21, 14, 0, 0))
        found, _ = anchor(value, display="flex", flex_direction="column", align_items="center")
        self.assertEqual(found["align"], "center")

    def test_the_widest_label_of_a_centred_stack_is_anchored(self) -> None:
        stack = view(23, 0, 50, 40, view(20, 0, 10, 20), wrapped_label("Widest", 0, 50),
                     display="flex", flex_direction="column", align_items="center")
        stack["children"][1]["properties"]["layout"]["y"] = 20
        found, _ = anchor(stack, display="flex", flex_direction="column", align_items="center")
        self.assertEqual((found["align"], found["x"] + found["width"] / 2), ("center", 25.0))

    def test_text_align_centre_and_right_keep_the_containing_box(self) -> None:
        found, _ = anchor(text("Ready", 33, 0, 30, **{"text-align": "center"}), text_align="center")
        self.assertEqual((found["align"], found["x"], found["width"]), ("center", 0, 96))
        found, _ = anchor(text("1 : 4", 61, 0, 30, **{"text-align": "right"}),
                          text_align="right", padding_right="5px")
        self.assertEqual((found["align"], found["x"], found["width"]), ("end", 0, 91))

    def test_alignment_listed_only_on_the_container_is_inherited(self) -> None:
        for align, x, expected in (("center", 33, "center"), ("right", 66, "end")):
            found, _ = anchor(text("Ready", x, 0, 30), text_align=align)
            self.assertEqual((found or {}).get("align"), expected)
        # The text's own value wins over its container's.
        self.assertIsNone(anchor(text("Ready", 0, 0, 30, **{"text-align": "left"}), text_align="center")[0])

    def test_a_flex_row_reports_its_shared_rightmost_value(self) -> None:
        found, unclear = anchor(wrapped_label("Bars", 0, 20), wrapped_label("1 : 4 : 10", 46, 50),
                          display="flex", justify_content="space-between")
        self.assertIsNone(found)
        self.assertEqual(unclear, [("1 : 4 : 10", "it shares its line with other content")])

    def test_shared_alignment_never_claims_the_siblings_box(self) -> None:
        for height in (14, 28):
            for justify in ("space-between", "flex-end", "center"):
                for nested in (False, True):
                    for alignment in ("left", "center", "right"):
                        with self.subTest(height=height, justify=justify,
                                          nested=nested, alignment=alignment):
                            label = text("Value", 46, 0, 50, height,
                                         **{"text-align": alignment})
                            item = label
                            if nested:
                                label["properties"]["layout"]["x"] = 0
                                item = view(46, 0, 50, height,
                                            view(0, 0, 50, height, label),
                                            text_align=alignment)
                            original = dict(label["properties"]["layout"])
                            found, unclear = anchor(view(0, 0, 20, height), item,
                                                    display="flex", justify_content=justify)
                            self.assertIsNone(found)
                            self.assertEqual(unclear, [("Value", "it shares its line with other content")])
                            self.assertEqual(label["properties"]["layout"], original)
                            self.assertEqual((original["x"], original["width"]),
                                             (0 if nested else 46, 50))

    def test_shared_alignment_also_rejects_a_following_sibling(self) -> None:
        for height in (14, 28):
            for alignment in ("center", "right"):
                label = text("Value", 0, 0, 50, height, **{"text-align": alignment})
                found, unclear = anchor(label, view(76, 0, 20, height),
                                        display="flex", justify_content="space-between")
                self.assertIsNone(found)
                self.assertEqual(unclear, [("Value", "it shares its line with other content")])
                self.assertEqual((label["properties"]["layout"]["x"],
                                  label["properties"]["layout"]["width"]), (0, 50))

    def test_shared_row_can_use_an_items_exclusive_content_box(self) -> None:
        for height in (14, 28):
            for alignment, x, expected in (("center", 10, "center"), ("right", 20, "end")):
                label = text("Value", x, 0, 30, height, **{"text-align": alignment})
                item = view(46, 0, 50, height, label, text_align=alignment)
                found, unclear = anchor(view(0, 0, 20, height), item,
                                        display="flex", justify_content="space-between")
                self.assertEqual((found["align"], found["x"], found["width"]),
                                 (expected, 0, 50))
                self.assertEqual(unclear, [])

    def test_empty_siblings_leave_the_exclusive_alignment_box(self) -> None:
        for height in (14, 28):
            for alignment, x, expected in (("center", 23, "center"), ("right", 46, "end")):
                for empty in (view(0, 0, 0, height), view(0, 0, 20, 0)):
                    label = text("Value", x, 0, 50, height, **{"text-align": alignment})
                    found, unclear = anchor(empty, label, text_align=alignment)
                    self.assertEqual((found["align"], found["x"], found["width"]),
                                     (expected, 0, 96))
                    self.assertEqual(unclear, [])
        self.assertEqual(anchor(text("", 46, 0, 50, 28), view(0, 0, 20, 28),
                                display="flex", justify_content="space-between"), (None, []))

    def test_wrapped_centred_text_wraps_in_the_same_box(self) -> None:
        found, _ = anchor(text("two lines", 8, 0, 80, 28, **{"text-align": "center"}))
        self.assertEqual((found["align"], found["x"], found["width"]), ("center", 0, 96))

    def test_left_aligned_text_is_left_alone_without_a_report(self) -> None:
        self.assertEqual(anchor(text("Cello", 0, 0, 30)), (None, []))

    def test_even_gaps_without_a_centring_style_are_reported(self) -> None:
        found, unclear = anchor(text("Gain", 33, 0, 30))
        self.assertIsNone(found)
        self.assertEqual(unclear, [("Gain", "the gaps are even but no style centres it")])

    def test_a_centred_group_sharing_a_line_is_reported(self) -> None:
        found, unclear = anchor(wrapped_label("i", 18, 10), wrapped_label("Label", 32, 46),
                                display="flex", justify_content="center")
        self.assertIsNone(found)
        self.assertEqual(unclear[0][1], "it shares its line with other content")

    def test_paint_and_padding_do_not_infer_alignment(self) -> None:
        pill = view(10, 0, 50, 20, text("All", 10, 3, 30), paint={"backgroundColor": "#333333"},
                    padding_left="10px", padding_right="10px")
        self.assertEqual(anchor(pill), (None, []))

    def test_exact_fit_aligned_box_is_not_skipped(self) -> None:
        label = view(12, 0, 16, 14, text("12345678", 0, 0, 16), text_align="center")
        found, _ = anchor(label)
        self.assertEqual((found["align"], found["x"], found["width"]), ("center", 0, 16))

    def test_exact_fit_flex_uses_flex_positioning_over_text_align(self) -> None:
        label = view(0, 0, 16, 14, text("12345678", 0, 0, 16), text_align="right")
        found, _ = anchor(label, display="flex", justify_content="center")
        self.assertIsNone(found)

    def test_column_overlap_with_positioned_sibling_is_unclear(self) -> None:
        label = wrapped_label("Value", 27, 42, **{"white-space": "nowrap"})
        sibling = view(20, 80, 12, 14)
        found, unclear = anchor(label, sibling, display="flex", flex_direction="column",
                                align_items="center")
        self.assertIsNone(found)
        self.assertEqual(unclear[0][1], "it shares its line with other content")

    def test_exact_fit_transforms_are_unclear(self) -> None:
        for align in ("center", "right"):
            for where in ("text", "box", "outer"):
                label = text("Value", 0, 0, 40, **({"transform": "scale(2)"} if where == "text" else {}))
                box = view(30, 0, 40, 14, label, text_align=align,
                           **({"transform": "scale(2)"} if where == "box" else {}))
                found, unclear = anchor(box, **({"transform": "scale(2)"} if where == "outer" else {}))
                self.assertIsNone(found, (align, where))
                self.assertEqual(unclear, [("Value", "inside a CSS transform")])

    def test_exact_fit_on_shared_line_is_unclear(self) -> None:
        for align in ("center", "right"):
            label = view(30, 0, 40, 14, text("Value", 0, 0, 40), text_align=align)
            found, unclear = anchor(view(0, 0, 20, 14), label, display="flex")
            self.assertIsNone(found, align)
            self.assertEqual(unclear, [("Value", "it shares its line with other content")])

    def test_transformed_and_shared_line_labels_are_unclear(self) -> None:
        transformed = text("Value", 30, 0, 36, **{"text-align": "center", "transform": "scale(2)"})
        self.assertIsNone(anchor(transformed)[0])
        shared = anchor(wrapped_label("icon", 0, 20), wrapped_label("Value", 30, 40),
                       display="flex", justify_content="center")
        self.assertEqual(shared[1][0][1], "it shares its line with other content")


if __name__ == "__main__":
    unittest.main()
