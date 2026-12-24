#!/usr/bin/env python3
"""Unit tests for check_renderer_lock.py: each kind of drift fails on its own."""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_renderer_lock as drift  # noqa: E402

COPIED = (drift.LOCK, drift.WORKAROUNDS,
          "framework/core/render/src/gpu_surface_dawn.cpp",
          "gpu-runtime/src/gpu_surface_dawn.cpp",
          *drift.READERS, *drift.RECORDS, *drift.DOCUMENTS,
          drift.evidence.PLATFORM_FILE, drift.evidence.EVIDENCE)


class RendererLockDriftTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for relative in COPIED:
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)
        self.lock = json.loads((self.root / drift.LOCK).read_text(encoding="utf-8"))
        self.platform = self.lock["platforms"][drift.PLATFORM]

    def edit_json(self, relative: str, change) -> None:
        path = self.root / relative
        value = json.loads(path.read_text(encoding="utf-8"))
        change(value)
        path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")

    def edit_text(self, relative: str, old: str, new: str) -> None:
        path = self.root / relative
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text, f"{old!r} is not in {relative}, so the case tests nothing")
        path.write_text(text.replace(old, new), encoding="utf-8")

    def assert_drift(self, fragment: str) -> None:
        problems = drift.check(self.root)
        self.assertTrue(any(fragment in problem for problem in problems),
                        f"expected {fragment!r} in {problems}")

    def test_the_checkout_agrees(self) -> None:
        self.assertEqual(drift.check(ROOT), [])

    @staticmethod
    def add_row(lock: dict, key: str, windows: bool = False) -> dict:
        """Add a synthetic non-macOS row; real rows land in a later PR."""
        import hashlib
        def digest(label: str) -> str:
            return hashlib.sha256(f"{key}/{label}".encode()).hexdigest()
        names = ["skia", "dawn_combined", "svg", "skresources", "skshaper", "skparagraph",
                 "skunicode_core", "skunicode_icu"]
        files = [f"{n}.lib" if windows else f"lib{n}.a" for n in names]
        row = {"asset": drift.evidence.PLATFORM_ASSETS[key], "sha256": digest("asset"),
               "configuration": "Release", "archive_root": f"build/{key}/lib/Release",
               "release": "chrome/m161-attested.1", "builder_commit": "a" * 40,
               "archives": {f: digest(f) for f in files}}
        lock["platforms"][key] = row
        return row

    def write_evidence(self) -> None:
        """Pin evidence that agrees with the rows now in the lock."""
        lock = json.loads((self.root / drift.LOCK).read_text(encoding="utf-8"))
        records = {}
        for key, row in lock["platforms"].items():
            if key == drift.PLATFORM:
                continue
            stem = row["asset"].removesuffix(".zip")
            manifest = "1" * 64
            records[key] = {"asset": row["asset"], "sha256": row["sha256"],
                            "legal_manifest": {"name": f"{stem}.legal-manifest.sha256-{manifest}.json",
                                               "sha256": manifest},
                            "configuration": "Release", "archive_root": row["archive_root"],
                            "archives": dict(row["archives"])}
        target = self.root / drift.evidence.EVIDENCE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({
            "schema": drift.evidence.SCHEMA, "release": "chrome/m161-attested.1",
            "builder": {"repository": "https://github.com/danielraffel/skia-builder",
                        "commit": "a" * 40},
            "attestation": {"sha256": "2" * 64}, "platforms": records}), encoding="utf-8")

    def with_rows(self, change=None) -> None:
        def edit(lock):
            # Synthetic rows replace the real ones so the evidence written
            # below describes exactly the rows under test.
            for key in [k for k in lock["platforms"] if k != drift.PLATFORM]:
                del lock["platforms"][key]
            self.add_row(lock, "linux-x64")
            self.add_row(lock, "linux-arm64")
            self.add_row(lock, "windows-x64", windows=True)
        self.edit_json(drift.LOCK, edit)
        self.write_evidence()
        if change:
            self.edit_json(drift.LOCK, change)

    def test_a_row_added_to_the_lock_is_checked_and_agrees(self) -> None:
        self.with_rows()
        self.assertEqual(drift.check(self.root), [])

    def test_a_zeroed_digest_in_a_non_macos_row_is_drift(self) -> None:
        self.with_rows(lambda lock: lock["platforms"]["linux-x64"]["archives"]
                       .update({"libskia.a": "0" * 64}))
        self.assert_drift("linux-x64 libskia.a digest is an all-zero placeholder")

    def test_a_zeroed_asset_digest_in_a_non_macos_row_is_drift(self) -> None:
        self.with_rows(lambda lock: lock["platforms"]["linux-arm64"].update(sha256="0" * 64))
        self.assert_drift("linux-arm64 asset digest is an all-zero placeholder")

    def test_swapped_asset_digests_across_rows_are_drift(self) -> None:
        def swap(lock):
            rows = lock["platforms"]
            rows["linux-arm64"]["sha256"] = rows["linux-x64"]["sha256"]
        self.with_rows(swap)
        self.assert_drift("asset digest repeats linux-x64 asset")

    def test_a_row_without_a_release_is_drift(self) -> None:
        self.with_rows(lambda lock: lock["platforms"]["linux-x64"].pop("release"))
        self.assert_drift("linux-x64 release is not")

    def test_a_windows_row_must_lock_lib_names(self) -> None:
        self.with_rows(lambda lock: lock["platforms"]["windows-x64"]["archives"].pop("skia.lib"))
        self.assert_drift("windows-x64 does not lock skia.lib")

    def test_a_repeated_asset_name_is_drift(self) -> None:
        def repeat(lock):
            lock["platforms"]["linux-arm64"]["asset"] = lock["platforms"]["linux-x64"]["asset"]
        self.with_rows(repeat)
        self.assert_drift("asset skia-build-linux-x64-gpu-release.zip repeats linux-x64")

    def test_a_bad_archive_root_is_drift(self) -> None:
        self.with_rows(lambda lock: lock["platforms"]["linux-x64"].update(archive_root="/etc"))
        self.assert_drift("linux-x64 archive_root is not a build/ relative path")

    def test_a_row_release_of_another_milestone_is_drift(self) -> None:
        self.with_rows(lambda lock: lock["platforms"]["linux-x64"]
                       .update(release="chrome/m999-attested.7"))
        self.assert_drift("linux-x64 release chrome/m999-attested.7 is not of milestone chrome/m161")

    def test_a_mutable_release_on_a_non_macos_row_is_drift(self) -> None:
        self.with_rows(lambda lock: lock["platforms"]["linux-x64"].update(release="chrome/m158"))
        self.assert_drift("linux-x64 release is not chrome/mNNN-attested.N")

    def test_a_malformed_release_on_a_non_macos_row_is_drift(self) -> None:
        self.with_rows(lambda lock: lock["platforms"]["windows-x64"].update(release="latest"))
        self.assert_drift("windows-x64 release is not chrome/mNNN-attested.N")

    def retarget_macos(self, release: str | None, commit: str | None) -> None:
        """Move the macOS row to another release and builder commit, with its records."""
        before = json.loads((self.root / drift.LOCK).read_text(encoding="utf-8"))
        old_tag = drift.effective_release(before)

        def lock_edit(lock):
            row = lock["platforms"][drift.PLATFORM]
            for field, value in (("release", release), ("builder_commit", commit)):
                if value == "NONE":
                    row.pop(field, None)
                elif value is not None:
                    row[field] = value
        self.edit_json(drift.LOCK, lock_edit)
        lock = json.loads((self.root / drift.LOCK).read_text(encoding="utf-8"))
        tag = drift.effective_release(lock)
        builder = drift.effective_builder_commit(lock)

        def third_party(data):
            artifact = data["runtime_toolchain_dependencies"]["renderer"]["artifact"]
            artifact["release_tag"] = tag
            artifact["url"] = artifact["url"].replace(f"/download/{old_tag}/", f"/download/{tag}/")
            artifact["builder_commit"] = builder
            data["runtime_toolchain_dependencies"]["renderer"]["source_identities"][
                "builder"]["commit"] = builder
        self.edit_json(drift.RECORDS[0], third_party)

        def attestation(data):
            data["artifact"]["release_tag"] = tag
            data["source_identities"]["builder"]["commit"] = builder
            text = json.dumps(data).replace(f"/download/{old_tag}/", f"/download/{tag}/")
            data.clear()
            data.update(json.loads(text))
        self.edit_json(drift.RECORDS[1], attestation)

    def test_a_macos_row_on_an_attested_release_with_matching_records_agrees(self) -> None:
        self.retarget_macos("chrome/m161-attested.1", "b" * 40)
        self.assertEqual(drift.check(self.root), [])

    def test_a_macos_row_with_a_mismatched_builder_commit_is_drift(self) -> None:
        self.retarget_macos("chrome/m161-attested.1", "b" * 40)
        self.edit_json(drift.LOCK, lambda lock: lock["platforms"][drift.PLATFORM]
                       .update(builder_commit="c" * 40))
        self.assert_drift("third-party-lock.json: renderer artifact builder_commit is")
        self.assert_drift("renderer-attestation.json: builder source commit differs")

    def test_a_macos_row_with_a_mismatched_release_is_drift(self) -> None:
        self.retarget_macos("chrome/m161-attested.1", "b" * 40)
        self.edit_json(drift.LOCK, lambda lock: lock["platforms"][drift.PLATFORM]
                       .update(release="chrome/m161-attested.3"))
        self.assert_drift("third-party-lock.json: renderer artifact release_tag")
        self.assert_drift("renderer-attestation.json: artifact release_tag")
        self.assert_drift("is not an asset of the locked release")

    def test_a_macos_release_change_without_its_records_is_drift(self) -> None:
        self.edit_json(drift.LOCK, lambda lock: lock["platforms"][drift.PLATFORM]
                       .update(release="chrome/m161-attested.9"))
        self.assert_drift("third-party-lock.json: renderer artifact release_tag")
        self.assert_drift("third-party-lock.json: renderer artifact url")

    def test_a_macos_builder_commit_change_without_its_records_is_drift(self) -> None:
        self.edit_json(drift.LOCK, lambda lock: lock["platforms"][drift.PLATFORM]
                       .update(builder_commit="d" * 40))
        self.assert_drift("third-party-lock.json: renderer artifact builder_commit")

    def test_a_malformed_macos_builder_commit_is_drift(self) -> None:
        self.edit_json(drift.LOCK, lambda lock: lock["platforms"][drift.PLATFORM]
                       .update(builder_commit="zzz"))
        self.assert_drift(f"{drift.PLATFORM} builder_commit is not a 40-character commit")

    def test_a_macos_release_of_another_milestone_or_malformed_is_drift(self) -> None:
        cases = (("chrome/m999-attested.7", "release chrome/m999-attested.7 is not of milestone"),
                 ("latest", "release is not chrome/mNNN[-attested.N]"))
        for release, fragment in cases:
            with self.subTest(release=release):
                self.setUp()
                self.edit_json(drift.LOCK, lambda lock: lock["platforms"][drift.PLATFORM]
                               .update(release=release))
                self.assert_drift(f"{drift.PLATFORM} {fragment}")

    def test_a_macos_row_without_a_release_resolves_to_the_milestone(self) -> None:
        self.retarget_macos("NONE", "NONE")
        self.assertNotIn("release", json.loads(
            (self.root / drift.LOCK).read_text(encoding="utf-8"))["platforms"][drift.PLATFORM])
        self.assertEqual(drift.check(self.root), [])
        self.retarget_macos("chrome/m161", None)
        self.assertEqual(drift.check(self.root), [])


    def test_a_null_macos_release_is_drift(self) -> None:
        self.edit_json(drift.LOCK, lambda lock: lock["platforms"][drift.PLATFORM]
                       .update(release=None))
        self.assert_drift(f"{drift.PLATFORM} release is not chrome/mNNN[-attested.N]")

    def test_a_non_release_configuration_is_drift(self) -> None:
        for key in (drift.PLATFORM, "linux-x64"):
            with self.subTest(key=key):
                self.setUp()
                self.with_rows(lambda lock: lock["platforms"][key].update(configuration="Debug"))
                self.assert_drift(f"{key} configuration is 'Debug', expected 'Release'")

    def test_a_missing_configuration_is_drift(self) -> None:
        self.with_rows(lambda lock: lock["platforms"]["linux-x64"].pop("configuration"))
        self.assert_drift("linux-x64 configuration is None")

    def test_cmake_reading_an_unlocked_windows_archive_is_drift(self) -> None:
        self.with_rows()
        self.edit_text("cmake/VellumSkiaDawn.cmake", 'set(_vellum_svg_name "svg${_vellum_archive_suffix}")',
                       'set(_vellum_svg_name "svg2${_vellum_archive_suffix}")')
        self.assert_drift("reads svg2.lib, which the lock does not lock")

    def test_cmake_reading_a_literal_unlocked_lib_is_drift(self) -> None:
        self.with_rows()
        self.edit_text("cmake/VellumSkiaDawn.cmake", 'set(_vellum_svg_name "libsvg.a")',
                       'set(_vellum_svg_name "svg2.lib")')
        self.assert_drift("reads svg2.lib, which the lock does not lock")

    def test_an_attested_top_level_milestone_is_drift(self) -> None:
        self.edit_json(drift.LOCK, lambda lock: lock.update(milestone="chrome/m158-attested.1"))
        self.assert_drift("milestone is not chrome/mNNN")

    def test_a_row_without_a_builder_commit_is_drift(self) -> None:
        for bad in (None, "z" * 40, "a" * 39):
            with self.subTest(builder_commit=bad):
                self.setUp()
                def change(lock, bad=bad):
                    row = lock["platforms"]["linux-arm64"]
                    row.pop("builder_commit") if bad is None else row.update(builder_commit=bad)
                self.with_rows(change)
                self.assert_drift("linux-arm64 builder_commit is not a 40-character commit")

    def test_a_non_release_asset_name_is_drift(self) -> None:
        for asset in ("evil.zip", "skia-build-linux-x64-gpu-debug.zip", "../skia-build-x-gpu-release.zip"):
            with self.subTest(asset=asset):
                self.setUp()
                self.with_rows(lambda lock: lock["platforms"]["linux-x64"].update(asset=asset))
                self.assert_drift("linux-x64 asset name is not a skia-builder GPU release zip")

    def test_a_non_macos_digest_held_by_another_file_is_drift(self) -> None:
        """The no-other-copies scan covers every row, not just macOS."""
        self.with_rows()
        copy = self.root / "docs" / "hand-copy.md"
        copy.parent.mkdir(parents=True, exist_ok=True)
        lock = json.loads((self.root / drift.LOCK).read_text(encoding="utf-8"))
        digest = lock["platforms"]["windows-x64"]["archives"]["skia.lib"]
        copy.write_text(f"skia.lib {digest}\n", encoding="utf-8")
        self.assert_drift(f"docs/hand-copy.md: holds locked digest {digest}")

    def test_a_macos_digest_held_by_another_file_is_still_drift(self) -> None:
        copy = self.root / "docs" / "hand-copy.md"
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_text(f"{self.platform['sha256']}\n", encoding="utf-8")
        self.assert_drift("docs/hand-copy.md: holds locked digest")

    def test_a_deleted_macos_row_is_drift(self) -> None:
        self.edit_json(drift.LOCK, lambda lock: lock["platforms"].pop(drift.PLATFORM))
        self.assert_drift(f"platform {drift.PLATFORM} is missing")

    def test_an_unchanged_copy_agrees(self) -> None:
        self.assertEqual(drift.check(self.root), [])

    def test_bumping_the_lock_alone_is_drift(self) -> None:
        def bump(lock):
            lock.update(milestone="chrome/m159")
            for key, row in lock["platforms"].items():
                if key != drift.PLATFORM or "release" in row:
                    row["release"] = "chrome/m159-attested.2"
        self.edit_json(drift.LOCK, bump)
        self.assert_drift("third-party-lock.json: renderer artifact release_tag")
        self.assert_drift("renderer-attestation.json: artifact release_tag")
        self.assert_drift("docs/getting-started.md: names chrome/m161")

    def test_one_changed_archive_digest_is_drift(self) -> None:
        self.edit_json(drift.LOCK, lambda lock: lock["platforms"][drift.PLATFORM]["archives"]
                       .update({"libskia.a": "1" * 64}))
        self.assert_drift("renderer archives differ from the lock: libskia.a")

    def test_a_changed_source_commit_is_drift(self) -> None:
        self.edit_json(drift.LOCK, lambda lock: lock["sources"].update(dawn="1" * 40))
        self.assert_drift("third-party-lock.json: dawn source commit")
        self.assert_drift("renderer-attestation.json: dawn source commit")

    def test_a_pin_change_reports_the_exact_stale_workaround_id(self) -> None:
        for source in ("skia", "dawn"):
            with self.subTest(source=source):
                self.setUp()
                new_commit = "1" * 40
                self.edit_json(drift.LOCK, lambda lock: lock["sources"].update({source: new_commit}))
                def update_identity(record: dict, relative: str) -> None:
                    identities = (record["runtime_toolchain_dependencies"]["renderer"]
                                  ["source_identities"] if relative == drift.RECORDS[0]
                                  else record["source_identities"])
                    identities[source] = {"commit": new_commit}
                for relative in drift.RECORDS:
                    self.edit_json(relative, lambda record, relative=relative:
                                   update_identity(record, relative))
                problems = drift.check(self.root)
                stale = [problem for problem in problems if "stale entries after pin change" in problem]
                self.assertEqual(stale, [
                    "gpu-runtime/workarounds.json: stale entries after pin change: "
                    "dawn-software-adapter-selection"
                ], problems)
        # All other identity records are synchronized above. Reverting the stale
        # check would make this exact-head pin-change fixture pass.

    def test_an_orphaned_workaround_entry_fails(self) -> None:
        for relative in ("framework/core/render/src/gpu_surface_dawn.cpp",
                         "gpu-runtime/src/gpu_surface_dawn.cpp"):
            self.edit_text(relative, "workaround(dawn-software-adapter-selection)",
                           "workaround removed")
        self.assert_drift("orphaned entry dawn-software-adapter-selection")

    def test_a_source_workaround_marker_requires_a_ledger_entry(self) -> None:
        self.edit_json(drift.WORKAROUNDS, lambda ledger: ledger.update(entries=[]))
        self.assert_drift("source marker dawn-software-adapter-selection has no ledger entry")

    def test_a_digest_restated_in_cmake_is_drift(self) -> None:
        self.edit_text("cmake/VellumSkiaDawn.cmake",
                       'set(_vellum_expected_archive_sha256 "${_vellum_renderer_SHA256}")',
                       f'set(_vellum_expected_archive_sha256 "{self.platform["sha256"]}")')
        self.assert_drift("VellumSkiaDawn.cmake: restates locked digest")

    def test_cmake_that_stops_reading_the_lock_is_drift(self) -> None:
        self.edit_text("cmake/VellumSkiaDawn.cmake", "gpu_runtime_read_renderer_lock(",
                       "message(")
        self.assert_drift("VellumSkiaDawn.cmake: does not read")

    def test_cmake_reading_an_unlocked_archive_is_drift(self) -> None:
        self.edit_text("cmake/VellumSkiaDawn.cmake", 'set(_vellum_svg_name "libsvg.a")',
                       'set(_vellum_svg_name "libsvg2.a")')
        self.assert_drift("reads libsvg2.a, which the lock does not lock")

    def test_a_milestone_restated_in_the_workflow_is_drift(self) -> None:
        self.edit_text(".github/workflows/gpu-macos.yml", '"$url"',
                       '"https://github.com/danielraffel/skia-builder/releases/download/'
                       'chrome/m158/skia-build-mac-universal-gpu-release.zip"')
        self.assert_drift("gpu-macos.yml: restates milestone chrome/m158")

    def test_an_attestation_record_from_another_release_is_drift(self) -> None:
        self.edit_json(drift.RECORDS[1], lambda record: record["legal_inventory"]["manifest"]
                       .update(url=record["legal_inventory"]["manifest"]["url"]
                               .replace("chrome/m161", "chrome/m157")))
        self.assert_drift("is not an asset of the locked release")

    def test_a_document_with_a_stale_digest_is_drift(self) -> None:
        self.edit_text("DEPENDENCIES.md", self.platform["sha256"], "a" * 64)
        self.assert_drift("DEPENDENCIES.md: quotes skia-build-mac-universal-gpu-release.zip without")
        self.assert_drift("DEPENDENCIES.md: quotes skia-build-mac-universal-gpu-release.zip with stale")

    def test_a_new_hand_copy_anywhere_is_drift(self) -> None:
        (self.root / "cmake/Other.cmake").write_text(
            f'set(_pin "{self.platform["archives"]["libdawn_combined.a"]}")\n', encoding="utf-8")
        self.assert_drift("cmake/Other.cmake: holds locked digest")

    def test_an_uppercase_hand_copy_is_drift(self) -> None:
        digest = self.platform["archives"]["libskia.a"].upper()
        (self.root / "cmake/Other.cmake").write_text(f'set(_pin "{digest}")\n', encoding="utf-8")
        self.assert_drift("cmake/Other.cmake: holds locked digest")
        self.edit_text("cmake/VellumSkiaDawn.cmake",
                       'set(_vellum_expected_archive_sha256 "${_vellum_renderer_SHA256}")',
                       f'set(_vellum_expected_archive_sha256 "{self.platform["sha256"].upper()}")')
        self.assert_drift("VellumSkiaDawn.cmake: restates locked digest")

    def test_recorded_evidence_may_hold_a_digest(self) -> None:
        closure = self.root / "provenance/mirror/closures/x/unit.json"
        closure.parent.mkdir(parents=True)
        closure.write_text(json.dumps({"skia": self.platform["sha256"]}), encoding="utf-8")
        self.assertEqual(drift.check(self.root), [])

    KEY = "linux-x64"

    def write_platform_record(self, *, indexed=True, edit=None, text_edit=None) -> str:
        """Copy the real, verified linux-x64 record and its manifests, and lock its asset."""
        source = ROOT / "provenance/framework/platforms"
        target = self.root / "provenance/framework/platforms"
        shutil.copytree(source / self.KEY, target / self.KEY)
        relative = f"provenance/framework/platforms/{self.KEY}/record.json"
        record = json.loads((source / self.KEY / "record.json").read_text(encoding="utf-8"))
        asset = record["renderer_asset"]
        def lock_asset(lock: dict) -> None:
            row = self.add_row(lock, self.KEY)
            row.update(asset=asset["name"], sha256=asset["sha256"])
        self.edit_json(drift.LOCK, lock_asset)
        self.lock = json.loads((self.root / drift.LOCK).read_text(encoding="utf-8"))
        if edit:
            edit(record)
            (target / self.KEY / "record.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        if text_edit:
            path = target / self.KEY / "record.json"
            path.write_text(text_edit(path.read_text(encoding="utf-8")), encoding="utf-8")
        if indexed:
            (target / "index.json").write_text(json.dumps({
                "schema": "vellum.framework-platform-index.v1",
                "platforms": {self.KEY: relative},
            }), encoding="utf-8")
        return relative

    def copies(self, relative: str) -> list[str]:
        return [problem for problem in drift.check(self.root)
                if problem.startswith(f"{relative}: holds locked digest")]

    def test_an_indexed_verified_closure_may_hold_its_renderer_asset_digest(self) -> None:
        relative = self.write_platform_record()
        self.assertEqual(self.copies(relative), [])

    def lock_real_archives(self) -> None:
        """Lock the copied record with the checked-in closure fixture bytes."""
        fixture = ROOT / "scripts/testdata/renderer_platform/closure-linux-x64-archives.json"
        archives = json.loads(fixture.read_text(encoding="utf-8"))
        self.edit_json(drift.LOCK, lambda lock: lock["platforms"][self.KEY]
                       .update(archives=archives))
        self.lock = json.loads((self.root / drift.LOCK).read_text(encoding="utf-8"))

    def manifest_copies(self) -> list[str]:
        prefix = f"provenance/framework/platforms/{self.KEY}/"
        return [problem for problem in drift.check(self.root)
                if problem.startswith(prefix) and "record.json" not in problem
                and "holds locked digest" in problem]

    def test_a_verified_closure_manifest_may_hold_its_own_row_digests(self) -> None:
        self.write_platform_record()
        self.lock_real_archives()
        manifest = (self.root / f"provenance/framework/platforms/{self.KEY}/canvas.json").read_text(
            encoding="utf-8")
        row = self.lock["platforms"][self.KEY]
        self.assertIn(row["sha256"], manifest, "the manifest links no renderer asset, so the case tests nothing")
        self.assertIn(row["archives"]["libskia.a"], manifest)
        self.assertEqual(self.manifest_copies(), [])

    def test_an_unindexed_closure_manifest_cannot_hold_row_digests(self) -> None:
        self.write_platform_record(indexed=False)
        self.lock_real_archives()
        self.assertTrue(any("canvas.json: holds locked digest" in p for p in self.manifest_copies()))

    def test_a_closure_manifest_cannot_hold_another_rows_digest(self) -> None:
        self.write_platform_record()
        self.lock_real_archives()
        other = self.lock["platforms"][drift.PLATFORM]["sha256"]
        path = self.root / f"provenance/framework/platforms/{self.KEY}/canvas.json"
        path.write_text(path.read_text(encoding="utf-8").replace("}", f', "x": "{other}"}}', 1),
                        encoding="utf-8")
        # The edited manifest no longer matches its record, so nothing in it is exempt.
        problems = self.manifest_copies()
        self.assertTrue(any(other in p for p in problems), problems)

    def rebind(self, unit: str, edit) -> None:
        """Edit one closure manifest and rebind the record to the new bytes, so it still validates."""
        base = self.root / f"provenance/framework/platforms/{self.KEY}"
        path = base / f"{unit}.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        edit(manifest)
        path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        record_path = base / "record.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        for entry in record["units"]:
            if entry["name"] == unit:
                entry["closure_sha256"] = drift.platform_closures.sha256_file(path)
        record["export"]["manifest_sha256"] = drift.platform_closures.manifest_binding_sha256(
            record["export"]["artifact_sha256"],
            [{"name": entry["name"], "closure_sha256": entry["closure_sha256"]} for entry in record["units"]])
        record_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        drift.platform_closures.load_record(self.root, self.KEY)  # the rebound record is valid

    def held(self, unit: str, digest: str) -> bool:
        return any(f"{unit}.json: holds locked digest {digest}" in p for p in self.manifest_copies())

    def test_a_rebound_manifest_cannot_hold_another_rows_digest_in_an_unrelated_field(self) -> None:
        self.write_platform_record()
        self.lock_real_archives()
        other = self.lock["platforms"][drift.PLATFORM]["sha256"]
        self.assertFalse(self.held("canvas", other))
        self.rebind("canvas", lambda manifest: manifest.update(note=other))
        self.assertTrue(self.held("canvas", other), self.manifest_copies())

    def test_a_rebound_manifest_cannot_hold_its_own_asset_digest_outside_a_renderer_input(self) -> None:
        self.write_platform_record()
        self.lock_real_archives()
        own = self.lock["platforms"][self.KEY]["sha256"]
        self.assertFalse(self.held("canvas", own))
        self.rebind("canvas", lambda manifest: manifest.update(note=own))
        self.assertTrue(self.held("canvas", own), self.manifest_copies())

    def test_a_rebound_unit_without_a_renderer_input_cannot_hold_row_digests(self) -> None:
        self.write_platform_record()
        self.lock_real_archives()
        row = self.lock["platforms"][self.KEY]
        digest = row["archives"]["libskia.a"]
        manifest = json.loads((self.root / f"provenance/framework/platforms/{self.KEY}/foundation.json")
                              .read_text(encoding="utf-8"))
        self.assertFalse(any("asset_sha256" in json.dumps(e) for e in manifest.get("external_inputs", [])))
        self.rebind("foundation", lambda manifest: manifest.update(note=digest))
        self.assertTrue(self.held("foundation", digest), self.manifest_copies())

    def test_a_rebound_renderer_input_cannot_name_another_rows_archive(self) -> None:
        self.write_platform_record()
        self.lock_real_archives()
        other = self.lock["platforms"][drift.PLATFORM]["archives"]["libskia.a"]

        def retarget(manifest: dict) -> None:
            for entry in manifest["external_inputs"]:
                if entry.get("asset_sha256") == self.lock["platforms"][self.KEY]["sha256"] and "sha256" in entry:
                    entry["sha256"] = other
                    return
            raise AssertionError("no renderer input to retarget")

        self.rebind("canvas", retarget)
        self.assertTrue(self.held("canvas", other), self.manifest_copies())

    def test_a_manifest_of_a_record_on_another_asset_cannot_hold_row_digests(self) -> None:
        self.write_platform_record()
        self.lock_real_archives()
        self.edit_json(drift.LOCK, lambda lock: lock["platforms"][self.KEY].update(sha256="9" * 64))
        problems = self.manifest_copies()
        archive = self.lock["platforms"][self.KEY]["archives"]["libskia.a"]
        self.assertTrue(any(archive in p for p in problems), problems)

    def test_an_unindexed_closure_cannot_copy_its_renderer_asset_digest(self) -> None:
        relative = self.write_platform_record(indexed=False)
        self.assertEqual(len(self.copies(relative)), 1)

    def test_an_indexed_record_that_is_not_a_complete_closure_cannot_copy_the_digest(self) -> None:
        # The old fixture shape: schema, platform and asset, and nothing else.
        relative = self.write_platform_record(edit=lambda record: [
            record.pop(key) for key in ("configure", "export", "units", "tool")])
        problems = drift.check(self.root)
        self.assertEqual(len(self.copies(relative)), 1, problems)
        self.assertTrue(any("must have exactly" in problem for problem in problems), problems)

    def test_a_closure_whose_configure_identity_disagrees_with_its_key_cannot_copy_the_digest(self) -> None:
        relative = self.write_platform_record(
            edit=lambda record: record["configure"]["identity"].update(system="Windows"))
        problems = drift.check(self.root)
        self.assertEqual(len(self.copies(relative)), 1, problems)
        self.assertTrue(any("is built for Linux x86_64" in problem for problem in problems), problems)

    def test_a_closure_with_the_wrong_schema_or_platform_cannot_copy_the_digest(self) -> None:
        for field, value in (("schema", "unknown"), ("platform", "linux-arm64")):
            with self.subTest(field=field):
                self.setUp()
                relative = self.write_platform_record(edit=lambda record: record.update({field: value}))
                self.assertEqual(len(self.copies(relative)), 1)

    def test_a_closure_must_bind_its_locked_renderer_asset_name_and_digest(self) -> None:
        other = self.lock["platforms"][drift.PLATFORM]
        for name, digest in (("unrelated.zip", None), (None, other["sha256"])):
            with self.subTest(name=name, digest=digest):
                self.setUp()
                def change(record: dict) -> None:
                    record["renderer_asset"] = {"name": name or record["renderer_asset"]["name"],
                                                "sha256": digest or record["renderer_asset"]["sha256"]}
                relative = self.write_platform_record(edit=change)
                self.assertEqual(len(self.copies(relative)), 1)

    def test_an_indexed_closure_cannot_repeat_its_renderer_digest_in_another_field(self) -> None:
        digest = json.loads((ROOT / "provenance/framework/platforms/linux-x64/record.json")
                            .read_text(encoding="utf-8"))["renderer_asset"]["sha256"]
        relative = self.write_platform_record(
            edit=lambda record: record["runner_image"].update(version=digest))
        self.assertEqual(len(self.copies(relative)), 1)

    def test_a_record_repeating_a_key_cannot_hide_a_digest_copy(self) -> None:
        digest = json.loads((ROOT / "provenance/framework/platforms/linux-x64/record.json")
                            .read_text(encoding="utf-8"))["renderer_asset"]["sha256"]
        # The loader keeps the last renderer_asset; the first one holds a copy.
        relative = self.write_platform_record(text_edit=lambda text: text.replace(
            '"renderer_asset": {', f'"renderer_asset": {{"name": "x", "sha256": "{digest}"}},\n'
            '  "renderer_asset": {', 1))
        self.assertEqual(len(self.copies(relative)), 1)

    def mask(self, text: str) -> str:
        from unittest import mock
        row = self.lock["platforms"][drift.PLATFORM]
        asset = {"name": row["asset"], "sha256": row["sha256"]}
        with mock.patch.object(drift.platform_closures, "load_record",
                               return_value=({"renderer_asset": asset}, [])):
            return drift.without_bound_renderer_digest(
                self.root, text, drift.PLATFORM, self.lock, [])

    def test_only_the_top_level_renderer_asset_digest_is_masked(self) -> None:
        # The span is found by parsed path: an escaped digest is masked in place, and a nested
        # object that reuses the member names keeps its digest visible to the scan.
        row = self.lock["platforms"][drift.PLATFORM]
        digest = row["sha256"]
        text = ('{"renderer_asset": {"name": "%s", "sha256": "\\u00%02x%s"}, '
                '"other": {"renderer_asset": {"sha256": "%s"}}}' % (row["asset"], ord(digest[0]), digest[1:], digest))
        masked = self.mask(text)
        self.assertNotEqual(masked, text)
        self.assertEqual(len(masked), len(text))
        self.assertEqual(masked.count(digest), 1)
        self.assertIn('"sha256": "%s"}}}' % digest, masked)

    def test_an_escaped_member_name_is_resolved_before_masking(self) -> None:
        row = self.lock["platforms"][drift.PLATFORM]
        digest = row["sha256"]
        text = '{"renderer\\u005fasset": {"name": "%s", "sha\\u0032\\u0035\\u0036": "%s"}}' % (row["asset"], digest)
        masked = self.mask(text)
        self.assertNotIn(digest, masked)
        self.assertEqual(len(masked), len(text))

    def test_a_digest_that_is_only_nested_is_not_masked(self) -> None:
        row = self.lock["platforms"][drift.PLATFORM]
        digest = row["sha256"]
        for text in ('{"renderer_asset": {"name": "%s"}, "other": {"renderer_asset": {"sha256": "%s"}}}'
                     % (row["asset"], digest),
                     '{"other": {"renderer_asset": {"sha256": "%s"}}, "renderer_asset": {"name": "x"}}' % digest,
                     '{"renderer_asset": {"nested": {"sha256": "%s"}}}' % digest):
            with self.subTest(text):
                self.assertEqual(self.mask(text), text)

    def test_a_duplicate_digest_beside_non_ascii_punctuation_is_still_found(self) -> None:
        # Re-serializing the record escapes the dash to a \\u2014 escape, whose last digit would hide
        # the digest's word boundary; the scan must read the text as written.
        record = json.loads((ROOT / "provenance/framework/platforms/linux-x64/record.json")
                            .read_text(encoding="utf-8"))
        digest, image = record["renderer_asset"]["sha256"], record["runner_image"]["name"]
        relative = self.write_platform_record(
            text_edit=lambda text: text.replace(f'"{image}"', f'"\u2014{digest}"'))
        text = (self.root / relative).read_text(encoding="utf-8")
        self.assertIn("\u2014" + digest, text)
        self.assertEqual(len(self.copies(relative)), 1)

    def test_a_malformed_lock_is_refused(self) -> None:
        self.edit_json(drift.LOCK, lambda lock: lock["platforms"][drift.PLATFORM]
                       .update(sha256="DCA7"))
        self.assert_drift("asset digest is missing or malformed")


if __name__ == "__main__":
    unittest.main()
