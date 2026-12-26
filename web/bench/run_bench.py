#!/usr/bin/env python3
"""Run drawing scenes in headless Chrome and write one JSON results file.

Exit status: 0 measured, 1 the run failed or its control was not seen,
2 refused (software adapter, a scene that does not paint every frame or a busy
machine).
"""

from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import mimetypes
import os
from pathlib import Path
import platform
import signal
from statistics import median
import subprocess
import sys
import tempfile
import threading
from urllib.parse import unquote, urlencode, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tests"))
from run_text_semantics_browser import (  # noqa: E402
    ProofProgress, ProofTimeout, headless_mode_arguments, select_chrome, stop_browser,
    wait_for_proof,
)
from verdict import control_is_valid, spread, verdict  # noqa: E402

MODES = ("steady", "paced")
CONTROL_DELAY_MS = 2.0
MIN_ROUNDS = 5
# The page is silent while it warms up and while it measures, and a launch is
# given up after 90 s of silence. This many frames take 30 s at 60 Hz.
MAX_FRAMES = 1800
BROWSER_FLAGS = [
    "--use-angle=metal", "--window-size=1400,900", "--force-device-scale-factor=1",
    "--enable-precise-memory-info", "--no-first-run", "--no-default-browser-check",
    "--disable-background-networking", "--disable-component-update", "--disable-sync",
    "--disable-extensions", "--disable-default-apps", "--disable-renderer-backgrounding",
    "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
    "--password-store=basic",
]


class Refused(Exception):
    pass


def check_load(limit: float) -> float:
    load = os.getloadavg()[0]
    if load > limit:
        raise Refused(f"machine load {load:.1f} is above the limit of {limit:g}")
    return load


def cpu_seconds(text: str) -> float:
    """Parse ps cputime: [[days-]hours:]minutes:seconds."""
    days, _, clock = text.rpartition("-")
    total = 0.0
    for part in clock.split(":"):
        total = total * 60 + float(part)
    return total + 86400 * int(days or 0)


def tree_cpu_seconds(root: int) -> float:
    """Processor time used so far by `root` and everything it started."""
    listing = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid=,time="],
                             capture_output=True, text=True, check=True).stdout
    rows = [line.split() for line in listing.splitlines()]
    # The group catches helpers that were re-parented, the parent links catch
    # helpers that left the group.
    ours = {root} | {int(pid) for pid, _, group, _ in rows if int(group) == root}
    while True:
        children = {int(pid) for pid, parent, _, _ in rows if int(parent) in ours} - ours
        if not children:
            break
        ours |= children
    return sum(cpu_seconds(used) for pid, _, _, used in rows if int(pid) in ours)


