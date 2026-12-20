#!/usr/bin/env python3
"""Check that an Android build produced objects for the selected ABI.

A build that silently used the host compiler would also "succeed", so the check
reads the ELF header and compiler-recorded target marker of every object in the
build directory and refuses anything that is not a 64-bit little-endian object
for that ABI. A host x86_64 object therefore cannot pass the x86_64 Android leg.
It then
requires one object per source the CMake file selected, and the probe symbols
named with --require-symbol (read with llvm-nm).

Usage: check_android_objects.py --build-dir DIR --expect-sources N --machine ABI
           [--nm PATH --require-symbol NAME ...]
"""

from __future__ import annotations

import argparse
import struct
import subprocess
import sys
from pathlib import Path

ELF_MAGIC = b"\x7fELF"
ELFCLASS64 = 2
ELFDATA2LSB = 1
EM_AARCH64 = 183
EM_X86_64 = 62


MACHINES = {"aarch64": EM_AARCH64, "x86_64": EM_X86_64}
MACHINE_NAMES = {value: key for key, value in MACHINES.items()}


def classify(header: bytes, expected_machine: int = EM_AARCH64) -> str:
    """Return "ok" for an ELF64 LE object of the selected ABI."""
    if len(header) < 20:
        return "shorter than an ELF header"
    if header[:4] != ELF_MAGIC:
        return f"not ELF (magic {header[:4].hex()})"
    if header[4] != ELFCLASS64:
        return "not ELF64"
    if header[5] != ELFDATA2LSB:
        return "not little-endian"
    (machine,) = struct.unpack_from("<H", header, 18)
    if machine != expected_machine:
        name = MACHINE_NAMES.get(machine, f"e_machine {machine}")
        return f"wrong architecture ({name})"
    return "ok"


def elf_section(data: bytes, wanted: bytes) -> bytes | None:
    """Return one named ELF section, if the object has it."""
    if len(data) < 64 or data[:4] != ELF_MAGIC or data[4] != ELFCLASS64 \
            or data[5] != ELFDATA2LSB:
        return None
    section_offset, = struct.unpack_from("<Q", data, 40)
    section_size, section_count, string_index = struct.unpack_from("<HHH", data, 58)
    if section_size < 64 or section_count == 0 or string_index >= section_count:
        return None

    def section(index: int) -> tuple[int, int, int] | None:
        offset = section_offset + index * section_size
        if offset < 0 or offset + 64 > len(data):
            return None
        return struct.unpack_from("<IQQ", data, offset)[0], \
            struct.unpack_from("<Q", data, offset + 24)[0], \
            struct.unpack_from("<Q", data, offset + 32)[0]

    string_section = section(string_index)
    if string_section is None:
        return None
    _, strings_offset, strings_size = string_section
    if strings_offset + strings_size > len(data):
        return None
    strings = data[strings_offset:strings_offset + strings_size]
    for index in range(section_count):
        current = section(index)
        if current is None:
            return None
        name_offset, payload_offset, payload_size = current
        if name_offset >= len(strings):
            continue
        name_end = strings.find(b"\0", name_offset)
        if name_end < 0 or strings[name_offset:name_end] != wanted:
            continue
        if payload_offset + payload_size > len(data):
            return None
        return data[payload_offset:payload_offset + payload_size]
    return None


def android_target(data: bytes) -> str | None:
    """Return the target marker emitted by android_object_marker.hpp."""
    marker = elf_section(data, b".vellum.android.target")
    if not marker:
        return None
    return marker.rstrip(b"\0").decode("ascii", errors="replace")


def object_files(build_dir: Path) -> list[Path]:
    """Objects of build targets (inside a <target>.dir), not CMake's compiler probes."""
    return sorted(path for path in build_dir.rglob("*.o")
                  if any(part.endswith(".dir") for part in path.relative_to(build_dir).parts))


def check_objects(build_dir: Path, expected: int,
                  expected_machine: int = EM_AARCH64,
                  require_android: bool = False) -> list[str]:
    problems: list[str] = []
    objects = object_files(build_dir)
    if len(objects) != expected:
        problems.append(f"expected {expected} objects, found {len(objects)}")
    for path in objects:
        data = path.read_bytes()
        verdict = classify(data[:20], expected_machine)
        if verdict != "ok":
            problems.append(f"{path.relative_to(build_dir)}: {verdict}")
        elif require_android:
            expected_target = MACHINE_NAMES[expected_machine]
            if android_target(data) != expected_target:
                problems.append(
                    f"{path.relative_to(build_dir)}: missing Android target {expected_target}")
    return problems


def check_symbols(build_dir: Path, nm: str, required: list[str]) -> list[str]:
    objects = object_files(build_dir)
    defined: set[str] = set()
    for path in objects:
        out = subprocess.run(
            [nm, "--defined-only", str(path)], capture_output=True, text=True, check=False
        )
        if out.returncode != 0:
            return [f"{nm} failed on {path.name}: {out.stderr.strip()}"]
        defined.update(line.split()[-1] for line in out.stdout.splitlines() if line.strip())
    return [f"symbol {name} is not defined by any object" for name in required
            if name not in defined]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--expect-sources", type=int, required=True)
    parser.add_argument("--machine", choices=sorted(MACHINES), default="aarch64")
    parser.add_argument("--nm")
    parser.add_argument("--require-symbol", action="append", default=[])
    args = parser.parse_args(argv)
    if args.require_symbol and not args.nm:
        parser.error("--require-symbol needs --nm")
    problems = check_objects(
        args.build_dir, args.expect_sources, MACHINES[args.machine], require_android=True)
    if args.require_symbol:
        problems += check_symbols(args.build_dir, args.nm, args.require_symbol)
    for problem in problems:
        print(f"FAIL {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"OK {args.expect_sources} {args.machine} objects"
          + (f", {len(args.require_symbol)} symbols" if args.require_symbol else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
