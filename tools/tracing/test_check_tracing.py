#!/usr/bin/env python3
"""Negative controls for check_tracing.py's symbol inspection."""

from __future__ import annotations

import re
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

    def test_relative_framework_source_paths_are_detected(self):
        ninja = (
            "\nbuild CMakeFiles/pulp-gpu-device.dir/framework/core/render/src/"
            "frame_trace_adapter.cpp.o: CXX_COMPILER__pulp-gpu-device_unscanned_ "
            "framework/core/render/src/frame_trace_adapter.cpp\n"
            "  INCLUDES = -I/framework/core/render/include\n\n"
        )
        self.assertEqual(
            ct.framework_compiles(ninja),
            [("framework/core/render/src/frame_trace_adapter.cpp", "")],
        )

    def test_wrapped_framework_source_inputs_are_detected(self):
        ninja = (
            "\nbuild CMakeFiles/pulp-gpu-device.dir/framework/core/render/src/"
            "frame_trace_adapter.cpp.o: CXX_COMPILER__pulp-gpu-device_unscanned_ $\n"
            "  /build/framework/core/render/src/frame_trace_adapter.cpp\n"
            "  DEFINES = -DPULP_TRACING_ENABLED=1\n\n"
        )
        self.assertEqual(
            ct.framework_compiles(ninja),
            [("/build/framework/core/render/src/frame_trace_adapter.cpp", "-DPULP_TRACING_ENABLED=1")],
        )

    def test_compiler_edges_accept_ninja_continuation_marker_after_source(self):
        ninja = (
            "ninja_required_version = 1.11\n\n"
            "# compile statements\n"
            "build CMakeFiles/pulp-gpu-device.dir/frame_trace_adapter.cpp.o: "
            "CXX_COMPILER__pulp-gpu-device_unscanned_ $\n"
            "  /build/framework/core/render/src/frame_trace_adapter.cpp$\n"
            "  DEFINES = -DPULP_TRACING_ENABLED=1\n\n"
            "build all: phony CMakeFiles/pulp-gpu-device.dir/frame_trace_adapter.cpp.o\n"
        )
        self.assertEqual(
            ct.framework_compiles(ninja),
            [("/build/framework/core/render/src/frame_trace_adapter.cpp", "-DPULP_TRACING_ENABLED=1")],
        )

    def test_object_path_recovers_a_generated_framework_source_input(self):
        ninja = (
            "\nbuild CMakeFiles/pulp-gpu-device.dir/framework/core/render/src/"
            "frame_trace_adapter.cpp.o: CXX_COMPILER__pulp-gpu-device_unscanned_ $\n"
            "  DEFINES = -DPULP_TRACING_ENABLED=1\n\n"
        )
        self.assertEqual(
            ct.framework_compiles(ninja),
            [("framework/core/render/src/frame_trace_adapter.cpp", "-DPULP_TRACING_ENABLED=1")],
        )

    def test_untraced_compiles_reads_generated_definitions_not_cmake_text(self):
        def edge(name, defines):
            return (
                f"\nbuild CMakeFiles/t.dir/framework/core/{name}.cpp.o: "
                f"CXX_COMPILER__t_unscanned_ framework/core/{name}.cpp\n"
                f"  DEFINES = {defines}\n\n"
            )
        ninja = edge("traced", "-DPULP_TRACING_ENABLED=1") + edge("bare", "-DOTHER=1")
        compiles = ct.framework_compiles(ninja)
        self.assertEqual(ct.untraced_compiles(compiles), ["framework/core/bare.cpp"])
        control = ct.framework_compiles(edge("traced", "-DPULP_TRACING_ENABLED=1"))
        self.assertEqual(ct.untraced_compiles(control), [])

    def test_flags_after_defines_override_the_trace_macro(self):
        def edge(name, defines, flags):
            return (
                f"\nbuild CMakeFiles/t.dir/framework/core/{name}.cpp.o: "
                f"CXX_COMPILER__t_unscanned_ framework/core/{name}.cpp\n"
                f"  DEFINES = {defines}\n  FLAGS = {flags}\n\n"
            )
        on = "-DPULP_TRACING_ENABLED=1"
        ninja = (edge("kept", on, "-O2") + edge("undefined", on, "-O2 -UPULP_TRACING_ENABLED")
                 + edge("zeroed", on, "-DPULP_TRACING_ENABLED=0")
                 + edge("redefined", on, "-UPULP_TRACING_ENABLED -DPULP_TRACING_ENABLED=1"))
        self.assertEqual(ct.untraced_compiles(ct.framework_compiles(ninja)),
                         ["framework/core/undefined.cpp", "framework/core/zeroed.cpp"])
        off = (edge("clean", "-DOTHER=1", "-O2")
               + edge("flag_only", "-DOTHER=1", "-O2 -DPULP_TRACING_ENABLED=1")
               + edge("native_flag", "", "-D VELLUM_NATIVE_TRACING=1")
               + edge("cancelled", on, "-UPULP_TRACING_ENABLED"))
        self.assertEqual(ct.traced_compiles(ct.framework_compiles(off)),
                         ["framework/core/flag_only.cpp", "framework/core/native_flag.cpp"])
        self.assertEqual(ct.traced_compiles(ct.framework_compiles(edge("clean", "-DOTHER=1", "-O2"))), [])

    def test_malformed_compile_arguments_fail_closed_in_both_modes(self):
        def edge(name, defines, flags=""):
            return (
                f"\nbuild CMakeFiles/t.dir/framework/core/{name}.cpp.o: "
                f"CXX_COMPILER__t_unscanned_ framework/core/{name}.cpp\n"
                f"  DEFINES = {defines}\n  FLAGS = {flags}\n\n"
            )
        on = "-DPULP_TRACING_ENABLED=1"
        bad = edge("bad", on, '-O2 "-Dunterminated')
        with self.assertRaises(ValueError):
            ct.macro_state(on + ' "-Dunterminated', "PULP_TRACING_ENABLED")
        # Tracing on: a valid define followed by an unterminated quote is not accepted.
        self.assertEqual(ct.untraced_compiles(ct.framework_compiles(bad)), ["framework/core/bad.cpp"])
        # Tracing off: arguments that cannot be read are not accepted as clean.
        off_bad = edge("bad", "-DOTHER=1", "'-Dunterminated")
        self.assertEqual(ct.traced_compiles(ct.framework_compiles(off_bad)), ["framework/core/bad.cpp"])
        # Controls: the same shapes with balanced quoting.
        self.assertEqual(ct.untraced_compiles(ct.framework_compiles(edge("ok", on, '-O2 "-DX=1"'))), [])
        self.assertEqual(ct.traced_compiles(ct.framework_compiles(edge("ok", "-DOTHER=1", "'-DX=1'"))), [])

    def test_wrapped_ninja_variables_are_read_whole(self):
        def edge(name, variables):
            return (
                f"\nbuild CMakeFiles/t.dir/framework/core/{name}.cpp.o: "
                f"CXX_COMPILER__t_unscanned_ framework/core/{name}.cpp\n{variables}\n"
            )
        # The tracing define sits on a continuation line of DEFINES.
        wrapped_on = edge("wrapped", "  DEFINES = -DOTHER=1 $\n      -DPULP_TRACING_ENABLED=1\n")
        self.assertEqual(ct.untraced_compiles(ct.framework_compiles(wrapped_on)), [])
        # An override sits on a continuation line of FLAGS.
        wrapped_off = edge("override", "  DEFINES = -DPULP_TRACING_ENABLED=1\n"
                                       "  FLAGS = -O2 $\n      -UPULP_TRACING_ENABLED\n")
        self.assertEqual(ct.untraced_compiles(ct.framework_compiles(wrapped_off)),
                         ["framework/core/override.cpp"])
        # Tracing off: a switch on a continuation line is a leak, not invisible.
        leak = edge("leak", "  DEFINES = -DOTHER=1 $\n      -DVELLUM_NATIVE_TRACING=1\n")
        self.assertEqual(ct.traced_compiles(ct.framework_compiles(leak)), ["framework/core/leak.cpp"])
        # Controls: the single-line forms, and a line ending in `$$` (a literal
        # dollar) that does not continue.
        self.assertEqual(ct.traced_compiles(ct.framework_compiles(
            edge("clean", "  DEFINES = -DOTHER=1\n"))), [])
        literal = edge("literal", "  DEFINES = -DPRICE=\\\"1$$\\\"\n  FLAGS = -DVELLUM_NATIVE_TRACING=1\n")
        self.assertEqual(ct.traced_compiles(ct.framework_compiles(literal)),
                         ["framework/core/literal.cpp"])

    def test_wrapped_includes_reach_the_adapter_check(self):
        ninja = ("\nbuild CMakeFiles/t.dir/framework/core/frame_trace_adapter.cpp.o: "
                 "CXX_COMPILER__t_unscanned_ framework/core/frame_trace_adapter.cpp\n"
                 "  INCLUDES = -Iframework/core/include $\n      -Igraphics/include\n")
        with mock.patch.object(ct, "undefined_symbols", return_value=[]):
            errors = ct.adapter_errors(ninja, Path("/nonexistent"))
        self.assertTrue(any("renderer's include directory" in e for e in errors), errors)

    def test_incomplete_define_and_undefine_options_fail_closed(self):
        def edge(name, defines, flags=""):
            return (
                f"\nbuild CMakeFiles/t.dir/framework/core/{name}.cpp.o: "
                f"CXX_COMPILER__t_unscanned_ framework/core/{name}.cpp\n"
                f"  DEFINES = {defines}\n  FLAGS = {flags}\n\n"
            )
        on = "-DPULP_TRACING_ENABLED=1"
        for option in ("-D", "-U"):
            with self.assertRaises(ValueError):
                ct.macro_state(f"{on} {option}", "PULP_TRACING_ENABLED")
            # Tracing on: a trailing -D or -U is not accepted as a readable edge.
            self.assertEqual(ct.untraced_compiles(ct.framework_compiles(edge("bad", on, f"-O2 {option}"))),
                             ["framework/core/bad.cpp"])
            # Tracing off: nor is it accepted as clean.
            self.assertEqual(ct.traced_compiles(ct.framework_compiles(edge("bad", "-DOTHER=1", option))),
                             ["framework/core/bad.cpp"])
        # Controls: the same options with their names, spaced or joined.
        self.assertEqual(ct.macro_state(f"{on} -U PULP_TRACING_ENABLED", "PULP_TRACING_ENABLED"), None)
        self.assertEqual(ct.macro_state("-D PULP_TRACING_ENABLED=1", "PULP_TRACING_ENABLED"), "1")
        self.assertEqual(ct.untraced_compiles(ct.framework_compiles(edge("ok", on, "-O2 -DX"))), [])

    def test_a_separated_define_followed_by_an_option_fails_closed(self):
        def edge(flags):
            return ("\nbuild CMakeFiles/t.dir/framework/core/x.cpp.o: "
                    "CXX_COMPILER__t_unscanned_ framework/core/x.cpp\n"
                    f"  DEFINES = -DPULP_TRACING_ENABLED=1\n  FLAGS = {flags}\n\n")
        for flags in ("-D -O2", "-U -O2", "-D", "-D =1", "-U NAME=1"):
            with self.subTest(flags=flags):
                self.assertEqual(ct.untraced_compiles(ct.framework_compiles(edge(flags))),
                                 ["framework/core/x.cpp"])
                self.assertEqual(ct.traced_compiles(ct.framework_compiles(edge(flags))),
                                 ["framework/core/x.cpp"])
        # Controls: a separated option with a real macro name stays readable.
        self.assertEqual(ct.untraced_compiles(ct.framework_compiles(edge("-D X=1 -O2"))), [])
        self.assertEqual(ct.untraced_compiles(ct.framework_compiles(edge("-U OTHER"))), [])

    def test_an_unterminated_ninja_continuation_fails_closed(self):
        def edge(variables, tail="\n"):
            return ("\nbuild CMakeFiles/t.dir/framework/core/x.cpp.o: "
                    "CXX_COMPILER__t_unscanned_ framework/core/x.cpp\n" + variables + tail)
        for variables in ("  DEFINES = -DPULP_TRACING_ENABLED=1 $\n",
                          "  DEFINES = -DPULP_TRACING_ENABLED=1\n  FLAGS = -O2 $\n",
                          "  DEFINES = -DPULP_TRACING_ENABLED=1 $\n\n"):
            with self.subTest(variables=variables):
                found = ct.framework_compiles(edge(variables))
                self.assertEqual(ct.untraced_compiles(found), ["framework/core/x.cpp"])
                self.assertEqual(ct.traced_compiles(found), ["framework/core/x.cpp"])
        # Controls: a continuation that is there, and a literal `$$` at the end.
        ok = ct.framework_compiles(edge("  DEFINES = -DPULP_TRACING_ENABLED=1 $\n      -DX=1\n"))
        self.assertEqual(ct.untraced_compiles(ok), [])
        literal = ct.framework_compiles(edge("  DEFINES = -DPULP_TRACING_ENABLED=1\n  FLAGS = -O2 $$\n"))
        self.assertEqual(ct.untraced_compiles(literal), [])

    # The checker's contract is a closed grammar (check_tracing.parse_arguments
    # and edge_bindings): anything outside it is refused, in both modes and in
    # the adapter check. One table holds every malformed shape found so far.
    MALFORMED_EDGES = {
        # round 1 and earlier
        "unbalanced quote": "  DEFINES = -DOTHER=1\n  FLAGS = '-Dunterminated\n",
        "trailing -D": "  DEFINES = -DOTHER=1\n  FLAGS = -O2 -D\n",
        "trailing -U": "  DEFINES = -DOTHER=1\n  FLAGS = -O2 -U\n",
        # round 2
        "-D then an option": "  DEFINES = -DOTHER=1\n  FLAGS = -D -O2\n",
        "-U then an option": "  DEFINES = -DOTHER=1\n  FLAGS = -U -O2\n",
        "-D with an empty name": "  DEFINES = -DOTHER=1\n  FLAGS = -D =1\n",
        "-U with a value": "  DEFINES = -DOTHER=1\n  FLAGS = -U NAME=1\n",
        "cut-off continuation": "  DEFINES = -DOTHER=1 $\n",
        "cut-off continuation before a blank": "  DEFINES = -DOTHER=1 $\n\n",
        "cut-off FLAGS continuation": "  DEFINES = -DOTHER=1\n  FLAGS = -O2 $\n",
        # round 3
        "unterminated function-like -D, separated": "  DEFINES = -DOTHER=1\n  FLAGS = -D X(a\n",
        "function-like -D, joined": "  DEFINES = -DOTHER=1\n  FLAGS = '-DX(a)=1'\n",
        "function-like trace switch": "  DEFINES = -DOTHER=1\n  FLAGS = '-DVELLUM_NATIVE_TRACING(a)=1'\n",
        "joined -D with no name": "  DEFINES = -DOTHER=1\n  FLAGS = -D=1\n",
        "marker folded into an operand": "  DEFINES = -DOTHER=1\n  FLAGS = -D $\n",
        "variable reference": "  DEFINES = -DOTHER=1\n  FLAGS = $EXTRA_FLAGS\n",
        "braced variable reference": "  DEFINES = -DOTHER=1\n  FLAGS = ${EXTRA}\n",
        "response file": "  DEFINES = -DOTHER=1\n  FLAGS = @flags.rsp\n",
        "forwarded preprocessor option": "  DEFINES = -DOTHER=1\n  FLAGS = -Wp,-DPULP_TRACING_ENABLED=1\n",
        "-Xclang": "  DEFINES = -DOTHER=1\n  FLAGS = -Xclang -DX\n",
        "-Xpreprocessor": "  DEFINES = -DOTHER=1\n  FLAGS = -Xpreprocessor -DX\n",
        "forced include": "  DEFINES = -DOTHER=1\n  FLAGS = -include trace.h\n",
        "macro file": "  DEFINES = -DOTHER=1\n  FLAGS = -imacros trace.h\n",
        "-undef": "  DEFINES = -DOTHER=1\n  FLAGS = -undef\n",
        "a name bound twice": "  DEFINES = -DOTHER=1\n  DEFINES = -DPULP_TRACING_ENABLED=1\n",
    }
    WELL_FORMED_EDGES = {
        "joined and separated -D/-U": "  DEFINES = -DOTHER=1 -D VALUE=2\n  FLAGS = -O2 -U OLD -UOLDER\n",
        "spacing around =": "  DEFINES   =   -DOTHER=1\n  FLAGS=-O2\n",
        "a wrapped value": "  DEFINES = -DOTHER=1 $\n      -DMORE=1\n  FLAGS = -O2\n",
        "a literal dollar": "  DEFINES = -DOTHER=1\n  FLAGS = -O2 $$\n",
        "quoted value": "  DEFINES = '-DNAME=\"two words\"'\n  FLAGS = -std=c++20 -arch arm64\n",
    }

    @staticmethod
    def _edge(variables, name="x", tail="\n"):
        return ("\nbuild CMakeFiles/t.dir/framework/core/" + name + ".cpp.o: "
                "CXX_COMPILER__t_unscanned_ framework/core/" + name + ".cpp\n" + variables + tail)

    def test_every_malformed_edge_is_refused_in_both_modes(self):
        for label, variables in self.MALFORMED_EDGES.items():
            with self.subTest(case=label):
                found = ct.framework_compiles(self._edge(variables))
                self.assertEqual(len(found), 1)
                self.assertEqual(ct.untraced_compiles(found), ["framework/core/x.cpp"], "tracing-on mode")
                self.assertEqual(ct.traced_compiles(found), ["framework/core/x.cpp"], "tracing-off mode")

    def test_control_well_formed_edges_are_read(self):
        for label, variables in self.WELL_FORMED_EDGES.items():
            with self.subTest(case=label):
                clean = ct.framework_compiles(self._edge(variables))
                # Readable and without the switch: clean when tracing is off,
                # untraced when it is on.
                self.assertEqual(ct.traced_compiles(clean), [])
                self.assertEqual(ct.untraced_compiles(clean), ["framework/core/x.cpp"])
                # The same edge with the switch defined is traced, and readable.
                on = re.sub(r"(DEFINES\s*=\s*)", r"\1-DPULP_TRACING_ENABLED=1 ", variables, count=1)
                traced = ct.framework_compiles(self._edge(on))
                self.assertEqual(ct.untraced_compiles(traced), [])
                self.assertEqual(ct.traced_compiles(traced), ["framework/core/x.cpp"])

    def test_a_malformed_edge_does_not_hide_behind_a_clean_one(self):
        ninja = (self._edge(self.WELL_FORMED_EDGES["spacing around ="], "ok")
                 + self._edge(self.MALFORMED_EDGES["-D then an option"], "bad"))
        self.assertEqual(ct.traced_compiles(ct.framework_compiles(ninja)), ["framework/core/bad.cpp"])

    def test_adapter_includes_are_read_from_every_argument_variable(self):
        def edge(variables):
            return ("\nbuild CMakeFiles/t.dir/framework/core/frame_trace_adapter.cpp.o: "
                    "CXX_COMPILER__t_unscanned_ framework/core/frame_trace_adapter.cpp\n" + variables + "\n")
        def errors(variables):
            with mock.patch.object(ct, "undefined_symbols", return_value=[]):
                return ct.adapter_errors(edge(variables), Path("/nonexistent"))
        renderer = "renderer's include directory"
        for label, variables in {
            "INCLUDES": "  INCLUDES = -Igraphics/include\n",
            "redundant path": "  INCLUDES = -I/b/graphics/./x/../include\n",
            "FLAGS -I": "  INCLUDES = -Iframework/core/include\n  FLAGS = -O2 -Igraphics/include\n",
            "separated -I": "  INCLUDES = -I graphics/include\n",
            "-isystem": "  FLAGS = -isystem graphics/include\n",
            "joined -isystem": "  FLAGS = -isystemgraphics/include\n",
            "-iquote": "  FLAGS = -iquote graphics/include\n",
            "joined -iquote": "  FLAGS = -iquotegraphics/include\n",
            "-idirafter": "  FLAGS = -idirafter graphics/include\n",
            "joined -idirafter": "  FLAGS = -idiraftergraphics/include\n",
            "wrapped": "  INCLUDES = -Ia $\n      -Igraphics/include\n",
        }.items():
            with self.subTest(case=label):
                self.assertTrue(any(renderer in e for e in errors(variables)), errors(variables))
        for label, variables in self.MALFORMED_EDGES.items():
            with self.subTest(case=f"unreadable: {label}"):
                self.assertTrue(any("cannot read" in e for e in errors(variables.replace("DEFINES", "INCLUDES", 1))
                                    + errors(variables)), label)
        # Controls: no renderer path, and a path that only looks similar.
        self.assertEqual(errors("  INCLUDES = -Iframework/core/include -Igraphics/include_not\n"), [])
        self.assertEqual(errors("  INCLUDES = -Iframework/core/include\n  FLAGS = -O2\n"), [])
        for form in ("-isystemframework/core/include", "-iquoteframework/core/include",
                     "-idirafterframework/core/include", "-isystem framework/core/include"):
            with self.subTest(control=form):
                self.assertEqual(errors(f"  FLAGS = {form}\n"), [])
        # -isystem-after is a different option, not -isystem with a directory named -after.
        self.assertTrue(any("cannot read" in e for e in errors("  FLAGS = -isystem-after graphics/include\n")))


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

    def test_variable_reads_follow_cmake(self):
        # The build reads these options as if(<variable>): any value that is
        # not a false constant is true, and NOTFOUND matches case-sensitively.
        for value in ("custom", "0.0", "00", "-1", "notfound", "x-notfound", " OFF"):
            self.assertTrue(ct.cmake_true(value), repr(value))
        for value in ("-NOTFOUND", "VELLUM_BUILD_TESTS-NOTFOUND", "off", "ignore", "no", "OFF "):
            self.assertFalse(ct.cmake_true(value), repr(value))


