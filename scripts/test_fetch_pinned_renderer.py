#!/usr/bin/env python3
"""fetch_pinned_renderer.py refuses archive names that are not a single file name, before curl runs."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ArchiveName(unittest.TestCase):
    def run_helper(self, name: str, url: str | None = None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in ("bin", "gpu-runtime", "provenance", "scripts"):
                (root / relative).mkdir()
            shutil.copy2(ROOT / "scripts/fetch_pinned_renderer.py", root / "scripts")
            shutil.copy2(ROOT / "gpu-runtime/renderer-lock.json", root / "gpu-runtime")
            lock = json.loads((ROOT / "provenance/third-party-lock.json").read_text())
            lock["runtime_toolchain_dependencies"]["renderer"]["artifact"]["name"] = name
            if url is not None:
                lock["runtime_toolchain_dependencies"]["renderer"]["artifact"]["url"] = url
            (root / "provenance/third-party-lock.json").write_text(json.dumps(lock))
            curl = root / "bin/curl"
            curl.write_text(
                f"#!{sys.executable}\n"
                "import json, sys\n"
                f"from pathlib import Path\nPath({str(root / 'curl-ran')!r}).write_text('x')\n"
                f"Path({str(root / 'curl-args')!r}).write_text(json.dumps(sys.argv[1:]))\n"
            )
            curl.chmod(0o755)
            env = {"PATH": f"{root / 'bin'}:/usr/bin:/bin"}
            run = subprocess.run([sys.executable, str(root / "scripts/fetch_pinned_renderer.py")],
                                 env=env, capture_output=True, text=True)
            args = json.loads((root / "curl-args").read_text()) if (root / "curl-args").exists() else []
            return run, (root / "curl-ran").exists(), args

    def test_unsafe_names_stop_before_curl(self) -> None:
        for name in ("/tmp/escape.tar", "../escape.tar", "a/b.tar", "..", ".", "", "a\\b.tar"):
            with self.subTest(name=name):
                run, curl_ran, _ = self.run_helper(name)
                self.assertEqual(run.returncode, 1, run.stdout)
                self.assertFalse(curl_ran)
                self.assertIn("single file name", run.stderr)

    def test_non_https_or_option_like_urls_stop_before_curl(self) -> None:
        for url in ("--output=/tmp/x", "-K/etc/passwd", "http://example.invalid/a.tar", "file:///etc/passwd", "https://a b"):
            with self.subTest(url=url):
                run, curl_ran, _ = self.run_helper("skia.tar.gz", url)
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
        run, curl_ran, _ = self.run_helper("skia.tar.gz")
        self.assertTrue(curl_ran)

    def test_curl_retries_are_present_on_a_download(self) -> None:
        run, curl_ran, args = self.run_helper("skia.tar.gz")
        self.assertTrue(curl_ran)
        self.assertEqual(run.returncode, 1)  # the fake does not create a valid archive
        self.assertIn("--retry", args)
        self.assertEqual(args[args.index("--retry") + 1], "12")
        self.assertEqual(args[args.index("--retry-max-time") + 1], "180")
        self.assertIn("--retry-all-errors", args)

    def test_retry_policy_is_observed_at_the_subprocess_boundary(self) -> None:
        sys.path.insert(0, str(ROOT / "scripts"))
        import fetch_pinned_renderer
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "provenance").mkdir()
            lock = json.loads((ROOT / "provenance/third-party-lock.json").read_text())
            lock["runtime_toolchain_dependencies"]["renderer"]["artifact"]["name"] = "skia.tar.gz"
            (root / "provenance/third-party-lock.json").write_text(json.dumps(lock))
            with mock.patch.object(fetch_pinned_renderer, "ROOT", root), \
                 mock.patch.object(fetch_pinned_renderer.subprocess, "run", return_value=None) as run:
                with mock.patch.object(sys, "argv", ["fetch_pinned_renderer.py"]):
                    self.assertEqual(fetch_pinned_renderer.main(), 1)
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("--retry") + 1], "12")
            self.assertEqual(args[args.index("--retry-max-time") + 1], "180")
            self.assertIn("--retry-all-errors", args)

    def test_platform_lock_validation_stops_before_curl(self) -> None:
        lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text())
        for field, value in (
            ("builder.repository", "https://evil.example/renderer"),
            ("milestone", "release/m161"),
            ("release", "chrome/m161/../../evil"),
            ("asset", "other-renderer.zip"),
            ("sha256", "not-a-digest"),
        ):
            with self.subTest(field=field):
                candidate = json.loads(json.dumps(lock))
                if field == "builder.repository":
                    candidate["builder"]["repository"] = value
                elif field == "milestone":
                    candidate["milestone"] = value
                else:
                    candidate["platforms"]["wasm32"][field] = value
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    for relative in ("bin", "gpu-runtime", "scripts"):
                        (root / relative).mkdir()
                    shutil.copy2(ROOT / "scripts/fetch_pinned_renderer.py", root / "scripts")
                    (root / "gpu-runtime/renderer-lock.json").write_text(json.dumps(candidate))
                    curl = root / "bin/curl"
                    curl.write_text(f"#!{sys.executable}\nfrom pathlib import Path\nPath({str(root / 'curl-ran')!r}).write_text('x')\n")
                    curl.chmod(0o755)
                    run = subprocess.run(
                        [sys.executable, str(root / "scripts/fetch_pinned_renderer.py"), "--platform", "wasm32"],
                        env={"PATH": f"{root / 'bin'}:/usr/bin:/bin"},
                        capture_output=True, text=True,
                    )
                    self.assertEqual(run.returncode, 1, run.stdout)
                    self.assertFalse((root / "curl-ran").exists())
                    self.assertIn("unexpected skia-builder asset", run.stderr)


if __name__ == "__main__":
    unittest.main()
