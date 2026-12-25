#!/usr/bin/env python3
"""Checks the judging and bookkeeping with made-up numbers; needs no browser."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_bench  # noqa: E402
from verdict import control_is_valid, verdict  # noqa: E402

REFERENCE = [4.0, 4.2, 3.9, 4.1]


class VerdictTests(unittest.TestCase):
    def test_difference_inside_the_spread_is_a_tie(self) -> None:
        self.assertEqual(verdict(REFERENCE, [4.2, 4.3, 4.0, 4.25])["outcome"], "tie")

    def test_difference_equal_to_the_spread_is_a_tie(self) -> None:
        self.assertEqual(verdict([1.0, 2.0], [2.0, 3.0])["outcome"], "tie")

    def test_lower_cost_wins_and_higher_cost_loses(self) -> None:
        self.assertEqual(verdict(REFERENCE, [3.0, 3.1, 3.0, 3.2])["outcome"], "win")
        self.assertEqual(verdict(REFERENCE, [5.0, 5.1, 5.0, 5.2])["outcome"], "loss")

    def test_the_noisier_side_sets_the_spread(self) -> None:
        self.assertEqual(verdict(REFERENCE, [5.0, 8.0, 3.0, 5.1])["outcome"], "tie")

    def test_one_launch_cannot_be_judged(self) -> None:
        with self.assertRaises(ValueError):
            verdict([4.0], [5.0])


class ControlTests(unittest.TestCase):
    def test_the_delay_is_seen(self) -> None:
        self.assertTrue(control_is_valid(REFERENCE, [6.0, 6.2, 5.9, 6.1], 2.0))

    def test_a_missing_or_misjudged_delay_is_invalid(self) -> None:
        self.assertFalse(control_is_valid(REFERENCE, REFERENCE, 2.0))
        self.assertFalse(control_is_valid(REFERENCE, [5.0, 5.1, 5.0, 5.2], 2.0))
        self.assertFalse(control_is_valid(REFERENCE, [8.0, 8.1, 8.0, 8.2], 2.0))

    def test_a_delay_lost_in_noise_is_invalid(self) -> None:
        self.assertFalse(control_is_valid([2.0, 6.0], [4.0, 8.0], 2.0))


class RunnerTests(unittest.TestCase):
    def test_every_cell_runs_once_a_round_in_changing_orders(self) -> None:
        order = run_bench.launch_order(["base", "control"], 4)
        rounds = [tuple((name, mode) for index, name, mode in order if index == n) for n in range(4)]
        self.assertTrue(all(len(set(turn)) == 4 for turn in rounds))
        self.assertEqual(len(set(rounds)), 4)

    def test_processor_time_formats(self) -> None:
        self.assertEqual(run_bench.cpu_seconds("1:02.50"), 62.5)
        self.assertEqual(run_bench.cpu_seconds("1-01:00:01"), 90001)

    def test_a_busy_machine_is_refused(self) -> None:
        with self.assertRaises(run_bench.Refused):
            run_bench.check_load(-1.0)

    def test_unreported_values_are_never_zero(self) -> None:
        raw = {"times": [1.0, 2.0], "gpuTimes": [], "allocations": [], "cpuSecondsTotal": 1,
               "cpuSecondsMeasured": 1, "shown": 2, "dropped": 0, "collectedFrames": 2,
               "firstFrameMs": 9, "intervalMs": 16.7}
        launch = run_bench.summarize_launch(raw)
        self.assertEqual(launch["gpuMs"], "not available")
        cell = run_bench.summarize_cell([launch, launch])
        self.assertEqual(cell["jsBytesPerFrame"], "not available")


if __name__ == "__main__":
    unittest.main()
