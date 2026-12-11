#!/usr/bin/env python3
"""Download the locked Skia archive and print its verified private path."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    lock = json.loads((ROOT / "provenance/third-party-lock.json").read_text(encoding="utf-8"))
    artifact = lock["runtime_toolchain_dependencies"]["renderer"]["artifact"]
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
