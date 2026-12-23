#!/usr/bin/env python3
"""Exercise the optional SDK release leg and its workflow wiring."""

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import linux_arm64_release as linux
from linux_arm64_release import ArtifactError, EVIDENCE, INSTALLED_RENDERING, check_architecture
import sdk_release_matrix as sdk
from fetch_view_audio_archive import check_descriptor, fetch_receipt
from render_release_notes import render
from select_release import select_release
import select_sdk_release_platforms as select
from test_ci_runner_policy import load_workflow_strict

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
REQUIRED = ["darwin-arm64", "darwin-x64", "android-arm64-v8a", "android-x86_64",
            "ios-device-arm64", "ios-simulator-arm64"]
# Fields retained from the hosted Linux ARM64 job in run 51120122810, attempt 1.
LIVE_JOB = {
    "name": "Linux build (ARM64 mirror and GPU)",
    "id": 157863220604,
    "run_id": 51120122810,
    "run_attempt": 1,
    "head_sha": "6a4285403444a63895c445891b94d837d8182321",
    "status": "completed",
    "conclusion": "failure",
    "labels": ["self-hosted", "Linux", "ARM64", "vellum-build-linux-arm64"],
    "steps": [
        {"name": "Set up job", "number": 1, "status": "completed", "conclusion": "success"},
        {"name": "Build and validate the installed Linux ARM64 SDK smoke", "number": 5,
         "status": "completed", "conclusion": "failure"},
        {"name": "Test native Vulkan pixel readback", "number": 10,
         "status": "completed", "conclusion": "skipped"},
    ],
}


def producer_row(source=LIVE_JOB["head_sha"]):
    return {**LIVE_JOB, "name": select.LINUX_JOB, "head_sha": source, "conclusion": "success",
            "steps": [
                LIVE_JOB["steps"][0],
                {"name": "Build both Linux ARM64 SDK archives", "number": 4,
                 "status": "completed", "conclusion": "success"},
                {"name": select.LINUX_UPLOAD, "number": 7, "status": "completed", "conclusion": "success"},
            ]}


def workflow(name):
    return load_workflow_strict((WORKFLOWS / name).read_text())


