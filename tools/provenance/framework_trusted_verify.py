#!/usr/bin/env python3
"""Judge a pull request's framework/ change with the default branch's rules.

Run by .github/workflows/framework-trusted-verify.yml on `pull_request_target`
and `merge_group`, from a checkout of the base (the default branch), never of
the pull request. The pull request's tree is data: its commit objects are
fetched into the trusted checkout, and this script materializes them into a
separate directory from git objects alone (no checkout, so no filters,
attributes, LFS or hooks), then judges that directory with the trusted copy of
verify_extraction.py. Nothing from the pull request is imported or executed.

- A change that touches neither framework/ data nor a framework rule file is
  a no-op pass.
- A change that introduces the transfer record is judged by
  framework_introduction_errors: no rule file may change, the landed rename
  tool must reproduce framework/ from the base's mirror/, the record must be
  the derived one, and the debt baseline must be the live counts.
- A later change to framework/ data is held to the full framework regime.
- A change to rule files alone is a rules change; its review judges it.

Exit: 0 pass (or no-op), 1 refused, 2 the inputs could not be read.

`newest-run` is the guard the workflow runs before it posts anything: a rerun
of an older run for the same head must not overwrite the status the newest run
owns. Exit: 0 this run is the newest and may post, 3 a newer run owns the
status (post nothing), 2 the run list could not be read (post nothing).
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The mirror's blob-origin ledger is judged data too: native rows are cleared against it, so an edit to it
# alone is never a no-op.
FRAMEWORK_DATA_PREFIXES = ("framework/", "mirror/", "provenance/framework/", "provenance/framework-name-debt.json",
                           "provenance/mirror/blob-origins.json")
# Git, with nothing a repository's config or content can redirect.
SAFE_GIT = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
            "-c", "filter.lfs.smudge=", "-c", "filter.lfs.process=", "-c", "filter.lfs.required=false"]
GIT_BATCH_TIMEOUT_SECONDS = 120


class InputError(RuntimeError):
    pass


def load_verifier():
    spec = importlib.util.spec_from_file_location("verify_extraction", HERE / "verify_extraction.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("verify_extraction", module)
    spec.loader.exec_module(module)
    return module


def git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_LFS_SKIP_SMUDGE="1", GIT_TERMINAL_PROMPT="0")
    command = [*SAFE_GIT, "-C", str(repo), *args]
    label = f"git {' '.join(args[:2])}"
    if data is None:
        result = subprocess.run(command, capture_output=True, env=env, check=False)
        if result.returncode == 0:
            return result.stdout
        stderr = result.stderr
    else:
        # The full-tree batch can fill both sides of a pipe. Private temporary
        # files let Git read and write without waiting on the parent to drain it.
        with tempfile.TemporaryFile() as request, tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as error:
            request.write(data)
            request.seek(0)
            try:
                status = subprocess.run(command, stdin=request, stdout=output, stderr=error, env=env,
                                        check=False, timeout=GIT_BATCH_TIMEOUT_SECONDS).returncode
            except subprocess.TimeoutExpired as exc:
                raise InputError(f"{label} timed out after {GIT_BATCH_TIMEOUT_SECONDS:g} seconds") from exc
            if status == 0:
                output.seek(0)
                return output.read()
            error.seek(0)
            stderr = error.read()
    raise InputError(f"{label} failed: {stderr.decode(errors='replace').strip()}")


def materialize(source: Path, head: str, dest_parent: Path) -> Path:
    """Write `head`'s tree into a fresh 0700 directory under `dest_parent`; return it.

    The directory is a repository that borrows `source`'s objects: its HEAD is
    `head` (detached) and its index is `head`'s tree, so git reads of it see
    the pull request's commit. Files are written from blobs, byte for byte,
    each created new (O_EXCL) without following a link (O_NOFOLLOW) in a
    directory made here, never through one. The tree may hold only regular
    files: a symlink, a gitlink, a duplicate path or an unsafe name is
    refused before anything is written. The directory is never inside the
    trusted checkout, nor the checkout inside it.
    """
    top = Path(git(source, "rev-parse", "--show-toplevel").decode().strip()).resolve()
    common = Path(git(source, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()).resolve()
    dest = Path(tempfile.mkdtemp(prefix="pr-", dir=dest_parent)).resolve()
    os.chmod(dest, 0o700)
    for trusted_path in (top, common):
        if dest.is_relative_to(trusted_path) or trusted_path.is_relative_to(dest):
            raise InputError(f"the change would be materialized inside, or around, the trusted checkout {trusted_path}")
    listing = git(source, "ls-tree", "-r", "-z", "--full-tree", head)
    entries = []
    seen: set[str] = set()
    if listing and not listing.endswith(b"\0"):
        raise InputError("the tree listing is not NUL-terminated")
    for item in listing.split(b"\0")[:-1]:
        if not item:
            raise InputError("the tree listing holds an empty record")
        try:
            meta, raw_path = item.split(b"\t", 1)
            mode, kind, sha = meta.decode().split()
        except ValueError as exc:
            raise InputError("the tree listing holds a malformed record") from exc
        path = raw_path.decode("utf-8", errors="surrogateescape")
        parts = path.split("/")
        if path.startswith("/") or any(part in ("", ".", "..", ".git") for part in parts):
            raise InputError(f"the tree holds an unsafe path {path!r}")
        if path in seen:
            raise InputError(f"the tree lists {path!r} twice")
        seen.add(path)
        if kind != "blob" or mode not in ("100644", "100755"):
            raise InputError(f"the tree holds {path!r} as {mode} {kind}; only regular files are judged")
        entries.append((mode, sha, parts))
    # A path cannot be both a file and a directory of another path.
    directories = {"/".join(parts[:i]) for _, _, parts in entries for i in range(1, len(parts))}
    clash = sorted(directories & seen)
    if clash:
        raise InputError(f"the tree lists {clash[0]!r} as both a file and a directory")
    object_format = git(source, "rev-parse", "--show-object-format").decode().strip()
    if object_format not in ("sha1", "sha256"):
        raise InputError("unsupported Git object format")
    git(dest, "init", "-q", f"--object-format={object_format}")
    alternates = dest / ".git/objects/info/alternates"
    alternates.write_text(str(common / "objects") + "\n", encoding="utf-8")
    git(dest, "update-ref", "--no-deref", "HEAD", head)
    git(dest, "read-tree", head)
    # The index holds the whole committed tree; the listing the files are written from must match it exactly.
    indexed = set()
    indexed_paths = set()
    index_listing = git(dest, "ls-files", "-s", "-z")
    if index_listing and not index_listing.endswith(b"\0"):
        raise InputError("the index listing is not NUL-terminated")
    for item in index_listing.split(b"\0")[:-1]:
        try:
            meta, raw_path = item.split(b"\t", 1)
            index_mode, index_sha, stage = meta.decode().split()
        except ValueError as exc:
            raise InputError("the index listing holds a malformed record") from exc
        index_path = raw_path.decode("utf-8", errors="surrogateescape")
        if index_path in indexed_paths:
            raise InputError(f"the index lists {index_path!r} twice")
        indexed_paths.add(index_path)
        indexed.add((index_mode, index_sha, index_path, stage))
    listed = {(mode, sha, "/".join(parts), "0") for mode, sha, parts in entries}
    if indexed != listed:
        raise InputError("the tree listing does not match the committed tree: "
                         f"{len(indexed ^ listed)} entr{'y' if len(indexed ^ listed) == 1 else 'ies'} differ")
    batch = git(source, "cat-file", "--batch", data="".join(f"{sha}\n" for _, sha, _ in entries).encode())
    offset = 0
    for mode, sha, parts in entries:
        header_end = batch.find(b"\n", offset)
        header = batch[offset:header_end] if header_end >= 0 else b""
        expected_length = 40 if object_format == "sha1" else 64
        if not re.fullmatch(rf"[0-9a-f]{{{expected_length}}}", sha):
            raise InputError("the tree has an invalid full object ID")
        match = re.fullmatch(re.escape(sha.encode()) + rb" blob (0|[1-9][0-9]*)", header)
        if match is None:
            raise InputError(f"invalid batch header for {sha}")
        start = header_end + 1
        try:
            size = int(match[1])
        except ValueError as exc:
            raise InputError("invalid batch payload length") from exc
        end = start + size
        if end >= len(batch) or batch[end:end + 1] != b"\n":
            raise InputError(f"truncated batch payload or missing delimiter for {sha}")
        content = batch[start:end]
        # The header names the requested object, but only the payload's own hash proves
        # these are that object's bytes.
        digest = hashlib.sha1 if object_format == "sha1" else hashlib.sha256
        if digest(b"blob %d\0" % size + content).hexdigest() != sha:
            raise InputError(f"the batch payload for {sha} does not hash to that object")
        offset = end + 1
        directory = dest
        for part in parts[:-1]:
            directory = directory / part
            if os.path.lexists(directory):
                if directory.is_symlink() or not directory.is_dir():
                    raise InputError(f"{'/'.join(parts)}: {directory} is not a directory made here")
            else:
                os.mkdir(directory, 0o700)
        target = directory / parts[-1]
        if os.path.lexists(target):
            raise InputError(f"{'/'.join(parts)} already exists")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(target, flags, 0o755 if mode == "100755" else 0o644)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
    if offset != len(batch):
        raise InputError("unexpected trailing batch data")
    return dest


def judge(root: Path, base: str) -> dict:
    """The trusted verdict on `base..HEAD` of `root`."""
    verifier = load_verifier()
    os.environ["VELLUM_GIT_BASE"] = base
    # --no-renames: a file moved out of (or into) a judged path counts on both sides.
    changed = git(root, "diff", "--no-renames", "--name-only", "-z", base, "HEAD").decode("utf-8", errors="surrogateescape")
    names = [name for name in changed.split("\0") if name]
    data = sorted(n for n in names if n.startswith(FRAMEWORK_DATA_PREFIXES))
    rules = sorted(n for n in names if n.startswith(verifier.FRAMEWORK_RULE_PATHS))
    if not data and not rules:
        return {"status": "pass", "mode": "no-op", "errors": []}
    if not data:
        return {"status": "pass", "mode": "rules-only", "errors": [], "rule_files": rules}
    # The one transfer-state reading decides introduction against change.
    errors, checks = verifier.verify_framework(root, None, "origin/main", defer_identity=True)
    if verifier.MIRROR_ORIGIN_RECORDS in names:
        # Judged on its own history, whatever path verify_framework takes (no framework/, no native rows).
        errors = errors + [e for e in verifier.mirror_origin_ledger_history_errors(root) if e not in errors]
    state = checks.get("framework_transfer_state") or {}
    mode = "introduction" if state.get("introduction") else (
        "framework-change" if state.get("head_framework") else "no-framework")
    if state.get("introduction") and checks.get("framework_transfer_introduced") is not True:
        errors = errors + ["framework/ is new but was not judged as an introduction"]
    return {"status": "fail" if errors else "pass", "mode": mode, "errors": errors, "rule_files": rules}


_UTC_STAMP = re.compile(r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")


def _positive_id(value: object, what: str) -> int:
    """A run id as a positive integer; bools, floats and non-decimal strings are refused."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise InputError(f"{what} is not an integer id: {value!r}")
    if isinstance(value, str) and not re.fullmatch(r"[1-9][0-9]*", value):
        raise InputError(f"{what} is not an integer id: {value!r}")
    number = int(value)
    if number <= 0:
        raise InputError(f"{what} is not a positive id: {value!r}")
    return number


