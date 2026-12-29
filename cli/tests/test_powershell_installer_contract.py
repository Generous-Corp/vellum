from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[2]
INSTALLER = REPO / "scripts/install.ps1"
NOT_INSTALLED = "The Vellum SDK archive was not installed."

sys.path.insert(0, str(Path(__file__).resolve().parent))


def powershell_skip_reason(platform: str, requested: str | None, found: str | None) -> str:
    """Why the tests that start PowerShell and install.ps1 do not run here, or ''.

    Windows always runs them, and fails without PowerShell. A Mac runs them only
    when asked: a developer's machine is not the place to try an installer.
    """
    if platform == "win32":
        return ""
    if platform == "darwin" and requested != "1":
        return "starts PowerShell and install.ps1; on a Mac set VELLUM_TEST_POWERSHELL=1 to run it"
    return "" if found else "PowerShell is not installed"


SKIP_REASON = powershell_skip_reason(sys.platform, os.environ.get("VELLUM_TEST_POWERSHELL"), shutil.which("pwsh"))


def rendered(completed: subprocess.CompletedProcess[str]) -> str:
    """PowerShell's output as words: error records come colored and rewrapped
    behind a `|` gutter at the console width."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", completed.stdout + completed.stderr)
    return " ".join(text.replace("|", " ").split())


class PowerShellInstallerContractTests(unittest.TestCase):
    def test_verified_modes_delegate_to_the_installer_core(self) -> None:
        source = INSTALLER.read_text(encoding="utf-8")
        self.assertIn('Join-Path $PSScriptRoot "install_core.py"', source)
        self.assertIn('"unpack"', source)

        # Verification, extraction, immutable storage, and activation belong
        # exclusively to install_core.py. PowerShell must not grow a second
        # parser or verifier beside it.
        for forbidden in (
            "Get-FileHash",
            "Invoke-WebRequest",
            "tarfile",
            "extractall",
            "ConvertFrom-Json",
            "SHA256SUMS",
        ):
            self.assertNotIn(forbidden, source)

    def test_powershell_starts_on_a_mac_only_when_asked(self) -> None:
        found = "/usr/local/bin/pwsh"
        for requested in (None, "", "0"):
            self.assertIn("VELLUM_TEST_POWERSHELL=1", powershell_skip_reason("darwin", requested, found))
        self.assertEqual(powershell_skip_reason("darwin", "1", found), "")
        self.assertEqual(powershell_skip_reason("linux", None, found), "")
        self.assertIn("not installed", powershell_skip_reason("linux", None, None))
        for found in (found, None):
            self.assertEqual(powershell_skip_reason("win32", None, found), "")

    @unittest.skipUnless(sys.platform == "darwin", "the guard is for a Mac")
    def test_the_guard_keeps_a_mac_from_starting_powershell(self) -> None:
        # A stand-in comes first on PATH and only leaves a marker, so the real
        # PowerShell never starts here, whatever the guard does.
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / "started"
            fake = Path(temporary) / "pwsh"
            fake.write_text(f"#!/bin/sh\n: > '{marker}'\n", encoding="utf-8")
            fake.chmod(0o755)
            env = {name: value for name, value in os.environ.items() if name != "VELLUM_TEST_POWERSHELL"}
            env["PATH"] = f"{temporary}{os.pathsep}{env.get('PATH', '')}"
            for name in ("test_an_unverifiable_archive_fails_without_touching_the_prefix",
                         "test_a_verified_archive_is_installed_once"):
                for asked in (False, True):
                    with self.subTest(name=name, asked=asked):
                        marker.unlink(missing_ok=True)
                        done = subprocess.run(
                            [sys.executable, __file__, "-v", f"PowerShellInstallerContractTests.{name}"],
                            env={**env, **({"VELLUM_TEST_POWERSHELL": "1"} if asked else {})},
                            text=True, capture_output=True, check=False)
                        self.assertEqual(marker.exists(), asked, done.stderr)
                        if not asked:
                            self.assertIn("skipped 'starts PowerShell", done.stderr)
                            self.assertIn("VELLUM_TEST_POWERSHELL=1", done.stderr)

    def run_installer(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        # Also stops a test that starts it without the skip above.
        self.assertFalse(SKIP_REASON, SKIP_REASON)
        return subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(INSTALLER), *arguments],
            text=True, capture_output=True, check=False,
        )

    @unittest.skipIf(SKIP_REASON, SKIP_REASON)
    def test_an_unverifiable_archive_fails_without_touching_the_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prefix = root / "must-not-be-created"
            completed = self.run_installer(
                "-Archive", str(root / "missing.tar.gz"),
                "-Checksums", str(root / "missing-sums"),
                "-InstallDir", str(prefix),
            )
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn(NOT_INSTALLED, rendered(completed))
            self.assertFalse(prefix.exists())

    @unittest.skipIf(SKIP_REASON, SKIP_REASON)
    def test_a_verified_archive_is_installed_once(self) -> None:
        from test_installer import _build_verified_fixture

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive, sums, _ = _build_verified_fixture(root, target="windows-x64")
            prefix = root / "sdks"
            arguments = ("-Archive", str(archive), "-Checksums", str(sums), "-InstallDir", str(prefix))
            other = self.run_installer(*arguments, "-Target", "windows-arm64")
            self.assertNotEqual(other.returncode, 0)
            self.assertIn(NOT_INSTALLED, rendered(other))
            self.assertFalse(prefix.exists())

            completed = self.run_installer(*arguments, "-Target", "windows-x64")
            self.assertEqual(completed.returncode, 0, rendered(completed))
            folder, = prefix.iterdir()
            self.assertRegex(folder.name, r"^vellum-sdk-[0-9.]+-windows-x64$")
            self.assertTrue((folder / "vellum_cli.py").is_file())

            again = self.run_installer(*arguments)
            self.assertNotEqual(again.returncode, 0)
            self.assertIn("already exists", rendered(again))


if __name__ == "__main__":
    unittest.main()
