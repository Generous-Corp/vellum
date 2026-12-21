#!/usr/bin/env python3
"""Rebuild or check provenance/framework/ports.json after a merge.

The ledger is append-only: every row at the merge base must come first, in the
same order and unchanged, and a change may only add rows after them. A git
merge of two branches that each appended rows collides at the tail and can
leave text that is not JSON, or JSON whose rows interleave. This tool does the
merge the way the rule reads:

    ports_ledger_merge.py --merge   keep the reference ledger byte for byte
                                    and move this branch's added rows to ports.d/
    ports_ledger_merge.py --check   fail on an unparseable or invalid ledger,
                                    or one that does not keep the merge base's
                                    rows as a prefix (the trusted judge's rule)

Run --merge after any merge that touches the ledger, then re-run the ledger
tests. Rows are never sorted or edited. This branch's additions are read from
the committed side (HEAD) and from the working file, so a resolution that kept
only main's rows cannot lose them silently. Rows are ordered occurrences, not a
set: a path added, removed and added again keeps all three rows.

Known limits, by design: run --merge while the merge is still uncommitted. Once a
resolution that kept only main's rows has been committed, nothing in the
checkout says which rows the branch added, so rebuild from the pre-merge commit
(git merge --abort, then merge again). Rows that both sides appended are
matched by occurrence; when both sides append the same row around different
removals, review the rebuilt ledger by hand before committing it.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
LEDGER = "provenance/framework/ports.json"
TRANSFER = "provenance/framework/transfer.json"

_spec = importlib.util.spec_from_file_location("framework_ports", HERE / "framework_ports.py")
assert _spec and _spec.loader
fp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fp)


class LedgerMergeError(Exception):
    pass


def key(row: Any) -> str:
    return json.dumps(row, sort_keys=True)


def parse_rows(text: str, where: str) -> list[Any]:
    """The rows of a ledger the repository's own parser accepts."""
    rows, errors = fp.parse(text)
    if errors:
        raise LedgerMergeError(f"{where}: {errors[0]}")
    return rows


def append_only_errors(base_rows: list[Any], rows: list[Any]) -> list[str]:
    """The trusted judge's comparison: the base's rows are a prefix of these rows."""
    if rows[:len(base_rows)] != base_rows:
        return [f"{LEDGER}: rows present at the merge base were removed, reordered or edited; "
                "the ledger is append-only"]
    return []


def extra(rows: list[Any], taken: list[Any]) -> list[Any]:
    """The rows beyond `taken`, as ordered occurrences: each taken row consumes one equal row, first match."""
    remaining = Counter(key(row) for row in taken)
    left = []
    for row in rows:
        k = key(row)
        if remaining[k] > 0:
            remaining[k] -= 1
        else:
            left.append(row)
    return left


def keeps_base_prefix(base_rows: list[Any], rows: list[Any]) -> bool:
    """The base's rows are the first rows, in order and unchanged: reordering is as bad as removal."""
    return rows[:len(base_rows)] == base_rows


def merge_rows(base_rows: list[Any], main_rows: list[Any], head_rows: list[Any],
               working_rows: list[Any] | None = None) -> list[Any]:
    """The reference's rows unchanged and in order, then the occurrences only this branch added."""
    for name, rows in (("the reference", main_rows), ("this branch", head_rows),
                       ("the working file", working_rows)):
        if rows is not None and not keeps_base_prefix(base_rows, rows):
            raise LedgerMergeError(f"{name} removed, reordered or edited a row present at the merge base; "
                                   "the ledger is append-only")
    size = len(base_rows)
    added = head_rows[size:]
    if working_rows is not None:
        added += extra(extra(working_rows[size:], main_rows[size:]), added)
    return main_rows + extra(added, main_rows[size:])


def render(template_text: str, rows: list[Any]) -> str:
    document = json.loads(template_text)
    document["rows"] = rows
    return json.dumps(document, indent=2) + "\n"


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
    if done.returncode:
        raise LedgerMergeError(f"git {' '.join(args)} failed: {done.stderr.decode('utf-8', 'replace').strip()}")
    try:
        return done.stdout.decode("utf-8")
    except UnicodeDecodeError as error:
        raise LedgerMergeError(f"git {' '.join(args)}: output is not UTF-8: {error}") from error


def in_tree_path(root: Path, relative: str) -> Path:
    """A path inside the checkout as a regular file: no symlink on the way to it or at it."""
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise LedgerMergeError(f"{relative}: {current.relative_to(root).as_posix()} is a symlink")
    if current.exists() and not current.is_file():
        raise LedgerMergeError(f"{relative}: is not a regular file")
    return current


def ledger_path(root: Path) -> Path:
    return in_tree_path(root, LEDGER)


def row_directory(root: Path) -> Path:
    directory = root / fp.ROW_DIR
    if directory.is_symlink():
        raise LedgerMergeError(f"{fp.ROW_DIR}: is a symlink")
    if directory.exists() and not directory.is_dir():
        raise LedgerMergeError(f"{fp.ROW_DIR}: is not a directory")
    return directory


def ledger_is_unmerged(root: Path) -> bool:
    """Git lists the ledger as an unmerged path, so its working text is a conflict, not an edit."""
    return bool(git(root, "ls-files", "--unmerged", "--", LEDGER).strip())


