#!/usr/bin/env python3
"""Select named ctest tests from the test class manifest.

scripts/ctest_classes.json carries two optional lists beside its classes:

  cheap-lane-extra  tests the pull-request cheap lane runs in addition to the
                    pr-fast class; they are slow-class tests that need no more
                    than the cheap lane's configure provides.
  run-first         tests the full proof runs before the rest of ctest, so the
                    tests that most often fail end the job early.

Usage: ctest_selection.py <key> <manifest> [--regex]

Prints one test name per line, or with --regex a single ctest -R expression
that matches exactly those names. A missing key, an empty or unreadable
manifest, or a manifest of another schema selects nothing, so a base that
predates a list runs what it ran before. A malformed list exits 2 rather than
selecting a partial set.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

SCHEMA = "vellum.ctest-classes.v1"
KEYS = ("cheap-lane-extra", "run-first")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]*$")


def select(text: str, key: str) -> list[str]:
    if key not in KEYS:
        raise ValueError(f"unknown selection {key!r}; expected one of {KEYS}")
    try:
        document = json.loads(text)
    except ValueError:
        return []
    if not isinstance(document, dict) or document.get("schema") != SCHEMA or key not in document:
        return []
    names = document[key]
    if not isinstance(names, list) or not all(isinstance(n, str) and NAME.match(n) for n in names):
        raise ValueError(f"{key} must be a list of test names")
    if len(set(names)) != len(names):
        raise ValueError(f"{key} repeats a test name")
    return names


def regex(names: list[str]) -> str:
    # CMake regex: only "." and "+" are special in a validated name.
    return "^(" + "|".join(re.sub(r"([.+])", r"\\\1", n) for n in names) + ")$" if names else ""


def main(argv: list[str]) -> int:
    args = [a for a in argv if a != "--regex"]
    if len(args) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        text = Path(args[1]).read_text(encoding="utf-8")
    except OSError:
        text = ""
    try:
        names = select(text, args[0])
    except ValueError as error:
        print(f"ctest_selection: {error}", file=sys.stderr)
        return 2
    if "--regex" in argv:
        print(regex(names))
    else:
        for name in names:
            print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
