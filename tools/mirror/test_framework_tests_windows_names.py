"""widget_bridge tests must not name a variable near/far or call POSIX getpid unguarded."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent / "framework-tests"
MACRO_VARIABLE = re.compile(r"\b(?:const\s+)?(?:auto|int|float|double|bool)\s+(?:near|far)\b\s*[=;]")
BARE_GETPID = re.compile(r"(?<![\w_])::getpid\(\)")
# `near` as a defined or called identifier (the Windows SDK defines it as a macro).
NEAR_IDENTIFIER = re.compile(r"(?<![\w:.>])near\s*\(")

PID_HELPER_BLOCK = (
    "#ifdef _WIN32\n"
    "#include <process.h>\n"
    "#else\n"
    "#include <unistd.h>\n"
    "#endif\n"
)
PID_CALL_BLOCK = (
    "#ifdef _WIN32\n"
    "    return _getpid();\n"
    "#else\n"
    "    return static_cast<int>(::getpid());\n"
    "#endif\n"
)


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

    def test_pid_headers_and_calls_sit_in_their_own_preprocessor_branches(self) -> None:
        text = (TESTS / "widget_bridge_test.cpp").read_text(encoding="utf-8")
        self.assertEqual(text.count(PID_HELPER_BLOCK), 1)
        self.assertEqual(text.count(PID_CALL_BLOCK), 1)
        self.assertEqual(text.count("<unistd.h>"), 1)
        self.assertEqual(text.count("<process.h>"), 1)

    def test_widget_bridge_tests_define_and_call_no_identifier_named_near(self) -> None:
        for name in ("widget_bridge_param_model_test.cpp", "widget_bridge_test.cpp"):
            with self.subTest(name):
                self.assertEqual(NEAR_IDENTIFIER.findall((TESTS / name).read_text(encoding="utf-8")), [])

    def test_control_flags_a_near_helper_and_call(self) -> None:
        self.assertTrue(NEAR_IDENTIFIER.search("bool near(double a, double b) { return a == b; }"))
        self.assertTrue(NEAR_IDENTIFIER.search("CHECK(near(x, 0.5));"))
        self.assertFalse(NEAR_IDENTIFIER.search("CHECK(approx_equal(x, 0.5)); // nearly"))


if __name__ == "__main__":
    unittest.main()
