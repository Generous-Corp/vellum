#!/usr/bin/env python3
"""fetch_pinned_renderer.py refuses archive names that are not a single file name, before curl runs."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ArchiveName(unittest.TestCase):
    def run_helper(self, name: str, url: str | None = None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in ("bin", "provenance", "scripts"):
                (root / relative).mkdir()
            shutil.copy2(ROOT / "scripts/fetch_pinned_renderer.py", root / "scripts")
            lock = json.loads((ROOT / "provenance/third-party-lock.json").read_text())
            lock["runtime_toolchain_dependencies"]["renderer"]["artifact"]["name"] = name
            if url is not None:
                lock["runtime_toolchain_dependencies"]["renderer"]["artifact"]["url"] = url
            (root / "provenance/third-party-lock.json").write_text(json.dumps(lock))
            curl = root / "bin/curl"
            curl.write_text(f"#!{sys.executable}\nfrom pathlib import Path\nPath({str(root / 'curl-ran')!r}).write_text('x')\n")
            curl.chmod(0o755)
            env = {"PATH": f"{root / 'bin'}:/usr/bin:/bin"}
            run = subprocess.run([sys.executable, str(root / "scripts/fetch_pinned_renderer.py")],
                                 env=env, capture_output=True, text=True)
            return run, (root / "curl-ran").exists()

    def test_unsafe_names_stop_before_curl(self) -> None:
        for name in ("/tmp/escape.tar", "../escape.tar", "a/b.tar", "..", ".", "", "a\\b.tar"):
            with self.subTest(name=name):
                run, curl_ran = self.run_helper(name)
                self.assertEqual(run.returncode, 1, run.stdout)
                self.assertFalse(curl_ran)
                self.assertIn("single file name", run.stderr)

    def test_non_https_or_option_like_urls_stop_before_curl(self) -> None:
        for url in ("--output=/tmp/x", "-K/etc/passwd", "http://example.invalid/a.tar", "file:///etc/passwd", "https://a b"):
            with self.subTest(url=url):
                run, curl_ran = self.run_helper("skia.tar.gz", url)
                self.assertEqual(run.returncode, 1, run.stdout)
                self.assertFalse(curl_ran)
                self.assertIn("must be https", run.stderr)

    def test_a_platform_names_its_own_locked_archive(self) -> None:
        sys.path.insert(0, str(ROOT / "scripts"))
        import fetch_pinned_renderer
        lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text())["platforms"]["wasm32"]
        artifact = fetch_pinned_renderer.locked_artifact("wasm32")
        self.assertEqual((artifact["name"], artifact["sha256"]), (lock["asset"], lock["sha256"]))
        self.assertEqual(artifact["url"], "https://github.com/danielraffel/skia-builder/releases/download/"
                                          f"{lock['release']}/{lock['asset']}")
        with self.assertRaises(KeyError):
            fetch_pinned_renderer.locked_artifact("wasm64")

    def test_plain_basename_reaches_curl(self) -> None:
        run, curl_ran = self.run_helper("skia.tar.gz")
        self.assertTrue(curl_ran)


if __name__ == "__main__":
    unittest.main()
