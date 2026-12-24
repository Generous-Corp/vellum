#!/usr/bin/env python3
"""Fail when a release archive names a path that exists only on the machine that built it.

The sterile-consumer journey installs the SDK on a fresh VM, so an archive
file that refers into the builder's runner directory, tool cache, per-user
Darwin directory or home would dangle there. When the journey runs in the
proof VM those paths still resolve, so this scan catches the reference at the
source, in every mode.

The needles are the builder's exact roots. `--builder-roots-from-env` derives
them on the runner: the runner directory (the parent of `_work`),
RUNNER_WORKSPACE, RUNNER_TEMP, RUNNER_TOOL_CACHE, the per-user Darwin
directory in its `/var` and `/private/var` spellings, and the home's
`Library/` and dot entries. A generic `/Users/` rule would be wrong: the
bundled node binary and the Skia provider carry `/Users/...` strings from
their own, third-party build machines. A needle that is the home directory
itself or an ancestor of it is dropped (the home's own `Library/` and dot
entries cover it), so a runner whose work directory sits directly in the home
cannot turn the scan into a `/Users/<name>/` rule. Any other needle with fewer
than two path components (`/Volumes/`) is refused.

On a Windows runner the roots are drive paths. The runner's work directory sits
at the top of a drive there, so the workspace stands for it, and each root is
scanned for in the spellings a build writes: backslashes, escaped backslashes
and forward slashes, each as given and in lower case.

The scan must read something: an archive with no members or no bytes fails.
It reads every member's name, link target and bytes; it does not descend into
archives nested inside an archive.
"""

from __future__ import annotations

import argparse
import json
import ntpath
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from typing import Mapping

CHUNK = 4 * 1024 * 1024


DRIVE_ROOT = re.compile(r"[A-Za-z]:[\\/]")


def windows_builder_roots(env: Mapping[str, str], home: str) -> list[str]:
    """The builder's roots on a Windows runner, in every spelling a build writes."""
    roots = [ntpath.normpath(env[name]) + "\\" for name in ("RUNNER_WORKSPACE", "RUNNER_TEMP", "RUNNER_TOOL_CACHE")]
    home = ntpath.normpath(home)
    roots += [home + "\\AppData\\", home + "\\."]
    if not all(DRIVE_ROOT.match(root) for root in roots):
        raise ValueError(f"a Windows builder root is not a drive path: {roots}")
    spellings = [spelling for root in roots for spelling in (root, root.replace("\\", "\\\\"), root.replace("\\", "/"))]
    return spellings + [spelling.lower() for spelling in spellings]


def plain_root(needle: str) -> str:
    """A root as a slash path, a drive path also in lower case, for comparing roots."""
    if not DRIVE_ROOT.match(needle):
        return needle
    return re.sub(r"[\\/]+", "/", needle).lower()


def builder_roots(env: Mapping[str, str], darwin_user_dir: str) -> list[str]:
    """The builder's exact roots on a GitHub Actions runner."""
    if DRIVE_ROOT.match(env["RUNNER_WORKSPACE"]):
        return windows_builder_roots(env, env.get("USERPROFILE") or env["HOME"])
    workspace = env["RUNNER_WORKSPACE"].rstrip("/")
    home = env["HOME"].rstrip("/")
    darwin = os.path.dirname(darwin_user_dir.rstrip("/")) if darwin_user_dir else ""
    roots = [
        os.path.dirname(os.path.dirname(workspace)) + "/",
        workspace + "/",
        env["RUNNER_TEMP"].rstrip("/") + "/",
        env["RUNNER_TOOL_CACHE"].rstrip("/") + "/",
    ]
    if darwin:
        darwin = darwin.removeprefix("/private")
        roots += [darwin + "/", "/private" + darwin + "/"]
    roots += [home + "/Library/", home + "/."]
    return roots


def usable_needles(needles: list[str], home: str) -> tuple[list[str], list[str]]:
    """The needles to scan for, and those dropped as the home or an ancestor of it."""
    home_dir = plain_root(home).rstrip("/") + "/"
    kept, dropped = [], []
    for needle in needles:
        plain = plain_root(needle)
        if not (plain.startswith("/") or DRIVE_ROOT.match(plain)):
            raise ValueError(f"not an absolute root: {needle!r}")
        if home and home_dir.startswith(plain.rstrip("/") + "/"):
            dropped.append(needle)
            continue
        if len([part for part in plain.split("/") if part and not part.endswith(":")]) < 2:
            raise ValueError(f"too broad a root (fewer than two path components): {needle!r}")
        if needle not in kept:
            kept.append(needle)
    return kept, dropped


def scan(archive: Path, needles: list[str]) -> tuple[list[dict[str, str]], int, int]:
    """Hits, and the members and content bytes read."""
    encoded = [(needle, needle.encode()) for needle in needles]
    overlap = max((len(raw) for _, raw in encoded), default=1) - 1
    hits: list[dict[str, str]] = []
    members = scanned = 0
    with tarfile.open(archive, "r:*") as bundle:
        for member in bundle:
            members += 1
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
                scanned += len(chunk)
                window = tail + chunk
                for needle, raw in encoded:
                    if needle not in found and raw in window:
                        found.add(needle)
                tail = window[-overlap:] if overlap else b""
            hits.extend({"member": member.name, "needle": needle, "where": "content"}
                        for needle in sorted(found))
    return hits, members, scanned


def darwin_user_dir() -> str:
    if os.name == "nt":
        return ""  # Windows has no getconf
    completed = subprocess.run(["getconf", "DARWIN_USER_DIR"], text=True, capture_output=True, check=False)
    return completed.stdout.strip() if completed.returncode == 0 else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--archive", type=Path, action="append", required=True)
    parser.add_argument("--needle", action="append", default=[],
                        help="an exact builder root, such as the runner directory")
    parser.add_argument("--builder-roots-from-env", action="store_true",
                        help="add the runner's own roots (see the description)")
    parser.add_argument("--home", default=None, help="the builder's home directory (default: $HOME)")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    home = os.environ.get("HOME", "") if args.home is None else args.home
    report: dict[str, object] = {"schema": "vellum.sdk-builder-path-scan.v2", "archives": []}
    try:
        needles = list(args.needle)
        if args.builder_roots_from_env:
            needles += builder_roots(os.environ, darwin_user_dir())
        if not needles:
            raise ValueError("no needles")
        needles, dropped = usable_needles(needles, home)
        if not needles:
            raise ValueError(f"too broad a root set: every needle was dropped ({dropped})")
        report.update({"needles": needles, "dropped": dropped})
        problems = []
        for archive in args.archive:
            hits, members, scanned = scan(archive, needles)
            report["archives"].append({"archive": archive.name, "members": members,  # type: ignore[union-attr]
                                       "bytes": scanned, "hits": hits})
            for hit in hits:
                problems.append(f"{archive.name}: {hit['member']} ({hit['where']}) names {hit['needle']}")
            if members == 0 or scanned == 0:
                problems.append(f"{archive.name}: read {members} members and {scanned} bytes")
            print(f"Scanned {archive.name}: {members} members, {scanned} bytes, "
                  f"{len(needles)} builder roots, {len(hits)} hits")
    except (OSError, KeyError, ValueError, tarfile.TarError) as error:
        print(f"sdk-builder-paths: {error}", file=sys.stderr)
        return 2
    report["ok"] = not problems
    if args.output:
        args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for problem in problems:
        print(f"sdk-builder-paths: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
