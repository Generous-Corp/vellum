import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from first_frame_latency import run_samples, summarize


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
            "dawn_shader_work": 4.0,
            "graphite_pipeline_compilation": 8.0,
            "first_present": 20.0,
            "offscreen_readback": 3.0,
        },
    }


class FirstFrameLatencyTests(unittest.TestCase):
    def test_summary_reports_median_and_p90(self):
        samples = [sample(mode) for mode in ("cold", "warm", "cache-disabled")]
        summary = summarize(samples)
        self.assertEqual(summary["modes"]["cold"]["stages"]["first_present"]["median_ms"], 20.0)
        self.assertEqual(summary["modes"]["warm"]["stages"]["offscreen_readback"]["p90_ms"], 3.0)

    def test_report_does_not_claim_unmeasured_shader_work(self):
        source = (Path(__file__).parent / "framework-tests" / "first_frame_latency_test.mm").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("dawn_shader_work", source)

    def test_no_present_is_rejected(self):
        samples = [sample(mode) for mode in ("cold", "warm", "cache-disabled")]
        samples[1]["presented"] = False
        with self.assertRaisesRegex(ValueError, "did not present"):
            summarize(samples)

    def test_run_samples_controls_cache_state_for_each_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            harness = root / "harness.py"
            harness.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, pathlib\n"
                "pathlib.Path(os.environ['VELLUM_FIRST_FRAME_SAMPLE']).write_text(json.dumps({\n"
                "'schema': 'vellum.first-frame-latency.v1',\n"
                "'mode': os.environ['VELLUM_FIRST_FRAME_MODE'], 'presented': True,\n"
                "'backend': 'fixture', 'device': 'fixture', 'sandboxed': False,\n"
                "'timings_ms': {'adapter_device_creation': 1, 'graphite_pipeline_compilation': 1,\n"
                "'first_present': 1, 'offscreen_readback': 1}}))\n",
                encoding="utf-8",
            )
            harness.chmod(0o755)
            samples = run_samples(harness, root / "output", 2)
            self.assertEqual(len(samples), 6)
            cache_root = root / "output" / ".dawn-cache"
            self.assertEqual(
                len(list((cache_root / "cold").iterdir())), 2
            )
            self.assertTrue((cache_root / "warm").is_dir())


if __name__ == "__main__":
    unittest.main()
