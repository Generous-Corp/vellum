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
        self.assertEqual(scopes[self.SOURCE], {"windows-arm64", "windows-x64"})

    def test_windows_skia_target_compiles_the_compatibility_translation_unit(self):
        root = Path(__file__).resolve().parents[2]
        cmake = (root / "framework/core/canvas/CMakeLists.txt").read_text(encoding="utf-8")
        skia_block = cmake.split("if(PULP_HAS_SKIA)", 1)[1].split("endif()", 1)[0]
        self.assertIn("src/skia_chromium_raw_ptr_compat.cpp", skia_block)


if __name__ == "__main__":
    unittest.main()
