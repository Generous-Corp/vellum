#!/usr/bin/env python3
"""Checks the judging and bookkeeping with made-up numbers; needs no browser."""

from __future__ import annotations

import contextlib
import hashlib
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
from html import unescape
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.request import url2pathname, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_bench  # noqa: E402
from verdict import control_is_valid, verdict  # noqa: E402

REFERENCE = [4.0, 4.2, 3.9, 4.1]

# Runs the real page.mjs against a made-up browser and prints what it posts.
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
    if (path === "../mark") globalThis.mark = sent.at;
    if (path === "../result") process.stdout.write(body, () => process.exit(0));
});
await import(page);
"""

# `paints` decides from the call number whether a frame is painted. A skipped
# frame keeps the old picture, or reads back cleared like a WebGL canvas.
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

    def test_a_scene_that_changes_every_frame_is_measured(self) -> None:
        for mode in run_bench.MODES:
            with self.subTest(mode=mode):
                self.assertEqual(len(self.post_of("true", mode=mode)["times"]), 3)

    def test_a_scene_that_skips_frames_is_refused(self) -> None:
        for paints, cleared, mode, when in (
                ("calls < 2", "false", "steady", "before"), ("calls < 2", "false", "paced", "before"),
                ("calls % 2", "false", "paced", "before"), ("calls % 2", "true", "paced", "before"),
                ("!globalThis.mark", "false", "paced", "after")):
            with self.subTest(paints=paints, cleared=cleared, mode=mode):
                self.assertIn(f"on every frame {when} measuring",
                              self.post_of(paints, cleared, mode).get("refused", "accepted"))


class MeasureTests(unittest.TestCase):
    """measure() with the browser and the machine replaced."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.out = self.folder / "results.json"
        self.launches = 0
        self.real_launch = run_bench.launch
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
                "adapter": {}, "crossOriginIsolated": True}

    def measure(self, out: Path | None = None, *extra: str) -> int:
        args = run_bench.parse(["--build", str(self.folder), "--out", str(out or self.out),
                                "--rounds", "5", *extra])
        with contextlib.redirect_stdout(io.StringIO()), tempfile.TemporaryDirectory() as copy:
            return run_bench.measure(args, Path(copy).resolve())

    def test_only_steady_draw_time_is_judged(self) -> None:
        self.assertEqual(self.measure(), 0)
        results = json.loads(self.out.read_text())
        self.assertEqual(list(results["verdicts"]), ["control steady"])
        self.assertIn("control paced", results["summary"])

    def test_unreported_values_are_never_zero(self) -> None:
        launch = run_bench.summarize_launch(self.launch("", {"delay": 0}, "", None))
        self.assertEqual(launch["gpuMs"], "not available")
        self.assertEqual(run_bench.summarize_cell([launch, launch])["jsBytesPerFrame"], "not available")

    def test_edits_during_the_run_reach_neither_the_browser_nor_the_digests(self) -> None:
        root = self.folder.resolve() / "source"
        sources = ["bench/page.html", "scene/a#b.mjs", "scene/shared.mjs", "assets/m.wasm", "other/m.wasm"]
        for name in sources:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(name)
        with contextlib.suppress(OSError):  # Windows may not allow links; then nothing is there to serve
            (root / "assets/link.mjs").symlink_to("../scene/shared.mjs")
        served = set()

        def edit(limit: float) -> float:  # runs before every launch and after the last one
            for name in sources if served else ():
                (root / name).write_text("edited")
            return 1.0

        def browse(progress: object, process: mock.Mock, **unused: object) -> None:
            start = Path(url2pathname(urlsplit(process.url).path)).read_text()
            page = urlsplit(unescape(start.split("url=")[1].split('"')[0]))
            query = parse_qs(page.query)
            prefix = page.path[:-len("/bench/page.html")]
            self.assertGreater(len(prefix), 40)
            def fetch(path: str, body: dict | None = None) -> str:
                with urlopen(f"http://{page.netloc}{path}", body and json.dumps(body).encode()) as reply:
                    return reply.read().decode()
            for path in (page.path, urljoin(page.path, query["scene"][0]), prefix + "/scene/shared.mjs",
                         query["assets"][0] + "m.wasm"):
                served.add((path[len(prefix):], fetch(path)))
            for path, body in ((prefix + "/assets/link.mjs", None), (prefix + "/scene/../../x", None),
                               ("/bench/page.html", None), ("/x/bench/page.html", None),
                               ("/mark", {"at": "start"}), ("/x/result", {"error": "forged"})):
                with self.subTest(path=path), self.assertRaises(HTTPError) as refused:
                    fetch(path, body)
                refused.exception.close()
            fetch(prefix + "/mark", {"at": "start"})
            fetch(prefix + "/mark", {"at": "end"})
            fetch(prefix + "/result", self.launch("", {"delay": float(query["delay"][0])}, "", None))

        run_bench.launch.side_effect = self.real_launch
        run_bench.check_load.side_effect = edit
        scene = str(root / "scene/a#b.mjs")
        with mock.patch.multiple(
                run_bench, HERE=root / "bench", wait_for_proof=browse, stop_browser=mock.DEFAULT,
                tree_cpu_seconds=lambda pid: 1,
                subprocess=mock.Mock(Popen=lambda command, **unused: mock.Mock(url=command[-1]))):
            self.measure(None, "--scene", scene, "--build", str(root / "assets"),
                         "--variant", "other", scene, str(root / "other"))
        self.assertEqual({(root / name).read_text() for name in sources}, {"edited"})
        self.assertEqual(served, {("/" + name.replace("#", "%23"), name) for name in sources[:4]}
                         | {("/assets/m.wasm", "other/m.wasm")})
        base = {name: hashlib.sha256(name.encode()).hexdigest() for name in sources[:4]}
        other = {**base, "assets/m.wasm": hashlib.sha256(b"other/m.wasm").hexdigest()}
        self.assertEqual(json.loads(self.out.read_text())["sha256"],
                         {"base": base, "other": other, "control": base})

    def test_a_refusal_at_any_point_leaves_no_old_results(self) -> None:
        def refuse(*unused: object) -> float:
            if self.launches == refused_after:
                raise run_bench.Refused("busy or blank")
            return 1.0

        # The load is checked before the first launch and again after the last of 20.
        for name, refused_after in (("launch", 0), ("check_load", 20), ("check_load", 0)):
            self.launches = 0
            self.out.write_text("old")
            with self.subTest(name=name, after=refused_after), \
                    mock.patch.object(run_bench, name, refuse), self.assertRaises(run_bench.Refused):
                self.measure()
            self.assertFalse(self.out.exists())

    def test_a_missing_output_folder_fails_before_any_launch(self) -> None:
        with self.assertRaises((SystemExit, OSError)):
            self.measure(self.folder / "missing" / "results.json")
        self.assertEqual(self.launches, 0)


