#!/usr/bin/env python3
"""Fetch and verify the Pulp pulp-view-audio archive the landed mirror needs.

A package with a view unit proves its view-audio debts inert against the
symbols Pulp's pulp-view-audio archive defines (verify_mirror_inertness.py
--view-audio-archive). That archive must come from the same Pulp commit as the
closures the mirror is built from, built by Pulp's own hosted workflow, never
from a local build. provenance/mirror/pulp-view-audio-archive.json pins it:

Pulp publishes one release per platform, because a symbol floor only fits the
object format and C++ library it was read from. Each platform has its own
descriptor and its own release tag; the name above is darwin-arm64's, the
default, and another platform's ends in -<platform>.json. The rules are the
same for all of them:

  * source_sha must equal the pulp_sha of the closures the platform is built
    from, and the descriptor must name the file that records them. For
    darwin-arm64 that is the newest export receipt (export_receipt). For every
    other platform it is the platform's own record under
    provenance/framework/platforms (platform_record); a platform the index
    lists no record for is refused, and the receipt never stands in for it;
  * the six release assets of Pulp's immutable artifact/pulp-view-audio/<sha>
    release (archive, manifest, symbol floor, floor-gate output, SHA256SUMS,
    Sigstore bundle) are each pinned by sha256, and the output directory holds
    exactly those six; SHA256SUMS lists the first four and holds;
  * the floor and the gate output match the manifest, the floor is not empty,
    and the manifest records an identical rebuild of the pinned archive's own
    digest. Everywhere but Windows the second build runs in a separate build
    directory. Windows is the one exception (same-path rebuild, a weaker proof:
    it shows nothing about another directory), and its descriptor must say so
    in "rebuild". Measured on both architectures at Pulp
    45305599a2b5ec02f2199255007e83c9423289ca, not at the pinned commit: two
    directories differ in each object's S_OBJNAME record in .debug$S, which
    holds the object's absolute path, in the checksums and offsets that follow
    from it, and in each object header's TimeDateStamp (probably a -Brepro
    content hash, not proven); code, data, relocations and symbols are
    identical.
    https://github.com/Generous-Corp/vellum/issues/1573 tracks removing the
    exception;
  * the manifest must name the same platform, commit, archive digest, size and
    run (only a darwin-arm64 manifest may name no platform; Pulp's first
    releases predate the field),
    and record a passing symbol-floor gate;
  * `gh attestation verify`, run without a token from the bundle, must accept
    all five attested files (everything but the bundle) as
    built by Pulp's view-audio-archive workflow on main, run at source_sha
    itself (the workflow builds only its own commit), on a GitHub-hosted
    runner.

    fetch_view_audio_archive.py --root . --repository Generous-Corp/pulp \
        --output-dir DIR [--platform linux-arm64] [--json]
    fetch_view_audio_archive.py --root . --repository Generous-Corp/pulp --check

`--check` validates the descriptor against that file without the network.
Any unpinned, missing or mismatched input fails closed.

Exit codes: 0 = verified, 1 = mismatch, 2 = descriptor unusable or unpinned.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import importlib.util
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable


def _load_sibling(name: str):
    # Loaded by path so the import holds under `python3 -I` and when this file is
    # itself loaded by path (as its tests do), neither of which puts its
    # directory on sys.path.
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_retrying = _load_sibling("retrying_download")
download_with_retry = _retrying.download_with_retry
DownloadError = _retrying.DownloadError

DESCRIPTOR_PATH = "provenance/mirror/pulp-view-audio-archive.json"
INDEX_PATH = "provenance/mirror/receipts/index.json"
DESCRIPTOR_SCHEMA = "vellum.pulp-view-audio-archive.v1"
FETCH_SCHEMA = "vellum.pulp-view-audio-archive-fetch.v1"
MANIFEST_SCHEMA = "pulp.view-audio-archive.v1"
INDEX_SCHEMA = "vellum.mirror-receipt-index.v1"
RECEIPT_SCHEMA = "pulp.vellum.export-receipt.v2"
SIGNER_WORKFLOW_PATH = ".github/workflows/view-audio-archive.yml"
# Pulp's release tag prefix for each platform it builds the archive on.
LEGACY_PLATFORM = "darwin-arm64"
TAG_PREFIXES = {
    LEGACY_PLATFORM: "artifact/pulp-view-audio",
    "linux-arm64": "artifact/pulp-view-audio-linux-arm64",
    "linux-x64": "artifact/pulp-view-audio-linux-x64",
    "windows-arm64": "artifact/pulp-view-audio-windows-arm64",
    "windows-x64": "artifact/pulp-view-audio-windows-x64",
}
# The rebuild that proves a platform's archive repeats byte for byte (on
# Windows, only at the same path).
SEPARATE_DIR, SAME_PATH = "separate-build-dir", "same-path-rebuild"
REBUILD_KINDS = {platform: SAME_PATH if platform.startswith("windows-") else SEPARATE_DIR
                 for platform in TAG_PREFIXES}
SHA40 = re.compile(r"^([0-9a-f]{64}|[0-9a-f]{40})$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
EXPORT_RECEIPT_PATH = re.compile(r"provenance/mirror/receipts/[A-Za-z0-9._-]+\.json")
# Descriptor key -> the six release assets, in Pulp's verify-release contract.
ASSETS = ("archive", "manifest", "symbol_floor", "symbol_floor_gate", "checksums",
          "attestation_bundle")
# The five files the Sigstore bundle attests; SHA256SUMS lists the first four.
ATTESTED = ("archive", "manifest", "symbol_floor", "symbol_floor_gate", "checksums")
CHECKSUMMED = ("archive", "manifest", "symbol_floor", "symbol_floor_gate")


class Unusable(RuntimeError):
    pass


class Mismatch(RuntimeError):
    pass


def reject_duplicate_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    record = {}
    for key, value in pairs:
        if key in record:
            raise Unusable(f"duplicate JSON member {key!r}")
        record[key] = value
    return record


def load_json_document(path: Path) -> tuple[Any, bytes]:
    try:
        data = path.read_bytes()
        return json.loads(data.decode("utf-8"), object_pairs_hook=reject_duplicate_members), data
    except (OSError, ValueError, Unusable) as error:
        raise Unusable(f"cannot read {path}: {error}") from error


def load_json(path: Path) -> Any:
    return load_json_document(path)[0]


def newest_receipt_path(index: Any) -> str:
    receipts = index.get("receipts") if isinstance(index, dict) else None
    if not isinstance(receipts, list) or not receipts or index.get("schema") != INDEX_SCHEMA:
        raise Unusable(f"{INDEX_PATH} names no export receipt")
    relative = receipts[-1]
    if not isinstance(relative, str) or not EXPORT_RECEIPT_PATH.fullmatch(relative):
        raise Unusable(f"{INDEX_PATH} has an invalid export receipt path")
    return relative


def newest_receipt(root: Path) -> tuple[str, dict[str, Any]]:
    relative = newest_receipt_path(load_json(root / INDEX_PATH))
    receipt = load_json(root / relative)
    if not isinstance(receipt, dict) or receipt.get("schema") != RECEIPT_SCHEMA:
        raise Unusable(f"{relative} is not a {RECEIPT_SCHEMA} receipt")
    return relative, receipt


def platform_record(root: Path, platform: str) -> tuple[str, dict[str, Any]]:
    """The indexed closure record of a platform the export receipt does not describe."""
    # Loaded here so the darwin-arm64 path depends on nothing but the receipt.
    records = _load_sibling("platform_closures")
    try:
        listed = records.index(root)
    except records.RecordError as error:
        raise Unusable(str(error)) from error
    if platform not in listed:
        raise Unusable(f"{records.INDEX} lists no closure record for {platform}")
    relative = listed[platform]
    record = load_json(root / relative)
    if not isinstance(record, dict) or record.get("schema") != records.RECORD_SCHEMA:
        raise Unusable(f"{relative} is not a {records.RECORD_SCHEMA} record")
    if record.get("platform") != platform:
        raise Unusable(f"{relative} records platform {record.get('platform')!r}, not {platform!r}")
    return relative, record


def closure_source(root: Path, platform: str) -> tuple[str, str, dict[str, Any]]:
    """The descriptor key, path and contents of the file that pins the platform's Pulp commit."""
    if platform == LEGACY_PLATFORM:
        return ("export_receipt", *newest_receipt(root))
    return ("platform_record", *platform_record(root, platform))


