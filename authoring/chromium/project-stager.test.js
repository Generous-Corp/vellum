// SPDX-License-Identifier: MIT
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { stageHtmlProject } = require("./project-stager.js");

async function fixture() {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "vellum-stager-test-"));
  return { root, write: async (name, content) => {
    const file = path.join(root, name);
    await fs.mkdir(path.dirname(file), { recursive: true });
    await fs.writeFile(file, content);
    return file;
  } };
}

test("stages a contained transitive HTML dependency graph", async () => {
  const tree = await fixture();
  try {
    const entry = await tree.write("index.html", '<link href="assets/theme.css"><script src="app.js"></script>');
    await tree.write("app.js", 'import "./modules/ui.js";');
    await tree.write("modules/ui.js", "globalThis.ready = true;");
    await tree.write("assets/theme.css", '@import url("../fonts/ui.woff2");');
    await tree.write("fonts/ui.woff2", "font");
    await tree.write("secret.txt", "do not stage");
    const staged = await stageHtmlProject(entry, '<link href="assets/theme.css"><script src="app.js"></script>');
    try {
      assert.equal(staged.error, "");
      for (const file of ["app.js", "modules/ui.js", "assets/theme.css", "fonts/ui.woff2"]) {
        await fs.access(path.join(staged.root, file));
      }
      await assert.rejects(fs.access(path.join(staged.root, "secret.txt")));
    } finally { await staged.cleanup(); }
  } finally { await fs.rm(tree.root, { recursive: true, force: true }); }
});

test("never follows parent traversal or remote URLs", async () => {
  const tree = await fixture();
  try {
    const entry = await tree.write("project/index.html", '<img src="../secret.png"><img src="https://example.test/x">');
    await tree.write("secret.png", "secret");
    const staged = await stageHtmlProject(entry, '<img src="../secret.png"><img src="https://example.test/x">');
    try {
      assert.equal(staged.error, "");
      await assert.rejects(fs.access(path.join(staged.root, "secret.png")));
    } finally { await staged.cleanup(); }
  } finally { await fs.rm(tree.root, { recursive: true, force: true }); }
});

test("rejects an entry over the per-file limit before creating a project", async () => {
  const tree = await fixture();
  try {
    const entry = await tree.write("large.html", "x");
    await fs.truncate(entry, 32 * 1024 * 1024 + 1);
    const staged = await stageHtmlProject(entry, "x");
    assert.equal(staged.error, "HTML entry exceeds capture staging limits");
    assert.equal(staged.root, "");
  } finally { await fs.rm(tree.root, { recursive: true, force: true }); }
});

test("provider discovery is explicit and remains contained", async () => {
  const tree = await fixture();
  try {
    const entry = await tree.write("index.html", '<script src="boot.js"></script>');
    await tree.write("boot.js", 'const root = "_ds/system";');
    await tree.write("_ds/system/tokens.css", "body { color: white; }");
    const staged = await stageHtmlProject(entry, '<script src="boot.js"></script>', {
      discoverAdditionalRoots: () => ["_ds/system"],
    });
    try {
      assert.equal(staged.error, "");
      await fs.access(path.join(staged.root, "_ds/system/tokens.css"));
    } finally { await staged.cleanup(); }
  } finally { await fs.rm(tree.root, { recursive: true, force: true }); }
});
