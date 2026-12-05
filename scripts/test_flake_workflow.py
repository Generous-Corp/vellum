#!/usr/bin/env python3
"""The gpu-macos.yml wiring of the flake judgement, run as written with a stub ctest.

Each step's `run:` script is extracted with scripts/extract_workflow_step.py
and run under the macOS runner's shell. In shadow mode a failed suite must end
the job exactly as before; only an `enforce` policy read from the base, plus a
judge that excuses the failure, lets the proof continue.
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
POLICY = "Read the flake policy from the base"
JUDGE = "Judge a failed test run against known flakes"
UPLOAD = "Upload the flake verdict"
SELF_TEST = "Capture the native GPU self-test"
KEEP = "Keep the failed suite for the shadow flake judge"
SHADOW_WORKFLOW = ROOT / ".github/workflows/flake-shadow-judge.yml"
GATE = "steps.classify.outputs.unaffected != 'true' && steps.depth.outputs.cheap != 'true' && steps.reuse.outputs.run_id == ''"

STUB_CTEST = r"""#!/bin/bash
# A stand-in for ctest: -N lists, -R runs the run-first tests, -L picks a split half.
listing=false; label=""; first=false
for a in "$@"; do
  case "$a" in
    -N) listing=true ;;
    '^gpu$') label=gpu ;;
    '^(pr-fast|slow)$') label=other ;;
  esac
done
prev=""
for a in "$@"; do
  if [ "$prev" = -R ]; then first=true; fi
  prev="$a"
done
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
    def test_the_judge_follows_the_tests_and_gates_the_self_test(self) -> None:
        names = list(steps())
        i = names.index(TESTS)
        self.assertEqual(names[i - 1:i + 4], [POLICY, TESTS, JUDGE, KEEP, SELF_TEST])

    def test_only_an_enforcing_base_policy_lets_a_failed_suite_continue(self) -> None:
        s = steps()
        self.assertIn("\n        id: tests\n", s[TESTS])
        self.assertIn("\n        continue-on-error: ${{ steps.flake.outputs.mode == 'enforce' }}\n", s[TESTS])
        self.assertIn(f"\n        if: {GATE} && !cancelled() && steps.tests.outcome == 'failure'"
                      " && steps.flake.outputs.mode == 'enforce'\n", s[JUDGE])
        self.assertNotIn("continue-on-error", s[JUDGE])
        self.assertIn("\n        timeout-minutes: 10\n", s[JUDGE])
        self.assertIn(f"\n        if: {GATE} && github.event_name == 'merge_group'\n", s[POLICY])
        self.assertIn("\n        continue-on-error: true\n", s[POLICY])
        self.assertNotIn(UPLOAD, s)
        # The self-test keeps the tests step's condition and its implicit success().
        self.assertNotIn("always()", s[SELF_TEST])
        self.assertNotIn("continue-on-error", s[SELF_TEST])

    def test_in_shadow_the_gate_never_waits_on_the_judge(self) -> None:
        # Shadow is every mode but `enforce`. After a failed suite in shadow the
        # only flake step that runs is the input upload, which cannot fail the
        # job; the judge itself runs in a separate workflow once this run is over.
        s = steps()
        self.assertIn(f"\n        if: {GATE} && failure() && steps.tests.outcome == 'failure'"
                      " && steps.flake.outputs.mode == 'shadow'\n", s[KEEP])
        self.assertIn("\n        continue-on-error: true\n", s[KEEP])
        self.assertIn("uses: actions/upload-artifact@", s[KEEP])
        self.assertIn("name: vellum-flake-input\n", s[KEEP])
        self.assertNotIn("run: |", s[KEEP])
        judging = [name for name, body in s.items() if re.search(r"flake_exoneration\.py\"? judge", body)]
        self.assertEqual(judging, [JUDGE])
        self.assertIn("steps.flake.outputs.mode == 'enforce'", s[JUDGE].splitlines()[4])
        self.assertNotIn("vellum-flake-verdict-${{ github.run_id }}", WORKFLOW.read_text())

    def test_the_shadow_judge_is_its_own_workflow_after_the_proof(self) -> None:
        text = SHADOW_WORKFLOW.read_text(encoding="utf-8")
        triggers = text[text.index("\non:\n"):text.index("\npermissions:\n")]
        self.assertEqual(triggers.strip(), "on:\n  workflow_run:\n    workflows:\n      - Locked macOS GPU proof\n"
                                           "    types: [completed]")
        self.assertIn("github.event.workflow_run.event == 'merge_group'", text)
        self.assertIn("github.event.workflow_run.conclusion == 'failure'", text)
        self.assertIn("python3 -I scripts/flake_exoneration.py shadow", text)
        # Its job is not a context the queue or the proof requires.
        self.assertIn("    name: flake-shadow-judge\n", text)
        for context in ("gpu-macos-arm64", "sterile-consumer"):
            self.assertNotIn(f"name: {context}", text)
        perms = text[text.index("\npermissions:\n"):text.index("\nconcurrency:")]
        self.assertNotIn("write", perms)

    def test_no_step_before_the_judge_carries_a_token(self) -> None:
        for name in (POLICY, TESTS):
            with self.subTest(name):
                self.assertNotIn("GH_TOKEN", steps()[name])
                self.assertNotIn("github.token", steps()[name])

    def test_the_judge_runs_only_code_from_the_base(self) -> None:
        for name in (POLICY, JUDGE):
            with self.subTest(name):
                script = extract(name)
                self.assertNotRegex(script, r"python3 [^\n]*\bscripts/flake_")
        self.assertIn('git show "$base:scripts/$name"', extract(POLICY))
        self.assertIn('git show "$FLAKE_MAIN_SHA:scripts/$name"', extract(JUDGE))
        self.assertNotRegex(SHADOW_WORKFLOW.read_text(encoding="utf-8"), r"ref: (?!main\n)")
        self.assertIn('export PATH="$FLAKE_PATH"', extract(JUDGE))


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
        self.assertIn("***Failed", result.stdout, "the job log still shows the output")
        self.assertIn(f"Working directory is '{ROOT}'", result.stdout,
                      "the suite log must carry its own source-path root")

    def test_a_run_first_failure_never_completes_the_status(self) -> None:
        result, status = self.run_tests(STUB_FIRST="8")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(status, "")

    def test_the_split_suite_records_both_halves(self) -> None:
        result, status = self.run_tests(CTEST_PARALLEL_SETTING="split", STUB_OTHER="8")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(status, "gpu 0\nother 8\ncomplete\n")
        self.assertIn("::error::ctest exited 0 (gpu tests) and 8", result.stdout)


