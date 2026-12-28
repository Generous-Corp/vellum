#!/usr/bin/env python3
"""Refuse a Linux library that needs a newer C++ library than Ubuntu 22.04 has,
or that exports the functions Vellum adds in its place.

    check_elf_cxx_floor.py LIB...
    check_elf_cxx_floor.py --expect-refusal LIB

Ubuntu 22.04 has GCC 12's C++ library: GLIBCXX_3.4.30 and CXXABI_1.3.13. A
library that names a later version does not load there. The functions of
cmake/linux-cxx-runtime must stay inside each library: an exported one could
replace the C++ library's own for the whole process. --expect-refusal is the
control: it succeeds only when the check refuses that library.
"""

from __future__ import annotations

import re
import subprocess
import sys

FLOOR = {"GLIBCXX": (3, 4, 30), "CXXABI": (1, 3, 13)}
NEED = re.compile(r"\b(GLIBCXX|CXXABI)_([0-9]+(?:\.[0-9]+)*)\b")
# The names cmake/linux-cxx-runtime defines.
PRIVATE = re.compile(r"^(_ZSt21ios_base_library_initv|_ZNSt7__cxx1112basic_string\S*_M_replace_cold\S*|"
                     r"_ZSt8to_charsPcS_DF128_\S*)$")


def exported(symbols: str) -> list[str]:
    """The private functions that `objdump -T` shows as defined."""
    return [f"exports {line.split()[-1]}" for line in symbols.splitlines()
            if "*UND*" not in line and line.split() and PRIVATE.match(line.split()[-1])]


def too_new(symbols: str) -> list[str]:
    """The lines of `objdump -T` that need a version above the floor."""
    refused = []
    for line in symbols.splitlines():
        found = NEED.search(line) if "*UND*" in line else None
        if found and tuple(map(int, found[2].split("."))) > FLOOR[found[1]]:
            refused.append(f"{line.split()[-1]} needs {found[0]}")
    return refused


def main(arguments: list[str]) -> int:
    control = arguments[:1] == ["--expect-refusal"]
    libraries = arguments[control:]
    if not libraries or (control and len(libraries) != 1):
        raise SystemExit(__doc__)
    refused_any = False
    for library in libraries:
        symbols = subprocess.run(["objdump", "-T", library], check=True, capture_output=True, text=True).stdout
        if "DYNAMIC SYMBOL TABLE" not in symbols:
            print(f"{library}: no dynamic symbols, so the check saw nothing")
            return 1
        refused = too_new(symbols) + exported(symbols)
        for line in refused[:20]:
            print(f"{library}: {line}")
        print(f"{library}: {len(refused)} symbols refused")
        refused_any |= bool(refused)
    return int(refused_any != control)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
