import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
from first_frame_latency import main, summarize, validate_sample


def sample(mode: str, presented: bool = True) -> dict:
    return {
        "schema": "vellum.first-frame-latency.v1",
        "mode": mode,
        "presented": presented,
        "backend": "Metal",
        "device": "Fixture GPU",
        "sandboxed": False,
        "timings_ms": {
            "adapter_device_creation": 10.0,
            "graphite_surface_creation": 8.0,
            "first_gpu_paint_to_present": 20.0,
            "back_buffer_png_capture": 3.0,
            "attach": 22.0,
        },
    }


class FirstFrameLatencyTests(unittest.TestCase):
    def test_summary_reports_median_and_p90(self):
        samples = [sample(mode) for mode in ("cold", "warm", "cache-disabled")]
        for elapsed in (10.0, 40.0):
            entry = sample("cold")
            entry["timings_ms"]["first_gpu_paint_to_present"] = elapsed
            entry["timings_ms"]["attach"] = elapsed + 2
            samples.append(entry)
        summary = summarize(samples)
        first_paint = summary["modes"]["cold"]["stages"]["first_gpu_paint_to_present"]
        self.assertEqual(first_paint["median_ms"], 20.0)
        self.assertEqual(first_paint["p90_ms"], 36.0)

    def test_stage_names_match_native_sample(self):
        source = (Path(__file__).parent / "framework-tests" / "first_frame_latency_test.mm").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("dawn_shader_work", source)
        for stage, old_name in (
            ("graphite_surface_creation", "graphite_pipeline_compilation"),
            ("first_gpu_paint_to_present", "first_present"),
            ("back_buffer_png_capture", "offscreen_readback"),
        ):
            with self.subTest(stage=stage):
                self.assertIn(r'\"' + stage + r'\"', source)
                self.assertNotIn(r'\"' + old_name + r'\"', source)
                entry = sample("cold")
                entry["timings_ms"][old_name] = entry["timings_ms"].pop(stage)
                with self.assertRaisesRegex(ValueError, f"invalid {stage} timing"):
                    validate_sample(entry)

    def test_bad_metadata_is_rejected(self):
        for field, value in (("backend", ""), ("device", None), ("sandboxed", 0)):
            with self.subTest(field=field):
                entry = sample("cold")
                entry[field] = value
                with self.assertRaisesRegex(ValueError, f"invalid {field}"):
                    validate_sample(entry)
                del entry[field]
                with self.assertRaisesRegex(ValueError, f"invalid {field}"):
                    validate_sample(entry)

    def test_mixed_metadata_is_rejected_within_a_mode(self):
        for field, value in (("backend", "Vulkan"), ("device", "Other GPU"), ("sandboxed", True)):
            with self.subTest(field=field):
                samples = [sample(mode) for mode in ("cold", "warm", "cache-disabled", "cold")]
                samples[-1][field] = value
                with self.assertRaisesRegex(ValueError, f"mixed {field} values in cold samples"):
                    summarize(samples)

    def test_no_present_is_rejected(self):
        samples = [sample(mode) for mode in ("cold", "warm", "cache-disabled")]
        samples[1]["presented"] = False
        with self.assertRaisesRegex(ValueError, "did not present"):
            summarize(samples)

    def test_run_samples_controls_cache_state_for_each_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            harness = root / "harness"
            summary_path = root / "summary.json"
            report_path = root / "report.md"
            cold_cache_paths = []

            def run_fixture(command, *, check, env):
                self.assertEqual(command, [str(harness)])
                self.assertTrue(check)
                output = Path(env["VELLUM_FIRST_FRAME_SAMPLE"])
                mode = env["VELLUM_FIRST_FRAME_MODE"]
                cache_path = env["VELLUM_GPU_CACHE_DIR"]
                if mode == "cache-disabled":
                    self.assertEqual(env["VELLUM_DAWN_BLOB_CACHE"], "0")
                    self.assertEqual(cache_path, "off")
                else:
                    self.assertIsNone(env.get("VELLUM_DAWN_BLOB_CACHE"))
                    cache = Path(cache_path)
                    if mode == "cold":
                        cold_cache_paths.append(cache)
                    blob = cache / "fixture.bin"
                    if mode == "cold" or output.name == ".warm-prime.json":
                        self.assertEqual(list(cache.iterdir()), [])
                        blob.write_bytes(b"fixture shader")
                    else:
                        self.assertEqual(blob.read_bytes(), b"fixture shader")
                output.write_text(json.dumps(sample(mode)), encoding="utf-8")

            args = ["first_frame_latency.py", "--harness", str(harness), "--samples", "2",
                    "--output-dir", str(root / "output"), "--json", str(summary_path),
                    "--report", str(report_path)]
            with patch.object(sys, "argv", args), \
                 patch.dict(os.environ, {"VELLUM_DAWN_BLOB_CACHE": "0", "VELLUM_GPU_CACHE_DIR": "off"}), \
                 patch("first_frame_latency.subprocess.run", side_effect=run_fixture):
                self.assertEqual(main(), 0)
            modes = json.loads(summary_path.read_text(encoding="utf-8"))["modes"]
            self.assertEqual({mode: data["samples"] for mode, data in modes.items()},
                             {"cold": 2, "warm": 2, "cache-disabled": 2})
            cache_root = root / "output" / ".dawn-cache"
            self.assertTrue((cache_root / "cold").is_dir())
            self.assertEqual(len(set(cold_cache_paths)), 1)
            self.assertTrue((cache_root / "warm").is_dir())
            self.assertNotIn("dawn_shader_work", report_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
