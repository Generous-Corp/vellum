// SPDX-License-Identifier: MIT
"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const test = require("node:test");
const { isPathInside, safeRelativeReference } = require("./containment.js");

test("containment accepts the root and descendants only", () => {
  const root = path.resolve("/tmp", "vellum-root");
  assert.equal(isPathInside(root, root), true);
  assert.equal(isPathInside(root, path.join(root, "assets", "image.png")), true);
  assert.equal(isPathInside(root, path.resolve(root, "../secret")), false);
});

test("relative references reject traversal, schemes, and encoded traversal", () => {
  assert.deepEqual(safeRelativeReference("assets/%69mage.png?cache=1"), {
    path: "assets/image.png", rootRelative: false,
  });
  assert.deepEqual(safeRelativeReference("/assets/app.js"), {
    path: "assets/app.js", rootRelative: true,
  });
  for (const value of ["../secret", "%2e%2e/secret", "https://example.test/a", "data:text/plain,x", "\\share"]) {
    assert.equal(safeRelativeReference(value), null, value);
  }
});
