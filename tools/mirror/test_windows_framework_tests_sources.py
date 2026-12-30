"""Sources the Windows framework tests compile and link must not rely on GNU inline assembly or dllimport-less data."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
HOVER = REPO / "tools" / "framework-tests" / "stationary_hover_test.cpp"
HEADER = REPO / "framework" / "core" / "view" / "include" / "vellum" / "view" / "ui_components.hpp"
SOURCE = REPO / "framework" / "core" / "view" / "src" / "ui_components.cpp"
BRIDGE = REPO / "tools" / "framework-tests" / "widget_bridge_test.cpp"
VIEW_HEADER = HEADER.with_name("view.hpp")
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


def inline_reads_of_static_data(text: str) -> list[str]:
    """Code lines of a header that use a non-inline static data member the header itself declares."""
    members = re.findall(r"(?m)^\s*static (?!inline\b|constexpr\b|const\b)[\w:<>*& ]+?[ *&](\w+_)(?:\{[^}]*\})?;", text)
    return [line for member in members for line in inline_bodies_naming(text, member) if re.search(rf"\b{member}\b", line)]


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

    def test_no_inline_body_in_the_view_header_uses_its_static_data(self) -> None:
        # View::set_opacity() counted its change in the header, so no program could call it with the Windows SDK.
        text = VIEW_HEADER.read_text(encoding="utf-8")
        self.assertIn("static std::atomic<std::uint64_t> unmarked_paint_mutation_count_;", text)
        self.assertEqual(inline_reads_of_static_data(text), [])

    def test_the_static_data_check_flags_an_inline_use(self) -> None:
        # Control: the counter as it was.
        text = ("    static void note() noexcept {\n        count_.fetch_add(1);\n    }\n"
                "    static std::atomic<std::uint64_t> count_;\n    static View* focused_;\n    int account_ = 0;\n")
        self.assertEqual(inline_reads_of_static_data(text), ["count_.fetch_add(1);"])

    def test_the_widget_bridge_test_reads_no_dll_static_mirror(self) -> None:
        text = BRIDGE.read_text(encoding="utf-8")
        for member in STATIC_MIRRORS:
            self.assertNotRegex(text, re.escape(member) + r"(?!\w)")
        self.assertIn("View::global_input_focus()", text)


if __name__ == "__main__":
    unittest.main()
