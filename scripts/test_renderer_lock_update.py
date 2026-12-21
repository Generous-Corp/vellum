#!/usr/bin/env python3
"""Test renderer lock refusal paths without network access."""

import io
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.append(str(Path(__file__).resolve().parent))
import renderer_lock_update as update


class RendererLockUpdateTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.scratch = Path(directory.name)
        fixture = Path(__file__).parent / "fixtures/renderer-lock-v8-release.json"
        self.payload = update.decode(fixture.read_bytes())

    def release(self):
        with patch.object(update, "api", return_value=self.payload):
            return update.Release(update.V8, self.payload["tag_name"], self.scratch)

    def test_download_refuses_changed_bytes_of_the_published_size(self):
        [asset] = self.payload["assets"]
        with patch.object(update, "urlopen", return_value=io.BytesIO(b" " * asset["size"])):
            with self.assertRaisesRegex(update.proof.VerificationError, "bytes differ from the release"):
                self.release().download(asset["name"])

    def test_duplicate_asset_is_refused(self):
        self.payload["assets"] *= 2
        with self.assertRaisesRegex(ValueError, "duplicate JSON key: release-metadata.json"):
            self.release()

    def test_skia_without_an_attestation_is_refused(self):
        release = self.release()
        asset = "skia-build-mac-universal-gpu-release.zip"
        bundle_error = update.proof.VerificationError("no Skia attestation")
        with patch.object(release, "record", side_effect=["legal.json", bundle_error]), patch.object(
                release, "download", return_value=(self.scratch / "legal.json", "a" * 64)):
            with self.assertRaisesRegex(update.proof.VerificationError, "no Skia attestation"):
                update.verified_manifest(release, asset, self.scratch / asset, "b" * 64, "c" * 40)

    def wasm_release(self, asset="skia-build-wasm-wasm32-gpu-release.zip"):
        """Small release double that exposes the wasm toolchain receipt path."""
        stem = asset.removesuffix(".zip")
        archive = self.scratch / asset
        archive.write_bytes(b"wasm archive")
        legal = self.scratch / f"{stem}.legal.json"
        legal.write_text(json.dumps({"archive": {
            "name": asset, "sha256": "b" * 64, "size": archive.stat().st_size,
        }}))
        toolchain = self.scratch / f"{stem}.emsdk.json"
        toolchain.write_text('{"toolchain":"emsdk-6.0.2"}')
        bundle = self.scratch / f"{stem}.bundle.json"
        bundle.write_text("bundle")
        names = {
            "legal-manifest": legal.name,
            "emsdk-toolchain": toolchain.name,
            "provenance-attestation": bundle.name,
        }
        files = {legal.name: (legal, "a" * 64), toolchain.name: (toolchain, "c" * 64),
                 bundle.name: (bundle, "d" * 64)}

        class FakeRelease:
            def record(self, _stem, kind, _suffix):
                return names[kind]

            def download(self, name):
                return files[name]

        return FakeRelease(), archive

    def test_wasm_verified_manifest_vouches_for_toolchain_manifest(self):
        release, archive = self.wasm_release()
        statement = {"predicate": {"runDetails": {"metadata": {
            "invocationId": f"{update.proof.BUILDER_REPOSITORY_URL}/actions/runs/1/attempts/1",
        }}}}
        subjects = {}

        def check_statement(_statement, actual, _commit, _invocation):
            subjects.update(actual)

        with patch.object(update.proof, "bundle_statement", return_value=statement), \
                patch.object(update.proof, "verify_statement", side_effect=check_statement), \
                patch.object(update.proof, "verify_subject_with_sigstore") as verify:
            update.verified_manifest(release, archive.name, archive, "b" * 64, "c" * 40)
        self.assertEqual(set(subjects), {"archive", "legal manifest", "emsdk toolchain manifest"})
        self.assertEqual(verify.call_args_list[-1].args[0], "emsdk toolchain manifest")

    def test_wasm_verified_manifest_rejects_missing_or_wrong_toolchain_digest(self):
        for mode in ("missing", "wrong"):
            with self.subTest(mode=mode):
                release, archive = self.wasm_release()
                if mode == "missing":
                    original = release.record

                    def missing(stem, kind, suffix):
                        if kind == "emsdk-toolchain":
                            raise update.proof.VerificationError("missing emsdk toolchain manifest")
                        return original(stem, kind, suffix)

                    release.record = missing
                statement = {"predicate": {"runDetails": {"metadata": {
                    "invocationId": f"{update.proof.BUILDER_REPOSITORY_URL}/actions/runs/1/attempts/1",
                }}}}

                def check_statement(_statement, actual, _commit, _invocation):
                    if mode == "wrong" and actual["emsdk toolchain manifest"][1] != "c" * 64:
                        raise update.proof.VerificationError("toolchain digest differs")

                if mode == "wrong":
                    original_download = release.download

                    def wrong_download(name):
                        path, digest = original_download(name)
                        if name.endswith(".emsdk.json"):
                            return path, "e" * 64
                        return path, digest

                    release.download = wrong_download
                with patch.object(update.proof, "bundle_statement", return_value=statement), \
                        patch.object(update.proof, "verify_statement", side_effect=check_statement), \
                        patch.object(update.proof, "verify_subject_with_sigstore"):
                    with self.assertRaises(update.proof.VerificationError):
                        update.verified_manifest(release, archive.name, archive, "b" * 64, "c" * 40)

    def test_wasm_archive_digests_select_distinct_cells_and_roots(self):
        for key, variant, root in (
                ("wasm32", "gpu", "build/wasm-wasm32-gpu/lib/Release"),
                ("wasm32-simd", "gpu-simd", "build/wasm-wasm32-gpu-simd/lib/Release")):
            with self.subTest(key=key):
                archive = self.scratch / f"{key}.zip"
                rows = []
                with zipfile.ZipFile(archive, "w") as zipped:
                    for index, name in enumerate(update.lock.REQUIRED_LIBRARIES):
                        data = f"{key}-{index}".encode()
                        member = f"{root}/lib{name}.a"
                        zipped.writestr(member, data)
                        rows.append({"name": member, "sha256": hashlib.sha256(data).hexdigest(),
                                     "kind": "static-archive"})
                manifest = {"cell": {"platform": "wasm", "architectures": ["wasm32"],
                                     "configuration": "Release", "variant": variant},
                            "zip_members": rows}
                actual_root, digests = update.archive_digests(key, archive, manifest)
                self.assertEqual(actual_root, root)
                self.assertEqual(set(digests), {f"lib{name}.a" for name in update.lock.REQUIRED_LIBRARIES})

    def test_v8_without_an_attestation_is_refused(self):
        release = self.release()
        with patch.object(release, "download", return_value=(self.scratch / "unused", "a" * 64)):
            with self.assertRaisesRegex(update.proof.VerificationError, "one published provenance-attestation"):
                update.verify_v8(release, "chrome/m161", {"skia": "a" * 40, "dawn": "b" * 40})

    def test_rejected_generation_preserves_output(self):
        output = self.scratch / "candidate.json"
        output.write_bytes(b"existing lock")
        args = ["renderer_lock_update.py", "--release", "chrome/m161-attested.1",
                "--v8-release", self.payload["tag_name"], "--upstream-commit", "a" * 40,
                "--out", str(output)]
        with patch.object(sys, "argv", args), patch.object(
                update, "generate", side_effect=update.proof.VerificationError("signature refused")):
            with self.assertRaisesRegex(SystemExit, "signature refused"):
                update.main()
        self.assertEqual(output.read_bytes(), b"existing lock")


if __name__ == "__main__":
    unittest.main()
