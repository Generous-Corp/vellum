// SPDX-License-Identifier: MIT
"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { flattenLoweredTree, lowerChromiumCapture, lowerNode, uaControl } = require("./lower.js");

test("flattens layout, paint, text, anchors, roles, and descendants", () => {
  const tree = lowerNode({ stable_anchor_id: "root", tag: "View", layout: { width: 80 },
    paint: { backgroundColor: "#123" }, text: { fontSize: 12 }, meta: { role: "panel" },
    children: [{ stable_anchor_id: "label", tag: "Label", text: { text: "Gain" } }] });
  assert.deepEqual(tree.props, { width: 80, backgroundColor: "#123", fontSize: 12, key: "root",
    "data-pulp-anchor": "root", "data-pulp-role": "panel" });
  assert.deepEqual(flattenLoweredTree(tree).map(({ tag, depth }) => ({ tag, depth })),
    [{ tag: "View", depth: 0 }, { tag: "Label", depth: 1 }]);
});

test("faithful capture becomes one image and keeps only interactive overlays", () => {
  const tree = lowerChromiumCapture({ render_mode: "faithful_capture", capture_asset_id: "shot",
    tag: "Panel", children: [{ tag: "decor", audio_widget: "none" }, { tag: "Knob", audio_widget: "knob" }] });
  assert.equal(tree.tag, "Panel");
  assert.equal(tree.children.length, 1);
  assert.equal(tree.children[0].tag, "Knob");
  assert.equal(tree.props.asset_ref, "shot");
});

test("faithful capture refuses an absent asset and validates paint geometry", () => {
  assert.throws(() => lowerNode({ render_mode: "faithful_capture" }), /capture_asset_id/);
  const rect = lowerNode({ tag: "View", attributes: {
    browser_box_paint_dpr: "2", browser_box_paint_left_px: "4", browser_box_paint_top_px: "6",
    browser_box_paint_right_px: "14", browser_box_paint_bottom_px: "26" }, children: [] });
  assert.deepEqual(rect.props["data-vellum-captured-paint-rect"],
    { x: 2, y: 3, width: 5, height: 10, dpr: 2 });
  const invalid = lowerNode({ tag: "View", attributes: { browser_box_paint_dpr: "0" } });
  assert.equal(invalid.props["data-vellum-captured-paint-rect"], undefined);
});

test("UA controls mirror Chromium defaults, state, and radio grouping", () => {
  const range = uaControl({ attributes: { native_theme: "native", ua_control: "range",
    ua_color_scheme: "dark", ua_min: "-2", ua_max: "8", ua_step: "any", ua_value: "3", ua_disabled: "" } });
  assert.deepEqual(range, { control: "range", scheme: "dark", disabled: true, min: -2, max: 8, step: 0, value: 3 });
  const radio = uaControl({ attributes: { native_theme: "native", ua_control: "radio",
    ua_radio_group: "mode", ua_checked: "1" } });
  assert.equal(radio.checked, true);
  assert.equal(radio.radio_group, uaControl({ attributes: { native_theme: "native", ua_control: "radio", ua_radio_group: "mode" } }).radio_group);
  assert.notEqual(radio.radio_group, 0);
});
