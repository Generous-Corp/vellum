#!/usr/bin/env python3
"""Tests for verify_rmlui_sdk_artifact.py and the builder's payload rules.

Each test builds a synthetic RmlUi SDK payload with the builder's own file
rules and archive writer, so no compiler runs. The first test is the positive
control: an archive built the way the builder builds one verifies. Every
other test changes one thing and must be refused for that reason.
"""

from __future__ import annotations

import gzip
import hashlib
import http.server
import io
import json
import os
import subprocess
from pathlib import Path
import sys
import tarfile
import tempfile
import threading
import unittest
import subprocess
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_rmlui_sdk_artifact as builder  # noqa: E402
from build_sdk_artifact import ArtifactError, payload_files, write_archive  # noqa: E402
import verify_rmlui_sdk_artifact as verifier  # noqa: E402

VERSION = "0.2.0"
NOTICE = ("# Third-party notices\n\nRmlUi, MIT License.\n\n"
          "Portions of this software are copyright © 2024 The FreeType Project "
          "(https://freetype.org). All rights reserved.\n"
          "FreeType is used under the FreeType License (FTL), electing it over "
          "the GPLv2 alternative.\n")
MIT = "MIT License\n\nPermission is hereby granted, free of charge, to any person ...\n"


def contents(relative: str) -> bytes:
    if relative.endswith("RmlUi-LICENSE.txt"):
        return MIT.encode()
    if relative.endswith("NOTICE-Native.md"):
        return NOTICE.encode()
    if relative.endswith(".cmake"):
        return b'set(_IMPORT_PREFIX "${CMAKE_CURRENT_LIST_DIR}/../../..")\n'
    return f"{relative}\n".encode()


class RmlUiSdkArtifactTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.payload = self.root / "payload"
        files = [path for path in builder.required_files() if path != builder.METADATA_NAME]
        files += ["include/RmlUi/Core/Element.h", "include/RmlUi/Core/Types.inl"]
        for relative in files:
            self.write(relative, contents(relative))

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, relative: str, data: bytes) -> None:
        path = self.payload / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def archive(self, *, version: str = VERSION, target: str = "darwin-arm64", metadata_edit=None) -> Path:
        metadata = {
            "schema": builder.METADATA_SCHEMA,
            "name": "vellum-rmlui-sdk",
            "version": VERSION,
            "target": "darwin-arm64",
            "source_commit": "0" * 40,
            "source_tree_clean": True,
            "package": "VellumRmlUiNative",
            "components": ["Native", "Metal"],
            "files": payload_files(self.payload),
        }
        if metadata_edit:
            metadata_edit(metadata)
        (self.payload / builder.METADATA_NAME).write_text(json.dumps(metadata), encoding="utf-8")
        output = self.root / "out" / builder.archive_name(version, target)
        write_archive(self.payload, output)
        (self.payload / builder.METADATA_NAME).unlink()
        return output

    def assert_refused(self, archive: Path, reason: str) -> None:
        with self.assertRaises(verifier.VerificationError) as caught:
            verifier.verify(archive)
        self.assertIn(reason, str(caught.exception))

    def test_an_archive_built_like_the_builder_verifies(self) -> None:
        result = verifier.verify(self.archive())
        self.assertEqual(result["version"], VERSION)
        self.assertEqual(result["files"], len(builder.required_files()) + 2)

    def test_an_intel_archive_verifies_and_one_of_the_other_architecture_does_not(self) -> None:
        archive = self.archive(target="darwin-x64", metadata_edit=lambda m: m.update(target="darwin-x64"))
        self.assertEqual(verifier.verify(archive)["target"], "darwin-x64")
        self.assert_refused(self.archive(target="darwin-x64"), "version or target differs from the archive name")
        self.assert_refused(self.archive(target="linux-x64"), "not an RmlUi SDK archive name")

    def test_universal_record_must_match_the_archive(self) -> None:
        archive = self.archive(target="darwin-universal", metadata_edit=lambda m: m.update(target="darwin-universal"))
        self.assertEqual(verifier.verify(archive)["target"], "darwin-universal")
        self.assert_refused(self.archive(target="darwin-universal"), "version or target differs")

    def test_universal_verification_requires_both_library_slices(self) -> None:
        archive = self.archive(target="darwin-universal", metadata_edit=lambda m: m.update(target="darwin-universal"))
        for arches in ("arm64 x86_64", "arm64", "x86_64"):
            with self.subTest(arches=arches), mock.patch.object(subprocess, "run",
                    return_value=subprocess.CompletedProcess([], 0, arches, "")):
                if arches == "arm64 x86_64":
                    verifier.verify(archive, check_architectures=True)
                else:
                    with self.assertRaisesRegex(verifier.VerificationError, "not arm64;x86_64"):
                        verifier.verify(archive, check_architectures=True)

    def test_each_mac_target_is_configured_for_its_own_architecture(self) -> None:
        for architecture in builder.MACOS_ARCHITECTURES.values():
            command = builder.configure_command(Path("r"), Path("b"), Path("p"), architecture=architecture)
            self.assertIn(f"-DCMAKE_OSX_ARCHITECTURES={architecture}", command)

    def test_a_vellum_sdk_rmlui_package_file_is_refused(self) -> None:
        self.write("lib/cmake/VellumRmlUi/VellumRmlUiConfig.cmake", b"x\n")
        self.assert_refused(self.archive(), "extra ['lib/cmake/VellumRmlUi/VellumRmlUiConfig.cmake']")

    def test_the_core_shared_library_is_refused(self) -> None:
        self.write("lib/libvellum-rmlui-core.dylib", b"x")
        self.assert_refused(self.archive(), "libvellum-rmlui-core.dylib")

    def test_a_missing_required_file_is_refused(self) -> None:
        (self.payload / "lib/libvellum-rmlui-metal.a").unlink()
        self.assert_refused(self.archive(), "missing ['lib/libvellum-rmlui-metal.a']")

    def test_a_non_header_under_the_rmlui_include_root_is_refused(self) -> None:
        self.write("include/RmlUi/Core/notes.txt", b"x\n")
        self.assert_refused(self.archive(), "include/RmlUi/Core/notes.txt")

    def test_a_member_changed_after_the_metadata_is_refused(self) -> None:
        def tamper(metadata: dict) -> None:
            for row in metadata["files"]:
                if row["path"] == "lib/librmlui.a":
                    row["sha256"] = "0" * 64
        self.assert_refused(self.archive(metadata_edit=tamper), "lib/librmlui.a: SHA-256")

    def test_a_metadata_list_that_omits_a_member_is_refused(self) -> None:
        def drop(metadata: dict) -> None:
            metadata["files"] = [row for row in metadata["files"] if row["path"] != "lib/librmlui.a"]
        self.assert_refused(self.archive(metadata_edit=drop), "file list differs")

    def test_an_archive_from_another_commit_or_version_is_refused(self) -> None:
        archive = self.archive()
        verifier.verify(archive, source_commit="0" * 40, expected_version=VERSION)
        with self.assertRaises(verifier.VerificationError) as caught:
            verifier.verify(archive, source_commit="1" * 40)
        self.assertIn("was built from", str(caught.exception))
        with self.assertRaises(verifier.VerificationError) as caught:
            verifier.verify(archive, expected_version="0.2.1")
        self.assertIn("not 0.2.1", str(caught.exception))

    def test_the_command_line_writes_a_verification_record(self) -> None:
        archive = self.archive()
        record = self.root / "record.json"
        with open(self.root / "stdout", "w") as sink:
            stdout, sys.stdout = sys.stdout, sink
            try:
                code = verifier.main(["--archive", str(archive), "--source-commit", "0" * 40,
                                      "--version", VERSION, "--output", str(record)])
            finally:
                sys.stdout = stdout
        self.assertEqual(code, 0)
        written = json.loads(record.read_text(encoding="utf-8"))
        self.assertEqual(written["schema"], "vellum.rmlui-sdk-verification.v1")
        self.assertEqual(written["source_commit"], "0" * 40)

    def test_binding_accepts_the_validated_bytes_and_refuses_others(self) -> None:
        archive = self.archive()
        record = self.root / "record.json"
        with open(self.root / "stdout", "w") as sink:
            stdout, sys.stdout = sys.stdout, sink
            try:
                self.assertEqual(verifier.main(["--archive", str(archive), "--source-commit", "0" * 40,
                                                "--output", str(record)]), 0)
            finally:
                sys.stdout = stdout
        checksum = self.root / "vellum-rmlui-sdk.sha256"
        args = ["--archive", str(archive), "--bind-record", str(record), "--source-commit", "0" * 40,
                "--checksum-output", str(checksum)]
        self.assertEqual(verifier.main(args), 0)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.assertEqual(checksum.read_text(encoding="utf-8"), f"{digest}  {archive.name}\n")
        # Another commit, other bytes, or another record shape is refused.
        with self.assertRaises(verifier.VerificationError):
            verifier.bind(archive, record, "1" * 40)
        counted = json.loads(record.read_text(encoding="utf-8"))
        record.write_text(json.dumps({**counted, "files": counted["files"] + 1}), encoding="utf-8")
        with self.assertRaisesRegex(verifier.VerificationError, "files count"):
            verifier.bind(archive, record, "0" * 40)
        record.write_text(json.dumps(counted), encoding="utf-8")
        archive.write_bytes(archive.read_bytes() + b"\0")
        with self.assertRaises(verifier.VerificationError) as caught:
            verifier.bind(archive, record, "0" * 40)
        self.assertIn("bytes differ", str(caught.exception))
        record.write_text(json.dumps({"schema": "something-else"}), encoding="utf-8")
        with self.assertRaises(verifier.VerificationError):
            verifier.bind(archive, record, "0" * 40)

    def test_the_release_workflow_steps_validate_and_bind_an_archive(self) -> None:
        # The sdk-release.yml steps themselves, as the release runs them.
        from test_release_dry_run import release_matrix, step_script
        hold = step_script("sdk-release.yml", "Hold the RmlUi SDK archive to the release source")
        bind = step_script("sdk-release.yml", "Bind the RmlUi SDK archive to its validated record")
        temp = self.root / "runner-temp"
        trusted = temp / "trusted/vellum-trusted-sdk-validation-darwin-arm64"
        for directory in ("gpu", "gpu/darwin-arm64", trusted):
            (temp / directory).mkdir(parents=True)
        archive = self.archive()
        published = temp / "gpu" / archive.name
        published.write_bytes(archive.read_bytes())
        (temp / "gpu/darwin-arm64" / archive.name).hardlink_to(published)
        repo = Path(__file__).resolve().parents[1]
        tools = self.root / "bin"
        tools.mkdir()
        lipo = tools / "lipo"
        lipo.write_text('#!/bin/sh\nprintf "%s\\n" "${FAKE_ARCHES:-arm64}"\n')
        lipo.chmod(0o755)
        env = dict(os.environ, PATH=f"{tools}{os.pathsep}{os.environ['PATH']}",
                   RUNNER_TEMP=str(temp), SOURCE_COMMIT="0" * 40,
                   RELEASE_PLATFORM="darwin-arm64",
                   RELEASE_VERSION=VERSION, RELEASE_MATRIX=release_matrix("darwin-arm64"),
                   RELEASE_ARCHIVE=f"vellum-sdk-{VERSION}-darwin-arm64.tar.gz")

        def run(script: str, **extra: str) -> subprocess.CompletedProcess:
            return subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=repo,
                                  env={**env, **extra}, capture_output=True, text=True, check=False)

        self.assertNotEqual(run(hold, FAKE_ARCHES="x86_64").returncode, 0)
        done = run(hold)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        record = temp / "trusted-rmlui-sdk-verification.json"
        self.assertEqual(json.loads(record.read_text(encoding="utf-8"))["archive"], archive.name)
        receipt = trusted / record.name
        receipt.write_bytes(record.read_bytes())
        done = run(bind)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        digest = hashlib.sha256(published.read_bytes()).hexdigest()
        checksum = trusted / "vellum-rmlui-sdk.sha256"
        self.assertEqual(checksum.read_text(encoding="utf-8"), f"{digest}  {archive.name}\n")
        valid = receipt.read_text(encoding="utf-8")
        fields = json.loads(valid)
        for member, bad_record in (
            *(("files", json.dumps({k: v for k, v in fields.items() if k != "files"} | edits))
              for edits in ({}, *({"files": v} for v in (None, False, True, 0, -1, 1.0, "1", fields["files"] - 1, fields["files"] + 1)))),
            ("target", json.dumps({**fields, "target": "darwin-x64"})),
            ("version", json.dumps({**fields, "version": "0.2.1"})),
            ("duplicate JSON key", '{"target": "darwin-x64", ' + valid[1:]),
        ):
            with self.subTest(member=member):
                checksum.unlink(missing_ok=True)
                receipt.write_text(bad_record, encoding="utf-8")
                done = run(bind)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn(member, done.stderr)
                self.assertFalse(checksum.exists())
        receipt.write_text(valid, encoding="utf-8")
        # The release commit must be the one the archive was built from, and
        # the bytes published must be the bytes validated.
        self.assertNotEqual(run(hold, SOURCE_COMMIT="1" * 40).returncode, 0)
        published.write_bytes(published.read_bytes() + b"\0")
        self.assertNotEqual(run(bind).returncode, 0)

    def test_a_name_that_disagrees_with_the_metadata_is_refused(self) -> None:
        self.assert_refused(self.archive(version="0.2.1"), "differs from the archive name")

    def test_freetype_without_its_licence_is_refused(self) -> None:
        (self.payload / builder.DOC_DIR / "FreeType-FTL.TXT").unlink()
        self.assert_refused(self.archive(), "FreeType-FTL.TXT")

    def test_a_notice_without_the_freetype_credit_is_refused(self) -> None:
        self.write(f"{builder.DOC_DIR}/NOTICE-Native.md", b"RmlUi, MIT License.\n")
        self.assert_refused(self.archive(), "The FreeType Project")

    def test_a_licence_that_is_not_mit_is_refused(self) -> None:
        self.write(f"{builder.DOC_DIR}/RmlUi-LICENSE.txt", b"All rights reserved.\n")
        self.assert_refused(self.archive(), "not RmlUi's MIT licence")

    def test_a_package_file_naming_a_build_path_is_refused(self) -> None:
        self.write(f"{builder.PACKAGE_DIR}/VellumRmlUiNativeTargets.cmake",
                   b'set(_IMPORT_PREFIX "/Users/someone/vellum/build")\n')
        self.assert_refused(self.archive(), "names a build or source path (/Users/)")

    def test_a_non_canonical_tar_stream_is_refused(self) -> None:
        archive = self.archive()
        raw = gzip.decompress(archive.read_bytes())
        rewritten = io.BytesIO()
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as source, \
                tarfile.open(fileobj=rewritten, mode="w", format=tarfile.PAX_FORMAT) as target:
            for member in source.getmembers():
                member.mtime = 1700000000
                target.addfile(member, source.extractfile(member) if member.isfile() else None)
        archive.write_bytes(gzip.compress(rewritten.getvalue(), mtime=0))
        self.assert_refused(archive, "not the canonical one")

    def test_an_unsafe_member_path_is_refused(self) -> None:
        archive = self.archive()
        raw = gzip.decompress(archive.read_bytes())
        rewritten = io.BytesIO()
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as source, \
                tarfile.open(fileobj=rewritten, mode="w", format=tarfile.PAX_FORMAT) as target:
            for member in source.getmembers():
                target.addfile(member, source.extractfile(member) if member.isfile() else None)
            escape = tarfile.TarInfo("../escape.h")
            escape.size = 1
            target.addfile(escape, io.BytesIO(b"x"))
        archive.write_bytes(gzip.compress(rewritten.getvalue(), mtime=0))
        self.assert_refused(archive, "unsafe path")

    def test_the_main_sdk_build_stays_free_of_rmlui(self) -> None:
        # The Vellum SDK's own build never turns on what the RmlUi SDK
        # carries, and its leak check still names RmlUi's files.
        import build_sdk_artifact as main_sdk
        from sdk_target_profile import PROFILES
        for target, profile in PROFILES.items():
            options = profile.configure_options(Path("/skia.tar.gz"))
            for option in ("VELLUM_RMLUI_NATIVE", "VELLUM_RMLUI_METAL", "VELLUM_RMLUI_FONTS",
                           "VELLUM_RMLUI_NATIVE_PACKAGE", "VELLUM_RMLUI_CPU"):
                self.assertFalse(any(item.startswith(f"-D{option}=") for item in options),
                                 f"{target}: {option}")
        for relative in ("include/RmlUi/Core.h", "lib/librmlui.a", "lib/librmlui_debugger.a",
                         "lib/libfreetype.a"):
            self.assertTrue(main_sdk.is_upstream_rmlui_path(relative), relative)

    def test_the_builder_refuses_the_same_payloads(self) -> None:
        # The builder applies the same file rules before it writes an archive.
        files = set(builder.required_files())
        builder.check_payload(files)
        with self.assertRaises(ArtifactError):
            builder.check_payload(files | {"lib/libvellum-rmlui-core.dylib"})
        with self.assertRaises(ArtifactError):
            builder.check_payload(files - {"lib/libvellum-rmlui-native.a"})

    def test_the_builder_accepts_rmlui_container_headers_and_refuses_its_package(self) -> None:
        # RmlUi bundles header-only containers with their licence under its
        # headers, which the archive carries; its own CMake package is not
        # part of the archive.
        files = set(builder.required_files())
        files |= {"include/RmlUi/Core/Containers/itlib/flat_map.hpp",
                  "include/RmlUi/Core/Containers/LICENSE.txt"}
        builder.check_payload(files)
        with self.assertRaises(ArtifactError):
            builder.check_payload(files | {"lib/cmake/RmlUi/RmlUiConfig.cmake"})
        with self.assertRaises(ArtifactError):
            builder.check_payload(files | {"include/RmlUi/Core/Other.txt"})


