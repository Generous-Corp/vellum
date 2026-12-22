// SPDX-License-Identifier: MIT
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";

import {
  captureCanvasAssets, deriveCanvasCompositionEvidence,
} from "./canvas-assets.mjs";

test("canvas asset records the accepted bytes, backend node and authored ID", async () => {
  const bytes = Buffer.alloc(24);
  bytes.write("PNG", 1);
  bytes.writeUInt32BE(320, 16);
  bytes.writeUInt32BE(240, 20);
  const snapshot = {
    strings: ["CANVAS", "data-pulp-id", "runtime-analyzer"],
    documents: [{ nodes: {
      nodeName: [0], backendNodeId: [42], attributes: [[1, 2]],
    } }],
  };
  const bounds = { left: 10, top: 20, width: 160, height: 120 };
  const screenshotOptions = { format: "png" };
  const encoding = { format: "png" };
  const calls = [];
  let nodeCalls = 0;
  const cdp = {
    async call(method, params) {
      calls.push(method);
      if (method === "DOM.resolveNode") {
        assert.equal(params.backendNodeId, 42);
        return { object: { objectId: "canvas" } };
      }
      if (method === "Runtime.callFunctionOn" && ++nodeCalls === 1)
        return { result: { value: { width: 320, height: 240, bounds } } };
      return {};
    },
  };
  const result = await captureCanvasAssets(cdp, snapshot, screenshotOptions,
    encoding, async (...args) => {
      assert.deepEqual(args, [cdp, screenshotOptions, 6, 16, 2, encoding]);
      return bytes;
    });
  assert.deepEqual(result, [{
    id: "canvas:42", kind: "canvas-snapshot", mime_type: "image/png",
    path: "canvas-42.png", backend_node_id: 42, vellum_id: "runtime-analyzer",
    sha256: createHash("sha256").update(bytes).digest("hex"),
    width_px: 320, height_px: 240, bounds, bytes,
  }]);
  assert.deepEqual(calls.slice(-3), [
    "Emulation.setDefaultBackgroundColorOverride", "Runtime.evaluate",
    "Runtime.releaseObject",
  ]);
});

test("canvas composition requires a nonnegative changed-pixel count", async () => {
  const bytes = Buffer.from("composited pixels");
  const value = { dataUrl: `data:image/png;base64,${bytes.toString("base64")}`,
    changedPixels: 3 };
  const cdp = { call: async () => ({ result: { value } }) };
  assert.deepEqual(await deriveCanvasCompositionEvidence(cdp, bytes, bytes),
    { bytes, changedPixels: 3 });
  value.changedPixels = -1;
  await assert.rejects(deriveCanvasCompositionEvidence(cdp, bytes, bytes),
    /invalid|valid canvas composition evidence/);
});
