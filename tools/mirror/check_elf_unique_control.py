#!/usr/bin/env python3
"""Verify that the ELF unique-symbol checker rejects the planted control."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


EXPECTED = re.compile(r"planted_unique.*shared across the process")


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: check_elf_unique_control.py LIBRARY")

    checker = Path(__file__).with_name("check_elf_unique.py")
    result = subprocess.run(
        [sys.executable, "-I", str(checker), sys.argv[1]],
        capture_output=True,
        text=True,
    )
    output = result.stdout + result.stderr
    print(output, end="")
    if result.returncode != 1:
        print(
            f"control checker exited {result.returncode}, expected 1",
            file=sys.stderr,
        )
        return 1
    if not EXPECTED.search(output):
        print("control checker output lacked the planted-symbol diagnostic", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
