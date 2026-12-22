// SPDX-License-Identifier: MIT
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const { discoverBrowser } = require("./browser-discovery.js");

function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "vellum-chrome-discovery-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  function makeExecutable(name) {
    const file = path.join(root, name);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, "fixture", { mode: 0o755 });
    return file;
  }

  const version = "151.0.7922.47";
  const platform = "linux64";
  const executable = "chrome-linux64/chrome";
  const headless_shell = "chrome-headless-shell-linux64/chrome-headless-shell";
  const release = path.join(version, platform);
  const full = makeExecutable(path.join(release, executable));
  const shell = makeExecutable(path.join(release, headless_shell));
  const system = makeExecutable("system");
  const receipt = path.join(root, release, "current.json");
  const record = { schema: 1, version, platform, executable, headless_shell };
  function writeReceipt(changes) {
    fs.writeFileSync(receipt, `${JSON.stringify({ ...record, ...changes })}\n`);
  }
  writeReceipt();
  const options = { managedRoot: root, platform: "linux", arch: "x64",
    env: {}, systemPaths: [system] };
  return { makeExecutable, full, shell, system, receipt, writeReceipt, options };
}

test("explicit and environment paths precede the managed pair and system", (t) => {
  const { makeExecutable, shell, system, options } = fixture(t);
  const env = { VELLUM_CHROME_PATH: makeExecutable("env") };
  const browserPath = makeExecutable("explicit");
  assert.deepEqual(discoverBrowser({ ...options, env, browserPath }),
    { executable: browserPath, origin: "explicit" });
  assert.deepEqual(discoverBrowser({ ...options, env }),
    { executable: env.VELLUM_CHROME_PATH, origin: "environment" });
  assert.deepEqual(discoverBrowser(options), { executable: shell, origin: "managed" });
  assert.deepEqual(discoverBrowser({ ...options, mode: "system" }),
    { executable: system, origin: "system" });
  assert.throws(() => discoverBrowser({ ...options, browserPath: `${browserPath}.missing` }),
    /override is not executable/);
  assert.throws(() => discoverBrowser({ ...options, mode: "unknown" }), /Unknown Chrome discovery mode/);
});

test("managed mode requires the pinned receipt and both executables", (t) => {
  const { full, shell, system, receipt, writeReceipt, options } = fixture(t);
  const managed = { ...options, mode: "managed" };
  for (const changes of [
    { schema: 2 }, { version: "152.0.0.0" }, { platform: "mac-arm64" },
    { executable: "../chrome" }, { headless_shell: undefined },
  ]) {
    writeReceipt(changes);
    assert.throws(() => discoverBrowser(managed), /No executable Chrome/);
  }
  fs.writeFileSync(receipt, "{}{}");
  assert.throws(() => discoverBrowser(managed), /No executable Chrome/);
  writeReceipt();
  fs.unlinkSync(full);
  fs.symlinkSync(system, full);
  assert.throws(() => discoverBrowser(managed), /No executable Chrome/);
  assert.equal(discoverBrowser(options).executable, system);
  fs.unlinkSync(shell);
  assert.throws(() => discoverBrowser(managed), /No executable Chrome/);
});
