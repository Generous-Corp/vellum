#!/usr/bin/env python3
"""Hold a release's gpu-runtime archive to its source before the finalizer publishes it.

The GPU proof (gpu-macos.yml) builds vellum-gpu-runtime-<version>-darwin-arm64.tar.gz
twice, checks the two builds match, verifies the archive and runs the audio-only
consumer, and uploads all of it with its SDK evidence. That run executed the
tagged commit's code. The finalizer therefore re-decides with the trusted main
checkout's verifiers, as it does for the SDK archive.

`validate` (validate-sdk-artifacts, macOS) checks, at the exact release source:
  * the source checkout's HEAD is the release source commit;
  * the archive is a regular file, and the source run's checksum line and
    verification record name it and agree with its bytes, version and commit;
  * the renderer archive the source's gpu-runtime/renderer-lock.json pins is
    fetched from the pinned builder and matches the locked digest;
  * main's verify_gpu_runtime_artifact holds the archive to the source (the
    file set, every byte, the package files regenerated with the CMake the
    source pins, so the comparison does not depend on this host's CMake) and
    builds and runs the audio-only consumer against it, with a GPU adapter
    required: the installed journey;
  * main's device API closure check passes on the source's headers.
It writes gpu-runtime-verification.json, the record the release publishes.

`finalize` (finalize-sdk-release) checks the downloaded archive's digest
against that record and the source run's checksum line, and writes the
vellum-gpu-runtime.sha256 the release publishes from the bytes it publishes.

Exit 0 when every check passes, 1 with the first failure otherwise.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sdk_release_matrix import COMPANION_TARGETS, publication_companions

SCHEMA = "vellum.gpu-runtime-release-verification.v1"
TARGET = "darwin-arm64"
CHECKSUM_NAME = "vellum-gpu-runtime.sha256"
SOURCE_RECORD = "gpu-runtime-verification.json"
LOCK = Path("gpu-runtime/renderer-lock.json")
HEADERS = Path("gpu-runtime/include")
BUILDER = "https://github.com/danielraffel/skia-builder"
SHA = re.compile(r"^[0-9a-f]{64}$")
COMMIT = re.compile(r"^([0-9a-f]{64}|[0-9a-f]{40})$")
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
ADAPTER_SUCCESS = re.compile(r"gpu-runtime artifact consumer: ok \(Dawn [^\s,()]+, compute up\)")
WINDOWS_SUCCESS = re.compile(r"gpu-runtime artifact consumer: ok \(Dawn [^\s,()]+, compute up, D3D12 cpu, magnitude 5\)")
HERE = Path(__file__).resolve().parent


class ReleaseError(RuntimeError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ReleaseError(message)


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    record = dict(pairs)
    require(len(record) == len(pairs), "duplicate JSON key in the validated gpu-runtime record")
    return record


def check_proof(record: dict, *, finalized: bool = False) -> None:
    fields = set("archive sha256 version target source_commit renderer_lock_sha256 files_verified package_files_cmake checked_against_source consumer".split())
    if finalized:
        fields.update(("schema", "ok", "gpu_adapter_required", "device_api_closure"))
    require(isinstance(record, dict) and set(record) == fields, "gpu-runtime verification fields differ")
    require(record.get("checked_against_source") is True,
            "gpu-runtime verification checked_against_source differs")
    success = WINDOWS_SUCCESS if record.get("target") in ("windows-x64", "windows-arm64") else ADAPTER_SUCCESS
    require(isinstance(record.get("consumer"), str) and bool(success.fullmatch(record["consumer"])),
            "gpu-runtime verification lacks a successful consumer run with an adapter")
    require(type(record.get("files_verified")) is int and record["files_verified"] > 0
            and isinstance(record.get("renderer_lock_sha256"), str)
            and bool(SHA.fullmatch(record["renderer_lock_sha256"])), "gpu-runtime verification has invalid proof fields")
    require(isinstance(record.get("package_files_cmake"), str) and bool(VERSION.fullmatch(record["package_files_cmake"])),
            "gpu-runtime verification names no pinned CMake for the package files")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def archive_name(version: str, platform: str = TARGET) -> str:
    require(bool(VERSION.fullmatch(version)), f"version {version!r} is not <major>.<minor>.<patch>")
    require(bool(re.fullmatch(r"[a-z0-9]+-[a-z0-9_]+", platform)), "invalid gpu-runtime platform")
    return f"vellum-gpu-runtime-{version}-{platform}.tar.gz"


def checksum_line(path: Path, name: str) -> str:
    """The single digest a `shasum -a 256` file gives `name`."""
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    require(len(lines) == 1, f"{path.name} must hold exactly one line, not {len(lines)}")
    fields = lines[0].split()
    require(len(fields) == 2 and fields[1].removeprefix("*") == name,
            f"{path.name} does not name {name}")
    require(bool(SHA.fullmatch(fields[0])), f"{path.name} does not hold a sha256")
    return fields[0]


def renderer_asset(lock_path: Path, platform: str = TARGET) -> tuple[str, str, str]:
    """Return the requested renderer's locked URL, asset name and digest."""
    lock = json.loads(lock_path.read_text(encoding="utf-8"), object_pairs_hook=reject_duplicate_keys)
    key = COMPANION_TARGETS[platform][1] if platform in COMPANION_TARGETS else platform
    row = lock["platforms"].get(key)
    require(isinstance(row, dict), f"renderer lock has no row for {platform}")
    repository, milestone = lock["builder"]["repository"], lock["milestone"]
    release = row.get("release", milestone)
    asset, sha256 = row["asset"], row["sha256"]
    require(repository == BUILDER and bool(re.fullmatch(r"chrome/m[0-9]+", milestone))
            and isinstance(release, str)
            and bool(re.fullmatch(re.escape(milestone) + r"(-attested\.[0-9]+)?", release))
            and bool(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", asset)) and bool(SHA.fullmatch(sha256)),
            "renderer lock names an unexpected skia-builder asset")
    return "/".join((repository, "releases/download", release, asset)), asset, sha256


def fetch_renderer(lock_path: Path, directory: Path, opener: Callable[[str], Any] = urllib.request.urlopen,
                   *, platform: str = TARGET) -> Path:
    url, asset, sha256 = renderer_asset(lock_path, platform)
    target = directory / asset
    with opener(url) as response, target.open("wb") as handle:
        for block in iter(lambda: response.read(1 << 20), b""):
            handle.write(block)
    require(sha256_file(target) == sha256, f"the renderer archive {asset} does not match the locked digest")
    return target


def load_sibling(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def trusted_verify(archive: Path, source_root: Path, renderer: Path) -> dict[str, Any]:
    """Main's verifier, held to the source, with the consumer and a GPU adapter."""
    verifier = load_sibling("verify_gpu_runtime_artifact", HERE / "verify_gpu_runtime_artifact.py")
    _, target = verifier.archive_identity(archive)
    generated = verifier.regenerate_package_files(source_root, renderer, target)
    result = verifier.verify(archive, source_root, generated)
    result["consumer"] = verifier.run_consumer(archive, str(result["version"]), target, source_root, True)
    return result


def trusted_closure(include: Path) -> list[str]:
    checker = load_sibling("check_device_api_closure", HERE.parent / "gpu-runtime/tools/check_device_api_closure.py")
    return checker.check(include)


def source_head(source_root: Path) -> str:
    return subprocess.run(["git", "-C", str(source_root), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()


def qualified_platform(version: str, platform: str) -> bool:
    return platform in COMPANION_TARGETS and (
        platform.startswith("darwin-") or "vellum-gpu-runtime" in publication_companions(version, platform))


def validate(gpu_dir: Path, source_root: Path, version: str, source_commit: str, *,
             platform: str = TARGET, verify_fn=trusted_verify, closure_fn=trusted_closure, fetch_fn=fetch_renderer,
             head_fn=source_head) -> dict[str, Any]:
    require(qualified_platform(version, platform), f"gpu-runtime release validation is unqualified for {platform}")
    require(bool(COMMIT.fullmatch(source_commit)), "the release source commit is not a full sha")
    require(head_fn(source_root) == source_commit, "the source checkout is not at the release source commit")
    name = archive_name(version, platform)
    archive = gpu_dir / name
    require(archive.is_file() and not archive.is_symlink(), f"the source run did not upload {name}")
    digest = sha256_file(archive)
    require(checksum_line(gpu_dir / CHECKSUM_NAME, name) == digest,
            f"the source run's {CHECKSUM_NAME} does not match {name}")
    source_record = json.loads((gpu_dir / SOURCE_RECORD).read_text(encoding="utf-8"), object_pairs_hook=reject_duplicate_keys)
    check_proof(source_record)
    for key, expected in (("archive", name), ("sha256", digest), ("version", version), ("target", platform),
                          ("source_commit", source_commit), ("checked_against_source", True)):
        require(type(source_record.get(key)) is type(expected) and source_record[key] == expected,
                f"the source run's {SOURCE_RECORD} {key} differs")
    with tempfile.TemporaryDirectory(prefix="vellum-gpu-runtime-renderer-") as temporary:
        renderer = fetch_fn(source_root / LOCK, Path(temporary), platform=platform)
        trusted = verify_fn(archive, source_root, renderer)
    check_proof(trusted)
    for key, expected in (("archive", name), ("sha256", digest), ("version", version), ("target", platform),
                          ("source_commit", source_commit), ("checked_against_source", True)):
        require(type(trusted.get(key)) is type(expected) and trusted[key] == expected,
                f"the trusted gpu-runtime verification {key} differs")
    problems = closure_fn(source_root / HEADERS)
    require(not problems, f"the device API closure fails at the release source: {problems[0] if problems else ''}")
    return {
        "schema": SCHEMA,
        "ok": True,
        "archive": name,
        "sha256": digest,
        "version": version,
        "target": platform,
        "source_commit": source_commit,
        "renderer_lock_sha256": trusted.get("renderer_lock_sha256"),
        "files_verified": trusted.get("files_verified"),
        "package_files_cmake": trusted["package_files_cmake"],
        "checked_against_source": True,
        "consumer": trusted["consumer"],
        "gpu_adapter_required": True,
        "device_api_closure": "ok",
    }


def bind_source_pins(record: dict, source_pins: Path) -> None:
    """Hold the record's renderer-lock digest and package CMake to the release source's pins.

    `source_pins` holds the renderer lock and the CMake lock as committed at the
    release source commit, under their repository paths."""
    lock = source_pins / LOCK
    require(lock.is_file() and not lock.is_symlink(), f"the release source's {LOCK} is missing")
    require(record["renderer_lock_sha256"] == sha256_file(lock),
            f"the validated gpu-runtime record renderer_lock_sha256 differs from the release source's {LOCK}")
    pinned = load_sibling("pinned_cmake", HERE / "pinned_cmake.py")
    try:
        target = record["target"]
        platform = pinned.PLATFORM if target.startswith("darwin-") else target
        version = pinned.read_lock(source_pins, platform=platform)["version"]
    except pinned.PinnedCMakeError as error:
        raise ReleaseError(f"the release source's CMake pin is unusable: {error}") from error
    require(record["package_files_cmake"] == version,
            f"the validated gpu-runtime record package_files_cmake differs from the release source's pinned CMake {version}")


def finalize(gpu_dir: Path, record_path: Path, version: str, source_commit: str, output: Path,
             *, source_pins: Path, platform: str = TARGET) -> str:
    """Bind the archive the finalizer publishes to the validated record, and write
    the published checksum from those bytes."""
    require(qualified_platform(version, platform), f"gpu-runtime release finalization is unqualified for {platform}")
    record = json.loads(record_path.read_text(encoding="utf-8"), object_pairs_hook=reject_duplicate_keys)
    check_proof(record, finalized=True)
    name = archive_name(version, platform)
    for key in ("ok", "checked_against_source", "gpu_adapter_required"):
        require(record.get(key) is True, f"the validated gpu-runtime record {key} differs")
    for key, expected in (("schema", SCHEMA), ("archive", name), ("version", version),
                          ("target", platform), ("source_commit", source_commit), ("device_api_closure", "ok")):
        require(record.get(key) == expected, f"the validated gpu-runtime record {key} differs")
    bind_source_pins(record, source_pins)
    archive = gpu_dir / name
    require(archive.is_file() and not archive.is_symlink(), f"the release-shaped artifact has no {name}")
    digest = sha256_file(archive)
    require(digest == record.get("sha256"), f"{name} is not the archive the validation job verified")
    require(checksum_line(gpu_dir / CHECKSUM_NAME, name) == digest,
            f"the source run's {CHECKSUM_NAME} does not match {name}")
    output.write_text(f"{digest}  {name}\n", encoding="utf-8")
    return digest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("validate")
    one.add_argument("--gpu-dir", type=Path, required=True)
    one.add_argument("--source-root", type=Path, required=True)
    one.add_argument("--version", required=True)
    one.add_argument("--platform", default=TARGET)
    one.add_argument("--source-commit", required=True)
    one.add_argument("--output", type=Path, required=True)
    two = sub.add_parser("finalize")
    two.add_argument("--gpu-dir", type=Path, required=True)
    two.add_argument("--record", type=Path, required=True)
    two.add_argument("--source-pins", type=Path, required=True,
                     help="directory holding the release source's renderer lock and CMake lock")
    two.add_argument("--version", required=True)
    two.add_argument("--platform", default=TARGET)
    two.add_argument("--source-commit", required=True)
    two.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            record = validate(args.gpu_dir, args.source_root.resolve(), args.version, args.source_commit,
                              platform=args.platform)
            text = json.dumps(record, indent=2, sort_keys=True) + "\n"
            args.output.write_text(text, encoding="utf-8")
            print("verify-gpu-runtime-release: validation passed")
        else:
            digest = finalize(args.gpu_dir, args.record, args.version,
                              args.source_commit, args.output,
                              source_pins=args.source_pins, platform=args.platform)
            print(f"verify-gpu-runtime-release: {archive_name(args.version, args.platform)} {digest}")
    except (ReleaseError, OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(f"verify-gpu-runtime-release: {error}", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 - a verifier error of any kind refuses the release
        print(f"verify-gpu-runtime-release: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
