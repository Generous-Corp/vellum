#!/usr/bin/env python3
"""Tests for scripts/scan_sdk_builder_paths.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("scan_sdk_builder_paths", HERE / "scan_sdk_builder_paths.py")
assert SPEC is not None and SPEC.loader is not None
scan = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scan)

HOME = "/Users/admin"
RUNNER = "/Users/admin/actions-runner/"
NEEDLES = [RUNNER, "/Users/admin/actions-runner/_work/_tool/", "/var/folders/hy/abc/",
           "/private/var/folders/hy/abc/", "/Users/admin/Library/", "/Users/admin/."]


class ScanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def archive(self, files: dict[str, bytes]) -> Path:
        path = self.root / "vellum-sdk-0.0.0-darwin-arm64.tar.gz"
        with tarfile.open(path, "w:gz") as bundle:
            for name, data in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                bundle.addfile(info, io.BytesIO(data))
        return path

    def run_main(self, archive: Path, needles=NEEDLES, home=HOME) -> tuple[int, dict]:
        output = self.root / "scan.json"
        arguments = ["--archive", str(archive), "--home", home, "--output", str(output)]
        for needle in needles:
            arguments += ["--needle", needle]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            status = scan.main(arguments)
        return status, json.loads(output.read_text())

    def test_third_party_user_strings_pass(self) -> None:
        # What the real 0.2.4 archive carries: node's and Skia's own build machines.
        archive = self.archive({
            "node/bin/node": b"\0/Users/admin/build/ws/out/Release/node\0",
            "sdk/lib/libvellum-skia-dawn-provider.dylib": b"/Users/runner/work/skia-builder/x.cc",
            "sdk/vellum_web_backend.py": b"PY = '/opt/homebrew/bin/python3'",
        })
        status, report = self.run_main(archive)
        self.assertEqual(status, 0)
        self.assertEqual(report["hits"], [])

    def test_each_builder_root_fails(self) -> None:
        samples = {
            RUNNER: b"/Users/admin/actions-runner/_work/vellum/vellum/build-gpu/libx.dylib",
            "/Users/admin/actions-runner/_work/_tool/": b"/Users/admin/actions-runner/_work/_tool/node/20/bin/node",
            "/var/folders/hy/abc/": b"/var/folders/hy/abc/T/vellum-sdk-build/include",
            "/private/var/folders/hy/abc/": b"/private/var/folders/hy/abc/C/clang/ModuleCache",
            "/Users/admin/Library/": b"/Users/admin/Library/Caches/vellum/x",
            "/Users/admin/.": b"/Users/admin/.npm/_cacache",
        }
        for needle, content in samples.items():
            with self.subTest(needle):
                status, report = self.run_main(self.archive({"sdk/lib/cmake/Vellum/x.cmake": content}))
                self.assertEqual(status, 1)
                self.assertIn(needle, [hit["needle"] for hit in report["hits"]])

    def test_a_root_split_across_read_chunks_is_found(self) -> None:
        content = b"x" * (scan.CHUNK - 5) + b"/Users/admin/actions-runner/_work/_temp/sdk-first"
        status, report = self.run_main(self.archive({"sdk/lib/libbig.dylib": content}))
        self.assertEqual(status, 1)
        self.assertEqual(report["hits"][0]["member"], "sdk/lib/libbig.dylib")

    def test_a_root_in_a_link_target_is_found(self) -> None:
        path = self.root / "link.tar.gz"
        with tarfile.open(path, "w:gz") as bundle:
            info = tarfile.TarInfo("sdk/lib/libx.dylib")
            info.type = tarfile.SYMTYPE
            info.linkname = "/Users/admin/actions-runner/_work/_temp/libx.dylib"
            bundle.addfile(info)
        status, report = self.run_main(path)
        self.assertEqual(status, 1)
        self.assertEqual(report["hits"][0]["where"], "name")

    def test_a_runner_root_that_is_the_home_is_dropped_not_widened(self) -> None:
        # Hosted runners keep their work directory in the home, so the runner
        # root is the home; the scan must not become a /Users/runner/ rule.
        archive = self.archive({"sdk/lib/libskia.dylib": b"/Users/runner/work/skia-builder/x.cc"})
        status, report = self.run_main(
            archive, ["/Users/runner/", "/Users/", "/Users/runner/work/vellum/",
                      "/Users/runner/Library/", "/Users/runner/."], home="/Users/runner")
        self.assertEqual(status, 0, report)
        self.assertEqual(report["dropped"], ["/Users/runner/", "/Users/"])


if __name__ == "__main__":
    unittest.main()