def descriptor_path(platform: str) -> str:
    if platform == LEGACY_PLATFORM:
        return DESCRIPTOR_PATH
    return DESCRIPTOR_PATH.removesuffix(".json") + f"-{platform}.json"


def check_descriptor(root: Path, repository: str,
                     platform: str = LEGACY_PLATFORM) -> tuple[dict[str, Any], str]:
    """Return the checked descriptor and the SHA-256 of the bytes it came from."""
    path = descriptor_path(platform)
    if not (root / path).is_file():
        raise Unusable(f"{path} does not exist: Pulp's {platform} archive is not pinned yet")
    descriptor, data = load_json_document(root / path)
    if not isinstance(descriptor, dict) or descriptor.get("schema") != DESCRIPTOR_SCHEMA:
        raise Unusable(f"{path} is not a {DESCRIPTOR_SCHEMA} descriptor")
    key, relative, source = closure_source(root, platform)
    noun = key.rpartition("_")[2]
    problems = []
    if descriptor.get("platform", LEGACY_PLATFORM) != platform:
        problems.append(f"{path} pins platform {descriptor.get('platform', LEGACY_PLATFORM)!r}, not {platform!r}")
    if descriptor.get("pulp_repository") != repository:
        problems.append(f"descriptor repository {descriptor.get('pulp_repository')!r} != {repository!r}")
    if source.get("pulp_repository") != repository:
        problems.append(f"{noun} repository {source.get('pulp_repository')!r} != {repository!r}")
    if descriptor.get(key) != relative:
        problems.append(f"descriptor names {noun} {descriptor.get(key)!r}, not {relative!r}")
    source_sha = descriptor.get("source_sha")
    if not isinstance(source_sha, str) or not SHA40.fullmatch(source_sha):
        raise Unusable(f"descriptor source_sha {source_sha!r} is not a full commit")
    if source_sha != source.get("pulp_sha"):
        problems.append(f"descriptor source_sha {source_sha} != {noun} pulp_sha {source.get('pulp_sha')}")
    if descriptor.get("release_tag") != f"{TAG_PREFIXES[platform]}/{source_sha}":
        problems.append(f"release_tag {descriptor.get('release_tag')!r} is not this commit's {platform} archive release")
    if descriptor.get("rebuild", SEPARATE_DIR) != REBUILD_KINDS[platform]:
        problems.append(f"{path} declares a {descriptor.get('rebuild', SEPARATE_DIR)!r} proof; "
                        f"{platform} requires {REBUILD_KINDS[platform]!r}")
    if problems:
        raise Mismatch("; ".join(problems))
    unpinned = []
    run_id = descriptor.get("workflow_run_id")
    if type(run_id) is not int or run_id <= 0:
        unpinned.append("workflow_run_id")
    workflow_sha = descriptor.get("workflow_sha")
    if workflow_sha is None:
        unpinned.append("workflow_sha")
    elif not isinstance(workflow_sha, str) or not SHA40.fullmatch(workflow_sha):
        raise Unusable(f"workflow_sha {workflow_sha!r} is not a full commit")
    # Pulp's workflow builds the commit it runs on, so the run that signed the
    # archive ran at the archive's source commit.
    if workflow_sha is not None and workflow_sha != source_sha:
        raise Mismatch(f"workflow_sha {workflow_sha} != source_sha {source_sha}")
    for asset in ASSETS:
        entry = descriptor.get(asset)
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise Unusable(f"descriptor {asset} has no plain asset name")
        digest = entry.get("sha256")
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            unpinned.append(f"{asset}.sha256")
    size = descriptor["archive"].get("size")
    if type(size) is not int or size <= 0:
        unpinned.append("archive.size")
    if unpinned:
        raise Unusable(
            f"{path} is not pinned yet ({', '.join(unpinned)}); a package with a "
            "view unit needs Pulp's published archive for this commit")
    return descriptor, hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, destination: Path) -> None:
    # Release downloads can 5xx for a minute or two; ride that out rather than
    # failing the run before any check.
    try:
        download_with_retry(url, destination)
    except DownloadError as error:
        raise urllib.error.URLError(str(error)) from error