STUBS = {
    # Records its arguments and exits $STUB_VERDICT.
    "flake_exoneration.py": "import json, os, sys\n"
                            "open(os.environ['RUNNER_TEMP'] + '/judge-args.json', 'w').write(json.dumps(sys.argv[1:]))\n"
                            "sys.exit(int(os.environ.get('STUB_VERDICT', '1')))\n",
    "flake_quarantine.py": "import sys\nopen(sys.argv[sys.argv.index('--out') + 1], 'w').write('{}')\n",
    "flake_policy.py": "import os, sys\nsys.exit(int(os.environ.get('STUB_VERIFY', '0')))\n",
    "flake_policy.json": "{}\n",
}


class JudgeStepTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temp)
        self.repo = self.temp / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        for name, text in STUBS.items():
            (self.repo / "scripts" / name).write_text(text, encoding="utf-8")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q", "-b", "main"], cwd=self.repo, check=True)
        subprocess.run([*git, "add", "scripts"], cwd=self.repo, check=True)
        subprocess.run([*git, "commit", "-q", "-m", "base"], cwd=self.repo, check=True)
        self.base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, check=True, text=True,
                                   capture_output=True).stdout.strip()
        # A stale or tampered copy under the runner's temp directory is never run.
        (self.temp / "flake/base").mkdir(parents=True)
        (self.temp / "flake/base/flake_exoneration.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
        (self.temp / "flake/ctest").mkdir()
        (self.temp / "flake/ctest/status").write_text("gpu 0\nother 8\ncomplete\n", encoding="utf-8")
        self.script = extract(JUDGE)

    def run_judge(self, **env: str) -> subprocess.CompletedProcess[str]:
        return run_script(self.script, {"RUNNER_TEMP": str(self.temp), "GITHUB_REPOSITORY": "o/r",
                                        "GITHUB_EVENT_NAME": "merge_group", "GITHUB_SHA": "a" * 40,
                                        "GITHUB_WORKSPACE": "/w", "FLAKE_MAIN_SHA": self.base,
                                        "FLAKE_PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env}, self.repo)

    def judged(self) -> list[str] | None:
        path = self.temp / "judge-args.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def test_the_judge_reads_every_half_of_the_suite_from_the_base(self) -> None:
        result = self.run_judge(FLAKE_READY="true", FLAKE_MODE="enforce", STUB_VERDICT="0")
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.judged()
        self.assertIn(f"gpu={self.temp}/ctest-gpu.out", args)
        self.assertIn(f"other={self.temp}/ctest-other.out", args)
        self.assertEqual(args[args.index("--main-sha") + 1], self.base)

    def test_outside_enforce_the_step_never_passes_a_failure(self) -> None:
        # The step only runs in enforce; should it run otherwise, the failure stands.
        for mode in ("shadow", ""):
            with self.subTest(mode=mode):
                self.assertEqual(self.run_judge(FLAKE_READY="true", FLAKE_MODE=mode, STUB_VERDICT="0").returncode, 1)

    def test_enforce_continues_only_on_an_excusing_verdict_with_verified_evidence(self) -> None:
        ready = {"FLAKE_READY": "true", "FLAKE_MODE": "enforce"}
        self.assertEqual(self.run_judge(**ready, STUB_VERDICT="1").returncode, 1)
        self.assertEqual(self.run_judge(**ready, STUB_VERDICT="0").returncode, 0)
        self.assertEqual(self.run_judge(**ready, STUB_VERDICT="0", STUB_VERIFY="1").returncode, 1)

    def test_an_unjudged_failure_stands(self) -> None:
        self.assertEqual(self.run_judge(FLAKE_MODE="enforce", STUB_VERDICT="0").returncode, 1)
        self.assertIsNone(self.judged())
        missing = self.run_judge(FLAKE_READY="true", FLAKE_MODE="enforce", STUB_VERDICT="0", FLAKE_MAIN_SHA="0" * 40)
        self.assertEqual(missing.returncode, 1)
        (self.temp / "flake/ctest/status").unlink()
        self.assertEqual(self.run_judge(FLAKE_READY="true", FLAKE_MODE="enforce", STUB_VERDICT="0").returncode, 1)


class PolicyStepTests(unittest.TestCase):
    """The mode comes from main's tip, never from the queue entry's own tree."""

    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temp)
        self.repo = self.temp / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        for name in ("flake_exoneration.py", "flake_policy.py", "flake_quarantine.py", "flake_policy.json"):
            shutil.copy(ROOT / "scripts" / name, self.repo / "scripts" / name)
        self.git("init", "-q", "-b", "main")
        self.git("add", "scripts")
        self.git("commit", "-q", "-m", "base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.script = extract(POLICY)

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                               *args], cwd=self.repo, check=True, text=True, capture_output=True).stdout.strip()

    def entry(self, policy: dict) -> str:
        (self.repo / "scripts/flake_policy.json").write_text(json.dumps(policy), encoding="utf-8")
        self.git("commit", "-q", "-am", "queue entry")
        return self.git("rev-parse", "HEAD")

    def outputs(self, sha: str) -> dict[str, str]:
        out = self.temp / "output"
        out.write_text("", encoding="utf-8")
        runner = self.temp / "runner"
        runner.mkdir(exist_ok=True)
        result = run_script(self.script, {"RUNNER_TEMP": str(runner), "GITHUB_OUTPUT": str(out), "GITHUB_SHA": sha,
                                          "GITHUB_REPOSITORY": "o/r", "GITHUB_WORKSPACE": "/w/vellum"}, self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        meta = runner / "flake/meta.json"
        if meta.is_file():
            self.assertEqual(json.loads(meta.read_text(encoding="utf-8"))["workspace"], "/w/vellum")
        return dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines())

    def without_path(self, outputs: dict[str, str]) -> dict[str, str]:
        self.assertTrue(outputs.pop("path"))
        return outputs

    def test_a_queue_entry_that_flips_its_own_policy_is_still_shadow(self) -> None:
        base = self.git("rev-parse", "HEAD")
        sha = self.entry({"schema": "vellum.flake-policy.v1", "mode": "enforce", "shadow_since": None,
                          "confirmed": [], "false_excusals": []})
        self.assertEqual(self.without_path(self.outputs(sha)), {"main_sha": base, "mode": "shadow", "ready": "true"})

    def test_even_an_enforcing_base_stays_shadow_without_a_trusted_producer(self) -> None:
        # The positive control for the test above: the step does read `enforce`.
        import datetime as dt
        now = dt.datetime.now(dt.timezone.utc)
        since = now - dt.timedelta(days=6)
        iso = lambda t: t.replace(microsecond=0).isoformat().replace("+00:00", "Z")  # noqa: E731
        policy = {"schema": "vellum.flake-policy.v1", "mode": "enforce", "shadow_since": iso(since),
                  "confirmed": [{"run_id": 10 + i, "confirming_run_id": 50 + i, "pr": 1, "head_sha": "a" * 40,
                                 "test": "t", "decided_at": iso(since + dt.timedelta(hours=i + 1)),
                                 "confirmed_at": iso(since + dt.timedelta(hours=i + 2))} for i in range(8)],
                  "false_excusals": []}
        base = self.entry(policy)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        (self.repo / "x").write_text("x", encoding="utf-8")
        self.git("add", "x")
        self.git("commit", "-q", "-m", "entry")
        self.assertEqual(self.without_path(self.outputs(self.git("rev-parse", "HEAD"))),
                         {"main_sha": base, "mode": "shadow", "ready": "true"})

    def test_no_base_below_the_entry_judges_nothing(self) -> None:
        self.assertEqual(self.outputs(self.git("rev-parse", "HEAD")), {})

    def test_a_base_without_the_judge_judges_nothing(self) -> None:
        self.git("rm", "-q", "scripts/flake_policy.py")
        self.git("commit", "-q", "-m", "drop")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        (self.repo / "x").write_text("x", encoding="utf-8")
        self.git("add", "x")
        self.git("commit", "-q", "-m", "entry")
        self.assertEqual(self.outputs(self.git("rev-parse", "HEAD")), {})


if __name__ == "__main__":
    unittest.main()
