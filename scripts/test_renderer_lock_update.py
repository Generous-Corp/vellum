#!/usr/bin/env python3
"""Test renderer lock refusal paths without network access."""

import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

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