def check_checksums(paths: dict[str, Path]) -> None:
    """SHA256SUMS must list exactly the four checksummed assets, and hold."""
    sums: dict[str, str] = {}
    for line in paths["checksums"].read_text(encoding="utf-8").splitlines():
        digest, sep, name = line.partition("  ")
        if not sep or name in sums:
            raise Mismatch(f"SHA256SUMS line {line!r} is not '<sha256>  <name>' once per file")
        sums[name] = digest
    expected = {paths[key].name for key in CHECKSUMMED}
    if set(sums) != expected:
        raise Mismatch(f"SHA256SUMS lists {sorted(sums)}, not {sorted(expected)}")
    for key in CHECKSUMMED:
        if sums[paths[key].name] != sha256_file(paths[key]):
            raise Mismatch(f"SHA256SUMS does not hold for {paths[key].name}")


def check_floor(manifest: dict[str, Any], paths: dict[str, Path], platform: str) -> None:
    """The floor and the gate output are the ones the manifest records."""
    floor = manifest.get("symbol_floor") or {}
    if floor.get("sha256") != sha256_file(paths["symbol_floor"]):
        raise Mismatch("symbol floor sha256 differs from the manifest")
    lines = len(paths["symbol_floor"].read_text(encoding="utf-8").splitlines())
    if lines == 0 or type(floor.get("symbols")) is not int or floor["symbols"] != lines:
        raise Mismatch(f"symbol floor has {lines} symbols, manifest records {floor.get('symbols')!r}")
    gate = manifest.get("symbol_floor_gate") or {}
    if gate.get("sha256") != sha256_file(paths["symbol_floor_gate"]):
        raise Mismatch("symbol floor gate output sha256 differs from the manifest")
    rebuild = manifest.get("rebuild") or {}
    kind = REBUILD_KINDS[platform]
    if rebuild.get("kind") != kind or rebuild.get("identical") is not True:
        raise Mismatch(f"manifest records no identical {kind.removesuffix('-rebuild')} rebuild: {rebuild or None}")
    if rebuild.get("sha256") != (manifest.get("archive") or {}).get("sha256"):
        raise Mismatch(f"the rebuild's digest {rebuild.get('sha256')!r} is not the archive's")


