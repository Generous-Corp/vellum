import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_threejs_payload as checker  # noqa: E402

# Compares LoaderUtils.resolveURL with the expression upstream uses for data URIs
# and prints the mismatches.
RESOLVE_URL = r"""
const { LoaderUtils } = await import(process.argv[1]);
const upstream = (url) => /^data:.*,.*$/i.test(url);
const urls = ["data:,", "data:,x", "DATA:text/plain,x", "data:text/plain;base64,QQ==", "data:a,b,c",
    "data:", "data:text/plain", "data", " data:,x", "xdata:,x", "model.bin", "a,b",
    "data:image/svg+xml;utf8,<svg a='1,2'/>", "data:\u00e9,\ud83d\ude00", "data:\ud800,\udc00",
    "data:text/plain;base64," + "QUJD".repeat(50000)];
// Every string of up to five of these characters after the prefix.
let tails = [""];
for (let length = 0; length <= 5; length++) {
    for (const tail of tails) urls.push("data:" + tail);
    tails = tails.flatMap((tail) => [",", "x", "\n", "\r", "\u2028", "\u2029", "\u0085"].map((c) => tail + c));
}
const wrong = urls.filter((url) => LoaderUtils.resolveURL(url, "base/") !== (upstream(url) ? url : "base/" + url));
console.log(JSON.stringify({ count: urls.length, wrong: wrong.slice(0, 5) }));
"""


def finder_litter(directory, names):
    """copytree ignore for fixture copies: Finder litter FILES only, never a directory."""
    return [n for n in names if (n == ".DS_Store" or n.startswith("._")) and os.path.isfile(os.path.join(directory, n))]


class ThreeJsPayloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        shutil.copytree(ROOT / "assets/threejs", self.root / "assets/threejs",
                        ignore=finder_litter)
        (self.root / "provenance").mkdir()
        shutil.copy(ROOT / "provenance/third-party-lock.json", self.root / "provenance")
        self.addCleanup(self.tmp.cleanup)

    def test_committed_payload_matches_its_pin(self):
        self.assertEqual(checker.check(ROOT), [])

    def test_manifest_pins_the_demo_payload(self):
        manifest = json.loads((ROOT / "assets/threejs/payload-manifest.json").read_text())
        self.assertEqual(manifest["package_version"], "0.183.1")
        self.assertEqual(manifest["revision"], "077dd13c0e869d9f3dbe55875686f920367de457")
        self.assertIn("build/three.webgpu.js", manifest["files"])

    def test_tampered_byte_is_refused(self):
        self.assertEqual(checker.check(self.root), [])
        target = self.root / "assets/threejs/build/three.webgpu.js"
        data = bytearray(target.read_bytes())
        data[100] ^= 1
        target.write_bytes(bytes(data))
        self.assertEqual(checker.check(self.root), ["digest mismatch for build/three.webgpu.js"])

    def test_missing_and_extra_files_are_refused(self):
        (self.root / "assets/threejs/LICENSE").unlink()
        (self.root / "assets/threejs/extra.js").write_text("x")
        errors = checker.check(self.root)
        self.assertIn("missing LICENSE", errors)
        self.assertIn("unlisted file extra.js", errors)

    def test_untracked_finder_metadata_is_not_payload(self):
        payload = self.root / "assets/threejs"
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        (payload / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
        (payload / "build/._three.core.js").write_bytes(b"\x00\x05\x16\x07")
        self.assertEqual(checker.check(self.root), [])

    def test_finder_metadata_fails_closed_when_the_git_lookup_fails(self):
        payload = self.root / "assets/threejs"
        (payload / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
        # Not a git checkout: ls-files exits nonzero.
        self.assertIn("unlisted file .DS_Store", checker.check(self.root))
        # git cannot start.
        with mock.patch.object(checker.subprocess, "run", side_effect=OSError("no git")):
            self.assertIn("unlisted file .DS_Store", checker.check(self.root))

    def test_tracked_finder_metadata_is_still_unlisted(self):
        payload = self.root / "assets/threejs"
        (payload / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
        git = ["git", "-C", str(payload), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "-f", ".DS_Store"], check=True)
        self.assertIn("unlisted file .DS_Store", checker.check(self.root))

    def test_inherited_git_context_cannot_hide_a_tracked_finder_file(self):
        payload = self.root / "assets/threejs"
        other = self.root / "other"
        other.mkdir()
        (other / "x").write_text("x\n")
        for place in (self.root, other):
            subprocess.run(["git", "-C", str(place), "init", "-q"], check=True)
        (payload / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
        subprocess.run(["git", "-C", str(self.root), "add", "-f", "assets/threejs/.DS_Store"], check=True)
        subprocess.run(["git", "-C", str(other), "add", "x"], check=True)
        for name, value in (("GIT_INDEX_FILE", other / ".git/index"), ("GIT_DIR", other / ".git")):
            with mock.patch.dict(os.environ, {name: str(value)}):
                self.assertIn("unlisted file .DS_Store", checker.check(self.root), name)

    def test_manifest_edit_without_lock_is_refused(self):
        path = self.root / "assets/threejs/payload-manifest.json"
        manifest = json.loads(path.read_text())
        manifest["files"]["LICENSE"] = "0" * 64
        path.write_text(json.dumps(manifest, indent=2) + "\n")
        errors = checker.check(self.root)
        self.assertIn("digest mismatch for LICENSE", errors)
        self.assertIn("lock payload_manifest_sha256 differs from payload-manifest.json", errors)

    @unittest.skipUnless(shutil.which("node"), "needs Node.js to run three.core.js")
    def test_data_uri_detection_matches_upstream(self):
        core = (ROOT / "assets/threejs/build/three.core.js").as_uri()
        done = subprocess.run([shutil.which("node"), "--input-type=module", "-e", RESOLVE_URL, core],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertGreater(result["count"], 19000)
        self.assertEqual(result["wrong"], [])

    def test_local_data_uri_change_is_present(self):
        # The pins change with a Three.js update, so they cannot show a dropped local change.
        core = (ROOT / "assets/threejs/build/three.core.js").read_text(encoding="utf-8")
        self.assertIn("static resolveURL( url, path )", core)
        self.assertNotIn(r"/^data:.*,.*$/i", core,
                         "apply the local change listed in assets/threejs/README.md again")

    def test_cli_exit_status(self):
        script = str(ROOT / "scripts/check_threejs_payload.py")
        ok = subprocess.run([sys.executable, "-I", script, "--root", str(ROOT)], capture_output=True)
        self.assertEqual(ok.returncode, 0)
        (self.root / "assets/threejs/build/three.core.js").write_bytes(b"")
        bad = subprocess.run([sys.executable, "-I", script, "--root", str(self.root)], capture_output=True)
        self.assertEqual(bad.returncode, 1)


if __name__ == "__main__":
    unittest.main()
