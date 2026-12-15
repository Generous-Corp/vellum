#!/usr/bin/env python3
"""Write the provenance record for a CI-installed Vellum SDK tree."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


SCHEMA = "vellum.ci-sdk-artifact.v1"
PLATFORMS = frozenset(("linux-x64", "windows-x64", "windows-arm64"))
SHA_PATTERN = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")


def write_manifest(install_tree: Path, platform: str, vellum_sha: str) -> Path:
    if platform not in PLATFORMS:
        raise ValueError(f"unknown platform: {platform}")
    if not install_tree.is_dir():
        raise ValueError(f"install tree does not exist: {install_tree}")
    cmake_dir = install_tree / "lib" / "cmake" / "Vellum"
    required = (cmake_dir / "VellumConfig.cmake", cmake_dir / "VellumTargets.cmake")
    missing = [str(path.relative_to(install_tree)) for path in required if not path.is_file()]
    if missing:
        raise ValueError(f"install tree is missing Vellum CMake files: {', '.join(missing)}")
    if not SHA_PATTERN.fullmatch(vellum_sha):
        raise ValueError("vellum SHA must be a 40- or 64-character lowercase hexadecimal object ID")
    manifest = install_tree / "vellum-artifact.json"
    manifest.write_text(
        json.dumps(
            {"schema": SCHEMA, "platform": platform, "vellum_sha": vellum_sha},
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-tree", type=Path, required=True)
    parser.add_argument("--platform", required=True)
    parser.add_argument("--vellum-sha", required=True)
    args = parser.parse_args()
    try:
        write_manifest(args.install_tree, args.platform, args.vellum_sha)
    except ValueError as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
