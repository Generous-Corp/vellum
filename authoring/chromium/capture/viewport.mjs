// SPDX-License-Identifier: MIT
// With the browser launched at the capture scale, Chromium applies that scale
// as zoom, and DOMSnapshot reports layout and text-box bounds and the content
// size in device pixels. Every other geometry source the capture reads (the
// snapshot's offset, client and scroll rects, DOM.getBoxModel, and anything
// measured in the page) stays in CSS pixels, and so does everything that
// consumes the snapshot. Divide the device-pixel fields back to CSS pixels.
export function snapshotToCssPixels(snapshot, deviceScale) {
  if (!(deviceScale > 0) || deviceScale === 1) return snapshot;
  const scaleRects = (rects) => {
    if (!Array.isArray(rects)) return;
    for (const rect of rects)
      if (Array.isArray(rect))
        for (let i = 0; i < rect.length; i += 1) rect[i] /= deviceScale;
  };
  for (const document of snapshot?.documents ?? []) {
    scaleRects(document.layout?.bounds);
    scaleRects(document.textBoxes?.bounds);
    if (typeof document.contentWidth === "number") document.contentWidth /= deviceScale;
    if (typeof document.contentHeight === "number") document.contentHeight /= deviceScale;
  }
  return snapshot;
}

export async function measureAuthoredFrame(cdp) {
  const evaluated = await cdp.call("Runtime.evaluate", {
    expression: `(() => {
      if (!document.body) return null;
      // A body-level style can be injected for origin correction. Select the
      // first child that occupies layout space, not firstElementChild.
      let element = null;
      for (const child of document.body.children) {
        const bounds = child.getBoundingClientRect();
        if (bounds.width > 0 && bounds.height > 0) {
          element = child;
          break;
        }
      }
      if (!element) return null;
      const bounds = element.getBoundingClientRect();
      // getBoundingClientRect() is expressed after ancestor transforms. Fit
      // discovery needs the authored layout box so a fixed design surface
      // scaled into the seed viewport is not mistaken for a smaller design.
      // Keep the transformed bounds above as the capture-space geometry; the
      // intrinsic dimensions are used only to choose and verify the viewport.
      const authoredWidth = Number(element.offsetWidth);
      const authoredHeight = Number(element.offsetHeight);
      return {
        x: bounds.left + window.scrollX,
        y: bounds.top + window.scrollY,
        width: bounds.width,
        height: bounds.height,
        authoredWidth: authoredWidth > 0 ? authoredWidth : bounds.width,
        authoredHeight: authoredHeight > 0 ? authoredHeight : bounds.height,
      };
    })()`,
    returnByValue: true,
  });
  const frame = evaluated.result?.value;
  if (!frame || ![frame.x, frame.y, frame.width, frame.height,
    frame.authoredWidth, frame.authoredHeight].every(Number.isFinite) ||
      frame.width <= 0 || frame.height <= 0 ||
      frame.authoredWidth <= 0 || frame.authoredHeight <= 0) {
    return null;
  }
  return frame;
}

export function verifyAuthoredViewport(frame, target) {
  if (Math.ceil(frame.authoredWidth) !== target.width ||
      Math.ceil(frame.authoredHeight) !== target.height) {
    const error = new Error(
      `authored frame changed from ${target.width}x${target.height} to ` +
      `${frame.authoredWidth}x${frame.authoredHeight} after one same-target reload`);
    error.code = "capture-authored-viewport-nonconvergent";
    throw error;
  }
  const epsilon = 0.01;
  if (frame.x < -epsilon || frame.y < -epsilon ||
      frame.x + frame.width > target.width + epsilon ||
      frame.y + frame.height > target.height + epsilon) {
    const error = new Error(
      `authored frame (${frame.x}, ${frame.y}, ${frame.width}, ` +
      `${frame.height}) is not contained by derived viewport ` +
      `${target.width}x${target.height}`);
    error.code = "capture-authored-frame-not-contained";
    throw error;
  }
}

export async function setCaptureViewport(cdp, width, height, dpr) {
  await cdp.call("Emulation.setDeviceMetricsOverride", {
    width,
    height,
    deviceScaleFactor: dpr,
    mobile: false,
    screenWidth: width,
    screenHeight: height,
  });
}

export function authoredFrameUnavailable(message) {
  const error = new Error(message);
  error.code = "capture-authored-frame-unavailable";
  return error;
}

// The width correction grows the viewport so content the viewport centres is
// re-centred inside it. Three cases can survive it, and only one has a width
// that would help: content anchored left of the origin never moves; raw bounds
// from a descendant clipped by an overflow ancestor may describe no painted
// pixels at all; and a layout whose own width tracks the viewport moves the
// edge the correction was chasing and can still resolve at an authored width.
// Naming a width as the sole remedy sent callers of the first two kinds round
// a loop that could not terminate, so report every known cause rather than
// asserting the one that happens to carry a fix.
export function negativeLeftOverflowError(left, pinnedWidth) {
  const attempt = pinnedWidth === undefined
    ? "one bounded viewport correction"
    : `a pinned ${pinnedWidth}px viewport width`;
  const remedy = pinnedWidth === undefined
    ? "Pass --width with the authored width if the layout resolves at one " +
      "specific viewport width."
    : `The layout does not resolve at ${pinnedWidth}px; another --width may ` +
      "still resolve it, but no width recovers anchored content.";
  const error = new Error(
    `content still begins at x=${left}px after ${attempt}. The extent may ` +
    "include a descendant whose overflow-hidden ancestor clips those pixels, " +
    "or something anchors content left of the document origin (an absolutely positioned " +
    "element at a negative left, position: fixed, or a negative margin on " +
    "<html>), which no viewport width moves, or the layout's own width " +
    `tracks the viewport, so widening chases itself. ${remedy}`);
  error.code = "capture-negative-overflow";
  return error;
}