class PinnedDownloadTest(unittest.TestCase):
    """Runs rmlui/cmake/VellumDownloadPinned.cmake against a local server."""

    MODULE = (Path(__file__).resolve().parent.parent / "rmlui" / "cmake"
              / "VellumDownloadPinned.cmake")
    BODY = b"pinned header\n"

    def download(self, answers: list[tuple[int, bytes]], existing: bytes | None = None,
                 call: str | None = None):
        """Serve `answers` in order, repeating the last one. `call` replaces the
        direct call to the helper; it may use @URL@, @FILE@, @DIR@ and @SHA256@."""
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                status, body = answers[min(len(requests), len(answers) - 1)]
                requests.append(self.path)
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                target = root / "out" / "header.h"
                if existing is not None:
                    target.parent.mkdir()
                    target.write_bytes(existing)
                script = root / "run.cmake"
                text = call or 'vellum_download_pinned("@URL@/header.h" "@FILE@" "@SHA256@")\n'
                for name, value in {
                        "@URL@": f"http://127.0.0.1:{server.server_port}",
                        "@FILE@": target.as_posix(),
                        "@DIR@": target.parent.as_posix(),
                        "@SHA256@": hashlib.sha256(self.BODY).hexdigest()}.items():
                    text = text.replace(name, value)
                script.write_text(f'include("{self.MODULE.as_posix()}")\n{text}', encoding="utf-8")
                environment = os.environ | {"no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1"}
                result = subprocess.run(
                    ["cmake", "-DVELLUM_DOWNLOAD_RETRY_SECONDS=0", "-P", str(script)],
                    env=environment, capture_output=True, text=True, timeout=120)
                left = {path.name: path.read_bytes()
                        for path in (root / "out").glob("*")}
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
        return result, left, len(requests)

    def test_a_failed_attempt_is_tried_again(self) -> None:
        result, left, requests = self.download(
            [(503, b"busy"), (429, b"slow down"), (200, self.BODY)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(left, {"header.h": self.BODY})
        self.assertEqual(requests, 3)

    def test_a_file_left_by_a_failed_download_is_replaced(self) -> None:
        for stale in (b"", b"404: Not Found"):
            with self.subTest(stale=stale):
                result, left, requests = self.download([(200, self.BODY)], existing=stale)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(left, {"header.h": self.BODY})
                self.assertEqual(requests, 1)

    def test_a_matching_file_is_not_downloaded_again(self) -> None:
        result, left, requests = self.download([(503, b"busy")], existing=self.BODY)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(left, {"header.h": self.BODY})
        self.assertEqual(requests, 0)

    def test_the_rmlui_configure_replaces_a_stale_header(self) -> None:
        """Runs the real stb block, which must not skip the helper for a file that exists."""
        source = (self.MODULE.parent / "VellumRmlUiDependencies.cmake").read_text(encoding="utf-8")
        block = source[source.index("    # stb_image_write, used only"):
                       source.index("    set(VELLUM_RMLUI_STB_INCLUDE_DIR ")]
        directory = 'set(_stb_dir "${CMAKE_CURRENT_BINARY_DIR}/_deps/vellum_rmlui_stb")'
        url = "https://raw.githubusercontent.com/nothings/stb/${VELLUM_RMLUI_STB_COMMIT}"
        self.assertEqual((block.count(directory), block.count(url)), (1, 1))
        block = block.replace(directory, 'set(_stb_dir "@DIR@")').replace(url, "@URL@")
        block = block.replace("stb_image_write.h", "header.h")
        result, left, requests = self.download(
            [(200, self.BODY)], existing=b"",
            call='set(VELLUM_RMLUI_STB_IMAGE_WRITE_SHA256 "@SHA256@")\n' + block)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(left, {"header.h": self.BODY})
        self.assertEqual(requests, 1)

    def test_giving_up_leaves_no_file(self) -> None:
        result, left, requests = self.download([(503, b"busy")])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("in 5 attempts", " ".join(result.stderr.split()))
        self.assertEqual(left, {})
        self.assertEqual(requests, 5)

    def test_wrong_bytes_are_refused_at_once(self) -> None:
        result, left, requests = self.download([(200, b"something else\n")])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match its pinned SHA-256", " ".join(result.stderr.split()))
        self.assertEqual(left, {})
        self.assertEqual(requests, 1)


if __name__ == "__main__":
    unittest.main()