class ProducerContract(unittest.TestCase):
    def test_runner_selector_is_exact(self):
        job = workflow("gpu-macos.yml")["jobs"][select.LINUX_JOB]
        self.assertEqual(job["runs-on"], select.LINUX_RUNNER)
        self.assertTrue(select.trusted_producer(job, select.LINUX_JOB, select.LINUX_RUNNER))
        for runner in (select.LINUX_RUNNER.replace("vellum-build-linux-arm64", "not-vellum-build-linux-arm64"),
                       select.LINUX_RUNNER.replace('["self-hosted","Linux","ARM64","vellum-build-linux-arm64"]', '["self-hosted","Linux","ARM64","vellum-build-linux-arm64","extra"]')):
            with self.subTest(runner=runner):
                self.assertFalse(select.trusted_producer({**job, "runs-on": runner},
                                                        select.LINUX_JOB, select.LINUX_RUNNER))

    def test_packages_are_installed_before_build(self):
        job = workflow("gpu-macos.yml")["jobs"][select.LINUX_JOB]
        steps = [step["name"] for step in job["steps"]]
        deps = "Install Linux ARM64 SDK dependencies"
        self.assertIn(deps, steps)
        self.assertLess(steps.index(deps), steps.index("Build both Linux ARM64 SDK archives"))
        command = job["steps"][steps.index(deps)]["run"]
        with tempfile.TemporaryDirectory() as temp:
            bin_path = Path(temp)
            (bin_path / "uname").write_text("#!/bin/sh\nprintf 'aarch64\\n'\n")
            (bin_path / "sudo").write_text("#!/bin/sh\nprintf '%s\\n' \"$*\"\n")
            for entry in bin_path.iterdir():
                entry.chmod(0o755)
            result = subprocess.run(["bash", "-ec", command], cwd=ROOT, check=True,
                                    env={**os.environ, "PATH": f"{bin_path}:{os.environ['PATH']}"},
                                    text=True, capture_output=True)
        update, install = result.stdout.splitlines()
        self.assertEqual(update, "apt-get update")
        self.assertEqual(install.split()[:4], ["apt-get", "install", "-y", "--no-install-recommends"])
        self.assertTrue({"cmake", "ninja-build", "libvulkan-dev", "libwayland-dev",
                         "libxkbcommon-dev", "llvm"} <= set(install.split()[4:]))

    def test_permissions_are_job_scoped_and_read_only(self):
        job = workflow("gpu-macos.yml")["jobs"][select.LINUX_JOB]
        self.assertEqual(job.get("permissions"), {"actions": "read", "contents": "read"})

    def test_release_producer_omits_pixel_readback(self):
        job = workflow("gpu-macos.yml")["jobs"][select.LINUX_JOB]
        commands = "\n".join(step.get("run", "") for step in job["steps"])
        self.assertNotRegex(commands, r"frame_readback|pixel-readback|software Vulkan adapter")
        self.assertEqual(EVIDENCE, {"hardware_readback": "omitted"})
        jobs = workflow("sdk-release.yml")["jobs"]
        self.assertIs(job["continue-on-error"], True)
        validation = jobs["validate-sdk-artifacts"]
        by_name = {step["name"]: step for step in validation["steps"]}
        self.assertIn("mesa-vulkan-drivers", by_name["Install Linux ARM64 SDK dependencies"]["run"])
        journey = by_name["Rebuild trusted controls and run the complete installed journey"]["run"]
        self.assertIn('/usr/share/vulkan/icd.d/lvp_icd*.json', journey)
        self.assertIn('export VK_DRIVER_FILES="${drivers[0]}"', journey)
        self.assertIn('export VK_ICD_FILENAMES="$VK_DRIVER_FILES"', journey)
        record = next(step["run"] for step in validation["steps"]
                      if "linux-arm64-installed-rendering.json" in step.get("run", ""))
        if record == journey:
            record = record[record.rindex('if [ "$RELEASE_PLATFORM" = linux-arm64 ]; then'):]
        with tempfile.TemporaryDirectory() as temp:
            env = {"RUNNER_TEMP": temp, "RELEASE_PLATFORM": "linux-arm64"}
            subprocess.run(["bash", "-e", "-c", record], check=True, env=env)
            receipt = Path(temp) / "linux-arm64-installed-rendering.json"
            self.assertEqual(json.loads(receipt.read_text()),
                             {"requested_vulkan_driver": "lavapipe", "hardware_readback": "omitted"})
            receipt.unlink()
            subprocess.run(["bash", "-e", "-c", record], check=True,
                           env={**env, "RELEASE_PLATFORM": "darwin-arm64"})
            self.assertFalse(receipt.exists())
        self.assertNotIn("continue-on-error", validation)
        optional = jobs["validate-linux-arm64-sdk-artifact"]
        self.assertEqual(optional["continue-on-error"], True)
        self.assertNotIn("validate-linux-arm64-sdk-artifact", jobs["finalize-sdk-release"].get("needs", []))
        self.assertEqual(jobs["finalize-sdk-release"]["env"]["RELEASE_MATRIX"],
                         "${{ needs.release-platforms.outputs.matrix }}")

    def test_producer_view_audio_receipt_passes_verification(self):
        job = workflow("gpu-macos.yml")["jobs"][select.LINUX_JOB]
        fetch = next(step["run"] for step in job["steps"] if
                     step["name"] == "Fetch and verify the pinned Pulp view-audio archive")
        # Use the fetcher's real receipt writer with the pinned descriptor and no network.
        fetch = fetch.replace("python3 tools/mirror/fetch_view_audio_archive.py", "fetch_receipt")
        helper = """
fetch_receipt() {
  python3 - "$@" <<'PYTHON'
import argparse, json, sys
from pathlib import Path

sys.path.insert(0, "tools/mirror")
from fetch_view_audio_archive import check_descriptor, fetch_receipt

parser = argparse.ArgumentParser()
parser.add_argument("--root", type=Path)
parser.add_argument("--repository")
parser.add_argument("--output-dir", type=Path)
parser.add_argument("--json", action="store_true")
args = parser.parse_args()
descriptor, digest = check_descriptor(args.root, args.repository)
print(json.dumps(fetch_receipt(descriptor, digest, args.output_dir)))
PYTHON
}
"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            env = {**os.environ, "RUNNER_TEMP": str(root), "GITHUB_WORKSPACE": str(ROOT)}
            subprocess.run(["bash", "-ec", helper + fetch], cwd=ROOT, env=env, check=True)
            receipt = root / "sdk-linux-arm64/pulp-view-audio-archive.json"
            (root / "pulp-view-audio-archive.json").write_text(json.dumps(
                fetch_receipt(*check_descriptor(ROOT, sdk.PULP_REPOSITORY), root / "pulp-view-audio")))
            for name, _, _ in sdk.RECEIPTS:
                (root / name).write_text('{"mirror": {}}')
            with patch.object(sdk, "assess_sdk"), patch.object(sdk, "check_mirror_install"):
                sdk.verify_sdk_receipts(root, "0.2.12", "linux-arm64", LIVE_JOB["head_sha"], "a" * 64,
                                        None, ROOT, source_fetch_receipt=receipt)

    def test_workflow_run_steps_parse_as_bash(self):
        for name in ("sdk-release.yml", "gpu-macos.yml"):
            for job_name, job in workflow(name)["jobs"].items():
                for step in job.get("steps", []):
                    if "run" in step:
                        with self.subTest(workflow=name, job=job_name, step=step.get("name")):
                            done = subprocess.run(["bash", "-n"], input=step["run"] + "\n", text=True,
                                                  capture_output=True)
                            self.assertEqual((done.returncode, done.stderr), (0, ""))


class PlatformSelection(unittest.TestCase):
    def test_exact_success_and_job_api_refusals(self):
        row = producer_row()
        source, run, attempt = (row[key] for key in ("head_sha", "run_id", "run_attempt"))
        labels = ["self-hosted", "Linux", "ARM64", "vellum-build-linux-arm64"]
        self.assertEqual(select.linux_producer([{"jobs": [row]}], source, run, attempt, labels), row)
        bad_jobs = [[], [row, row], [{**row, "run_id": run + 1}], [{**row, "run_attempt": attempt + 1}],
                    [{**row, "head_sha": "f" * 40}], [{**row, "conclusion": "failure"}],
                    [{**row, "conclusion": "skipped"}], [{**row, "labels": ["self-hosted", "Linux", "ARM64", "not-vellum-build-linux-arm64"]}],
                    [{**row, "labels": ["self-hosted", "Linux", "ARM64", "vellum-build-linux-arm64", "extra"]}], [{**row, "steps": row["steps"][:2]}]]
        failed_step = copy.deepcopy(row)
        failed_step["steps"][1]["conclusion"] = "failure"
        bad_jobs.append([failed_step])
        for rows in bad_jobs:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                select.linux_producer([{"jobs": rows}], source, run, attempt, labels)

    def test_strict_workflow_and_required_platforms(self):
        source = (WORKFLOWS / "gpu-macos.yml").read_text()
        with self.assertRaises(subprocess.CalledProcessError):
            select.workflow_jobs(source + "\n  sdk-linux-arm64-release: {}\n")
        jobs = select.workflow_jobs(source)
        with_linux, legacy = select.required_legs(jobs, LIVE_JOB["head_sha"])
        del jobs[select.LINUX_JOB]
        self.assertEqual(select.required_legs(jobs, LIVE_JOB["head_sha"]), (with_linux, legacy))
        self.assertEqual([key for key, _ in with_linux], REQUIRED)
        self.assertFalse(legacy)

    def test_failed_jobs_api_preserves_required_matrix_and_records_omission(self):
        workflow_text = (WORKFLOWS / "gpu-macos.yml").read_text()
        for available in (True, False):
            with self.subTest(available=available), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                output, summary = root / "output", root / "summary"
                row = producer_row()
                env = dict(SOURCE_COMMIT=row["head_sha"], SOURCE_RUN_ID=str(row["run_id"]),
                           SOURCE_RUN_ATTEMPT=str(row["run_attempt"]), GITHUB_REPOSITORY="Generous-Corp/vellum",
                           GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary), LINUX_RUNS_ON_JSON="")
                response = json.dumps([{"total_count": 1, "jobs": [row]}]).encode()

                def command(args, **kwargs):
                    if args[0] == "git":
                        return workflow_text
                    self.assertEqual(args, ["gh", "api", "--paginate", "--slurp",
                                            "repos/Generous-Corp/vellum/actions/runs/51120122810/attempts/1/jobs?per_page=100"])
                    if not available:
                        raise subprocess.CalledProcessError(1, args)
                    return response

                with patch.dict(os.environ, env), patch.object(subprocess, "check_output", side_effect=command) as call:
                    select.main()
                self.assertEqual(call.call_count, 2 if available else 4)
                values = dict(line.split("=", 1) for line in output.read_text().splitlines())
                self.assertEqual([row["platform"] for row in json.loads(values["matrix"])["include"]], REQUIRED)
                validation = [row["platform"] for row in json.loads(values["validation-matrix"])["include"]]
                self.assertEqual(validation, REQUIRED + (["linux-arm64"] if available else []))
                if not available:
                    self.assertIn("Linux ARM64 omitted (GitHub jobs API unavailable", summary.read_text())


def write_arm_archive(archive, machine=183):
    elf = bytearray(128)
    elf[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", elf, 18, machine)
    struct.pack_into("<Q", elf, 40, 64)
    struct.pack_into("<HH", elf, 58, 64, 1)
    with tarfile.open(archive, "w:gz") as package:
        member = tarfile.TarInfo("sdk/lib/libVellumGpu.so")
        member.size = len(elf)
        package.addfile(member, io.BytesIO(elf))


class LinuxStaging(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.row = producer_row()
        self.env = {
            **os.environ,
            "GITHUB_REPOSITORY": "Generous-Corp/vellum",
            "SOURCE_COMMIT": self.row["head_sha"],
            "SOURCE_RUN_ID": str(self.row["run_id"]),
            "SOURCE_RUN_ATTEMPT": str(self.row["run_attempt"]),
            "RELEASE_VERSION": "0.2.12",
            "GITHUB_RUN_ID": "42",
            "GITHUB_RUN_ATTEMPT": "2",
            "LINUX_RUNS_ON_JSON": "",
            "RUNNER_TEMP": str(self.root),
        }
        self.archive_name = sdk.archives("0.2.12", "linux-arm64")[0]

    def prepare_staging(self):
        root = self.root
        row = self.row
        jobs = [{"total_count": 1, "jobs": [row]}]
        gpu = root / "sdk-linux-arm64"
        gpu.mkdir()
        renderer_archive = root / "renderer.zip"
        renderer_archive.write_bytes(b"locked Linux renderer")
        lock = root / "gpu-runtime/renderer-lock.json"
        lock.parent.mkdir()
        lock.write_text(json.dumps({"platforms": {"linux-arm64": {
            "sha256": hashlib.sha256(renderer_archive.read_bytes()).hexdigest(),
        }}}))
        bind_env = {
            "GITHUB_SHA": row["head_sha"], "GITHUB_RUN_ID": str(row["run_id"]),
            "GITHUB_RUN_ATTEMPT": str(row["run_attempt"]), "VELLUM_SKIA_ARCHIVE": str(renderer_archive),
        }
        cwd = Path.cwd()
        try:
            os.chdir(root)
            with patch.dict(os.environ, {**self.env, **bind_env}), patch.object(linux, "attempt_jobs", return_value=jobs):
                linux.renderer_binding()
                renderer_archive.write_bytes(b"wrong renderer")
                with self.assertRaisesRegex(ValueError, "does not match its lock row"):
                    linux.renderer_binding()
        finally:
            os.chdir(cwd)
        write_arm_archive(gpu / self.archive_name)
        sums = []
        for name in sdk.INSTALLERS:
            file = gpu / name
            file.write_bytes((ROOT / "scripts" / name).read_bytes())
            sums.append(sdk.checksum_line(file))
        sums.append(sdk.checksum_line(gpu / self.archive_name))
        (gpu / "SHA256SUMS").write_text("".join(sorted(sums)))
        (root / "gpu").mkdir()
        (root / "release-source-pin").symlink_to(ROOT, target_is_directory=True)
        trusted = sdk.trusted_leg(root, "darwin-arm64")
        trusted.mkdir(parents=True)
        self.coordinates = {"source_commit": row["head_sha"], "source_run_id": row["run_id"]}
        (trusted / "trusted-release-source.json").write_text(json.dumps(self.coordinates))
        (root / "release-trust.json").write_text('{"tag_object_sha": "tag"}')
        for name in sdk.INSTALLERS:
            shutil.copyfile(gpu / name, root / "trusted" / name)
        descriptor = check_descriptor(ROOT, sdk.PULP_REPOSITORY)
        fetch = fetch_receipt(*descriptor, root / "pulp-view-audio")
        (gpu / "pulp-view-audio-archive.json").write_text(json.dumps(fetch))

        def download_validation(scratch, platforms, repository, run_id):
            path = sdk.trusted_leg(scratch, "linux-arm64")
            older = path.with_name(path.name + "-attempt-1")
            older.mkdir(parents=True)
            (older / "linux-arm64-installed-rendering.json").write_text(json.dumps(INSTALLED_RENDERING))
            shutil.copyfile(trusted / "trusted-release-source.json", older / "trusted-release-source.json")
            shutil.copyfile(root / "release-trust.json", older / "validation-release-trust.json")
            shutil.copyfile(gpu / "pulp-view-audio-archive.json", older / "pulp-view-audio-archive.json")
            for name, _, _ in sdk.RECEIPTS:
                (older / name).write_text('{"mirror": {}}')
            future = path.with_name(path.name + "-attempt-3")
            future.mkdir()

        def download_source(scratch, repository, run_id, name, platform, *, validated):
            self.assertEqual((run_id, name, platform, validated),
                             (row["run_id"], select.LINUX_ARTIFACT, "linux-arm64", True))
            shutil.copytree(gpu, scratch / "gpu" / platform)

        return jobs, lock, download_validation, download_source

    def test_real_binding_and_staging_use_newest_validation_by_this_attempt(self):
        jobs, lock, download_validation, download_source = self.prepare_staging()
        with patch.dict(os.environ, self.env), patch.object(linux, "attempt_jobs", return_value=jobs), \
                patch.object(sdk, "download_validation", side_effect=download_validation), \
                patch.object(sdk, "download_source", side_effect=download_source), \
                patch.object(sdk, "assess_sdk"), patch.object(sdk, "check_mirror_install"):
            linux.stage(self.root, lock)
        self.assertTrue((self.root / "gpu/linux-arm64" / self.archive_name).is_file())
        self.assertTrue(sdk.trusted_leg(self.root, "linux-arm64").is_dir())


class DecisionStorage(unittest.TestCase):
    setUp = LinuxStaging.setUp

    def test_restore_treats_only_an_empty_artifact_listing_as_absent(self):
        for pages in ([{"artifacts": []}], [], [{"artifacts": [{"expired": True}]}], [{"artifacts": [None]}], [{"wrong": []}]):
            with self.subTest(pages=pages), patch.dict(os.environ, self.env), \
                    patch.object(subprocess, "check_output", return_value=json.dumps(pages).encode()):
                if pages == [{"artifacts": []}]:
                    self.assertFalse(linux.restore(self.root))
                else:
                    with self.assertRaises((ValueError, TypeError, KeyError)):
                        linux.restore(self.root)


class DecisionRetry(unittest.TestCase):
    def test_rerun_reuses_the_draft_or_published_release_matrix(self):
        steps = {step["name"]: step for step in workflow("sdk-release.yml")["jobs"]["finalize-sdk-release"]["steps"]}
        resolve = steps["Resolve the optional Linux ARM64 release leg"]
        retain = steps["Retain the Linux ARM64 publication decision"]
        bind = steps["Bind the publication matrix"]
        self.assertEqual(retain["with"]["name"], linux.DECISION_ARTIFACT)
        self.assertEqual(retain["if"], "steps.linux-release.outputs.fresh == 'true'")
        order = list(steps)
        self.assertLess(order.index(retain["name"]), order.index(bind["name"]))
        self.assertLess(order.index(bind["name"]), order.index("Publish only through live no-bypass controls"))

        helpers = '''
git() { printf '{}\n'; }
sleep() { :; }
python3() {
  if [ "$2" = scripts/linux_arm64_release.py ] && [ "$3" = stage ]; then
    echo stage >> "$RUNNER_TEMP/optional-calls"
    return "$STAGE"
  fi
  if [ "$2" = scripts/sdk_release_matrix.py ]; then
    printf '%s\n' "$RELEASE_MATRIX" >> "$RUNNER_TEMP/matrices"
    return
  fi
  command python3 "$@"
}
bash() {
  if [ "$1" = scripts/verify_sdk_renderer_platform.sh ]; then
    echo signature >> "$RUNNER_TEMP/optional-calls"
    return "$SIGSTORE"
  fi
  command bash "$@"
}
'''
        required = select.matrix([("darwin-arm64", "vellum-gpu-macos-arm64-evidence")])
        version, repository = "0.2.12", "Generous-Corp/vellum"
        tag = f"v{version}"
        linux_archive = sdk.archives(version, "linux-arm64")[0]

        for stage_status, sigstore_status in [(0, 0), (1, 0), (0, 1)]:
            with self.subTest(stage=stage_status, sigstore=sigstore_status), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                artifact_zip = root / "decision.zip"
                listing = root / "listing.json"
                gh = root / "gh"
                gh.write_text('''#!/bin/bash
case "$*" in
  "api --paginate --slurp repos/Generous-Corp/vellum/actions/runs/51264635792/artifacts?name=vellum-linux-arm64-release-decision&per_page=100")
    if [ ! -f "$RUNNER_TEMP/listed" ]; then
      touch "$RUNNER_TEMP/listed"
      exit 1
    fi
    cat "$LISTING" ;;
  "api repos/Generous-Corp/vellum/actions/artifacts/17637370113/zip") cat "$ARTIFACT_ZIP" ;;
  *) exit 2 ;;
esac
''')
                gh.chmod(0o755)

                def run_attempt(attempt, *, stage, sigstore, candidate=True):
                    runner = root / f"attempt-{attempt}"
                    trusted = sdk.trusted_leg(runner, "darwin-arm64")
                    trusted.mkdir(parents=True)
                    (trusted / "trusted-release-source.json").write_text('{"source_run_id": 51120122810}')
                    trust = runner / "release-trust.json"
                    trust.write_text('{"tag_object_sha": "tag"}')
                    (runner / "release-source-renderer-lock").mkdir()
                    (runner / "gpu").mkdir()
                    if attempt == 1 and stage == 0:
                        gpu = runner / "gpu/linux-arm64"
                        gpu.mkdir()
                        (gpu / linux_archive).write_bytes(b"checked SDK")
                        linux_trusted = sdk.trusted_leg(runner, "linux-arm64")
                        linux_trusted.mkdir()
                        shutil.copyfile(trust, linux_trusted / "validation-release-trust.json")
                    env = {
                        **os.environ, "PATH": f"{root}:{os.environ['PATH']}",
                        "RUNNER_TEMP": str(runner), "GITHUB_RUN_ID": "51264635792",
                        "GITHUB_RUN_ATTEMPT": str(attempt), "SOURCE_RUN_ATTEMPT": "1",
                        "GITHUB_REPOSITORY": repository, "SOURCE_COMMIT": LIVE_JOB["head_sha"],
                        "RELEASE_MATRIX": required, "LINUX_DECLARED": "true",
                        "LINUX_CANDIDATE": str(candidate).lower(),
                        "LINUX_STATUS": "Linux ARM64 omitted (GitHub jobs API unavailable)",
                        "GITHUB_OUTPUT": str(runner / "outputs"), "GITHUB_ENV": str(runner / "env"),
                        "GITHUB_STEP_SUMMARY": str(runner / "summary"), "STAGE": str(stage),
                        "SIGSTORE": str(sigstore), "LISTING": str(listing), "ARTIFACT_ZIP": str(artifact_zip),
                    }
                    for step in (resolve, bind):
                        result = subprocess.run(["bash", "-c", helpers + step["run"]], cwd=ROOT, env=env,
                                                capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        if step is resolve and attempt == 1:
                            self.assertEqual((runner / "outputs").read_text(), "fresh=true\n")
                            decision = runner / linux.DECISION_ARTIFACT
                            with ZipFile(artifact_zip, "w") as archive:
                                for file in decision.rglob("*"):
                                    if file.is_file():
                                        archive.write(file, file.relative_to(decision))
                            # Retain the REST artifact and workflow_run fields the downloader reads.
                            listing.write_text(json.dumps([{"total_count": 1, "artifacts": [{
                                "id": 17637370113, "name": linux.DECISION_ARTIFACT, "expired": False,
                                "digest": "sha256:" + hashlib.sha256(artifact_zip.read_bytes()).hexdigest(),
                                "workflow_run": {"id": 51264635792},
                            }]}]))
                    matrices = (runner / "matrices").read_text().splitlines()
                    self.assertEqual(len(matrices), 2)
                    self.assertEqual(*matrices)
                    platforms = [platform for platform, _ in sdk.legs(matrices[0])]
                    return runner, set(sdk.asset_rows(runner, version, platforms))

                first, allowed = run_attempt(1, stage=stage_status, sigstore=sigstore_status)
                included = stage_status == sigstore_status == 0
                self.assertEqual(linux_archive in allowed, included)
                draft_notes = render(repository, tag, allowed)
                self.assertIn("Hardware readback omitted" if included else "omitted after producer success",
                              (first / "summary").read_text())

                # Re-run failed jobs can retain an earlier validator and lose the live
                # producer or Sigstore read. Neither should be called during recovery.
                for attempt, (draft, candidate) in enumerate([(True, False), (False, True)], start=2):
                    retry, retry_allowed = run_attempt(attempt, stage=0, sigstore=int(included),
                                                       candidate=candidate)
                    self.assertFalse((retry / "optional-calls").exists())
                    self.assertFalse((retry / "outputs").exists())
                    self.assertEqual((retry / "summary").read_text(), (first / "summary").read_text())
                    assets = [linux_archive] if draft and included else sorted(allowed)
                    release = {
                        "id": 908124976, "tag_name": tag, "name": f"Vellum {version} SDK", "body": draft_notes,
                        "draft": draft, "immutable": not draft, "prerelease": False,
                        "published_at": None if draft else "2026-12-19T23:16:16Z",
                        "assets": [{"name": name} for name in assets],
                    }
                    self.assertEqual(select_release(
                        [[release]], tag, expected_name=release["name"],
                        expected_body=render(repository, tag, retry_allowed), allowed_assets=retry_allowed,
                    ), release)


class ArchiveArchitecture(unittest.TestCase):
    def test_arm_archive_accepted_and_relabelled_x64_archive_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "vellum-sdk-0.2.12-linux-arm64.tar.gz"
            for machine in (183, 62):
                with self.subTest(machine=machine):
                    write_arm_archive(archive, machine)
                    if machine == 183:
                        check_architecture(archive)
                    else:
                        with self.assertRaisesRegex(ArtifactError, "not built for linux-arm64"):
                            check_architecture(archive)


if __name__ == "__main__":
    unittest.main()
