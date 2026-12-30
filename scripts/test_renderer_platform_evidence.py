#!/usr/bin/env python3
"""Tests for the non-macOS rows of the renderer lock and their release evidence.

The JSON snapshots are real; release fetchers and iOS Mach-O objects are synthetic. `evidence-chrome-m158-attested.2.json` is what
`renderer_platform_evidence.py derive` writes for skia-builder's
chrome/m158-attested.2 release, and `rows-bbb46e7d.json` is the six non-macOS
rows as first drafted, which carry two wrong values: a one-nibble-wrong
windows-arm64 skunicode_icu.lib digest and an android-x86_64 archive_root that
is android-arm64-v8a's. The old checker accepted those rows (it checked syntax
and uniqueness only); every case here must be refused by the evidence check.
"""
from __future__ import annotations

import base64
import contextlib
import copy
import hashlib
import http.client
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_renderer_lock as drift  # noqa: E402
import renderer_platform_evidence as evidence  # noqa: E402
import ios_renderer_evidence as ios  # noqa: E402

DATA = ROOT / "scripts" / "testdata" / "renderer_platform"
# The receipt that chrome/m161-attested.3 publishes for its scalar wasm archive, byte for byte.
EMSDK_RECEIPT = ("skia-build-wasm-wasm32-gpu-release.emsdk-toolchain.sha256-"
                 "4890c170cf4e805fe20c71aec0c311d5b5f1028cd6be8cd4229ee8c347c15f5c.json")
COPIED = (drift.LOCK, drift.WORKAROUNDS,
          "framework/core/render/src/gpu_surface_dawn.cpp",
          "gpu-runtime/src/gpu_surface_dawn.cpp",
          *drift.READERS, *drift.RECORDS, *drift.DOCUMENTS, evidence.PLATFORM_FILE,
          evidence.EVIDENCE)
RELEASE = "chrome/m161-attested.3"
KNOWN_BAD = ("android-x86_64 archive_root build/android-gpu/lib/Release repeats android-arm64-v8a",
             "windows-arm64 skunicode_icu.lib digest is 59413d2fa4eddb314ed20529992c8d22c2a503b1d58f4199298ca5d4842d538c",
             "android-x86_64 archive_root is 'build/android-gpu/lib/Release'")


def load(name: str) -> dict:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


class RowsAgainstEvidenceTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for relative in COPIED:
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)
        self.evidence = load("evidence-chrome-m158-attested.2.json")
        self.evidence["release"] = RELEASE
        self.rows = load("rows-bbb46e7d.json")["platforms"]
        self.commit = self.evidence["builder"]["commit"]
        self.install()

    def test_live_registry_covers_both_ios_rows(self) -> None:
        ios = {"ios-device-arm64", "ios-simulator-arm64"}
        expected = {"linux-x64", "linux-arm64", "windows-x64", "windows-arm64",
                    "android-arm64-v8a", "android-x86_64"} | ios
        self.assertEqual(set(evidence.PLATFORM_ASSETS), expected | {"wasm32", "wasm32-simd"})
        self.assertEqual(evidence.platform_keys(ROOT), expected | {"wasm32", "wasm32-simd", "macos-arm64"})
        pinned = json.loads((ROOT / evidence.EVIDENCE).read_text())
        self.assertEqual(set(pinned["platforms"]), expected | {"wasm32", "wasm32-simd"})
        for key, record in pinned["platforms"].items():
            with self.subTest(key=key):
                self.assertEqual("attestation" in record, key in ios)
        lock = json.loads((ROOT / drift.LOCK).read_text())
        self.assertEqual(set(lock["platforms"]), expected | {"wasm32", "wasm32-simd", "macos-arm64"})
        self.assertEqual(lock["platforms"]["ios-simulator-arm64"]["archive_root"],
                         "build/ios-gpu/lib/Release/simulator-arm64")

    def test_ios_digest_changes_are_refused(self) -> None:
        lock = json.loads((ROOT / drift.LOCK).read_text())
        pinned = (ROOT / evidence.EVIDENCE).read_text()
        keys = evidence.platform_keys(ROOT)
        for key in ("ios-device-arm64", "ios-simulator-arm64"):
            row = lock["platforms"][key]
            for values, name, label in ((row, "sha256", "asset"),
                                        (row["archives"], "libskia.a", "libskia.a")):
                with self.subTest(key=key, name=name):
                    digest = values[name]
                    values[name] = self.flip(digest)
                    problems = []
                    evidence.check_rows(lock, pinned, keys, drift.LOCK, problems)
                    values[name] = digest
                    self.assertEqual(len(problems), 1, problems)
                    self.assertIn(f"{key} {label} digest", problems[0])

    def test_malformed_ios_attestation_evidence_is_reported_not_raised(self) -> None:
        lock = json.loads((ROOT / drift.LOCK).read_text())
        pinned = json.loads((ROOT / evidence.EVIDENCE).read_text())
        keys = evidence.platform_keys(ROOT)
        cases = {
            "per-platform attestation is not an object":
                lambda e: e["platforms"]["ios-device-arm64"].update(attestation="x"),
            "per-platform attestation is a list":
                lambda e: e["platforms"]["ios-simulator-arm64"].update(attestation=[]),
            "shared attestation is missing": lambda e: e.pop("attestation"),
            "shared attestation is not an object": lambda e: e.update(attestation=3),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                mutated = copy.deepcopy(pinned)
                mutate(mutated)
                problems = []
                evidence.check_rows(lock, json.dumps(mutated), keys, drift.LOCK, problems)
                self.assertTrue(problems)

    def test_an_ios_record_without_its_own_attestation_is_refused(self) -> None:
        lock = json.loads((ROOT / drift.LOCK).read_text())
        pinned = json.loads((ROOT / evidence.EVIDENCE).read_text())
        keys = evidence.platform_keys(ROOT)
        for key in ("ios-device-arm64", "ios-simulator-arm64"):
            with self.subTest(key=key):
                mutated = copy.deepcopy(pinned)
                del mutated["platforms"][key]["attestation"]
                problems = []
                evidence.check_rows(lock, json.dumps(mutated), keys, drift.LOCK, problems)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f"{key} attestation digest is missing or malformed", problems[0])

    def test_a_macos_only_pin_update_leaves_the_ios_rows_valid(self) -> None:
        for relative in (drift.LOCK, evidence.EVIDENCE):
            shutil.copyfile(ROOT / relative, self.root / relative)
        record = self.root / drift.RECORDS[1]
        data = json.loads(record.read_text())
        bundle = data["build_provenance"]["bundle"]
        bundle["sha256"] = self.flip(bundle["sha256"])
        record.write_text(json.dumps(data))
        problems = []
        drift.check_platform_evidence(self.root, json.loads((self.root / drift.LOCK).read_text()),
                                      problems)
        self.assertEqual(problems, [])

    # -- helpers ---------------------------------------------------------
    def corrected(self) -> dict:
        rows = copy.deepcopy(self.rows)
        for key, row in rows.items():
            row["release"] = RELEASE
            row["builder_commit"] = self.commit
            record = self.evidence["platforms"][key]
            row["archive_root"] = record["archive_root"]
            for name in row["archives"]:
                row["archives"][name] = record["archives"][name]
        return rows

    def drafted(self) -> dict:
        """The bbb46e7d rows with the two fields the lock now requires added."""
        rows = copy.deepcopy(self.rows)
        for row in rows.values():
            row["release"] = RELEASE
            row["builder_commit"] = self.commit
        return rows

    def install(self, rows: dict | None = None, pinned: dict | None = None) -> None:
        lock_path = self.root / drift.LOCK
        lock = json.loads((ROOT / drift.LOCK).read_text(encoding="utf-8"))
        for key in [k for k in lock["platforms"] if k != drift.PLATFORM]:
            del lock["platforms"][key]
        lock["platforms"].update(self.corrected() if rows is None else rows)
        lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
        target = self.root / evidence.EVIDENCE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.evidence if pinned is None else pinned, indent=2) + "\n",
                          encoding="utf-8")

    def edit_rows(self, change) -> None:
        rows = self.corrected()
        change(rows)
        self.install(rows)

    def problems(self) -> list[str]:
        return drift.check(self.root)

    def assert_refused(self, fragment: str) -> None:
        problems = self.problems()
        self.assertTrue(any(fragment in problem for problem in problems),
                        f"expected {fragment!r} in {problems}")

    @staticmethod
    def flip(digest: str) -> str:
        return digest[:9] + ("e" if digest[9] != "e" else "f") + digest[10:]

    # -- the known-bad drafted rows --------------------------------------
    def test_the_corrected_rows_agree_with_the_release(self) -> None:
        self.assertEqual(self.problems(), [])

    def test_the_drafted_rows_are_refused_for_exactly_their_defects(self) -> None:
        self.install(self.drafted())
        problems = self.problems()
        for fragment in KNOWN_BAD:
            self.assertTrue(any(fragment in problem for problem in problems),
                            f"{fragment!r} not refused: {problems}")
        self.assertEqual(len(problems), 3, problems)

    # -- digests ---------------------------------------------------------
    def test_a_one_nibble_flip_in_an_archive_digest_is_refused(self) -> None:
        for key, name in (("linux-x64", "libskia.a"), ("windows-x64", "skia.lib"),
                          ("android-arm64-v8a", "libdawn_combined.a")):
            with self.subTest(key=key):
                self.setUp()
                self.edit_rows(lambda rows: rows[key]["archives"].update(
                    {name: self.flip(rows[key]["archives"][name])}))
                self.assert_refused(f"{key} {name} digest is")

    def test_a_one_nibble_flip_in_an_asset_digest_is_refused(self) -> None:
        self.edit_rows(lambda rows: rows["linux-arm64"].update(
            sha256=self.flip(rows["linux-arm64"]["sha256"])))
        self.assert_refused("linux-arm64 asset digest is")

    def test_swapped_asset_digests_are_refused(self) -> None:
        def swap(rows):
            a, b = rows["linux-x64"], rows["linux-arm64"]
            a["sha256"], b["sha256"] = b["sha256"], a["sha256"]
        self.edit_rows(swap)
        self.assert_refused("linux-x64 asset digest is")
        self.assert_refused("linux-arm64 asset digest is")

    def test_swapped_archive_digests_between_windows_rows_are_refused(self) -> None:
        def swap(rows):
            a, b = rows["windows-x64"]["archives"], rows["windows-arm64"]["archives"]
            a["skia.lib"], b["skia.lib"] = b["skia.lib"], a["skia.lib"]
        self.edit_rows(swap)
        self.assert_refused("windows-x64 skia.lib digest is")
        self.assert_refused("windows-arm64 skia.lib digest is")

    def test_swapped_whole_rows_are_refused(self) -> None:
        def swap(rows):
            rows["linux-x64"], rows["linux-arm64"] = rows["linux-arm64"], rows["linux-x64"]
        self.edit_rows(swap)
        self.assert_refused("linux-x64 asset is")
        self.assert_refused("linux-arm64 asset is")

    def test_an_archive_the_release_does_not_hold_is_refused(self) -> None:
        self.edit_rows(lambda rows: rows["linux-x64"]["archives"].update({"libextra.a": "3" * 64}))
        self.assert_refused("linux-x64 locks libextra.a, which the release evidence does not list")

    # -- roots, rows, keys -----------------------------------------------
    def test_a_wrong_archive_root_is_refused(self) -> None:
        self.edit_rows(lambda rows: rows["android-x86_64"].update(
            archive_root=rows["android-arm64-v8a"]["archive_root"]))
        self.assert_refused("android-x86_64 archive_root is")
        self.assert_refused("android-x86_64 archive_root build/android-gpu/lib/Release repeats")

    def test_a_repeated_archive_root_is_refused_even_with_matching_evidence(self) -> None:
        pinned = copy.deepcopy(self.evidence)
        pinned["platforms"]["android-x86_64"]["archive_root"] = \
            pinned["platforms"]["android-arm64-v8a"]["archive_root"]
        rows = self.corrected()
        rows["android-x86_64"]["archive_root"] = rows["android-arm64-v8a"]["archive_root"]
        self.install(rows, pinned)
        self.assert_refused("repeats android-arm64-v8a")

    def test_a_deleted_non_macos_row_is_refused(self) -> None:
        for key in ("linux-x64", "windows-arm64"):
            with self.subTest(key=key):
                self.setUp()
                self.edit_rows(lambda rows: rows.pop(key))
                self.assert_refused(f"{key} has evidence but the lock has no {key} row")

    def test_a_row_without_evidence_is_refused(self) -> None:
        pinned = copy.deepcopy(self.evidence)
        pinned["platforms"].pop("linux-arm64")
        self.install(None, pinned)
        self.assert_refused("linux-arm64 has no evidence")

    def test_rows_without_an_evidence_file_are_refused(self) -> None:
        (self.root / evidence.EVIDENCE).unlink()
        self.assert_refused("so the non-macOS rows")

    def test_an_unknown_platform_key_is_refused(self) -> None:
        def add(rows):
            row = copy.deepcopy(rows["linux-x64"])
            row["asset"] = "skia-build-plan9-mips-gpu-release.zip"
            row["archive_root"] = "build/plan9-gpu/lib/Release"
            row["sha256"] = "7" * 64
            row["archives"] = {name: f"{i:x}" * 64 for i, name in enumerate(row["archives"], 8)}
            rows["plan9-mips"] = row
        self.edit_rows(add)
        self.assert_refused("platform plan9-mips is not one cmake/VellumSkiaDawnPlatform.cmake selects")

    # -- release, builder, configuration ---------------------------------
    def test_a_wrong_release_is_refused(self) -> None:
        for release in ("chrome/m1-attested.9", "chrome/m158", "chrome/m158-attested.3"):
            with self.subTest(release=release):
                self.setUp()
                self.edit_rows(lambda rows: rows["linux-x64"].update(release=release))
                self.assertTrue(self.problems(), release)

    def test_an_all_zero_builder_commit_is_refused(self) -> None:
        self.edit_rows(lambda rows: rows["windows-x64"].update(builder_commit="0" * 40))
        self.assert_refused("windows-x64 builder_commit is")

    def test_a_builder_commit_other_than_the_releases_is_refused(self) -> None:
        self.edit_rows(lambda rows: rows["linux-x64"].update(builder_commit="b" * 40))
        self.assert_refused("linux-x64 builder_commit is")

    def test_a_debug_configuration_is_refused(self) -> None:
        self.edit_rows(lambda rows: rows["linux-arm64"].update(configuration="Debug"))
        self.assert_refused("linux-arm64 configuration is 'Debug'")

    def test_a_row_naming_another_platforms_asset_is_refused(self) -> None:
        def rename(rows):
            rows["linux-x64"]["asset"] = "skia-build-win-x64-gpu-release.zip"
            rows["windows-x64"]["asset"] = "skia-build-linux-x64-gpu-release.zip"
        self.edit_rows(rename)
        self.assert_refused("linux-x64 asset is 'skia-build-win-x64-gpu-release.zip'")

    # -- the evidence file itself ----------------------------------------
    def test_evidence_with_a_wrong_legal_manifest_name_is_refused(self) -> None:
        pinned = copy.deepcopy(self.evidence)
        pinned["platforms"]["linux-x64"]["legal_manifest"]["sha256"] = "4" * 64
        self.install(None, pinned)
        self.assert_refused("linux-x64 legal manifest name does not carry its own digest")

    def test_evidence_for_the_macos_row_is_refused(self) -> None:
        pinned = copy.deepcopy(self.evidence)
        pinned["platforms"][drift.PLATFORM] = copy.deepcopy(pinned["platforms"]["linux-x64"])
        self.install(None, pinned)
        self.assert_refused(f"{drift.PLATFORM} is not a non-macOS platform")

    def test_evidence_for_another_schema_is_refused(self) -> None:
        pinned = copy.deepcopy(self.evidence)
        pinned["schema"] = "other"
        self.install(None, pinned)
        self.assert_refused("schema is not")

    def test_a_lock_with_no_non_macos_rows_needs_no_evidence(self) -> None:
        lock_path = self.root / drift.LOCK
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        lock["platforms"] = {drift.PLATFORM: lock["platforms"][drift.PLATFORM]}
        lock_path.write_text(json.dumps(lock), encoding="utf-8")
        (self.root / evidence.EVIDENCE).unlink()
        self.assertEqual(self.problems(), [])

    def test_the_checkout_agrees(self) -> None:
        self.assertEqual(drift.check(ROOT), [])


