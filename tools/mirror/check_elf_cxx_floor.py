#!/usr/bin/env python3
"""Refuse a Linux library that needs a newer C or C++ library than Ubuntu 22.04
has, or that exports the functions Vellum adds in the C++ library's place.

    check_elf_cxx_floor.py [--any-glibc] LIB...
    check_elf_cxx_floor.py --expect-refusal LIB

Ubuntu 22.04 has glibc 2.35 and GCC 12's libraries: GLIBCXX_3.4.30,
CXXABI_1.3.13 and GCC_12.0.0. A library that names a later version does not load
there. The functions of cmake/linux-cxx-runtime must stay inside each library: an
exported one could replace the C++ library's own for the whole process.
--any-glibc leaves glibc out, for a build on a newer system, which needs that
system's; the SDK is checked without it.
A program linked without any shared library, such as esbuild, needs neither and is
named as such.
--expect-refusal is the control: it succeeds only when the check refuses that
library.
"""

from __future__ import annotations

import re
import struct
import subprocess
import sys

FLOOR = {"GLIBC": (2, 35), "GLIBCXX": (3, 4, 30), "CXXABI": (1, 3, 13), "GCC": (12, 0, 0)}
VERSION = re.compile(r"(GLIBCXX|GLIBC|CXXABI|GCC)_(\S+)")
SYMBOL_VERSION = re.compile(r"\b((?:GLIBCXX|GLIBC|CXXABI|GCC)_[^\s)]+)")
# A line of `objdump -p` below "Version References:": hash, flags, index, name.
REFERENCE = re.compile(r"^\s+0x[0-9a-f]+\s+0x[0-9a-f]+\s+\d+\s+(\S+)$")
# The names cmake/linux-cxx-runtime defines.
PRIVATE = re.compile(r"^(_ZSt21ios_base_library_initv|_ZNSt7__cxx1112basic_string\S*_M_replace_cold\S*|"
                     r"_ZSt8to_charsPcS_DF128_\S*)$")


def exported(symbols: str) -> list[str]:
    """The private functions that `objdump -T` shows as defined."""
    return [f"exports {line.split()[-1]}" for line in symbols.splitlines()
            if "*UND*" not in line and line.split() and PRIVATE.match(line.split()[-1])]


def above_floor(version: str) -> bool:
    """Whether Ubuntu 22.04 lacks this symbol version."""
    found = VERSION.fullmatch(version)
    if not found:
        return False
    if re.fullmatch(r"[0-9]+(\.[0-9]+)*", found[2]):
        return tuple(map(int, found[2].split("."))) > FLOOR[found[1]]
    # glibc names what is not a release: a private interface, or a feature of the
    # loader, such as GLIBC_ABI_DT_RELR from 2.36. The others' names are old.
    return found[1] == "GLIBC"


def too_new(headers: str, any_glibc: bool = False) -> list[str]:
    """What `objdump -p -T` shows as needed above the floor: each symbol, and each
    version the library names, which the loader refuses also without a symbol."""
    refused = []
    for line in headers.splitlines():
        symbol = SYMBOL_VERSION.search(line) if "*UND*" in line else None
        reference = REFERENCE.match(line)
        if any_glibc and re.search(r"\bGLIBC_", line):
            continue
        if symbol and above_floor(symbol[1]):
            refused.append(f"{line.split()[-1]} needs {symbol[1]}")
        elif reference and above_floor(reference[1]):
            refused.append(f"the library needs {reference[1]}")
    return refused


def without_shared_libraries(path: str) -> bool:
    """Whether this is a 64-bit little-endian ELF program that asks for no loader
    and names no shared library. A shared library itself never is one."""
    with open(path, "rb") as stream:
        header = stream.read(64)
        if len(header) < 64 or header[:6] != b"\x7fELF\x02\x01" or header[16:18] != b"\x02\0":
            return False
        start, (size, count) = struct.unpack_from("<Q", header, 32)[0], struct.unpack_from("<HH", header, 54)
        stream.seek(start)
        table = stream.read(size * count)
    if not count or size < 4 or len(table) < size * count:
        return False
    dynamic, interpreter = 2, 3
    return not {struct.unpack_from("<I", table, size * index)[0] for index in range(count)} & {dynamic, interpreter}


def main(arguments: list[str]) -> int:
    any_glibc = arguments[:1] == ["--any-glibc"]
    arguments = arguments[any_glibc:]
    control = arguments[:1] == ["--expect-refusal"]
    libraries = arguments[control:]
    if not libraries or (control and len(libraries) != 1):
        raise SystemExit(__doc__)
    refused_any = False
    for library in libraries:
        if without_shared_libraries(library):
            print(f"{library}: uses no shared library")
            continue
        symbols = subprocess.run(["objdump", "-p", "-T", library], check=True, capture_output=True, text=True).stdout
        if "DYNAMIC SYMBOL TABLE" not in symbols:
            print(f"{library}: no dynamic symbols, so the check saw nothing")
            return 1
        refused = too_new(symbols, any_glibc) + exported(symbols)
        for line in refused[:20]:
            print(f"{library}: {line}")
        print(f"{library}: {len(refused)} needs or exports refused")
        refused_any |= bool(refused)
    return int(refused_any != control)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
