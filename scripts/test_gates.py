#!/usr/bin/env python3
"""gates.sh fails on a planted prose violation, passes a clean change, and refuses a dirty tree."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile


# Fixture repositories must not read the developer's git configuration. A
# global tag.gpgsign, for one, turns every bare `git tag` into an annotated tag
# that needs a message; CI runners have no global configuration at all. Every
# git this process starts, in a fixture or in the code under test, inherits this.
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"


SCRIPTS = Path(__file__).resolve().parent
EM_DASH = "—"


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


class GatesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Test")
        (self.repo / "scripts").mkdir()
        for name in ("gates.sh", "prose_lint.py", "crisp_writing_check.py"):
            shutil.copy(SCRIPTS / name, self.repo / "scripts" / name)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "tag", "base")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def commit(self, relative: str, text: str) -> None:
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        git(self.repo, "add", relative)
        git(self.repo, "commit", "-q", "-m", "change")

    def gates(self) -> subprocess.CompletedProcess[str]:
        worktrees = self.repo / ".worktrees"
        env = {**os.environ, "GATES_ONLY": "prose-lint", "PULP_WORKTREES_ROOT": str(worktrees),
               "VELLUM_GATES_CACHE": str(worktrees / ".cache-unused")}
        return subprocess.run(["bash", "scripts/gates.sh", "base"], cwd=self.repo, env=env,
                              capture_output=True, text=True, check=False)

    def test_default_cache_uses_configured_worktree_root(self) -> None:
        self.commit("docs/new.md", "A plain sentence with nothing to flag.\n")
        worktrees = self.repo / ".worktrees"
        env = {**os.environ, "GATES_ONLY": "prose-lint", "PULP_WORKTREES_ROOT": str(worktrees)}
        result = subprocess.run(["bash", "scripts/gates.sh", "base"], cwd=self.repo, env=env,
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((worktrees / "vellum-gates-cache").is_dir())

    def test_nothing_is_created_under_the_temp_dir_or_home_cache(self) -> None:
        self.commit("docs/new.md", "A plain sentence with nothing to flag.\n")
        fake = self.repo / ".fake"
        for name in ("tmp", "home"):
            (fake / name).mkdir(parents=True)
        shim = fake / "bin"
        shim.mkdir()
        real = shutil.which("mktemp")
        (shim / "mktemp").write_text(f'#!/bin/bash\necho "$*" >> "{fake}/mktemp.log"\nexec {real} "$@"\n')
        (shim / "mktemp").chmod(0o755)
        env = {**os.environ, "GATES_ONLY": "prose-lint", "PULP_WORKTREES_ROOT": str(self.repo / ".worktrees"),
               "TMPDIR": str(fake / "tmp"), "HOME": str(fake / "home"), "PATH": f"{shim}:{os.environ['PATH']}"}
        env.pop("VELLUM_GATES_CACHE", None)
        result = subprocess.run(["bash", "scripts/gates.sh", "base"], cwd=self.repo, env=env,
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = (fake / "mktemp.log").read_text().splitlines()
        self.assertTrue(lines)
        root = str(self.repo / ".worktrees")
        for line in lines:
            paths = [word for word in line.split() if not word.startswith("-")]
            self.assertTrue(paths and all(path.startswith(root) for path in paths), line)
        self.assertEqual(list((fake / "tmp").iterdir()), [])
        self.assertFalse((fake / "home" / ".cache").exists())

    def rehearsal(self, stub: str) -> tuple[subprocess.CompletedProcess[str], Path]:
        """Run only the release rehearsal on a release-path change, against a
        stand-in for the planning repository's tool."""
        planning = Path(self.tmp.name).parent / f"{Path(self.tmp.name).name}-planning"
        tool = planning / "vellum-move" / "tools" / "rehearse_tag_pipeline.py"
        tool.parent.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, planning, ignore_errors=True)
        tool.write_text(stub, encoding="utf-8")
        git(self.repo, "tag", "v0.4.1")
        self.commit("scripts/release_request.py", "print('release')\n")
        worktrees = self.repo / ".worktrees"
        env = {**os.environ, "GATES_ONLY": "release-rehearsal", "PULP_WORKTREES_ROOT": str(worktrees),
               "VELLUM_GATES_CACHE": str(worktrees / ".cache-unused"), "PULP_PLANNING_DIR": str(planning),
               "REHEARSAL_ARGV": str(planning / "argv.json")}
        return subprocess.run(["bash", "scripts/gates.sh", "base"], cwd=self.repo, env=env,
                              capture_output=True, text=True, check=False), planning / "argv.json"

    # The planning tool's interface, as far as this script uses it: --change
    # is required, as it is in the real tool.
    REHEARSAL_STUB = (
        "import argparse, json, os, sys\n"
        "parser = argparse.ArgumentParser()\n"
        "parser.add_argument('--change', required=True)\n"
        "parser.add_argument('--tag', required=True)\n"
        "parser.add_argument('--simulate', action='store_true')\n"
        "args = parser.parse_args()\n"
        "json.dump(sys.argv[1:], open(os.environ['REHEARSAL_ARGV'], 'w'))\n"
    )

    def test_the_release_rehearsal_names_this_checkout_as_the_change(self) -> None:
        result, recorded = self.rehearsal(self.REHEARSAL_STUB)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("gates: PASS release-rehearsal", result.stdout)
        arguments = json.loads(recorded.read_text())
        self.assertIn("--simulate", arguments)
        self.assertEqual(arguments[arguments.index("--tag") + 1], "v0.4.2")
        change = Path(arguments[arguments.index("--change") + 1])
        self.assertEqual(change.resolve(), self.repo.resolve())

    def test_a_failing_release_rehearsal_fails_the_gates(self) -> None:
        result, _ = self.rehearsal("raise SystemExit(3)\n")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("gates: FAIL release-rehearsal", result.stdout)

    # The observatory-events check runs the real gates.sh against a stand-in
    # observatory.py that exits as the real verify would.
    GAP_STUB = (
        "import sys\n"
        "if sys.argv[1] == 'needs-verify':\n"
        "    print('yes: abc touches a mapped path'); raise SystemExit(0)\n"
        "sys.stderr.write('observatory: observatory health budgets failed: cursor-event-coverage-gap\\n')\n"
        "raise SystemExit(1)\n"
    )

    PASS_STUB = (
        "import sys\n"
        "if sys.argv[1] == 'needs-verify':\n"
        "    print('yes: abc touches a mapped path'); raise SystemExit(0)\n"
    )
    # A verify stub that fails the test if it runs: the pre-filter must skip it.
    SKIP_STUB = (
        "import sys\n"
        "if sys.argv[1] == 'needs-verify':\n"
        "    print('no: no mapped paths changed'); raise SystemExit(0)\n"
        "raise SystemExit('verify must not run for a change with no mapped paths')\n"
    )

    def test_the_printed_reconcile_command_records_only_the_branchs_own_events(self) -> None:
        # The real observatory.py, on a branch with one mapped commit and a Pulp main two mapped commits past the cursor.
        tools = SCRIPTS.parent / "tools" / "provenance"
        sys.path.insert(0, str(tools))
        self.addCleanup(sys.path.remove, str(tools))
        import test_observatory as fixture  # noqa: PLC0415
        pulp = Path(self.tmp.name).parent / f"{Path(self.tmp.name).name}-pulp"
        self.addCleanup(shutil.rmtree, pulp, ignore_errors=True)
        cursor_sha, _ = fixture.init_repo(pulp, "core/render/a.cpp")
        fixture.write(pulp / "core/render/a.cpp", "int value = 3;\n")
        fixture.commit_all(pulp, "a second mapped change after the cursor")
        (self.repo / "tools").mkdir()
        shutil.copytree(tools, self.repo / "tools" / "provenance", ignore=shutil.ignore_patterns("__pycache__"))
        fixture.write(self.repo / ".gitignore", ".worktrees/\n__pycache__/\n")
        base = self.head()
        fixture.make_state(self.repo, cursor_sha, base)
        fixture.commit_all(self.repo, "observatory state")
        git(self.repo, "tag", "-f", "base")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("graphics/mapped.cpp", "int x = 1;\n")
        result = self.run_observatory_events(pulp)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        printed = re.search(r"^  python3 -I tools/provenance/observatory\.py reconcile \\\n(?:    .*\\\n)*    .*$",
                            re.sub(r"^    \| ", "", result.stdout, flags=re.M), re.M)
        self.assertIsNotNone(printed, result.stdout)
        ran = subprocess.run(["bash", "-c", printed[0]], cwd=self.repo, capture_output=True, text=True, check=False)
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        events = {path.name for path in (self.repo / "provenance/pulp-observatory/events").glob("*.yaml")}
        self.assertEqual(events, {f"vellum-{self.head()}.yaml"})

    def head(self) -> str:
        return subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()

    def run_observatory_events(self, pulp: Path) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "GATES_ONLY": "observatory-events", "PULP_WORKTREES_ROOT": str(self.repo / ".worktrees"),
               "VELLUM_GATES_UPSTREAM_URL": str(pulp)}
        env.pop("VELLUM_GATES_CACHE", None)
        env.pop("VELLUM_GATES_UPSTREAM_CLONE", None)
        return subprocess.run(["bash", "scripts/gates.sh", "base"], cwd=self.repo, env=env,
                              capture_output=True, text=True, check=False)

    def observatory_gates(self, stub: str, change_path: str = "graphics/mapped.cpp") -> subprocess.CompletedProcess[str]:
        pulp = Path(self.tmp.name).parent / f"{Path(self.tmp.name).name}-pulp"
        self.addCleanup(shutil.rmtree, pulp, ignore_errors=True)
        pulp.mkdir()
        git(pulp, "init", "-q", "-b", "main")
        git(pulp, "config", "user.email", "test@example.com")
        git(pulp, "config", "user.name", "Test")
        (pulp / "a.txt").write_text("a\n")
        git(pulp, "add", "-A")
        git(pulp, "commit", "-q", "-m", "pulp")
        pulp_sha = subprocess.run(["git", "-C", str(pulp), "rev-parse", "HEAD"], capture_output=True,
                                  text=True, check=True).stdout.strip()
        (self.repo / "tools" / "provenance").mkdir(parents=True)
        (self.repo / "tools" / "provenance" / "observatory.py").write_text(stub, encoding="utf-8")
        cursor = self.repo / "provenance" / "pulp-observatory" / "cursor.json"
        cursor.parent.mkdir(parents=True)
        cursor.write_text(json.dumps({"pulp": {"last_scanned_commit": pulp_sha}}), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "observatory fixture")
        git(self.repo, "tag", "-f", "base")
        self.commit(change_path, "int x = 1;\n")
        return self.run_observatory_events(pulp)

    def test_a_missing_observation_event_fails_and_prints_the_reconcile_command(self) -> None:
        result = self.observatory_gates(self.GAP_STUB)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("gates: FAIL observatory-events", result.stdout)
        head = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
        self.assertIn("observatory.py reconcile", result.stdout)
        self.assertIn(f"--vellum-target {head}", result.stdout)
        self.assertIn("--write --events-only", result.stdout)
        self.assertRegex(result.stdout, r"--pulp-target (?:[0-9a-f]{64}|[0-9a-f]{40})")
        self.assertIn("LAST change before the final push", result.stdout)
        self.assertIn("merge origin/main first", result.stdout)
        # Read-only: the check wrote no event and left the tree clean.
        self.assertEqual(subprocess.run(["git", "-C", str(self.repo), "status", "--porcelain", "--untracked-files=no"],
                                        capture_output=True, text=True, check=True).stdout.strip(), "")

    def test_a_change_with_its_observation_event_passes(self) -> None:
        result = self.observatory_gates(self.PASS_STUB)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("gates: observatory-events runs: abc touches a mapped path", result.stdout)
        self.assertIn("gates: PASS observatory-events", result.stdout)
        self.assertNotIn("reconcile", result.stdout)

    def test_a_non_mapped_change_skips_the_verify_quickly(self) -> None:
        started = time.monotonic()
        result = self.observatory_gates(self.SKIP_STUB, change_path="docs/unmapped.md")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SKIP observatory-events (observatory: no mapped paths changed", result.stdout)
        self.assertNotIn("RUN  observatory-events", result.stdout)
        self.assertNotIn("reconcile", result.stdout)
        # No Pulp clone was made: the verify's cache was never created.
        self.assertFalse((self.repo / ".worktrees" / "vellum-gates-cache" / "pulp-src").exists())
        self.assertLess(time.monotonic() - started, 30)

    def test_another_observatory_failure_fails_without_a_reconcile_hint(self) -> None:
        stub = "import sys\nif sys.argv[1] == 'needs-verify':\n    print('yes: x'); raise SystemExit(0)\nsys.stderr.write('observatory: events are append-only\\n')\nraise SystemExit(1)\n"
        result = self.observatory_gates(stub)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("gates: FAIL observatory-events", result.stdout)
        self.assertNotIn("observatory.py reconcile", result.stdout)

    def test_an_unchanged_tree_skips_the_observatory_check(self) -> None:
        git(self.repo, "tag", "-f", "base")
        (self.repo / "tools" / "provenance").mkdir(parents=True)
        (self.repo / "tools" / "provenance" / "observatory.py").write_text(self.SKIP_STUB, encoding="utf-8")
        (self.repo / "provenance" / "pulp-observatory").mkdir(parents=True)
        (self.repo / "provenance" / "pulp-observatory" / "cursor.json").write_text("{}", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "fixture")
        git(self.repo, "tag", "-f", "base2")
        env = {**os.environ, "GATES_ONLY": "observatory-events", "PULP_WORKTREES_ROOT": str(self.repo / ".worktrees")}
        result = subprocess.run(["bash", "scripts/gates.sh", "base2"], cwd=self.repo, env=env,
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SKIP observatory-events", result.stdout)


    MAC_CHECKS = {"platform-selection", "mirror-mac", "draco-check"}

    def mac_checks(self, *, base: str = "base") -> tuple[set[str], subprocess.CompletedProcess[str]]:
        """The checks with a Mac-only part that gates.sh started for the committed change."""
        env = {**os.environ, "GATES_ONLY": ",".join(sorted(self.MAC_CHECKS)),
               "PULP_WORKTREES_ROOT": str(self.repo / ".worktrees")}
        result = subprocess.run(["bash", "scripts/gates.sh", base], cwd=self.repo, env=env,
                                capture_output=True, text=True, check=False)
        return set(re.findall(r"^gates: START (\S+)$", result.stdout, re.M)), result

    def test_a_check_with_a_mac_only_part_runs_for_the_files_it_reads(self) -> None:
        for path, expected in (
            ("tools/framework-tests/CMakeLists.txt", {"platform-selection", "mirror-mac"}),
            ("scripts/framework_test_architecture/CMakeLists.txt", {"platform-selection"}),
            ("scripts/test_skia_dawn_platform_selection.cmake", {"platform-selection"}),
            ("cmake/skia_dawn_provider.exports", {"platform-selection", "mirror-mac"}),
            ("tools/mirror/verify_mirror_inertness.py", {"mirror-mac"}),
            ("tools/draco/check_draco.py", {"draco-check"}),
            ("CMakeLists.txt", {"platform-selection", "draco-check"}),
            ("docs/new.md", set()),
            ("tools/mirror-notes.md", set()),
        ):
            with self.subTest(path=path):
                git(self.repo, "tag", "-f", "base")
                self.commit(path, "x\n")
                started, result = self.mac_checks()
                self.assertEqual(started, expected, result.stdout + result.stderr)
                # Nothing stands behind the checks in this fixture, so one that runs fails.
                self.assertEqual(result.returncode, 1 if expected else 0, result.stdout + result.stderr)
        with self.subTest("a file moved away"):
            git(self.repo, "tag", "-f", "base")
            git(self.repo, "mv", "tools/framework-tests/CMakeLists.txt", "docs/moved.txt")
            git(self.repo, "commit", "-q", "-m", "move")
            self.assertEqual(self.mac_checks()[0], {"platform-selection", "mirror-mac"})

    def test_every_file_the_platform_selection_script_reads_selects_it(self) -> None:
        pattern = re.search(r"^PLATFORM_SELECTION_RE='(.*)'$", (SCRIPTS / "gates.sh").read_text(encoding="utf-8"), re.M)[1]
        script = (SCRIPTS / "test_skia_dawn_platform_selection.cmake").read_text(encoding="utf-8")
        read = {f"scripts/{name}" for name in re.findall(r"CURRENT_LIST_DIR\}/(test_[\w.]+)", script)}
        read |= set(re.findall(r"CURRENT_LIST_DIR\}/\.\./([\w./-]+)", script)) - {"asset"}
        pinned = re.search(r"foreach\(_path IN ITEMS (.*?)\)", script, re.S)[1].split()
        self.assertGreater(len(read), 5, read)
        self.assertGreater(len(pinned), 5, pinned)
        for path in sorted(read | set(pinned)):
            path = f"{path.rstrip('/')}/x" if (SCRIPTS.parent / path).is_dir() else path
            self.assertRegex(path, pattern)

    def test_a_target_the_platform_selection_script_cannot_generate_fails_the_gate(self) -> None:
        # The real script on this host: its framework test part runs only on a Mac.
        if sys.platform != "darwin" or not shutil.which("cmake"):
            self.skipTest("needs cmake on a Mac")
        root = SCRIPTS.parent
        for name in ("CMakeLists.txt", "apps", "cmake", "fixtures", "framework", "gpu-runtime", "graphics", "tools"):
            source = root / name
            (shutil.copytree if source.is_dir() else shutil.copy)(source, self.repo / name)
        for source in (root / "scripts").glob("test_skia_dawn_*.cmake"):
            shutil.copy(source, self.repo / "scripts")
        shutil.copytree(root / "scripts/framework_test_architecture", self.repo / "scripts/framework_test_architecture")
        git(self.repo, "add", "-A", "-f")
        git(self.repo, "commit", "-q", "-m", "tree")
        git(self.repo, "tag", "-f", "base")
        self.commit("scripts/test_skia_dawn_note.cmake", "# selects the check\n")
        env = {**os.environ, "GATES_ONLY": "platform-selection", "PULP_WORKTREES_ROOT": str(self.repo / ".worktrees")}
        command = ["bash", "scripts/gates.sh", "base"]
        passing = subprocess.run(command, cwd=self.repo, env=env, capture_output=True, text=True, check=False)
        self.assertEqual(passing.returncode, 0, passing.stdout + passing.stderr)
        # The shape that reached the merge queue: an Objective-C++ source in a target the script generates.
        cmake = self.repo / "tools/framework-tests/CMakeLists.txt"
        (cmake.parent / "planted_test.mm").write_text("int main() { return 0; }\n")
        cmake.write_text(cmake.read_text(encoding="utf-8")
                         + "\nadd_executable(planted planted_test.mm)\nset_source_files_properties(planted_test.mm PROPERTIES LANGUAGE OBJCXX)\n",
                         encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "planted")
        failing = subprocess.run(command, cwd=self.repo, env=env, capture_output=True, text=True, check=False)
        self.assertEqual(failing.returncode, 1, failing.stdout + failing.stderr)
        self.assertIn("gates: FAIL platform-selection", failing.stdout)
        self.assertIn("framework test architecture for arm64 failed", failing.stdout)

    def test_planted_prose_violation_fails(self) -> None:
        self.commit("docs/new.md", f"A sentence {EM_DASH} with an em dash.\n")
        result = self.gates()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("FAIL prose-lint", result.stdout)

    def test_clean_change_passes(self) -> None:
        self.commit("docs/new.md", "A plain sentence with nothing to flag.\n")
        result = self.gates()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS prose-lint", result.stdout)

    def test_uncommitted_tracked_change_fails(self) -> None:
        self.commit("docs/new.md", "A plain sentence with nothing to flag.\n")
        (self.repo / "docs/new.md").write_text(f"Edited {EM_DASH} but not committed.\n", encoding="utf-8")
        result = self.gates()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("uncommitted", result.stderr)

    def test_shallow_clone_skips_with_a_history_message(self) -> None:
        self.commit("docs/new.md", "A plain sentence with nothing to flag.\n")
        shallow = Path(self.tmp.name) / "shallow"
        subprocess.run(
            ["git", "clone", "--depth", "1", self.repo.as_uri(), str(shallow)],
            check=True,
            capture_output=True,
            text=True,
        )
        worktrees = shallow / ".worktrees"
        env = {**os.environ, "PULP_WORKTREES_ROOT": str(worktrees)}
        result = subprocess.run(
            ["bash", "scripts/gates.sh", "origin/main"],
            cwd=shallow,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 77, result.stdout + result.stderr)
        self.assertIn("checkout lacks history these gates need", result.stderr)
        self.assertIn("git fetch --unshallow", result.stderr)

    def test_upstream_refresh_failure_is_not_ignored(self) -> None:
        source = (SCRIPTS / "gates.sh").read_text(encoding="utf-8")
        refresh = 'git -C "$UPSTREAM_SRC" fetch -q --no-tags origin main >&2'
        self.assertIn(refresh, source)
        self.assertRegex(
            source,
            re.escape(refresh)
            + r'; then\n\s+echo "gates: cannot refresh upstream main; refusing to use a stale clone"',
        )
        self.assertNotIn(refresh + " || true", source)

    def test_failed_upstream_clone_does_not_print_credentials(self) -> None:
        secret_url = "https://x-access-token:fake-secret@example.invalid/pulp.git"
        text = (SCRIPTS / "gates.sh").read_text(encoding="utf-8")
        match = re.search(r"^upstream_at\(\) \{\n.*?^\}\n", text, re.S | re.M)
        self.assertIsNotNone(match)
        src = Path(self.tmp.name) / "src"
        script = f'CHECKOUTS={self.tmp.name}/c; UPSTREAM_SRC={src}; UPSTREAM_URL={secret_url}\n' + match.group(0) + "\nupstream_at x 0000\n"
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("fake-secret", result.stdout + result.stderr)
        self.assertNotIn(secret_url, result.stdout + result.stderr)
        self.assertIn("cannot clone", result.stderr)



class UpstreamCheckoutTest(unittest.TestCase):
    """Two runs that share a host's cache each read the upstream commit they asked for."""

    # Stands in for the observatory: once both runs hold their checkout, each
    # must still be at the commit its cursor names.
    STUB = ("import os, pathlib, subprocess, sys, time\n"
            "if sys.argv[1] == 'needs-verify':\n"
            "    print('yes: checkout fixture'); raise SystemExit(0)\n"
            "pulp, want = (sys.argv[sys.argv.index(flag) + 1] for flag in ('--pulp-repo', '--pulp-target'))\n"
            "probe = pathlib.Path(os.environ['PROBE'])\n"
            "(probe / f'ready.{want}').write_text(pulp)\n"
            "deadline = time.monotonic() + 60\n"
            "while len(list(probe.glob('ready.*'))) < 2:\n"
            "    if time.monotonic() > deadline: sys.exit('the other run never got its checkout')\n"
            "    time.sleep(0.05)\n"
            "time.sleep(0.5)\n"
            "head = subprocess.check_output(['git', '-C', pulp, 'rev-parse', 'HEAD'], text=True).strip()\n"
            "if (head, pathlib.Path(pulp, 'x').read_text()) != (want, os.environ['EXPECT']):\n"
            "    sys.exit(f'asked for {want}, reading {head}')\n")

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.root / "worktrees/cache"
        self.upstream = self.root / "upstream"
        self.commits = [self.commit(self.upstream, "x", text) for text in ("one", "two")]

    def commit(self, repo: Path, name: str, text: str) -> str:
        if not repo.exists():
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.email", "test@example.com")
            git(repo, "config", "user.name", "Test")
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", text[:20])
        return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    def start(self, name: str, sha: str, expect: str, source: str) -> subprocess.Popen[str]:
        repo = self.root / name
        self.commit(repo, "tools/provenance/observatory.py", self.STUB)
        self.commit(repo, "provenance/pulp-observatory/cursor.json", json.dumps({"pulp": {"last_scanned_commit": sha}}))
        self.commit(repo, "scripts/gates.sh", (SCRIPTS / "gates.sh").read_text(encoding="utf-8"))
        env = {**os.environ, "GATES_ONLY": "observatory-events", "PULP_WORKTREES_ROOT": str(self.root / "worktrees"),
               "VELLUM_GATES_CACHE": str(self.cache), "VELLUM_GATES_UPSTREAM_URL": str(self.upstream),
               "VELLUM_GATES_UPSTREAM_CLONE": source, "PROBE": str(self.root), "EXPECT": expect}
        return subprocess.Popen(["bash", "scripts/gates.sh", "main"], cwd=repo, env=env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def test_two_runs_at_once_each_keep_their_own_commit(self) -> None:
        dead = subprocess.Popen(["true"])
        dead.wait()
        left = self.cache / f"checkouts/{dead.pid}.killed"
        live = self.cache / f"checkouts/{os.getpid()}.running"
        # Process 1 lives and refuses our signals, as every outside process does in a sandbox.
        foreign = self.cache / "checkouts/1.running"
        for directory in (left, live, foreign):
            directory.mkdir(parents=True)
        alias = self.cache.parent / "alias"
        alias.symlink_to(self.cache, target_is_directory=True)
        runs = [self.start("a", self.commits[0], "one", str(self.cache / "pulp-src") + "/"),
                self.start("b", self.commits[1], "two", str(alias / "pulp-src") + "/")]
        for run in runs:
            out, _ = run.communicate(timeout=120)
            self.assertEqual(run.returncode, 0, out)
            self.assertIn("gates: observatory-events runs: checkout fixture", out)
        self.assertTrue((self.cache / "pulp-src.lock").is_file())
        self.assertFalse((self.cache / "pulp-src/.lock").exists())
        # Nothing is left behind but what a live run still uses.
        self.assertEqual(set((self.cache / "checkouts").iterdir()), {live, foreign})

    def test_two_bare_repositories_each_keep_their_own_commit(self) -> None:
        text = (SCRIPTS / "gates.sh").read_text(encoding="utf-8")
        function = re.search(r"^upstream_bare_at\(\) \{\n.*?^\}\n", text, re.S | re.M)
        self.assertIsNotNone(function)
        paths = []
        for n, sha in enumerate(self.commits):
            (self.root / f"run{n}").mkdir()
            paths.append(subprocess.run(
                ["bash", "-c", f"CACHE={self.root}; CHECKOUTS={self.root}/run{n}; UPSTREAM_SRC={self.upstream}\n"
                               f"{function[0]}upstream_bare_at {sha}"],
                capture_output=True, text=True, check=True).stdout.strip())
        for path, sha in zip(paths, self.commits):
            self.assertEqual(subprocess.check_output(["git", "-C", path, "rev-parse", "HEAD"], text=True).strip(), sha)

    def assert_setup_failure(self, helper: str, fail: str, diagnostic: str) -> None:
        source = (SCRIPTS / "gates.sh").read_text(encoding="utf-8")
        function = re.search(rf"^{helper}\(\) \{{\n.*?^\}}\n", source, re.S | re.M)
        self.assertIsNotNone(function)
        checkouts = self.root / fail
        checkouts.mkdir()
        shim = r"""git() {
  case "$FAIL_STEP:$*" in
    gc-auto-detach:*" config gc.autoDetach false"|\
    maintenance-auto-detach:*" config maintenance.autoDetach false"|\
    checkout:*" checkout -q --force --detach "*|\
    bare-fetch:*" fetch -q --no-tags "*)
      echo "injected failure: $FAIL_STEP" >&2
      return 71
      ;;
    alternates:"init -q --bare "*)
      command git "$@" || return
      mkdir "$4/objects/info/alternates"
      return
      ;;
    update-ref:*" update-ref --no-deref HEAD "*)
      command git "$@" || return
      echo "injected failure: $FAIL_STEP" >&2
      return 71
      ;;
  esac
  command git "$@"
}
"""
        sha = self.commits[-1]
        args = ["fixture", sha] if helper == "upstream_at" else [sha]
        result = subprocess.run(
            ["bash", "-e", "-c",
             shim + function[0] + '\ndir="$(' + helper + ' "$@")"\nprintf "%s\\n" "$dir"\n',
             "test", *args],
            env={**os.environ, "LC_ALL": "C", "FAIL_STEP": fail, "CHECKOUTS": str(checkouts),
                 "UPSTREAM_SRC": str(self.upstream if helper == "upstream_bare_at" else self.root / "src"),
                 "UPSTREAM_URL": str(self.upstream)},
            capture_output=True, text=True, check=False,
        )
        self.assertIn(diagnostic, result.stderr)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")

    def test_worktree_setup_failures_stop_the_checkout(self) -> None:
        for step in ("gc-auto-detach", "maintenance-auto-detach", "checkout"):
            with self.subTest(step=step):
                self.assert_setup_failure("upstream_at", step, f"injected failure: {step}")

    def test_bare_setup_failures_stop_the_checkout(self) -> None:
        for step in ("alternates", "bare-fetch", "update-ref"):
            with self.subTest(step=step):
                diagnostic = "alternates: Is a directory" if step == "alternates" else f"injected failure: {step}"
                self.assert_setup_failure("upstream_bare_at", step, diagnostic)


class ProductUiNodeTest(unittest.TestCase):
    """check_product_ui prefers an installed Node 20 and, with none, still runs
    on the default node under the same set -euo pipefail subshell gates.sh uses,
    and reports a warning that gates.sh prints with the result."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.stub(self.bin / "node", "echo v26.1.0")
        self.stub(self.bin / "npm", 'echo "npm $*"')
        self.work = self.root / "work"
        (self.work / "packages/vellum-ui/node_modules").mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    @staticmethod
    def stub(path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def check(self) -> tuple[subprocess.CompletedProcess[str], str]:
        text = (SCRIPTS / "gates.sh").read_text(encoding="utf-8")
        functions = [re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
                     for name in ("gates_warn", "check_product_ui")]
        for function in functions:
            self.assertIsNotNone(function)
        warn_file = self.root / "product-ui-packages.warn"
        script = "".join(function.group(0) for function in functions) + "( set -euo pipefail; check_product_ui )\n"
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.home), "GATES_WARN_FILE": str(warn_file)}
        result = subprocess.run(["bash", "-c", script], cwd=self.work, env=env, capture_output=True, text=True,
                                check=False)
        warned = warn_file.read_text(encoding="utf-8") if warn_file.exists() else ""
        return result, warned

    def test_without_node_20_the_check_runs_on_the_default_node_and_warns(self) -> None:
        result, warned = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("npm run check --prefix packages/vellum-design-ir", result.stdout)
        self.assertIn("npm run check --prefix packages/vellum-ui", result.stdout)
        self.assertIn("Node 20 not found; ran with node v26.1.0", warned)
        self.assertIn("WARNING: Node 20 not found", result.stderr)

    def test_an_installed_node_20_is_preferred_without_a_warning(self) -> None:
        self.stub(self.home / ".nvm/versions/node/v20.11.1/bin/node", "echo v20.11.1")
        result, warned = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("node v20.11.1", result.stdout)
        self.assertEqual(warned, "")

    def test_a_warning_is_printed_with_the_result(self) -> None:
        text = (SCRIPTS / "gates.sh").read_text(encoding="utf-8")
        report = re.search(r"^report_check\(\) \{\n.*?^\}\n", text, re.S | re.M)
        self.assertIsNotNone(report)
        work = self.root / "gates"
        work.mkdir()
        (work / "product-ui-packages.rc").write_text("0\n", encoding="utf-8")
        (work / "product-ui-packages.sec").write_text("3\n", encoding="utf-8")
        (work / "product-ui-packages.warn").write_text("Node 20 not found\n", encoding="utf-8")
        script = f"WORK={work}; passed=(); failed=()\n" + report.group(0) + "report_check product-ui-packages\n"
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         ["gates: PASS product-ui-packages (3s)", "gates: WARN product-ui-packages: Node 20 not found"])


class PolicyVenvTest(unittest.TestCase):
    """The release-policy checks run with a hash-pinned venv gates.sh builds,
    not with whatever the user site holds. A local wheel stands in for PyYAML,
    so no test reaches a package index."""

    STUB = ("import sys\nimport vellumprobe\n"
            "print('probe', vellumprobe.VALUE, sys.prefix, sys.flags.isolated)\n")

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repo = root / "repo"
        self.home = root / "home"
        self.wheels = root / "wheels"
        self.empty = root / "no-wheels"
        for directory in (self.repo / "scripts", self.home, self.wheels, self.empty):
            directory.mkdir(parents=True)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Test")
        shutil.copy(SCRIPTS / "gates.sh", self.repo / "scripts" / "gates.sh")
        # The base branch's policy check and the release-policy lane, each
        # importing the package only the venv holds.
        (self.repo / "scripts" / "check_release_policy.py").write_text("# --from-base\n" + self.STUB)
        (self.repo / "scripts" / "run_ci_lane.py").write_text(self.STUB)
        digest = self.make_wheel()
        self.requirements = root / "requirements.txt"
        self.requirements.write_text(f"vellumprobe==1.0 --hash=sha256:{digest}\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "tag", "base")
        self.worktrees = self.repo / ".worktrees"
        self.cache = self.worktrees / "cache"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def make_wheel(self) -> str:
        files = {
            "vellumprobe.py": "VALUE = 'from-the-venv'\n",
            "vellumprobe-1.0.dist-info/METADATA": "Metadata-Version: 2.1\nName: vellumprobe\nVersion: 1.0\n",
            "vellumprobe-1.0.dist-info/WHEEL": ("Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\n"
                                                "Tag: py3-none-any\n"),
        }
        record = []
        for name, text in files.items():
            data = text.encode()
            hashed = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            record.append(f"{name},sha256={hashed},{len(data)}")
        files["vellumprobe-1.0.dist-info/RECORD"] = "\n".join([*record, "vellumprobe-1.0.dist-info/RECORD,,"]) + "\n"
        wheel = self.wheels / "vellumprobe-1.0-py3-none-any.whl"
        with zipfile.ZipFile(wheel, "w") as archive:
            for name, text in files.items():
                archive.writestr(name, text)
        return hashlib.sha256(wheel.read_bytes()).hexdigest()

    def gates(self, wheels: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "PULP_WORKTREES_ROOT": str(self.worktrees),
               "VELLUM_GATES_CACHE": str(self.cache), "GATES_ONLY": "release-policy,release-policy-base",
               "VELLUM_GATES_POLICY_REQUIREMENTS": str(self.requirements),
               "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": str(wheels or self.wheels),
               "VELLUM_GATES_POLICY_PYTHON": sys.executable}
        return subprocess.run(["bash", "scripts/gates.sh", "base"], cwd=self.repo, env=env,
                              capture_output=True, text=True, check=False)

    def venvs(self) -> list[Path]:
        return sorted((self.cache / "policy-venv").glob("*")) if (self.cache / "policy-venv").exists() else []

    def test_the_policy_checks_pass_with_no_user_site(self) -> None:
        self.assertEqual(list(self.home.iterdir()), [])
        result = self.gates()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("gates: PASS release-policy (", result.stdout)
        self.assertIn("gates: PASS release-policy-base (", result.stdout)
        [venv] = [path for path in self.venvs() if not path.name.startswith(".")]
        marker = (venv / ".requirements-sha256").read_text().strip()
        self.assertEqual(marker, hashlib.sha256(self.requirements.read_bytes()).hexdigest())
        self.assertTrue(venv.name.startswith(marker[:16] + "-py"))
        # pip wrote nothing to HOME (its cache is under the gates cache), and no
        # build directory is left behind. A Python framework build may still
        # create HOME/Library/Caches/com.apple.python for bytecode.
        self.assertEqual([path for path in self.home.rglob("*") if "pip" in path.name], [])
        self.assertEqual([path for path in self.venvs() if path.name.startswith(".")], [])

    def test_the_checks_run_with_the_venv_interpreter_isolated(self) -> None:
        # Each check fails unless it runs from the cached venv, in isolated mode.
        guard = ("import sys\nif '/policy-venv/' not in sys.prefix or not sys.flags.isolated:\n"
                 "    sys.exit(f'not the policy venv: {sys.prefix} isolated={sys.flags.isolated}')\n")
        for name in ("check_release_policy.py", "run_ci_lane.py"):
            path = self.repo / "scripts" / name
            path.write_text(path.read_text().replace("import sys\n", guard, 1))
        git(self.repo, "commit", "-q", "-am", "require the venv")
        git(self.repo, "tag", "-f", "base")
        result = self.gates()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # The control: the same guard fails under the plain interpreter.
        plain = subprocess.run([sys.executable, "-I", str(self.repo / "scripts" / "run_ci_lane.py")],
                               capture_output=True, text=True, check=False)
        self.assertIn("not the policy venv", plain.stderr)

    def test_an_interpreter_without_a_wheel_falls_through_to_the_next(self) -> None:
        # The pin is wheels only; an interpreter that cannot install it is
        # skipped, and the next one builds the venv.
        shim = self.home.parent / "shim"
        shim.mkdir()
        (shim / "python-no-wheel").write_text("#!/bin/sh\nexit 3\n")
        (shim / "python-no-wheel").chmod(0o755)
        env_python = f"{shim / 'python-no-wheel'} {sys.executable}"
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "PULP_WORKTREES_ROOT": str(self.worktrees),
               "VELLUM_GATES_CACHE": str(self.cache), "GATES_ONLY": "release-policy,release-policy-base",
               "VELLUM_GATES_POLICY_REQUIREMENTS": str(self.requirements), "PIP_NO_INDEX": "1",
               "PIP_FIND_LINKS": str(self.wheels), "VELLUM_GATES_POLICY_PYTHON": env_python}
        result = subprocess.run(["bash", "scripts/gates.sh", "base"], cwd=self.repo, env=env,
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("python-no-wheel cannot install", result.stdout + result.stderr)
        self.assertEqual(len(self.venvs()), 1)
        # The next run reuses that venv without trying the first interpreter again.
        again = subprocess.run(["bash", "scripts/gates.sh", "base"], cwd=self.repo, env=env,
                               capture_output=True, text=True, check=False)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("policy venv reused", again.stderr)
        self.assertNotIn("cannot install", again.stderr)

    def test_a_tampered_hash_fails_closed(self) -> None:
        self.requirements.write_text("vellumprobe==1.0 --hash=sha256:" + "0" * 64 + "\n")
        result = self.gates()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gates: FAIL release-policy (", result.stdout)
        self.assertIn("gates: FAIL release-policy-base (", result.stdout)
        self.assertIn("could not be built", result.stdout + result.stderr)
        self.assertIn("THESE PACKAGES DO NOT MATCH THE HASHES", result.stdout + result.stderr)
        # Nothing is left in the cache for a later run to reuse.
        self.assertEqual(self.venvs(), [])

    def test_a_second_run_reuses_the_venv_without_installing(self) -> None:
        first = self.gates()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn("gates: building the policy venv", first.stderr)
        [venv] = self.venvs()
        marker = venv / ".requirements-sha256"
        built = marker.stat().st_mtime_ns
        # With no wheel to install from, a reinstall would fail.
        second = self.gates(wheels=self.empty)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn(f"gates: policy venv reused: {venv}", second.stderr)
        self.assertNotIn("building the policy venv", second.stdout + second.stderr)
        self.assertEqual(marker.stat().st_mtime_ns, built)

    def test_a_venv_without_its_marker_is_rebuilt_not_reused(self) -> None:
        # An interrupted or foreign directory at the venv's path has no marker
        # naming the requirements digest, so it is replaced, never run.
        first = self.gates()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        [venv] = self.venvs()
        shutil.rmtree(venv)
        (venv / "bin").mkdir(parents=True)
        (venv / "bin" / "python3").write_text("#!/bin/sh\nexit 7\n")
        (venv / "bin" / "python3").chmod(0o755)
        result = self.gates()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("gates: building the policy venv", result.stderr)
        self.assertTrue((venv / ".requirements-sha256").is_file())
        self.assertEqual([path.name for path in venv.iterdir() if path.name.startswith(".build")], [])
        self.assertEqual(self.venvs(), [venv])

    def test_a_changed_requirements_file_builds_a_new_venv(self) -> None:
        self.assertEqual(self.gates().returncode, 0)
        self.requirements.write_text(self.requirements.read_text() + "# a reviewed change\n")
        result = self.gates()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("gates: building the policy venv", result.stderr)
        self.assertEqual(len(self.venvs()), 2)


if __name__ == "__main__":
    unittest.main()
