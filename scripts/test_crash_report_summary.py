#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import crash_report_summary as summary


def ips(frames: int = 20) -> str:
    report = {
        "procName": "vellum-plugin-view-host-frame-driver", "pid": 42,
        "exception": {"type": "EXC_BREAKPOINT", "signal": "SIGTRAP", "codes": "0x1"},
        "usedImages": [{"name": "libsystem_c.dylib"}, {"name": "vellum-driver"}],
        "faultingThread": 1,
        "threads": [{"frames": []}, {"triggered": True, "frames": [
            {"imageIndex": 0, "symbol": "abort", "symbolLocation": 12} if i == 0
            else {"imageIndex": 1, "imageOffset": 4096 + i} for i in range(frames)]}],
    }
    return json.dumps({"app_name": "x"}) + "\n" + json.dumps(report)


class CrashReportSummaryTests(unittest.TestCase):
    def run_on(self, name: str, text: str, frames: int = 15) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_text(text, encoding="utf-8")
            return summary.summarize(path, frames)

    def test_an_ips_report_prints_the_signal_and_only_the_top_frames(self) -> None:
        out = self.run_on("a.ips", ips())
        self.assertIn("SIGTRAP", out)
        self.assertIn("abort + 12", out)
        self.assertIn("crashing thread 1", out)
        self.assertEqual(len([l for l in out.splitlines() if l[:3].strip().isdigit()]), 15)

    def test_a_legacy_crash_report_prints_its_crashing_thread(self) -> None:
        text = "Process: drv [1]\nException Type: EXC_BREAKPOINT (SIGTRAP)\n\nThread 3 Crashed:\n0 a 0x1 f + 1\n1 a 0x2 g + 2\n\nThread 4:\n9 z\n"
        out = self.run_on("a.crash", text)
        self.assertIn("SIGTRAP", out)
        self.assertIn("0 a 0x1 f + 1", out)
        self.assertNotIn("9 z", out)

    def test_garbage_is_reported_not_raised(self) -> None:
        self.assertIn("could not parse", self.run_on("a.ips", "not json\nnot json"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
