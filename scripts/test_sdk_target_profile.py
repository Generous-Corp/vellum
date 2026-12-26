#!/usr/bin/env python3
"""The signed vendor binary policy is read whole and without ambiguity."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import sdk_target_profile as profile  # noqa: E402

SCHEMA = "vellum.sdk-signed-vendor-binaries.v1"


def row(**overrides) -> dict[str, str]:
    return {"target": "windows-x64", "path": "bin/vendor.dll", "sha256": "a" * 64,
            "publisher": "Example Vendor", "source": "https://example.invalid/vendor", **overrides}


class SignedVendorPolicy(unittest.TestCase):
    def listing(self, text: str) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "list.json"
        path.write_text(text, encoding="utf-8")
        return path

    def read(self, text: str, target: str = "windows-x64") -> dict[str, str]:
        return profile.signed_vendor_binaries(target, self.listing(text))

    def test_an_absent_list_names_no_binary(self):
        with tempfile.TemporaryDirectory() as text:
            for target in profile.PROFILES:
                self.assertEqual(profile.signed_vendor_binaries(target, Path(text) / "absent.json"), {})

    def test_a_present_list_that_cannot_be_read_is_refused(self):
        with tempfile.TemporaryDirectory() as text:
            with self.assertRaisesRegex(profile.ArtifactError, "cannot read"):
                profile.signed_vendor_binaries("windows-x64", Path(text))
        for text in ("", "{", "﻿[]"):
            with self.subTest(text=text), self.assertRaises(profile.ArtifactError):
                self.read(text)

    def test_a_repeated_key_is_refused_at_every_level(self):
        rows = json.dumps([row()])
        doubled_root = f'{{"schema": "{SCHEMA}", "binaries": [], "binaries": {rows}}}'
        doubled_row = (f'{{"schema": "{SCHEMA}", "binaries": [{{"target": "windows-x64", '
                       '"path": "bin/vendor.dll", "path": "bin/other.dll", "sha256": "' + "a" * 64 + '", '
                       '"publisher": "Example Vendor", "source": "https://example.invalid/vendor"}]}')
        for text in (doubled_root, doubled_row):
            with self.subTest(text=text), \
                    self.assertRaisesRegex(profile.ArtifactError, "repeats the key (binaries|path)"):
                self.read(text)

    def test_a_root_that_is_not_an_object_is_refused_as_malformed(self):
        for root in ([], "x", 1, None, [["schema", SCHEMA]]):
            with self.subTest(root=root), \
                    self.assertRaisesRegex(profile.ArtifactError, "list is malformed"):
                self.read(json.dumps(root))

    def test_every_row_is_validated_before_a_target_is_selected(self):
        listing = json.dumps({"schema": SCHEMA, "binaries": [
            row(), row(target="linux-x64", path="lib/libvendor.so", sha256="B" * 64)]})
        with self.assertRaisesRegex(profile.ArtifactError, "malformed row"):
            self.read(listing, "windows-x64")
        repeated_elsewhere = json.dumps({"schema": SCHEMA, "binaries": [
            row(), row(target="linux-x64", path="lib/libvendor.so"),
            row(target="linux-x64", path="lib/libvendor.so", sha256="b" * 64)]})
        for target in ("windows-x64", "darwin-arm64"):
            with self.subTest(target=target), \
                    self.assertRaisesRegex(profile.ArtifactError, "repeats lib/libvendor.so for linux-x64"):
                self.read(repeated_elsewhere, target)

    def test_the_same_path_may_be_listed_once_for_each_target(self):
        listing = json.dumps({"schema": SCHEMA, "binaries": [
            row(), row(target="linux-x64", sha256="b" * 64)]})
        self.assertEqual(self.read(listing, "windows-x64"), {"bin/vendor.dll": "a" * 64})
        self.assertEqual(self.read(listing, "linux-x64"), {"bin/vendor.dll": "b" * 64})


class SkiaArchiveHelp(unittest.TestCase):
    def test_the_help_names_each_profile_and_where_node_is_needed(self):
        import build_sdk_artifact as builder
        text = next(action.help for action in builder.parser()._actions
                    if "--skia-archive" in action.option_strings)
        self.assertIn("on darwin-arm64 the native GPU host, Authoring, @vellum/ui and CLI payload "
                      "(needs --node-binary)", text)
        self.assertIn("on darwin-x64, linux-x64, linux-arm64, windows-x64 and windows-arm64 the GPU renderer "
                      "and mirror units only, without Node, including ios-device-arm64 and ios-simulator-arm64", text)


if __name__ == "__main__":
    unittest.main()
