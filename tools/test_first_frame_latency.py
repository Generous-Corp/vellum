import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from first_frame_latency import summarize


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

    def test_no_present_is_rejected(self):
        samples = [sample(mode) for mode in ("cold", "warm", "cache-disabled")]
        samples[1]["presented"] = False
        with self.assertRaisesRegex(ValueError, "did not present"):
            summarize(samples)


if __name__ == "__main__":
    unittest.main()
