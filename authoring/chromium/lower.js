// SPDX-License-Identifier: MIT
"use strict";

// Browser-capture IR -> the JSX-like contract consumed by Vellum authoring.
// This is the JavaScript equivalent of Pulp's lower-via-prop-applier and
// design_js_capture_lowering paths. It deliberately returns plain data so a
// host can choose its own renderer.

function finiteNumber(value, fallback = 0) {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

function attributes(node) {
  return node.attributes && typeof node.attributes === "object" ? node.attributes : {};
}

function attr(node, key) {
  const value = attributes(node)[key];
  return value === undefined || value === null ? undefined : String(value);
}

function htmlNumber(node, key) {
  const value = attr(node, key);
  if (value === undefined || value.trim() === "") return undefined;
  const number = Number(value);
  return Number.isFinite(number) ? number : undefined;
}

function radioGroup(value) {
  if (!value) return 0;
  let hash = 2166136261;
  for (const byte of Buffer.from(value, "utf8")) hash = Math.imul(hash ^ byte, 16777619);
  return (hash & 0x7fffffff) | 1;
}

function uaControl(node) {
  if (attr(node, "native_theme") !== "native") return undefined;
  const control = attr(node, "ua_control");
  if (!["range", "checkbox", "radio", "button"].includes(control)) return undefined;
  const scheme = (attr(node, "ua_color_scheme") || "").includes("dark") &&
    !(attr(node, "ua_color_scheme") || "").includes("light") ? "dark" : "light";
  const state = {
    control,
    scheme,
    disabled: attr(node, "ua_disabled") !== undefined,
  };
  if (control === "button") return state;
  const accent = attr(node, "ua_accent");
  if (accent && !/^\s*(?:auto|none)\s*$/i.test(accent)) state.accent = accent;
  if (control === "range") {
    state.min = htmlNumber(node, "ua_min") ?? 0;
    state.max = htmlNumber(node, "ua_max") ?? 100;
    const step = attr(node, "ua_step");
    state.step = step === "any" ? 0 : (htmlNumber(node, "ua_step") > 0 ? htmlNumber(node, "ua_step") : 1);
    const midpoint = state.max < state.min ? state.min : state.min + (state.max - state.min) / 2;
    state.value = htmlNumber(node, "ua_value") ?? midpoint;
  } else {
    state.checked = attr(node, "ua_checked") === "1";
    if (control === "radio") state.radio_group = radioGroup(attr(node, "ua_radio_group"));
  }
  return state;
}

function captureRect(node) {
  const dpr = htmlNumber(node, "browser_box_paint_dpr");
  const left = htmlNumber(node, "browser_box_paint_left_px");
  const top = htmlNumber(node, "browser_box_paint_top_px");
  const right = htmlNumber(node, "browser_box_paint_right_px");
  const bottom = htmlNumber(node, "browser_box_paint_bottom_px");
  if (!(dpr > 0 && right > left && bottom > top &&
        [dpr, left, top, right, bottom].every(Number.isFinite))) return undefined;
  return { x: left / dpr, y: top / dpr, width: (right - left) / dpr,
    height: (bottom - top) / dpr, dpr };
}

function faithfulImage(node) {
  if (node.render_mode !== "faithful_capture") return node;
  if (!node.capture_asset_id) throw new TypeError("faithful_capture node requires capture_asset_id");
  const children = Array.isArray(node.children) ? node.children : [];
  return {
    ...node,
    type: "image",
    audio_widget: "none",
    render_mode: "normal",
    children: children.filter((child) => child.audio_widget && child.audio_widget !== "none"),
    alternate_frames: [],
    attributes: { ...attributes(node), asset_ref: node.capture_asset_id },
  };
}

function lowerNode(input) {
  const node = faithfulImage(input || {});
  const props = {};
  for (const field of ["layout", "paint", "text"]) {
    if (node[field] && typeof node[field] === "object") Object.assign(props, node[field]);
  }
  const anchor = node.stable_anchor_id;
  if (anchor !== undefined) {
    props.key = anchor;
    props["data-pulp-anchor"] = anchor;
  }
  if (node.meta?.role) props["data-pulp-role"] = node.meta.role;
  const control = uaControl(node);
  if (control) props["data-vellum-ua-control"] = control;
  const rect = captureRect(node);
  if (rect) props["data-vellum-captured-paint-rect"] = rect;
  if (node.attributes?.asset_ref) props.asset_ref = node.attributes.asset_ref;
  const children = (Array.isArray(node.children) ? node.children : []).map(lowerNode);
  return { tag: node.tag || node.type || "View", props, children };
}

function lowerChromiumCapture(root) {
  return lowerNode(root);
}

function flattenLoweredTree(root) {
  const out = [];
  function visit(node, depth) {
    out.push({ tag: node.tag, props: node.props, depth });
    for (const child of node.children) visit(child, depth + 1);
  }
  visit(root, 0);
  return out;
}

module.exports = { flattenLoweredTree, lowerChromiumCapture, lowerNode, uaControl };
