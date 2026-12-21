"""Require the complete source port and its ledger coverage."""

from pathlib import Path
import unittest

import mirror_package as mirror


class LandedPortTest(unittest.TestCase):
    SOURCE = "framework/core/canvas/src/skia_chromium_raw_ptr_compat.cpp"

    def test_sources_and_ledger_rows_are_present(self):
        root = Path(__file__).resolve().parents[2]
        expected, added, _, scopes = mirror.framework_file_set_scoped(root)
        self.assertTrue((root / self.SOURCE).is_file(), self.SOURCE)
        self.assertIn(self.SOURCE, expected)
        self.assertIn(self.SOURCE, added)
        self.assertEqual(scopes[self.SOURCE], {
            "android-arm64-v8a", "android-x86_64", "linux-arm64", "linux-x64",
            "windows-arm64", "windows-x64",
        })

    def test_windows_skia_target_compiles_the_compatibility_translation_unit(self):
        root = Path(__file__).resolve().parents[2]
        cmake = (root / "framework/core/canvas/CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn("src/skia_chromium_raw_ptr_compat.cpp", cmake)
        self.assertIn("_chromium_raw_ptr_compat_sources", cmake)
        self.assertIn("WIN32 OR ANDROID OR CMAKE_SYSTEM_NAME STREQUAL \"Linux\"", cmake)

    def test_windows_link_probe_uses_the_native_canvas_target(self):
        root = Path(__file__).resolve().parents[2]
        cmake = (root / "framework/core/canvas/CMakeLists.txt").read_text(encoding="utf-8")
        probe = cmake.split("add_executable(vellum-chromium-raw-ptr-link-test", 1)[1]
        probe = probe.split("add_test(NAME vellum.chromium-raw-ptr-link", 1)[0]
        self.assertRegex(probe, r"PRIVATE\s+\w+::canvas")
        self.assertNotIn("_canvas_target", probe)
        self.assertIn('"${PROJECT_SOURCE_DIR}/tools/mirror/chromium_raw_ptr_link_test.cpp"', probe)
        self.assertNotIn('"${CMAKE_SOURCE_DIR}/tools/mirror/chromium_raw_ptr_link_test.cpp"', probe)


if __name__ == "__main__":
    unittest.main()
