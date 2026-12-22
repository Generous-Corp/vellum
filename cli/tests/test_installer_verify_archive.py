"""install_core.py verifies an archive without a prefix, so a host without the shell installer can."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_installer import (  # noqa: E402
    INSTALLER_CORE, _build_verified_fixture, _run_installer, _sha256,
)
sys.path.pop(0)


def current_version() -> str:
    """Read the framework version from the CMake project declaration."""
    text = (Path(__file__).resolve().parents[2] / "CMakeLists.txt").read_text(encoding="utf-8")
    found = re.findall(
        r"^project\(vellum\s+VERSION\s+([0-9]+\.[0-9]+\.[0-9]+)\b",
        text,
        re.MULTILINE | re.IGNORECASE,
    )
    if len(found) != 1:
        raise RuntimeError("CMakeLists.txt must declare exactly one project(Vellum VERSION ...)")
    return found[0]


VERSION = current_version()


class NonDarwinInstallerTests(unittest.TestCase):
    def verify_archive(self, archive: Path, sums: Path, *arguments: str,
                       without_fcntl: bool = False) -> subprocess.CompletedProcess[str]:
        # Windows has no fcntl; blocking its import stands in for that host.
        prelude = "import sys; sys.modules['fcntl'] = None; " if without_fcntl else "import sys; "
        return subprocess.run(
            [sys.executable, "-I", "-c",
             prelude + "import runpy; sys.argv = sys.argv[1:]; "
             "runpy.run_path(sys.argv[0], run_name='__main__')",
             str(INSTALLER_CORE), "--json", "verify-archive",
             "--archive", str(archive), "--checksums", str(sums), *arguments],
            text=True, capture_output=True, check=False,
        )

    def test_an_archive_is_verified_without_a_prefix_or_fcntl(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive, sums, digest = _build_verified_fixture(root, target="windows-x64")
            verified = self.verify_archive(archive, sums, "--expected-version", VERSION,
                                           "--expected-target", "windows-x64", without_fcntl=True)
            self.assertEqual(verified.returncode, 0, verified.stderr)
            result = json.loads(verified.stdout)
            self.assertEqual((result["status"], result["sha256"], result["target"]),
                             ("verified", digest, "windows-x64"))
            self.assertEqual(sorted(path.name for path in root.iterdir()),
                             sorted([archive.name, sums.name, "test-payload"]))

    def test_verification_refuses_another_target_or_a_changed_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive, sums, _ = _build_verified_fixture(root, target="linux-x64")
            other = self.verify_archive(archive, sums, "--expected-target", "windows-x64")
            self.assertNotEqual(other.returncode, 0)
            self.assertIn("release asset target does not match the requested target", other.stderr)
            with archive.open("ab") as stream:
                stream.write(b"\0")
            changed = self.verify_archive(archive, sums)
            self.assertNotEqual(changed.returncode, 0)
            self.assertIn("SHA-256 mismatch", changed.stderr)

    # Only this test runs the shell bootstrap; the verification above is Python alone.
    @unittest.skipUnless(shutil.which("sh") and shutil.which("tar")
                         and (shutil.which("shasum") or shutil.which("sha256sum")), "shell tools unavailable")
    def test_an_x86_64_host_requests_the_x64_archive(self) -> None:
        # Keep this transport/target check independent of the retired project
        # version. The current version is intentionally refused before lookup.
        requested_version = "0.2.9"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            uname = fake_bin / "uname"
            uname.write_text('#!/bin/sh\ncase "$1" in -s) printf "Linux\\n" ;; '
                             '-m) printf "x86_64\\n" ;; *) exit 2 ;; esac\n', encoding="utf-8")
            uname.chmod(0o755)
            release = root / f"release/v{requested_version}"
            release.mkdir(parents=True)
            shutil.copy2(INSTALLER_CORE, release / "install_core.py")
            (release / "SHA256SUMS").write_text(
                f"{_sha256(INSTALLER_CORE)}  install_core.py\n", encoding="utf-8")
            completed = _run_installer(
                root / "prefix", "--version", requested_version,
                "--release-base-url", (root / "release").as_uri(),
                env={**os.environ, "PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"},
            )
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn(
                f"Release is missing vellum-sdk-{requested_version}-linux-x64.tar.gz.",
                completed.stderr,
            )

    @unittest.skipUnless(shutil.which("sh") and shutil.which("tar")
                         and (shutil.which("shasum") or shutil.which("sha256sum")), "shell tools unavailable")
    def test_release_target_matrix_accepts_explicit_linux_target(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            release = root / "release/v0.2.9"
            release.mkdir(parents=True)
            shutil.copy2(INSTALLER_CORE, release / "install_core.py")
            (release / "SHA256SUMS").write_text(
                f"{_sha256(INSTALLER_CORE)}  install_core.py\n", encoding="utf-8")
            completed = _run_installer(
                root / "prefix", "--version", "0.2.9", "--target", "linux-x64",
                "--release-base-url", (root / "release").as_uri(),
            )
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("Release is missing vellum-sdk-0.2.9-linux-x64.tar.gz.", completed.stderr)


if __name__ == "__main__":
    unittest.main()
