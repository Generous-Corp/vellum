// SPDX-License-Identifier: MIT
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import { pngDimensions, serializeJson, sha256, writeJson } from "./bytes.mjs";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

test("the snapshot digest binds the exact JSON bytes on disk", async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "vellum-capture-bytes-"));
  try {
    const target = path.join(dir, "dom-snapshot.json");
    const snapshot = { strings: ["DELAYED READY"] };
    await writeJson(target, snapshot);
    const bytes = await readFile(target);
    assert.equal(bytes.toString("utf8"), '{\n  "strings": [\n    "DELAYED READY"\n  ]\n}\n');
    assert.equal(sha256(Buffer.from(serializeJson(snapshot))),
      createHash("sha256").update(bytes).digest("hex"));
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test("screenshot dimensions require PNG data", () => {
  assert.throws(() => pngDimensions(Buffer.alloc(24)), /not a PNG/);
});
