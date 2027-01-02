#!/usr/bin/env python3
"""Run mirror source checks before admission, locally and on pull requests."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
MIRROR = ROOT / "tools/mirror"

# Run new and inexpensive modules by default. These slower fixtures exercise
# mirror tooling on synthetic inputs, so framework-only edits can omit them.
# Changes to the tooling itself get complete discovery, as does the Mac lane.
TOOL_FIXTURES = {
    "test_mirror_provider_export_def", "test_ports_ledger_merge",
    "test_rename_mirror_namespace", "test_retrying_download",
    "test_runtime_source", "test_verify_mirror_inertness",
}


def selected_modules(paths: list[str]) -> list[str]:
    mirror = any(path.startswith("tools/mirror/") for path in paths)
    if not mirror and not any(path.startswith("framework/") for path in paths):
        return []
    names = {path.stem for path in MIRROR.glob("test_*.py")}
    if "test_definition_respellings" not in names:
        raise SystemExit("mirror-source: missing test_definition_respellings")
    if not mirror:
        names -= TOOL_FIXTURES
        if not any(path.startswith("framework/tools/") for path in paths):
            names.discard("test_mirror_platform_targets")
    return sorted(names)


def run(modules: list[str]) -> int:
    failed = False
    for module in modules:
        start = time.monotonic()
        # The mirror modules import sibling helpers by name, as in release-source.
        suite = unittest.TestLoader().discover(str(MIRROR), pattern=module + ".py")
        result = unittest.TextTestRunner().run(suite)
        ok = result.wasSuccessful() and result.testsRun > 0
        failed |= not ok
        print(f"mirror-source: {'PASS' if ok else 'FAIL'} {module} "
              f"({time.monotonic() - start:.3f}s)", flush=True)
    return int(failed)


def main() -> int:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--base")
    mode.add_argument("--pull-request", action="store_true")
    args = parser.parse_args()
    base = args.base
    if args.pull_request:
        # Local gates supply their own merge base. The queue already runs
        # complete discovery on macOS. Use the event base even if main moves.
        if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
            return 0
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        base = event["pull_request"]["base"]["sha"]
        if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", base):
            raise SystemExit("mirror-source: invalid pull request base")
    diff = subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--"], cwd=ROOT)
    modules = selected_modules(os.fsdecode(diff).split("\0"))
    print(f"mirror-source: {len(modules)} modules selected", flush=True)
    return run(modules)


if __name__ == "__main__":
    sys.exit(main())
