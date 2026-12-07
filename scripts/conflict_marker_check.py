#!/usr/bin/env python3
"""Fail when tracked Vellum files contain committed git conflict markers."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# Deliberate, reviewable escape hatch for tracked fixtures that document VCS syntax.
ALLOWLIST: frozenset[str] = frozenset()


class GitError(Exception):
    """A git read failed; callers must report it as a violation (fail closed)."""


# Scope, stated once so a pass is never mistaken for more than it is:
# - Content comes from committed/staged Git BLOBS (`git ls-files -s` + `git cat-file`),
#   never from the working tree, so permissions, symlinks, sparse checkout and
#   skip-worktree cannot hide a file. A symlink's blob is its target text and is scanned
#   without following it.
# - Every blob is scanned, whatever its size or whether it looks binary. A NUL byte used
#   to exempt a file, which let markers hide behind one. Markers need a line start plus
#   seven repeated characters and whitespace, so random binary data does not trip them.
# - UTF-16/32 text is scanned too: each blob is also scanned with NUL bytes removed
#   and leading byte-order marks stripped.
# - CR, LF and CRLF line endings all start a line.
# - Gitlinks (submodules, mode 160000) hold only a commit id, no file content, so they
#   are skipped; the submodule repository owns its own content.
# - Run it from the repository top level (the default): --root <subdir> narrows an index
#   scan to that subtree.
# - Files that are not tracked are out of scope; the guard checks what lands.
# - Git LFS pointer files are scanned as the small text they are, not the LFS payload.
# - An unmerged index entry (any non-zero merge stage) is itself a violation.
GITLINK_MODE = "160000"
BOMS = (b"\xef\xbb\xbf", b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff", b"\xff\xfe", b"\xfe\xff")

START_END_RE = re.compile(rb"^(?:<{7}|>{7}|\|{7})(?:\s|$)")
SEPARATOR_RE = re.compile(rb"^={7}$")


# Inherited repository-redirecting variables could point git at an empty index or another
# repository, which would scan nothing and pass. Replace refs would swap marker blobs
# for clean ones. Scrub both so the scan reads the repository at --root as committed.
_SCRUBBED_ENV = (
    "GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_REPLACE_REF_BASE", "GIT_NAMESPACE",
    "GIT_COMMON_DIR", "GIT_PREFIX",
)


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED_ENV}
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    return env


def _git(root: Path, *args: str) -> bytes:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args], check=True, capture_output=True, env=_git_env()
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise GitError(f"git {' '.join(args[:2])} failed: {exc}") from exc


def _decode_path(raw: bytes) -> str:
    return raw.decode("utf-8", "surrogateescape")


def _index_entries(root: Path) -> list[tuple[str, str, str, str]]:
    """Return (mode, sha, stage, path) for every index entry."""
    entries = []
    for record in _git(root, "ls-files", "-s", "-z").split(b"\0"):
        if not record:
            continue
        meta, sep, path = record.partition(b"\t")
        parts = meta.split()
        if not sep or len(parts) != 3:
            raise GitError(f"unparseable index entry: {record!r}")
        entries.append((parts[0].decode(), parts[1].decode(), parts[2].decode(), _decode_path(path)))
    return entries


def _tree_entries(root: Path, rev: str, paths: set[str]) -> list[tuple[str, str, str, str]]:
    entries = []
    for record in _git(root, "ls-tree", "-r", "-z", rev).split(b"\0"):
        if not record:
            continue
        meta, sep, path = record.partition(b"\t")
        parts = meta.split()
        if not sep or len(parts) != 3:
            raise GitError(f"unparseable tree entry: {record!r}")
        name = _decode_path(path)
        if name in paths:
            entries.append((parts[0].decode(), parts[2].decode(), "0", name))
    return entries


class BlobReader:
    """Read blobs through one long-lived `git cat-file --batch` process."""

    def __init__(self, root: Path) -> None:
        try:
            self._proc = subprocess.Popen(
                ["git", "-C", str(root), "cat-file", "--batch"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=_git_env(),
            )
        except OSError as exc:
            raise GitError(f"cannot start git cat-file: {exc}") from exc

    def read(self, sha: str) -> bytes:
        proc = self._proc
        assert proc.stdin is not None and proc.stdout is not None
        try:
            proc.stdin.write(sha.encode() + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise GitError(f"object {sha} is not a readable blob: {b' '.join(header)!r}")
            size = int(header[2])
            data = proc.stdout.read(size)
            proc.stdout.read(1)  # trailing newline
        except (OSError, ValueError) as exc:
            raise GitError(f"object {sha} unreadable: {exc}") from exc
        if len(data) != size:
            raise GitError(f"object {sha} truncated: {len(data)} of {size} bytes")
        return data

    def close(self) -> None:
        if self._proc.stdin:
            self._proc.stdin.close()
        if self._proc.stdout:
            self._proc.stdout.close()
        self._proc.wait()


def _variants(data: bytes) -> list[bytes]:
    out = [data]
    if b"\0" in data:
        out.append(data.replace(b"\0", b""))
    stripped = []
    for item in out:
        for bom in BOMS:
            if item.startswith(bom):
                item = item[len(bom):]
                break
        stripped.append(item)
    return stripped


def scan_bytes(data: bytes, rel: str) -> list[str]:
    hits: dict[int, str] = {}
    for variant in _variants(data):
        separators: list[int] = []
        found: list[int] = []
        for lineno, line in enumerate(variant.splitlines(), start=1):
            if START_END_RE.match(line):
                found.append(lineno)
            elif SEPARATOR_RE.match(line):
                separators.append(lineno)
        for lineno in found:
            hits[lineno] = "conflict marker"
        if found:
            for lineno in separators:
                hits.setdefault(lineno, "conflict separator")
    return [
        f"{rel}:{lineno}: git {kind} committed — resolve the conflict before landing this file."
        for lineno, kind in sorted(hits.items())
    ]


def scan_text(text: str, rel: str) -> list[str]:
    return scan_bytes(text.encode("utf-8", "surrogateescape"), rel)


def _scan_entries(root: Path, entries: list[tuple[str, str, str, str]]) -> list[str]:
    violations: list[str] = []
    reader = BlobReader(root)
    try:
        for mode, sha, stage, rel in entries:
            if rel in ALLOWLIST or mode == GITLINK_MODE:
                continue
            if stage != "0":
                violations.append(f"{rel}: unmerged index entry (stage {stage}) — resolve the conflict.")
                continue
            try:
                violations.extend(scan_bytes(reader.read(sha), rel))
            except GitError as exc:
                violations.append(f"conflict-marker: {rel}: cannot inspect blob, failing closed ({exc}).")
    finally:
        reader.close()
    return violations


def run(root: Path) -> list[str]:
    try:
        entries = _index_entries(root)
        return _scan_entries(root, entries)
    except GitError as exc:
        return [f"conflict-marker: not a git working tree — cannot enumerate files ({exc})."]


def run_commit(root: Path, base: str, rev: str) -> list[str]:
    try:
        names = {
            _decode_path(n)
            for n in _git(
                root, "diff", "--name-only", "-z", "--diff-filter=ACMRT", f"{base}...{rev}"
            ).split(b"\0")
            if n
        }
        entries = _tree_entries(root, rev, names)
        missing = names - {e[3] for e in entries}
        violations = [
            f"conflict-marker: {rel}: changed path not found in {rev}, failing closed."
            for rel in sorted(missing)
            if rel not in ALLOWLIST
        ]
        return violations + _scan_entries(root, entries)
    except GitError as exc:
        return [f"conflict-marker: not a git working tree — cannot read {rev} ({exc})."]


_LT = "<" * 7
_GT = ">" * 7
_PIPE = "|" * 7
_EQ = "=" * 7


def selftest() -> int:
    failures = 0
    conflict = f"a\n{_LT} HEAD\nmine\n{_EQ}\ntheirs\n{_GT} branch\nb\n"

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        if ok:
            print(f"[ok] {name}")
        else:
            failures += 1
            print(f"[FAIL] {name} {detail}")

    def git(root: Path, *args: str, stdin: bytes | None = None) -> None:
        subprocess.run(
            ["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=T", *args],
            check=True,
            capture_output=True,
            input=stdin,
        )

    def make(root: Path, files: dict[str, str | bytes], links: dict[str, str] | None = None) -> None:
        git(root, "init", "-q")
        for rel, content in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")
        for rel, target in (links or {}).items():
            os.symlink(target, root / rel)
        git(root, "add", "-A")

    def case(name: str, files: dict[str, str | bytes], expect_hit: bool,
             links: dict[str, str] | None = None) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            make(root, files, links)
            found = run(root)
            check(name, bool(found) == expect_hit, f"found={found}")

    case("conflict fixture is flagged", {"fixture.txt": conflict}, True)
    case("clean tree passes", {"source.cpp": "int main() { return 0; }\n"}, False)
    case("separator-only content passes", {"doc.md": f"Heading\n{_EQ}\n"}, False)
    case("diff3 base marker is flagged", {"fixture.txt": f"{_LT} HEAD\n{_PIPE} base\n{_EQ}\n{_GT} branch\n"}, True)
    case("CRLF markers are flagged", {"f.txt": conflict.replace("\n", "\r\n")}, True)
    case("lone CR markers are flagged", {"f.txt": conflict.replace("\n", "\r")}, True)
    case("markers after a NUL byte are flagged (no binary exemption)",
         {"f.bin": b"\0\1\2\n" + conflict.encode()}, True)
    case("UTF-16LE markers with BOM are flagged", {"f.txt": b"\xff\xfe" + conflict.encode("utf-16-le")}, True)
    case("UTF-16BE markers with BOM are flagged", {"f.txt": b"\xfe\xff" + conflict.encode("utf-16-be")}, True)
    case("UTF-16LE markers without BOM are flagged", {"f.txt": conflict.encode("utf-16-le")}, True)
    case("UTF-8 BOM markers are flagged", {"f.txt": b"\xef\xbb\xbf" + conflict.encode()}, True)
    case("invalid UTF-8 beside markers is flagged", {"f.txt": b"\xff\xfe\x80\n" + conflict.encode()}, True)
    case("large file with trailing markers is flagged", {"f.txt": b"x\n" * 3_000_000 + conflict.encode()}, True)
    case("marker mid-line passes", {"f.txt": f"x {_LT} HEAD\n"}, False)
    case("symlink whose target text holds markers is flagged", {}, True, links={"link": f"{_LT} HEAD"})
    case("dangling clean symlink is inspected and passes", {"a.txt": "x\n"}, False,
         links={"link": "does/not/exist"})

    # Unreadable object: the index points at a blob that is gone. Must fail closed.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        make(root, {"f.txt": conflict})
        sha = subprocess.run(["git", "-C", str(root), "rev-parse", ":f.txt"], check=True,
                             capture_output=True, text=True).stdout.strip()
        obj = root / ".git" / "objects" / sha[:2] / sha[2:]
        obj.chmod(0o644)
        obj.unlink()
        found = run(root)
        check("missing blob is a violation", any("cannot inspect" in v for v in found), str(found))

    # Unreadable working-tree file must not hide committed markers.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        make(root, {"f.txt": conflict})
        (root / "f.txt").chmod(0)
        try:
            check("unreadable working file is still scanned from its blob", bool(run(root)))
        finally:
            (root / "f.txt").chmod(0o644)

    # Working tree edits that remove markers do not mask the staged blob.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        make(root, {"f.txt": conflict})
        (root / "f.txt").write_text("clean\n", encoding="utf-8")
        check("staged markers are caught despite a clean working file", bool(run(root)))

    # Untracked files are out of scope.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        make(root, {"a.txt": "x\n"})
        (root / "untracked.txt").write_text(conflict, encoding="utf-8")
        check("untracked file is out of scope", not run(root))

    # Gitlink (submodule) entries carry no file content and are skipped.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        make(root, {"a.txt": "x\n"})
        git(root, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},sub")
        check("gitlink entry is skipped and does not error", not run(root), str(run(root)))

    # Unmerged index entries are violations.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        make(root, {"a.txt": "x\n"})
        sha = subprocess.run(["git", "-C", str(root), "rev-parse", ":a.txt"], check=True,
                             capture_output=True, text=True).stdout.strip()
        git(root, "update-index", "--index-info",
            stdin="".join(f"100644 {sha} {n}\tu.txt\n" for n in (1, 2, 3)).encode())
        check("unmerged index entry is a violation", any("unmerged" in v for v in run(root)))

    # Redirecting env vars and replace refs must not hide committed markers.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        make(root, {"f.txt": conflict})
        saved_env = dict(os.environ)
        try:
            os.environ["GIT_INDEX_FILE"] = str(root / "no-such-index")
            check("GIT_INDEX_FILE cannot empty the scan", bool(run(root)))
            del os.environ["GIT_INDEX_FILE"]
            os.environ["GIT_DIR"] = str(Path(td) / "nowhere")
            check("GIT_DIR cannot redirect the scan", bool(run(root)))
        finally:
            os.environ.clear()
            os.environ.update(saved_env)
        clean = subprocess.run(["git", "-C", str(root), "hash-object", "-w", "--stdin"], input=b"clean\n",
                               check=True, capture_output=True).stdout.decode().strip()
        marked = subprocess.run(["git", "-C", str(root), "rev-parse", ":f.txt"], check=True,
                                capture_output=True, text=True).stdout.strip()
        git(root, "replace", marked, clean)
        check("replace ref cannot swap in a clean blob", bool(run(root)))

    # Not a git tree fails closed.
    with tempfile.TemporaryDirectory() as td:
        found = run(Path(td))
        check("non-git directory fails closed", bool(found) and found[0].startswith("conflict-marker: not a git"))

    global ALLOWLIST
    saved = ALLOWLIST
    try:
        ALLOWLIST = frozenset({"fixtures/conflict.txt"})
        case("allowlisted fixture passes", {"fixtures/conflict.txt": conflict}, False)
    finally:
        ALLOWLIST = saved

    # --rev mode.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        make(root, {"source.cpp": "int a;\n"})
        git(root, "commit", "-qm", "seed")
        (root / "source.cpp").write_text(conflict, encoding="utf-8")
        git(root, "commit", "-qam", "markers")
        (root / "source.cpp").write_text("int a;\n", encoding="utf-8")
        check("committed markers are checked from revision blobs", bool(run_commit(root, "HEAD~1", "HEAD")))
        check("bad base ref fails closed", bool(run_commit(root, "no-such-ref", "HEAD")))
        os.symlink(f"{_LT} HEAD", root / "ln")
        git(root, "add", "ln")
        git(root, "commit", "-qm", "link")
        check("--rev scans a newly added symlink blob", bool(run_commit(root, "HEAD~1", "HEAD")))
        (root / "ln").unlink()
        (root / "ln").write_text("int b;\n", encoding="utf-8")
        git(root, "commit", "-qam", "link-to-file")
        os.remove(root / "ln")
        os.symlink(f"{_GT} x", root / "ln")
        git(root, "commit", "-qam", "file-to-symlink")
        check("--rev scans a file-to-symlink type change", bool(run_commit(root, "HEAD~1", "HEAD")))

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
    violations = run_commit(root, args.base, args.rev) if args.rev is not None else run(root)
    if violations:
        for violation in violations:
            print(violation)
        return 2 if violations[0].startswith("conflict-marker: not a git") else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