def check_manifest(manifest: Any, descriptor: dict[str, Any], repository: str) -> None:
    if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
        raise Mismatch(f"manifest is not a {MANIFEST_SCHEMA} manifest")
    expected = {
        "source.repository": repository,
        "source.sha": descriptor["source_sha"],
        "target": "pulp-view-audio",
        "archive.name": descriptor["archive"]["name"],
        "archive.sha256": descriptor["archive"]["sha256"],
        "archive.size": descriptor["archive"]["size"],
        "workflow.run_id": str(descriptor["workflow_run_id"]),
        "workflow.workflow_sha": descriptor["workflow_sha"],
        "symbol_floor_gate.exit_code": 0,
    }
    problems = []
    platform = descriptor.get("platform", LEGACY_PLATFORM)
    if manifest.get("platform", LEGACY_PLATFORM) != platform:
        problems.append(f"manifest platform {manifest.get('platform', LEGACY_PLATFORM)!r} != {platform!r}")
    for dotted, want in expected.items():
        value: Any = manifest
        for key in dotted.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if type(value) is not type(want) or value != want:
            problems.append(f"manifest {dotted} {value!r} != {want!r}")
    if problems:
        raise Mismatch("; ".join(problems))


def attest(gh: str, path: Path, bundle: Path, descriptor: dict[str, Any], repository: str) -> None:
    # Token-free on purpose, as a consumer anywhere would run it: the bundle
    # alone must verify.
    env = {key: value for key, value in os.environ.items() if key not in ("GH_TOKEN", "GITHUB_TOKEN")}
    with tempfile.TemporaryDirectory() as config:
        env["GH_CONFIG_DIR"] = config
        proc = run_attest(gh, path, bundle, descriptor, repository, env)
    if proc.returncode != 0:
        raise Mismatch(f"attestation rejected {path.name}: {(proc.stderr or proc.stdout).strip()}")


