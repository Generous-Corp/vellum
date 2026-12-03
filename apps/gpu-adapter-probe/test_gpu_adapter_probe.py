"""Run the built vellum-gpu-adapter-probe and judge it the way `vellum diagnose-gpu` does.

The report must parse with vellum_cli's own parser, its exit code must match its
verdict, `vellum --json diagnose-gpu --probe` must accept a pass, and the
--simulate-empty-adapter control must fail. A host with no GPU adapter exits 77
(a skip): the probe reported `unavailable`, which is the correct answer there.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
CLI = REPO / "cli" / "vellum_cli.py"
sys.path.insert(0, str(CLI.parent))
import vellum_cli  # noqa: E402


def run_probe(probe: str, *args: str) -> tuple[dict, int]:
    completed = subprocess.run([probe, *args], capture_output=True, text=True,
                               encoding="utf-8", timeout=120, check=False)
    report = vellum_cli.parse_gpu_probe_report(completed.stdout)
    expected = vellum_cli.GPU_PROBE_EXIT[report["verdict"]]
    if completed.returncode != expected:
        raise SystemExit(f"FAIL: verdict {report['verdict']} but exit {completed.returncode}\n"
                         f"{completed.stdout}{completed.stderr}")
    return report, completed.returncode


def diagnose(probe: str, *args: str) -> dict:
    # Without -I: vellum_cli imports its sibling modules from its own directory.
    env = {key: value for key, value in os.environ.items() if not key.startswith("VELLUM_")}
    completed = subprocess.run(
        [sys.executable, str(CLI), "--json", "diagnose-gpu", "--probe", probe, *args],
        capture_output=True, text=True, encoding="utf-8", timeout=180, check=False, env=env)
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise SystemExit(f"FAIL: vellum diagnose-gpu printed no JSON:\n{completed.stdout}{completed.stderr}") from error


def main() -> int:
    probe = sys.argv[1]
    report, _ = run_probe(probe)
    if report["verdict"] == "unavailable":
        print(f"SKIP: no GPU adapter on this host ({report['reason']})")
        return 77
    if report["verdict"] != "pass":
        raise SystemExit(f"FAIL: probe did not pass on a host with an adapter: {report}")
    if report["swatches_checked"] != 3 or report["swatches_mismatched"] != 0:
        raise SystemExit(f"FAIL: swatches {report}")

    control, code = run_probe(probe, "--simulate-empty-adapter")
    if (control["verdict"], control["reason"], code) != ("fail", "empty-adapter", 1):
        raise SystemExit(f"FAIL: the empty-adapter control did not fail: {control}")

    payload = diagnose(probe)
    if (payload["ok"], payload["status"]) != (True, "ok"):
        raise SystemExit(f"FAIL: vellum diagnose-gpu rejected the probe: {payload}")
    payload = diagnose(probe, "--simulate-empty-adapter")
    if (payload["ok"], payload["status"]) != (False, "gpu_probe_failed"):
        raise SystemExit(f"FAIL: vellum diagnose-gpu passed the control: {payload}")
    print(f"PASS: adapter {report['evidence']['adapter']!r} rendered the probe scene")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