class FakeRelease:
    """A tiny release in skia-builder's published shape, built in memory."""
    repository = "https://github.com/example/skia-builder"
    release = "chrome/m158-attested.2"
    commit = "c" * 40

    def __init__(self, keys=None, *, simulator: bool = False) -> None:
        self.files: dict[str, bytes] = {}
        self.digests: dict[str, str] = {}
        self.keys = keys or {"linux-x64": "skia-build-linux-x64-gpu-release.zip",
                     "windows-x64": "skia-build-win-x64-gpu-release.zip"}
        if simulator:
            self.keys["ios-simulator-arm64"] = "skia-build-ios-simulator-arm64-x86_64-gpu-release.zip"
        subjects = []
        for key, asset in self.keys.items():
            stem = asset.removesuffix(".zip")
            zip_digest = hashlib.sha256(asset.encode()).hexdigest()
            suffix = ".lib" if key.startswith("windows") else ".a"
            prefix = "" if suffix == ".lib" else "lib"
            roots = [f"build/{key}/lib/Release"]
            if key == "ios-simulator-arm64":
                roots = [f"build/ios-gpu/lib/Release/simulator-{arch}" for arch in ("arm64", "x86_64")]
            manifest = json.dumps({
                "archive": {"name": asset, "sha256": zip_digest, "size": 1},
                "cell": {"configuration": "Release"},
                "zip_members": [
                    {"kind": "static-archive", "name": f"{root}/{prefix}{lib}{suffix}",
                     "sha256": hashlib.sha256(f"{root}{lib}".encode()).hexdigest(), "size": 1}
                    for root in roots for lib in ("skia", "dawn_combined")] +
                    [{"kind": "packaged-file", "name": "build/include/x.h", "sha256": "0" * 64}],
            }).encode()
            manifest_digest = hashlib.sha256(manifest).hexdigest()
            manifest_name = f"{stem}.legal-manifest.sha256-{manifest_digest}.json"
            self.files[manifest_name] = manifest
            self.files[asset] = asset.encode()
            self.digests[asset] = zip_digest
            self.digests[asset] = zip_digest
            self.digests[manifest_name] = manifest_digest
            subjects += [{"name": asset, "digest": {"sha256": zip_digest}},
                         {"name": manifest_name, "digest": {"sha256": manifest_digest}}]
        statement = {"subject": subjects, "predicate": {"buildDefinition": {
            "externalParameters": {"workflow": {
                "ref": "refs/heads/main", "repository": self.repository,
                "path": evidence.BUILD_WORKFLOW}},
            "resolvedDependencies": [{"uri": f"git+{self.repository}@refs/heads/main",
                                      "digest": {"gitCommit": self.commit}}]},
            "runDetails": {"metadata": {"invocationId": "fixture"}}}}
        self.set_statement(statement)

    def set_statement(self, statement: dict, *, only: str | None = None) -> None:
        bundle = json.dumps({"dsseEnvelope": {"payload": base64.b64encode(
            json.dumps(statement).encode()).decode()}}).encode()
        digest = hashlib.sha256(bundle).hexdigest()
        for key, asset in self.keys.items():
            if only is not None and key != only:
                continue
            name = f"{asset.removesuffix('.zip')}.provenance-attestation.sha256-{digest}.sigstore.json"
            for old in [n for n in self.files if n.startswith(asset.removesuffix('.zip') + ".provenance")]:
                del self.files[old]
                self.digests.pop(old, None)
            self.files[name] = bundle
            self.digests[name] = digest

    # Fetcher protocol
    def assets(self, repository: str, release: str) -> dict[str, str]:
        return dict(self.digests)

    def get(self, repository: str, release: str, name: str) -> bytes:
        return self.files[name]

    def statement(self) -> dict:
        name = next(n for n in self.files if ".provenance-attestation." in n)
        return evidence.statement_of(self.files[name])


class WasmRelease(FakeRelease):
    """A release carrying scalar and SIMD wasm rows plus emsdk manifests."""
    def __init__(self, receipt: bytes | None = None):
        super().__init__({k: v for k, v in evidence.PLATFORM_ASSETS.items()
                          if k in evidence.TOOLCHAIN_PLATFORMS})
        for asset in list(self.keys.values()):
            stem = asset.removesuffix(".zip")
            data = receipt or (DATA / EMSDK_RECEIPT).read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            name = f"{stem}.emsdk-toolchain.sha256-{digest}.json"
            self.files[name], self.digests[name] = data, digest
        statement = self.statement()
        statement["subject"] = [{"name": n, "digest": {"sha256": d}}
                                 for n, d in self.digests.items()
                                 if ".provenance-attestation." not in n]
        self.set_statement(statement)


def changed_receipt(**fields: object) -> bytes:
    return json.dumps({**json.loads((DATA / EMSDK_RECEIPT).read_bytes()), **fields}).encode()


class WasmRowsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = WasmRelease()

    def derive(self) -> dict:
        return evidence.derive(self.fake.repository, self.fake.release, self.fake, self.fake.keys)

    def test_wasm_fixture_has_both_rows(self) -> None:
        fixture = json.loads((DATA / "wasm-rows.json").read_text(encoding="utf-8"))
        self.assertEqual(set(fixture["platforms"]), set(evidence.TOOLCHAIN_PLATFORMS))
        for key, record in fixture["platforms"].items():
            problems = []
            evidence.check_evidence_record(key, record, problems)
            self.assertEqual(problems, [])

    def test_scalar_and_simd_rows_require_and_record_emsdk_manifests(self) -> None:
        result = self.derive()
        self.assertEqual(set(result["platforms"]), set(evidence.TOOLCHAIN_PLATFORMS))
        for key in evidence.TOOLCHAIN_PLATFORMS:
            record = result["platforms"][key]
            self.assertIn("toolchain_manifest", record)
            self.assertIn(".emsdk-toolchain.sha256-", record["toolchain_manifest"]["name"])
            self.assertEqual(record["toolchain_manifest"]["emscripten_version"], "7.0.0")

    def test_the_receipt_is_the_published_one(self) -> None:
        digest = hashlib.sha256((DATA / EMSDK_RECEIPT).read_bytes()).hexdigest()
        self.assertIn(f".sha256-{digest}.json", EMSDK_RECEIPT)

    def test_explicit_wasm_selection_cannot_report_zero_verified_subjects(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "evidence.json"
            path.write_text(evidence.render(self.derive()), encoding="utf-8")
            args = ["verify", "--release", self.fake.release, "--repository", self.fake.repository,
                    "--evidence", str(path), "--platform", "wasm32", "--root", temporary]
            with patch.object(evidence, "verify_signed_subjects", return_value=[]):
                self.assertEqual(evidence.main(args, fetcher=self.fake), 1)

    def test_missing_toolchain_manifest_is_refused(self) -> None:
        name = next(n for n in self.fake.digests if ".emsdk-toolchain." in n)
        del self.fake.digests[name]
        with self.assertRaisesRegex(evidence.DeriveError, "emsdk toolchain manifests"):
            self.derive()

    def test_release_without_suffix_three_still_requires_toolchain_manifest(self) -> None:
        self.fake.release = "chrome/m161-attested.4"
        name = next(n for n in self.fake.digests if ".emsdk-toolchain." in n)
        del self.fake.digests[name]
        with self.assertRaisesRegex(evidence.DeriveError, "emsdk toolchain manifests"):
            self.derive()

    def test_a_malformed_toolchain_version_is_refused(self) -> None:
        record = json.loads((DATA / "wasm-rows.json").read_text(encoding="utf-8"))["platforms"]["wasm32"]
        for value in ("", "latest", "7.0", "7.0.0\n", "7.0.0-git"):
            with self.subTest(value=value):
                self.fake = WasmRelease(changed_receipt(emsdk={"version": value}))
                with self.assertRaisesRegex(evidence.DeriveError, "missing emsdk toolchain version"):
                    self.derive()
                record["toolchain_manifest"]["emscripten_version"] = value
                problems = []
                evidence.check_evidence_record("wasm32", record, problems)
                self.assertEqual(problems, [f"{evidence.EVIDENCE}: wasm32 emsdk toolchain version "
                                            "is missing or malformed"])

    def test_a_receipt_of_another_shape_is_refused(self) -> None:
        for fields in ({"schema": "skia-builder.emsdk-toolchain-receipt.v2"}, {"emsdk": {}}, {"emsdk": "7.0.0"},
                       {"emsdk": {"version": 7}}):
            with self.subTest(fields=fields):
                self.fake = WasmRelease(changed_receipt(**fields))
                with self.assertRaisesRegex(evidence.DeriveError, "missing emsdk toolchain version"):
                    self.derive()

    def test_wrong_toolchain_digest_is_refused(self) -> None:
        name = next(n for n in self.fake.digests if ".emsdk-toolchain." in n)
        self.fake.digests[name] = "f" * 64
        with self.assertRaisesRegex(evidence.DeriveError, "disagree about the digests"):
            self.derive()

    def test_missing_legal_manifest_is_refused(self) -> None:
        name = next(n for n in self.fake.digests if ".legal-manifest." in n)
        del self.fake.digests[name]
        with self.assertRaisesRegex(evidence.DeriveError, "one attestation and one legal manifest"):
            self.derive()

    def test_fixture_negative_controls_fail_closed(self) -> None:
        fixture = json.loads((DATA / "wasm-rows.json").read_text(encoding="utf-8"))
        for key in evidence.TOOLCHAIN_PLATFORMS:
            for field in ("legal_manifest", "toolchain_manifest"):
                with self.subTest(key=key, field=field):
                    record = dict(fixture["platforms"][key])
                    record.pop(field)
                    problems = []
                    evidence.check_evidence_record(key, record, problems)
                    self.assertTrue(problems)
            record = dict(fixture["platforms"][key])
            record["toolchain_manifest"] = dict(record["toolchain_manifest"], sha256="0" * 64)
            problems = []
            evidence.check_evidence_record(key, record, problems)
            self.assertTrue(problems)


class DeriveTest(unittest.TestCase):
    def derive(self, fake: FakeRelease) -> dict:
        return evidence.derive(fake.repository, fake.release, fake, fake.keys)

    def test_a_release_derives_its_rows(self) -> None:
        fake = FakeRelease()
        result = self.derive(fake)
        self.assertEqual(result["builder"]["commit"], fake.commit)
        record = result["platforms"]["windows-x64"]
        self.assertEqual(record["archive_root"], "build/windows-x64/lib/Release")
        self.assertEqual(sorted(record["archives"]), ["dawn_combined.lib", "skia.lib"])
        self.assertEqual(record["configuration"], "Release")
        self.assertEqual(evidence.render(result), evidence.render(self.derive(fake)))

    def test_non_ios_rows_must_share_one_attestation(self) -> None:
        fake = FakeRelease()
        changed = fake.statement()
        changed["predicate"]["runDetails"] = {"metadata": {"invocationId": "linux"}}
        fake.set_statement(changed, only="linux-x64")
        with self.assertRaisesRegex(evidence.DeriveError, "one shared attestation"):
            self.derive(fake)

    def test_a_non_ios_record_cannot_declare_a_separate_attestation(self) -> None:
        record = self.derive(FakeRelease())["platforms"]["linux-x64"]
        record["attestation"] = {"sha256": "a" * 64}
        problems = []
        evidence.check_evidence_record("linux-x64", record, problems)
        self.assertEqual(len(problems), 1)
        self.assertIn("must use the release's shared attestation", problems[0])

    def test_a_sha256_field_must_be_a_string_not_a_64_digit_number(self) -> None:
        # str(int) of a 64-digit JSON number looks like a digest; the field is not one.
        number = int("1" * 64)
        cases = {
            "asset": lambda r: r.update(sha256=number),
            "attestation": lambda r: r.update(attestation={"sha256": number}),
            "legal manifest": lambda r: r["legal_manifest"].update(sha256=number),
            "archive": lambda r: r["archives"].update({next(iter(r["archives"])): number}),
        }
        for name, change in cases.items():
            with self.subTest(name):
                key = "ios-simulator-arm64" if name == "attestation" else "linux-x64"
                if key == "linux-x64":
                    record = self.derive(FakeRelease())["platforms"][key]
                else:
                    with patch.object(ios.verifier, "verify_subject_with_sigstore"):
                        fake = IosRelease()
                        record = evidence.derive(fake.repository, fake.release, fake,
                                                 fake.keys)["platforms"][key]
                before: list[str] = []
                evidence.check_evidence_record(key, record, before)
                change(record)
                after: list[str] = []
                evidence.check_evidence_record(key, record, after)
                self.assertGreater(len(after), len(before), name)

    def test_a_manifest_whose_bytes_do_not_match_its_digest_is_refused(self) -> None:
        fake = FakeRelease()
        name = next(n for n in fake.files if ".legal-manifest." in n)
        fake.files[name] = fake.files[name].replace(b"Release", b"Debug_")
        with self.assertRaisesRegex(evidence.DeriveError, "do not match its digest"):
            self.derive(fake)

    def test_a_statement_from_another_workflow_is_refused(self) -> None:
        fake = FakeRelease()
        statement = fake.statement()
        statement["predicate"]["buildDefinition"]["externalParameters"]["workflow"]["ref"] = \
            "refs/heads/feature"
        fake.set_statement(statement)
        with self.assertRaisesRegex(evidence.DeriveError, "not built by"):
            self.derive(fake)

    def test_a_statement_that_names_another_asset_digest_is_refused(self) -> None:
        fake = FakeRelease()
        statement = fake.statement()
        statement["subject"][0]["digest"]["sha256"] = "5" * 64
        fake.set_statement(statement)
        with self.assertRaisesRegex(evidence.DeriveError, "disagree about the digests"):
            self.derive(fake)

    def test_a_release_without_a_manifest_is_refused(self) -> None:
        fake = FakeRelease()
        name = next(n for n in fake.digests if ".legal-manifest." in n)
        del fake.digests[name]
        with self.assertRaisesRegex(evidence.DeriveError, "one attestation and one legal manifest"):
            self.derive(fake)

    def test_a_manifest_that_describes_another_archive_is_refused(self) -> None:
        fake = FakeRelease()
        name = next(n for n in fake.files if ".legal-manifest." in n)
        manifest = json.loads(fake.files[name])
        manifest["archive"]["name"] = "skia-build-other-gpu-release.zip"
        data = json.dumps(manifest).encode()
        new_digest = hashlib.sha256(data).hexdigest()
        asset = name.split(".legal-manifest.")[0] + ".zip"
        new_name = f"{asset.removesuffix('.zip')}.legal-manifest.sha256-{new_digest}.json"
        del fake.files[name], fake.digests[name]
        fake.files[new_name] = data
        fake.digests[new_name] = new_digest
        statement = fake.statement()
        for subject in statement["subject"]:
            if subject["name"] == name:
                subject["name"], subject["digest"]["sha256"] = new_name, new_digest
        fake.set_statement(statement)
        with self.assertRaisesRegex(evidence.DeriveError, "does not describe"):
            self.derive(fake)

    def test_verify_refuses_evidence_that_differs_from_the_release(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "evidence.json"
            fake = FakeRelease({k: v for k, v in evidence.PLATFORM_ASSETS.items()
                                if k in {"linux-x64", "linux-arm64", "windows-x64", "windows-arm64"}})
            selection = [arg for key in fake.keys for arg in ("--platform", key)]
            args = ["verify", "--release", fake.release, "--repository", fake.repository,
                    "--evidence", str(path), *selection]
            path.write_text(evidence.render(evidence.derive(fake.repository, fake.release, fake,
                                                            fake.keys)))
            signature = SharedSignedSubjectsTest()
            signature.setUp()
            signature.fake = fake
            self.assertEqual(evidence.main(args, fetcher=fake, runner=signature.runner()), 0)
            out = Path(temporary) / "derived.json"
            self.assertEqual(evidence.main(["derive", "--release", fake.release,
                "--repository", fake.repository, "--out", str(out), *selection],
                fetcher=fake), 0)
            self.assertEqual(out.read_bytes(), path.read_bytes())
            data = json.loads(path.read_text())
            data["platforms"]["linux-x64"]["archives"]["libskia.a"] = "6" * 64
            path.write_text(evidence.render(data))
            self.assertEqual(evidence.main(args, fetcher=fake), 1)

    def test_verify_binds_the_selected_ios_archive_to_release_and_lock_digest(self) -> None:
        fake = IosRelease()
        signed = SignedSubjectsTest()
        signed.setUp()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pinned = root / evidence.EVIDENCE
            pinned.parent.mkdir(parents=True)
            pinned.write_text(evidence.render(signed.derived), encoding="utf-8")
            actual_args = ["verify", "--release", signed.fake.release,
                           "--repository", signed.fake.repository,
                           "--platform", signed.fake.target.value,
                           "--expected-digest", signed.fake.digests[signed.fake.target.asset],
                           "--root", str(root)]
            with patch.object(ios.verifier, "verify_subject_with_sigstore"):
                self.assertEqual(evidence.main(actual_args, fetcher=signed.fake,
                                               runner=signed.runner()), 0)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "evidence.json"
            with patch.object(ios.verifier, "verify_subject_with_sigstore"):
                derived = evidence.derive(fake.repository, fake.release, fake, fake.keys)
            path.write_text(evidence.render(derived), encoding="utf-8")
            base = ["verify", "--repository", fake.repository, "--evidence", str(path),
                    "--platform", fake.target.value, "--root", temporary]
            correct = [*base, "--release", fake.release, "--expected-digest",
                       fake.digests[fake.target.asset]]
            with patch.object(ios.verifier, "verify_subject_with_sigstore"):
                wrong_digest = [*base, "--release", fake.release, "--expected-digest",
                                "0" * 64]
                self.assertEqual(evidence.main(wrong_digest, fetcher=fake), 1)
                wrong_release = [*base, "--release", "chrome/m158-attested.3",
                                 "--expected-digest", fake.digests[fake.target.asset]]
                self.assertEqual(evidence.main(wrong_release, fetcher=fake), 1)
            def unattested_runner(args):
                return subprocess.CompletedProcess(args, 1, "", "unattested")
            with patch.object(ios.verifier, "verify_subject_with_sigstore"):
                self.assertEqual(evidence.main(correct, fetcher=fake,
                                               runner=unattested_runner), 2)

    def test_the_committed_fixture_is_a_release_derivation_shape(self) -> None:
        pinned = json.loads((ROOT / evidence.EVIDENCE).read_text(encoding="utf-8"))
        self.assertEqual(sorted(pinned["platforms"]), sorted(
            set(evidence.PLATFORM_ASSETS)))
        for key, record in pinned["platforms"].items():
            self.assertEqual(record["asset"], evidence.PLATFORM_ASSETS[key])


def macho_object(arch="arm64", platform=7, sdk=0):
    cpu, subtype = {"arm64": (0x100000c, 0), "arm64e": (0x100000c, 2),
                    "x86_64": (0x1000007, 3), "arm": (12, 0)}[arch]
    return struct.pack("<8I", 0xfeedfacf, cpu, subtype, 1, 1, 24, 0, 0) + struct.pack(
        "<6I", 0x32, 24, platform, 0x110000, sdk, 0)


class IosRelease(FakeRelease):
    repository = ios.verifier.BUILDER_REPOSITORY_URL

    def __init__(self, target=ios.IosTarget.SIMULATOR):
        self.target = target
        self.files, self.digests = {}, {}
        self.keys = {target.value: target.asset}
        self.contents = {}
        self.manifest = {
            "schema": ios.verifier.LEGAL_MANIFEST_SCHEMA, "exhaustive": True, "gaps": [],
            "cell": {"platform": "ios", "target": target.target,
                     "architectures": target.architectures, "variant": "gpu",
                     "configuration": "Release"},
            "source_revisions": {name: {"commit": self.commit, "expected": self.commit}
                                 for name in ("skia", "dawn")},
            "licenses": {"test": {"text": "license", "sha256": evidence.sha256_hex(b"license")}},
            "zip_members": [], "static_archives": {},
        }
        for arch in target.architectures:
            for library in drift.REQUIRED_LIBRARIES:
                name = f"build/ios-gpu/lib/Release/{target.target}-{arch}/lib{library}.a"
                body = macho_object(arch, 2 if target is ios.IosTarget.DEVICE else 7)
                header = f'{"x.o/":<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(body):<10}`\n'.encode()
                data = b"!<arch>\n" + header + body + (b"\n" if len(body) % 2 else b"")
                self.contents[name] = data
                self.manifest["zip_members"].append({"kind": "static-archive", "name": name,
                                                      "sha256": evidence.sha256_hex(data)})
                self.manifest["static_archives"][name] = {"slices": {arch: {
                    "members": [{"name": "x.o", "sha256": evidence.sha256_hex(body),
                                 "objects": ["x.o"], "licenses": ["test"]}], "symbol_tables": []}}}
        self.contents["include/header.h"] = b"header"
        self.manifest["zip_members"].append({"kind": "packaged-file", "name": "include/header.h",
            "sha256": evidence.sha256_hex(b"header"), "licenses": ["test"]})
        self.publish()

    def publish(self):
        self.files, self.digests = {}, {}
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as handle:
            for name, data in self.contents.items():
                handle.writestr(name, data)
        asset = self.target.asset
        self.files[asset] = buffer.getvalue()
        digest = evidence.sha256_hex(self.files[asset])
        self.digests[asset] = digest
        self.manifest["archive"] = {"name": asset, "sha256": digest}
        data = json.dumps(self.manifest).encode()
        manifest_digest = evidence.sha256_hex(data)
        name = f'{asset.removesuffix(".zip")}.legal-manifest.sha256-{manifest_digest}.json'
        self.files[name], self.digests[name] = data, manifest_digest
        v = ios.verifier
        self.set_statement({"_type": v.STATEMENT_TYPE, "predicateType": v.PREDICATE_TYPE,
            "subject": [{"name": n, "digest": {"sha256": d}} for n, d in self.digests.items()],
            "predicate": {"buildDefinition": {"buildType": v.BUILD_TYPE,
                "externalParameters": {"workflow": {"ref": v.BUILDER_SOURCE_REF,
                    "repository": self.repository, "path": v.BUILDER_WORKFLOW_PATH}},
                "internalParameters": {"github": {"runner_environment": v.RUNNER_ENVIRONMENT,
                    "repository_id": v.BUILDER_REPOSITORY_ID,
                    "repository_owner_id": v.BUILDER_OWNER_ID}},
                "resolvedDependencies": [{"uri": f"git+{self.repository}@{v.BUILDER_SOURCE_REF}",
                                          "digest": {"gitCommit": self.commit}}]},
                "runDetails": {"builder": {"id": v.BUILDER_SIGNER_URI},
                               "metadata": {"invocationId": "fixture"}}}})

    def rename_root(self, old, new):
        self.contents = {name.replace(old, new): data for name, data in self.contents.items()}
        for row in self.manifest["zip_members"]:
            row["name"] = row["name"].replace(old, new)
        self.manifest["static_archives"] = {name.replace(old, new): data
            for name, data in self.manifest["static_archives"].items()}


class IosEvidenceTests(unittest.TestCase):
    def derive(self, fake):
        # Synthetic signatures are the only mocked verification boundary.
        with patch.object(ios.verifier, "verify_subject_with_sigstore") as signature:
            result = evidence.derive(fake.repository, fake.release, fake, fake.keys)
        self.assertEqual(signature.call_count, 2)
        return result["platforms"][fake.target.value]

    def test_device_and_dual_root_simulator(self):
        for target in ios.IosTarget:
            with self.subTest(target=target):
                row = self.derive(IosRelease(target))
                self.assertEqual(row["archive_root"], target.root)
                self.assertEqual(set(row["archives"]), {f"lib{n}.a" for n in drift.REQUIRED_LIBRARIES})
                self.assertEqual(evidence.PLATFORM_ASSETS[target.value], target.asset)

    def replace_object(self, fake, root_arch, body):
        name = f"build/ios-gpu/lib/Release/{fake.target.target}-{root_arch}/libskia.a"
        header = f'{"x.o/":<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(body):<10}`\n'.encode()
        data = b"!<arch>\n" + header + body + (b"\n" if len(body) % 2 else b"")
        fake.contents[name] = data
        next(r for r in fake.manifest["zip_members"] if r["name"] == name)["sha256"] = evidence.sha256_hex(data)
        piece = next(iter(fake.manifest["static_archives"][name]["slices"].values()))
        piece["members"][0]["sha256"] = evidence.sha256_hex(body)
        fake.publish()

    def test_object_cpu_and_platform_bind_every_root(self):
        for target in ios.IosTarget:
            for root in target.architectures:
                for body in (macho_object("x86_64" if root == "arm64" else "arm64"),
                             macho_object(root, 7 if target is ios.IosTarget.DEVICE else 2),
                             macho_object(root, 1), macho_object(root, 3),
                             macho_object(root, 0), macho_object("arm"), b"text"):
                    with self.subTest(target=target, root=root, body=body):
                        fake = IosRelease(target)
                        self.replace_object(fake, root, body)
                        with self.assertRaisesRegex(evidence.DeriveError, "iOS"):
                            self.derive(fake)

    def test_later_object_in_unselected_root_is_checked(self):
        fake = IosRelease()
        name = "build/ios-gpu/lib/Release/simulator-x86_64/libskia.a"
        body = macho_object("x86_64", 2)
        header = f'{"bad.o/":<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(body):<10}`\n'.encode()
        fake.contents[name] += header + body
        next(r for r in fake.manifest["zip_members"] if r["name"] == name)["sha256"] = evidence.sha256_hex(fake.contents[name])
        fake.manifest["static_archives"][name]["slices"]["x86_64"]["members"].append({
            "name": "bad.o", "sha256": evidence.sha256_hex(body),
            "objects": ["bad.o"], "licenses": ["test"]})
        fake.publish()
        with self.assertRaisesRegex(evidence.DeriveError, "object platform"):
            self.derive(fake)

    def test_source_revisions_are_concrete_git_ids(self):
        for name in ("skia", "dawn"):
            for value in (None, "", "main", "a" * 39, "a" * 64, "A" * 40, "0" * 40):
                with self.subTest(name=name, value=value):
                    fake = IosRelease()
                    fake.manifest["source_revisions"][name] = dict(commit=value, expected=value)
                    fake.publish()
                    with self.assertRaisesRegex(evidence.DeriveError, "source revision"):
                        self.derive(fake)

    def test_null_builder_object_id_is_rejected(self):
        fake = IosRelease()
        fake.commit = "0" * 40
        fake.publish()
        with self.assertRaisesRegex(evidence.DeriveError, "builder source revision"):
            self.derive(fake)

    def test_pinned_source_expectations_are_preserved(self):
        fake = IosRelease()
        with patch.object(ios.verifier, "verify_subject_with_sigstore"):
            with self.assertRaisesRegex(evidence.DeriveError, "revision differs"):
                evidence.derive(fake.repository, fake.release, fake, fake.keys,
                                {"skia": "a" * 40, "dawn": fake.commit})

    def test_explicit_inactive_ios_cli_selection(self):
        fake = IosRelease()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            out = root / "inactive.json"
            with patch.object(ios.verifier, "verify_subject_with_sigstore"):
                self.assertEqual(evidence.main(["derive", "--release", fake.release,
                    "--repository", fake.repository, "--root", str(root), "--out", str(out),
                    "--platform", fake.target.value], fetcher=fake), 0)
            self.assertEqual(set(json.loads(out.read_text())["platforms"]), {fake.target.value})
            self.assertFalse((root / "gpu-runtime/renderer-lock.json").exists())

    def test_unknown_or_malformed_object_evidence(self):
        valid = macho_object()
        malformed = [valid[:31], valid[:-1], valid[:32], macho_object("arm64e", 8)]
        for offset, value in ((4, 0x1000012), (8, 1), (12, 6), (16, 0),
                              (16, 2), (20, 16), (32, 0x25), (32, 0x99),
                              (36, 8), (36, 32), (52, 1)):
            body = bytearray(valid)
            struct.pack_into("<I", body, offset, value)
            malformed.append(bytes(body))
        for body in malformed:
            with self.subTest(body=body):
                fake = IosRelease()
                self.replace_object(fake, "arm64", body)
                with self.assertRaisesRegex(evidence.DeriveError, "iOS"):
                    self.derive(fake)

    def test_unset_sdk_is_valid_platform_evidence(self):
        for target in ios.IosTarget:
            fake = IosRelease(target)
            self.derive(fake)
            self.replace_object(fake, "arm64", macho_object("arm64", 2 if target is ios.IosTarget.DEVICE else 7, 0x1a0000))
            self.derive(fake)

    def test_unknown_and_swapped_roots(self):
        for replacement in ("device-arm64", "simulator-mips", "simulator-arm64/extra"):
            with self.subTest(replacement=replacement):
                fake = IosRelease()
                fake.rename_root("simulator-arm64", replacement)
                fake.publish()
                with self.assertRaisesRegex(evidence.DeriveError, "archive roots"):
                    self.derive(fake)

    def test_duplicate_root_members(self):
        fake = IosRelease()
        fake.manifest["zip_members"].append(copy.deepcopy(fake.manifest["zip_members"][0]))
        fake.publish()
        with self.assertRaisesRegex(evidence.DeriveError, "more than once"):
            self.derive(fake)

    def test_missing_library_in_either_root(self):
        for arch in ("arm64", "x86_64"):
            fake = IosRelease()
            name = f"build/ios-gpu/lib/Release/simulator-{arch}/libskia.a"
            del fake.contents[name], fake.manifest["static_archives"][name]
            fake.manifest["zip_members"] = [r for r in fake.manifest["zip_members"] if r["name"] != name]
            fake.publish()
            with self.assertRaisesRegex(evidence.DeriveError, "missing iOS libraries"):
                self.derive(fake)

    def test_altered_unselected_library_and_header_digests(self):
        for name in ("build/ios-gpu/lib/Release/simulator-x86_64/libskia.a", "include/header.h"):
            fake = IosRelease()
            next(r for r in fake.manifest["zip_members"] if r["name"] == name)["sha256"] = "0" * 64
            fake.publish()
            with self.assertRaisesRegex(evidence.DeriveError, "inventory differs"):
                self.derive(fake)

    def test_altered_archive_and_manifest_bytes(self):
        for kind in (".zip", ".legal-manifest."):
            fake = IosRelease()
            name = next(n for n in fake.files if n.endswith(kind) or kind in n)
            fake.files[name] += b" "
            with self.assertRaisesRegex(evidence.DeriveError, "digest"):
                self.derive(fake)

    def test_unsupported_platform_architecture_and_swapped_assets(self):
        for key, asset in (("ios-simulator-x86_64", ios.IosTarget.SIMULATOR.asset),
                           ("plan9-arm64", ios.IosTarget.DEVICE.asset),
                           ("ios-device-arm64", ios.IosTarget.SIMULATOR.asset)):
            fake = IosRelease()
            fake.keys = {key: asset}
            with self.assertRaisesRegex(evidence.DeriveError, "unsupported platform or swapped asset"):
                self.derive(fake)
        for field, value in (("platform", "macos"), ("architectures", ["x86_64"]),
                             ("target", "device"), ("configuration", "Debug")):
            fake = IosRelease()
            fake.manifest["cell"][field] = value
            fake.publish()
            with self.assertRaisesRegex(evidence.DeriveError, "unsupported iOS"):
                self.derive(fake)

    def test_wrong_slice_architecture(self):
        fake = IosRelease()
        row = next(iter(fake.manifest["static_archives"].values()))
        row["slices"]["x86_64"] = row["slices"].pop("arm64")
        fake.publish()
        with self.assertRaisesRegex(evidence.DeriveError, "unsupported iOS archive architecture"):
            self.derive(fake)

    def test_non_archive_library_is_rejected(self):
        fake = IosRelease(ios.IosTarget.DEVICE)
        name = next(iter(fake.manifest["static_archives"]))
        fake.contents[name] = b"not an archive"
        next(row for row in fake.manifest["zip_members"] if row["name"] == name)["sha256"] = evidence.sha256_hex(fake.contents[name])
        fake.publish()
        with self.assertRaisesRegex(evidence.DeriveError, "not a static archive"):
            self.derive(fake)

    def test_duplicate_zip_member_is_rejected(self):
        fake = IosRelease(ios.IosTarget.DEVICE)
        buffer = io.BytesIO(fake.files[fake.target.asset])
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(buffer, "a") as handle:
                handle.writestr("include/header.h", b"header")
        fake.files[fake.target.asset] = buffer.getvalue()
        digest = evidence.sha256_hex(buffer.getvalue())
        fake.digests[fake.target.asset] = digest
        fake.manifest["archive"]["sha256"] = digest
        old = next(n for n in fake.files if ".legal-manifest." in n)
        data = json.dumps(fake.manifest).encode()
        new_digest = evidence.sha256_hex(data)
        new = old.replace(fake.digests[old], new_digest)
        del fake.files[old], fake.digests[old]
        fake.files[new], fake.digests[new] = data, new_digest
        statement = fake.statement()
        statement["subject"] = [{"name": n, "digest": {"sha256": d}}
                                for n, d in fake.digests.items() if ".provenance" not in n]
        fake.set_statement(statement)
        with self.assertRaisesRegex(evidence.DeriveError, "duplicate ZIP member"):
            self.derive(fake)

    def test_signature_failure_stops_selection(self):
        fake = IosRelease()
        with patch.object(ios.verifier, "verify_subject_with_sigstore",
                          side_effect=ios.verifier.VerificationError("invalid signature")):
            with self.assertRaisesRegex(evidence.DeriveError, "invalid signature"):
                evidence.derive(fake.repository, fake.release, fake, fake.keys)
class FetchTest(unittest.TestCase):
    API = "https://api.github.com/repos/danielraffel/skia-builder/releases/tags/chrome/m161-attested.3"
    TOKEN = "ghs_planted"

    def fetch(self, answers: list, url: str = API, **env: str) -> tuple[object, list, list, str]:
        """The result or the error, each request, each wait, and what was printed."""
        requests, waits, log = [], [], io.StringIO()

        def urlopen(request, timeout):
            requests.append(request)
            answer = answers[len(requests) - 1]
            if isinstance(answer, int):
                raise urllib.error.HTTPError(request.full_url, answer, "refused", {}, None)
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(answer)

        with patch.object(evidence.urllib.request, "urlopen", urlopen), patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stderr(log), contextlib.redirect_stdout(log):
            try:
                result: object = evidence.open_with_retry(url, 60, sleep=waits.append)
            except OSError as error:
                result = error
        self.assertNotIn(self.TOKEN, f"{log.getvalue()}{result}")
        return result, requests, waits, log.getvalue()

    def test_only_the_api_gets_the_token_and_no_redirect_does(self) -> None:
        download = "https://github.com/danielraffel/skia-builder/releases/download/chrome/m161-attested.3/x.zip"
        for name in ("GH_TOKEN", "GITHUB_TOKEN"):
            for url, sent in ((self.API, True), (download, False), ("https://api.github.com.example/x", False)):
                with self.subTest(name=name, url=url):
                    result, (request,), _, _ = self.fetch([b"{}"], url, **{name: self.TOKEN})
                    self.assertEqual(result, b"{}")
                    # urllib copies `headers` to a redirect's target and leaves these behind.
                    self.assertEqual(request.unredirected_hdrs.get("Authorization"),
                                     f"Bearer {self.TOKEN}" if sent else None)
                    self.assertEqual(request.headers, {})
        self.assertIsNone(self.fetch([b"{}"])[1][0].get_header("Authorization"))

    def test_a_token_with_a_newline_is_cleaned_or_refused_and_never_shown(self) -> None:
        for name in ("GH_TOKEN", "GITHUB_TOKEN"):
            with self.subTest(name=name):
                result, (request,), _, _ = self.fetch([b"{}"], **{name: f"{self.TOKEN}\n"})
                self.assertEqual(result, b"{}")
                self.assertEqual(request.unredirected_hdrs["Authorization"], f"Bearer {self.TOKEN}")
        _, (request,), _, _ = self.fetch([b"{}"], GH_TOKEN="\n", GITHUB_TOKEN=self.TOKEN)
        self.assertEqual(request.unredirected_hdrs["Authorization"], f"Bearer {self.TOKEN}")
        # The real client must not see these: it quotes a refused header in its error.
        for token in ("ghs_planted\nsecond", "ghs_planted\r\nsecond", "ghs_planted second", "ghs_planted\u2028second"):
            with self.subTest(token=token):
                output = io.StringIO()
                with patch.dict(os.environ, {"GH_TOKEN": token}, clear=True), \
                        contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
                    with self.assertRaises(OSError) as raised:
                        evidence.open_with_retry(self.API, 60)
                    self.assertEqual(evidence.main(["verify", "--release", RELEASE, "--platform", "linux-x64"]), 2)
                self.assertEqual(str(raised.exception), "the GitHub token has whitespace or unprintable characters in it")
                self.assertIsNone(raised.exception.__context__)
                self.assertIn("the GitHub token has whitespace", output.getvalue())
                for part in ("ghs_planted", "second", "Bearer"):
                    self.assertNotIn(part, f"{raised.exception!r}{output.getvalue()}")

    def test_a_transient_failure_is_retried_a_bounded_number_of_times(self) -> None:
        for failure in (403, 429, 500, 503, urllib.error.URLError("reset"), TimeoutError("slow"),
                        http.client.IncompleteRead(b"", 5)):
            with self.subTest(failure=repr(failure)):
                result, requests, waits, log = self.fetch([failure, b"ok"], GH_TOKEN=self.TOKEN)
                self.assertEqual((result, len(requests), waits), (b"ok", 2, [2]))
                self.assertIn("retrying in 2s", log)
                result, requests, waits, _ = self.fetch([failure] * 9, GH_TOKEN=self.TOKEN)
                self.assertIsInstance(result, OSError)
                self.assertEqual((len(requests), waits), (4, [2, 8, 30]))

    def test_a_definite_refusal_is_not_retried(self) -> None:
        for code in (401, 404):
            result, requests, waits, _ = self.fetch([code, b"ok"], GH_TOKEN=self.TOKEN)
            self.assertEqual((result.code, len(requests), waits), (code, 1, []))


class SignedSubjectsTest(unittest.TestCase):
    """verify runs Sigstore on each platform's own attestation, for its ZIP and manifest."""

    def setUp(self) -> None:
        self.fake = IosRelease()
        with patch.object(ios.verifier, "verify_subject_with_sigstore"):
            self.derived = evidence.derive(self.fake.repository, self.fake.release, self.fake,
                                           self.fake.keys)
        self.calls: list[list[str]] = []
        self.trusted = evidence.trusted_verifier()

    def runner(self, mutate=None, returncode=0):
        def run(args):
            self.calls.append(args)
            bundle = Path(args[args.index("--bundle") + 1])
            statement = evidence.statement_of(bundle.read_bytes())
            certificate = dict(self.trusted.CERTIFICATE_FIELDS,
                               sourceRepositoryDigest=self.fake.commit,
                               runInvocationURI="fixture")
            result = {"verificationResult": {"signature": {"certificate": certificate},
                                             "statement": statement}}
            if mutate:
                mutate(result["verificationResult"])
            return subprocess.CompletedProcess(args, returncode, json.dumps([result]), "")
        return run

    def verify(self, runner) -> list[str]:
        return evidence.verify_signed_subjects(self.fake.repository, self.fake.release,
                                               self.derived, self.fake, runner)

    def test_the_zip_and_the_manifest_are_verified_against_the_platforms_own_bundle(self) -> None:
        names = self.verify(self.runner())
        record = self.derived["platforms"]["ios-simulator-arm64"]
        self.assertEqual(names, [record["asset"], record["legal_manifest"]["name"]])
        self.assertEqual(len(self.calls), 2)
        for call in self.calls:
            self.assertEqual(call[:3], ["gh", "attestation", "verify"])
            self.assertIn("--source-digest", call)

    def test_wasm_subjects_are_verified_against_the_shared_bundle(self) -> None:
        fake = WasmRelease()
        with patch.object(ios.verifier, "verify_subject_with_sigstore"):
            derived = evidence.derive(fake.repository, fake.release, fake, fake.keys)
        calls = []
        trusted = evidence.trusted_verifier()

        def runner(args):
            calls.append(args)
            bundle = Path(args[args.index("--bundle") + 1])
            statement = evidence.statement_of(bundle.read_bytes())
            certificate = dict(trusted.CERTIFICATE_FIELDS,
                               sourceRepositoryDigest=fake.commit, runInvocationURI="fixture")
            result = {"verificationResult": {"signature": {"certificate": certificate},
                                             "statement": statement}}
            return subprocess.CompletedProcess(args, 0, json.dumps([result]), "")

        names = evidence.verify_signed_subjects(fake.repository, fake.release, derived, fake, runner)
        self.assertEqual(len(names), 6)
        self.assertEqual(len(calls), 6)

    def test_a_refused_signature_is_an_error(self) -> None:
        with self.assertRaisesRegex(evidence.DeriveError, "does not cover"):
            self.verify(self.runner(returncode=1))

    def test_a_certificate_for_another_commit_is_an_error(self) -> None:
        def other_commit(result):
            result["signature"]["certificate"]["sourceRepositoryDigest"] = "d" * 40
        with self.assertRaisesRegex(evidence.DeriveError, "sourceRepositoryDigest"):
            self.verify(self.runner(other_commit))

    def test_a_statement_other_than_the_bundles_is_an_error(self) -> None:
        with self.assertRaisesRegex(evidence.DeriveError, "not the bundle's statement"):
            self.verify(self.runner(lambda result: result.update(statement={})))

    def test_a_zip_that_differs_from_the_evidence_is_an_error(self) -> None:
        asset = self.derived["platforms"]["ios-simulator-arm64"]["asset"]
        self.fake.files[asset] = b"tampered"
        with self.assertRaisesRegex(evidence.DeriveError, "do not match the evidence digest"):
            self.verify(self.runner())

    def test_a_bundle_the_release_does_not_publish_is_an_error(self) -> None:
        self.derived["platforms"]["ios-simulator-arm64"]["attestation"]["sha256"] = "9" * 64
        with self.assertRaisesRegex(evidence.DeriveError, "publishes no attestation bundle"):
            self.verify(self.runner())

    def test_verify_runs_the_signature_check(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "evidence.json"
            args = ["verify", "--release", self.fake.release, "--repository",
                    self.fake.repository, "--evidence", str(path)]
            args += ["--platform", self.fake.target.value, "--root", temporary]
            path.write_text(evidence.render(self.derived), encoding="utf-8")
            with patch.object(ios.verifier, "verify_subject_with_sigstore"):
                self.assertEqual(evidence.main(args, fetcher=self.fake, runner=self.runner()), 0)
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(evidence.main(args, fetcher=self.fake,
                                               runner=self.runner(returncode=1)), 2)


class SharedSignedSubjectsTest(unittest.TestCase):
    """Explicit selections verify both subjects against the shared bundle."""

    def setUp(self) -> None:
        self.fake = FakeRelease({key: evidence.PLATFORM_ASSETS[key] for key in
                                 ("android-arm64-v8a", "android-x86_64")})
        self.derived = evidence.derive(self.fake.repository, self.fake.release, self.fake,
                                       self.fake.keys)
        self.calls = []
        self.trusted = evidence.trusted_verifier()

    def runner(self, mutate=None, returncode=0):
        def run(args):
            self.calls.append(args)
            bundle = Path(args[args.index("--bundle") + 1])
            statement = evidence.statement_of(bundle.read_bytes())
            certificate = dict(self.trusted.CERTIFICATE_FIELDS,
                               sourceRepositoryDigest=self.fake.commit,
                               runInvocationURI="fixture")
            result = {"verificationResult": {"signature": {"certificate": certificate},
                                             "statement": statement}}
            if mutate:
                mutate(result["verificationResult"])
            return subprocess.CompletedProcess(args, returncode, json.dumps([result]), "")
        return run

    def verify(self, runner):
        return evidence.verify_signed_subjects(self.fake.repository, self.fake.release,
                                               self.derived, self.fake, runner,
                                               set(self.fake.keys))

    def test_both_android_abis_verify_archive_and_manifest(self) -> None:
        names = self.verify(self.runner())
        expected = [self.derived["platforms"][key]["asset"] for key in self.fake.keys]
        expected += [self.derived["platforms"][key]["legal_manifest"]["name"]
                     for key in self.fake.keys]
        self.assertEqual(set(names), set(expected))
        self.assertEqual(len(self.calls), 4)

    def test_linux_and_both_android_abis_verify_all_six_subjects(self) -> None:
        self.fake = FakeRelease({key: evidence.PLATFORM_ASSETS[key] for key in
                                 ("android-arm64-v8a", "android-x86_64", "linux-arm64")})
        self.derived = evidence.derive(self.fake.repository, self.fake.release, self.fake, self.fake.keys)
        self.assertEqual(len(self.verify(self.runner())), 6)
        self.assertEqual(len(self.calls), 6)

    def test_each_desktop_platform_verifies_its_archive_and_manifest(self) -> None:
        for key in ("linux-x64", "linux-arm64", "windows-x64"):
            with self.subTest(platform=key):
                self.fake = FakeRelease({key: evidence.PLATFORM_ASSETS[key]})
                self.derived = evidence.derive(self.fake.repository, self.fake.release, self.fake, self.fake.keys)
                self.assertEqual(len(self.verify(self.runner())), 2)

    def test_a_platform_selection_cannot_report_zero_verified_subjects(self) -> None:
        for key in ("linux-x64", "linux-arm64", "windows-x64", "windows-arm64"):
            with self.subTest(platform=key):
                self.check_zero_subjects(key)

    def check_zero_subjects(self, key: str) -> None:
        fake = FakeRelease({key: evidence.PLATFORM_ASSETS[key]})
        derived = evidence.derive(fake.repository, fake.release, fake, fake.keys)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "evidence.json"
            path.write_text(evidence.render(derived))
            args = ["verify", "--release", fake.release, "--repository", fake.repository,
                    "--evidence", str(path), "--platform", key, "--root", temporary]
            with patch.object(evidence, "verify_signed_subjects", return_value=[]):
                self.assertEqual(evidence.main(args, fetcher=fake), 1)

    def test_missing_shared_bundle_is_refused(self) -> None:
        key = "android-arm64-v8a"
        bundle = next(name for name in self.fake.digests
                      if name.startswith(evidence.PLATFORM_ASSETS[key].removesuffix(".zip")
                                         + ".provenance-attestation."))
        del self.fake.digests[bundle]
        with self.assertRaisesRegex(evidence.DeriveError, "publishes no attestation bundle"):
            self.verify(self.runner())

    def test_altered_shared_bundle_is_refused(self) -> None:
        key = "android-arm64-v8a"
        bundle = next(name for name in self.fake.files
                      if name.startswith(evidence.PLATFORM_ASSETS[key].removesuffix(".zip")
                                         + ".provenance-attestation."))
        self.fake.files[bundle] += b"altered"
        with self.assertRaisesRegex(evidence.DeriveError, "bytes do not match the digest"):
            self.verify(self.runner())

    def test_failed_android_verifier_is_refused(self) -> None:
        with self.assertRaisesRegex(evidence.DeriveError, "does not cover"):
            self.verify(self.runner(returncode=1))

    def test_wrong_android_subject_digest_is_refused(self) -> None:
        key = "android-x86_64"
        self.derived["platforms"][key]["sha256"] = "0" * 64
        with self.assertRaisesRegex(evidence.DeriveError, "do not match the evidence digest"):
            self.verify(self.runner())


if __name__ == "__main__":
    unittest.main()
