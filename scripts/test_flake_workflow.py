#!/usr/bin/env python3
"""The gpu-macos.yml wiring of the flake judgement, run as written with a stub ctest.

The suite always controls the gate. Failed output is uploaded for the separate
main-only shadow judge, and capture failures never rewrite the ctest result.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/gpu-macos.yml"
JOB = "gpu-macos-arm64"
TESTS = "Run native, capture, and sterile-consumer tests"
PREPARE = "Prepare flake observation input"
SELF_TEST = "Capture the native GPU self-test"
MARKER = "vellum-flake: the full suite begins"
KEEP = "Keep the failed suite for the shadow flake judge"
SHADOW_WORKFLOW = ROOT / ".github/workflows/flake-shadow-judge.yml"
GATE = "steps.classify.outputs.unaffected != 'true' && steps.depth.outputs.cheap != 'true' && steps.reuse.outputs.run_id == ''"

STUB_CTEST = r"""#!/bin/bash
# A stand-in for ctest: -N lists, -R runs the run-first tests, -L picks a split half.
listing=false; label=""; first=false; json=false
for a in "$@"; do
  case "$a" in
    -N) listing=true ;;
    --show-only=json-v1) json=true ;;
    '^gpu$') label=gpu ;;
    '^(pr-fast|slow)$') label=other ;;
  esac
done
prev=""
for a in "$@"; do
  if [ "$prev" = -R ]; then first=true; fi
  prev="$a"
done
if [ "$json" = true ]; then
  if [ -n "${STUB_RUN_SERIAL:-}" ]; then
    echo '{"tests":[{"name":"a","properties":[{"name":"RUN_SERIAL","value":true}]},{"name":"b"}]}'
  else
    echo '{"tests":[{"name":"a"},{"name":"b"}]}'
  fi
  exit 0
fi
if [ "$listing" = true ]; then
  if [ "$first" = true ]; then echo "Total Tests: 3"; exit 0; fi
  case "$label" in
    gpu) printf '  Test  #1: a\nTotal Tests: 1\n' ;;
    other) printf '  Test  #2: b\nTotal Tests: 1\n' ;;
    *) printf '  Test  #1: a\n  Test  #2: b\nTotal Tests: 2\n' ;;
  esac
  exit 0
fi
if [ "$first" = true ]; then exit "${STUB_FIRST:-0}"; fi
case "$label" in
  gpu) echo "gpu output"; exit "${STUB_GPU:-0}" ;;
  other) echo "other output"; exit "${STUB_OTHER:-0}" ;;
