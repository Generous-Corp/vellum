#!/usr/bin/env python3
"""Exercise the optional SDK release leg and its workflow wiring."""

import copy
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from linux_arm64_release import ArtifactError, EVIDENCE, INSTALLED_RENDERING, check_architecture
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


def workflow(name):
    return load_workflow_strict((WORKFLOWS / name).read_text())


class ProducerContract(unittest.TestCase):
    def test_runner_selector_is_exact(self):
        job = workflow("gpu-macos.yml")["jobs"][select.LINUX_JOB]
        self.assertEqual(job["runs-on"], select.LINUX_RUNNER)
        self.assertTrue(select.trusted_producer(job, select.LINUX_JOB, select.LINUX_RUNNER))
        for runner in (select.LINUX_RUNNER.replace("ubuntu-24.04-arm", "not-ubuntu-24.04-arm"),
                       select.LINUX_RUNNER.replace('["ubuntu-24.04-arm"]', '["ubuntu-24.04-arm","extra"]')):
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
        record = by_name["Record Linux ARM64 software rendering"]
        self.assertEqual(record["if"], "matrix.platform == 'linux-arm64'")
        with tempfile.TemporaryDirectory() as temp:
            subprocess.run(["bash", "-e", "-c", record["run"]], check=True, env={"RUNNER_TEMP": temp})
            self.assertEqual(json.loads((Path(temp) / "linux-arm64-installed-rendering.json").read_text()),
                             INSTALLED_RENDERING)
        self.assertEqual(validation["continue-on-error"], "${{ matrix.platform == 'linux-arm64' }}")
        self.assertEqual(jobs["finalize-sdk-release"]["env"]["RELEASE_MATRIX"],
                         "${{ needs.release-platforms.outputs.matrix }}")

    def test_finalizer_changes_matrix_only_after_linux_validation_and_signature(self):
        step = next(step["run"] for step in workflow("sdk-release.yml")["jobs"]["finalize-sdk-release"]["steps"]
                    if step.get("name") == "Resolve the optional Linux ARM64 release leg")
        start = step.index('if [ "$LINUX_CANDIDATE" = true ]; then')
        script = step[start:]
        original = select.matrix([("darwin-arm64", "vellum-gpu-macos-arm64-evidence")])
        for stage, signature in ((0, 0), (1, 0), (0, 1)):
            with self.subTest(stage=stage, signature=signature), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                git = root / "git"
                git.write_text("#!/bin/sh\nprintf '{}\\n'\n")
                git.chmod(0o755)
                env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "lock_root": temp,
                       "LINUX_CANDIDATE": "true", "LINUX_STATUS": "", "SOURCE_COMMIT": LIVE_JOB["head_sha"],
                       "RELEASE_MATRIX": original, "RUNNER_TEMP": temp, "GITHUB_ENV": str(root / "env"),
                       "GITHUB_STEP_SUMMARY": str(root / "summary"), "STAGE": str(stage),
                       "SIGSTORE": str(signature)}
                helpers = '''
python3() {
  case "$2" in
    scripts/linux_arm64_release.py) return "$STAGE" ;;
    scripts/sdk_release_matrix.py) printf '%s\n' "$RELEASE_MATRIX" >> "$RUNNER_TEMP/matrices" ;;
    *) command python3 "$@" ;;
  esac
}
bash() {
  if [ "$1" = scripts/verify_sdk_renderer_platform.sh ]; then
    return "$SIGSTORE"
  fi
  command bash "$@"
}
'''
                result = subprocess.run(["bash", "-euo", "pipefail", "-c", helpers + script],
                                        env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                included = stage == signature == 0
                matrices = (root / "matrices").read_text().splitlines()
                self.assertEqual(len(matrices), 2)
                for matrix in matrices:
                    expected = ["darwin-arm64"] + (["linux-arm64"] if included else [])
                    self.assertEqual([leg["platform"] for leg in json.loads(matrix)["include"]], expected)
                self.assertEqual((root / "env").exists(), included)
                summary = (root / "summary").read_text()
                self.assertIn("Hardware readback omitted" if included else "omitted after producer success", summary)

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


class ArchiveArchitecture(unittest.TestCase):
    def test_arm_archive_accepted_and_relabelled_x64_archive_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "vellum-sdk-0.2.12-linux-arm64.tar.gz"
            for machine in (183, 62):
                with self.subTest(machine=machine):
                    elf = bytearray(128)
                    elf[:6] = b"\x7fELF\x02\x01"
                    struct.pack_into("<H", elf, 18, machine)
                    struct.pack_into("<Q", elf, 40, 64)
                    struct.pack_into("<HH", elf, 58, 64, 1)
                    with tarfile.open(archive, "w:gz") as package:
                        member = tarfile.TarInfo("sdk/lib/libVellumGpu.so")
                        member.size = len(elf)
                        package.addfile(member, io.BytesIO(elf))
                    if machine == 183:
                        check_architecture(archive)
                    else:
                        with self.assertRaisesRegex(ArtifactError, "not built for linux-arm64"):
                            check_architecture(archive)


if __name__ == "__main__":
    unittest.main()
