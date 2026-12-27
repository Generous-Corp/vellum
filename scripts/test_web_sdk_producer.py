#!/usr/bin/env python3
"""Check the web SDK qualification and publication boundaries."""

from __future__ import annotations

from pathlib import Path
import io
import os
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sdk_release_matrix as release  # noqa: E402
import render_release_notes as notes  # noqa: E402
import web_sdk_producer as web  # noqa: E402


class ReleaseTable(unittest.TestCase):
    def test_web_qualification_does_not_enable_tag_publication(self) -> None:
        source = (web.ROOT / release.DESKTOP_TABLE_SOURCE).read_text()
        expected = {"web-wasm32": {"enabled": False, "runner": "ubuntu-24.04"}}
        self.assertEqual(release.WEB_RELEASE_LEGS, expected)
        self.assertEqual(release.web_release_table(source, required=True), expected)
        self.assertNotIn("web-wasm32", dict(release.desktop_legs_from_table(source)))

    def test_web_publication_refuses_a_switch_without_a_validator(self) -> None:
        source = "DESKTOP_RELEASE_LEGS = " + repr(release.DESKTOP_RELEASE_LEGS)
        self.assertEqual(release.desktop_legs_from_table(source), [])
        enabled = {"web-wasm32": {"enabled": True, "runner": "ubuntu-24.04"}}
        with self.assertRaisesRegex(ValueError, "requires a release validator"):
            release.desktop_legs_from_table(source + "\nWEB_RELEASE_LEGS = " + repr(enabled))

    def test_malformed_web_rows_are_refused(self) -> None:
        for row in (
            '{"enabled": False, "runner": "macos-latest"}',
            '{"enabled": False, "enabled": True, "runner": "ubuntu-24.04"}',
            '{"runner": "ubuntu-24.04"}',
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                release.web_release_table(f'WEB_RELEASE_LEGS = {{"web-wasm32": {row}}}')


class Notes(unittest.TestCase):
    def test_the_notes_link_the_web_archive_and_name_the_tested_browser(self) -> None:
        name = "vellum-sdk-0.2.99-web-wasm32.tar.gz"
        row = next(line for line in notes.render("o/r", "v0.2.99", {name}).splitlines() if "| Web/Wasm |" in line)
        self.assertIn(f"/v0.2.99/{name})", row)
        self.assertIn("| Tested with Chrome on macOS |", row)


class Workflow(unittest.TestCase):
    def test_pinned_browser_proof_precedes_artifact_retention(self) -> None:
        workflows = web.ROOT / ".github/workflows"
        workflow = yaml.safe_load((workflows / "sdk-web-release.yml").read_text())
        self.assertEqual(workflow[True], {"workflow_dispatch": None})
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        job = workflow["jobs"]["sdk-web-wasm32-release"]
        self.assertEqual(job["runs-on"], release.WEB_RELEASE_LEGS["web-wasm32"]["runner"])
        build, installed, pin, proof, upload = job["steps"][-5:]
        self.assertIn('cmp "${archive[0]}"', build["run"])
        self.assertIn("validate-installed", installed["run"])
        self.assertIn("web-sdk-consumer", installed["run"])
        self.assertIn("sdk-consumer/page", proof["run"])
        self.assertEqual(proof["env"]["VELLUM_REQUIRE_CHROME_PROVENANCE"], "1")
        self.assertIn("run_browser_test.py", proof["run"])
        self.assertIn("set -euo pipefail", proof["run"])
        version = pin["with"]["chrome-version"]
        self.assertIn(f"chrome-version: {version}", (workflows / "gpu-macos.yml").read_text())
        self.assertIn(f"--requested-version {version}", proof["run"])
        self.assertTrue(upload["uses"].startswith("actions/upload-artifact@"))


class InstalledConsumer(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.archive = self.root / "sdk.tar.gz"
        self.work = self.root / "consumer"

    def pack(self, *members: tarfile.TarInfo) -> None:
        with tarfile.open(self.archive, "w:gz") as package:
            for member in members:
                package.addfile(member, io.BytesIO(b"x"))
        digest = web.payload.sha256(self.archive)
        (self.root / "SHA256SUMS").write_text(f"{digest}  {self.archive.name}\n")

    def test_archive_output_ignores_source_timestamp(self) -> None:
        tree = self.root / "files"
        tree.mkdir()
        source = tree / "editor.cpp"
        source.write_text("content")
        web.write_archive(tree, self.archive)
        other = self.root / "again.tar.gz"
        os.utime(source, (1, 1))
        web.write_archive(tree, other)
        self.assertEqual(self.archive.read_bytes(), other.read_bytes())

    def test_a_changed_archive_stops_before_install(self) -> None:
        self.pack()
        self.archive.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            web.validate(self.archive, self.work)
        self.assertFalse(self.work.exists())

    def test_archive_links_and_aliases_are_rejected(self) -> None:
        link = tarfile.TarInfo("example")
        link.type = tarfile.SYMTYPE
        link.linkname = "/tmp"
        for members in ((link,), (tarfile.TarInfo("../escape"),),
                        (tarfile.TarInfo("example"), tarfile.TarInfo("EXAMPLE"))):
            with self.subTest(members=members):
                self.pack(*members)
                with self.assertRaises(ValueError):
                    web.unpack(self.archive, self.work)
                self.assertFalse(self.work.exists())

    def test_build_uses_only_the_extracted_example_and_package(self) -> None:
        self.pack(tarfile.TarInfo("example/CMakeLists.txt"))
        page = self.work / "page"

        def run(arguments: list[str], *, cwd: Path) -> None:
            self.assertEqual(cwd, self.work)
            if arguments[:2] == ["emcmake", "cmake"]:
                self.assertIn(str(self.work / "sdk/example"), arguments)
                self.assertIn(f"-DVellumWebView_ROOT={self.work / 'sdk/web/view'}", arguments)
            else:
                self.assertEqual(arguments, ["cmake", "--build", str(page)])
                page.mkdir()
                for name in ("index.html", "editor.js", "editor.wasm"):
                    (page / name).write_bytes(b"x")

        with mock.patch.object(web.payload, "run", side_effect=run) as command:
            web.validate(self.archive, self.work)
        self.assertEqual(command.call_count, 2)


if __name__ == "__main__":
    unittest.main()
