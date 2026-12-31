#!/usr/bin/env python3
"""Check Vellum's trial limit with the installed Shipyard CLI when available."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import tomllib
import unittest


CONFIG_PATH = Path(".shipyard/config.toml")
CONFIG = (Path(__file__).resolve().parents[1] / CONFIG_PATH).read_text(encoding="utf-8")
SHIPYARD = shutil.which("shipyard")


class TrialConfigTest(unittest.TestCase):
    def test_trial_declares_1500_lines(self):
        trial = tomllib.loads(CONFIG).get("pr", {}).get("size", {})
        self.assertEqual(trial.get("refuse_threshold"), 1500)


@unittest.skipUnless(SHIPYARD, "Shipyard CLI is required for target selection tests")
class ShipyardTargetSelectionTest(unittest.TestCase):
    """Exercise the local target's opt-in contract with the real Shipyard CLI."""

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = root / "work"
        self.repo.mkdir()
        self.state = root / "s"
        self.home = root / "home"
        (self.home / "Library/Application Support/shipyard-dev").mkdir(parents=True)
        self.bin_dir = root / "bin"
        self.bin_dir.mkdir()
        self.gh = self.bin_dir / "gh"
        self.ssh = self.bin_dir / "ssh"
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "HOME": str(self.home),
            "GHAPP_REAL_GH": str(self.gh),
            "GIT_SSH_COMMAND": str(self.ssh),
            "PATH": f"{self.bin_dir}{os.pathsep}{os.environ['PATH']}",
        }
        for name in (
            "FLEET_CLAIM_FENCE", "FLEET_CLAIM_PR", "FLEET_CLAIM_REPO",
            "FLEET_CLAIM_SIGNER", "FLEET_CLAIM_TAG", "FLEET_PUSH_GATE_SSH",
            "FLEET_REVIEWER_PREFLIGHT", "SHIPYARD_AGENT_ID", "SHIPYARD_CLAIM_OWNER",
        ):
            self.env.pop(name, None)
        self.git("init", "--quiet", "--initial-branch=main")
        self.git("config", "user.name", "Vellum test")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / ".shipyard").mkdir()
        (self.repo / "scripts").mkdir()
        self.marker = root / "gate-marker"
        (self.repo / "scripts/gate.sh").write_text(
            f"#!/bin/sh\nprintf 'ran\\n' >> '{self.marker}'\n", encoding="utf-8"
        )
        (self.repo / "scripts/gate.sh").chmod(0o755)
        self.write_config(tomllib.loads(CONFIG)["targets"]["mac"]["default"])
        self.commit("Commit target-selection fixture on main")
        self.git("clone", "--quiet", "--bare", ".", str(root / "origin.git"))
        self.git("remote", "add", "origin", "git@github.com:Generous-Corp/test.git")
        self.git("switch", "--quiet", "-c", "proposal")
        (self.repo / "change.txt").write_text("change\n", encoding="utf-8")
        self.commit("Add proposal")
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()
        self.ssh.write_text(
            f"#!/bin/sh\ncase \"$*\" in\n  *git-receive-pack*) exec git-receive-pack '{root / 'origin.git'}' ;;\n  *) exec git-upload-pack '{root / 'origin.git'}' ;;\nesac\n",
            encoding="utf-8",
        )
        self.ssh.chmod(0o755)
        self.gh.write_text(
            f'''#!/bin/sh
case "$*" in
  *"pr list"*) printf '[{{"number":1,"url":"https://github.com/Generous-Corp/test/pull/1","title":"fixture","state":"OPEN","headRefName":"proposal","headRefOid":"{head}","baseRefName":"main"}}]\\n' ;;
  *"pr view"*) printf '{{"number":1,"url":"https://github.com/Generous-Corp/test/pull/1","title":"fixture","state":"OPEN","headRefName":"proposal","headRefOid":"{head}","baseRefName":"main"}}\\n' ;;
  *"api repos/Generous-Corp/test/actions/secrets"*) printf '[]\\n' ;;
  *"api repos/Generous-Corp/test/pulls"*) printf '[]\\n' ;;
  *"api repos/Generous-Corp/test"*) printf '{{}}\\n' ;;
  *) printf '{{}}\\n' ;;
esac
''',
            encoding="utf-8",
        )
        self.gh.chmod(0o755)
        (self.home / "Library/Application Support/shipyard-dev/config.toml").write_text(
            '[github.auth]\nsource = "command"\ntoken_command = ["/bin/echo", "token"]\n',
            encoding="utf-8",
        )

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, timeout=15)

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "--quiet", "-m", message)

    def write_config(self, default):
        (self.repo / CONFIG_PATH).write_text(
            f'''[validation]\npr_gates = false\n\n[project]\nname = "fixture"\ntype = "python"\n\n[validation.default]\ncommand = "scripts/gate.sh"\n\n[targets.mac]\ndefault = {str(default).lower()}\nbackend = "local"\nplatform = "macos-arm64"\n\n[github]\ncli = "{self.gh}"\n''',
            encoding="utf-8",
        )

    def run_pr_creation(self, *args):
        return subprocess.run(
            [
                SHIPYARD,
                "--mode", "isolated", "--state-dir", str(self.state),
                "pr", "--no-arm", "--no-steward-handoff",
                "--allow-unreachable-targets", "--allow-fleet-epoch-drift",
                "--skip-landability", *args,
            ],
            cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=60,
        )

    def stop_daemon(self):
        """`shipyard pr` hands a selected target to a daemon of this test's own state directory."""
        subprocess.run(
            [SHIPYARD, "--mode", "isolated", "--state-dir", str(self.state), "daemon", "stop"],
            cwd=self.repo, env=self.env, capture_output=True, timeout=60,
        )

    def restart_daemon_with_fake_gh(self):
        """Replace the daemon that `shipyard pr` started by one with this test's path.

        Shipyard starts its daemon with a fixed path, so that one finds the installed `gh`. It
        gets no answer about the fixture's pull request, and Shipyard then holds the job for two
        minutes before it starts.
        """
        self.stop_daemon()
        daemon = subprocess.Popen(
            [SHIPYARD, "--mode", "isolated", "--state-dir", str(self.state), "daemon", "run"],
            cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(daemon.wait, timeout=60)
        self.addCleanup(self.stop_daemon)
        self.addCleanup(self.wait_for_job)

    def wait_for_job(self):
        """Let the worker finish: it still writes to the state directory after the gate ran."""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            status = subprocess.run(
                [SHIPYARD, "--mode", "isolated", "--state-dir", str(self.state), "status"],
                cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=60,
            ).stdout
            if "running: 0" in status and "pending: 0" in status:
                return
            time.sleep(0.1)

    def test_plain_pr_selection_skips_opt_in_target(self):
        """Plain PR creation does not invoke a default=false local target."""
        result = self.run_pr_creation()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("no Shipyard target runs by default", result.stdout)
        self.assertIn("mac: opt-in, not run", result.stdout)
        self.assertNotIn("Queued", result.stdout)
        self.assertFalse(self.marker.exists())

    def test_explicit_mac_selection_invokes_local_gate(self):
        self.addCleanup(self.stop_daemon)
        result = self.run_pr_creation("--target", "mac")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Queued", result.stdout)
        self.restart_daemon_with_fake_gh()
        deadline = time.monotonic() + 120
        while not self.marker.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(self.marker.exists(), "the daemon did not run the local gate")


@unittest.skipUnless(SHIPYARD, "Shipyard CLI is required for the size gate tests")
class ShipyardSizeGateTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = root / "work"
        self.repo.mkdir()
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "--quiet", "--initial-branch=main")
        self.git("config", "user.name", "Vellum test")
        self.git("config", "user.email", "test@example.invalid")
        self.config = self.repo / CONFIG_PATH
        self.config.parent.mkdir()
        self.config.write_text(CONFIG, encoding="utf-8")
        self.commit("Commit Vellum policy on main")
        self.git("clone", "--quiet", "--bare", ".", str(root / "origin.git"))
        self.git("remote", "add", "origin", str(root / "origin.git"))
        self.git("switch", "--quiet", "-c", "proposal")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, timeout=15)

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "--quiet", "-m", message)

    def commit_lines(self, count):
        (self.repo / "payload.txt").write_text(
            "".join(f"payload line {line}\n" for line in range(count)), encoding="utf-8"
        )
        self.commit("Add proposed content")

    def size_gate(self):
        return subprocess.run(
            [SHIPYARD, "pr-size", "--base", "main", "--mode", "isolated", "--json"],
            cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=30,
        )

    def assert_refused_at_1500(self, result):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {"changed_lines": 1501, "status": "needs-split"})
        self.assertIn("refusal threshold of 1500", result.stderr)

    def test_accepts_1500_lines(self):
        self.commit_lines(1500)
        result = self.size_gate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {"changed_lines": 1500, "status": "pass"})

    def test_refuses_1501_lines(self):
        self.commit_lines(1501)
        self.assert_refused_at_1500(self.size_gate())

    def test_head_cannot_raise_the_base_limit(self):
        self.commit_lines(1499)
        # Replacing the threshold adds one line and removes one line.
        self.assertEqual(CONFIG.count("\nrefuse_threshold = 1500\n"), 1)
        self.config.write_text(
            CONFIG.replace("\nrefuse_threshold = 1500\n", "\nrefuse_threshold = 2000\n", 1),
            encoding="utf-8",
        )
        self.commit("Raise the threshold on the proposal branch")
        self.assert_refused_at_1500(self.size_gate())


if __name__ == "__main__":
    unittest.main()
