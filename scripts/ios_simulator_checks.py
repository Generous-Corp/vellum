#!/usr/bin/env python3
"""The three checks .github/workflows/ios.yml makes around the simulator run.

  preflight                  an available iPhone simulator device exists
  platform LIB...            every static library targets the iOS simulator
  results JUNIT              each required test ran, none was skipped, and the runtime
                             tests' output shows the Metal device and a loaded document

Each exits 0 when the check holds and 1 when it does not. The tests in
scripts/test_ios_simulator_checks.py run the real command line against fixtures,
including the case where CTest itself exited 0.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

# LC_BUILD_VERSION platform numbers: 2 is iOS, 7 is the iOS simulator.
SIMULATOR_PLATFORM = "7"

REQUIRED_TESTS = (
    "vellum.rmlui.metal-ios-compile",
    "vellum.rmlui.metal-ios-runtime",
    "vellum.rmlui.metal-ios-runtime-control",
    "vellum.rmlui.metal-ios-cocoa-negative",
)


def iphone_devices(inventory: str) -> list[str]:
    """Names of the available iPhone devices in `simctl list devices available -j` output."""
    devices = json.loads(inventory).get("devices", {})
    return [d["name"] for runtime, entries in sorted(devices.items()) if "iOS" in runtime
            for d in entries if d.get("isAvailable") and d.get("name", "").startswith("iPhone")]


def build_platforms(otool_output: str) -> set[str]:
    """The platform numbers `otool -l` reports for an image's build-version commands."""
    return set(re.findall(r"^\s*platform (\d+)\s*$", otool_output, re.MULTILINE))


def unrun_tests(junit_xml: str, required: tuple[str, ...] = REQUIRED_TESTS) -> list[str]:
    """One line per required test that did not run, or ran and was skipped."""
    cases = {c.get("name"): c for c in ET.fromstring(junit_xml).iter("testcase")}
    problems = []
    for name in required:
        case = cases.get(name)
        if case is None:
            problems.append(f"{name}: not run")
        elif case.find("skipped") is not None or case.get("status") in ("notrun", "disabled"):
            problems.append(f"{name}: skipped")
        elif case.find("failure") is not None or case.find("error") is not None:
            problems.append(f"{name}: failed")
    return problems


# Lines the harness prints once it has a Metal device and has loaded a fixture. CTest's JUnit
# output keeps the start of each test's output, so these appear there even when it is cut.
RUNTIME_TESTS = ("vellum.rmlui.metal-ios-runtime", "vellum.rmlui.metal-ios-runtime-control")
RUNTIME_MARKERS = ("progress: Metal device created", "progress: document loaded")


def missing_markers(junit_xml: str) -> list[str]:
    """One line per runtime test whose output lacks a marker: it exited 0 or 1 without running."""
    cases = {c.get("name"): c for c in ET.fromstring(junit_xml).iter("testcase")}
    problems = []
    for name in RUNTIME_TESTS:
        case = cases.get(name)
        output = (case.findtext("system-out") or "") if case is not None else ""
        problems += [f"{name}: output has no '{m}'" for m in RUNTIME_MARKERS if m not in output]
    return problems


def _run(command: list[str]) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="check", required=True)
    pre = sub.add_parser("preflight")
    pre.add_argument("--devices-json", type=Path, help="inventory file, instead of running simctl")
    plat = sub.add_parser("platform")
    plat.add_argument("libraries", nargs="+", type=Path)
    plat.add_argument("--otool-text", type=Path, help="otool output file, instead of running otool")
    res = sub.add_parser("results")
    res.add_argument("junit", type=Path)
    args = parser.parse_args(argv)

    if args.check == "preflight":
        inventory = (args.devices_json.read_text(encoding="utf-8") if args.devices_json
                     else _run(["xcrun", "simctl", "list", "devices", "available", "-j"]))
        names = iphone_devices(inventory)
        if not names:
            print("::error::no available iPhone simulator device; the runtime tests would skip")
            return 1
        print(f"available iPhone simulators: {', '.join(names[:3])}")
        return 0

    if args.check == "platform":
        bad = False
        for library in args.libraries:
            if args.otool_text:
                text = args.otool_text.read_text(encoding="utf-8")
            elif library.is_file():
                text = _run(["xcrun", "otool", "-l", str(library)])
            else:
                print(f"::error::{library}: no such library")
                bad = True
                continue
            platforms = build_platforms(text)
            print(f"{library}: platform {','.join(sorted(platforms)) or 'none'}")
            if platforms != {SIMULATOR_PLATFORM}:
                print(f"::error::{library}: expected only platform {SIMULATOR_PLATFORM} (iOS simulator)")
                bad = True
        return 1 if bad else 0

    text = args.junit.read_text(encoding="utf-8")
    problems = unrun_tests(text) or missing_markers(text)
    for line in problems:
        print(f"::error::{line}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
