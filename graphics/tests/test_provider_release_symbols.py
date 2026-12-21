#!/usr/bin/env python3
"""Verify Release provider locals are stripped without changing exports."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def run(*args: str) -> str:
    result = subprocess.run(args, check=True, capture_output=True, text=True)
    return result.stdout


def exports(path: Path) -> dict[str, set[str]]:
    architectures = run("lipo", "-archs", str(path)).split()
    if not architectures or len(architectures) != len(set(architectures)):
        raise RuntimeError("provider architecture coverage is missing or duplicate")
    result = {}
    for arch in architectures:
        symbols = {
            fields[-1]
            for line in run("nm", "-arch", arch, "-gU", str(path)).splitlines()
            if len(fields := line.split()) == 3 and fields[1] in ("T", "D", "S", "B", "A")
        }
        if not symbols:
            raise RuntimeError(f"provider has no usable exports for {arch}")
        result[arch] = symbols
    return result


def local_symbols(path: Path) -> set[str]:
    symbols: set[str] = set()
    for line in run("nm", "-mU", str(path)).splitlines():
        fields = line.split()
        if "non-external" in fields and fields:
            symbols.add(fields[-1])
    return symbols


def check(path: Path) -> list[str]:
    problems: list[str] = []
    before_exports = exports(path)
    locals_in_release = local_symbols(path)
    if locals_in_release:
        sample = ", ".join(sorted(locals_in_release)[:3])
        problems.append(f"Release provider carries {len(locals_in_release)} local symbols ({sample})")
    with tempfile.TemporaryDirectory(prefix="vellum-provider-symbols-") as temporary:
        stripped = Path(temporary) / path.name
        shutil.copy2(path, stripped)
        subprocess.run(("strip", "-x", str(stripped)), check=True, capture_output=True, text=True)
        after_exports = exports(stripped)
    if before_exports.keys() != after_exports.keys():
        problems.append("strip -x changed architecture coverage")
    for arch in before_exports.keys() & after_exports.keys():
        missing = sorted(before_exports[arch] - after_exports[arch])
        added = sorted(after_exports[arch] - before_exports[arch])
        if missing or added:
            problems.append(f"strip -x changed {arch} exports, missing={missing[:3]}, added={added[:3]}")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    problems = check(Path(argv[1]))
    for problem in problems:
        print(f"provider Release symbols: {problem}", file=sys.stderr)
    if not problems:
        print("provider Release symbols: locals stripped and exports unchanged")
    return bool(problems)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
