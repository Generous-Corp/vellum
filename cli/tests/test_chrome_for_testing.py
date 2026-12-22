"""Test the managed archive layout with local ZIP fixtures."""

from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import install_chrome_for_testing as cft


class ChromeForTestingTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.root = self.work / "managed"
        self.host = "linux64"
        self.chrome = self.archive(cft.CHROME[self.host])
        self.shell = self.archive(cft.SHELL[self.host])
        for table, fixture in ((cft.CHROME, self.chrome), (cft.SHELL, self.shell)):
            replacement = patch.dict(table, {self.host: fixture})
            replacement.start()
            self.addCleanup(replacement.stop)

    def archive(self, pin, extra=()):
        name, _, executable = pin
        archive = self.work / name
        binary = ZipInfo(executable)
        binary.external_attr = (stat.S_IFREG | 0o755) << 16
        with ZipFile(archive, "w") as bundle:
            bundle.writestr(binary, b"fixture")
            for entry, body in extra:
                bundle.writestr(entry, body)
        return name, cft.sha256(archive), executable

    def fetch(self, url, destination):
        self.assertTrue(url.startswith(f"{cft.BASE_URL}/{cft.VERSION}/{self.host}/"))
        destination.write_bytes((self.work / url.rsplit("/", 1)[1]).read_bytes())

    def test_installs_both_executables_and_reuses_the_verified_layout(self):
        executable = cft.install(self.root, self.host, self.fetch)
        release = self.root / cft.VERSION / self.host
        self.assertEqual(executable, release / self.chrome[2])
        self.assertEqual(executable.read_bytes(), b"fixture")
        self.assertEqual((release / self.shell[2]).read_bytes(), b"fixture")
        self.assertEqual(cft.install(self.root, self.host, lambda *_: self.fail("downloaded again")), executable)

        (release / self.shell[2]).unlink()
        with self.assertRaisesRegex(ValueError, "missing Chrome archive executable"):
            cft.install(self.root, self.host, self.fetch)

    def test_bad_digest_cannot_publish_even_the_first_archive(self):
        (self.work / self.shell[0]).write_bytes(b"wrong digest")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            cft.install(self.root, self.host, self.fetch)
        self.assertEqual(list((self.root / cft.VERSION).iterdir()), [])

    def test_unsafe_path_cannot_publish_a_matching_digest(self):
        malformed = self.archive(self.shell, [("chrome-headless-shell-linux64/../../escape", b"escape")])
        with patch.dict(cft.SHELL, {self.host: malformed}):
            with self.assertRaisesRegex(ValueError, "unsafe Chrome archive path"):
                cft.install(self.root, self.host, self.fetch)
        self.assertEqual(list((self.root / cft.VERSION).iterdir()), [])

    @unittest.skipIf(sys.platform == "win32", "fixture requires symlink creation privileges")
    def test_relative_bundle_links_must_resolve_inside_their_archive_root(self):
        link = ZipInfo("chrome-linux64/framework/Current")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        good = self.archive(self.chrome, [(link, "A"), ("chrome-linux64/framework/A/leaf", b"data")])
        good_destination = self.work / "good"
        cft.extract_archive(self.work / good[0], good_destination, "chrome-linux64")
        self.assertEqual((good_destination / link.filename / "leaf").read_bytes(), b"data")

        bad = self.archive(self.chrome, [(link, "../../../outside")])
        bad_destination = self.work / "bad"
        (self.work / "outside").mkdir()
        with self.assertRaisesRegex(ValueError, "link leaves its bundle"):
            cft.extract_archive(self.work / bad[0], bad_destination, "chrome-linux64")

    def test_existing_unowned_directory_is_refused(self):
        destination = self.root / cft.VERSION / self.host
        destination.mkdir(parents=True)
        marker = destination / "owner-file"
        marker.write_text("original")
        with self.assertRaisesRegex(ValueError, "no install receipt"):
            cft.install(self.root, self.host, lambda *_: self.fail("downloaded over an existing directory"))
        self.assertEqual(marker.read_text(), "original")


class BrowserDiscoveryProof(unittest.TestCase):
    def test_discovery(self):
        root = Path(__file__).resolve().parents[2]
        subprocess.run(["node", "--test", "authoring/chromium/browser-discovery.test.js"],
                       cwd=root, check=True, timeout=30)


if __name__ == "__main__":
    unittest.main()
