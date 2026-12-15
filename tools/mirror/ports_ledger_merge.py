#!/usr/bin/env python3
"""Rebuild or check provenance/framework/ports.json after a merge.

The ledger is append-only: every row at the merge base must come first, in the
same order and unchanged, and a change may only add rows after them. A git
merge of two branches that each appended rows collides at the tail and can
leave text that is not JSON, or JSON whose rows interleave. This tool does the
merge the way the rule reads:

    ports_ledger_merge.py --merge   rewrite the ledger as the rows of the
                                    reference (origin/main) unchanged and in
                                    order, then this branch's added rows
    ports_ledger_merge.py --check   fail on an unparseable ledger or one that
                                    does not keep the merge base's rows as a
                                    prefix (the trusted judge's own rule)

Run --merge after any merge that touches the ledger, then re-run the ledger
tests. Rows are never sorted or edited.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

LEDGER = "provenance/framework/ports.json"


class LedgerMergeError(Exception):
    pass


def key(row: Any) -> str:
    return json.dumps(row, sort_keys=True)


def parse_rows(text: str, where: str) -> list[Any]:
    try:
        document = json.loads(text)
    except ValueError as error:
        raise LedgerMergeError(f"{where}: not valid JSON: {error}") from error
    if not isinstance(document, dict) or not isinstance(document.get("rows"), list):
        raise LedgerMergeError(f"{where}: must be an object with a rows list")
    return document["rows"]


def append_only_errors(base_rows: list[Any], rows: list[Any]) -> list[str]:
    """The trusted judge's comparison: the base's rows are a prefix of these rows."""
    if rows[:len(base_rows)] != base_rows:
        return [f"{LEDGER}: rows present at the merge base were removed, reordered or edited; "
                "the ledger is append-only"]
    return []


def merge_rows(base_rows: list[Any], main_rows: list[Any], head_rows: list[Any]) -> list[Any]:
    """The reference's rows unchanged and in order, then the rows only this branch added."""
    head_keys = {key(row) for row in head_rows}
    edited = [row for row in base_rows if key(row) not in head_keys]
    if edited:
        raise LedgerMergeError(f"this branch removed or edited {len(edited)} row(s) present at the merge base, "
                               f"first for {edited[0].get('framework_path') if isinstance(edited[0], dict) else edited[0]!r}; "
                               "the ledger is append-only")
    seen = {key(row) for row in main_rows}
    added = []
    for row in head_rows:
        if key(row) not in seen:
            seen.add(key(row))
            added.append(row)
    base_keys = {key(row) for row in base_rows}
    return main_rows + [row for row in added if key(row) not in base_keys]


def render(template_text: str, rows: list[Any]) -> str:
    document = json.loads(template_text)
    document["rows"] = rows
    return json.dumps(document, indent=2) + "\n"


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    if done.returncode:
        raise LedgerMergeError(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def head_text(root: Path) -> str:
    """This branch's ledger: the working file if it parses, else the committed side (HEAD)."""
    path = root / LEDGER
    try:
        text = path.read_text(encoding="utf-8")
        parse_rows(text, LEDGER)
        return text
    except (OSError, LedgerMergeError):
        return git(root, "show", f"HEAD:{LEDGER}")


def run(root: Path, reference: str, write: bool, check: bool) -> int:
    base_sha = git(root, "merge-base", "HEAD", reference).strip()
    base_rows = parse_rows(git(root, "show", f"{base_sha}:{LEDGER}"), f"merge base {base_sha[:9]}")
    if check:
        try:
            rows = parse_rows((root / LEDGER).read_text(encoding="utf-8"), LEDGER)
        except (OSError, LedgerMergeError) as error:
            print(f"ports ledger: {error}", file=sys.stderr)
            return 1
        errors = append_only_errors(base_rows, rows)
        for error in errors:
            print(f"ports ledger: {error}", file=sys.stderr)
        return 1 if errors else 0
    main_text = git(root, "show", f"{reference}:{LEDGER}")
    main_rows = parse_rows(main_text, f"{reference}")
    head = head_text(root)
    rows = merge_rows(base_rows, main_rows, parse_rows(head, "this branch"))
    out = render(main_text, rows)
    if write:
        (root / LEDGER).write_text(out, encoding="utf-8", newline="\n")
    print(f"ports ledger: {len(main_rows)} rows from {reference} + {len(rows) - len(main_rows)} added by this branch"
          + ("" if write else " (dry run; pass --write)"))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--merge", action="store_true", help="rebuild the ledger (dry run unless --write)")
    mode.add_argument("--check", action="store_true", help="fail unless the ledger parses and is append-only")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--reference", default="origin/main")
    parser.add_argument("--root", default=".")
    args = parser.parse_args(argv)
    try:
        return run(Path(args.root).resolve(), args.reference, args.write, args.check)
    except LedgerMergeError as error:
        print(f"ports ledger: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
