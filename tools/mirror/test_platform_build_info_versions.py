"""Every Pulp commit a platform record is exported at needs a build-info version, or Configure refuses it."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("mirror_package", HERE / "mirror_package.py")
mirror_package = importlib.util.module_from_spec(spec)
sys.modules.setdefault("mirror_package", mirror_package)
spec.loader.exec_module(mirror_package)

WINDOWS_EXPORT_SHA = "f3f5ad76870cfc2fa7e03181c969f9e3395d68b6"  # Pulp closure run 49550815072
ANDROID_EXPORT_SHA = "5f4faf4d03d91e7c6f99989c49330a5f411eb877"
ANDROID_X86_EXPORT_SHA = "b6e63c404d49778cae843cee5ad4ab2adc3091a4"
MACOS_EXPORT_SHA = "ca7a55caccbf5db38cf9c1c041a2ae12a09cf929"


class PlatformBuildInfoVersionsTest(unittest.TestCase):
    def test_macos_arm64_build_info_uses_the_m161_export_commit_and_sdk_version(self) -> None:
        record, units = mirror_package.platform_closures.load_record(HERE.parent.parent, "macos-arm64")
        self.assertEqual(len(units), 9)
        self.assertEqual(record["pulp_sha"], MACOS_EXPORT_SHA)
        receipt = mirror_package.platform_build_receipt({"build_info_version": "0.0.0"}, record)
        self.assertEqual(receipt, {"pulp_sha": MACOS_EXPORT_SHA, "build_info_version": "1.303.0"})

    def test_the_windows_x64_export_commit_has_its_sdk_version(self) -> None:
        self.assertEqual(mirror_package.PLATFORM_BUILD_INFO_VERSIONS.get(WINDOWS_EXPORT_SHA), "1.294.6")

    def test_android_build_info_uses_the_export_commit_and_sdk_version(self) -> None:
        record, units = mirror_package.platform_closures.load_record(HERE.parent.parent, "android-arm64-v8a")
        self.assertEqual(len(units), 9)
        self.assertEqual(record["pulp_sha"], ANDROID_EXPORT_SHA)
        receipt = mirror_package.platform_build_receipt({"build_info_version": "0.0.0"}, record)
        self.assertEqual(receipt, {"pulp_sha": ANDROID_EXPORT_SHA, "build_info_version": "1.299.0"})

    def test_android_x86_64_build_info_uses_the_export_commit_and_sdk_version(self) -> None:
        record, units = mirror_package.platform_closures.load_record(HERE.parent.parent, "android-x86_64")
        self.assertEqual(len(units), 9)
        self.assertEqual(record["pulp_sha"], ANDROID_X86_EXPORT_SHA)
        receipt = mirror_package.platform_build_receipt({"build_info_version": "0.0.0"}, record)
        self.assertEqual(receipt, {"pulp_sha": ANDROID_X86_EXPORT_SHA, "build_info_version": "1.300.0"})

    def test_an_unlisted_commit_has_no_version(self) -> None:
        # Control: a commit with no row yields None, which Configure reports as a missing version.
        self.assertIsNone(mirror_package.PLATFORM_BUILD_INFO_VERSIONS.get("0" * 40))

    def test_ios_records_reproduce_the_exported_build_info(self) -> None:
        repo = HERE.parent.parent
        _, receipt = mirror_package.newest_receipt(repo)
        for platform in ("ios-device-arm64", "ios-simulator-arm64"):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as generated:
                record, units = mirror_package.platform_closures.load_record(repo, platform)
                build_receipt = mirror_package.platform_build_receipt(receipt, record)
                headers = [
                    (name, {**closure, "generated_inputs": [
                        row for row in closure.get("generated_inputs", []) if "build_info.hpp" in row["path"]
                    ]})
                    for name, closure in units
                ]
                self.assertTrue(any(closure["generated_inputs"] for _, closure in headers))
                mirror_package.prepare_generated(repo, build_receipt, headers, Path(generated))

    def test_every_version_is_a_dotted_triple_for_a_full_commit(self) -> None:
        for sha, version in mirror_package.PLATFORM_BUILD_INFO_VERSIONS.items():
            self.assertRegex(sha, r"^[0-9a-f]{40}$")
            self.assertRegex(version, r"^\d+\.\d+\.\d+$")

    def test_android_export_version_overrides_the_default_in_build_receipts(self) -> None:
        export_sha = "5f4faf4d03d91e7c6f99989c49330a5f411eb877"
        receipt = mirror_package.platform_build_receipt(
            {"build_info_version": "0.0.0"}, {"pulp_sha": export_sha}
        )
        self.assertEqual(receipt, {"pulp_sha": export_sha, "build_info_version": "1.299.0"})


if __name__ == "__main__":
    unittest.main()
