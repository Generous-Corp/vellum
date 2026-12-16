#!/usr/bin/env python3
"""Choose which open pull requests the merge-ahead workflow checks.

Reads the open pull requests as JSON lines (one `pulls` API object per line)
and prints two GitHub Actions outputs: `matrix`, a JSON object whose `include`
rows are `{"pr": <number>, "head": <40-hex sha>}`, and `count`.

Only pull requests whose head lives in this repository are chosen: a fork's
code must never run on the fleet runner class. Drafts, pull requests that do
not target main, held or superseded pull requests, and rows with a malformed
number or head are skipped. The oldest pull requests come first, so a cap
never starves the pull request that has waited longest.

This script runs in the trusted plan job and never runs pull request code.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

BASE_BRANCH = "main"
SKIP_LABELS = frozenset({"shipyard:hold", "superseded"})
MAX_PRS = 100
SHA_RE = re.compile(r"[0-9a-f]{40}")
PR_RE = re.compile(r"[1-9][0-9]*")


def _full_name(side: object) -> str | None:
    if not isinstance(side, dict):
        return None
    repo = side.get("repo")
    if not isinstance(repo, dict):
        return None
    name = repo.get("full_name")
    return name if isinstance(name, str) else None


def plan(rows: Iterable[dict], repository: str, requested: str = "",
         cap: int = MAX_PRS) -> tuple[list[dict], int]:
    """Return the chosen `{pr, head}` rows, oldest first, and how many eligible
    pull requests the cap left out."""
    requested = requested.strip()
    if requested and not PR_RE.fullmatch(requested):
        raise ValueError("the requested pull request must be a positive integer")
    chosen: dict[int, str] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("draft") is not False:
            continue
        number = row.get("number")
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            continue
        if requested and number != int(requested):
            continue
        base = row.get("base")
        if not isinstance(base, dict) or base.get("ref") != BASE_BRANCH:
            continue
        if _full_name(base) != repository:
            continue
        head = row.get("head")
        if _full_name(head) != repository:
            continue
        sha = head.get("sha")
        if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            continue
        labels = row.get("labels")
        if not isinstance(labels, list):
            continue
        names = {label.get("name") for label in labels if isinstance(label, dict)}
        if names & SKIP_LABELS:
            continue
        if number in chosen:
            continue
        chosen[number] = sha
    ordered = [{"pr": number, "head": chosen[number]} for number in sorted(chosen)]
    return ordered[:cap], max(0, len(ordered) - cap)


def read_rows(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def outputs(chosen: list[dict]) -> str:
    matrix = json.dumps({"include": chosen}, sort_keys=True, separators=(",", ":"))
    return f"matrix={matrix}\ncount={len(chosen)}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pulls", type=Path, help="open pull requests, one JSON object per line")
    parser.add_argument("--repo", required=True, help="owner/name of this repository")
    parser.add_argument("--requested", default="", help="check only this pull request number")
    args = parser.parse_args(argv)
    try:
        chosen, omitted = plan(read_rows(args.pulls), args.repo, args.requested)
    except ValueError as error:
        print(f"merge-ahead plan: {error}", file=sys.stderr)
        return 2
    if args.requested.strip() and not chosen:
        notice = (f"merge-ahead: pull request {args.requested.strip()} is not eligible "
                  "(not open against main, a draft, from a fork, held or superseded); nothing to check")
        print(f"::notice::{notice}", file=sys.stderr)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write(notice + "\n")
    if omitted:
        print(f"merge-ahead plan: {omitted} newer pull request(s) left out by the cap of {MAX_PRS}",
              file=sys.stderr)
    sys.stdout.write(outputs(chosen))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
