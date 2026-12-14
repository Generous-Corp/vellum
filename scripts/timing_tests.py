#!/usr/bin/env python3
"""Find the timing tests a pull request changed, and refuse unmarked ones.

    timing_tests.py check  --manifest M [--base-manifest B] --files0-from F
    timing_tests.py select --manifest M [--base-manifest B] --files0-from F [--regex | --regex-each]

A timing test asserts a bound that depends on how fast the machine runs: a
frame rate, frames per run-loop turn, a gap between paints. One can pass on
its pull request and still fail often on a loaded gate VM, so the pull
request's GPU proof runs each changed timing test many times under CPU load
(scripts/stress_test.py) before it can merge.

scripts/ctest_classes.json lists the timing tests under `timing`. Both
commands read the changed paths (NUL-separated, as `git diff -z` prints them)
and map a framework test source, tools/framework-tests/<name>_test.mm|cpp, to
its ctest, vellum.framework.<name with dashes>. The timing list is the union
of the pull request's manifest and the base's, so a pull request cannot take
its own test off the list.

select  prints the changed sources' tests that are on the timing list, one per
        line; with --regex one ctest -R expression for all of them (empty when
        none); with --regex-each one line per test: its name, a tab, and an
        expression that matches only it.
check   fails (exit 1) on a changed source whose test is in the gpu class of
        the head or base manifest, or in no class, that reads a clock but is
        not on the timing list and does not carry a `timing-stress-exempt:
        <reason>` comment whose reason is at least three words. A test that reads a clock only for a deadline or
        a unique name says so there.

Exit 2 means the invocation or a manifest is malformed.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SCHEMA = "vellum.ctest-classes.v1"
SOURCE = re.compile(r"tools/framework-tests/([a-z0-9_]+)_test\.(?:mm|cpp)")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]*$")
# Reading any of these is what makes a test's result depend on time.
CLOCK = re.compile(
    r"\b(?:steady_clock|high_resolution_clock|system_clock|mach_absolute_time|"
    r"CACurrentMediaTime|CFAbsoluteTimeGetCurrent|clock_gettime|timeIntervalSinceNow|"
    r"dateWithTimeIntervalSinceNow|maximumFramesPerSecond)\b")
# The reason must say something: at least three words on the marker's line.
EXEMPT = re.compile(r"timing-stress-exempt:[ \t]*\S+(?:[ \t]+\S+){2}")


class ManifestError(ValueError):
    pass


def load(path: Path | None, required: bool) -> dict:
    if path is None:
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        if required:
            raise ManifestError(f"cannot read {path}")
        return {}
    if not text.strip() and not required:
        return {}
    try:
        document = json.loads(text)
    except ValueError as error:
        raise ManifestError(f"{path}: {error}")
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        if required:
            raise ManifestError(f"{path}: not a {SCHEMA} manifest")
        return {}
    timing = document.get("timing", [])
    if not isinstance(timing, list) or not all(isinstance(n, str) and NAME.match(n) for n in timing):
        raise ManifestError(f"{path}: timing must be a list of test names")
    return document


def test_name(path: str) -> str | None:
    match = SOURCE.fullmatch(path)
    return "vellum.framework." + match.group(1).replace("_", "-") if match else None


def changed_tests(paths: list[str]) -> list[tuple[str, str]]:
    seen: dict[str, str] = {}
    for path in paths:
        name = test_name(path)
        if name and name not in seen:
            seen[name] = path
    return [(name, path) for name, path in seen.items()]


def timing_list(head: dict, base: dict) -> set[str]:
    return set(head.get("timing", [])) | set(base.get("timing", []))


def select(paths: list[str], head: dict, base: dict) -> list[str]:
    timing = timing_list(head, base)
    return sorted(name for name, _ in changed_tests(paths) if name in timing)


def violations(paths: list[str], head: dict, base: dict, root: Path) -> list[str]:
    timing = timing_list(head, base)
    classes = head.get("classes", {})
    listed = {name for names in classes.values() if isinstance(names, list) for name in names}
    # A test the base classes as gpu stays checked, so a pull request cannot
    # move its own clock-reading test into a cheap class to skip the check.
    gpu = set(classes.get("gpu", [])) | set(base.get("classes", {}).get("gpu", []))
    found = []
    for name, path in changed_tests(paths):
        if name in timing or (name in listed and name not in gpu):
            continue
        try:
            text = (root / path).read_text(encoding="utf-8")
        except OSError:
            continue  # deleted by the change
        if CLOCK.search(text) and not EXEMPT.search(text):
            found.append(f"{path} ({name}) reads a clock: add it to `timing` in "
                         "scripts/ctest_classes.json, or say why its result does not "
                         "depend on time with a `timing-stress-exempt: <reason>` comment "
                         "(a reason of at least three words)")
    return found


def regex(names: list[str]) -> str:
    return "^(" + "|".join(re.sub(r"([.+])", r"\\\1", n) for n in names) + ")$" if names else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("check", "select"))
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--base-manifest", type=Path)
    parser.add_argument("--files0-from", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=Path("."))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--regex", action="store_true")
    mode.add_argument("--regex-each", action="store_true")
    args = parser.parse_args(argv)
    try:
        head = load(args.manifest, required=True)
        base = load(args.base_manifest, required=False)
        paths = [p for p in args.files0_from.read_bytes().decode("utf-8").split("\0") if p]
    except (ManifestError, OSError) as error:
        print(f"timing_tests: {error}", file=sys.stderr)
        return 2
    if args.command == "select":
        names = select(paths, head, base)
        if args.regex:
            print(regex(names))
        elif args.regex_each:
            print("\n".join(f"{name}\t{regex([name])}" for name in names))
        else:
            print("\n".join(names))
        return 0
    found = violations(paths, head, base, args.root)
    for line in found:
        print(f"timing_tests: {line}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
