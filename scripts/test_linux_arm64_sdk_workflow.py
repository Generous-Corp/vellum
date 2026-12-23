#!/usr/bin/env python3
import unittest
from pathlib import Path

import yaml


class LinuxArm64SdkWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load(
            (Path(__file__).resolve().parents[1] / ".github/workflows/sdk-linux-arm64.yml").read_text()
        )

    def test_dispatch_only_and_read_only_permissions(self):
        self.assertEqual(set(self.workflow[True]), {"workflow_dispatch"})
        self.assertEqual(self.workflow["permissions"], {"actions": "read", "contents": "read"})
        job = self.workflow["jobs"]["build-and-validate"]
        self.assertEqual(job["permissions"], {"actions": "read", "contents": "read"})

    def test_runner_uses_reviewed_variable_with_hosted_fallback(self):
        selector = self.workflow["jobs"]["build-and-validate"]["runs-on"]
        self.assertEqual(
            selector,
            '${{ fromJSON(vars.VELLUM_LINUX_ARM64_SDK_RUNS_ON_JSON || '
            '\'["ubuntu-24.04-arm"]\') }}',
        )

    def test_checkout_uses_dispatched_commit_and_validates_ancestry(self):
        checkout = self.workflow["jobs"]["build-and-validate"]["steps"][0]
        self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
        self.assertNotIn("inputs.ref", str(checkout))
        validation = self.workflow["jobs"]["build-and-validate"]["steps"][1]
        self.assertIn("git fetch --no-tags origin main", validation["run"])
        self.assertIn('git merge-base --is-ancestor "$GITHUB_SHA" FETCH_HEAD', validation["run"])


if __name__ == "__main__":
    unittest.main()
