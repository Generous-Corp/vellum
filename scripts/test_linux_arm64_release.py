#!/usr/bin/env python3
"""Exercise the optional SDK release leg and its workflow wiring."""

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import select_sdk_release_platforms as select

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


if __name__ == "__main__":
    unittest.main()
