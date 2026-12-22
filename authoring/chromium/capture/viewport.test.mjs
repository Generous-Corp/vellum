// SPDX-License-Identifier: MIT
import assert from "node:assert/strict";
import test from "node:test";
import { runInNewContext } from "node:vm";

import {
  measureAuthoredFrame, snapshotToCssPixels, verifyAuthoredViewport,
} from "./viewport.mjs";

test("snapshot geometry is in CSS pixels while DOM rects stay untouched", () => {
  const doc = {
    contentWidth: 640, contentHeight: 480,
    layout: { bounds: [[20, 22, 240, 80]], offsetRects: [[10, 11, 120, 40]] },
    textBoxes: { bounds: [[24, 26, 50, 30]] },
  };
  const snapshot = { documents: [doc] };
  assert.equal(snapshotToCssPixels(snapshot, 2), snapshot);
  assert.deepEqual(doc, {
    contentWidth: 320, contentHeight: 240,
    layout: { bounds: [[10, 11, 120, 40]], offsetRects: [[10, 11, 120, 40]] },
    textBoxes: { bounds: [[12, 13, 25, 15]] },
  });
});

test("viewport fit uses authored dimensions and preserves transformed bounds", async () => {
  const cdp = {
    async call(method, { expression }) {
      assert.equal(method, "Runtime.evaluate");
      const child = {
        offsetWidth: 320, offsetHeight: 240,
        getBoundingClientRect: () => ({ left: 20, top: 10, width: 240, height: 180 }),
      };
      const value = runInNewContext(expression, {
        document: { body: { children: [
          { getBoundingClientRect: () => ({ width: 0, height: 0 }) }, child,
        ] } },
        window: { scrollX: 0, scrollY: 0 },
      });
      return { result: { value: structuredClone(value) } };
    },
  };
  const frame = await measureAuthoredFrame(cdp);
  assert.deepEqual(frame, {
    x: 20, y: 10, width: 240, height: 180, authoredWidth: 320, authoredHeight: 240,
  });
  verifyAuthoredViewport(frame, { width: 320, height: 240 });
  assert.throws(() => verifyAuthoredViewport(frame, { width: 240, height: 180 }),
    { code: "capture-authored-viewport-nonconvergent" });
  assert.throws(() => verifyAuthoredViewport({ ...frame, x: 100 }, { width: 320, height: 240 }),
    { code: "capture-authored-frame-not-contained" });
});
