// SPDX-License-Identifier: MIT
"use strict";

const fsp = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { isPathInside, safeRelativeReference } = require("./containment.js");

const MAX_DEPENDENCY_BYTES = 256 * 1024 * 1024;
const MAX_FILE_BYTES = 32 * 1024 * 1024;
const MAX_DEPENDENCY_FILES = 4096;

const REFERENCE_PATTERNS = [
  /(?:src|href|poster)\s*=\s*["']([^"']+)["']|url\(\s*["']?([^"')]+)|@import\s+(?:url\(\s*)?["']([^"']+)["']|(?:import|fetch)\s*\(\s*["']([^"']+)["']|new\s+URL\s*\(\s*["']([^"']+)["']\s*,\s*import\.meta\.url\s*\)|import\s*["']([^"']+)["']|from\s*["']([^"']+)["']/gi,
  /\bsrcset\s*=\s*["']([^"']+)["']/gi,
  /<script\b[^>]*\bsrc\s*=\s*["']([^"']+)["']|<link\b[^>]*\bhref\s*=\s*["']([^"']+)["']|@import\s+(?:url\(\s*)?["']([^"']+)["']|import\s*\(\s*["']([^"']+)["']|import\s*["']([^"']+)["']|from\s*["']([^"']+)["']/gi,
  /<dc-import\b[^>]*\b(?:name|component)\s*=\s*["']([^"']+)["']/gi,
  /<x-import\b[^>]*\b(?:from|import)\s*=\s*["']([^"']+)["']/gi,
];

function references(content) {
  const found = new Map();
  for (const pattern of REFERENCE_PATTERNS) {
    pattern.lastIndex = 0;
    for (const match of content.matchAll(pattern)) {
      if (pattern === REFERENCE_PATTERNS[1]) {
        for (const candidate of match[1].split(",")) {
          const value = candidate.trim().split(/\s+/, 1)[0];
          add(value, false);
        }
      } else {
        const value = match.slice(1).find(Boolean);
        if (!value) continue;
        if (pattern === REFERENCE_PATTERNS[3]) add(`${value}.dc.html`, true, true);
        else add(value, pattern === REFERENCE_PATTERNS[2] || pattern === REFERENCE_PATTERNS[4]);
      }
    }
  }
  return [...found.values()];

  function add(value, scanAsText, rootRelative = false) {
    const parsed = rootRelative ? safeRelativeReference(`/${value}`) : safeRelativeReference(value, { allowParent: true });
    if (!parsed) return;
    const key = `${parsed.rootRelative}:${parsed.path}`;
    const previous = found.get(key);
    if (previous) previous.scanAsText ||= scanAsText;
    else found.set(key, { ...parsed, scanAsText });
  }
}

function shouldScan(file) {
  return /\.(?:html?|css|m?js|jsx|tsx)$/i.test(file);
}

async function stageHtmlProject(inputFile, inputContent, options = {}) {
  const result = { root: "", entry: "", dependencies: [], error: "", cleanup: async () => {} };
  let sourceEntry;
  try {
    sourceEntry = await fsp.realpath(inputFile);
    const entryStat = await fsp.stat(sourceEntry);
    if (!entryStat.isFile() || entryStat.size > MAX_FILE_BYTES) {
      result.error = "HTML entry exceeds capture staging limits";
      return result;
    }
    const sourceRoot = path.dirname(sourceEntry);
    const stagingRoot = await fsp.mkdtemp(path.join(os.tmpdir(), "vellum-html-project-"));
    result.root = path.join(stagingRoot, "project");
    result.entry = path.join(result.root, path.basename(sourceEntry));
    await fsp.mkdir(result.root, { recursive: true });
    await fsp.copyFile(sourceEntry, result.entry);
    result.cleanup = () => fsp.rm(stagingRoot, { recursive: true, force: true });

    const pending = [{ base: "", content: String(inputContent) }];
    const visited = new Set();
    const scanned = new Set();
    let totalBytes = entryStat.size;
    while (pending.length) {
      const current = pending.shift();
      const refs = references(current.content);
      if (options.discoverAdditionalRoots) {
        for (const root of options.discoverAdditionalRoots(current.content) || []) {
          const parsed = safeRelativeReference(root);
          if (!parsed) continue;
          const relativeRoot = path.posix.normalize(parsed.rootRelative ? parsed.path : path.posix.join(current.base, parsed.path));
          const absoluteRoot = path.resolve(sourceRoot, relativeRoot);
          if (!isPathInside(sourceRoot, absoluteRoot)) continue;
          const entries = await walkFiles(absoluteRoot);
          for (const file of entries) refs.push({ path: path.posix.relative(sourceRoot, file), rootRelative: true, scanAsText: false });
        }
      }
      for (const reference of refs) {
        const relative = path.posix.normalize(reference.rootRelative ? reference.path : path.posix.join(current.base, reference.path));
        if (!relative || relative === "." || relative.startsWith("../") || path.posix.isAbsolute(relative) || visited.has(relative)) continue;
        visited.add(relative);
        if (visited.size > MAX_DEPENDENCY_FILES) { result.error = "HTML dependency graph exceeds 4096 files"; return result; }
        const source = await fsp.realpath(path.resolve(sourceRoot, relative)).catch(() => null);
        if (!source || !isPathInside(sourceRoot, source)) continue;
        const stat = await fsp.stat(source).catch(() => null);
        if (!stat?.isFile() || stat.size > MAX_FILE_BYTES || totalBytes > MAX_DEPENDENCY_BYTES - stat.size) { result.error = "HTML dependency graph exceeds capture staging limits"; return result; }
        totalBytes += stat.size;
        const destination = path.join(result.root, relative);
        await fsp.mkdir(path.dirname(destination), { recursive: true });
        await fsp.copyFile(source, destination);
        result.dependencies.push(relative);
        if (reference.scanAsText || shouldScan(source)) {
          scanned.add(relative);
          pending.push({ base: path.posix.dirname(relative), content: await fsp.readFile(source, "utf8") });
        }
      }
    }
    return result;
  } catch (error) {
    result.error = `could not stage HTML project: ${error.message}`;
    return result;
  }
}

async function walkFiles(root) {
  const files = [];
  const visit = async (directory) => {
    for (const entry of await fsp.readdir(directory, { withFileTypes: true })) {
      const full = path.join(directory, entry.name);
      if (entry.isDirectory()) await visit(full);
      else if (entry.isFile()) files.push(full);
    }
  };
  await visit(root).catch(() => {});
  return files;
}

module.exports = { MAX_DEPENDENCY_BYTES, MAX_FILE_BYTES, stageHtmlProject, references };
