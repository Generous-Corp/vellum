#!/usr/bin/env python3
"""Exercise both entry points of the mirror source check in a small Git tree."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/run_mirror_source_tests.py"
PR_ENTRY = {"script": SCRIPT, "isolated": True, "args": ["--pull-request"]}


class MirrorSourceTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, env=self.env, text=True).strip()

    def commit(self, path, text):
        file = self.repo / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GATES_ONLY="mirror-source", PULP_WORKTREES_ROOT=str(self.repo / ".worktrees"))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        (self.repo / "scripts").mkdir()
        for path in (SCRIPT, "scripts/gates.sh"):
            shutil.copy(ROOT / path, self.repo / path)
        (self.repo / ".github").mkdir()
        (self.repo / ".github/CODEOWNERS").touch()
        self.tests = self.repo / "tools/mirror"
        self.tests.mkdir(parents=True)
        (self.tests / "helper.py").write_text("marker = 'new module ran'\n")
        (self.tests / "test_future.py").write_text(
            "import unittest, helper\nclass Test(unittest.TestCase):\n"
            "    def test_new(self): print(helper.marker)\n")
        self.commit("tools/mirror/test_definition_respellings.py",
                    "import unittest\nclass Test(unittest.TestCase):\n"
                    "    def test_macro(self): self.fail('undefined macro')\n")
        self.base = self.git("rev-parse", "HEAD")
        self.event = self.repo / ".git/event.json"
        self.event.write_text(json.dumps({"pull_request": {"base": {"sha": self.base}}}))
        self.env.update(GITHUB_EVENT_NAME="pull_request", GITHUB_EVENT_PATH=str(self.event))

    def hosted(self):
        return subprocess.run([sys.executable, "-I", SCRIPT, *PR_ENTRY["args"]],
                              cwd=self.repo, env=self.env, text=True, capture_output=True)

    def local(self):
        return subprocess.run(["bash", "scripts/gates.sh", self.base],
                              cwd=self.repo, env=self.env, text=True, capture_output=True)

    def test_required_job_and_full_mac_discovery_are_both_wired(self):
        lanes = json.loads((ROOT / "scripts/ci_lanes.json").read_text())["lanes"]
        self.assertIn(PR_ENTRY, lanes["release-policy"])
        self.assertIn({"discover": "tools/mirror", "pattern": "test_*.py"}, lanes["release-source"])

    def test_both_routes_catch_the_framework_failure_and_run_new_modules(self):
        self.commit("framework/naïve\nname.cpp", "#if VELLUM_DRAG_TEST_SWITCHES\n#endif\n")
        for result in (self.local(), self.hosted()):
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("undefined macro", output)
            self.assertIn("new module ran", output)

    def test_unrelated_paths_are_ignored(self):
        self.commit("tools/mirror-notes.md", "unrelated")
        for result in (self.local(), self.hosted()):
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("undefined macro", result.stdout + result.stderr)

    def test_mirror_change_runs_even_the_slow_modules(self):
        (self.tests / "test_definition_respellings.py").write_text(
            "import unittest\nclass Test(unittest.TestCase):\n    def test_macro(self): pass\n")
        self.commit("tools/mirror/test_ports_ledger_merge.py", "raise RuntimeError('ledger failure')\n")
        result = self.hosted()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ledger failure", result.stderr + result.stdout)

    def test_framework_runs_package_but_omits_synthetic_ledger_fixtures(self):
        (self.tests / "test_definition_respellings.py").write_text(
            "import unittest\nclass Test(unittest.TestCase):\n    def test_macro(self): pass\n")
        (self.tests / "test_mirror_package.py").write_text(
            "import unittest\nclass Test(unittest.TestCase):\n    def test_package(self): print('package ran')\n")
        self.commit("tools/mirror/test_ports_ledger_merge.py", "raise RuntimeError('ledger failure')\n")
        self.base = self.git("rev-parse", "HEAD")
        self.event.write_text(json.dumps({"pull_request": {"base": {"sha": self.base}}}))
        self.commit("framework/core/view/render.cpp", "example")
        result = self.hosted()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("package ran", result.stdout)

    def test_rename_out_of_framework_counts(self):
        self.commit("framework/file.cpp", "example")
        self.base = self.git("rev-parse", "HEAD")
        self.git("mv", "framework/file.cpp", "moved.cpp")
        self.git("commit", "-qm", "move")
        result = self.local()
        self.assertIn("undefined macro", result.stdout)
        self.assertEqual(result.returncode, 1)

    def test_missing_event_base_or_definition_test_fails(self):
        self.commit("framework/file.cpp", "example")
        self.event.write_text("{}")
        self.assertNotEqual(self.hosted().returncode, 0)
        (self.tests / "test_definition_respellings.py").unlink()
        self.commit("framework/file.cpp", "changed")
        self.assertNotEqual(self.local().returncode, 0)

    def test_queue_does_not_need_a_pull_request_payload(self):
        self.env.update(GITHUB_EVENT_NAME="merge_group")
        self.event.unlink()
        self.assertEqual(self.hosted().returncode, 0)


if __name__ == "__main__":
    unittest.main()