def run_attest(gh: str, path: Path, bundle: Path, descriptor: dict[str, Any], repository: str,
               env: dict[str, str]) -> subprocess.CompletedProcess:
    command = [
        gh, "attestation", "verify", str(path),
        "--repo", repository,
        "--bundle", str(bundle),
        "--signer-workflow", f"{repository}/{SIGNER_WORKFLOW_PATH}",
        "--source-ref", "refs/heads/main",
        "--source-digest", descriptor["workflow_sha"],
        "--deny-self-hosted-runners",
    ]
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=False, env=env)


def fetch_receipt(descriptor: dict[str, Any], descriptor_sha256: str, output_dir: Path) -> dict[str, Any]:
    return {
        "schema": FETCH_SCHEMA,
        "source_sha": descriptor["source_sha"],
        "archive": str(output_dir / descriptor["archive"]["name"]),
        "archive_sha256": descriptor["archive"]["sha256"],
        "descriptor_sha256": descriptor_sha256,
        "manifest": str(output_dir / descriptor["manifest"]["name"]),
        "workflow_run_id": descriptor["workflow_run_id"],
    }


def fetch(root: Path, repository: str, output_dir: Path, gh: str,
          fetcher: Callable[[str, Path], None] = download,
          platform: str = LEGACY_PLATFORM) -> dict[str, Any]:
    descriptor, descriptor_sha256 = check_descriptor(root, repository, platform)
    output_dir.mkdir(parents=True, exist_ok=True)
    if any(output_dir.iterdir()):
        raise Unusable(f"{output_dir} is not empty; the fetch must hold exactly the six assets")
    base = f"https://github.com/{repository}/releases/download/{descriptor['release_tag']}"
    paths = {}
    for asset in ASSETS:
        entry = descriptor[asset]
        destination = output_dir / entry["name"]
        try:
            fetcher(f"{base}/{entry['name']}", destination)
        except OSError as error:
            raise Mismatch(f"cannot download {entry['name']}: {error}") from error
        actual = sha256_file(destination)
        if actual != entry["sha256"]:
            destination.unlink()
            raise Mismatch(f"{entry['name']} sha256 {actual} != pinned {entry['sha256']}")
        paths[asset] = destination
    present = sorted(path.name for path in output_dir.iterdir())
    if present != sorted(descriptor[asset]["name"] for asset in ASSETS):
        raise Mismatch(f"{output_dir} holds {present}, not exactly the six assets")
    if paths["archive"].stat().st_size != descriptor["archive"]["size"]:
        raise Mismatch("archive size differs from the pinned size")
    check_checksums(paths)
    manifest = load_json(paths["manifest"])
    check_manifest(manifest, descriptor, repository)
    check_floor(manifest, paths, platform)
    for asset in ATTESTED:
        attest(gh, paths[asset], paths["attestation_bundle"], descriptor, repository)
    return fetch_receipt(descriptor, descriptor_sha256, output_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--platform", choices=tuple(TAG_PREFIXES), default=LEGACY_PLATFORM,
                        help="the platform whose archive to verify (default: %(default)s)")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--check", action="store_true", help="validate the descriptor only, offline")
    parser.add_argument("--gh", default=shutil.which("gh") or "gh")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.check:
            descriptor, _ = check_descriptor(args.root.resolve(), args.repository, args.platform)
            result: dict[str, Any] = {"status": "pinned", "source_sha": descriptor["source_sha"]}
        else:
            if args.output_dir is None:
                parser.error("--output-dir is required unless --check is given")
            result = fetch(args.root.resolve(), args.repository, args.output_dir.resolve(), args.gh,
                           platform=args.platform)
    except Unusable as error:
        print(f"pulp-view-audio-archive: {error}", file=sys.stderr)
        return 2
    except Mismatch as error:
        print(f"pulp-view-audio-archive: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True) if args.json else
          f"pulp-view-audio-archive: verified {result.get('archive', result['source_sha'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
