#!/usr/bin/env python3
"""Compute the input key of the gpu-labelled tests of the Locked macOS GPU proof.

    gpu_proof_input_key.py --source-commit SHA --workspace DIR --build-dir DIR \
        --archive SDK.tar.gz --archive RUNTIME.tar.gz --ctest-json GPU.json \
        [--repo-file PATH]... [--tree DIR]... [--environment K=V]... --output KEY.json
    gpu_proof_input_key.py tiers --candidates RUNS.jsonl --repository OWNER/NAME \
        --as-of TIME [--pr-head SHA] [--main-ref REF] [--incomplete]

The key names what the gpu-labelled tests consume: the installed SDK and
gpu-runtime archives, each gpu test's command, working directory and
properties, every file a command names, the listed repository files and tree
objects, and the runner environment. Two proofs with the same key ran the GPU
on the same bytes. Two builds of the same sources differ only in bytes that
name the build, so the key leaves those out:

* each thin 64-bit Mach-O's LC_UUID and its code signature blob, which hashes
  the pages around the UUID (the bytes are zeroed, never removed);
* the runtime identity tag (tools/mirror/VellumMirror.cmake), which hashes the
  source revision into dylib names, install names and ObjC class suffixes; it
  is replaced with a fixed string of the same length everywhere;
* the source commit, in any file;
* the per-file `sha256` values of an archive's metadata.json, since every
  file is hashed here on its own.

Archive members count with their type and permission bits, and a name that
appears twice after normalization fails the run. A test command's file
arguments count whether they are absolute, relative to the test's working
directory, or the value of an `--option=path` argument.

Everything else counts, including every renderer and dependency lock passed as
a repository file: the identity tag hashes them, so normalizing the tag would
otherwise drop them. Anything this script cannot read fails the run (exit 1),
and the caller then records no key. The workflow runs the base's copy of this
file, never the change's.

`tiers` sorts the earlier runs that uploaded the same key (one JSON object per
line, from the Actions runs API) into the tiers the shadow annotation reports.
Only `trusted` could ever be reused; see receipt_tiers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import subprocess
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "vellum.gpu-proof-input-key.v1"
MH_MAGIC_64 = 0xFEEDFACF
LC_UUID = 0x1B
LC_CODE_SIGNATURE = 0x1D
IDENTITY_MEMBER = re.compile(r"libvellum-skia-dawn-provider-([0-9a-f]{12})\.dylib")
IDENTITY_PLACEHOLDER = b"T" * 12
RECEIPT_MAX_AGE = timedelta(hours=24)
# How far a producer's timestamps may run ahead of this run's start before the
# receipt is refused: GitHub stamps both, so this only absorbs rounding.
RECEIPT_CLOCK_SKEW = timedelta(minutes=5)
TIERS = ("trusted", "unlanded", "same_pr", "other_pr")


def normalize_macho(data: bytes) -> bytes:
    """Zero the UUID and code signature of a thin 64-bit little-endian
    Mach-O. Anything else, a fat binary included, is returned unchanged.

    The load-command table must fit the file and be filled exactly by its
    commands, LC_UUID and LC_CODE_SIGNATURE must have their fixed sizes and
    appear at most once, and the signature must lie after the table and end
    at the end of the file, where the linker and codesign put it. Anything
    else raises ValueError, so no bytes outside those two fields are zeroed."""
    if len(data) < 32 or struct.unpack_from("<I", data, 0)[0] != MH_MAGIC_64:
        return data
    out = bytearray(data)
    ncmds, sizeofcmds = struct.unpack_from("<II", out, 16)
    offset, end = 32, 32 + sizeofcmds
    if end > len(out):
        raise ValueError("Mach-O load commands run past the end of the file")
    seen: set[int] = set()
    for _ in range(ncmds):
        if offset + 8 > end:
            raise ValueError("truncated Mach-O load commands")
        cmd, size = struct.unpack_from("<II", out, offset)
        if size < 8 or offset + size > end:
            raise ValueError("malformed Mach-O load command")
        if cmd in (LC_UUID, LC_CODE_SIGNATURE):
            if cmd in seen:
                raise ValueError(f"more than one Mach-O load command {cmd:#x}")
            seen.add(cmd)
        if cmd == LC_UUID:
            if size != 24:
                raise ValueError("LC_UUID has the wrong size")
            out[offset + 8:offset + 24] = bytes(16)
        elif cmd == LC_CODE_SIGNATURE:
            if size != 16:
                raise ValueError("LC_CODE_SIGNATURE has the wrong size")
            dataoff, datasize = struct.unpack_from("<II", out, offset + 8)
            if dataoff < end or dataoff + datasize != len(out):
                raise ValueError("code signature is not the end of the file after the load commands")
            out[dataoff:dataoff + datasize] = bytes(datasize)
        offset += size
    if offset != end:
        raise ValueError("Mach-O load commands do not fill their table")
    return bytes(out)


def strip_sha256(value):
    if isinstance(value, dict):
        return {k: strip_sha256(v) for k, v in value.items() if k != "sha256"}
    if isinstance(value, list):
        return [strip_sha256(v) for v in value]
    return value


class Normalizer:
    def __init__(self, commit: str, identity: str | None):
        self.replacements = [(commit.encode(), b"0" * len(commit))]
        if identity:
            self.replacements.append((identity.encode(), IDENTITY_PLACEHOLDER))

    def text(self, value: str) -> str:
        data = value.encode()
        for old, new in self.replacements:
            data = data.replace(old, new)
        return data.decode()

    def content(self, name: str, data: bytes) -> str:
        if name.rsplit("/", 1)[-1] == "metadata.json":
            data = json.dumps(strip_sha256(json.loads(data)), sort_keys=True).encode()
        data = normalize_macho(data)
        for old, new in self.replacements:
            data = data.replace(old, new)
        return hashlib.sha256(data).hexdigest()


def identity_of(archives: list[Path]) -> str | None:
    found = set()
    for archive in archives:
        with tarfile.open(archive) as tar:
            for member in tar:
                match = IDENTITY_MEMBER.search(member.name)
                if match:
                    found.add(match.group(1))
    if len(found) > 1:
        raise ValueError(f"more than one runtime identity: {sorted(found)}")
    return found.pop() if found else None


def archive_entries(path: Path, norm: Normalizer) -> dict[str, str]:
    """Each member by normalized name: its type, permission bits and content
    or link target. A name that occurs twice after normalization fails."""
    entries: dict[str, str] = {}
    with tarfile.open(path) as tar:
        for member in tar:
            name = norm.text(member.name)
            if name in entries:
                raise ValueError(f"{path.name}: {member.name} occurs more than once")
            mode = f"{member.mode & 0o7777:04o}"
            if member.isfile():
                entries[name] = f"file:{mode}:" + norm.content(member.name, tar.extractfile(member).read())
            elif member.issym():
                entries[name] = "symlink:" + norm.text(member.linkname)
            elif member.islnk():
                entries[name] = "hardlink:" + norm.text(member.linkname)
            elif member.isdir():
                entries[name] = f"dir:{mode}"
            else:
                raise ValueError(f"{path.name}: unexpected member type for {member.name}")
    return entries


def gpu_tests(ctest_json: Path, roots: dict[str, Path], norm: Normalizer) -> dict:
    """Each gpu test as its normalized command, directory, properties and the
    content of every file its command names."""
    def place(text: str) -> str:
        for label, root in roots.items():
            for form in dict.fromkeys((str(root), str(root.resolve()))):
                text = text.replace(form, "<" + label + ">")
        return norm.text(text)

    document = json.loads(ctest_json.read_text())
    tests = {}
    for test in document.get("tests", []):
        name = test["name"]
        command = test.get("command") or []
        properties = {p["name"]: p.get("value") for p in test.get("properties", [])}
        workdir = properties.get("WORKING_DIRECTORY")
        files = {}
        for argument in command:
            values = [argument]
            if argument.startswith("-") and "=" in argument:
                values.append(argument.split("=", 1)[1])
            for value in values:
                candidate = Path(value)
                if not candidate.is_absolute():
                    if not isinstance(workdir, str) or not value:
                        continue
                    candidate = Path(workdir) / value
                if candidate.is_file():
                    files[place(str(candidate))] = norm.content(candidate.name, candidate.read_bytes())
        tests[name] = {
            "command": [place(a) for a in command],
            "files": files,
            "properties": json.loads(place(json.dumps(properties, sort_keys=True))),
        }
    if not tests:
        raise ValueError("the ctest listing names no gpu test")
    return tests


def git_tree(workspace: Path, path: str) -> str:
    return subprocess.run(["git", "-C", str(workspace), "rev-parse", f"HEAD:{path}"],
                          check=True, capture_output=True, text=True).stdout.strip()


def compute(args: argparse.Namespace) -> dict:
    workspace = Path(args.workspace)
    archives = [Path(a) for a in args.archive]
    identity = identity_of(archives)
    norm = Normalizer(args.source_commit, identity)
    roots = {"build": Path(args.build_dir), "workspace": workspace}
    components = {
        "archives": {norm.text(a.name): archive_entries(a, norm) for a in archives},
        "gpu_tests": gpu_tests(Path(args.ctest_json), roots, norm),
        "repo_files": {p: hashlib.sha256((workspace / p).read_bytes()).hexdigest()
                       for p in args.repo_file},
        "trees": {p: git_tree(workspace, p) for p in args.tree},
        "environment": dict(item.split("=", 1) for item in args.environment),
    }
    canonical = json.dumps(components, sort_keys=True, separators=(",", ":")).encode()
    return {"schema": SCHEMA, "key": hashlib.sha256(canonical).hexdigest(),
            "identity_normalized": identity is not None, "components": components}


def _when(stamp: str) -> datetime:
    when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if when.tzinfo is None:
        raise ValueError(f"timestamp without a zone: {stamp}")
    return when


def receipt_tiers(candidates: list[dict], repository: str, pr_head: str, as_of: datetime,
                  is_landed, complete: bool = True) -> dict:
    """The earlier runs that uploaded this key, by tier.

    A run counts in any tier only if it is this repository's gpu-macos.yml,
    concluded success on its first attempt, from this repository's own head,
    started (its `run_started_at`, not its creation, so queue time does not use
    up its window) at most 24 h before `as_of` (this run's start) and no more
    than the clock skew after it, and had finished by `as_of`, so a receipt that only
    appeared while this run was proving is never counted. Of those, a
    merge-queue or main run is `trusted` when `is_landed` says main, as it stood
    at `as_of`, contains its commit and `unlanded` otherwise (an ejected group); a pull-request run
    is `same_pr` when it proved this queue entry's own head and `other_pr`
    otherwise. When the search was incomplete every tier is unknown."""
    if not complete:
        return {"complete": False, "tiers": {t: {"would_reuse": None, "run": ""} for t in TIERS}}
    found = dict.fromkeys(TIERS, "")
    for r in candidates:
        age = as_of - _when(r["run_started_at"])
        finished = _when(r["updated_at"])
        if not (-RECEIPT_CLOCK_SKEW <= age <= RECEIPT_MAX_AGE) or finished > as_of:
            continue
        if not (r["path"] == ".github/workflows/gpu-macos.yml" and r["conclusion"] == "success"
                and r["run_attempt"] == 1 and r["repo"] == repository and r["head_repo"] == repository):
            continue
        queue = r["event"] == "merge_group" and str(r["head_branch"]).startswith("gh-readonly-queue/main/")
        main = r["event"] == "push" and r["head_branch"] == "main"
        if queue or main:
            tier = "trusted" if is_landed(r["head_sha"]) else "unlanded"
        elif r["event"] == "pull_request":
            tier = "same_pr" if pr_head and r["head_sha"] == pr_head else "other_pr"
        else:
            continue
        found[tier] = found[tier] or str(r["id"])
    return {"complete": True, "tiers": {t: {"would_reuse": bool(v), "run": v} for t, v in found.items()}}


def tiers_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="gpu_proof_input_key.py tiers")
    parser.add_argument("--candidates", required=True, help="one Actions run object per line")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--as-of", required=True, help="this run's start, from the Actions API")
    parser.add_argument("--pr-head", default="")
    parser.add_argument("--main-ref", default="refs/remotes/origin/main")
    parser.add_argument("--git-dir", default=".")
    parser.add_argument("--incomplete", action="store_true", help="the search for candidates did not finish")
    args = parser.parse_args(argv)
    if args.pr_head and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", args.pr_head):
        parser.error("--pr-head must be a full commit id")

    def main_at_start(as_of: datetime) -> str:
        """The newest first-parent commit of main committed at or before this
        run's start. The clone is made after the proof, so the live tip would
        count a producer that landed while this run was proving as landed at
        startup. Empty when none is found: the search is then incomplete."""
        done = subprocess.run(
            ["git", "-C", args.git_dir, "rev-list", "-n", "1", "--first-parent",
             f"--before={as_of.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}", args.main_ref],
            capture_output=True, text=True)
        revision = done.stdout.strip()
        ok = done.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision)
        return revision if ok else ""

    def is_landed(sha: str, start_main: str) -> bool:
        # A commit the clone lacks (exit 128) is not landed: fail closed.
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            return False
        return subprocess.run(["git", "-C", args.git_dir, "merge-base", "--is-ancestor", sha, start_main],
                              capture_output=True).returncode == 0

    try:
        as_of = _when(args.as_of)
        start_main = main_at_start(as_of)
        incomplete = args.incomplete or not start_main
        candidates = [json.loads(line) for line in Path(args.candidates).read_text().splitlines() if line.strip()]
        result = receipt_tiers(candidates, args.repository, args.pr_head, as_of,
                               lambda sha: is_landed(sha, start_main), complete=not incomplete)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"gpu_proof_input_key tiers: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["tiers"]:
        return tiers_main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--build-dir", required=True)
    parser.add_argument("--archive", action="append", required=True)
    parser.add_argument("--ctest-json", required=True)
    parser.add_argument("--repo-file", action="append", default=[])
    parser.add_argument("--tree", action="append", default=[])
    parser.add_argument("--environment", action="append", default=[])
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", args.source_commit):
        parser.error("--source-commit must be a full commit id")
    if any("=" not in item or not item.split("=", 1)[1].strip() for item in args.environment):
        parser.error("--environment takes KEY=VALUE with a non-empty value")
    try:
        result = compute(args)
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError,
            subprocess.CalledProcessError) as error:
        print(f"gpu_proof_input_key: {error}", file=sys.stderr)
        return 1
    Path(args.output).write_text(json.dumps(result, sort_keys=True, indent=1) + "\n")
    print(result["key"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
