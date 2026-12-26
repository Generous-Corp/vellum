#!/usr/bin/env python3
"""The Linux and Windows SDKs hold every macOS SDK file but the listed ones."""

from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import render_release_notes as release_notes  # noqa: E402
import sdk_platform_differences as differences  # noqa: E402
from test_desktop_sdk_release import FINALIZER, matrix_of, step_script  # noqa: E402

LIST = HERE / "sdk_platform_differences.json"
MAC = ("sdk/bin/vellum", "sdk/lib/libvellum-gpu.dylib", "sdk/lib/libvellum-value.a", "sdk/bin/tool", "ui/index.js")
LINUX = ("sdk/bin/vellum", "sdk/lib/libvellum-gpu.so", "sdk/lib/libvellum-value.a", "sdk/bin/tool")
WINDOWS = ("sdk/bin/vellum.cmd", "sdk/bin/vellum-gpu.dll", "sdk/lib/vellum-value.lib", "sdk/bin/tool.exe",
           "sdk/lib/vellum-gpu.lib")
DOCUMENT = {"schema": differences.SCHEMA, "missing": [
    {"platforms": ["linux", "windows"], "files": ["ui/*"], "reason": "No app toolkit."}]}


def write_archive(path: Path, names: tuple[str, ...]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as archive:
        for name in names:
            archive.addfile(tarfile.TarInfo(name), io.BytesIO())
    return path


class Names(unittest.TestCase):
    def test_platform_spellings_of_one_file_are_equal(self) -> None:
        for expected, names in {
            "sdk/mirror/lib/vellum-mirror-canvas-IDENTITY.SHARED": (
                "sdk/mirror/lib/libvellum-mirror-canvas-dc41860bd1a2.dylib",
                "sdk/mirror/lib/libvellum-mirror-canvas-13838035057e.so",
                "sdk/mirror/bin/vellum-mirror-canvas-13838035057e.dll"),
            "sdk/lib/vellum-value.ARCHIVE": ("sdk/lib/libvellum-value.a", "sdk/lib/vellum-value.lib"),
            "sdk/bin/tool": ("sdk/bin/tool", "sdk/bin/tool.exe", "sdk/bin/tool.cmd"),
            "metadata.json": ("metadata.json",),
        }.items():
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(differences.portable_name(name), expected)


class Comparison(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def compare(self, linux=LINUX, windows=WINDOWS, document=DOCUMENT) -> subprocess.CompletedProcess[str]:
        (self.root / "list.json").write_text(json.dumps(document))
        return subprocess.run(
            [sys.executable, "-I", str(HERE / "sdk_platform_differences.py"), "--list", str(self.root / "list.json"),
             "--reference", str(write_archive(self.root / "mac.tar.gz", MAC)),
             "--archive", f"linux-x64={write_archive(self.root / 'linux.tar.gz', linux)}",
             "--archive", f"windows-arm64={write_archive(self.root / 'windows.tar.gz', windows)}"],
            capture_output=True, text=True)

    def test_listed_differences_and_extra_files_pass(self) -> None:
        done = self.compare()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.count("every file of the macOS SDK"), 2)

    def test_a_missing_file_names_the_platform_and_the_file(self) -> None:
        for gone in LINUX:
            with self.subTest(gone=gone):
                done = self.compare(linux=tuple(name for name in LINUX if name != gone))
                self.assertEqual(done.returncode, 1)
                self.assertIn(f"linux-x64 SDK: missing, and not listed: {differences.portable_name(gone)}\n", done.stderr)
                self.assertNotIn("windows-arm64 SDK: missing", done.stderr)
        # The import library does not stand in for the DLL.
        done = self.compare(windows=tuple(name for name in WINDOWS if name != "sdk/bin/vellum-gpu.dll"))
        self.assertIn("windows-arm64 SDK: missing, and not listed: sdk/lib/vellum-gpu.SHARED\n", done.stderr)

    def test_an_entry_that_no_longer_applies_fails(self) -> None:
        done = self.compare(linux=(*LINUX, "ui/index.js"))
        self.assertEqual(done.returncode, 1)
        self.assertIn("linux-x64 SDK: listed as missing, but nothing matches: ui/*", done.stderr)

    def test_an_entry_counts_only_for_its_platforms(self) -> None:
        document = copy.deepcopy(DOCUMENT)
        document["missing"][0]["platforms"] = ["windows"]
        done = self.compare(document=document)
        self.assertIn("linux-x64 SDK: missing, and not listed: ui/index.js", done.stderr)
        self.assertNotIn("windows-arm64 SDK: missing", done.stderr)

    def test_a_malformed_or_broad_list_is_refused(self) -> None:
        for change in ({"reason": " "}, {"files": []}, {"platforms": ["android"]}, {"files": ["*"]},
                       {"files": ["sdk/bin/*"]}, {"files": ["sdk/lib/[a-z]*"]}, {"files": ["ui/*"], "note": "x"}):
            with self.subTest(change=change):
                document = copy.deepcopy(DOCUMENT)
                document["missing"][0].update(change)
                done = self.compare(document=document)
                self.assertEqual(done.returncode, 1)
                self.assertIn("SDK comparison failed", done.stderr)

    def test_the_committed_list_is_valid_for_both_platforms(self) -> None:
        document = json.loads(LIST.read_text())
        for family in differences.FAMILIES:
            patterns = differences.allowed_patterns(document, family)
            self.assertEqual(len(patterns), len(set(patterns)))

    def test_the_release_notes_name_the_platforms_without_design_tools(self) -> None:
        listed = {platform for entry in json.loads(LIST.read_text())["missing"]
                  if "sdk/bin/vellum-design-tool" in entry["files"] for platform in entry["platforms"]}
        self.assertEqual(listed, {family.lower() for family in release_notes.WITHOUT_DESIGN_TOOLS})
        for platform in differences.FAMILIES:
            name = f"vellum-sdk-1.2.3-{platform}-x64.tar.gz"
            files = LINUX if platform == "linux" else WINDOWS
            path = write_archive(self.root / name, files)
            notes = release_notes.render("Generous-Corp/vellum", "v1.2.3", {name}, package_paths={name: path})
            with self.subTest(platform=platform):
                self.assertEqual("has no design import tools" in notes, platform in listed)
                self.assertIn(f"The Vellum SDK for {platform.title()} also has no design import tools", notes)
                self.assertIn("Contains: CLI, GPU renderer.", notes)
                self.assertIn("Not packaged:", notes)
                self.assertNotIn("includes everything", notes)


class FinalizerStep(unittest.TestCase):
    STEP = "Compare the Linux and Windows SDKs with the macOS SDK"

    def run_step(self, root: Path, *platforms: str) -> subprocess.CompletedProcess[str]:
        fake = ('git() { [ "$*" = "show $SOURCE_COMMIT:scripts/sdk_platform_differences.json" ] || return 1; '
                'cat "$RUNNER_TEMP/tagged-list.json"; }\n')
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", fake + step_script(FINALIZER, self.STEP)], cwd=ROOT,
            capture_output=True, text=True,
            env={**os.environ, "RUNNER_TEMP": str(root), "SOURCE_COMMIT": "a" * 40, "RELEASE_VERSION": "1.2.3",
                 "RELEASE_MATRIX": matrix_of(*platforms)})

    def test_the_step_judges_every_desktop_sdk_by_the_tagged_list(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tagged-list.json").write_text(json.dumps(DOCUMENT))
            for platform, names in (("darwin-universal", MAC), ("linux-x64", LINUX), ("windows-x64", WINDOWS)):
                write_archive(root / f"gpu/{platform}/vellum-sdk-1.2.3-{platform}.tar.gz", names)
            done = self.run_step(root, "linux-x64", "windows-x64")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("windows-x64 SDK: every file", done.stdout)
            write_archive(root / "gpu/windows-x64/vellum-sdk-1.2.3-windows-x64.tar.gz", WINDOWS[1:])
            done = self.run_step(root, "linux-x64", "windows-x64")
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("windows-x64 SDK: missing, and not listed: sdk/bin/vellum\n", done.stderr)

    def test_a_release_without_desktop_sdks_skips_the_comparison(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            done = self.run_step(Path(directory))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("no Linux or Windows SDK", done.stdout)


if __name__ == "__main__":
    unittest.main()
