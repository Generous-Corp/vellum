#!/usr/bin/env python3
"""Refuse a Linux library that exports anything but Vellum's own symbols.

    check_elf_exports.py [--plant] --version NODE [--data-namespace NAME ...] LIB...

ELF resolves a reference by name across images, so an exported Dawn, SDL or
mbedTLS symbol can be shared with a host or with another plug-in's copy of
Vellum. Every exported definition must be a Vellum C entry point or live in a
Vellum namespace, must carry this build's version NODE, and must not be
STB_GNU_UNIQUE, which the loader shares across the process whatever its version.

--plant adds one export of each refused kind, and must make the check fail.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

NAMESPACES = ("vellum", "gpu_runtime")
C_ENTRY = re.compile(r"(?:vellum_\w+|wgpu[A-Z]\w*)\Z")
PLANTED = (("T", "dawnProcSetProcs", None), ("T", "SDL_Init", None),
           ("T", "_ZN6SkFont7setSizeEf", None), ("T", "vellum_planted_unversioned", ""),
           ("u", "_ZZN6vellum7planted6uniqueEvE1s", None))


def owned_pattern(namespaces: list[str]) -> re.Pattern[str]:
    scopes = "|".join(f"{len(name)}{name}" for name in namespaces)
    # A name in a namespace, a static or its guard, type metadata, or a thunk.
    return re.compile(rf"_Z(?:G[VR])?(?:Z)?(?:T[ISVTHWC]|T[hvc][\dn_hv]+_)?N[KVRO]*(?:{scopes})")


def exports(library: str) -> list[tuple[str, str, str]]:
    """(type, name, version) of each dynamic definition."""
    output = subprocess.run(["nm", "-D", "--defined-only", "--with-symbol-versions", library],
                            check=True, capture_output=True, text=True).stdout
    rows = []
    for line in output.splitlines():
        kind, symbol = line.split()[-2:]
        name, _, version = symbol.partition("@")
        rows.append((kind, name, version.lstrip("@")))
    return rows


def problems(rows: list[tuple[str, str, str]], version: str, owned: re.Pattern[str]) -> list[str]:
    found = []
    for kind, name, bound in rows:
        if kind == "A" and name == version:
            continue  # the version node itself
        if not C_ENTRY.match(name) and not owned.match(name):
            found.append(f"{name}: not a Vellum symbol")
        elif bound != version:
            found.append(f"{name}: version {bound or 'none'}, not {version}")
        elif kind == "u":
            found.append(f"{name}: shared across the process (STB_GNU_UNIQUE)")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", required=True)
    parser.add_argument("--data-namespace", action="append", default=[])
    parser.add_argument("--plant", action="store_true")
    parser.add_argument("libraries", nargs="+")
    args = parser.parse_args()
    owned = owned_pattern([*NAMESPACES, *args.data_namespace])
    status = 0
    for library in args.libraries:
        rows = exports(library)
        if args.plant:
            rows += [(kind, name, args.version if bound is None else bound)
                     for kind, name, bound in PLANTED]
        found = problems(rows, args.version, owned)
        if args.plant and len(found) != len(PLANTED):
            print(f"{library}: {len(found)} of {len(PLANTED)} planted exports refused")
            return 2
        if not rows:
            found = ["exports nothing, so the check saw no symbol"]
        for line in found[:20]:
            print(f"{library}: {line}")
        print(f"{library}: {len(rows)} exports, {len(found)} refused")
        status |= bool(found)
    return status


if __name__ == "__main__":
    sys.exit(main())
