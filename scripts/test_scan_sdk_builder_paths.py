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
        self.assertEqual(report["archives"][0]["hits"], [])

    def test_a_personal_name_from_any_machine_fails(self) -> None:
        samples = {
            b"\0/Users/jdoe/build/skia/x.cc\0": "/Users/jdoe",
            b"-I/home/jdoe/src/include": "/home/jdoe",
            b"file:///home/jdoe/x.map": "/home/jdoe",
            b"see https://example.com/a /home/jdoe/x": "/home/jdoe",
            b"http://localhost:5173/@fs/Users/jdoe/p/x.ts": "/Users/jdoe",
            b'"cwd":"/Users/jdoe"': "/Users/jdoe",
            b"HOME=/home/jdoe\0": "/home/jdoe",
            rb'"\/Users\/jdoe\/x"': r"\/Users\/jdoe",
            "/home/jos\u00e9/x".encode(): "/home/jos\u00e9",
            "C:\\Users\\Jos\u00e9 M\\x".encode(): "C:\\Users\\Jos\u00e9 M",
            rb"C:\Users\Jane Doe\src\x.cpp": r"C:\Users\Jane Doe",
            rb"c:\\users\\jdoe\\src": r"c:\\users\\jdoe",
            b"D:/Users/jdoe/x": "D:/Users/jdoe",
        }
        # A name at every distance from the end of a read, where one window hands over to the next.
        for before in range(1, 24):
            samples[b"x" * (scan.CHUNK - before) + b"/Users/jdoe/x" + b" " * 600] = "/Users/jdoe"
        for content, expected in samples.items():
            with self.subTest(expected, size=len(content)):
                status, report = self.run_main(self.archive({"sdk/lib/libx.dylib": content}))
                self.assertEqual(status, 1)
                self.assertEqual(report["archives"][0]["hits"],
                                 [{"member": "sdk/lib/libx.dylib", "needle": expected, "where": "content"}])

    def test_a_personal_home_as_a_link_target_fails(self) -> None:
        path = self.root / "home-link.tar.gz"
        with tarfile.open(path, "w:gz") as bundle:
            info = tarfile.TarInfo("sdk/x")
            info.type = tarfile.SYMTYPE
            info.linkname = "/Users/jdoe"
            bundle.addfile(info)
            info = tarfile.TarInfo("sdk/y")
            info.size = 1
            bundle.addfile(info, io.BytesIO(b"y"))
        status, report = self.run_main(path)
        self.assertEqual(status, 1)
        self.assertEqual(report["archives"][0]["hits"],
                         [{"member": "sdk/x", "needle": "/Users/jdoe", "where": "name"}])

    def test_shared_accounts_and_web_addresses_pass(self) -> None:
        # What the 0.2.12 archives carry on macOS, Linux and Windows.
        for content in (b"/home/runner/work/skia-builder/skia-builder/x.cc", b"/home/web_user/x",
                        rb"C:\Users\Public\\" + b"\0", rb"C:\Users\runneradmin\x", rb"C:\Users\RUNNER~1\x",
                        b'pick("/Users/me/Presets")', b"/home/and nothing else, so Space",
                        b"{@link http://www.currency-iso.org/en/home/tables/table-a1.html ISO 4217}"):
            with self.subTest(content):
                status, report = self.run_main(self.archive({"sdk/x": content}))
                self.assertEqual((status, report["archives"][0]["hits"]), (0, []))

    def test_a_web_address_passes_wherever_a_read_ends(self) -> None:
        address = b"http://www.currency-iso.org/en/home/tables/table-a1.html "
        for before in [*range(0, 80, 4), *range(480, 600, 4)]:
            with self.subTest(before):
                content = b" " * (scan.CHUNK - before) + address + b" " * 800
                status, report = self.run_main(self.archive({"sdk/x": content}))
                self.assertEqual((status, report["archives"][0]["hits"]), (0, []))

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
                self.assertIn(needle, [hit["needle"] for hit in report["archives"][0]["hits"]])

    def test_a_root_split_across_read_chunks_is_found(self) -> None:
        content = b"x" * (scan.CHUNK - 5) + b"/Users/admin/actions-runner/_work/_temp/sdk-first"
        status, report = self.run_main(self.archive({"sdk/lib/libbig.dylib": content}))
        self.assertEqual(status, 1)
        self.assertEqual(report["archives"][0]["hits"][0]["member"], "sdk/lib/libbig.dylib")

    def test_a_root_in_a_link_target_is_found(self) -> None:
        path = self.root / "link.tar.gz"
        with tarfile.open(path, "w:gz") as bundle:
            info = tarfile.TarInfo("sdk/lib/libx.dylib")
            info.type = tarfile.SYMTYPE
            info.linkname = "/Users/admin/actions-runner/_work/_temp/libx.dylib"
            bundle.addfile(info)
        status, report = self.run_main(path)
        self.assertEqual(status, 1)
        self.assertEqual(report["archives"][0]["hits"][0]["where"], "name")

    def test_a_runner_root_that_is_the_home_is_dropped_not_widened(self) -> None:
        # Hosted runners keep their work directory in the home, so the runner
        # root is the home; the scan must not become a /Users/runner/ rule.
        archive = self.archive({"sdk/lib/libskia.dylib": b"/Users/runner/work/skia-builder/x.cc"})
        status, report = self.run_main(
            archive, ["/Users/runner/", "/Users/", "/Users/runner/work/vellum/",
                      "/Users/runner/Library/", "/Users/runner/."], home="/Users/runner")
        self.assertEqual(status, 0, report)
        self.assertEqual(report["dropped"], ["/Users/runner/", "/Users/"])

    def test_windows_builder_roots_are_found_in_each_spelling(self) -> None:
        env = {"RUNNER_WORKSPACE": r"D:\a\vellum", "RUNNER_TEMP": r"D:\a\_temp",
               "RUNNER_TOOL_CACHE": r"C:\hostedtoolcache\windows", "USERPROFILE": r"C:\Users\runneradmin"}
        roots = scan.builder_roots(env, "")
        needles, dropped = scan.usable_needles(roots, env["USERPROFILE"])
        self.assertEqual(dropped, [])
        for data in (rb"D:\a\vellum\vellum\src\x.cpp", rb"D:\\a\\vellum\\vellum\\x", b"D:/a/_temp/sdk-build/include",
                     b"d:/a/vellum/vellum/x.h", rb"C:\Users\runneradmin\AppData\Local\Temp\x",
                     rb"c:\users\runneradmin\.conan\x"):
            with self.subTest(data=data):
                status, _ = self.run_main(self.archive({"sdk/x": data}), needles, home=env["USERPROFILE"])
                self.assertEqual(status, 1)
        status, _ = self.run_main(self.archive({"sdk/x": rb"D:\a\skia-builder\src\x.cc C:\Users\other"}), needles,
                                  home=env["USERPROFILE"])
        self.assertEqual(status, 0)
        self.assertEqual(scan.usable_needles(["C:/Users/"], env["USERPROFILE"]), ([], ["C:/Users/"]))
        for needle in ("D:\\", "D:/a/"):
            with self.subTest(needle), self.assertRaisesRegex(ValueError, "too broad"):
                scan.usable_needles([needle], env["USERPROFILE"])
        with self.assertRaisesRegex(ValueError, "not a drive path"):
            scan.windows_builder_roots({**env, "RUNNER_TEMP": "temp"}, env["USERPROFILE"])

    def test_a_top_level_root_is_refused(self) -> None:
        archive = self.archive({"sdk/x": b"x"})
        for needle in ("/Volumes/", "/opt", "/"):
            with self.subTest(needle):
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    status = scan.main(["--archive", str(archive), "--home", HOME, "--needle", needle])
                self.assertEqual(status, 2)
                self.assertIn("too broad", err.getvalue())

    def test_an_archive_that_reads_nothing_fails(self) -> None:
        empty = self.root / "empty.tar.gz"
        with tarfile.open(empty, "w:gz"):
            pass
        status, report = self.run_main(empty)
        self.assertEqual(status, 1)
        self.assertEqual((report["archives"][0]["members"], report["archives"][0]["bytes"]), (0, 0))
        # A directory-only archive has members but no bytes.
        dirs = self.root / "dirs.tar.gz"
        with tarfile.open(dirs, "w:gz") as bundle:
            info = tarfile.TarInfo("sdk")
            info.type = tarfile.DIRTYPE
            bundle.addfile(info)
        status, report = self.run_main(dirs)
        self.assertEqual(status, 1)
        # Control: a real member is read and counted.
        status, report = self.run_main(self.archive({"sdk/x": b"12345"}))
        self.assertEqual(status, 0)
        self.assertEqual((report["archives"][0]["members"], report["archives"][0]["bytes"]), (1, 5))

    def test_every_archive_is_scanned(self) -> None:
        clean = self.archive({"sdk/x": b"clean"})
        dirty = self.root / "vellum-gpu-runtime-0.0.0-darwin-arm64.tar.gz"
        with tarfile.open(dirty, "w:gz") as bundle:
            data = b"/Users/admin/actions-runner/_work/_temp/gpu-runtime-prefix/lib"
            info = tarfile.TarInfo("lib/cmake/VellumGpuRuntime/x.cmake")
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
        output = self.root / "scan.json"
        arguments = ["--archive", str(clean), "--archive", str(dirty), "--home", HOME, "--output", str(output)]
        for needle in NEEDLES:
            arguments += ["--needle", needle]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(scan.main(arguments), 1)
        report = json.loads(output.read_text())
        self.assertEqual([len(entry["hits"]) for entry in report["archives"]], [0, 1])

    def test_builder_roots_from_the_runner_environment(self) -> None:
        env = {"RUNNER_WORKSPACE": "/Users/admin/actions-runner/_work/vellum",
               "RUNNER_TEMP": "/Users/admin/actions-runner/_work/_temp",
               "RUNNER_TOOL_CACHE": "/Users/admin/actions-runner/_work/_tool", "HOME": "/Users/admin"}
        roots = scan.builder_roots(env, "/var/folders/hy/6y23/0/")
        self.assertEqual(roots, [
            "/Users/admin/actions-runner/", "/Users/admin/actions-runner/_work/vellum/",
            "/Users/admin/actions-runner/_work/_temp/", "/Users/admin/actions-runner/_work/_tool/",
            "/var/folders/hy/6y23/", "/private/var/folders/hy/6y23/",
            "/Users/admin/Library/", "/Users/admin/.",
        ])
        kept, dropped = scan.usable_needles(roots, "/Users/admin")
        self.assertIn("/Users/admin/actions-runner/", kept)
        self.assertEqual(dropped, [])
        # A hosted runner: the runner root is the home, so it is dropped.
        hosted = {"RUNNER_WORKSPACE": "/Users/runner/work/vellum", "RUNNER_TEMP": "/Users/runner/work/_temp",
                  "RUNNER_TOOL_CACHE": "/Users/runner/hostedtoolcache", "HOME": "/Users/runner"}
        kept, dropped = scan.usable_needles(scan.builder_roots(hosted, "/var/folders/ab/cd/0/"), "/Users/runner")
        self.assertEqual(dropped, ["/Users/runner/"])
        self.assertNotIn("/Users/runner/", kept)


if __name__ == "__main__":
    unittest.main()
