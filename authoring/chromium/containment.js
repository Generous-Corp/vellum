// SPDX-License-Identifier: MIT
"use strict";

const path = require("node:path");

function isPathInside(root, candidate) {
  const relative = path.relative(root, candidate);
  return relative === "" ||
    (!relative.startsWith(`..${path.sep}`) && relative !== ".." &&
      !path.isAbsolute(relative));
}

function decodeUrlPath(value) {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

function safeRelativeReference(value, { allowParent = false } = {}) {
  let reference = decodeUrlPath(String(value).split(/[?#]/, 1)[0]).trim();
  const rootRelative = reference.startsWith("/");
  if (rootRelative) reference = reference.slice(1);
  if (!reference || reference.startsWith("\\") || reference.includes("://") ||
      /^(?:data|blob|javascript):/i.test(reference)) return null;
  const normalized = path.posix.normalize(reference);
  if (normalized === "." || normalized === ".." ||
      (!allowParent && normalized.startsWith("../")) || path.posix.isAbsolute(normalized)) return null;
  return { path: normalized, rootRelative };
}

module.exports = { isPathInside, safeRelativeReference };
