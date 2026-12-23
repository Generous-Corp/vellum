#!/usr/bin/env python3
"""Bind and stage the optional Linux ARM64 SDK release artifact."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
from zipfile import BadZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sdk_release_matrix as sdk
from sdk_native_binaries import ArtifactError, check_elf_image
from select_sdk_release_platforms import LINUX_ARTIFACT, LINUX_JOB, attempt_jobs, linux_labels, linux_producer, matrix

PLATFORM = "linux-arm64"
EVIDENCE = {"hardware_readback": "omitted"}
INSTALLED_RENDERING = {**EVIDENCE, "requested_vulkan_driver": "lavapipe"}
DECISION_ARTIFACT = "vellum-linux-arm64-release-decision"
MISSING_DECISION = 4


def renderer_binding():
    root = Path(os.environ["RUNNER_TEMP"])
    source = os.environ["GITHUB_SHA"]
    run_id, attempt = (int(os.environ[key]) for key in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"))
    job = linux_producer(attempt_jobs(os.environ["GITHUB_REPOSITORY"], run_id, attempt),
                         source, run_id, attempt, linux_labels(), completed=False)
    with Path(os.environ["VELLUM_SKIA_ARCHIVE"]).open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    lock = Path("gpu-runtime/renderer-lock.json")
    if digest != sdk.read_json(lock)["platforms"][PLATFORM]["sha256"]:
        raise ValueError("Linux ARM64 renderer archive does not match its lock row")
    output = root / "sdk-linux-arm64"
    value = {
        "schema": "vellum.renderer-leg-binding.v1",
        "platform": PLATFORM,
        "source_job": LINUX_JOB,
        "source_run_id": run_id,
        "source_run_attempt": attempt,
        "source_job_id": job["id"],
        "source_commit": source,
        "renderer_archive_sha256": digest,
        "renderer_lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
    }
    (output / "renderer-binding.json").write_text(json.dumps(value) + "\n")
    (output / "linux-arm64-rendering.json").write_text(json.dumps(EVIDENCE) + "\n")


def check_architecture(archive):
    count = 0
    with tarfile.open(archive, "r:gz") as package:
        for member in package:
            if not member.isfile():
                continue
            with package.extractfile(member) as file:
                if file.read(4) != b"\x7fELF":
                    continue
                file.seek(0)
                check_elf_image(file.read(), Path(member.name), PLATFORM)
            count += 1
    if not count:
        raise ValueError("Linux ARM64 SDK has no ELF images")


def stage(root, lock):
    repository = os.environ["GITHUB_REPOSITORY"]
    run_id, attempt = (int(os.environ[key]) for key in ("SOURCE_RUN_ID", "SOURCE_RUN_ATTEMPT"))
    source, version = (os.environ[key] for key in ("SOURCE_COMMIT", "RELEASE_VERSION"))
    jobs = attempt_jobs(repository, run_id, attempt)
    linux_producer(jobs, source, run_id, attempt, linux_labels())

    with tempfile.TemporaryDirectory(dir=root) as directory:
        scratch = Path(directory)
        sdk.download_validation(scratch, [PLATFORM], repository, os.environ["GITHUB_RUN_ID"])
        validation_attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
        sdk.select_validation(scratch, [PLATFORM], validation_attempt)
        trusted = sdk.trusted_leg(scratch, PLATFORM)
        if sdk.read_json(trusted / "linux-arm64-installed-rendering.json") != INSTALLED_RENDERING:
            raise ValueError("Linux ARM64 validation has no receipt for the lavapipe request")
        if sdk.read_json(trusted / "trusted-release-source.json") != sdk.read_json(
                sdk.trusted_leg(root, "darwin-arm64") / "trusted-release-source.json"):
            raise ValueError("Linux ARM64 validation source differs from the signed tag")
        if sdk.read_json(trusted / "validation-release-trust.json") != sdk.read_json(root / "release-trust.json"):
            raise ValueError("Linux ARM64 validation trust differs from the signed tag")
        sdk.download_source(scratch, repository, run_id, LINUX_ARTIFACT, PLATFORM, validated=True)
        gpu = scratch / "gpu" / PLATFORM
        if sdk.read_json(gpu / "linux-arm64-rendering.json") != EVIDENCE:
            raise ValueError("Linux ARM64 rendering evidence differs")
        jobs_path = scratch / "jobs.json"
        jobs_path.write_text(json.dumps(jobs))
        sdk.verify_renderer_binding(gpu, PLATFORM, source, lock, jobs_path, lock, "false")
        for name in sdk.INSTALLERS:
            shutil.copyfile(root / "trusted" / name, scratch / "trusted" / name)
        (scratch / "release-source-pin").symlink_to(root / "release-source-pin", target_is_directory=True)
        check_architecture(gpu / sdk.archives(version, PLATFORM)[0])
        sdk.verify_sdk(scratch, version, PLATFORM, source)
        gpu.rename(root / "gpu" / PLATFORM)
        trusted.rename(sdk.trusted_leg(root, PLATFORM))


def decision_coordinates(root):
    return {
        "schema": "vellum.linux-arm64-release-decision.v1",
        "source": sdk.read_json(sdk.trusted_leg(root, "darwin-arm64") / "trusted-release-source.json"),
        "finalizer_run_id": os.environ["GITHUB_RUN_ID"],
        "source_run_attempt": os.environ["SOURCE_RUN_ATTEMPT"],
    }


def record(root, selected, status):
    decision = root / DECISION_ARTIFACT
    decision.mkdir()
    if selected:
        (root / "gpu" / PLATFORM).rename(decision / "gpu")
        sdk.trusted_leg(root, PLATFORM).rename(decision / "trusted")
    value = {**decision_coordinates(root), "selected": selected, "status": status}
    (decision / "decision.json").write_text(json.dumps(value) + "\n")


def restore(root):
    with tempfile.TemporaryDirectory(dir=root) as directory:
        scratch = Path(directory)
        if not sdk.download_source(scratch, os.environ["GITHUB_REPOSITORY"],
                                   int(os.environ["GITHUB_RUN_ID"]), DECISION_ARTIFACT, PLATFORM,
                                   validated=False, missing_ok=True):
            return False
        (scratch / "gpu").rename(root / DECISION_ARTIFACT)
    return True


def apply_decision(root):
    decision = root / DECISION_ARTIFACT
    value = sdk.read_json(decision / "decision.json")
    selected, status = value.pop("selected"), value.pop("status")
    if (value != decision_coordinates(root) or type(selected) is not bool
            or not isinstance(status, str) or not status or len(status.splitlines()) != 1):
        raise ValueError("Linux ARM64 publication decision differs from this release run")
    if selected:
        trusted = decision / "trusted"
        if sdk.read_json(trusted / "validation-release-trust.json") != sdk.read_json(root / "release-trust.json"):
            raise ValueError("Retained Linux ARM64 validation trust differs from the signed tag")
        (decision / "gpu").rename(root / "gpu" / PLATFORM)
        trusted.rename(sdk.trusted_leg(root, PLATFORM))
        entries = sdk.legs(os.environ["RELEASE_MATRIX"])
        print(matrix([*entries, (PLATFORM, LINUX_ARTIFACT)]))
    (root / "linux-arm64-release-status.txt").write_text(status + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("bind")
    commands.add_parser("check-archive").add_argument("archive", type=Path)
    commands.add_parser("stage").add_argument("--lock", type=Path, required=True)
    record_args = commands.add_parser("record")
    record_args.add_argument("--selected", choices=("true", "false"), required=True)
    record_args.add_argument("--status", required=True)
    commands.add_parser("restore")
    commands.add_parser("apply")
    args = parser.parse_args()
    try:
        if args.command == "bind":
            renderer_binding()
        elif args.command == "check-archive":
            check_architecture(args.archive)
        else:
            root = Path(os.environ["RUNNER_TEMP"])
            if args.command == "stage":
                stage(root, args.lock)
            elif args.command == "record":
                record(root, args.selected == "true", args.status)
            elif args.command == "restore":
                if not restore(root):
                    sys.exit(MISSING_DECISION)
            else:
                apply_decision(root)
    except (ArtifactError, KeyError, OSError, ValueError, TypeError, tarfile.TarError, BadZipFile,
            subprocess.SubprocessError) as error:
        print(f"Linux ARM64 release: {error}", file=sys.stderr)
        sys.exit(1)
