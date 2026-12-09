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
    directory = Path(tempfile.mkdtemp(prefix="vellum-skia-")).resolve()
    archive = directory / artifact["name"]
    try:
        subprocess.run(["curl", "-q", "-fL", artifact["url"], "-o", str(archive)], check=True)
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
