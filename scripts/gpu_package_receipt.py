#!/usr/bin/env python3
"""Describe, and later check, the packaging a GPU proof did off its VM slot.

The gpu-package-offslot job in .github/workflows/gpu-macos.yml builds the
relocatable half of a GPU proof (the browser payload and the reproducible SDK
pair) on a runner that holds no macOS VM slot. This tool writes the receipt
that job uploads beside its outputs, and checks a downloaded copy against it.

  toolchain   print the builder's Apple toolchain identity as JSON
  write       hash every file under --dir into a receipt; print its sha256
  verify      check a directory against a receipt whose sha256 the caller
              got from somewhere other than the artifact (a job output)

The receipt alone proves nothing: it travels in the same artifact as the files
it lists. verify therefore requires --expected-sha256, which the caller reads
from the producing job's outputs, and fails on any file added, removed,
changed, or reached through a symbolic link.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

SCHEMA = "vellum.gpu-package-receipt.v1"
RECEIPT_NAME = "gpu-package-receipt.json"
SHA256 = re.compile(r"^[0-9a-f]{64}$")
COMMIT = re.compile(r"^[0-9a-f]{40}$")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _lines(command: list[str]) -> list[str]:
    try:
        result = subprocess.run(command, check=False, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.strip().splitlines()]


def _first_line(command: list[str]) -> str:
    lines = _lines(command)
    return lines[0] if lines else ""


def toolchain() -> dict[str, str]:
    """What compiled the packaging, so a consumer can refuse a different one.
    A field the host cannot answer is empty rather than guessed."""
    xcode = _lines(["xcodebuild", "-version"])
    build = next((line.split(" ", 2)[2] for line in xcode if line.startswith("Build version ")), "")
    return {
        "xcode": xcode[0] if xcode else "",
        "xcode_build": build,
        "clang": _first_line(["xcrun", "clang", "--version"]),
        "macos_sdk": _first_line(["xcrun", "--show-sdk-version"]),
        "macos": _first_line(["sw_vers", "-productVersion"]),
        "machine": platform.machine(),
    }


def listing(root: Path) -> dict[str, dict[str, object]]:
    """Every regular file under root, by POSIX relative path. A symbolic link
    anywhere is an error: a receipt never vouches for what a link names."""
    files: dict[str, dict[str, object]] = {}
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(directory)
        for name in sorted(dirnames):
            if (base / name).is_symlink():
                raise ValueError(f"symbolic link in the package: {(base / name).relative_to(root).as_posix()}")
        for name in sorted(filenames):
            path = base / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                raise ValueError(f"symbolic link in the package: {relative}")
            if not path.is_file():
                raise ValueError(f"not a regular file: {relative}")
            if relative == RECEIPT_NAME:
                continue
            files[relative] = {"sha256": file_sha256(path), "size": path.stat().st_size}
    return dict(sorted(files.items()))


def receipt_bytes(receipt: dict[str, object]) -> bytes:
    return (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode("utf-8")


def write(root: Path, source_sha: str, event: str, run_id: str, run_attempt: str,
          tool: dict[str, str]) -> str:
    if not COMMIT.match(source_sha):
        raise ValueError("source sha must be a full lowercase commit")
    receipt = {
        "schema": SCHEMA,
        "source_sha": source_sha,
        "event": event,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "toolchain": tool,
        "files": listing(root),
    }
    data = receipt_bytes(receipt)
    (root / RECEIPT_NAME).write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def verify(root: Path, expected_sha256: str, source_sha: str,
           tool: dict[str, str] | None = None) -> list[str]:
    """Every reason root is not exactly the package the receipt names."""
    if not SHA256.match(expected_sha256):
        return ["the expected receipt sha256 is missing or malformed"]
    path = root / RECEIPT_NAME
    if path.is_symlink() or not path.is_file():
        return ["the package has no receipt"]
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        return ["the receipt is not the one the producing job reported"]
    receipt = json.loads(data)
    problems: list[str] = []
    if receipt.get("schema") != SCHEMA:
        problems.append(f"unexpected receipt schema {receipt.get('schema')!r}")
    if receipt.get("source_sha") != source_sha:
        problems.append(f"the package was built from {receipt.get('source_sha')!r}, not {source_sha}")
    if tool is not None:
        built = receipt.get("toolchain") or {}
        for key in ("xcode_build", "clang", "macos_sdk", "machine"):
            if built.get(key) != tool.get(key):
                problems.append(f"toolchain {key} differs: built with {built.get(key)!r}, here {tool.get(key)!r}")
    try:
        actual = listing(root)
    except ValueError as error:
        return problems + [str(error)]
    expected = receipt.get("files") or {}
    for name in sorted(set(expected) - set(actual)):
        problems.append(f"missing: {name}")
    for name in sorted(set(actual) - set(expected)):
        problems.append(f"not in the receipt: {name}")
    for name in sorted(set(actual) & set(expected)):
        if actual[name]["sha256"] != expected[name].get("sha256"):
            problems.append(f"changed: {name}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("toolchain")
    w = sub.add_parser("write")
    w.add_argument("--dir", required=True, type=Path)
    w.add_argument("--source-sha", required=True)
    w.add_argument("--event", required=True)
    w.add_argument("--run-id", default="")
    w.add_argument("--run-attempt", default="")
    w.add_argument("--toolchain-json", type=Path, help="a toolchain record; default: read this host")
    v = sub.add_parser("verify")
    v.add_argument("--dir", required=True, type=Path)
    v.add_argument("--expected-sha256", required=True)
    v.add_argument("--source-sha", required=True)
    v.add_argument("--same-toolchain", action="store_true",
                   help="also require this host's toolchain to match the builder's")
    args = parser.parse_args(argv)

    if args.command == "toolchain":
        print(json.dumps(toolchain(), indent=2, sort_keys=True))
        return 0
    if args.command == "write":
        tool = (json.loads(args.toolchain_json.read_text(encoding="utf-8"))
                if args.toolchain_json else toolchain())
        try:
            print(write(args.dir, args.source_sha, args.event, args.run_id, args.run_attempt, tool))
        except ValueError as error:
            print(f"gpu-package-receipt: {error}", file=sys.stderr)
            return 1
        return 0
    problems = verify(args.dir, args.expected_sha256, args.source_sha,
                      toolchain() if args.same_toolchain else None)
    for problem in problems:
        print(f"gpu-package-receipt: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
