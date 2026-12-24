#!/usr/bin/env python3
"""Refuse a Linux library that needs a newer system library than Vellum promises.

    check_elf_versions.py [--plant] --max FAMILY_VERSION ... LIB...

An ELF library records the newest symbol version it needs from glibc and
libstdc++, and the loader refuses it on a system that has only older ones. So
these versions decide which distributions an SDK runs on. Each --max names the
newest version allowed in one family, such as GLIBC_2.38. A version in one of
these families that is not a number is refused too.

--plant adds one version of each family that is too new, and must make the check fail.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

NEEDED = re.compile(r"\bName: (\S+)")


def number(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def needed_versions(library: str) -> list[str]:
    """Every symbol version the library's version-needs section names."""
    output = subprocess.run(["readelf", "-VW", library], check=True, capture_output=True, text=True).stdout
    _, _, needs = output.partition("Version needs section")
    return sorted(set(NEEDED.findall(needs)))


def problems(versions: list[str], limits: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """What is refused, and the newest version needed in each limited family."""
    found: list[str] = []
    newest: dict[str, str] = {}
    for name in versions:
        family, _, version = name.partition("_")
        if family not in limits:
            continue
        if not re.fullmatch(r"\d+(?:\.\d+)*", version):
            found.append(f"needs {name}, which names no number")
            continue
        if family not in newest or number(version) > number(newest[family]):
            newest[family] = version
        if number(version) > number(limits[family]):
            found.append(f"needs {name}, newer than {family}_{limits[family]}")
    return found, newest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max", action="append", required=True, metavar="FAMILY_VERSION")
    parser.add_argument("--plant", action="store_true")
    parser.add_argument("libraries", nargs="+")
    args = parser.parse_args()
    limits = dict(limit.split("_", 1) for limit in args.max)
    overall: dict[str, str] = {}
    status = 0
    for library in args.libraries:
        versions = needed_versions(library)
        if args.plant:
            versions += [f"{family}_999.0" for family in limits]
        found, newest = problems(versions, limits)
        for line in found:
            print(f"{library}: {line}")
        status |= bool(found)
        for family, version in newest.items():
            if family not in overall or number(version) > number(overall[family]):
                overall[family] = version
    # A library that only links others needs no version, but not all of them.
    if "GLIBC" not in overall:
        print("no library names a glibc version, so the check saw nothing")
        status = 1
    print("newest needed: " + ", ".join(f"{family}_{overall[family]}" for family in sorted(overall)))
    return status


if __name__ == "__main__":
    sys.exit(main())
