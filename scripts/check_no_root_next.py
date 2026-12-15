#!/usr/bin/env python3
"""Reject the scratch planning file at the repository root."""

from __future__ import annotations

import argparse
from pathlib import Path


def errors(root: Path) -> list[str]:
    if (root / "NEXT.md").is_file():
        return ["root NEXT.md is not allowed; put live follow-ups under docs/"]
    return []


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", nargs="?", type=Path, default=Path.cwd())
    args = parser.parse_args()
    findings = errors(args.root)
    for finding in findings:
        print(f"check-no-root-next: {finding}")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
