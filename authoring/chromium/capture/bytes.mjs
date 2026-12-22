// SPDX-License-Identifier: MIT
import { createHash } from "node:crypto";
import { writeFile } from "node:fs/promises";

export function sha256(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

export function pngDimensions(bytes) {
  if (bytes.length < 24 ||
      bytes.subarray(1, 4).toString("ascii") !== "PNG") {
    throw new Error("browser screenshot is not a PNG");
  }
  return {
    width: bytes.readUInt32BE(16),
    height: bytes.readUInt32BE(20),
  };
}

export function serializeJson(value) {
  return `${JSON.stringify(value, null, 2)}\n`;
}

export async function writeJson(file, value) {
  await writeFile(file, serializeJson(value));
}
