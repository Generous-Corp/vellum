#!/usr/bin/env python3
"""Download a locked Skia archive and print its verified private path.

The default is the macOS archive. --platform names another row of
gpu-runtime/renderer-lock.json, such as wasm32.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
RENDERER_REPOSITORY = "https://github.com/danielraffel/skia-builder"
MILESTONE_PATTERN = re.compile(r"chrome/m[0-9]+")
RENDERER_ASSETS = {
    "macos-arm64": "skia-build-mac-universal-gpu-release.zip",
    "linux-x64": "skia-build-linux-x64-gpu-release.zip",
    "linux-arm64": "skia-build-linux-arm64-gpu-release.zip",
    "windows-x64": "skia-build-win-x64-gpu-release.zip",
    "windows-arm64": "skia-build-win-arm64-gpu-release.zip",
    "android-arm64-v8a": "skia-build-android-arm64-v8a-gpu-release.zip",
    "android-x86_64": "skia-build-android-x86_64-gpu-release.zip",
    "ios-device-arm64": "skia-build-ios-device-arm64-gpu-release.zip",
    "ios-simulator-arm64": "skia-build-ios-simulator-arm64-x86_64-gpu-release.zip",
    "wasm32": "skia-build-wasm-wasm32-gpu-release.zip",
    "wasm32-simd": "skia-build-wasm-wasm32-gpu-simd-release.zip",
}


def locked_artifact(platform: str | None) -> dict[str, str]:
    if platform is None:
        lock = json.loads((ROOT / "provenance/third-party-lock.json").read_text(encoding="utf-8"))
        return lock["runtime_toolchain_dependencies"]["renderer"]["artifact"]
    lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text(encoding="utf-8"))
    row = lock["platforms"][platform]
    repository = lock["builder"]["repository"]
    milestone = lock["milestone"]
    release = row.get("release", lock["milestone"])
    asset = row["asset"]
    sha256 = row["sha256"]
    if (repository != RENDERER_REPOSITORY
            or not isinstance(milestone, str) or MILESTONE_PATTERN.fullmatch(milestone) is None
            or not isinstance(release, str)
            or re.fullmatch(re.escape(milestone) + r"(-attested\.[0-9]+)?", release) is None
            or asset != RENDERER_ASSETS[platform]
            or not isinstance(sha256, str) or re.fullmatch(r"[0-9a-f]{64}", sha256) is None):
        raise ValueError("renderer lock names an unexpected skia-builder asset")
    return {"name": asset, "sha256": sha256,
            "url": f"{repository}/releases/download/{release}/{asset}"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform")
    platform = parser.parse_args().platform
    try:
        artifact = locked_artifact(platform)
    except (KeyError, ValueError) as error:
        print(f"fetch_pinned_renderer: no locked archive: {error}", file=sys.stderr)
        return 1
    name = artifact["name"]
    if (not isinstance(name, str) or not name or name in {".", ".."}
            or "/" in name or "\\" in name or "\0" in name or Path(name).name != name):
        print(f"fetch_pinned_renderer: archive name must be a single file name: {name!r}", file=sys.stderr)
        return 1
    url = artifact["url"]
    if not isinstance(url, str) or not url.startswith("https://") or any(c.isspace() for c in url):
        print(f"fetch_pinned_renderer: archive URL must be https: {url!r}", file=sys.stderr)
        return 1
    directory = Path(tempfile.mkdtemp(prefix="vellum-skia-")).resolve()
    archive = directory / name
    try:
        subprocess.run(["curl", "-q", "-fL", "--proto", "=https", "--proto-redir", "=https",
                        "--retry", "12", "--retry-max-time", "180", "--retry-all-errors",
                        "--url", url, "-o", str(archive)], check=True)
        digest = hashlib.sha256()
        with archive.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != artifact["sha256"]:
            raise ValueError("pinned Skia/Dawn archive digest mismatch")
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        shutil.rmtree(directory)
        print(f"fetch_pinned_renderer: {error}", file=sys.stderr)
        return 1
    print(archive)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
