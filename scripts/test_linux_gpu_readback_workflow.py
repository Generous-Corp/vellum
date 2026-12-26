#!/usr/bin/env python3
"""Keep the Linux pixel probe mandatory in both mirror builds, and its adapter on record."""

from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

import yaml


class LinuxGpuReadbackWorkflowTest(unittest.TestCase):
    def test_each_linux_build_requires_the_pixel_probe(self) -> None:
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/linux.yml"
        jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
        # The ARM64 job is advisory as a whole; its probe is as strict as x64's.
        for name, build, advisory in (("linux", "build-linux", False),
                                      ("linux-arm64", "build-linux-arm64", True)):
            with self.subTest(job=name):
                self.assertEqual(jobs[name].get("continue-on-error", False), advisory)
                self.check_probe(jobs[name]["steps"], build)

    def check_probe(self, steps: list, build: str) -> None:
        probes = [step for step in steps if step.get("name") == "Test GPU pixel readback"]
        self.assertEqual(len(probes), 1)
        probe = probes[0]
        self.assertNotIn("if", probe)
        self.assertFalse(probe.get("continue-on-error", False))
        self.assertLess(next(i for i, step in enumerate(steps) if step.get("name") == "Build"),
                        steps.index(probe))
        ctest_command = probe["run"].split("| tee", 1)[0].split("\nctest", 1)[1]
        self.assertEqual(shlex.split(("ctest" + ctest_command).replace("\\\n", "")), [
            "ctest", "--test-dir", build, "--verbose",
            "--no-tests=error", "-R", r"^vellum\.gpu\.frame_readback_has_pixels$",
        ])
        self.assertIn("set -euo pipefail", probe["run"])
        log_name = f"{build}/gpu-pixel-readback-ctest.log"
        self.assertIn(f"| tee {log_name}", probe["run"])
        self.assertIn("not on a\n# Linux GPU", probe["run"])

        check = "skip_status=0" + probe["run"].split("skip_status=0", 1)[1]
        adapter = "33: adapter=llvmpipe (LLVM 20.1.2, 128 bits)\n"
        test = "1/1 Test #33: vellum.gpu.frame_readback_has_pixels ..."
        cases = {
            f"{adapter}{test}   Passed": (0, adapter),
            f"{test}   Passed": (1, "did not name its adapter"),
            f"33: adapter=\n{test}   Passed": (1, "did not name its adapter"),
            f"{adapter}{test}***Skipped": (1, "probe was skipped"),
            f"{adapter}{test}Not Run": (1, "probe was skipped"),
            None: (2, "could not inspect the GPU pixel readback CTest log"),
        }
        with tempfile.TemporaryDirectory() as temporary:
            log = Path(temporary) / log_name
            log.parent.mkdir()
            for contents, (expected, output) in cases.items():
                log.unlink(missing_ok=True)
                if contents is not None:
                    log.write_text(contents, encoding="utf-8")
                result = subprocess.run(["bash", "-c", "set -euo pipefail\n" + check], cwd=temporary,
                                        capture_output=True, text=True, check=False)
                self.assertEqual(result.returncode, expected, contents)
                self.assertIn(output, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
