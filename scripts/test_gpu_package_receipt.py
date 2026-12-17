#!/usr/bin/env python3
"""The receipt the off-slot packaging job writes, and the check a consumer runs."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import gpu_package_receipt as receipt  # noqa: E402

SHA = "0123456789abcdef0123456789abcdef01234567"
TOOL = {"xcode": "Xcode 26.2", "xcode_build": "17C52", "clang": "Apple clang version 17.0.0",
        "macos_sdk": "26.2", "macos": "15.7", "machine": "arm64"}


class GpuPackageReceiptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "package"
        (self.root / "web-payload").mkdir(parents=True)
        (self.root / "vellum-sdk-1.0.0-darwin-arm64.tar.gz").write_bytes(b"sdk")
        (self.root / "SHA256SUMS").write_text("sums\n", encoding="utf-8")
        (self.root / "web-payload" / "core.wasm").write_bytes(b"\0asm")
        self.digest = receipt.write(self.root, SHA, "merge_group", "1", "1", TOOL)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_the_printed_digest_is_the_receipt_file_digest(self) -> None:
        data = (self.root / receipt.RECEIPT_NAME).read_bytes()
        self.assertEqual(self.digest, hashlib.sha256(data).hexdigest())
        body = json.loads(data)
        self.assertEqual(body["schema"], receipt.SCHEMA)
        self.assertEqual(sorted(body["files"]), [
            "SHA256SUMS", "vellum-sdk-1.0.0-darwin-arm64.tar.gz", "web-payload/core.wasm"])
        self.assertEqual(body["files"]["SHA256SUMS"]["sha256"],
                         hashlib.sha256(b"sums\n").hexdigest())

    def test_an_untouched_package_verifies(self) -> None:
        self.assertEqual(receipt.verify(self.root, self.digest, SHA), [])
        self.assertEqual(receipt.verify(self.root, self.digest, SHA, dict(TOOL)), [])

    def test_a_receipt_with_no_outside_digest_is_refused(self) -> None:
        for expected in ("", "abc", self.digest.upper()):
            with self.subTest(expected=expected):
                self.assertNotEqual(receipt.verify(self.root, expected, SHA), [])

    def test_a_rewritten_receipt_is_refused(self) -> None:
        # Control: an attacker who edits a file and rewrites the receipt to
        # match still fails, because the digest came from the job outputs.
        (self.root / "SHA256SUMS").write_text("forged\n", encoding="utf-8")
        receipt.write(self.root, SHA, "merge_group", "1", "1", TOOL)
        self.assertEqual(receipt.verify(self.root, self.digest, SHA),
                         ["the receipt is not the one the producing job reported"])

    def test_each_change_to_the_files_is_named(self) -> None:
        cases = {
            "changed": lambda: (self.root / "SHA256SUMS").write_text("other\n", encoding="utf-8"),
            "missing": lambda: (self.root / "web-payload" / "core.wasm").unlink(),
            "not in the receipt": lambda: (self.root / "extra.dylib").write_bytes(b"x"),
        }
        for word, mutate in cases.items():
            with self.subTest(word):
                self.tearDown()
                self.setUp()
                mutate()
                problems = receipt.verify(self.root, self.digest, SHA)
                self.assertEqual(len(problems), 1, problems)
                self.assertTrue(problems[0].startswith(word), problems)

    def test_another_commit_is_refused(self) -> None:
        problems = receipt.verify(self.root, self.digest, "f" * 40)
        self.assertEqual(len(problems), 1)
        self.assertIn("was built from", problems[0])

    def test_a_different_toolchain_is_refused_only_when_asked(self) -> None:
        other = dict(TOOL, clang="Apple clang version 21.0.0")
        self.assertEqual(receipt.verify(self.root, self.digest, SHA), [])
        problems = receipt.verify(self.root, self.digest, SHA, other)
        self.assertEqual(len(problems), 1)
        self.assertIn("toolchain clang differs", problems[0])

    def test_a_symbolic_link_is_refused_when_written_and_when_verified(self) -> None:
        os.symlink("/etc/hosts", self.root / "link")
        self.assertIn("symbolic link in the package: link", receipt.verify(self.root, self.digest, SHA))
        with self.assertRaises(ValueError):
            receipt.write(self.root, SHA, "merge_group", "1", "1", TOOL)

    def test_a_short_or_uppercase_commit_cannot_be_recorded(self) -> None:
        for bad in ("abc", SHA.upper(), ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                receipt.write(self.root, bad, "merge_group", "1", "1", TOOL)

    def test_the_command_line_round_trips(self) -> None:
        tool = Path(self.tmp.name) / "tool.json"
        tool.write_text(json.dumps(TOOL), encoding="utf-8")
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(receipt.main(["write", "--dir", str(self.root), "--source-sha", SHA,
                                           "--event", "merge_group", "--toolchain-json", str(tool)]), 0)
        digest = out.getvalue().strip()
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(receipt.main(["verify", "--dir", str(self.root), "--expected-sha256", digest,
                                       "--source-sha", SHA]), 0)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(receipt.main(["verify", "--dir", str(self.root), "--expected-sha256",
                                           "0" * 64, "--source-sha", SHA]), 1)


if __name__ == "__main__":
    unittest.main()
