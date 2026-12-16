"""widget_bridge tests must not name a variable near/far or call POSIX getpid unguarded."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent / "framework-tests"
MACRO_VARIABLE = re.compile(r"\b(?:const\s+)?(?:auto|int|float|double|bool)\s+(?:near|far)\b\s*[=;]")
BARE_GETPID = re.compile(r"(?<![\w_])::getpid\(\)")


def macro_named_variables(text: str) -> list[str]:
    return MACRO_VARIABLE.findall(text)


class WindowsNamesTest(unittest.TestCase):
    def test_widget_bridge_tests_do_not_name_a_variable_near_or_far(self) -> None:
        for name in ("widget_bridge_param_model_test.cpp", "widget_bridge_test.cpp"):
            with self.subTest(name):
                self.assertEqual(macro_named_variables((TESTS / name).read_text(encoding="utf-8")), [])

    def test_control_flags_a_variable_named_far(self) -> None:
        self.assertTrue(macro_named_variables('const auto far = model.resolve("far");'))

    def test_widget_bridge_test_gets_its_process_id_portably(self) -> None:
        text = (TESTS / "widget_bridge_test.cpp").read_text(encoding="utf-8")
        self.assertIn("_getpid()", text)
        self.assertIn("#ifdef _WIN32", text)
        self.assertEqual(text.count("::getpid()"), 1)  # only inside the helper


if __name__ == "__main__":
    unittest.main()
