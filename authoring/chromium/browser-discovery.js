// SPDX-License-Identifier: MIT
"use strict";

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const VERSION = "151.0.7922.47";
const PLATFORM = {
  "darwin-arm64": "mac-arm64",
  "darwin-x64": "mac-x64",
  "linux-x64": "linux64",
  "win32-x64": "win64",
};

function executable(file) {
  try {
    if (!fs.statSync(file).isFile()) return false;
    fs.accessSync(file, fs.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

function inside(root, file) {
  const relative = path.relative(root, file);
  return relative !== "" && relative !== ".." &&
    !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative);
}

function managedCandidates(root, platform) {
  if (!platform) return [];
  const release = path.resolve(root, VERSION, platform);
  const browserName = platform.startsWith("mac-")
    ? "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
    : platform === "win64" ? "chrome.exe" : "chrome";
  const shellName = platform === "win64" ? "chrome-headless-shell.exe" : "chrome-headless-shell";
  const chrome = `chrome-${platform}/${browserName}`;
  const shell = `chrome-headless-shell-${platform}/${shellName}`;
  const receipt = path.join(release, "current.json");
  try {
    const canonicalRoot = fs.realpathSync(root);
    const canonicalRelease = fs.realpathSync(release);
    if (canonicalRelease !== path.join(canonicalRoot, VERSION, platform) ||
        !fs.lstatSync(receipt).isFile()) return [];
    const record = { schema: 1, version: VERSION, platform, executable: chrome, headless_shell: shell };
    if (fs.readFileSync(receipt, "utf8") !== `${JSON.stringify(record)}\n`) return [];
    const files = [shell, chrome].map((name) => path.join(release, name));
    if (files.every((file) => executable(file) &&
        inside(canonicalRelease, fs.realpathSync(file)))) return files;
  } catch {
    return [];
  }
  return [];
}

function systemCandidates(platform, env) {
  if (platform === "darwin") {
    const apps = ["Google Chrome", "Google Chrome for Testing", "Chromium"];
    const roots = ["/Applications", path.join(env.HOME || os.homedir(), "Applications")];
    return roots.flatMap((root) => apps.map((app) =>
      path.join(root, `${app}.app`, "Contents", "MacOS", app)));
  }
  if (platform === "win32") {
    return [env.PROGRAMFILES, env["PROGRAMFILES(X86)"], env.LOCALAPPDATA]
      .filter(Boolean).map((root) => path.join(root, "Google", "Chrome", "Application", "chrome.exe"));
  }
  return ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium",
    "/usr/bin/chromium-browser", "/snap/bin/chromium"];
}

function pathCandidates(platform, env) {
  const names = platform === "win32" ? ["chrome.exe", "chromium.exe"]
    : ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"];
  const directories = (env.PATH || "").split(path.delimiter).filter(path.isAbsolute);
  return names.flatMap((name) => directories.map((directory) => path.join(directory, name)));
}

function discoverBrowser({
  browserPath, mode, env = process.env, platform = process.platform, arch = process.arch,
  managedRoot = path.join(env.VELLUM_HOME || path.join(env.HOME || os.homedir(), ".vellum"),
    "tools", "chrome-for-testing"),
  systemPaths = [...systemCandidates(platform, env), ...pathCandidates(platform, env)],
} = {}) {
  const override = browserPath ?? (env.VELLUM_CHROME_PATH || env.CHROME_PATH);
  if (override != null) {
    if (!executable(override)) throw new Error(`Chrome override is not executable: ${override}`);
    return { executable: path.resolve(override), origin: browserPath == null ? "environment" : "explicit" };
  }

  const selectedMode = mode ?? env.VELLUM_DESIGN_BROWSER_MODE ?? "auto";
  if (!["auto", "managed", "system"].includes(selectedMode)) {
    throw new Error(`Unknown Chrome discovery mode: ${selectedMode}`);
  }
  if (selectedMode !== "system") {
    const [managed] = managedCandidates(managedRoot, PLATFORM[`${platform}-${arch}`]);
    if (managed) return { executable: managed, origin: "managed" };
  }
  if (selectedMode !== "managed") {
    const system = systemPaths.find(executable);
    if (system) return { executable: path.resolve(system), origin: "system" };
  }
  throw new Error(`No executable Chrome found in ${selectedMode} mode`);
}

module.exports = { discoverBrowser };
