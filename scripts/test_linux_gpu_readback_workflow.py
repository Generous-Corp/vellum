#!/usr/bin/env python3
"""Keep the Linux x64 pixel probe mandatory in the mirror build."""

from pathlib import Path
import shlex
import unittest

import yaml


class LinuxGpuReadbackWorkflowTest(unittest.TestCase):
    def test_linux_x64_requires_the_pixel_probe(self) -> None:
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/linux.yml"
        job = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]["linux"]
        steps = job["steps"]
        probes = [step for step in steps if step.get("name") == "Test GPU pixel readback"]
        self.assertEqual(len(probes), 1)
        probe = probes[0]
        self.assertNotIn("if", probe)
        self.assertFalse(probe.get("continue-on-error", False))
        self.assertFalse(job.get("continue-on-error", False))
        self.assertLess(next(i for i, step in enumerate(steps) if step.get("name") == "Build"),
                        steps.index(probe))
        ctest_command = probe["run"].split("| tee", 1)[0].split("ctest", 1)[1]
        self.assertEqual(shlex.split(("ctest" + ctest_command).replace("\\\n", "")), [
            "ctest", "--test-dir", "build-linux", "--output-on-failure",
            "--no-tests=error", "-R", r"^vellum\.gpu\.frame_readback_has_pixels$",
        ])
        self.assertIn("set -euo pipefail", probe["run"])
        self.assertIn("| tee build-linux/gpu-pixel-readback-ctest.log", probe["run"])
        self.assertRegex(probe["run"], r"grep -Eq 'Not Run|\\\*\\\*\\\*Skipped|tests did not run'")
        self.assertIn("the GPU pixel readback probe was skipped", probe["run"])


if __name__ == "__main__":
    unittest.main()
