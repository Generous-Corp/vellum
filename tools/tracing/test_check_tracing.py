#!/usr/bin/env python3
"""Negative controls for check_tracing.py's symbol inspection."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_tracing as ct  # noqa: E402


def fake_nm(stdout: str = "", returncode: int = 0):
    return mock.patch.object(
        ct.subprocess, "run",
        return_value=subprocess.CompletedProcess([], returncode, stdout, "boom" if returncode else ""))


class SymbolInspection(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.lib = Path(self.dir.name) / "libx.dylib"
        self.lib.write_bytes(b"")

    def test_local_definition_is_seen(self):
        # A hidden (local, lowercase t) runtime must count: nm -gU would drop it.
        with fake_nm("0000000000001000 t __ZN8perfetto10TracingMuxerE"):
            self.assertEqual(ct.defined_symbols(self.lib), ["__ZN8perfetto10TracingMuxerE"])

    def test_perfetto_namespace_is_recognised_and_skia_flag_is_not(self):
        self.assertTrue(ct.is_perfetto_symbol("__ZN8perfetto10TracingMuxerE"))
        self.assertFalse(ct.is_perfetto_symbol(
            "__ZN28SkAndroidFrameworkTraceUtils23gUsePerfettoTrackEventsE"))

    def test_undefined_entries_are_not_definitions(self):
        with fake_nm("                 U _vellum_native_trace_enabled"):
            self.assertEqual(ct.defined_symbols(self.lib), [])

    def test_failed_nm_is_an_error(self):
        with fake_nm("", returncode=1), self.assertRaises(ct.InspectionError):
            ct.defined_symbols(self.lib)

    def test_missing_object_is_an_error(self):
        with self.assertRaises(ct.InspectionError):
            ct.defined_symbols(Path(self.dir.name) / "absent.dylib")
        with self.assertRaises(ct.InspectionError):
            ct.undefined_symbols(Path(self.dir.name) / "absent.o")

    def test_adapter_missing_object_and_failed_nm_report_errors(self):
        ninja = ("\nbuild obj/frame_trace_adapter.cpp.o: CXX_COMPILER__x_ "
                 "/src/frame_trace_adapter.cpp\n  INCLUDES = -I/a\n\n")
        self.assertTrue(ct.adapter_errors(ninja, Path(self.dir.name)))
        obj = Path(self.dir.name) / "obj"
        obj.mkdir()
        (obj / "frame_trace_adapter.cpp.o").write_bytes(b"")
        with fake_nm("", returncode=1):
            errors = ct.adapter_errors(ninja, Path(self.dir.name))
        self.assertTrue(any("failed" in e for e in errors), errors)


PIN = {"version": "v57.2", "sha256": "c" * 64}


class PackageConfig(unittest.TestCase):
    def config(self, tracing, version="", digest=""):
        return (f"set(Vellum_TRACING {tracing})\n"
                f'set(Vellum_PERFETTO_VERSION "{version}")\n'
                f'set(Vellum_PERFETTO_SHA256 "{digest}")\n')

    def test_on_and_off_builds_record_their_state(self):
        self.assertEqual(ct.package_config_errors(self.config("ON", "v57.2", "c" * 64), "on", PIN), [])
        self.assertEqual(ct.package_config_errors(self.config("OFF"), "off", None), [])

    def test_a_mismatched_state_or_pin_fails(self):
        cases = [(self.config("OFF"), "on", PIN),
                 (self.config("ON", "v57.1", "c" * 64), "on", PIN),
                 (self.config("ON", "v57.2", "d" * 64), "on", PIN),
                 (self.config("ON", "v57.2", "c" * 64), "off", None),
                 (self.config("OFF", "v57.2", "c" * 64), "off", None)]
        for text, expect, pin in cases:
            with self.subTest(text=text, expect=expect):
                self.assertTrue(ct.package_config_errors(text, expect, pin))

    def test_the_lines_configure_writes_parse_without_their_quotes(self):
        # Verbatim from a generated VellumConfig.cmake: a quoted value is read
        # without its closing quote, and an empty quoted value as empty.
        generated_on = (
            "# compiles against the same release. OFF, with empty pins, otherwise.\n"
            "set(Vellum_TRACING ON)\n"
            'set(Vellum_PERFETTO_VERSION "v57.2")\n'
            'set(Vellum_PERFETTO_SHA256 "' + "c" * 64 + '")\n'
            "\ncheck_required_components(Vellum)\n")
        generated_off = ("set(Vellum_TRACING OFF)\n"
                         'set(Vellum_PERFETTO_VERSION "")\n'
                         'set(Vellum_PERFETTO_SHA256 "")\n')
        self.assertEqual(ct.package_config_errors(generated_on, "on", PIN), [])
        self.assertEqual(ct.package_config_errors(generated_off, "off", None), [])
        # Control: a value that really carries a stray quote is a mismatch.
        stray = generated_on.replace('"v57.2"', '"v57.2\\""')
        self.assertTrue(ct.package_config_errors(stray, "on", PIN))

    def test_empty_quoted_value_is_preserved(self):
        text = 'set(Vellum_PERFETTO_VERSION "")\n'
        self.assertEqual(ct.package_config_value(text, "Vellum_PERFETTO_VERSION"), "")

    def test_quoted_empty_and_unquoted_values_parse_exactly(self):
        quoted = ('set(Vellum_TRACING ON)\n'
                  'set(Vellum_PERFETTO_VERSION "v57.2")\n'
                  'set(Vellum_PERFETTO_SHA256 "' + "c" * 64 + '")\n')
        self.assertEqual(ct.package_config_errors(quoted, "on", PIN), [])
        empty = 'set(Vellum_TRACING OFF)\nset(Vellum_PERFETTO_VERSION "")\nset(Vellum_PERFETTO_SHA256 "")\n'
        self.assertEqual(ct.package_config_errors(empty, "off", None), [])
        unquoted = ("set(Vellum_TRACING ON)\nset(Vellum_PERFETTO_VERSION v57.2)\n"
                    "set(Vellum_PERFETTO_SHA256 " + "c" * 64 + ")\n")
        self.assertEqual(ct.package_config_errors(unquoted, "on", PIN), [])

    def test_a_quote_on_one_side_only_fails(self):
        for broken in ('"v57.2', 'v57.2"'):
            with self.subTest(value=broken):
                text = self.config("ON", "v57.2", "c" * 64).replace('"v57.2"', broken)
                self.assertTrue(ct.package_config_errors(text, "on", PIN), text)

    def test_a_missing_or_repeated_setting_fails(self):
        self.assertTrue(ct.package_config_errors("set(Vellum_TRACING ON)\n", "on", PIN))
        doubled = self.config("OFF") + "set(Vellum_TRACING ON)\n"
        self.assertTrue(ct.package_config_errors(doubled, "off", None))


if __name__ == "__main__":
    unittest.main()
