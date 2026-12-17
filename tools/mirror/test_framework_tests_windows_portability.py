"""Framework tests must not define names that windows.h turns into macros, or build POSIX-only tests on Windows."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent / "framework-tests"
WINDOWS_MACRO_NAMES = ("near", "far")
DEFINITION = re.compile(r"^\s*(?:static\s+|inline\s+)?(?:bool|int|float|double|void)\s+(" + "|".join(WINDOWS_MACRO_NAMES) + r")\s*\(", re.M)


def macro_named_definitions(text: str) -> list[str]:
    return DEFINITION.findall(text)


def ir_assets_registration_is_guarded(cmake: str) -> bool:
    start = cmake.index("vellum_add_framework_test(design-ir-assets")
    before = cmake.rfind("if(NOT WIN32)", 0, start)
    after_else = cmake.find("else()", start)
    return before != -1 and after_else != -1 and "design_ir_assets_test.cpp" in cmake[after_else:after_else + 400]


class FrameworkTestsWindowsPortabilityTest(unittest.TestCase):
    def test_no_framework_test_defines_a_function_named_like_a_windows_macro(self) -> None:
        offenders = {path.name: macro_named_definitions(path.read_text(encoding="utf-8"))
                     for path in sorted(TESTS.glob("*_test.cpp"))}
        self.assertEqual({k: v for k, v in offenders.items() if v}, {})

    def test_the_check_flags_a_near_function(self) -> None:
        # Control: windows.h has `#define near`, so this does not compile there.
        self.assertEqual(macro_named_definitions("bool near(double a, double b) { return a == b; }"), ["near"])
        self.assertEqual(macro_named_definitions("bool approx_equal(double a, double b) { return a == b; }"), [])

    def test_the_posix_only_design_ir_assets_test_is_not_built_on_windows(self) -> None:
        self.assertTrue(ir_assets_registration_is_guarded((TESTS / "CMakeLists.txt").read_text(encoding="utf-8")))

    def test_the_guard_check_refuses_an_unguarded_registration(self) -> None:
        # Control.
        self.assertFalse(ir_assets_registration_is_guarded("vellum_add_framework_test(design-ir-assets\n SOURCES design_ir_assets_test.cpp)\n"))


if __name__ == "__main__":
    unittest.main()
