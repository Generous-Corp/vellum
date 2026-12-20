#!/usr/bin/env python3
"""Keep the Windows ARM64 lane on the locked GPU renderer path."""

from pathlib import Path
import unittest


WORKFLOW = Path(__file__).parents[1] / ".github/workflows/windows.yml"


class WindowsArm64GpuWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")

    def test_arm64_matrix_enables_gpu_and_selects_arm64_renderer(self):
        arm64 = self.text.index("- arch: ARM64")
        block = self.text[arm64:self.text.index("runs-on:", arm64)]
        self.assertIn("runs_on: '[\"windows-11-arm\"]'", block)
        self.assertIn("renderer_platform: windows-arm64", block)
        self.assertIn("mirror_gpu: 'ON'", block)

    def test_renderer_download_uses_matrix_platform(self):
        self.assertIn(
            'lock["platforms"][os.environ["WINDOWS_RENDERER_PLATFORM"]]', self.text
        )
        self.assertIn('"windows-arm64": "skia-build-win-arm64-gpu-release.zip"', self.text)

    def test_negative_control_arm64_gpu_off_is_rejected(self):
        arm64 = self.text.index("- arch: ARM64")
        block = self.text[arm64:self.text.index("runs-on:", arm64)]
        self.assertNotIn("mirror_gpu: 'OFF'", block)


if __name__ == "__main__":
    unittest.main()
