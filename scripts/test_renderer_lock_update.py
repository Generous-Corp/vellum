#!/usr/bin/env python3
"""Test renderer lock refusal paths without network access."""

import io
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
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
        """Small release double exposing all signed WASM subjects."""
        stem = asset.removesuffix(".zip")
        archive = self.scratch / asset
        with zipfile.ZipFile(archive, "w") as zipped:
            for name in update.lock.REQUIRED_LIBRARIES:
                if name != "dawn_combined":
                    zipped.writestr(f"build/wasm-gpu/lib/Release/lib{name}.a", name.encode())
        legal = self.scratch / f"{stem}.legal.json"
        legal.write_text(json.dumps({"archive": {
            "name": asset, "sha256": "b" * 64, "size": archive.stat().st_size,
        }}))
        toolchain = self.scratch / f"{stem}.emsdk.json"
        toolchain.write_text('{"toolchain":"emsdk-6.0.2"}')
        bundle = self.scratch / f"{stem}.bundle.json"
        bundle.write_text("bundle")
        names = {"legal-manifest": legal.name, "emsdk-toolchain": toolchain.name,
                 "provenance-attestation": bundle.name}
        files = {legal.name: (legal, "a" * 64), toolchain.name: (toolchain, "c" * 64),
                 bundle.name: (bundle, "d" * 64)}

        class FakeRelease:
            def record(self, _stem, kind, _suffix):
                if kind not in names:
                    raise update.proof.VerificationError(f"no published {kind}")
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
            manifest = update.verified_manifest(release, archive.name, archive, "b" * 64, "c" * 40)
        self.assertEqual(set(subjects), {"archive", "legal manifest", "emsdk toolchain manifest"})
        self.assertEqual(verify.call_args_list[-1].args[0], "emsdk toolchain manifest")
        self.assertEqual(manifest["archive"]["name"], archive.name)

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

    def test_wasm_without_legal_manifest_is_refused(self):
        release, archive = self.wasm_release()
        original = release.record

        def missing(stem, kind, suffix):
            if kind == "legal-manifest":
                raise update.proof.VerificationError("no published legal-manifest")
            return original(stem, kind, suffix)

        release.record = missing
        with self.assertRaisesRegex(update.proof.VerificationError, "legal-manifest"):
            update.verified_manifest(release, archive.name, archive, "b" * 64, "c" * 40)

    def test_missing_source_revision_is_refused(self):
        asset = update.PLATFORM_ASSETS["wasm32"]
        archive = self.scratch / asset
        archive.write_bytes(b"archive")
        skia = Mock()
        skia.download.return_value = archive, "b" * 64
        v8 = Mock()
        manifest = {"source_revisions": {"skia": {"commit": "a" * 40,
                                                     "expected": "a" * 40}}}
        with patch.dict(update.PLATFORMS, {"wasm32": update.PLATFORMS["wasm32"]}, clear=True), \
                patch.object(update, "Release", side_effect=[skia, v8]), \
                patch.object(update, "tag_commit", return_value="c" * 40), \
                patch.object(update, "verified_manifest", return_value=manifest), \
                patch.object(update, "archive_digests", return_value=("build/wasm-gpu/lib/Release", {})), \
                patch.object(update.lock, "check_platform_row"), \
                patch.object(update, "verify_v8"):
            with self.assertRaisesRegex(update.proof.VerificationError, "no dawn source revision"):
                update.generate("chrome/m161-attested.3", "v8-m161-16.1.169.3-5d1ba66e5a59",
                                "d" * 40, self.scratch)

    def test_wasm_archive_digests_select_distinct_cells_and_roots(self):
        for key, variant, root in (
                ("wasm32", "gpu", "build/wasm-gpu/lib/Release"),
                ("wasm32-simd", "gpu-simd", "build/wasm-gpu-simd/lib/Release")):
            with self.subTest(key=key):
                archive = self.scratch / f"{key}.zip"
                rows = []
                with zipfile.ZipFile(archive, "w") as zipped:
                    for index, name in enumerate(n for n in update.lock.REQUIRED_LIBRARIES
                                                 if n != "dawn_combined"):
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
                self.assertEqual(set(digests), {f"lib{name}.a" for name in update.lock.REQUIRED_LIBRARIES
                                                if name != "dawn_combined"})

    def test_v8_without_an_attestation_is_refused(self):
        release = self.release()
        with patch.object(update, "tag_commit", return_value="c" * 40) as tag_lookup, \
                patch.object(release, "download", return_value=(self.scratch / "unused", "a" * 64)):
            with self.assertRaisesRegex(update.proof.VerificationError, "one published provenance-attestation"):
                update.verify_v8(release, "chrome/m161", {"skia": "a" * 40, "dawn": "b" * 40})
        tag_lookup.assert_called_once_with(update.V8, release.tag)

    def test_legacy_m158_v8_returns_its_builder_identity(self):
        metadata = self.scratch / "release-metadata.json"
        archive = self.scratch / "v8-mac-arm64-m158-15.8.62.6-38351a002e2c.zip"
        metadata.write_text(json.dumps({
            "schema": 1,
            "assets": [archive.name],
            "pair": {
                "this_artifact": "v8",
                "milestone": 158,
                "built_revision": "38351a002e2c2890eca99d3abb6622728bfd7798",
                "skia_release_tag": "chrome/m158",
                "validated_skia_release": "chrome/m158",
                "built_skia": "be7d7c3e996e567eda7dc9774274f7a0103cdb8c",
                "built_dawn": "1716e88cc9e58398fab5d4473f7f2e858667b677",
            },
        }))
        archive.write_bytes(b"legacy V8 archive")

        class LegacyRelease:
            tag = update.M158_V8

            def download(self, name):
                if name == "release-metadata.json":
                    return metadata, update.M158_V8_DIGESTS[0]
                return archive, update.M158_V8_DIGESTS[1]

        builder_ref = update.M158_V8_PIN["builder_commit"]
        tag_lookup = Mock(return_value=builder_ref)
        with patch.object(update, "tag_commit", tag_lookup):
            result = update.verify_v8(
                LegacyRelease(), "chrome/m158",
                {"skia": "be7d7c3e996e567eda7dc9774274f7a0103cdb8c",
                 "dawn": "1716e88cc9e58398fab5d4473f7f2e858667b677"})
        self.assertEqual(result["builder_ref"], builder_ref)
        tag_lookup.assert_called_once_with(update.V8, update.M158_V8)

        with patch.object(update, "tag_commit", return_value="0" * 40) as tag_lookup:
            with self.assertRaisesRegex(update.proof.VerificationError,
                                        "recorded M158 V8 builder commit differs"):
                update.verify_v8(
                    LegacyRelease(), "chrome/m158",
                    {"skia": "be7d7c3e996e567eda7dc9774274f7a0103cdb8c",
                     "dawn": "1716e88cc9e58398fab5d4473f7f2e858667b677"})
            tag_lookup.assert_called_once_with(update.V8, update.M158_V8)

    def test_signed_replay_refuses_a_consumed_v8_pin_changed_in_the_lock(self):
        lock_path = self.scratch / "third-party-lock.json"
        lock_path.write_bytes((update.ROOT / "provenance/third-party-lock.json").read_bytes())
        row = next(row for row in update.decode(lock_path.read_bytes())["dependencies"]
                   if row.get("name") == "V8")
        v8 = {"tag": row["version"], "asset": row["url"].rsplit("/", 1)[1],
              "archive_sha256": row["sha256"], "metadata_sha256": row["release_metadata_sha256"],
              "built_revision": row["built_revision"], "v8_version": row["v8_version"],
              "skia_release_tag": row["skia_release_tag"],
              "source": row["source"], "builder_ref": row["builder_ref"]}
        sources = {"skia": row["paired_skia"], "dawn": row["paired_dawn"]}
        update.check_consumed_v8(v8, sources, lock_path)
        data = update.decode(lock_path.read_bytes())
        next(item for item in data["dependencies"] if item.get("name") == "V8")["sha256"] = "0" * 64
        lock_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(update.proof.VerificationError, "archive pin differs"):
            update.check_consumed_v8(v8, sources, lock_path)
        for field in ("v8_version", "skia_release_tag"):
            data = update.decode((update.ROOT / "provenance/third-party-lock.json").read_bytes())
            next(item for item in data["dependencies"] if item.get("name") == "V8")[field] = "wrong"
            lock_path.write_text(json.dumps(data), encoding="utf-8")
            with self.subTest(field=field), self.assertRaisesRegex(
                    update.proof.VerificationError, "source identities differ"):
                update.check_consumed_v8(v8, sources, lock_path)
        for field in ("source", "builder_ref"):
            data = update.decode((update.ROOT / "provenance/third-party-lock.json").read_bytes())
            next(item for item in data["dependencies"] if item.get("name") == "V8")[field] = "wrong"
            lock_path.write_text(json.dumps(data), encoding="utf-8")
            with self.subTest(field=field), self.assertRaisesRegex(
                    update.proof.VerificationError, "builder identity differs"):
                update.check_consumed_v8(v8, sources, lock_path)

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
