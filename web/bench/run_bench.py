#!/usr/bin/env python3
"""Run drawing scenes in headless Chrome and write one JSON results file.

README.md defines the numbers and the exit status.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import mimetypes
import os
from pathlib import Path
import platform
import secrets
import shutil
import signal
import socket
from statistics import median
import subprocess
import sys
import tempfile
import threading
from urllib.parse import quote, unquote, urlencode, urlsplit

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
# Any program on this machine can connect. The result of 1800 frames is about 0.1 MB.
MAX_BODY, MAX_REQUESTS, REQUEST_SECONDS = 1 << 20, 32, 30.0
BROWSER_FLAGS = [
    "--use-angle=metal", "--window-size=1400,900", "--force-device-scale-factor=1", "--disable-sync",
    "--enable-precise-memory-info", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
    "--disable-background-networking", "--disable-component-update", "--password-store=basic",
    "--disable-default-apps", "--disable-renderer-backgrounding", "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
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
    listing = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid=,time="],
                             capture_output=True, text=True, check=True).stdout
    rows = [line.split() for line in listing.splitlines()]
    # The group catches helpers that were re-parented, the parent links catch
    # helpers that left the group.
    ours = {root} | {int(pid) for pid, _, group, _ in rows if int(group) == root}
    while children := {int(pid) for pid, parent, _, _ in rows if int(parent) in ours} - ours:
        ours |= children
    return sum(cpu_seconds(used) for pid, _, _, used in rows if int(pid) in ours)


def launch_order(variants: list[str], rounds: int) -> list[tuple[int, str, str]]:
    """Rotate and reverse each round, so no variant always follows the same one."""
    cells = [(name, mode) for mode in MODES for name in variants]
    order = []
    for index in range(rounds):
        shift = (index // 2) % len(cells)
        turn = (cells[shift:] + cells[:shift])[::-1 if index % 2 else 1]
        order.extend((index, name, mode) for name, mode in turn)
    return order


def copy_served_files(variants: dict, copy: Path) -> None:
    """Copy what each variant serves into a folder of its own, reading every source
    folder once. The variant's "sha256" lists the copies, and only those are served, each
    with its type in "kinds"."""
    copied: dict[Path, Path] = {}
    for number, variant in enumerate(variants.values()):
        variant.update(files=copy / str(number), sha256={})
        for prefix, source in (("bench", HERE), ("scene", variant["scene"].parent),
                               ("assets", variant["build"])):
            folder = variant["files"] / prefix
            # The copy itself is left out in case it lies inside the source. Links stay
            # links, and one that leaves its folder is not served.
            shutil.copytree(copied.get(source, source), folder, symlinks=True,
                            ignore=shutil.ignore_patterns(copy.name, "__pycache__"))
            copied.setdefault(source, folder)
            variant["sha256"].update({
                path.relative_to(variant["files"]).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(folder.rglob("*"))
                if path.is_file() and path.resolve().is_relative_to(folder)})
        # Settled here, so that no header is made from what a request says.
        variant["kinds"] = {name: mimetypes.guess_type(name)[0] or "application/octet-stream"
                            for name in variant["sha256"]}


def launch(chrome: str, variant: dict, mode: str, args: argparse.Namespace) -> dict:
    """One fresh browser with its own profile, one scene, one mode."""
    progress = ProofProgress()
    result: dict = {}
    marks: dict[str, float] = {}
    # Any program on this machine can reach the port. Only the browser learns this
    # prefix, from a file in its private profile: others can read its arguments.
    key = secrets.token_urlsafe(32)
    profile = Path(tempfile.mkdtemp(prefix="vellum-bench-"))
    process = None
    slots = threading.BoundedSemaphore(MAX_REQUESTS)

    class Handler(BaseHTTPRequestHandler):
        timeout = REQUEST_SECONDS / 3  # for one read
        log_message = log_error = lambda *unused: None

        def handle(self) -> None:
            if not slots.acquire(blocking=False):
                return
            # A client that sends a byte now and then never meets the read timeout.
            end = threading.Timer(REQUEST_SECONDS, self.hang_up)
            end.start()
            try:
                with contextlib.suppress(OSError):
                    super().handle()
            finally:
                end.cancel()
                slots.release()

        def hang_up(self) -> None:
            with contextlib.suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)

        def route(self) -> str | None:
            prefix, _, path = self.path[1:].partition("/")
            if not secrets.compare_digest(prefix.encode(), key.encode()):
                return None
            progress.request(path)
            return unquote(urlsplit(path).path)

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
            name = self.route()
            if name not in variant["sha256"]:
                return self.reply(404)
            self.reply(200, (variant["files"] / name).read_bytes(), variant["kinds"][name])

        def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
            name = self.route()
            if name not in ("mark", "result"):
                return self.reply(404)
            length = self.headers["content-length"] or ""
            if not length.isdecimal() or int(length) > MAX_BODY:
                return self.reply(413)
            body = json.loads(self.rfile.read(int(length)))
            # Sampled before replying, while the page waits.
            if name == "mark":
                marks[body["at"]] = tree_cpu_seconds(process.pid)
            self.reply(204)
            if name == "result":
                result.update(body)
                progress.deliver()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        query = urlencode({
            "scene": f"../scene/{quote(variant['scene'].name, safe='')}", "assets": f"/{key}/assets/",
            "mode": mode, "delay": variant["delay"], "warmup": args.warmup, "frames": args.frames,
        })
        start = profile / "start.html"
        start.write_text('<meta http-equiv="refresh" content="0;url='
                         f'http://127.0.0.1:{server.server_port}/{key}/bench/page.html?{escape(query)}">')
        process = subprocess.Popen(
            [chrome, *headless_mode_arguments(chrome), *BROWSER_FLAGS, *args.chrome_arg,
             f"--user-data-dir={profile}", start.as_uri()],
            env={"HOME": str(profile), "PATH": "/usr/bin:/bin", "TMPDIR": tempfile.gettempdir()},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            wait_for_proof(progress, process, idle_timeout=90.0, total_timeout=300.0)
            total = tree_cpu_seconds(process.pid)
        finally:
            stop_browser(process, process_group=process.pid)
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(profile, ignore_errors=True)
    if "refused" in result:
        raise Refused(f"{result['refused']} (adapter {json.dumps(result['adapter'])})")
    if "error" in result:
        raise SystemExit(f"the page failed: {result['error']}")
    result["cpuSecondsTotal"] = total
    result["cpuSecondsMeasured"] = marks["end"] - marks["start"]
    return result


def summarize_launch(raw: dict) -> dict:
    times = sorted(raw["times"])
    gpu = raw["gpuTimes"]
    allocations = raw["allocations"]
    return {
        "drawMs": {"median": median(times), "p95": times[math.ceil(0.95 * len(times)) - 1],
                   "worst": times[-1]},
        "cpuSecondsTotal": raw["cpuSecondsTotal"], "cpuSecondsMeasured": raw["cpuSecondsMeasured"],
        "framesShown": raw["shown"], "framesDropped": raw["dropped"],
        "jsBytesPerFrame": sum(allocations) / len(allocations) if allocations else "not available",
        "collectedFrames": raw["collectedFrames"], "firstFrameMs": raw["firstFrameMs"],
        "gpuMs": median(gpu) if gpu else "not available", "intervalMs": raw["intervalMs"],
        "page": {key: raw[key] for key in ("userAgent", "adapter", "crossOriginIsolated")},
    }


def summarize_cell(launches: list[dict]) -> dict:
    """Median over launches, with the range between launches as the spread."""
    rows = [{**{f"draw {key}": value for key, value in one["drawMs"].items()}, **one} for one in launches]
    summary = {}
    for key in [key for key in rows[0] if key not in ("drawMs", "page")]:
        numbers = [row[key] for row in rows if row[key] != "not available"]
        summary[key] = ({"median": median(numbers), "spread": spread(numbers)}
                        if numbers else "not available")
    return summary


def command_output(*command: str) -> str:
    done = subprocess.run(command, capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else "not available"


def measure(args: argparse.Namespace, copy: Path) -> int:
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
    copy_served_files(variants, copy)
    variants["control"] = {**variants["base"], "delay": CONTROL_DELAY_MS}

    trials: dict = {}
    order = launch_order(list(variants), args.rounds)
    for number, (index, name, mode) in enumerate(order, 1):
        load = check_load(args.max_load)
        raw = launch(chrome, variants[name], mode, args)
        trial = summarize_launch(raw)
        trials.setdefault((name, mode), []).append(trial)
        print(f"{number}/{len(order)} round {index + 1} {name} {mode}: "
              f"draw {trial['drawMs']['median']:.3f} ms, load {load:.1f}", flush=True)

    load_after = check_load(args.max_load)
    # Only steady mode holds the processor clock still enough to judge draw time.
    steady = {name: [one["drawMs"]["median"] for one in trials[name, "steady"]] for name in variants}
    verdicts = {f"{name} steady": verdict(steady["base"], steady[name]) for name in variants if name != "base"}
    valid = control_is_valid(steady["base"], steady["control"], CONTROL_DELAY_MS)
    results = {
        "valid": valid,
        "control": {"delayMs": CONTROL_DELAY_MS, **verdicts["control steady"]},
        "verdicts": verdicts,
        "summary": {f"{name} {mode}": summarize_cell(cell) for (name, mode), cell in trials.items()},
        "launches": {f"{name} {mode}": cell for (name, mode), cell in trials.items()},
        "settings": {"rounds": args.rounds, "warmup": args.warmup, "frames": args.frames,
                     "maxLoad": args.max_load, "extraChromeArgs": args.chrome_arg},
        "browser": command_output(chrome, "--version"),
        "machine": {"model": command_output("sysctl", "-n", "hw.model"),
                    "chip": command_output("sysctl", "-n", "machdep.cpu.brand_string"),
                    "cores": os.cpu_count(), "system": platform.platform()},
        "load": {"before": load_before, "after": load_after},
        "sha256": {name: variant["sha256"] for name, variant in variants.items()},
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
    for name, default in (("--rounds", 6), ("--warmup", 60), ("--frames", 300)):
        parser.add_argument(name, type=int, default=default)
    parser.add_argument("--max-load", type=float, default=28.0)
    parser.add_argument("--chrome-arg", action="append", default=[])
    args = parser.parse_args(argv)
    if args.rounds < MIN_ROUNDS or not 1 <= args.frames <= MAX_FRAMES or not 0 <= args.warmup <= MAX_FRAMES:
        parser.error(f"needs {MIN_ROUNDS} rounds, and frames and a warm-up of at most {MAX_FRAMES}")
    names = ["base", "control", *(name for name, _, _ in args.variant)]
    if len(names) != len(set(names)):
        parser.error("two variants have the same name (base and control are taken)")
    return args


def main() -> int:
    # Unwinding on SIGTERM runs the cleanup that stops the browser.
    signal.signal(signal.SIGTERM, lambda number, _: sys.exit(128 + number))
    try:
        # Launches are served from this copy only, so an edit during the run
        # changes neither what is measured nor the published digests.
        with tempfile.TemporaryDirectory(prefix="vellum-bench-files-") as copy:
            return measure(parse(), Path(copy).resolve())
    except (Refused, ProofTimeout) as stop:
        refused = isinstance(stop, Refused)
        print(f"refused: {stop}" if refused else stop, file=sys.stderr)
        return 2 if refused else 1


if __name__ == "__main__":
    raise SystemExit(main())
