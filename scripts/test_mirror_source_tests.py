#!/usr/bin/env python3
"""Tests for the path selector used by the pre-queue mirror source check."""

from __future__ import annotations

import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_mirror_source_tests import CHEAP_MODULES, selected_modules


class MirrorSourceSelectionTests(unittest.TestCase):
    def test_unrelated_change_is_a_noop(self) -> None:
        self.assertEqual(selected_modules(["docs/README.md"]), [])

    def test_framework_change_always_runs_definition_control_and_cheap_checks(self) -> None:
        selected = selected_modules(["framework/core/platform/src/file_drag.cpp"])
        self.assertIn("tools.mirror.test_definition_respellings", selected)
        self.assertTrue(set(CHEAP_MODULES).issubset(selected))

    def test_mirror_package_change_selects_its_expensive_modules(self) -> None:
        selected = selected_modules(["tools/mirror/mirror_package.py"])
        self.assertIn("tools.mirror.test_mirror_package", selected)
        self.assertIn("tools.mirror.test_definition_respellings", selected)

    def test_changed_test_module_runs_even_without_a_path_rule(self) -> None:
        selected = selected_modules(["tools/mirror/test_new_source_guard.py"])
        self.assertIn("tools.mirror.test_new_source_guard", selected)

    def test_platform_cmake_change_does_not_select_unrelated_runtime_scan(self) -> None:
        selected = selected_modules(["tools/mirror/VellumMirrorPlatform.cmake"])
        self.assertIn("tools.mirror.test_platform_cmake", selected)
        self.assertNotIn("tools.mirror.test_runtime_source", selected)


if __name__ == "__main__":
    unittest.main()