def _utc_stamp(value: object, what: str) -> datetime.datetime:
    """A strict `YYYY-MM-DDTHH:MM:SSZ` timestamp, compared as a time, never as text."""
    if not isinstance(value, str) or not _UTC_STAMP.match(value):
        raise InputError(f"{what} is not a UTC timestamp: {value!r}")
    try:
        return datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise InputError(f"{what} is not a UTC timestamp: {value!r}") from exc


def newest_run_decision(runs: object, own_run_id: object, total_count: object = None) -> tuple[bool, int]:
    """Whether `own_run_id` may post the status, and which run owns it.

    `runs` is the workflow's run list for one head commit (the `workflow_runs`
    array of the Actions API) and `total_count` the API's count of all runs for
    that head. The newest run is the latest `created_at`, ties broken by the
    higher run id. Raises InputError when the list cannot be trusted, so callers
    fail closed: malformed or non-positive ids, timestamps that are not strict
    UTC, a run id that appears more than once, a list whose length differs from `total_count`
    (a page was not fetched, or the count is inconsistent), or a list not containing this run.
    """
    own = _positive_id(own_run_id, "this run's id")
    if not isinstance(runs, list) or not runs:
        raise InputError("the run list is empty or not a list")
    if isinstance(total_count, bool) or not isinstance(total_count, int) or total_count < 0:
        raise InputError(f"the run list's total_count is missing or malformed: {total_count!r}")
    seen: dict[int, datetime.datetime] = {}
    for run in runs:
        if not isinstance(run, dict):
            raise InputError(f"the run list holds a non-object row: {run!r}")
        try:
            run_id = _positive_id(run["id"], "a run id")
            created = _utc_stamp(run["created_at"], f"run {run['id']!r}'s created_at")
        except KeyError as exc:
            raise InputError(f"the run list is unreadable: missing {exc}") from exc
        if run_id in seen:
            raise InputError(f"run {run_id} appears more than once in the run list")
        seen[run_id] = created
    if len(runs) != total_count:
        raise InputError(f"the run list does not match the API's count: {len(runs)} rows, total_count {total_count}")
    if own not in seen:
        raise InputError(f"run {own} is not in the run list")
    owner = max((created, run_id) for run_id, created in seen.items())[1]
    return owner == own, owner


def reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"the run list repeats the field {key!r}")
        result[key] = value
    return result


# The workflow reads this marker from the trusted judge: a newest-run without it cannot ask for more pages.
NEWEST_RUN_PROTOCOL = "paged-v1"
NEED_MORE_PAGES = 4
MAX_RUN_PAGES = 10


def newest_run_main(argv: list[str]) -> int:
    """Exit 0: this run may post. 3: a newer run owns the status. 2: unconfirmed. 4: more run-list pages are needed."""
    parser = argparse.ArgumentParser(prog="framework_trusted_verify.py newest-run")
    parser.add_argument("--runs-file", type=Path, action="append", required=True,
                        help="a page of the Actions API run-list JSON for the head (repeat for each page, in order)")
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    try:
        runs: list = []
        total = None
        for page in args.runs_file:
            document = json.loads(page.read_text(encoding="utf-8"), object_pairs_hook=reject_duplicate_keys)
            rows = document.get("workflow_runs") if isinstance(document, dict) else None
            count = document.get("total_count") if isinstance(document, dict) else None
            if type(count) is not int or count < 0 or not isinstance(rows, list) or (total is not None and count != total):
                raise InputError("the run list page is malformed or its total_count changed between pages")
            total = count
            runs.extend(rows)
        # A page set that reports more runs than it holds may be missing the newest row.
        ids = [run.get("id") for run in runs if isinstance(run, dict)]
        if len(set(map(repr, ids))) != len(runs):
            # Overlapping pages or a repeated row could satisfy the count while a distinct run is missing.
            raise InputError("the run list repeats a run or holds a malformed row")
        if len(runs) > total:
            raise InputError("the run list holds more runs than its total_count")
        if len(runs) < total:
            if len(args.runs_file) >= MAX_RUN_PAGES or not rows:
                raise InputError("the run list is incomplete: total_count does not match the runs returned")
            return NEED_MORE_PAGES
        may_post, owner = newest_run_decision(runs, args.run_id, total)
    except (InputError, ValueError, OSError) as exc:
        print(f"framework-trusted-verify: cannot tell whether run {args.run_id} is the newest, posting nothing: {exc}",
              file=sys.stderr)
        return 2
    if may_post:
        return 0
    print(f"framework-trusted-verify: run {owner} is newer than run {args.run_id} for this head and owns the "
          f"status; run {args.run_id} posts nothing")
    return 3


def main(argv: list[str] | None = None) -> int:
    if (argv if argv is not None else sys.argv[1:])[:1] == ["newest-run"]:
        return newest_run_main((argv if argv is not None else sys.argv[1:])[1:])
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, required=True, help="the trusted checkout holding the PR's objects")
    parser.add_argument("--head", required=True, help="the pull request's head commit (40 hex)")
    parser.add_argument("--base", required=True, help="the base commit (40 hex)")
    parser.add_argument("--dest-parent", type=Path, required=True,
                        help="where to create the fresh 0700 directory the change is materialized into")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    for name, value in (("--head", args.head), ("--base", args.base)):
        if len(value) != 40 or any(c not in "0123456789abcdef" for c in value):
            print(f"framework-trusted-verify: {name} must be a 40-hex commit", file=sys.stderr)
            return 2
    try:
        dest = materialize(args.repo, args.head, args.dest_parent)
        result = judge(dest, args.base)
    except (InputError, ValueError, OSError) as exc:
        print(f"framework-trusted-verify: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(result, indent=2, sort_keys=True)
    print(text)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    for error in result["errors"]:
        print(f"framework-trusted-verify: {error}", file=sys.stderr)
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
