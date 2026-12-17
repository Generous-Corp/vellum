#!/usr/bin/env python3
"""Print the crashing thread of a macOS crash report: its exception, then the
top frames. Reads .ips (JSON) and legacy .crash (text) reports; reports never
raise, so a CI step can call it on anything it collected."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


def _ips_lines(text: str, frames: int) -> list[str]:
    head, _, body = text.partition("\n")
    try:
        report = json.loads(body)
    except ValueError:
        report = json.loads(text)  # a single JSON document
        head = ""
    lines = []
    try:
        meta = json.loads(head) if head.strip() else {}
    except ValueError:
        meta = {}
    lines.append(f"process: {report.get('procName') or meta.get('app_name', '?')}"
                 f" pid {report.get('pid', '?')}  captured: {report.get('captureTime', meta.get('timestamp', '?'))}")
    exc = report.get("exception", {})
    term = report.get("termination", {})
    lines.append(f"exception: {exc.get('type', '?')} {exc.get('signal', '')} {exc.get('codes', '')}".rstrip())
    if term:
        lines.append(f"termination: {term.get('indicator', '')} {term.get('namespace', '')}".rstrip())
    for key in ("asi", "lastExceptionBacktrace"):
        if report.get(key):
            lines.append(f"{key}: {json.dumps(report[key])[:400]}")
    threads = report.get("threads", [])
    index = report.get("faultingThread")
    if not isinstance(index, int) or not 0 <= index < len(threads):
        index = next((i for i, t in enumerate(threads) if t.get("triggered")), None)
    if index is None:
        lines.append("no faulting thread recorded")
        return lines
    thread = threads[index]
    images = report.get("usedImages", [])
    lines.append(f"crashing thread {index}" + (f" ({thread['queue']})" if thread.get("queue") else ""))
    for n, frame in enumerate(thread.get("frames", [])[:frames]):
        image = images[frame["imageIndex"]] if isinstance(frame.get("imageIndex"), int) and frame["imageIndex"] < len(images) else {}
        name = image.get("name", "?")
        symbol = frame.get("symbol")
        where = f"{symbol} + {frame.get('symbolLocation', 0)}" if symbol else f"offset {frame.get('imageOffset', '?')}"
        source = f" ({frame['sourceFile']}:{frame['sourceLine']})" if frame.get("sourceFile") else ""
        lines.append(f"{n:>3}  {name}  {where}{source}")
    return lines


def _crash_lines(text: str, frames: int) -> list[str]:
    lines = []
    for key in ("Process:", "Exception Type:", "Exception Codes:", "Termination Reason:", "Crashed Thread:"):
        match = re.search(rf"^{re.escape(key)}.*$", text, re.M)
        if match:
            lines.append(match.group(0))
    match = re.search(r"^Thread \d+ Crashed.*?:\n((?:.+\n)+)", text, re.M)
    if match:
        lines.append("crashing thread")
        lines.extend(match.group(1).splitlines()[:frames])
    else:
        lines.append("no crashing thread section found")
    return lines


def summarize(path: Path, frames: int = 15) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        lines = _ips_lines(text, frames) if path.suffix == ".ips" else _crash_lines(text, frames)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        lines = [f"could not parse {path.name}: {error}"]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--frames", type=int, default=15)
    args = parser.parse_args(argv)
    print(summarize(args.report, args.frames))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
