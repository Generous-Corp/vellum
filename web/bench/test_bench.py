#!/usr/bin/env python3
"""Checks the judging and bookkeeping with made-up numbers; needs no browser."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_bench  # noqa: E402
from verdict import control_is_valid, verdict  # noqa: E402

REFERENCE = [4.0, 4.2, 3.9, 4.1]

FAKE_BROWSER = r"""
const [page, scene, mode] = process.argv.slice(2);
const query = new URLSearchParams({ mode, delay: "0", warmup: "2", frames: "3", scene });
const canvas = { getContext: () => ({
    getExtension: (name) => name === "WEBGL_debug_renderer_info" ? { UNMASKED_RENDERER_WEBGL: 1 } : null,
    getParameter: () => "ANGLE (Apple, ANGLE Metal Renderer)",
}) };
const define = (name, value) => Object.defineProperty(globalThis, name, { value, configurable: true });
define("location", { search: `?${query}` });
define("document", { getElementById: () => canvas, createElement: () => canvas });
define("navigator", { userAgent: "fake" });
define("crossOriginIsolated", true);
define("addEventListener", () => {});
define("requestAnimationFrame", (callback) => setImmediate(() => callback(performance.now())));
define("fetch", async (path, { body }) => {
    const sent = JSON.parse(body);
    if (path === "/mark") globalThis.mark = sent.at;
    if (path === "/result") process.stdout.write(body, () => process.exit(0));
});
await import(page);
"""

FAKE_SCENE = """
export default async function prepare() {
    const pixels = new Uint8Array(8);
    let calls = 0, last = -1;
    return {
        draw(t) {
            if (t <= last) throw new Error("time did not move forward");
            last = t;
            calls++;
            if (%(paints)s) pixels.set([calls, calls >> 8, 1, 255, 0, 0, 0, 255]);
            else if (%(cleared)s) pixels.fill(0);
        },
        readPixels: () => pixels,
        dispose() {},
    };
}
"""


@unittest.skipUnless(shutil.which("node"), "needs Node.js to run page.mjs")
class PageTests(unittest.TestCase):
    def post_of(self, paints: str, cleared: str = "false", mode: str = "paced") -> dict:
        with tempfile.TemporaryDirectory() as folder:
            driver = Path(folder) / "driver.mjs"
            scene = Path(folder) / "scene.mjs"
            driver.write_text(FAKE_BROWSER)
            scene.write_text(FAKE_SCENE % {"paints": paints, "cleared": cleared})
            page = Path(__file__).resolve().parent / "page.mjs"
            done = subprocess.run(
                [shutil.which("node"), str(driver), page.as_uri(), scene.as_uri(), mode],
                capture_output=True, text=True, timeout=60, check=True)
        return json.loads(done.stdout)

    def assert_refused(self, post: dict, when: str) -> None:
        self.assertIn(f"on every frame {when} measuring", post.get("refused", "accepted"))

    def test_a_scene_that_changes_every_frame_is_measured(self) -> None:
        for mode in run_bench.MODES:
            with self.subTest(mode=mode):
                self.assertEqual(len(self.post_of("true", mode=mode)["times"]), 3)

    def test_a_scene_that_stops_is_refused(self) -> None:
        for mode in run_bench.MODES:
            with self.subTest(mode=mode):
                self.assert_refused(self.post_of("calls < 2", mode=mode), "before")

    def test_a_scene_that_stops_while_measured_is_refused(self) -> None:
        self.assert_refused(self.post_of("!globalThis.mark"), "after")

    def test_painting_every_second_frame_is_refused(self) -> None:
        self.assert_refused(self.post_of("calls % 2"), "before")

    def test_painting_every_second_frame_of_a_cleared_canvas_is_refused(self) -> None:
        self.assert_refused(self.post_of("calls % 2", cleared="true"), "before")


class MeasureTests(unittest.TestCase):

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.out = self.folder / "results.json"
        self.launches = 0
        self.hashes = lambda number: "same"
        for name, replacement in {
                "launch": self.launch, "select_chrome": lambda: "chrome",
                "command_output": lambda *command: "made up", "check_load": lambda limit: 1.0}.items():
            patcher = mock.patch.object(run_bench, name, mock.Mock(side_effect=replacement))
            patcher.start()
            self.addCleanup(patcher.stop)

    def launch(self, chrome: str, variant: dict, mode: str, args: object) -> dict:
        self.launches += 1
        return {"times": [1.0 + variant["delay"]] * 3, "gpuTimes": [], "allocations": [],
                "cpuSecondsTotal": 1, "cpuSecondsMeasured": 1, "shown": 3, "dropped": 0,
                "collectedFrames": 0, "firstFrameMs": 9, "intervalMs": 16.7, "userAgent": "fake",
                "adapter": {}, "crossOriginIsolated": True,
                "files": {"assets/module.wasm": self.hashes(self.launches)}}

    def measure(self, out: Path | None = None) -> int:
        args = run_bench.parse(["--build", str(self.folder), "--out", str(out or self.out),
                                "--rounds", "5"])
        with contextlib.redirect_stdout(io.StringIO()):
            return run_bench.measure(args)

    def test_only_steady_draw_time_is_judged(self) -> None:
        self.assertEqual(self.measure(), 0)
        results = json.loads(self.out.read_text())
        self.assertEqual(list(results["verdicts"]), ["control steady"])
        self.assertIn("control paced", results["summary"])

    def test_a_file_that_changes_during_the_run_fails_it(self) -> None:
        for changed_at in (2, 11, 20):
            self.launches = 0
            self.hashes = lambda number: "new" if number >= changed_at else "old"
            with self.subTest(changed_at=changed_at), self.assertRaisesRegex(SystemExit, "changed"):
                self.measure()
            self.assertFalse(self.out.exists())
        self.hashes = lambda number: "changed during a launch"
        with self.assertRaisesRegex(SystemExit, "changed during a launch"):
            self.measure()

    def test_a_shared_file_change_between_variants_fails(self) -> None:
        original = self.launch
        def launch(*args: object) -> dict:
            result = original(*args)
            if args[1]["delay"]:
                result["files"]["assets/module.wasm"] = "new"
            return result
        run_bench.launch.side_effect = launch
        with self.assertRaisesRegex(SystemExit, "changed"):
            self.measure()

    def test_a_refusal_before_any_launch_leaves_no_old_results(self) -> None:
        self.out.write_text("old")
        run_bench.check_load.side_effect = run_bench.Refused("busy")
        with self.assertRaises(run_bench.Refused):
            self.measure()
        self.assertFalse(self.out.exists())

    def test_a_refused_launch_leaves_no_old_results(self) -> None:
        self.out.write_text("old")
        run_bench.launch.side_effect = run_bench.Refused("blank")
        with self.assertRaises(run_bench.Refused):
            self.measure()
        self.assertFalse(self.out.exists())

    def test_a_missing_output_folder_fails_before_any_launch(self) -> None:
        try:
            self.measure(self.folder / "missing" / "results.json")
        except (SystemExit, OSError):
            pass
        else:
            self.fail("the missing folder was accepted")
        self.assertEqual(self.launches, 0)

    def test_load_is_checked_after_the_last_launch(self) -> None:
        def load(limit: float) -> float:
            if self.launches == 20:
                raise run_bench.Refused("busy")
            return 1.0

        run_bench.check_load.side_effect = load
        with self.assertRaises(run_bench.Refused):
            self.measure()
        self.assertFalse(self.out.exists())


class ArgumentTests(unittest.TestCase):
    def assert_rejected(self, *extra: str) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            run_bench.parse(["--build", "b", *extra])

    def test_fewer_than_five_rounds_are_rejected(self) -> None:
        self.assert_rejected("--rounds", "4")
        self.assertEqual(run_bench.parse(["--build", "b", "--rounds", "5"]).rounds, 5)
        self.assertEqual(run_bench.parse(["--build", "b"]).rounds, 6)

    def test_two_variants_with_one_name_are_rejected(self) -> None:
        self.assert_rejected("--variant", "a", "s", "b", "--variant", "a", "t", "c")

    def test_frame_counts_that_could_outlast_the_silence_limit_are_rejected(self) -> None:
        self.assert_rejected("--frames", "1801")
        self.assert_rejected("--warmup", "1801")

    @unittest.skipUnless(os.name == "posix", "needs POSIX signals")
    def test_sigterm_unwinds(self) -> None:
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        with mock.patch.object(run_bench, "parse"), mock.patch.object(
                run_bench, "measure", lambda args: os.kill(os.getpid(), signal.SIGTERM)):
            with self.assertRaises(SystemExit) as stopped:
                run_bench.main()
        self.assertEqual(stopped.exception.code, 143)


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
