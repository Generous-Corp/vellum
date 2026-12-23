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

    def test_runner_is_explicit_self_hosted_linux_arm64(self):
        labels = self.workflow["jobs"]["build-and-validate"]["runs-on"]
        self.assertIn('"self-hosted"', labels)
        self.assertIn('"Linux"', labels)
        self.assertIn('"ARM64"', labels)
        self.assertIn('"vellum-build-linux-arm64"', labels)
        self.assertNotRegex(labels, r"ubuntu|macos|windows")


if __name__ == "__main__":
    unittest.main()
