#!/usr/bin/env python3
"""Fail when the SDK archive names a path that exists only on the machine that built it.

The sterile-consumer journey installs the SDK on a fresh VM, so an SDK file
that refers into the builder's runner directory, tool cache, per-user Darwin
directory or home would dangle there. When the journey runs in the proof VM
those paths still resolve, so this scan catches the reference at the source,
in every mode.

The needles are the builder's exact roots, passed by the workflow. A generic
`/Users/` rule would be wrong: the bundled node binary and the Skia provider
carry `/Users/...` strings from their own, third-party build machines. A
needle that is the home directory itself or an ancestor of it is dropped
(the home's own `Library/` and dot entries are passed separately), so a
runner whose work directory sits directly in the home cannot turn the scan
into a `/Users/<name>/` rule.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tarfile

CHUNK = 4 * 1024 * 1024


def usable_needles(needles: list[str], home: str) -> tuple[list[str], list[str]]:
    """The needles to scan for, and those dropped as the home or an ancestor of it."""
    home_dir = home.rstrip("/") + "/"
    kept, dropped = [], []
    for needle in needles:
        if not needle.startswith("/") or len(needle.strip("/")) == 0:
            raise ValueError(f"not an absolute root: {needle!r}")
        if home and home_dir.startswith(needle.rstrip("/") + "/"):
            dropped.append(needle)
        elif needle not in kept:
            kept.append(needle)
    return kept, dropped


def scan(archive: Path, needles: list[str]) -> list[dict[str, str]]:
    encoded = [(needle, needle.encode()) for needle in needles]
    overlap = max((len(raw) for _, raw in encoded), default=1) - 1
    hits: list[dict[str, str]] = []
    with tarfile.open(archive, "r:*") as bundle:
        for member in bundle:
            texts = [member.name.encode()]
            if member.issym() or member.islnk():
                texts.append(member.linkname.encode())
            for text in texts:
                for needle, raw in encoded:
                    if raw in text:
                        hits.append({"member": member.name, "needle": needle, "where": "name"})
            if not member.isfile():
                continue
            handle = bundle.extractfile(member)
            assert handle is not None
            found: set[str] = set()
            tail = b""
            for chunk in iter(lambda: handle.read(CHUNK), b""):
                window = tail + chunk
                for needle, raw in encoded:
                    if needle not in found and raw in window:
                        found.add(needle)
                tail = window[-overlap:] if overlap else b""
            hits.extend({"member": member.name, "needle": needle, "where": "content"}
                        for needle in sorted(found))
    return hits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--needle", action="append", required=True,
                        help="an exact builder root, such as the runner directory")
    parser.add_argument("--home", default="", help="the builder's home directory")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        needles, dropped = usable_needles(args.needle, args.home)
        hits = scan(args.archive, needles)
    except (OSError, ValueError, tarfile.TarError) as error:
        print(f"sdk-builder-paths: {error}", file=sys.stderr)
        return 2
    report = {"schema": "vellum.sdk-builder-path-scan.v1", "archive": args.archive.name,
              "needles": needles, "dropped": dropped, "hits": hits, "ok": not hits}
    if args.output:
        args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for hit in hits:
        print(f"sdk-builder-paths: {hit['member']} ({hit['where']}) names {hit['needle']}",
              file=sys.stderr)
    print(f"Scanned {args.archive.name} for {len(needles)} builder roots: {len(hits)} hits")
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
