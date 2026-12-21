#!/usr/bin/env python3
"""Keep local-only skips aligned with required CI commands."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "scripts/gates_ci_coverage.json"
GATES = (ROOT / "scripts/gates.sh").read_text(encoding="utf-8")


def main() -> int:
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    checks = data.get("checks")
    if not isinstance(checks, list) or not checks:
        raise SystemExit("gates CI coverage manifest has no checks")
    seen = set()
    for entry in checks:
        for key in ("gates_check", "ci_check", "workflow", "job", "command"):
            if not isinstance(entry.get(key), str) or not entry[key]:
                raise SystemExit(f"manifest entry lacks {key}: {entry!r}")
        if entry["gates_check"] in seen:
            raise SystemExit(f"duplicate gates check: {entry['gates_check']}")
        seen.add(entry["gates_check"])
        if not re.search(rf"run_or_skip_check\s+{re.escape(entry['gates_check'])}\b", GATES):
            raise SystemExit(f"manifest names gate not run by gates.sh: {entry['gates_check']}")
        workflow = ROOT / entry["workflow"]
        if not workflow.is_file():
            raise SystemExit(f"manifest workflow does not exist: {entry['workflow']}")
        text = workflow.read_text(encoding="utf-8")
        job = re.search(rf"^  {re.escape(entry['job'])}:\s*$", text, re.MULTILINE)
        if not job:
            raise SystemExit(f"manifest names missing workflow job: {entry['workflow']}:{entry['job']}")
        block = text[job.start():]
        next_job = re.search(r"^  [A-Za-z0-9_-]+:\s*$", block[1:], re.MULTILINE)
        if next_job:
            block = block[: next_job.start() + 1]
        if entry["command"] not in GATES:
            raise SystemExit(f"manifest command is absent from gates.sh: {entry['command']}")
        if entry["command"] not in block:
            raise SystemExit(f"workflow command drifted for {entry['gates_check']}: {entry['command']}")
        if entry.get("required") is not True:
            raise SystemExit(f"manifest entry is not confirmed required: {entry['gates_check']}")
    print(f"gates CI coverage parity: {len(checks)} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