def read_working(root: Path) -> str:
    path = ledger_path(root)
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise LedgerMergeError(f"{LEDGER}: is not UTF-8: {error}") from error
    except OSError as error:
        raise LedgerMergeError(f"{LEDGER}: unreadable: {error}") from error


def transferred_paths(root: Path) -> set[str]:
    """The framework paths the transfer record names; none when the repository has no record file.

    A record file that exists but cannot be read or does not have the expected shape is an error, not an
    empty set: replay validation depends on which paths were transferred.
    """
    path = in_tree_path(root, TRANSFER)  # raises on a symlink: the records steer replay validation
    if not path.exists():
        return set()
    try:
        records = json.loads(path.read_text(encoding="utf-8"))["records"]
        return {r["framework_path"] for r in records}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise LedgerMergeError(f"{TRANSFER}: unreadable or malformed ({type(error).__name__}: {error})") from error


def replay_errors(root: Path, rows: list[Any]) -> list[str]:
    return fp.replay(rows, transferred_paths(root))[2]


def replay_equivalent(root: Path, before: list[Any], after: list[Any]) -> bool:
    transferred = transferred_paths(root)
    return fp.replay(before, transferred) == fp.replay(after, transferred)


def migrate_row_files(root: Path, added: list[Any], existing_files: dict[str, bytes]) -> list[tuple[Path, bytes]]:
    """Return new row files for added legacy rows, preserving each path's order."""
    names = set(existing_files)
    next_numbers: dict[str, int] = {}
    for name in names:
        parsed = fp.ROW_FILE.match(name)
        if parsed:
            next_numbers[parsed["base"]] = max(next_numbers.get(parsed["base"], 0), int(parsed["n"]))
    writes: list[tuple[Path, bytes]] = []
    for row in added:
        path = row["framework_path"]
        next_numbers[path] = next_numbers.get(path, 0) + 1
        name = fp.row_file_name(path, next_numbers[path])
        if name in names:
            raise LedgerMergeError(f"{fp.ROW_DIR}/{name}: row file already exists")
        names.add(name)
        writes.append((root / fp.ROW_DIR / name, (json.dumps(row, indent=2) + "\n").encode("utf-8")))
    return writes


def run(root: Path, reference: str, write: bool, check: bool) -> int:
    base_sha = git(root, "merge-base", "HEAD", reference).strip()
    base_rows = parse_rows(git(root, "show", f"{base_sha}:{LEDGER}"), f"merge base {base_sha[:9]}")
    if check:
        try:
            rows = parse_rows(read_working(root), LEDGER)
        except LedgerMergeError as error:
            print(f"ports ledger: {error}", file=sys.stderr)
            return 1
        files, file_errors = fp.read_row_files(root)
        row_file_rows, row_errors = fp.parse_row_files(files)
        errors = append_only_errors(base_rows, rows) + file_errors + row_errors
        if not file_errors and not row_errors:
            errors += replay_errors(root, rows + [row for _, row in row_file_rows])
        for error in errors:
            print(f"ports ledger: {error}", file=sys.stderr)
        return 1 if errors else 0
    main_text = git(root, "show", f"{reference}:{LEDGER}")
    main_rows = parse_rows(main_text, reference)
    head_rows = parse_rows(git(root, "show", f"HEAD:{LEDGER}"), "HEAD")
    try:
        working_rows: list[Any] | None = parse_rows(read_working(root), "the working file")
    except LedgerMergeError:
        if not ledger_is_unmerged(root):
            raise  # an invalid ledger outside a merge conflict is the author's to fix, not ours to replace
        working_rows = None  # conflicted (markers): the committed side carries this branch's rows
    rows = merge_rows(base_rows, main_rows, head_rows, working_rows)
    added = rows[len(main_rows):]
    existing_files, file_errors = fp.read_row_files(root)
    if file_errors:
        raise LedgerMergeError(file_errors[0])
    existing_rows, row_errors = fp.parse_row_files(existing_files)
    if row_errors:
        raise LedgerMergeError(row_errors[0])
    row_writes = migrate_row_files(root, added, existing_files)
    migrated_files = dict(existing_files)
    migrated_files.update({target.name: content for target, content in row_writes})
    migrated_rows, migrated_errors = fp.parse_row_files(migrated_files)
    before = main_rows + added + [row for _, row in existing_rows]
    after = main_rows + [row for _, row in migrated_rows]
    problems = parse_rows_errors(main_text) or replay_errors(root, before) or migrated_errors
    if not replay_equivalent(root, before, after):
        problems = problems or ["moving the branch rows to ports.d/ changes framework_ports replay"]
    if problems:
        raise LedgerMergeError(f"the rebuilt ledger is not valid, so nothing was written: {problems[0]}")
    if write:
        directory = row_directory(root)
        directory.mkdir(parents=True, exist_ok=True)
        path = ledger_path(root)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".ports-", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(main_text)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        for target, content in row_writes:
            handle, temporary = tempfile.mkstemp(dir=directory, prefix=".row-", suffix=".tmp")
            try:
                with os.fdopen(handle, "wb") as stream:
                    stream.write(content)
                os.replace(temporary, target)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
    print(f"ports ledger: {len(main_rows)} rows from {reference} + {len(added)} migrated to {fp.ROW_DIR}"
          + ("" if write else " (dry run; pass --write)"))
    return 0


def parse_rows_errors(text: str) -> list[str]:
    return fp.parse(text)[1]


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
