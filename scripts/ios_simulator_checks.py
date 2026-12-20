#!/usr/bin/env python3
"""The three checks .github/workflows/ios.yml makes around the simulator run.

  preflight                  an available iPhone simulator device exists
  platform LIB...            every archive member targets arm64 for the selected iOS SDK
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

SDK_PLATFORMS = {"iphoneos": "2", "iphonesimulator": "7"}
_ARCHIVE_HEADER = re.compile(r"^Archive : .+$")
_ARCHIVE_MEMBER_HEADER = re.compile(r"^(?P<archive>.+)\((?P<member>[^()\n]+)\):[ \t]*$")
_ARCHIVE_MEMBER_RECORD = re.compile(
    r"^[ \t]*(?:.+\.a\([^()\n]+\)|[^()\n]+\.(?:o|bc|swiftmodule)):?[ \t]*$")
_OTOOL_TOP_LEVEL = re.compile(r"^(?:Load command \d+|Section)$")
_OTOOL_INDENTED = re.compile(
    r"^[ \t]+(?:cmd(?:size)?|platform|segname|vmaddr|vmsize|fileoff|filesize|"
    r"maxprot|initprot|nsects|flags|sectname|type|attributes|address|addr|size|offset|"
    r"align|reloff|nreloc|reserved[0-9]*|version|minos|sdk|ntools|name|path|"
    r"timestamp|dataoff|datasize|symoff|nsyms|stroff|strsize|ilocalsym|nlocalsym|"
    r"iextdefsym|nextdefsym|iundefsym|nundefsym|tocoff|ntoc|modtaboff|nmodtab|"
    r"extrefsymoff|nextrefsyms|indirectsymoff|nindirectsyms|extreloff|nextrel|"
    r"locreloff|nlocrel|cryptoff|cryptsize|"
    r"cryptid|entryoff|stacksize|"
    r"uuid|tool|source_version|current version|compatibility version)(?:[ \t]+.*)?$")
_OTOOL_ALIGN = re.compile(r"^[ \t]+align[ \t]+[^()]+\([^()]+\)[ \t]*$")
_OTOOL_SECTION_ANNOTATION = re.compile(
    r"^[ \t]+reserved[123][ \t]+[^()]+\([^()]+\)[ \t]*$")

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


def _is_otool_record(record: str) -> bool:
    """Accept only the load-command records emitted by `otool -l`."""
    if _OTOOL_TOP_LEVEL.fullmatch(record):
        return True
    if not _OTOOL_INDENTED.fullmatch(record) or _ARCHIVE_MEMBER_RECORD.fullmatch(record):
        return False
    stripped = record.rstrip()
    return not stripped.endswith(":") and (
        "(" not in stripped
        or _OTOOL_ALIGN.fullmatch(record)
        or _OTOOL_SECTION_ANNOTATION.fullmatch(record))


def _archive_members(otool_output: str) -> list[tuple[str, str, str]] | None:
    """Parse `otool -l` output into archive, member, and load-command records."""
    lines = otool_output.splitlines(keepends=True)
    if not lines:
        return None

    headers = []
    first = lines[0].rstrip("\r\n")
    if _ARCHIVE_HEADER.fullmatch(first):
        scan = enumerate(lines[1:], start=1)
    elif _ARCHIVE_MEMBER_HEADER.fullmatch(first):
        scan = enumerate(lines, start=0)
    else:
        return None
    for index, line in scan:
        record = line.rstrip("\r\n")
        if not record.strip():
            continue
        match = _ARCHIVE_MEMBER_HEADER.fullmatch(record)
        if match:
            headers.append((index, match.group("archive"), match.group("member")))
            continue
        if not headers or not _is_otool_record(record):
            # Reject an unrecognized member boundary instead of folding its load
            # commands into the preceding member's platform record.
            return None

    if not headers:
        return None
    return [
        (archive, member, "".join(lines[start + 1:end]))
        for (start, archive, member), (end, _, _) in zip(
            headers, headers[1:] + [(len(lines), "", "")])
    ]


def archive_members_match(otool_output: str, platform: str,
                          expected_members: list[str] | None = None) -> bool:
    """Require one matching LC_BUILD_VERSION in each `otool -l` archive member."""
    members = _archive_members(otool_output)
    if not members:
        return False
    if expected_members is not None and [name for _, name, _ in members] != expected_members:
        return False
    for _, _, member in members:
        if not _member_matches(member, platform):
            return False
    return True


def _member_matches(member: str, platform: str) -> bool:
    if len(re.findall(r"^[ \t]*cmd LC_BUILD_VERSION[ \t]*$", member, flags=re.MULTILINE)) != 1:
        return False
    return re.findall(r"^[ \t]*cmd LC_BUILD_VERSION\n[ \t]*cmdsize \d+\n"
                      r"[ \t]*platform (\d+)[ \t]*$", member, flags=re.MULTILINE) == [platform]


def archive_member_match(otool_output: str, platform: str, expected_archive: str,
                         expected_member: str) -> bool:
    """Validate one member inspected independently by `otool -l archive(member)`."""
    members = _archive_members(otool_output)
    if not members or len(members) != 1:
        return False
    archive, member_name, member = members[0]
    if (Path(archive).resolve(strict=False) != Path(expected_archive).resolve(strict=False)
            or member_name != expected_member):
        return False
    return _member_matches(member, platform)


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
    plat.add_argument("--sdk", choices=SDK_PLATFORMS, default="iphonesimulator")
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
        platform = SDK_PLATFORMS[args.sdk]
        for library in args.libraries:
            if not library.is_file():
                print(f"::error::{library}: no such library")
                bad = True
                continue
            archs = _run(["xcrun", "lipo", "-archs", str(library)]).split()
            if archs != ["arm64"]:
                print(f"::error::{library}: expected only arm64, got {' '.join(archs) or 'none'}")
                bad = True
                continue
            expected_members = [name for name in _run(["xcrun", "ar", "-t", str(library)]).splitlines()
                                if name and name not in {"__.SYMDEF", "__.SYMDEF SORTED"}]
            if (not expected_members or len(set(expected_members)) != len(expected_members) or any(
                    not archive_member_match(
                        _run(["xcrun", "otool", "-l", f"{library}({member})"]),
                        platform, str(library), member)
                    for member in expected_members)):
                print(f"::error::{library}: expected LC_BUILD_VERSION platform {platform} "
                      f"({args.sdk}) in every archive member")
                bad = True
                continue
            print(f"{library}: arm64 {args.sdk} (platform {platform})")
        return 1 if bad else 0

    text = args.junit.read_text(encoding="utf-8")
    problems = unrun_tests(text) or missing_markers(text)
    for line in problems:
        print(f"::error::{line}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
