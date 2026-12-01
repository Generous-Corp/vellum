#!/usr/bin/env python3
"""Checks that the trace slices the editor timing comparison reads exist under their agreed names.

    check_slice_names.py <repo>

Each row names a slice, its category and the source file that opens it. The
slice names are a query vocabulary shared with trace-analysis tooling, so a
rename is a break: a missing or renamed slice fails here instead of reading as
zero in a later comparison.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# (category, name, source file) rows. Rows are added alongside the slices
# they pin, in changes of their own.
SLICES: tuple[tuple[str, str, str], ...] = ()


def errors(repo: Path, slices=SLICES) -> list[str]:
    found: list[str] = []
    for category, name, relative in slices:
        try:
            text = (repo / relative).read_text(encoding="utf-8")
        except OSError as error:
            found.append(f"{relative}: unreadable: {error}")
            continue
        if not re.search(rf'"{re.escape(category)}",\s*"{re.escape(name)}"', text):
            found.append(f'{relative}: no slice ("{category}", "{name}")')
    return found


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    problems = errors(Path(sys.argv[1]))
    for problem in problems:
        print(f"FAIL {problem}")
    if not problems:
        print(f"{len(SLICES)} trace slice names present")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
