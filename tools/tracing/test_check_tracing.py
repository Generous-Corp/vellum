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


REGISTRY = "__ZN8perfetto20perfetto_track_event8internal17kCategoryRegistryE"
MUXER = "__ZN8perfetto8internal12TracingMuxer9instance_E"
STATE = "__ZN8perfetto20perfetto_track_event8internal24g_category_state_storageE"
ATTACH = "__ZN6vellum7runtime7Tracing6attachEv"


def nm_by_flag(defined: str, undefined: str):
    """nm -U lists `defined`, nm -u lists `undefined`."""
    def run(argv, **_):
        return subprocess.CompletedProcess(argv, 0, defined if argv[1] == "-U" else undefined, "")
    return mock.patch.object(ct.subprocess, "run", side_effect=run)


class ConsumerImage(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.image = Path(self.dir.name) / "vellum-framework-trace-consumer-test"
        self.image.write_bytes(b"")
        self.uses = f"{REGISTRY}\n{MUXER}\n{ATTACH}\n"

    def test_an_image_that_resolves_everything_from_the_foundation_passes(self):
        # The consumer's own instantiations name the registry as a template
        # argument; they are not the registry.
        local_template = (
            "0000000000001000 t __ZN8perfetto10DataSourceINS_8internal20TrackEventDataSourceE9tls_stateE\n"
            "0000000000001100 t __ZN8perfetto8internal10TrackEventIXadL_ZNS_20perfetto_track_event"
            "8internal17kCategoryRegistryEEEE20TraceForCategoryBodyIJmEEEvjRKT_\n")
        with nm_by_flag(local_template, self.uses):
            self.assertEqual(ct.consumer_errors(self.image), [])

    def test_an_image_carrying_its_own_runtime_fails(self):
        # Linked with a second Perfetto, the image defines the muxer and the
        # registry (hidden or not) instead of referencing them.
        impl = "__ZN8perfetto8internal16TracingMuxerImpl11InitializeEv"
        for symbol in (MUXER, REGISTRY, STATE, impl):
            with self.subTest(symbol=symbol), nm_by_flag(f"0000000000002000 t {symbol}", self.uses):
                errors = ct.consumer_errors(self.image)
                self.assertTrue(any("defines Perfetto runtime state" in e for e in errors), errors)

    def test_an_image_that_no_longer_references_the_registry_fails(self):
        with nm_by_flag("", f"{ATTACH}\n"):
            errors = ct.consumer_errors(self.image)
        self.assertTrue(any("category registry" in e for e in errors), errors)

    def test_an_image_that_no_longer_calls_the_session_api_fails(self):
        with nm_by_flag("", f"{REGISTRY}\n"):
            errors = ct.consumer_errors(self.image)
        self.assertTrue(any("session API" in e for e in errors), errors)

    def test_failed_nm_is_an_error(self):
        with fake_nm("", returncode=1):
            self.assertTrue(ct.consumer_errors(self.image))


class CMakeTruth(unittest.TestCase):
    def test_true_and_false_spellings(self):
        for value in ("ON", "on", "TRUE", "Yes", "Y", "1", "2"):
            self.assertTrue(ct.cmake_true(value), value)
        for value in ("OFF", "FALSE", "NO", "N", "0", "", "IGNORE", "NOTFOUND"):
            self.assertFalse(ct.cmake_true(value), value)


if __name__ == "__main__":
    unittest.main()