class ArgumentTests(unittest.TestCase):
    def test_unusable_arguments_are_rejected(self) -> None:
        for extra in ("--rounds 4", "--frames 1801", "--warmup 1801", "--variant a s b --variant a t c",
                      "--variant base s b"):
            with self.subTest(extra=extra), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                run_bench.parse(["--build", "b", *extra.split()])
        self.assertEqual(run_bench.parse(["--build", "b", "--rounds", "5"]).rounds, 5)
        self.assertEqual(run_bench.parse(["--build", "b"]).rounds, 6)

    @unittest.skipUnless(os.name == "posix", "needs POSIX signals")
    def test_sigterm_unwinds(self) -> None:
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        # Ignored until main() installs its own, so a missing handler fails the test.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        with mock.patch.object(run_bench, "parse"), mock.patch.object(
                run_bench, "measure", lambda *args: os.kill(os.getpid(), signal.SIGTERM)):
            with self.assertRaises(SystemExit) as stopped:
                run_bench.main()
        self.assertEqual(stopped.exception.code, 143)


class VerdictTests(unittest.TestCase):
    def test_a_difference_must_exceed_the_wider_spread(self) -> None:
        for reference, other, outcome in (
                (REFERENCE, [3.0, 3.1, 3.0, 3.2], "win"), (REFERENCE, [5.0, 5.1, 5.0, 5.2], "loss"),
                (REFERENCE, [4.2, 4.3, 4.0, 4.25], "tie"), ([1.0, 2.0], [2.0, 3.0], "tie"),
                (REFERENCE, [5.0, 8.0, 3.0, 5.1], "tie")):
            with self.subTest(reference=reference, other=other):
                self.assertEqual(verdict(reference, other)["outcome"], outcome)
        with self.assertRaises(ValueError):
            verdict([4.0], [5.0])

    def test_the_control_must_show_its_delay_beyond_the_noise(self) -> None:
        self.assertTrue(control_is_valid(REFERENCE, [6.0, 6.2, 5.9, 6.1], 2.0))
        self.assertFalse(control_is_valid(REFERENCE, REFERENCE, 2.0))
        self.assertFalse(control_is_valid(REFERENCE, [5.0, 5.1, 5.0, 5.2], 2.0))
        self.assertFalse(control_is_valid(REFERENCE, [8.0, 8.1, 8.0, 8.2], 2.0))
        self.assertFalse(control_is_valid([2.0, 6.0], [4.0, 8.0], 2.0))


class RunnerTests(unittest.TestCase):
    def test_every_cell_runs_once_a_round_in_changing_orders(self) -> None:
        order = run_bench.launch_order(["base", "control"], 4)
        rounds = [tuple((name, mode) for index, name, mode in order if index == n) for n in range(4)]
        self.assertTrue(all(len(set(turn)) == 4 for turn in rounds))
        self.assertEqual(len(set(rounds)), 4)

    def test_processor_time_and_load(self) -> None:
        self.assertEqual(run_bench.cpu_seconds("1:02.50"), 62.5)
        self.assertEqual(run_bench.cpu_seconds("1-01:00:01"), 90001)
        with self.assertRaises(run_bench.Refused):
            run_bench.check_load(-1.0)


if __name__ == "__main__":
    unittest.main()