esac
cat "${STUB_OUTPUT:-/dev/null}"
echo "stderr line" >&2
exit "${STUB_SERIAL:-0}"
"""


def extract(step: str, workflow: Path = WORKFLOW) -> str:
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "step.sh"
        subprocess.run([sys.executable, "-I", str(ROOT / "scripts/extract_workflow_step.py"), "--workflow",
                        str(workflow), "--job", JOB, "--step", step, "--output", str(out)], check=True)
        return out.read_text(encoding="utf-8")


def run_script(script: str, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "step.sh"
        path.write_text(script, encoding="utf-8")
        return subprocess.run(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", str(path)], cwd=cwd,
                              env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env}, text=True,
                              capture_output=True, check=False)


def steps() -> dict[str, str]:
    text = WORKFLOW.read_text(encoding="utf-8")
    body = text[text.index(f"\n  {JOB}:\n"):]
    body = body[:re.search(r"\n  [A-Za-z0-9_-]+:\n", body[3:]).start() + 3]
    parts = re.split(r"(?m)^      - name: ", body)[1:]
    return {p.splitlines()[0]: p for p in parts}


class WiringTests(unittest.TestCase):
    def test_failed_suite_is_unconditional_and_upload_follows(self) -> None:
        names = list(steps())
        i = names.index(TESTS)
        self.assertEqual(names[i - 1:i + 3], [PREPARE, TESTS, KEEP, SELF_TEST])
        s = steps()
        self.assertIn("\n        id: tests\n", s[TESTS])
        self.assertNotIn("continue-on-error", s[TESTS])
        self.assertNotIn("steps.flake", s[TESTS])
        self.assertIn("refs/remotes/origin/main", s[PREPARE])
        self.assertNotIn("GH_TOKEN", s[PREPARE])
        self.assertIn(f"\n        if: {GATE} && failure() && steps.tests.outcome == 'failure'\n", s[KEEP])
        self.assertIn("\n        continue-on-error: true\n", s[KEEP])
        self.assertIn("uses: actions/upload-artifact@", s[KEEP])
        self.assertNotIn("steps.flake", s[KEEP])
        self.assertNotIn("flake_exoneration.py judge", WORKFLOW.read_text())
        self.assertNotIn("Read the flake policy from the base", WORKFLOW.read_text())
        self.assertNotIn("always()", s[SELF_TEST])

    def test_the_shadow_judge_is_its_own_read_only_workflow(self) -> None:
        text = SHADOW_WORKFLOW.read_text(encoding="utf-8")
        triggers = text[text.index("\non:\n"):text.index("\npermissions:\n")]
        self.assertEqual(triggers.strip(), "on:\n  workflow_run:\n    workflows:\n      - Locked macOS GPU proof\n"
                                           "    types: [completed]")
        self.assertIn("github.event.workflow_run.event == 'merge_group'", text)
        self.assertIn("github.event.workflow_run.conclusion == 'failure'", text)
        self.assertIn("python3 -I scripts/flake_exoneration.py shadow", text)
        perms = text[text.index("\npermissions:\n"):text.index("\nconcurrency:")]
        self.assertNotIn("write", perms)
        quarantine = (ROOT / ".github/workflows/flake-quarantine.yml").read_text(encoding="utf-8")
        self.assertIn("  issues: read\n", quarantine)
        self.assertIn("sweep --repo \"$GITHUB_REPOSITORY\" --dry-run", quarantine)
        self.assertNotIn("workflow_dispatch", quarantine)
        self.assertNotIn("issues: write", quarantine)


class TestsStepTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temp)
        bin_dir = self.temp / "bin"
        bin_dir.mkdir()
        ctest = bin_dir / "ctest"
        ctest.write_text(STUB_CTEST, encoding="utf-8")
        ctest.chmod(ctest.stat().st_mode | stat.S_IEXEC)
        self.path = f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"
        (self.temp / "suite.txt").write_text("1/1 Test #1: x ....***Failed  0.1 sec\n", encoding="utf-8")
        self.script = extract(TESTS)

    def run_tests(self, **env: str) -> tuple[subprocess.CompletedProcess[str], str]:
        if env.pop("BLOCK_CAPTURE", None):
            target = self.temp / "flake/ctest/serial.out"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to("/dev/full")
        result = run_script(self.script, {"PATH": self.path, "RUNNER_TEMP": str(self.temp),
                                          "STUB_OUTPUT": str(self.temp / "suite.txt"),
                                          "CTEST_PARALLEL_SETTING": "off", **env}, ROOT)
        status = self.temp / "flake/ctest/status"
        return result, status.read_text(encoding="utf-8") if status.is_file() else ""

    def test_a_passing_suite_records_a_complete_status(self) -> None:
        result, status = self.run_tests()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(status, "serial 0\ncomplete\n")

    def test_a_failed_suite_keeps_ctests_exit_and_its_output(self) -> None:
        result, status = self.run_tests(STUB_SERIAL="8")
        self.assertEqual(result.returncode, 8)
        self.assertEqual(status, "serial 8\ncomplete\n")
        out = (self.temp / "flake/ctest/serial.out").read_text(encoding="utf-8")
        self.assertIn("***Failed", out)
        self.assertIn("stderr line", out)
        self.assertIn("***Failed", result.stdout)
        self.assertIn(f"Working directory is '{ROOT}'", result.stdout)

    def test_capture_write_failure_does_not_turn_a_passing_ctest_red(self) -> None:
        result, status = self.run_tests(BLOCK_CAPTURE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(status, "serial 0\ncomplete\n")
        self.assertIn("unable to preserve", result.stdout)

    def test_a_run_first_failure_never_completes_the_status(self) -> None:
        result, status = self.run_tests(STUB_FIRST="8")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(status, "")
        # The judge's marker is printed only once the run-first ctest has passed.
        self.assertNotIn(MARKER, result.stdout)

    def test_the_full_suite_marker_follows_the_run_first_and_precedes_the_rest(self) -> None:
        for setting in ("off", "split"):
            with self.subTest(setting):
                result, _ = self.run_tests(CTEST_PARALLEL_SETTING=setting, STUB_SERIAL="8", STUB_OTHER="8")
                self.assertEqual(result.stdout.count(MARKER), 1)
                after = "***Failed" if setting == "off" else "::group::ctest gpu tests"
                self.assertLess(result.stdout.index(MARKER), result.stdout.index(after))

    def test_the_split_suite_records_both_halves(self) -> None:
        result, status = self.run_tests(CTEST_PARALLEL_SETTING="split", STUB_OTHER="8")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(status, "gpu 0\nother 8\ncomplete\n")
        self.assertIn("::error::ctest exited 0 (gpu tests) and 8", result.stdout)

    def test_a_scheduling_constraint_across_the_split_runs_serially(self) -> None:
        result, status = self.run_tests(CTEST_PARALLEL_SETTING="split", STUB_RUN_SERIAL="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(status, "serial 0\ncomplete\n")
        self.assertIn("scheduling constraints cross the split", result.stdout)


if __name__ == "__main__":
    unittest.main()
