from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[2]
INSTALLER = REPO / "scripts/install.ps1"
ACTIVATION_UNAVAILABLE = "activating a verified SDK is not available in"
VERIFICATION_FAILED = "Vellum SDK archive verification failed."

sys.path.insert(0, str(Path(__file__).resolve().parent))


class PowerShellInstallerContractTests(unittest.TestCase):
    def test_verified_modes_delegate_to_the_installer_core(self) -> None:
        source = INSTALLER.read_text(encoding="utf-8")
        self.assertIn('Join-Path $PSScriptRoot "install_core.py"', source)
        self.assertIn('"verify-archive"', source)
        self.assertIn(ACTIVATION_UNAVAILABLE, " ".join(source.split()))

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

    def run_installer(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(INSTALLER), *arguments],
            text=True, capture_output=True, check=False,
        )

    @unittest.skipUnless(shutil.which("pwsh"), "PowerShell is unavailable")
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
            self.assertIn(VERIFICATION_FAILED, completed.stderr + completed.stdout)
            self.assertFalse(prefix.exists())

    @unittest.skipUnless(shutil.which("pwsh"), "PowerShell is unavailable")
    def test_a_verified_archive_is_reported_and_not_activated(self) -> None:
        from test_installer import _build_verified_fixture

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive, sums, _ = _build_verified_fixture(root, target="windows-x64")
            prefix = root / "must-not-be-created"
            completed = self.run_installer(
                "-Archive", str(archive), "-Checksums", str(sums),
                "-Target", "windows-x64", "-InstallDir", str(prefix),
            )
            output = " ".join((completed.stdout + completed.stderr).split())
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn(f"Verified {archive.name} for windows-x64", output)
            self.assertIn(ACTIVATION_UNAVAILABLE, output)
            self.assertFalse(prefix.exists())

            other = self.run_installer(
                "-Archive", str(archive), "-Checksums", str(sums),
                "-Target", "linux-x64", "-InstallDir", str(prefix),
            )
            self.assertIn(VERIFICATION_FAILED, other.stderr + other.stdout)
            self.assertNotIn(ACTIVATION_UNAVAILABLE, " ".join((other.stdout + other.stderr).split()))


if __name__ == "__main__":
    unittest.main()