class ConsumerGate(unittest.TestCase):
    """A tracing-on build runs the consumer-image check whenever tests are on."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.build = Path(self.dir.name)
        pin = {"version": "v1", "sha256": "0" * 64}
        for patcher in (mock.patch.object(ct, "pins", return_value=pin),
                        mock.patch.object(ct, "consumer_errors", return_value=["CONSUMER"])):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.consumer = ct.consumer_errors

    def errors_with_tests(self, value: str, image: bool) -> list[str]:
        (self.build / "CMakeCache.txt").write_text(
            f"{ct.OPTION}:BOOL=ON\nVELLUM_PERFETTO_VERSION:STRING=v1\n"
            f"VELLUM_PERFETTO_SHA256:STRING={'0' * 64}\nVELLUM_BUILD_TESTS:BOOL={value}\n",
            encoding="utf-8")
        if image:
            (self.build / ct.CONSUMER_IMAGE).parent.mkdir(parents=True, exist_ok=True)
            (self.build / ct.CONSUMER_IMAGE).write_bytes(b"")
        return ct.build_errors(self.build, self.build, "on")

    def test_a_custom_tests_value_still_checks_the_consumer_image(self):
        self.assertIn("CONSUMER", self.errors_with_tests("custom", image=True))
        self.consumer.assert_called_once()

    def test_a_custom_tests_value_without_the_image_fails(self):
        errors = self.errors_with_tests("custom", image=False)
        self.assertTrue(any(str(ct.CONSUMER_IMAGE) in e for e in errors), errors)

    def test_a_notfound_tests_value_skips_the_consumer_image(self):
        errors = self.errors_with_tests("VELLUM_BUILD_TESTS-NOTFOUND", image=True)
        self.assertNotIn("CONSUMER", errors)
        self.consumer.assert_not_called()


class NinjaRequirement(unittest.TestCase):
    """The compile checks read build.ninja, so a build without one fails by name."""

    def test_a_build_without_build_ninja_names_the_generator(self):
        with tempfile.TemporaryDirectory() as name:
            build = Path(name)
            (build / "CMakeCache.txt").write_text(
                f"{ct.OPTION}:BOOL=ON\nVELLUM_PERFETTO_VERSION:STRING=v1\n"
                f"VELLUM_PERFETTO_SHA256:STRING={'0' * 64}\nVELLUM_BUILD_TESTS:BOOL=OFF\n",
                encoding="utf-8")
            pin = {"version": "v1", "sha256": "0" * 64}
            with mock.patch.object(ct, "pins", return_value=pin):
                errors = ct.build_errors(build, build, "on")
        self.assertTrue(any("build.ninja does not exist" in e and "-G Ninja" in e for e in errors), errors)
        self.assertFalse(any("holds no compile" in e for e in errors), errors)

    def test_a_tracing_off_build_without_build_ninja_is_not_refused(self):
        with tempfile.TemporaryDirectory() as name:
            build = Path(name)
            (build / "CMakeCache.txt").write_text(f"{ct.OPTION}:BOOL=OFF\n", encoding="utf-8")
            (build / "VellumConfig.cmake").write_text("", encoding="utf-8")
            with mock.patch.object(ct, "package_config_errors", return_value=[]):
                errors = ct.build_errors(build, build, "off")
        self.assertFalse(any("build.ninja" in e for e in errors), errors)


class ReviewFindings(unittest.TestCase):
    """Negative controls for the tracing-ON gate's completeness."""

    def test_every_adapter_instance_is_inspected(self):
        clean = ("build a/frame_trace_adapter.cpp.o: CXX_COMPILER__x_ /src/frame_trace_adapter.cpp\n"
                 "  INCLUDES = -I/a\n\n")
        bad = ("build b/frame_trace_adapter.cpp.o: CXX_COMPILER__x_ /src/frame_trace_adapter.cpp\n"
               "  INCLUDES = -I/x/graphics/include\n\n")
        with tempfile.TemporaryDirectory() as name, fake_nm(""):
            for d in ("a", "b"):
                (Path(name) / d).mkdir()
                (Path(name) / d / "frame_trace_adapter.cpp.o").write_bytes(b"")
            self.assertEqual(ct.adapter_errors(clean, Path(name)), [])
            errors = ct.adapter_errors(clean + bad, Path(name))
        self.assertTrue(any("renderer's include directory" in e for e in errors), errors)

    def _on_build(self, defines: str, provider: bool):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        build = Path(tmp.name)
        (build / "CMakeCache.txt").write_text(
            f"{ct.OPTION}:BOOL=ON\nVELLUM_PERFETTO_VERSION:STRING=v1\n"
            f"VELLUM_PERFETTO_SHA256:STRING={'0' * 64}\nVELLUM_BUILD_TESTS:BOOL=OFF\n", encoding="utf-8")
        (build / "VellumConfig.cmake").write_text("", encoding="utf-8")
        (build / "build.ninja").write_text(
            "build o/framework/core/x.cpp.o: CXX_COMPILER__x_ /src/framework/core/x.cpp\n"
            f"  DEFINES = {defines}\n\n", encoding="utf-8")
        (build / "_deps/vellum_perfetto-src").mkdir(parents=True)
        (build / "_deps/vellum_perfetto-src/perfetto.cc").write_text("", encoding="utf-8")
        (build / "libvellum-mirror-a.dylib").write_bytes(b"")
        if provider:
            (build / "libvellum-skia-dawn-provider.dylib").write_bytes(b"")
        return build

    def _errors(self, build):
        pin = {"version": "v1", "sha256": "0" * 64}
        with mock.patch.object(ct, "pins", return_value=pin), \
                mock.patch.object(ct, "package_config_errors", return_value=[]), \
                mock.patch.object(ct, "adapter_errors", return_value=[]), \
                mock.patch.object(ct, "defined_symbols") as defined:
            defined.side_effect = lambda lib: (["__ZN8perfetto8internal12TracingMuxerImplE"]
                                               if lib.name.startswith("libvellum-mirror") else [])
            return ct.build_errors(build, build, "on")

    def test_a_define_with_the_same_prefix_does_not_satisfy_the_contract(self):
        errors = self._errors(self._on_build("-DPULP_TRACING_ENABLED=10", provider=True))
        self.assertTrue(any("lack PULP_TRACING_ENABLED=1" in e for e in errors), errors)
        errors = self._errors(self._on_build("-DA=1 -DPULP_TRACING_ENABLED=1", provider=True))
        self.assertFalse(any("lack PULP_TRACING_ENABLED=1" in e for e in errors), errors)

    def test_a_tracing_on_build_without_the_provider_library_fails(self):
        errors = self._errors(self._on_build("-DPULP_TRACING_ENABLED=1", provider=False))
        self.assertTrue(any("Skia/Dawn provider" in e for e in errors), errors)
        errors = self._errors(self._on_build("-DPULP_TRACING_ENABLED=1", provider=True))
        self.assertFalse(any("Skia/Dawn provider" in e for e in errors), errors)

    def test_ctest_results_require_one_passing_result_per_test(self):
        def report(*cases):
            return "<testsuite>" + "".join(cases) + "</testsuite>"
        ok = lambda n: f'<testcase name="{n}" status="run"/>'
        names = ["a", "b", "c"]
        self.assertEqual(ct.ctest_junit_errors(report(ok("a"), ok("b"), ok("c")), names), [])
        skipped = '<testcase name="b" status="notrun"><skipped message="x"/></testcase>'
        errors = ct.ctest_junit_errors(report(ok("a"), skipped, ok("c")), names)
        self.assertTrue(any(e.startswith("b did not pass") for e in errors), errors)
        failed = '<testcase name="c" status="run"><failure message="x"/></testcase>'
        self.assertTrue(ct.ctest_junit_errors(report(ok("a"), ok("b"), failed), names))
        self.assertTrue(ct.ctest_junit_errors(report(ok("a"), ok("b")), names))
        self.assertTrue(ct.ctest_junit_errors(report(ok("a"), ok("a"), ok("b"), ok("c")), names))
        self.assertTrue(ct.ctest_junit_errors("not xml", names))


if __name__ == "__main__":
    unittest.main()
