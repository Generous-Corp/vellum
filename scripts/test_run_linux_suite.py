#!/usr/bin/env python3
"""The Linux suite runs every registered test and refuses a quiet skip."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import run_linux_suite as suite  # noqa: E402

NESTED = "vellum.install-consumer-nested-libdir"
SKIPS = "vellum.framework.wgsl-validate-accepts-valid"

# Stands in for ctest: `status` gives each test's result and `labels` its
# labels, and it applies the label and name filters the way ctest does.
FAKE_CTEST = r'''#!/usr/bin/env python3
import json, os, re, sys
state = json.loads(os.environ["FAKE_CTEST"])
args = sys.argv[1:]
if "--show-only=json-v1" in args:
    print(json.dumps({"tests": [{"name": n, "properties": [{"name": "LABELS", "value": l}]}
                                for n, l in state["labels"].items()]}))
    sys.exit(0)
def value(flag):
    return args[args.index(flag) + 1] if flag in args else None
def has(pattern, labels):
    return any(re.search(pattern, label) for label in labels)
chosen = [n for n, labels in state["labels"].items()
          if (not value("-L") or has(value("-L"), labels))
          and not (value("-LE") and has(value("-LE"), labels))
          and not (value("-E") and re.search(value("-E"), n))
          and n not in state["lost"]]
with open(value("--output-junit"), "w") as out:
    out.write("<testsuite>" + "".join(
        f'<testcase name="{n}" status="{state["status"].get(n, "run")}"/>' for n in chosen) + "</testsuite>")
folder = os.path.join(value("--test-dir"), "Testing", "Temporary")
os.makedirs(folder, exist_ok=True)
with open(os.path.join(folder, "LastTest.log"), "w") as out:
    for i, n in enumerate(chosen, 1):
        out.write(f"{i}/{len(chosen)} Testing: {n}\n{state['output'].get(n, '')}\nTest Passed.\n")
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"jobs": value("-j"), "tests": chosen}) + "\n")
sys.exit(8 if any(state["status"].get(n) == "fail" for n in chosen) else 0)
'''


class LinuxSuiteTest(unittest.TestCase):
    LABELS = {"a.unit": ["pr-fast"], "a.plain": [], NESTED: ["slow"], SKIPS: ["framework", "wgsl", "pr-fast"],
              "a.draws": ["framework", "gpu"], "a.host": ["gpu", "linux-host"]}

    def run_suite(self, *arguments: str, status=None, lost=(), output=None) -> tuple[int, list[dict], str]:
        with tempfile.TemporaryDirectory() as temporary:
            tools, log = Path(temporary) / "bin", Path(temporary) / "log"
            tools.mkdir()
            (tools / "ctest").write_text(FAKE_CTEST, encoding="utf-8")
            (tools / "ctest").chmod(0o755)
            state = {"labels": self.LABELS, "status": {SKIPS: "notrun", **(status or {})}, "lost": list(lost),
                     "output": output or {}}
            said = io.StringIO()
            with (mock.patch.dict(os.environ, {
                    "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "FAKE_LOG": str(log),
                    "FAKE_CTEST": json.dumps(state)}),
                    contextlib.redirect_stdout(said), contextlib.redirect_stderr(said)):
                code = suite.main(["--build-dir", temporary, *arguments])
            calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            return code, calls, said.getvalue()

    def test_every_test_runs_and_the_drawing_ones_alone(self) -> None:
        code, calls, said = self.run_suite()
        self.assertEqual(code, 0, said)
        self.assertEqual([call["tests"] for call in calls],
                         [["a.unit", "a.plain", NESTED, SKIPS], ["a.draws"]])
        self.assertEqual(calls[1]["jobs"], "1")
        self.assertIn(f"not tested on Linux: {SKIPS}: {suite.NO_NULL_ADAPTER}", said)

    def test_a_failure_in_either_part_fails_and_both_parts_run(self) -> None:
        for name in ("a.unit", "a.draws"):
            with self.subTest(name):
                code, calls, _ = self.run_suite(status={name: "fail"})
                self.assertEqual((code, len(calls)), (1, 2))

    def test_an_unexpected_skip_fails(self) -> None:
        for name in ("a.unit", "a.draws"):
            for status in ("notrun", "disabled"):
                with self.subTest(name=name, status=status):
                    code, _, said = self.run_suite(status={name: status})
                    self.assertEqual(code, 1)
                    self.assertIn(f"::error::{name} was skipped", said)

    def test_what_a_passing_test_could_not_check_is_named(self) -> None:
        line = "NOT TESTED on this software adapter: a cut: no difference"
        for name in ("a.unit", "a.draws"):
            with self.subTest(name):
                code, _, said = self.run_suite(output={name: f"scene 1\n{line}\nNOT TESTED checks: 1"})
                self.assertEqual(code, 0)
                self.assertEqual([x for x in said.splitlines() if "NOT TESTED" in x], [f"  {name}: {line}"])

    def test_an_expected_skip_may_start_to_pass(self) -> None:
        notice = f"::notice::{SKIPS} no longer skips on Linux"
        self.assertNotIn(notice, self.run_suite()[2])
        code, _, said = self.run_suite(status={SKIPS: "run"})
        self.assertEqual(code, 0)
        self.assertIn(notice, said)

    def test_a_registered_test_that_did_not_run_fails(self) -> None:
        code, _, said = self.run_suite(lost=["a.plain"])
        self.assertEqual(code, 1)
        self.assertIn("::error::a.plain is registered but did not run", said)

    def test_a_test_left_out_is_named_and_must_exist(self) -> None:
        code, calls, said = self.run_suite("--without", NESTED)
        self.assertEqual(code, 0, said)
        self.assertNotIn(NESTED, calls[0]["tests"])
        self.assertIn(f"Left out of this run: {NESTED}", said)
        self.assertEqual(self.run_suite("--without", "a.typo")[0], 2)


class LinuxSuiteWorkflowTest(unittest.TestCase):
    """When each architecture runs the suite, and what a pull request leaves out."""

    def setUp(self) -> None:
        text = (ROOT / ".github/workflows/linux.yml").read_text(encoding="utf-8")
        self.workflow = yaml.load(text, Loader=yaml.BaseLoader)

    def test_the_events(self) -> None:
        events = self.workflow["on"]
        self.assertEqual(set(events), {"pull_request", "merge_group", "schedule", "workflow_dispatch"})
        self.assertEqual(events["pull_request"]["branches"], ["main"])
        self.assertEqual(events["merge_group"], {"branches": ["main"]})
        # Only evidence nothing here reads may leave the run out.
        self.assertEqual(events["pull_request"]["paths-ignore"], [
            "provenance/pulp-observatory/cursor.json", "provenance/pulp-observatory/reports/*",
            "provenance/pulp-observatory/events/*.yaml"])
        jobs = self.workflow["jobs"]
        self.assertNotIn("if", jobs["linux"])
        self.assertEqual(jobs["linux-arm64"]["if"], "github.event_name != 'pull_request'")

    def test_both_jobs_run_the_suite_on_a_display(self) -> None:
        for job, build, without in (
                ("linux", "build-linux", ' ${{ github.event_name == \'pull_request\' && '
                                         f"'--without {NESTED}' || '' }}}}"),
                ("linux-arm64", "build-linux-arm64", "")):
            with self.subTest(job):
                steps = [s for s in self.workflow["jobs"][job]["steps"] if s.get("name") == "Test"]
                self.assertEqual(len(steps), 1)
                self.assertEqual(set(steps[0]), {"name", "run"})
                self.assertEqual(steps[0]["run"].strip(),
                                 'xvfb-run -a -s "-screen 0 1280x1024x24 -noreset" dbus-run-session -- '
                                 "python3 -I scripts/run_linux_suite.py "
                                 f"--build-dir {build}{without}")

    def test_only_packing_the_sdk_waits_for_the_nightly(self) -> None:
        # A failure in the suite must not hide the host tests.
        built = "${{ !cancelled() && steps.build.outcome == 'success' }}"
        conditions = {(job, step["name"]): step["if"] for job, body in self.workflow["jobs"].items()
                      for step in body.get("steps", []) if "if" in step}
        self.assertEqual(conditions, {
            ("linux-arm64", "Build and validate the installed Linux ARM64 SDK smoke"):
                "github.event_name != 'merge_group'",
            ("linux", "Test Linux hosts"): built, ("linux-arm64", "Test Linux hosts"): built})
        for job in ("linux", "linux-arm64"):
            self.assertEqual([s["name"] for s in self.workflow["jobs"][job]["steps"] if s.get("id") == "build"],
                             ["Build"])
        for body in self.workflow["jobs"].values():
            self.assertNotIn("continue-on-error", body)


if __name__ == "__main__":
    unittest.main()
