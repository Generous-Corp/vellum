"""Check the GPU pass state port and its fallback build."""

from pathlib import Path
import subprocess
import unittest

import mirror_package as mirror


class LandedPortTest(unittest.TestCase):
    def test_frame_completion_does_not_retain_dawn_handles(self):
        root = Path(__file__).resolve().parents[2]
        source = (root / "framework/core/render/src/gpu_pass.cpp").read_text()
        self.assertIn("std::weak_ptr<detail::GpuSubmissionState> weak_submission", source)
        self.assertIn("auto submission = weak_submission.lock();", source)

    def test_frames_own_error_scopes_exclusively(self):
        root = Path(__file__).resolve().parents[2]
        source = (root / "framework/core/render/src/gpu_pass.cpp").read_text()
        internal = (root / "framework/core/render/src/gpu_pass_internal.hpp").read_text()
        self.assertIn("active_frame", internal)
        self.assertIn("frame_mutex", internal)
        self.assertIn("another GpuFrame is already recording on this device", source)

    def test_storage_bindings_join_the_pending_write_guard(self):
        root = Path(__file__).resolve().parents[2]
        source = (root / "framework/core/render/src/gpu_pass.cpp").read_text()
        internal = (root / "framework/core/render/src/gpu_pass_internal.hpp").read_text()
        self.assertIn("writable_textures", internal)
        self.assertIn("has_usage(binding.texture.usage(), GpuTextureUsage::storage)", source)
        self.assertIn("state->track_writes(GpuAccess::state(group)->writable_textures)", source)

    def test_sources_and_ledger_rows_are_present(self):
        root = Path(__file__).resolve().parents[2]
        expected, added, _, scopes = mirror.framework_file_set_scoped(root)
        sources = (
            "framework/core/render/src/gpu_pass_internal.hpp",
        )
        for source in sources:
            with self.subTest(source=source):
                self.assertTrue((root / source).is_file(), source)
                self.assertIn(source, expected)
                self.assertIn(source, added)


    def test_fallback_compiles_without_dawn_headers(self):
        root = Path(__file__).resolve().parents[2]
        command = [
            "c++", "-std=c++20", "-fsyntax-only", "-x", "c++",
            "-I", str(root / "framework/core/render/src"),
            "-I", str(root / "framework/core/render/include"),
            "-I", str(root / "framework/core/runtime/include"),
            "-I", str(root / "gpu-runtime/include"),
        ]
        source = (
            '#include "gpu_pass_internal.hpp"\n'
            'static_assert(VELLUM_GPU_PASS_HAS_DAWN == 0);\n'
        )
        configurations = {
            "undefined": [],
            "both disabled": ["-DVELLUM_HAS_SKIA=0", "-DVELLUM_HAS_WEBGPU=0"],
            "Skia only": ["-DVELLUM_HAS_SKIA=1", "-DVELLUM_HAS_WEBGPU=0"],
            "WebGPU only": ["-DVELLUM_HAS_SKIA=0", "-DVELLUM_HAS_WEBGPU=1"],
            "Emscripten": ["-DVELLUM_HAS_SKIA=1", "-DVELLUM_HAS_WEBGPU=1", "-D__EMSCRIPTEN__"],
        }
        for configuration, definitions in configurations.items():
            with self.subTest(configuration=configuration):
                result = subprocess.run(
                    [*command, *definitions, "-"], input=source, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
