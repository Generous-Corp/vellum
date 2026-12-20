"""Require the complete source port and its ledger coverage."""

from pathlib import Path
import unittest

import mirror_package as mirror


class LandedPortTest(unittest.TestCase):
    def test_sources_and_ledger_rows_are_present(self):
        root = Path(__file__).resolve().parents[2]
        expected, added, _, scopes = mirror.framework_file_set_scoped(root)
        sources = (
            "framework/core/render/include/vellum/render/gpu_proc_installer.hpp",
            "framework/core/render/src/gpu_proc_installer.cpp",
            "framework/core/render/src/gpu_proc_installer_native.cpp",
        )
        for source in sources:
            with self.subTest(source=source):
                self.assertTrue((root / source).is_file(), source)
                self.assertIn(source, expected)
                self.assertIn(source, added)
                if source.endswith(".cpp"):
                    self.assertIn("linux-x64", scopes[source])
                    self.assertIn("windows-x64", scopes[source])


if __name__ == "__main__":
    unittest.main()