def launch_order(variants: list[str], rounds: int) -> list[tuple[int, str, str]]:
    """Every variant in every mode each round, rotated and reversed between rounds
    so that no variant always runs first or always follows the same neighbour."""
    cells = [(name, mode) for mode in MODES for name in variants]
    order = []
    for index in range(rounds):
        shift = (index // 2) % len(cells)
        turn = cells[shift:] + cells[:shift]
        if index % 2:
            turn.reverse()
        order.extend((index, name, mode) for name, mode in turn)
    return order


def launch(chrome: str, variant: dict, mode: str, args: argparse.Namespace) -> dict:
    """One fresh browser with its own profile, one scene, one mode."""
    progress = ProofProgress()
    result: dict = {}
    marks: dict[str, float] = {}
    served: dict[str, str] = {}
    roots = {"bench": HERE, "scene": variant["scene"].parent, "assets": variant["build"]}
    process = None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *unused: object) -> None:
            pass

        def reply(self, status: int, body: bytes = b"", kind: str = "text/plain") -> None:
            self.send_response(status)
            # Isolation is what gives the page a fine-grained clock.
            self.send_header("cross-origin-opener-policy", "same-origin")
            self.send_header("cross-origin-embedder-policy", "require-corp")
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
            progress.request(self.path)
            prefix, _, name = unquote(urlsplit(self.path).path).lstrip("/").partition("/")
            root = roots.get(prefix)
            path = (root / name).resolve() if root else None
            if path is None or not path.is_file() or not path.is_relative_to(root):
                return self.reply(404)
            data = path.read_bytes()
            key, digest = f"{prefix}/{name}", hashlib.sha256(data).hexdigest()
            if served.setdefault(key, digest) != digest:
                served[key] = "changed during a launch"
            kind = {".mjs": "text/javascript", ".js": "text/javascript",
                    ".wasm": "application/wasm"}.get(path.suffix)
            self.reply(200, data, kind or mimetypes.guess_type(name)[0] or "application/octet-stream")

        def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
            progress.request(self.path)
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            # Sampled before replying, while the page waits.
            if self.path == "/mark":
                marks[body["at"]] = tree_cpu_seconds(process.pid)
            self.reply(204)
            if self.path == "/result":
                result.update(body)
                progress.deliver()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(prefix="vellum-bench-", ignore_cleanup_errors=True) as profile:
            query = urlencode({
                "scene": f"/scene/{variant['scene'].name}", "assets": "/assets/",
                "mode": mode, "delay": variant["delay"],
                "warmup": args.warmup, "frames": args.frames,
            })
            process = subprocess.Popen(
                [chrome, *headless_mode_arguments(chrome), *BROWSER_FLAGS, *args.chrome_arg,
                 f"--user-data-dir={profile}",
                 f"http://127.0.0.1:{server.server_port}/bench/page.html?{query}"],
                # Nothing from the caller's environment reaches the browser.
                env={"HOME": profile, "PATH": "/usr/bin:/bin", "TMPDIR": tempfile.gettempdir()},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                wait_for_proof(progress, process, idle_timeout=90.0, total_timeout=300.0)
                total = tree_cpu_seconds(process.pid)
            finally:
                stop_browser(process, process_group=process.pid)
    finally:
        server.shutdown()
        server.server_close()
    if "changed during a launch" in served.values():
        raise SystemExit("a served file changed during a launch")
    if "refused" in result:
        raise Refused(f"{result['refused']} (adapter {json.dumps(result['adapter'])})")
    if "error" in result:
        raise SystemExit(f"the page failed: {result['error']}")
    result["cpuSecondsTotal"] = total
    result["cpuSecondsMeasured"] = marks["end"] - marks["start"]
    result["files"] = served
    return result


def summarize_launch(raw: dict) -> dict:
    times = sorted(raw["times"])
    gpu = raw["gpuTimes"]
    allocations = raw["allocations"]
    return {
        "drawMs": {"median": median(times), "p95": times[math.ceil(0.95 * len(times)) - 1],
                   "worst": times[-1]},
        "cpuSecondsTotal": raw["cpuSecondsTotal"],
        "cpuSecondsMeasured": raw["cpuSecondsMeasured"],
        "framesShown": raw["shown"],
        "framesDropped": raw["dropped"],
        "jsBytesPerFrame": sum(allocations) / len(allocations) if allocations else "not available",
        "collectedFrames": raw["collectedFrames"],
        "firstFrameMs": raw["firstFrameMs"],
        "gpuMs": median(gpu) if gpu else "not available",
        "intervalMs": raw["intervalMs"],
    }


def summarize_cell(launches: list[dict]) -> dict:
    """Median over launches, with the range between launches as the spread."""
    summary = {}
    columns = {f"draw {key}": [one["drawMs"][key] for one in launches]
               for key in ("median", "p95", "worst")}
    for key in launches[0]:
        if key != "drawMs":
            columns[key] = [one[key] for one in launches]
    for key, values in columns.items():
        numbers = [value for value in values if value != "not available"]
        summary[key] = ({"median": median(numbers), "spread": spread(numbers)}
                        if numbers else "not available")
    return summary


def judge(trials: dict, names: list[str], control: str) -> tuple[dict, bool]:
    medians = {cell: [one["drawMs"]["median"] for one in launches]
               for cell, launches in trials.items()}
    # Only steady mode holds the processor clock still enough to judge draw time.
    verdicts = {f"{name} steady": verdict(medians[names[0], "steady"], medians[name, "steady"])
                for name in names[1:]}
    valid = control_is_valid(medians[names[0], "steady"], medians[control, "steady"],
                             CONTROL_DELAY_MS)
    return verdicts, valid


def command_output(*command: str) -> str:
    done = subprocess.run(command, capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else "not available"


def measure(args: argparse.Namespace) -> int:
    # An older results file must not pass for this run's, however the run ends.
    if not args.out.parent.is_dir():
        raise SystemExit(f"--out: no such folder: {args.out.parent}")
    args.out.unlink(missing_ok=True)
    load_before = check_load(args.max_load)
    chrome = select_chrome()
    variants = {}
    for name, scene, build in [("base", args.scene, args.build), *args.variant]:
        variants[name] = {"scene": Path(scene).resolve(), "build": Path(build).resolve(), "delay": 0}
        if not variants[name]["scene"].is_file() or not variants[name]["build"].is_dir():
            raise SystemExit(f"variant {name}: missing scene file or build folder")
    variants["control"] = {**variants["base"], "delay": CONTROL_DELAY_MS}

    trials: dict = {}
    files: dict = {}
    order = launch_order(list(variants), args.rounds)
    for number, (index, name, mode) in enumerate(order, 1):
        load = check_load(args.max_load)
        raw = launch(chrome, variants[name], mode, args)
        trial = summarize_launch(raw)
        trials.setdefault((name, mode), []).append(trial)
        recorded = files.setdefault(name, {})
        for path, digest in raw["files"].items():
            if digest == "changed during a launch":
                raise SystemExit(f"variant {name}: {path} changed during a launch")
            if recorded.setdefault(path, digest) != digest:
                raise SystemExit(f"variant {name}: {path} changed during the run")
        print(f"{number}/{len(order)} round {index + 1} {name} {mode}: "
              f"draw {trial['drawMs']['median']:.3f} ms, load {load:.1f}", flush=True)

    # The last launch ran under this load too.
    load_after = check_load(args.max_load)
    names = [name for name in variants if name != "control"] + ["control"]
    verdicts, valid = judge(trials, names, "control")
    results = {
        "valid": valid,
        "control": {"delayMs": CONTROL_DELAY_MS, **verdicts["control steady"]},
        "verdicts": verdicts,
        "summary": {f"{name} {mode}": summarize_cell(cell) for (name, mode), cell in trials.items()},
        "launches": {f"{name} {mode}": cell for (name, mode), cell in trials.items()},
        "settings": {"rounds": args.rounds, "warmup": args.warmup, "frames": args.frames,
                     "maxLoad": args.max_load, "extraChromeArgs": args.chrome_arg},
        "browser": command_output(chrome, "--version"),
        "userAgent": raw["userAgent"],
        "adapter": raw["adapter"],
        "crossOriginIsolated": raw["crossOriginIsolated"],
        "machine": {"model": command_output("sysctl", "-n", "hw.model"),
                    "chip": command_output("sysctl", "-n", "machdep.cpu.brand_string"),
                    "cores": os.cpu_count(), "system": platform.platform()},
        "load": {"before": load_before, "after": load_after},
        "sha256": files,
    }
    args.out.write_text(json.dumps(results, indent=1) + "\n")
    control = results["control"]
    print(f"control: {control['outcome']}, {control['difference']:+.3f} ms "
          f"(spread {control['spread']:.3f}); wrote {args.out}")
    if not valid:
        print("invalid run: the delayed control did not read slower by its delay", file=sys.stderr)
    return 0 if valid else 1


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", required=True, help="folder holding the built editor module")
    parser.add_argument("--scene", default=str(HERE / "scenes" / "editor.mjs"))
    parser.add_argument("--variant", nargs=3, action="append", default=[],
                        metavar=("NAME", "SCENE", "BUILD"), help="another scene or build to compare")
    parser.add_argument("--out", type=Path, default=Path("results.json"))
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--warmup", type=int, default=60)
    parser.add_argument("--frames", type=int, default=300)
    parser.add_argument("--max-load", type=float, default=28.0)
    parser.add_argument("--chrome-arg", action="append", default=[])
    args = parser.parse_args(argv)
    if args.rounds < MIN_ROUNDS or args.frames < 1 or args.warmup < 0:
        parser.error(f"needs at least {MIN_ROUNDS} rounds, 1 measured frame and no negative warm-up")
    if max(args.frames, args.warmup) > MAX_FRAMES:
        parser.error(f"--frames and --warmup are limited to {MAX_FRAMES}")
    names = [name for name, _, _ in args.variant]
    if {"base", "control"} & set(names):
        parser.error("the variant names base and control are taken")
    if len(names) != len(set(names)):
        parser.error("two variants have the same name")
    return args


def main() -> int:
    # Unwinding on SIGTERM runs the cleanup that stops the browser.
    signal.signal(signal.SIGTERM, lambda number, _: sys.exit(128 + number))
    try:
        return measure(parse())
    except Refused as refusal:
        print(f"refused: {refusal}", file=sys.stderr)
        return 2
    except ProofTimeout as timeout:
        print(timeout, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
