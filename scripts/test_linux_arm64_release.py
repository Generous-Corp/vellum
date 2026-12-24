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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import linux_arm64_release as linux
from linux_arm64_release import ArtifactError, EVIDENCE, INSTALLED_RENDERING, check_architecture
import sdk_release_matrix as sdk
from fetch_view_audio_archive import check_descriptor, fetch_receipt
import select_sdk_release_platforms as select

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
REQUIRED = ["darwin-arm64", "darwin-x64"]
# Fields retained from the hosted Linux ARM64 job in run 51120122810, attempt 1.
LIVE_JOB = {
    "name": "Linux build (ARM64 mirror and GPU)",
    "id": 157863220604,
    "run_id": 51120122810,
    "run_attempt": 1,
    "head_sha": "6a4285403444a63895c445891b94d837d8182321",
    "status": "completed",
    "conclusion": "failure",
    "labels": ["ubuntu-24.04-arm"],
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


class PlatformSelection(unittest.TestCase):
    def test_exact_success_and_job_api_refusals(self):
        row = producer_row()
        source, run, attempt = (row[key] for key in ("head_sha", "run_id", "run_attempt"))
        labels = ["ubuntu-24.04-arm"]
        self.assertEqual(select.linux_producer([{"jobs": [row]}], source, run, attempt, labels), row)
        bad_jobs = [[], [row, row], [{**row, "run_id": run + 1}], [{**row, "run_attempt": attempt + 1}],
                    [{**row, "head_sha": "f" * 40}], [{**row, "conclusion": "failure"}],
                    [{**row, "conclusion": "skipped"}], [{**row, "labels": ["not-ubuntu-24.04-arm"]}],
                    [{**row, "labels": ["ubuntu-24.04-arm", "extra"]}], [{**row, "steps": row["steps"][:2]}]]
        failed_step = copy.deepcopy(row)
        failed_step["steps"][1]["conclusion"] = "failure"
        bad_jobs.append([failed_step])
        for rows in bad_jobs:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                select.linux_producer([{"jobs": rows}], source, run, attempt, labels)

    def test_strict_workflow_and_required_platforms(self):
        source = (WORKFLOWS / "gpu-macos.yml").read_text()
        with self.assertRaises(subprocess.CalledProcessError):
            select.workflow_jobs(source + "\n  sdk-linux-arm64-release: {}\n  sdk-linux-arm64-release: {}\n")
        jobs = select.workflow_jobs(source)
        required, legacy = select.required_legs(jobs, LIVE_JOB["head_sha"])
        self.assertEqual([key for key, _ in required], REQUIRED)
        self.assertFalse(legacy)
        mobile = select.workflow_jobs((WORKFLOWS / "sdk-mobile-qualification.yml").read_text())
        required, _ = select.required_legs({**jobs, **mobile}, LIVE_JOB["head_sha"])
        self.assertEqual([key for key, _ in required], REQUIRED + [
            "android-arm64-v8a", "android-x86_64", "ios-device-arm64", "ios-simulator-arm64"])
        del mobile["sdk-ios-simulator-release"]
        with self.assertRaisesRegex(ValueError, "declared together"):
            select.required_legs({**jobs, **mobile}, LIVE_JOB["head_sha"])

    def test_failed_jobs_api_preserves_required_matrix_and_records_omission(self):
        jobs = select.workflow_jobs((WORKFLOWS / "gpu-macos.yml").read_text())
        jobs[select.LINUX_JOB] = {
            "name": select.LINUX_JOB,
            "runs-on": select.LINUX_RUNNER,
            "steps": [{"uses": "actions/checkout@v4"}, {"uses": "actions/upload-artifact@v4"}],
        }
        workflow_text = json.dumps({"jobs": jobs})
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
            "DESKTOP_RUN_ID": str(self.row["run_id"]),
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

    def test_retains_both_publication_outcomes(self):
        trusted = sdk.trusted_leg(self.root, "darwin-arm64")
        trusted.mkdir(parents=True)
        (trusted / "trusted-release-source.json").write_text("{}")
        (self.root / "release-trust.json").write_text("{}")
        (self.root / "gpu").mkdir()
        entries = [("darwin-arm64", "vellum-gpu-macos-arm64-evidence")]
        env = {**self.env, "RELEASE_MATRIX": select.matrix(entries)}
        for selected in (False, True):
            with self.subTest(selected=selected), patch.dict(os.environ, env), patch("sys.stdout", new=io.StringIO()) as stdout:
                if selected:
                    (self.root / "gpu/linux-arm64").mkdir()
                    leg = sdk.trusted_leg(self.root, "linux-arm64")
                    leg.mkdir()
                    (leg / "validation-release-trust.json").write_text("{}")
                linux.record(self.root, selected, "saved decision")
                linux.apply_decision(self.root)
                self.assertEqual((self.root / "gpu/linux-arm64").exists(), selected)
                self.assertEqual("linux-arm64" in stdout.getvalue(), selected)
                self.assertEqual((self.root / "linux-arm64-release-status.txt").read_text(), "saved decision\n")
                shutil.rmtree(self.root / linux.DECISION_ARTIFACT)

    def test_restore_treats_only_an_empty_artifact_listing_as_absent(self):
        for pages in ([{"artifacts": []}], [], [{"artifacts": [{"expired": True}]}]):
            with self.subTest(pages=pages), patch.dict(os.environ, self.env), \
                    patch.object(subprocess, "check_output", return_value=json.dumps(pages)):
                if pages == [{"artifacts": []}]:
                    self.assertFalse(linux.restore(self.root))
                else:
                    with self.assertRaises(ValueError):
                        linux.restore(self.root)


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
