#!/usr/bin/env python3
"""fetch_pinned_renderer.py refuses archive names that are not a single file name, before curl runs."""

from __future__ import annotations

from contextlib import nullcontext
import hashlib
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
            shutil.copy2(ROOT / "scripts/release_download.py", root / "scripts")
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
        self.assertEqual(args[args.index("--connect-timeout") + 1], "20")
        self.assertEqual(args[args.index("--continue-at") + 1], "-")
        self.assertLessEqual(float(args[args.index("--max-time") + 1]), 120)

    def test_retry_policy_is_observed_at_the_subprocess_boundary(self) -> None:
        sys.path.insert(0, str(ROOT / "scripts"))
        import release_download as transfer
        digest = hashlib.sha256(b"ok").hexdigest()
        for code, status, data, calls in ((6, 0, b"", 2), (7, 0, b"", 2), (22, 503, b"", 2),
                                          (0, 206, b"1" * 64 + b"  node.tar.gz\n", 1),
                                          (22, 404, b"", 1), (0, 200, b"bad", 1), (18, 200, b"o", 2)):
            with self.subTest(code=code, status=status), tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / "archive"
                target.write_bytes(b"old")
                def attempt(args, **kwargs):
                    self.assertEqual(float(args[args.index("--max-time") + 1]), kwargs["timeout"])
                    self.assertEqual(target.read_bytes(), b"old")
                    self.assertEqual("--continue-at" in args, status != 206)
                    path = Path(args[args.index("--output") + 1])
                    path.write_bytes(data if run.call_count == 1 else b"ok")
                    result, http = (code, status) if run.call_count == 1 else (0, 200)
                    return subprocess.CompletedProcess(args, result, str(http))
                with mock.patch.object(transfer.subprocess, "run", side_effect=attempt) as run, \
                     mock.patch.object(transfer.time, "sleep") as sleep:
                    with self.assertRaises(ValueError) if calls == 1 else nullcontext():
                        expected = "node.tar.gz" if status == 206 else digest
                        transfer.download("https://example.invalid", target, expected, node_sums=status == 206)
                    self.assertEqual(sleep.call_args_list, [] if calls == 1 else [mock.call(2)])
                    self.assertEqual(run.call_count, calls)
                    self.assertEqual(target.read_bytes(), b"old" if calls == 1 else b"ok")
                    self.assertEqual(list(target.parent.iterdir()), [target])

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                transfer.subprocess, "run", side_effect=subprocess.TimeoutExpired("curl", 1)) as run:
            with self.assertRaises(TimeoutError):
                transfer.download("https://example.invalid", Path(directory) / "archive", "0" * 64, budget=1)
            self.assertLessEqual(run.call_args.kwargs["timeout"], 1)
            self.assertEqual(list(Path(directory).iterdir()), [])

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
