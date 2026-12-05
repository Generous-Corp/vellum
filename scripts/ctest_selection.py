#!/usr/bin/env python3
"""Select named ctest tests from the test class manifest.

scripts/ctest_classes.json carries two optional lists beside its classes:

  cheap-lane-extra  tests the pull-request cheap lane runs in addition to the
                    pr-fast class; they are slow-class tests that need no more
                    than the cheap lane's configure provides.
  run-first         tests the full proof runs before the rest of ctest, so the
                    tests that most often fail end the job early.
  linux-covered     an object from test name to the Python script the test
                    runs. On a pull request or queue run the full proof leaves
                    such a test out when scripts/ci_lanes.json carries a
                    `linux_covered` claim for that script on the event: a
                    required Linux check runs the same script on the same
                    commit, and scripts/test_ci_lanes.py proves the claim.

Usage: ctest_selection.py <key> <manifest> [--regex]
       ctest_selection.py linux-covered <manifest> --base <base manifest>
           --lanes <ci_lanes.json> --event <event> [--regex]

Prints one test name per line, or with --regex a single ctest -R expression
that matches exactly those names. A missing key, an empty or unreadable
manifest, or a manifest of another schema selects nothing, so a base that
predates a list runs what it ran before. A malformed list exits 2 rather than
selecting a partial set.

linux-covered selects a test only when the change's manifest and the base's
both map it to the same script, so a change can neither exempt a test of its
own nor keep an exemption the base made for a different command. The claim
must cover both pull_request and merge_group, so a pull-request proof a queue
run reuses left out what the queue run would. Any other event selects nothing.
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

SCHEMA = "vellum.ctest-classes.v1"
KEYS = ("cheap-lane-extra", "run-first")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]*$")
SCRIPT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*\.py$")
COVERED_EVENTS = ("pull_request", "merge_group")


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


def covered_map(text: str) -> dict[str, str]:
    """The manifest's linux-covered object, or {} when it has none."""
    try:
        document = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(document, dict) or document.get("schema") != SCHEMA or "linux-covered" not in document:
        return {}
    covered = document["linux-covered"]
    if not isinstance(covered, dict) or not all(
            isinstance(name, str) and NAME.match(name) and isinstance(script, str)
            and SCRIPT.match(script) and ".." not in script.split("/")
            for name, script in covered.items()):
        raise ValueError("linux-covered must map test names to repository Python scripts")
    return covered


def load_lanes(path: Path):
    """scripts/run_ci_lane.py beside this file; -I keeps its directory off sys.path."""
    spec = importlib.util.spec_from_file_location("run_ci_lane", Path(__file__).with_name("run_ci_lane.py"))
    if spec is None or spec.loader is None:
        raise ValueError("scripts/run_ci_lane.py is missing")
    lanes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lanes)
    try:
        manifest = lanes.load(path)
        claimed: dict[str, set[str]] = {}
        for entries in manifest["lanes"].values():
            for entry in entries:
                claim = lanes.linux_covered(entry)
                # The ctest command passes the script no arguments, so only
                # an entry that passes none runs the same test. The lane runs
                # it under -I and ctest does not; the claim is that the
                # script's result does not depend on that.
                if claim is not None and set(entry) <= {"script", "isolated", "linux_covered"}:
                    claimed.setdefault(entry["script"], set()).update(claim["events"])
    except lanes.LaneError as error:
        raise ValueError(str(error)) from error
    return claimed


def linux_covered(head: str, base: str, lanes: Path, event: str) -> list[str]:
    if event not in COVERED_EVENTS:
        return []
    head_map, base_map = covered_map(head), covered_map(base)
    agreed = {name: script for name, script in head_map.items() if base_map.get(name) == script}
    if not agreed:
        return []
    claimed = load_lanes(lanes)
    # A claim must cover both events: a pull-request proof can be reused by a
    # queue run, so the two must leave out the same tests.
    return sorted(name for name, script in agreed.items()
                  if claimed.get(script, set()) >= set(COVERED_EVENTS))


def read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def option(args: list[str], flag: str) -> str | None:
    if flag not in args:
        return None
    index = args.index(flag)
    if index + 1 >= len(args):
        return None
    value = args[index + 1]
    del args[index:index + 2]
    return value


def main(argv: list[str]) -> int:
    args = [a for a in argv if a != "--regex"]
    if args[:1] == ["linux-covered"]:
        base, lanes, event = option(args, "--base"), option(args, "--lanes"), option(args, "--event")
        if len(args) != 2 or base is None or lanes is None or event is None:
            print(__doc__, file=sys.stderr)
            return 2
        try:
            names = linux_covered(read(args[1]), read(base), Path(lanes), event)
        except ValueError as error:
            print(f"ctest_selection: {error}", file=sys.stderr)
            return 2
    else:
        if len(args) != 2:
            print(__doc__, file=sys.stderr)
            return 2
        try:
            names = select(read(args[1]), args[0])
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
