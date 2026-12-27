"""install_core.py unpack installs an SDK into a folder of its own, without activation."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_installer import INSTALLER_CORE, _build_verified_fixture  # noqa: E402
sys.path.pop(0)


class UnpackTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.archive, self.sums, self.digest = _build_verified_fixture(self.root, target="windows-x64")
        self.directory = self.root / "sdks"

    def unpack(self, *arguments: str, before: str = "") -> subprocess.CompletedProcess[str]:
        # Windows has no fcntl; blocking its import stands in for that host.
        return subprocess.run(
            [sys.executable, "-I", "-c",
             "import sys; sys.modules['fcntl'] = None; import runpy; sys.argv = sys.argv[1:]; " + before
             + "runpy.run_path(sys.argv[0], run_name='__main__')",
             str(INSTALLER_CORE), "--json", "unpack", "--archive", str(self.archive),
             "--checksums", str(self.sums), "--directory", str(self.directory), *arguments],
            text=True, capture_output=True, check=False,
        )

    def test_an_sdk_gets_a_folder_named_after_its_version_and_target(self) -> None:
        done = self.unpack("--expected-target", "windows-x64")
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        folder = Path(result["directory"])
        self.assertEqual((result["status"], result["artifact_sha256"]), ("unpacked", self.digest))
        self.assertEqual(folder, self.directory / f"vellum-sdk-{result['framework_version']}-windows-x64")
        self.assertEqual(list(self.directory.iterdir()), [folder])
        self.assertEqual((folder / "sdk/include/placeholder.hpp").read_text(encoding="utf-8"), "// fixture\n")
        cli = subprocess.run([sys.executable, str(folder / "vellum_cli.py"), "--version"],
                             text=True, capture_output=True, check=False)
        self.assertEqual(cli.returncode, 0, cli.stderr)

    def test_an_existing_folder_is_refused_and_kept(self) -> None:
        folder = Path(json.loads(self.unpack().stdout)["directory"])
        mine = folder / "mine.txt"
        mine.write_text("keep", encoding="utf-8")
        again = self.unpack()
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("already exists", again.stderr)
        self.assertEqual(mine.read_text(encoding="utf-8"), "keep")
        self.assertEqual(list(self.directory.iterdir()), [folder])

    def test_an_existing_empty_folder_is_refused_too(self) -> None:
        folder = Path(json.loads(self.unpack().stdout)["directory"])
        folder.rename(self.root / "moved")
        folder.mkdir()
        self.assertIn("already exists", self.unpack().stderr)
        self.assertEqual(list(folder.iterdir()), [])

    def test_a_folder_that_appears_after_the_checks_is_refused(self) -> None:
        folder = Path(json.loads(self.unpack().stdout)["directory"])
        folder.rename(self.root / "moved")
        folder.mkdir()
        inode = folder.stat().st_ino
        late = self.unpack(before="import os\nos.path.lexists = lambda path: False\n")
        self.assertNotEqual(late.returncode, 0, late.stdout)
        self.assertIn("already exists", late.stderr)
        self.assertEqual((folder.stat().st_ino, list(folder.iterdir())), (inode, []))
        self.assertEqual(list(self.directory.iterdir()), [folder])

    @unittest.skipIf(os.name == "nt", "os.rename itself refuses there")
    def test_the_rename_refuses_in_one_step_and_a_failure_leaves_nothing(self) -> None:
        # Nothing but the system's no-replace rename may move the folder into place.
        plain = "import os\ndef banned(*a, **k): raise OSError('plain rename')\nos.rename = os.replace = banned\n"
        self.assertEqual(self.unpack(before=plain).returncode, 0)
        shutil.rmtree(self.directory)
        missing = self.unpack(before="import ctypes\nctypes.CDLL = lambda *a, **k: object()\n")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("no rename that refuses", missing.stderr)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_a_changed_archive_or_another_target_writes_nothing(self) -> None:
        other = self.unpack("--expected-target", "windows-arm64")
        self.assertNotEqual(other.returncode, 0)
        self.assertIn("does not match the requested target", other.stderr)
        with self.archive.open("ab") as stream:
            stream.write(b"\0")
        changed = self.unpack()
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn("SHA-256 mismatch", changed.stderr)
        self.assertFalse(self.directory.exists())

    def test_a_failure_while_unpacking_leaves_no_partial_folder(self) -> None:
        failed = self.unpack(before="import tarfile\ndef broken(self, path, *a, **k):\n"
                             "    (path / 'half').write_text('x')\n    raise OSError('disk full')\n"
                             "tarfile.TarFile.extractall = broken\n")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("disk full", failed.stderr)
        self.assertEqual(list(self.directory.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
