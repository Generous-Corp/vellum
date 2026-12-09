#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest


PATH = Path(__file__).with_name("readme_lint.py")
SPEC = importlib.util.spec_from_file_location("readme_lint", PATH)
assert SPEC and SPEC.loader
readme_lint = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(readme_lint)


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.readme = readme_lint.README.read_text(encoding="utf-8")

    def test_pulp_claims_stay_within_the_documented_integration_boundary(self) -> None:
        self.assertIn("integration boundary.", self.readme)
        self.assertIn("PluginViewHost", self.readme)
        for claim in ("default UI", "PULP_UI", "stages that SDK", "configure finds or fetches",
                      "format adapters", "Pulp builds without Vellum", "/pulp/blob/main/"):
            with self.subTest(claim=claim):
                self.assertNotIn(claim, self.readme)

    def test_published_sdk_feature_list_omits_local_fig_import(self) -> None:
        features = self.readme.split("## What it does", 1)[1].split("## Getting started", 1)[0]
        self.assertIn("exports and DesignIR JSON", features)
        self.assertNotIn(".fig", features)

    def test_published_sdk_feature_list_scopes_the_native_app_engine(self) -> None:
        features = readme_lint.section(self.readme, "What it does")
        scripted_ui = next(item for item in features.split("\n- ") if "`@vellum/ui`" in item)
        self.assertIn("macOS app host", scripted_ui)
        self.assertIn("`Vellum::Authoring`", scripted_ui)
        self.assertIn("JavaScriptCore", scripted_ui)
        self.assertNotIn("QuickJS", features)
        self.assertNotIn("V8", features)

    def test_repository_readme(self) -> None:
        readme_lint.validate(self.readme)

    def test_title_negative_control(self) -> None:
        self.assertTrue(self.readme.startswith("# Vellum\n\n"))
        changed = self.readme.replace("# Vellum\n", "# Vellum SDK\n", 1)
        with self.assertRaisesRegex(readme_lint.Error, "title"):
            readme_lint.validate(changed)

    def test_section_order_negative_control(self) -> None:
        changed = self.readme.replace(
            "## Status\n",
            "## __swap__\n",
            1,
        ).replace(
            "## Getting started\n",
            "## Status\n",
            1,
        ).replace(
            "## __swap__\n",
            "## Getting started\n",
            1,
        )
        self.assertNotEqual(changed, self.readme)
        with self.assertRaisesRegex(readme_lint.Error, "section order"):
            readme_lint.validate(changed)

    def test_boundary_negative_control(self) -> None:
        self.assertEqual(self.readme.count("audio DesignIR extensions"), 1)
        changed = self.readme.replace("audio DesignIR extensions", "format extensions", 1)
        with self.assertRaisesRegex(readme_lint.Error, "boundary"):
            readme_lint.validate(changed)

    def test_forbidden_claim_negative_control(self) -> None:
        self.assertIn("Vellum is a C++ UI", self.readme)
        changed = self.readme.replace(
            "Vellum is a C++ UI",
            "Vellum imports arbitrary web apps. Vellum is a C++ UI",
            1,
        )
        with self.assertRaisesRegex(readme_lint.Error, "forbidden claim"):
            readme_lint.validate(changed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
