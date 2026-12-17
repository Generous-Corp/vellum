#!/usr/bin/env python3
"""Exercise authored text and pointer/keyboard controls in the native host."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main() -> int:
    if len(sys.argv) != 4:
        raise SystemExit("usage: test_text_semantics.py HOST SOURCE_ROOT NODE")
    host = Path(sys.argv[1]).resolve()
    source = Path(sys.argv[2]).resolve()
    node = Path(sys.argv[3]).resolve()
    sys.path.insert(0, str(source / "cli"))
    from vellum_native_backend import scenario_arguments  # noqa: PLC0415

    scenario = "web/tests/fixtures/text-semantics-scenario.json"
    arguments, name = scenario_arguments({"root": source}, scenario)
    if name != "browser text selection, IME, and accessibility":
        raise SystemExit(f"unexpected parity scenario: {name}")
    with tempfile.TemporaryDirectory(prefix="vellum-native-text-") as temporary:
        bundle = Path(temporary) / "app.js"
        environment = dict(os.environ)
        environment["VELLUM_BUILD_FORMAT"] = "iife"
        subprocess.run([
            str(node),
            str(source / "packages/vellum-ui/scripts/build-project.mjs"),
            str(source / "web/tests/fixtures/text-semantics-app.tsx"),
            str(bundle),
        ], env=environment, check=True)
        completed = subprocess.run(
            [str(host), "--bundle", str(bundle), "--self-test", *arguments],
            text=True, capture_output=True, check=False,
        )
        if completed.returncode or "text_inputs=1" not in completed.stdout:
            raise SystemExit(
                "native text/IME/accessibility parity proof failed:\n"
                f"{completed.stdout}\n{completed.stderr}"
            )
        print(completed.stdout.strip())
        automation_bundle = Path(temporary) / "key-drag.js"
        subprocess.run([
            str(node),
            str(source / "packages/vellum-ui/scripts/build-project.mjs"),
            str(source / "apps/app-host/fixtures/key-drag.tsx"),
            str(automation_bundle),
        ], env=environment, check=True)
        subprocess.run([
            str(host), "--bundle", str(automation_bundle), "--self-test",
            "--key-down", "instrument", "z", "--assert-text", "status", "held z",
            "--key-up", "instrument", "z", "--assert-text", "status", "released z",
            "--drag", "knob", "12", "9", "--assert-text", "status", "dragged 12,9",
        ], check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
