#!/usr/bin/env python3
"""Compute the input key of the gpu-labelled tests of the Locked macOS GPU proof.

    gpu_proof_input_key.py --source-commit SHA --workspace DIR --build-dir DIR \
        --archive SDK.tar.gz --archive RUNTIME.tar.gz --ctest-json GPU.json \
        [--repo-file PATH]... [--tree DIR]... [--environment K=V]... --output KEY.json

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

Everything else counts, including every renderer and dependency lock passed as
a repository file: the identity tag hashes them, so normalizing the tag would
otherwise drop them. Anything this script cannot read fails the run (exit 1),
and the caller then records no key. The workflow runs the base's copy of this
file, never the change's.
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
from pathlib import Path

SCHEMA = "vellum.gpu-proof-input-key.v1"
MH_MAGIC_64 = 0xFEEDFACF
LC_UUID = 0x1B
LC_CODE_SIGNATURE = 0x1D
IDENTITY_MEMBER = re.compile(r"libvellum-skia-dawn-provider-([0-9a-f]{12})\.dylib")
IDENTITY_PLACEHOLDER = b"T" * 12


def normalize_macho(data: bytes) -> bytes:
    """Zero the UUID and code signature of a thin 64-bit little-endian
    Mach-O. Anything else, a fat binary included, is returned unchanged."""
    if len(data) < 32 or struct.unpack_from("<I", data, 0)[0] != MH_MAGIC_64:
        return data
    out = bytearray(data)
    ncmds, sizeofcmds = struct.unpack_from("<II", out, 16)
    offset, end = 32, 32 + sizeofcmds
    for _ in range(ncmds):
        if offset + 8 > min(end, len(out)):
            raise ValueError("truncated Mach-O load commands")
        cmd, size = struct.unpack_from("<II", out, offset)
        if size < 8 or offset + size > end:
            raise ValueError("malformed Mach-O load command")
        if cmd == LC_UUID:
            out[offset + 8:offset + 24] = bytes(16)
        elif cmd == LC_CODE_SIGNATURE:
            dataoff, datasize = struct.unpack_from("<II", out, offset + 8)
            if dataoff + datasize > len(out):
                raise ValueError("code signature outside the file")
            out[dataoff:dataoff + datasize] = bytes(datasize)
        offset += size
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
    entries: dict[str, str] = {}
    with tarfile.open(path) as tar:
        for member in tar:
            name = norm.text(member.name)
            if member.isfile():
                entries[name] = norm.content(member.name, tar.extractfile(member).read())
            elif member.issym() or member.islnk():
                entries[name] = "link:" + norm.text(member.linkname)
            elif not member.isdir():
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
        files = {}
        for argument in command:
            candidate = Path(argument)
            if candidate.is_absolute() and candidate.is_file():
                files[place(argument)] = norm.content(candidate.name, candidate.read_bytes())
        properties = {p["name"]: p.get("value") for p in test.get("properties", [])}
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


def main(argv: list[str] | None = None) -> int:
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
    if any("=" not in item for item in args.environment):
        parser.error("--environment takes KEY=VALUE")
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
