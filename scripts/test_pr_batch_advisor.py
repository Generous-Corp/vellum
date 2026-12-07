#!/usr/bin/env python3
"""Exercise the batching advisor and the tracked hook in local Git repos."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADVISOR = ROOT / "scripts/pr_batch_advisor.py"
HOOK = ROOT / ".githooks/pre-push"


class BatchAdvisorTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.env.pop("VELLUM_SKIP_PR_BATCH_ADVICE", None)
        self.git("init", "-qb", "main")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        self.commit("README.md")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.log = self.repo / ".git/pr-batch-advice.jsonl"

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, check=check,
            capture_output=True, text=True,
        )

    def commit(self, path: str) -> None:
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(path + "\n", encoding="utf-8")
        self.git("add", "--", path)
        self.git("commit", "-qm", f"touch {path}")

    def branch(self, name: str, path: str, base: str = "main") -> None:
        self.git("checkout", "-qb", name, base)
        self.commit(path)

    def run_advisor(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(ADVISOR)], cwd=self.repo, env=self.env,
            capture_output=True, text=True,
        )

    def entries(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_contained_branch_is_logged_once_per_advice(self) -> None:
        self.branch("feature/a", "framework/core/view/a.cpp")
        self.branch("feature/b", "framework/core/view/b.cpp", "feature/a")
        for _ in range(2):
            result = self.run_advisor()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("already contained", result.stderr)
        entries = self.entries()
        self.assertEqual(len(entries), 2)
        for entry in entries:
            self.assertRegex(entry.pop("ts"), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            self.assertEqual(entry, {
                "branch": "feature/b", "suggested_partners": ["feature/a"], "area": "framework",
            })

    def test_same_area_without_shared_work(self) -> None:
        cases = [
            ("framework/core/view/a.cpp", "framework/core/render/b.cpp", "framework"),
            ("gpu-runtime/src/a.cpp", "gpu-runtime/include/b.hpp", "gpu-runtime"),
            ("cmake/skia_dawn_provider.cpp", "scripts/provider_exports.py", "provider"),
            ("scripts/ci_lanes.json", "tools/ci/rmlui_link_check.py", "scripts/ci"),
            ("tools/framework-tests/a.cpp", "tools/framework-tests/b.cpp", "tools/framework-tests"),
            ("scripts/release_request.py", "scripts/version_at_land.py", "release"),
            ("packages/vellum-design-ir/a.js", "fixtures/design-ir/b.json", "design-schema-compiler"),
        ]
        for index, (left, right, area) in enumerate(cases):
            with self.subTest(area=area):
                partner = f"feature/a-{index}"
                self.branch(partner, left)
                self.branch(f"feature/b-{index}", right)
                result = self.run_advisor()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"same area ({area})", result.stderr)
                self.assertEqual(self.entries()[-1]["suggested_partners"], [partner])
                self.assertEqual(self.entries()[-1]["area"], area)
                self.assertEqual(len(self.entries()), index + 1)

    def test_unrelated_branches_and_evidence_write_nothing(self) -> None:
        self.branch("feature/docs", "docs/guide.md")
        self.commit("provenance/pulp-observatory/events/example-a.yaml")
        self.branch("feature/core", "framework/core/view/a.cpp")
        self.commit("provenance/pulp-observatory/events/example-b.yaml")
        result = self.run_advisor()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(self.entries(), [])

    def test_unwritable_log_preserves_advice(self) -> None:
        self.log.mkdir()
        self.branch("feature/a", "framework/core/view/a.cpp")
        self.branch("feature/b", "framework/core/view/b.cpp")
        result = self.run_advisor()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("feature/a", result.stderr)

    def install_hook(self) -> None:
        dest = self.repo / ".githooks/pre-push"
        dest.parent.mkdir()
        shutil.copy2(HOOK, dest)
        self.git("config", "core.hooksPath", ".githooks")

    def local_remote(self, name: str) -> str:
        remote = self.repo.parent / f"{name}.git"
        self.git("init", "-q", "--bare", str(remote))
        return str(remote)

    def test_hook_advises_for_the_branch_being_pushed(self) -> None:
        self.install_hook()
        scripts = self.repo / "scripts"
        scripts.mkdir()
        (scripts / ADVISOR.name).symlink_to(ADVISOR)
        self.branch("feature/a", "gpu-runtime/src/a.cpp")
        self.branch("feature/b", "gpu-runtime/src/b.cpp")
        self.git("checkout", "-q", "main")
        self.env["VELLUM_SKIP_PR_BATCH_ADVICE"] = "1"
        skipped = self.git("push", self.local_remote("skipped"), "feature/b")
        self.assertNotIn("pr-batching", skipped.stderr)
        self.assertEqual(self.entries(), [])
        self.env.pop("VELLUM_SKIP_PR_BATCH_ADVICE")
        pushed = self.git("push", self.local_remote("enabled"), "feature/b")
        self.assertIn("feature/a", pushed.stderr)
        self.assertEqual(self.entries()[0]["branch"], "feature/b")

        self.git("checkout", "-q", "feature/b")
        pushed_head = self.git("push", self.local_remote("head"), "HEAD:refs/heads/feature/b")
        self.assertIn("feature/a", pushed_head.stderr)
        self.assertEqual([entry["branch"] for entry in self.entries()], ["feature/b", "feature/b"])

    def test_hook_ignores_advisor_crash_and_push_reaches_remote(self) -> None:
        self.install_hook()
        advisor = self.repo / "scripts/pr_batch_advisor.py"
        advisor.parent.mkdir()
        advisor.write_text(
            'import sys\nprint("injected advisor crash", file=sys.stderr)\nsys.exit(42)\n',
            encoding="utf-8",
        )
        remote = self.local_remote("crash")
        pushed = self.git("push", remote, "main", check=False)
        self.assertIn("injected advisor crash", pushed.stderr)
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        self.assertEqual(
            self.git("--git-dir", remote, "rev-parse", "refs/heads/main").stdout,
            self.git("rev-parse", "HEAD").stdout,
        )


if __name__ == "__main__":
    unittest.main()
