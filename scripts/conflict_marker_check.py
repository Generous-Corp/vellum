#!/usr/bin/env python3
"""Fail when tracked Vellum files contain committed git conflict markers."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

START_END_RE = re.compile(r"^(?:<{7}|>{7}|\|{7})(?:\s|$)")
SEPARATOR_RE = re.compile(r"^={7}$")

# Deliberate, reviewable escape hatch for tracked fixtures that document VCS syntax.
ALLOWLIST: frozenset[str] = frozenset()


def _tracked_files(root: Path) -> list[str] | None:
    try:
        output = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            check=True,
            capture_output=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return [path for path in output.decode("utf-8", "surrogateescape").split("\0") if path]


def _is_binary(data: bytes) -> bool:
    return b"\0" in data[:8000]


def scan_text(text: str, rel: str) -> list[str]:
    hits: list[tuple[int, str]] = []
    separators: list[int] = []
    saw_boundary = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        if START_END_RE.match(line):
            hits.append((lineno, "conflict marker"))
            saw_boundary = True
        elif SEPARATOR_RE.match(line):
            separators.append(lineno)
    if saw_boundary:
        hits.extend((lineno, "conflict separator") for lineno in separators)
    hits.sort()
    return [
        f"{rel}:{lineno}: git {kind} committed — resolve the conflict before landing this file."
        for lineno, kind in hits
    ]


def scan_file(path: Path, rel: str) -> list[str]:
    try:
        data = path.read_bytes()
    except OSError:
        return []
    if _is_binary(data):
        return []
    return scan_text(data.decode("utf-8", "ignore"), rel)


def run(root: Path) -> list[str]:
    files = _tracked_files(root)
    if files is None:
        return ["conflict-marker: not a git working tree — cannot enumerate files."]
    violations: list[str] = []
    for rel in files:
        if rel not in ALLOWLIST:
            violations.extend(scan_file(root / rel, rel))
    return violations


def _blob(root: Path, rev: str, rel: str) -> bytes | None:
    try:
        return subprocess.run(
            ["git", "-C", str(root), "show", f"{rev}:{rel}"],
            check=True,
            capture_output=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def run_commit(root: Path, base: str, rev: str) -> list[str]:
    try:
        names = subprocess.run(
            ["git", "-C", str(root), "diff", "--name-only", "-z", "--diff-filter=ACMR", f"{base}...{rev}"],
            check=True,
            capture_output=True,
        ).stdout.decode("utf-8", "surrogateescape").split("\0")
    except (OSError, subprocess.CalledProcessError):
        return [f"conflict-marker: not a git working tree — cannot read {rev}."]
    violations: list[str] = []
    for rel in names:
        if not rel or rel in ALLOWLIST:
            continue
        data = _blob(root, rev, rel)
        if data is not None and not _is_binary(data):
            violations.extend(scan_text(data.decode("utf-8", "ignore"), rel))
    return violations


_LT = "<" * 7
_GT = ">" * 7
_PIPE = "|" * 7
_EQ = "=" * 7


def selftest() -> int:
    failures = 0

    def case(name: str, files: dict[str, str], expect_hit: bool) -> None:
        nonlocal failures
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
            for rel, content in files.items():
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
            found = run(root)
            if bool(found) != expect_hit:
                failures += 1
                print(f"[FAIL] {name}: found={len(found)}")
            else:
                print(f"[ok] {name}")

    conflict = f"a\n{_LT} HEAD\nmine\n{_EQ}\ntheirs\n{_GT} branch\nb\n"
    case("conflict fixture is flagged", {"fixture.txt": conflict}, True)
    case("clean tree passes", {"source.cpp": "int main() { return 0; }\n"}, False)
    case("separator-only content passes", {"doc.md": f"Heading\n{_EQ}\n"}, False)
    case("diff3 base marker is flagged", {"fixture.txt": f"{_LT} HEAD\n{_PIPE} base\n{_EQ}\n{_GT} branch\n"}, True)

    global ALLOWLIST
    saved = ALLOWLIST
    try:
        ALLOWLIST = frozenset({"fixtures/conflict.txt"})
        case("allowlisted fixture passes", {"fixtures/conflict.txt": conflict}, False)
    finally:
        ALLOWLIST = saved

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.invalid"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
        source = root / "source.cpp"
        source.write_text("int a;\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "seed"], check=True)
        source.write_text(conflict, encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "commit", "-qam", "markers"], check=True)
        source.write_text("int a;\n", encoding="utf-8")
        if not run_commit(root, "HEAD~1", "HEAD"):
            failures += 1
            print("[FAIL] committed markers are checked from revision blobs")
        else:
            print("[ok] committed markers are checked from revision blobs")

    return failures


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--rev")
    parser.add_argument("--base", default="origin/main")
    args = parser.parse_args(argv[1:])
    if args.selftest:
        failures = selftest()
        if failures:
            print(f"selftest: {failures} case(s) failed", file=sys.stderr)
            return 1
        print("selftest: all cases passed")
        return 0
    root = Path(args.root) if args.root else Path(__file__).resolve().parents[1]
    violations = run_commit(root, args.base, args.rev) if args.rev else run(root)
    if violations:
        for violation in violations:
            print(violation)
        return 2 if violations[0].startswith("conflict-marker: not a git") else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
