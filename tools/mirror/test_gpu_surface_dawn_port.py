"""Require the complete source port and its ledger coverage."""

from pathlib import Path
import unittest

import mirror_package as mirror


class LandedPortTest(unittest.TestCase):
    def test_sources_and_ledger_rows_are_present(self):
        root = Path(__file__).resolve().parents[2]
        expected, added, _, scopes = mirror.framework_file_set_scoped(root)
        sources = (
            "framework/core/render/src/gpu_surface_dawn.cpp",
        )
        for source in sources:
            with self.subTest(source=source):
                self.assertTrue((root / source).is_file(), source)
                self.assertIn(source, expected)
                self.assertIn(source, added)
                if source.endswith(".cpp"):
                    self.assertIn("linux-x64", scopes[source])
                    self.assertIn("windows-x64", scopes[source])

    def test_windows_surface_port_has_native_handle_declarations(self):
        root = Path(__file__).resolve().parents[2]
        text = (root / "framework/core/render/src/gpu_surface_dawn.cpp").read_text(
            encoding="utf-8"
        )
        self.assertIn("#if defined(_WIN32)", text)
        self.assertIn("#include <windows.h>", text)
        self.assertIn("GetModuleHandle(nullptr)", text)


if __name__ == "__main__":
    unittest.main()
