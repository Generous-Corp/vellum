#!/usr/bin/env python3
"""Run a Linux build's whole ctest suite and refuse a whole test that skips.

    run_linux_suite.py --build-dir BUILD [--without NAME]...

Tests that draw run one at a time: the rest run beside each other, because no
two of those share a display or an adapter. Tests labelled linux-host are left
to the workflow step that runs them against an X server of their own.

A skipped test is a failure unless EXPECTED_SKIPS names it, and every
registered test must have run, be left out with --without, or be a linux-host
test. So a new test cannot go missing from the suite without an error. A Python
test file that skips only some of its cases still counts as run.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ElementTree

HOST_LABEL = "linux-host"
METAL = "the test environment asks for a Metal adapter only"
NO_NULL_ADAPTER = "the Linux Skia/Dawn archive has no Null adapter"
# What a Linux build is known not to test, and why. A test that no longer
# skips passes here too, and the run asks for its line to be removed.
EXPECTED_SKIPS = {
    "vellum.gpu.rectangle-batches": METAL,
    "vellum.gpu.test-environment": METAL,
    "vellum.gpu.frame-driver": METAL,
    "vellum.gpu.layer-cache": METAL,
    "vellum.gpu.text-layout": METAL,
    "vellum.gpu.plots": METAL,
    "vellum.framework.wgsl-validate-accepts-valid": NO_NULL_ADAPTER,
    "vellum.framework.wgsl-validate-rejects-invalid": NO_NULL_ADAPTER,
    "vellum.framework.wgsl-validate-creates-stamp-dir": NO_NULL_ADAPTER,
    "vellum.framework.design-asset-containment-seam-case-insensitive":
        "needs a file system that ignores case",
}


def registered_tests(document: dict) -> dict[str, set[str]]:
    """Each test's labels, from `ctest --show-only=json-v1`."""
    tests = {}
    for test in document["tests"]:
        labels = next((p["value"] for p in test.get("properties", []) if p["name"] == "LABELS"), [])
        tests[test["name"]] = set(labels)
    return tests


def results(junit: Path) -> dict[str, str]:
    """Each test's status in a ctest JUnit file: `run`, `fail`, `notrun` or `disabled`."""
    return {case.get("name", ""): case.get("status", "")
            for case in ElementTree.parse(junit).getroot().iter("testcase")}


def problems(tests: dict[str, set[str]], without: list[str], seen: dict[str, str]) -> list[str]:
    found = []
    for name in sorted(tests):
        status = seen.get(name)
        if status in ("run", "fail"):  # ctest's own exit code reports a failure
            continue
        if status is not None:
            if name not in EXPECTED_SKIPS:
                found.append(f"{name} was skipped, and EXPECTED_SKIPS does not name it")
        elif name not in without and HOST_LABEL not in tests[name]:
            found.append(f"{name} is registered but did not run")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--without", action="append", default=[], metavar="NAME")
    args = parser.parse_args(argv)
    ctest = ["ctest", "--test-dir", str(args.build_dir)]
    tests = registered_tests(json.loads(
        subprocess.run([*ctest, "--show-only=json-v1"], check=True, capture_output=True, text=True).stdout))
    unknown = sorted(set(args.without) - set(tests))
    if unknown:
        print(f"::error::--without names no registered test: {', '.join(unknown)}", file=sys.stderr)
        return 2

    left_out = []
    if args.without:
        left_out = ["-E", "^(" + "|".join(name.replace(".", r"\.") for name in args.without) + ")$"]
        print("Left out of this run: " + ", ".join(args.without), flush=True)
    failed, seen = False, {}
    for name, selection in (
            ("beside", ["-LE", f"^(gpu|{HOST_LABEL})$", "-j", str(os.cpu_count() or 1)]),
            ("drawing", ["-L", "^gpu$", "-LE", f"^{HOST_LABEL}$", "-j", "1"])):
        # Absolute, because ctest reads a relative name from the build directory.
        junit = (args.build_dir / f"linux-suite-{name}.xml").resolve()
        junit.unlink(missing_ok=True)
        run = subprocess.run([*ctest, *selection, *left_out, "--no-tests=error",
                              "--output-on-failure", "--output-junit", str(junit)])
        failed = failed or run.returncode != 0
        if junit.is_file():
            seen.update(results(junit))
    for problem in problems(tests, args.without, seen):
        print(f"::error::{problem}", file=sys.stderr)
        failed = True
    skipped = [name for name in sorted(seen) if seen[name] not in ("run", "fail")]
    print(f"Linux suite: {len(tests)} registered, {len(seen) - len(skipped)} ran, {len(skipped)} skipped")
    for name in skipped:
        print(f"  not tested on Linux: {name}: {EXPECTED_SKIPS.get(name, 'unexpected')}")
    for name in sorted(EXPECTED_SKIPS):
        if seen.get(name) == "run":
            print(f"::notice::{name} no longer skips on Linux: remove it from EXPECTED_SKIPS")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
