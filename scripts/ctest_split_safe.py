#!/usr/bin/env python3
"""Say whether two ctest selections can run in two processes at once.

Usage: ctest_split_safe.py <show-only.json> <names-a> <names-b>

<show-only.json> is `ctest --show-only=json-v1` for the whole selection and
the two name files list one test per line. Two ctest processes cannot enforce
scheduling constraints across the split, so this exits 1, naming the reason,
when any of these holds, and 0 otherwise:

  - a test in either selection has RUN_SERIAL (it must run beside no other);
  - a RESOURCE_LOCK value, or a FIXTURES_* name, is used by tests in both;
  - a test in one selection DEPENDS on a test in the other.

An unreadable input exits 2: the caller runs the serial pass.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

CONSTRAINTS = ("RUN_SERIAL", "RESOURCE_LOCK", "FIXTURES_SETUP", "FIXTURES_REQUIRED",
               "FIXTURES_CLEANUP", "DEPENDS")


def names(path: str) -> set[str]:
    return {line.strip() for line in Path(path).read_text().splitlines() if line.strip()}


def as_list(value: object) -> list[str]:
    if isinstance(value, bool):
        return []
    if isinstance(value, str):
        return [item for item in value.split(";") if item]
    return [str(v) for v in value] if isinstance(value, list) else []


def check(tests: list[dict], side_a: set[str], side_b: set[str]) -> str | None:
    owner: dict[str, set[str]] = {}
    for test in tests:
        name = test.get("name")
        side = "a" if name in side_a else "b" if name in side_b else None
        if side is None:
            continue
        for prop in test.get("properties", []):
            key, value = prop.get("name"), prop.get("value")
            if key == "RUN_SERIAL" and value not in (False, "OFF", "0", "FALSE", "NO", ""):
                return f"{name} has RUN_SERIAL"
            if key in ("RESOURCE_LOCK", "FIXTURES_SETUP", "FIXTURES_REQUIRED", "FIXTURES_CLEANUP"):
                for item in as_list(value):
                    owner.setdefault(f"{'lock' if key == 'RESOURCE_LOCK' else 'fixture'} {item}", set()).add(side)
            if key == "DEPENDS":
                for dep in as_list(value):
                    if dep in (side_b if side == "a" else side_a):
                        return f"{name} depends on {dep} in the other selection"
    for what, sides in sorted(owner.items()):
        if len(sides) > 1:
            return f"{what} is used on both sides of the split"
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        tests = json.loads(Path(argv[0]).read_text())["tests"]
        side_a, side_b = names(argv[1]), names(argv[2])
        if not isinstance(tests, list):
            raise ValueError("tests is not a list")
        reason = check(tests, side_a, side_b)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"ctest_split_safe: unreadable input: {error}", file=sys.stderr)
        return 2
    if reason:
        print(f"ctest_split_safe: {reason}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
