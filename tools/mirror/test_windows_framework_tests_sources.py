"""Sources the Windows framework tests compile and link must not rely on GNU inline assembly or dllimport-less data."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
HOVER = REPO / "tools" / "framework-tests" / "stationary_hover_test.cpp"
HEADER = REPO / "framework" / "core" / "view" / "include" / "vellum" / "view" / "ui_components.hpp"
VIEW_HEADER = HEADER.with_name("view.hpp")
SOURCE = REPO / "framework" / "core" / "view" / "src" / "ui_components.cpp"
BRIDGE = REPO / "tools" / "framework-tests" / "widget_bridge_test.cpp"
STATIC_MIRRORS = ("View::focused_input_", "View::active_overlay_", "ComboBox::active_popup_")


def unguarded_inline_asm(text: str) -> list[str]:
    """`asm volatile` lines outside an `#else` branch of an `_MSC_VER` test."""
    found, in_msvc, in_else = [], False, False
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"#\s*if\s+defined\(_MSC_VER\)", stripped):
            in_msvc, in_else = True, False
        elif in_msvc and re.match(r"#\s*else\b", stripped):
            in_else = True
        elif in_msvc and re.match(r"#\s*endif\b", stripped):
            in_msvc = in_else = False
        elif stripped.startswith("asm volatile") and not in_else:
            found.append(stripped)
    return found


def inline_bodies_naming(text: str, member: str) -> list[str]:
    """Lines inside a `{ ... }` body in a header that name the static data member."""
    return [line.strip() for line in text.splitlines()
            if member in line and not line.strip().startswith(("//", "///", "static ", "*"))]


def static_atomics(text: str) -> list[str]:
    """Names of the static atomic data members a header declares."""
    return re.findall(r"^\s*static std::atomic<[^;]*>\s+(\w+);", text, re.MULTILINE)


class WindowsFrameworkTestSourcesTest(unittest.TestCase):
    def test_the_hover_test_has_no_inline_assembly_msvc_would_see(self) -> None:
        self.assertEqual(unguarded_inline_asm(HOVER.read_text(encoding="utf-8")), [])

    def test_the_inline_asm_check_flags_an_unguarded_line(self) -> None:
        # Control.
        self.assertEqual(unguarded_inline_asm('asm volatile("" : : "r"(p));\n'), ['asm volatile("" : : "r"(p));'])

    def test_no_view_header_body_reads_the_combobox_static_mirror(self) -> None:
        # Data a consumer's inline code reads needs dllimport; the destructor is out of line instead.
        self.assertEqual(inline_bodies_naming(HEADER.read_text(encoding="utf-8"), "active_popup_ "), [])
        self.assertIn("ComboBox::~ComboBox()", SOURCE.read_text(encoding="utf-8"))

    def test_the_header_check_flags_an_inline_read(self) -> None:
        # Control: the inline destructor this replaced.
        self.assertEqual(len(inline_bodies_naming("        if (active_popup_ == this) active_popup_ = nullptr;\n",
                                                  "active_popup_ ")), 1)

    def test_the_widget_bridge_test_reads_no_dll_static_mirror(self) -> None:
        text = BRIDGE.read_text(encoding="utf-8")
        for member in STATIC_MIRRORS:
            self.assertNotRegex(text, re.escape(member) + r"(?!\w)")
        self.assertIn("View::global_input_focus()", text)

    def test_no_view_header_body_touches_a_view_counter(self) -> None:
        # An application's own View code runs these bodies, so on Windows it would not link.
        text = VIEW_HEADER.read_text(encoding="utf-8")
        counters = static_atomics(text)
        self.assertIn("unmarked_paint_mutation_count_", counters)
        for counter in counters:
            self.assertEqual(inline_bodies_naming(text, f"{counter}."), [])

    def test_the_counter_check_flags_an_inline_body(self) -> None:
        # Control: the body that did not link.
        text = ("    static std::atomic<std::uint64_t> count_;\n"
                "        count_.fetch_add(1, std::memory_order_relaxed);\n")
        self.assertEqual(static_atomics(text), ["count_"])
        self.assertEqual(len(inline_bodies_naming(text, "count_.")), 1)


if __name__ == "__main__":
    unittest.main()
