"""The Windows mirror image export list: what is exported, and what refuses."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("windows_exports", HERE / "windows_exports.py")
we = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(we)

LISTING = """\
COFF SYMBOL TABLE
000 01047EE0 ABS    notype       Static       | @comp.id
004 00000000 SECT3  notype ()    External     | ?run@Child@platform@vellum@@QEAAXXZ (public: void __cdecl vellum::platform::Child::run(void))
005 00000000 SECT4  notype       External     | ?counter@detail@vellum@@3HA (int vellum::detail::counter)
006 00000000 UNDEF  notype ()    External     | ?other@@YAXXZ (void __cdecl other(void))
007 00000000 SECT5  notype ()    External     | __imp_Sleep
008 00000000 SECT6  notype       External     | ??_C@_05ABC@hello@ (`string')
009 00000000 SECT7  notype ()    Static       | ?hidden@@YAXXZ (void __cdecl hidden(void))
00A 00000000 SECT8  notype ()    External     | main
00B 00000000 SECT9  notype ()    External     | ??0NetworkServiceDiscovery@events@vellum@@QEAA@XZ (public: __cdecl vellum::events::NetworkServiceDiscovery::NetworkServiceDiscovery(void))
"""


class WindowsExportsTest(unittest.TestCase):
    def test_defined_external_symbols_are_split_into_functions_and_data(self) -> None:
        functions, data = we.parse_symbols(LISTING)
        self.assertEqual(functions, {"?run@Child@platform@vellum@@QEAAXXZ",
                                     "??0NetworkServiceDiscovery@events@vellum@@QEAA@XZ"})
        self.assertEqual(data, {"?counter@detail@vellum@@3HA"})

    def test_undefined_static_and_compiler_internal_names_are_left_out(self) -> None:
        functions, data = we.parse_symbols(LISTING)
        for name in ("?other@@YAXXZ", "?hidden@@YAXXZ", "__imp_Sleep", "main", "??_C@_05ABC@hello@"):
            self.assertNotIn(name, functions | data)

    def test_the_def_lists_functions_by_name_and_data_with_the_data_keyword(self) -> None:
        functions, data = we.parse_symbols(LISTING)
        text = we.render_def("vellum-mirror-events", functions, data)
        self.assertTrue(text.startswith("LIBRARY vellum-mirror-events\nEXPORTS\n"))
        self.assertIn("    ?counter@detail@vellum@@3HA DATA\n", text)
        self.assertIn("    ?run@Child@platform@vellum@@QEAAXXZ\n", text)
        self.assertEqual(text, we.render_def("vellum-mirror-events", functions, data))

    def test_a_unit_over_the_export_limit_is_refused_not_truncated(self) -> None:
        names = {f"?f{index}@@YAXXZ" for index in range(we.EXPORT_LIMIT + 1)}
        with self.assertRaises(ValueError):
            we.render_def("big", names, set())
        we.render_def("fits", set(list(names)[:we.EXPORT_LIMIT]), set())

    def test_a_unit_image_holds_one_slot_for_its_anchor_and_the_provider_does_not(self) -> None:
        names = {f"?f{index}@@YAXXZ" for index in range(we.EXPORT_LIMIT)}
        we.render_def("provider", names, set())  # no separate export: all 65535 fit
        with self.assertRaises(ValueError):
            we.render_def("unit-image", names, set(), reserved=1)
        we.render_def("unit-image", set(list(names)[:we.EXPORT_LIMIT - 1]), set(), reserved=1)

    def test_a_name_in_both_sets_counts_once(self) -> None:
        names = {f"?f{index}@@YAXXZ" for index in range(we.EXPORT_LIMIT)}
        we.render_def("dup", names, set(list(names)[:5]))

    def test_a_c_api_archive_keeps_only_its_public_prefix(self) -> None:
        dump = (
            "007 00000000 SECT3  notype ()    External     | wgpuCreateInstance\n"
            "008 00000010 SECT3  notype ()    External     | ?internal@dawn@@YAXXZ\n"
            "009 00000020 SECT4  notype       External     | wgpuTable\n")
        self.assertEqual(we.parse_symbols(dump, "wgpu"), ({"wgpuCreateInstance"}, {"wgpuTable"}))
        # Control: without the prefix the internal C++ symbol is exported too.
        self.assertIn("?internal@dawn@@YAXXZ", we.parse_symbols(dump)[0])

    def test_a_c_api_archive_without_a_prefix_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            we.main(["--dumpbin", "x", "--library", "l", "--output", "/dev/null", "--c-api-archive", "a.lib"])

    def test_an_empty_listing_exports_nothing(self) -> None:
        # Control: this is what WINDOWS_EXPORT_ALL_SYMBOLS gave an image with no objects of its own.
        self.assertEqual(we.parse_symbols("COFF SYMBOL TABLE\n"), (set(), set()))


if __name__ == "__main__":
    unittest.main()
