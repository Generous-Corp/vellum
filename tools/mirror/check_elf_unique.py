#!/usr/bin/env python3
"""Refuse a Linux library that defines an STB_GNU_UNIQUE symbol.

    check_elf_unique.py LIB...

The loader keeps one copy of such a symbol per process, whatever library or
version it came from, so two plug-ins would share it.
"""

from __future__ import annotations

import subprocess
import sys


def main() -> int:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    status = 0
    for library in sys.argv[1:]:
        output = subprocess.run(["nm", "-D", "--defined-only", library],
                                check=True, capture_output=True, text=True).stdout
        symbols = [line.split()[-2:] for line in output.splitlines()]
        unique = [name for kind, name in symbols if kind == "u"]
        for name in unique[:20]:
            print(f"{library}: {name}: shared across the process (STB_GNU_UNIQUE)")
        if not symbols:
            print(f"{library}: exports nothing, so the check saw no symbol")
        print(f"{library}: {len(symbols)} exports, {len(unique)} refused")
        status |= bool(unique) or not symbols
    return status


if __name__ == "__main__":
    sys.exit(main())
