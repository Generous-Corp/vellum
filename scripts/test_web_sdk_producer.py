#!/usr/bin/env python3
"""Check the web SDK qualification and publication boundaries."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(1, str(Path(__file__).resolve().parents[1] / "cli"))
import install_core  # noqa: E402
import render_release_notes as notes  # noqa: E402
import sdk_release_matrix as release  # noqa: E402
import test_build_web_payload  # noqa: E402
import vellum_browser  # noqa: E402
import web_sdk_producer as web  # noqa: E402


COMMIT, VERSION, WEB = "a" * 40, "0.2.99", "web-wasm32"
RENDERER = {"sha256": "c" * 64, "archives": {}}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ReleaseTable(unittest.TestCase):
    def table(self, enabled: bool) -> str:
        """The profile's two tables, as a tagged source with the web row on or off."""
        web_row = {WEB: {**release.WEB_RELEASE_LEGS[WEB], "enabled": enabled}}
        return f"DESKTOP_RELEASE_LEGS = {release.DESKTOP_RELEASE_LEGS!r}\nWEB_RELEASE_LEGS = {web_row!r}\n"

    def test_the_release_and_the_profile_hold_the_same_row(self) -> None:
        source = (web.ROOT / release.DESKTOP_TABLE_SOURCE).read_text()
        self.assertEqual(release.WEB_RELEASE_LEGS, release.web_release_table(source, required=True))

    def test_the_row_alone_adds_the_leg(self) -> None:
        off = release.desktop_legs_from_table(self.table(False))
        self.assertNotIn(WEB, dict(off))
        self.assertEqual(release.desktop_legs_from_table(self.table(True)), [*off, (WEB, f"vellum-gpu-{WEB}-evidence")])

    def test_a_source_without_the_table_has_no_web_leg_until_the_release_enables_it(self) -> None:
        source = f"DESKTOP_RELEASE_LEGS = {release.DESKTOP_RELEASE_LEGS!r}"
        with mock.patch.dict(release.WEB_RELEASE_LEGS[WEB], enabled=False):
            self.assertNotIn(WEB, dict(release.desktop_legs_from_table(source)))
        with mock.patch.dict(release.WEB_RELEASE_LEGS[WEB], enabled=True), \
                self.assertRaisesRegex(ValueError, "web release table does not mention web-wasm32"):
            release.desktop_legs_from_table(source)

    def test_malformed_web_rows_are_refused(self) -> None:
        for row in (
            '{"enabled": False, "runner": "macos-latest"}',
            '{"enabled": False, "enabled": True, "runner": "ubuntu-24.04"}',
            '{"runner": "ubuntu-24.04"}',
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                release.web_release_table(f'WEB_RELEASE_LEGS = {{"web-wasm32": {row}}}')


# Execute only this fixed example. A guide edit must fail the comparison first.
DOWNLOAD_COMMAND = r"""archive=vellum-sdk-0.2.17-web-wasm32.tar.gz
entry=$(awk -v file="$archive" '
    NF == 2 && $2 == file { row = $0; matches++ }
    END { if (matches != 1) exit 1; print row }
' SHA256SUMS) && printf '%s\n' "$entry" | sha256sum -c -
"""


class Notes(unittest.TestCase):
    def test_an_altered_download_command_is_rejected_before_execution(self) -> None:
        guide = (web.ROOT / "docs/web/web-release-design.md").read_text(encoding="utf-8")
        changed = guide.replace("sha256sum -c -", "sha256sum -c SHA256SUMS", 1)
        self.assertNotEqual(guide, changed)
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(subprocess, "run") as run:
            with self.assertRaises(AssertionError):
                self.check_download(changed, Path(temp))
            run.assert_not_called()

    def check_download(self, guide: str, root: Path) -> subprocess.CompletedProcess[str]:
        command = guide.split("## Build an editor", 1)[1].split("```sh\n", 1)[1].split("```", 1)[0]
        self.assertEqual(command, DOWNLOAD_COMMAND)
        return subprocess.run(["sh", "-c", DOWNLOAD_COMMAND], cwd=root, capture_output=True,
                              text=True, timeout=30, check=False)

    def test_the_download_instructions_check_only_the_named_archive(self) -> None:
        guide = (web.ROOT / "docs/web/web-release-design.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "vellum-sdk-0.2.17-web-wasm32.tar.gz"
            archive.write_bytes(b"browser SDK")
            entry = release.checksum_line(archive)
            other = entry.replace(archive.name, "install_core.py") + entry.replace("0.2.17", "0.2.170")
            for label, rows, valid in (
                ("only the browser archive downloaded", other + entry, True),
                ("missing", other, False),
                ("duplicate", entry + other + entry, False),
                ("mismatch", other + "0" * 64 + entry[64:], False),
            ):
                with self.subTest(label=label):
                    (root / "SHA256SUMS").write_text(rows, encoding="ascii")
                    result = self.check_download(guide, root)
                    self.assertEqual(result.returncode == 0, valid, result.stdout + result.stderr)
                    self.assertEqual(f"{archive.name}: OK" in result.stdout, valid)

    def test_the_notes_link_the_web_archive_and_name_the_tested_browser(self) -> None:
        name = "vellum-sdk-0.2.99-web-wasm32.tar.gz"
        members = {name: ["web/manifest.json"],
                   "vellum-sdk-0.2.99-darwin-arm64.tar.gz": ["web/manifest.json", "bin/vellum"]}
        with tempfile.TemporaryDirectory() as temp:
            archives = {archive: Path(temp) / archive for archive in members}
            for archive, path in archives.items():
                with tarfile.open(path, "w:gz") as package:
                    for member in members[archive]:
                        package.addfile(tarfile.TarInfo(member))
            text = notes.render("o/r", "v0.2.99", set(members), package_paths=archives)
        self.assertIn("- **Web/Wasm**: Screen readers cannot read an editor, ", text)
        row = next(line for line in text.splitlines() if "| Web/Wasm |" in line)
        self.assertIn(f"/v0.2.99/{name})", row)
        self.assertIn("| Tested with Chrome on macOS |", row)
        self.assertIn("- **Web/Wasm wasm32**: only the files for web output.", text)

    def test_a_release_without_the_web_sdk_keeps_the_row_it_was_published_with(self) -> None:
        for version in ("0.2.14", "0.2.15"):
            page = (web.ROOT / f"docs/releases/v{version}.md").read_text().splitlines()
            published = next(line for line in page if line.startswith("| Web/Wasm |")).split("|")[1:4]
            text = notes.render("o/r", f"v{version}", set(), package_paths={})
            row = next(line for line in text.splitlines() if line.startswith("| Web/Wasm |"))
            self.assertEqual(row.split("|")[1:4], published)
        older = {"vellum-sdk-0.2.5-wasm32.zip"}
        self.assertIn("| wasm32 | WebAssembly-capable browser |", notes.render("o/r", "v0.2.5", older))


class Evidence(unittest.TestCase):
    """The release's own check of what the producer uploads, on a small stand-in for it."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.folder = self.root / "gpu" / WEB
        header = "view/include/vellum/view/view.hpp"
        payload = {name: name.encode() for name in (*release.WEB_PAYLOAD_FILES, *install_core.WEB_VIEW_REQUIRED, header)}
        payload[install_core.WEB_VIEW_INVENTORY] = header.removeprefix("view/include/").encode() + b"\n"
        self.files = {**{f"web/{name}": data for name, data in payload.items()},
                      **{name: b"text\n" for name in release.WEB_SDK_FILES}}
        self.renderer = {**RENDERER, "archives": {name: digest(payload[f"view/lib/{name}"])
                                                  for name in install_core.WEB_VIEW_SKIA_ARCHIVES}}

    def write(self, files: dict | None = None, *, manifest: dict | None = None, receipt: dict | None = None,
              listed: dict | None = None, extra: tarfile.TarInfo | None = None) -> None:
        """Pack `files` with a manifest of `listed` and a receipt for the result, then apply the changes."""
        files = self.files if files is None else files
        records = {name[4:]: {"sha256": digest(data), "size": len(data)}
                   for name, data in (files if listed is None else listed).items() if name.startswith("web/")}
        value = {"schema": "vellum.web-payload.v1", "source_commit": COMMIT, "compiler": "emcc 7.0.0",
                 "backend": "wasm-shared-cpp-core+canvas2d-shell",
                 "files": {name: row for name, row in records.items() if not name.startswith("view/")},
                 "view": {name: row for name, row in records.items() if name.startswith("view/")}, **(manifest or {})}
        files = {**files, "web/manifest.json": json.dumps(value).encode()}
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(parents=True)
        self.archive = self.folder / f"vellum-sdk-{VERSION}-{WEB}.tar.gz"
        with tarfile.open(self.archive, "w:gz") as package:
            for name, data in files.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                package.addfile(member, io.BytesIO(data))
            if extra is not None:
                package.addfile(extra)
        packed = self.archive.read_bytes()
        (self.folder / "SHA256SUMS").write_text(f"{digest(packed)}  {self.archive.name}\n")
        self.receipt = {"source_commit": COMMIT, "renderer_sha256": RENDERER["sha256"], "archive": self.archive.name,
                        "archive_sha256": digest(packed), "archive_bytes": len(packed),
                        "content_bytes": sum(map(len, files.values())),
                        "core_wasm_bytes": len(files.get("web/vellum_web_core.wasm", b"")), **(receipt or {})}
        self.put("web-sdk-build.json", self.receipt)
        self.browser = {**release.WEB_BROWSER, "executable_sha256": "e" * 64}
        self.put("browser-provenance.json", self.browser)
        (self.folder / "browser-result.txt").write_text(release.WEB_BROWSER_RESULT)

    def put(self, name: str, value: object) -> None:
        (self.folder / name).write_text(json.dumps(value))

    def check(self) -> dict:
        return release.verify_web_sdk(self.folder, VERSION, WEB, COMMIT, self.renderer)

    def refuse(self, message: str) -> None:
        with self.assertRaisesRegex((ValueError, KeyError), message):
            self.check()

    def without(self, name: str) -> dict[str, bytes]:
        return {key: data for key, data in self.files.items() if key != name}

    def test_the_whole_evidence_passes(self) -> None:
        self.write()
        record = self.check()
        self.assertEqual((record["build"], record["browser"]), (self.receipt, self.browser))
        self.assertEqual((record["ok"], record["target"], record["browser_checks"]), (True, WEB, 3))

    def test_an_archive_that_is_not_the_declared_set_is_refused(self) -> None:
        link = tarfile.TarInfo("web/link")
        link.type, link.linkname = tarfile.SYMTYPE, "/tmp"
        header = "web/view/include/vellum/view/view.hpp"
        skia = "web/view/lib/libskia.a"
        for name, changes, message in (
                *((f"no {name}", {"files": self.without(name)}, "license, document or example")
                  for name in sorted(release.WEB_SDK_FILES)),
                ("an empty license", {"files": {**self.files, "licenses/musl.txt": b" \n"}}, "license, document"),
                ("another file", {"files": {**self.files, "example/run.sh": b"x"}}, "license, document or example"),
                ("another payload file", {"files": {**self.files, "web/more.js": b"x"}}, "differ from its manifest"),
                ("an unlisted file", {"listed": self.without(header)}, "differ from its manifest"),
                ("a missing file", {"files": self.without(header), "listed": self.files}, "differ from its manifest"),
                ("a changed file", {"files": {**self.files, header: b"// changed"}, "listed": self.files},
                 "differ from its manifest"),
                ("a header both lists omit", {"files": self.without(header)}, "missing headers"),
                ("no View library", {"files": {key: data for key, data in self.files.items() if "/view/" not in key}},
                 "View library: no files"),
                ("another Skia", {"files": {**self.files, skia: b"other"}}, "renderer lock: libskia.a"),
                ("another commit's manifest", {"manifest": {"source_commit": "b" * 40}}, "manifest differs"),
                ("another schema", {"manifest": {"schema": "vellum.web-payload.v2"}}, "manifest differs"),
                ("another backend", {"manifest": {"backend": "x"}}, "manifest differs"),
                ("no compiler", {"manifest": {"compiler": " "}}, "manifest differs"),
                ("another manifest field", {"manifest": {"note": "x"}}, "manifest differs"),
                ("a member path escape", {"files": {**self.files, "web/../../x": b"x"}}, "invalid archive paths"),
                ("a repeated member", {"files": {**self.files, "web/INDEX.html": b"x"}}, "collide"),
                ("a link", {"extra": link}, "more than files and folders")):
            with self.subTest(name):
                self.write(**changes)
                self.refuse(message)

    def test_evidence_that_is_a_link_is_refused(self) -> None:
        self.write()
        (self.folder / "SHA256SUMS").rename(self.root / "outside")
        (self.folder / "SHA256SUMS").symlink_to(self.root / "outside")
        self.refuse("evidence files differ")

    def test_a_receipt_that_does_not_describe_the_archive_is_refused(self) -> None:
        self.write()
        good = self.receipt
        for changes in ({"source_commit": "b" * 40}, {"renderer_sha256": "d" * 64}, {"archive": "x.tar.gz"},
                        {"archive_sha256": "0" * 64}, {"archive_bytes": 1}, {"content_bytes": good["content_bytes"] - 1},
                        {"content_bytes": float(good["content_bytes"])}, {"core_wasm_bytes": True}, {"note": "x"}):
            with self.subTest(changes=changes):
                self.write(receipt=changes)
                self.refuse("build receipt differs")
        for missing in good:
            with self.subTest(missing=missing):
                self.put("web-sdk-build.json", {key: value for key, value in good.items() if key != missing})
                self.refuse("build receipt differs")
        self.write()
        self.archive.write_bytes(self.archive.read_bytes() + b"x")
        self.refuse("checksum differs")
        self.write()
        for change in (self.folder / "more.txt").touch, (self.folder / "browser-result.txt").unlink:
            self.write()
            change()
            self.refuse("evidence files differ")

    def test_only_a_complete_run_of_the_pinned_chrome_passes(self) -> None:
        self.write()
        for changes in ({"version": "151.0.7922.48"}, {"requested_version": "151.0.7922.48"}, {"product": "Chromium"},
                        {"source_action": "browser-actions/setup-chrome@" + "0" * 40}, {"executable_sha256": "e"},
                        {"schema": "x"}, {"note": "x"}):
            with self.subTest(changes=changes):
                self.put("browser-provenance.json", {**self.browser, **changes})
                self.refuse("not the pinned Chrome")
        self.put("browser-provenance.json", self.browser)
        for text in ("", "index.html?test: 0 checks\n", "index.html?test: 13 checks\n", "FAIL x\nindex.html?test: 3 checks\n",
                     "index.html?test: 3 checks\nERROR x\n", "index.html?test: 3 checks"):
            with self.subTest(text=text):
                (self.folder / "browser-result.txt").write_text(text)
                self.refuse("did not pass its three checks")

    def test_an_enabled_leg_passes_validation_and_the_finalizer(self) -> None:
        self.write()
        row = {"platform": WEB, "source_artifact": f"vellum-gpu-{WEB}-evidence"}
        env = {"RELEASE_MATRIX": json.dumps({"include": [row]}), "RUNNER_TEMP": str(self.root),
               "RELEASE_VERSION": VERSION, "SOURCE_COMMIT": COMMIT}
        self.folder.rename(self.root / "download")  # The validation job unpacks its one leg straight into gpu/.
        self.folder.parent.rmdir()
        (self.root / "download").rename(self.root / "gpu")

        def command(name: str, *platform: str) -> int:
            with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["x", name, *platform]), \
                    mock.patch.object(release, "web_renderer", return_value=self.renderer) as lock, \
                    contextlib.redirect_stdout(self.printed), contextlib.redirect_stderr(self.printed):
                result = release.main()
            for call in lock.call_args_list:
                self.assertEqual(call.args, (COMMIT,))
            return result

        self.printed = io.StringIO()
        self.assertEqual(command("validate-web-sdk", "--platform", "darwin-arm64"), 1)
        self.assertEqual(command("validate-web-sdk", "--platform", WEB), 0, self.printed.getvalue())
        trusted = release.trusted_leg(self.root, WEB)
        trusted.mkdir(parents=True)
        record = trusted / "trusted-sdk-verification.json"
        (self.root / record.name).rename(record)
        (self.root / "gpu").rename(self.root / "download")
        (self.root / "gpu").mkdir()
        (self.root / "download").rename(self.folder)
        for name in release.INSTALLERS:
            (self.root / "trusted" / name).write_text(name)
        self.assertEqual(command("verify-sdk", "--platform", WEB), 0, self.printed.getvalue())
        self.assertEqual(command("checksums"), 0, self.printed.getvalue())
        self.assertIn(f"  {self.archive.name}\n", (self.root / "trusted/SHA256SUMS").read_text())
        self.printed = io.StringIO()
        self.assertEqual(command("assets"), 0)
        assets = dict(line.split("=", 1) for line in self.printed.getvalue().splitlines())
        self.assertEqual({name: path for name, path in assets.items() if WEB in name}, {
            self.archive.name: str(self.folder / self.archive.name), f"sdk-verification-{WEB}.json": str(record)})
        record.write_text(json.dumps({**json.loads(record.read_text()), "browser_checks": 3.0}))
        self.assertEqual(command("verify-sdk", "--platform", WEB), 1)
        self.assertIn("differs from the validated one", self.printed.getvalue())

    def test_the_renderer_comes_from_the_release_sources_lock(self) -> None:
        lock = json.loads((web.ROOT / "gpu-runtime/renderer-lock.json").read_text())
        row = lock["platforms"]["wasm32"]
        with mock.patch.object(release.subprocess, "check_output", return_value=json.dumps(lock).encode()) as read:
            self.assertEqual(release.web_renderer(COMMIT), row)
            self.assertEqual(read.call_args.args[0], ["git", "show", f"{COMMIT}:gpu-runtime/renderer-lock.json"])
            del row["archives"]["libskia.a"]
            read.return_value = json.dumps(lock).encode()
            with self.assertRaisesRegex(ValueError, "no complete wasm32 row"):
                release.web_renderer(COMMIT)
        with self.assertRaisesRegex(ValueError, "not a full commit"):
            release.web_renderer("main")


class Producer(unittest.TestCase):
    """What the producer makes is what the release expects."""

    def test_the_archive_holds_the_expected_files(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            sources = [root / "emsdk" / path for path in web.TOOLCHAIN_LICENSES.values()]
            sources += [root / f"build/_deps/{path}" for path in ("choc-src/LICENSE.md", "yoga-src/LICENSE")]
            for path in sources:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("text")
            (root / "stage").mkdir()
            with mock.patch.object(web.shutil, "which", return_value=str(root / "emsdk/emcc")):
                web.stage_licenses(root / "stage", root / "build")
            staged = {path.relative_to(root / "stage").as_posix() for path in (root / "stage").rglob("*") if path.is_file()}
            self.assertEqual(staged | {"README.md"} | {f"example/{name}" for name in web.EXAMPLE_FILES},
                             release.WEB_SDK_FILES)
            payload = test_build_web_payload.stand_in_build(root / "payload", COMMIT)
        self.assertEqual(set(payload["files"]), release.WEB_PAYLOAD_FILES)
        self.assertEqual(set(payload) - {"output"}, {"schema", "source_commit", "compiler", "backend", "files", "view"})

    def test_the_browser_run_is_the_expected_one(self) -> None:
        self.assertEqual((release.WEB_BROWSER["schema"], release.WEB_BROWSER["product"]),
                         (vellum_browser.SCHEMA, vellum_browser.CHROME_PRODUCT))
        page = (web.ROOT / "web/host/examples/sdk/index.html").read_text()
        self.assertEqual(release.WEB_BROWSER_RESULT, f"index.html?test: {page.count('report.checks++')} checks\n")

    def test_the_job_checks_the_installed_example_before_it_keeps_the_sdk(self) -> None:
        workflow = yaml.safe_load((web.ROOT / release.DESKTOP_WORKFLOW).read_text())
        job = workflow["jobs"]["web"]
        self.assertEqual((job["name"], job["needs"], job["if"], job["runs-on"]), (
            release.desktop_job(WEB), "select", "needs.select.outputs.web == 'true'", release.WEB_RELEASE_LEGS[WEB]["runner"]))
        renderer, build, installed, pin, proof, upload = job["steps"][-6:]
        self.assertLess(renderer["run"].index("verify_sdk_renderer_platform.sh"), renderer["run"].index("GITHUB_ENV"))
        self.assertIn('cmp "${archive[0]}"', build["run"])
        self.assertIn("validate-installed", installed["run"])
        self.assertIn("web-sdk-consumer", installed["run"])
        self.assertIn("sdk-consumer/page", proof["run"])
        self.assertEqual(proof["env"]["VELLUM_REQUIRE_CHROME_PROVENANCE"], "1")
        self.assertIn("--page 'index.html?test'", proof["run"])
        self.assertIn("set -euo pipefail", proof["run"])
        self.assertEqual((pin["uses"], pin["with"]["chrome-version"]),
                         (release.WEB_BROWSER["source_action"], release.WEB_BROWSER["version"]))
        self.assertIn(f"--requested-version {release.WEB_BROWSER['version']}", proof["run"])
        self.assertIn(f"--source-action {release.WEB_BROWSER['source_action']}", proof["run"])
        self.assertTrue(upload["uses"].startswith("actions/upload-artifact@"))
        self.assertEqual(upload["with"]["name"], f"vellum-gpu-{WEB}-evidence-attempt-${{{{ github.run_attempt }}}}")
        self.assertFalse([step["name"] for step in job["steps"] if "if" in step or "continue-on-error" in step])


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
