#!/usr/bin/env python3
"""Negative controls for the Phase-6 debt inertness proof."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("verify_mirror_inertness", HERE / "verify_mirror_inertness.py")
assert spec and spec.loader
vi = importlib.util.module_from_spec(spec)
sys.modules["verify_mirror_inertness"] = vi
spec.loader.exec_module(vi)

GUARD = vi.GUARD
CLEAN_SYMBOLS = {
    "consumer": ["pulp::canvas::BidiAnalyzer::analyze(std::string_view)", "_main"],
    "libvellum-mirror-canvas.dylib": ["pulp::canvas::TextShaper::TextShaper()"],
}


class FindingTest(unittest.TestCase):
    def test_guard_in_a_compile_command_is_found(self) -> None:
        commands = [{"file": "a.cpp", "command": f"c++ -D{GUARD}=1 -c a.cpp"}]
        self.assertTrue(vi.compile_command_findings(commands))
        self.assertFalse(vi.compile_command_findings([{"file": "a.cpp", "command": "c++ -DOTHER=1 -c a.cpp"}]))

    def test_guard_exported_or_defined_by_the_package_is_found(self) -> None:
        exported = ("mirror/lib/cmake/VellumMirror/VellumMirrorTargets.cmake",
                    f'INTERFACE_COMPILE_DEFINITIONS "{GUARD}=1"')
        defined = ("mirror/include/pulp/view/config.hpp", f"#define {GUARD} 1\n")
        guarded = ("mirror/include/pulp/view/widgets.hpp", f"#if defined({GUARD})\n#endif\n")
        self.assertEqual(len(vi.package_definition_findings([exported, defined])), 2)
        # A header that only tests the guard is the debt itself, not a definition.
        self.assertFalse(vi.package_definition_findings([guarded]))

    def test_view_audio_header_in_a_consumer_or_the_package_is_found(self) -> None:
        for header in ("/p/mirror/include/pulp/view/audio_widgets.hpp",
                       "/p/mirror/include/pulp/view/meter.hpp",
                       "/p/mirror/include/pulp/view/audio/level.hpp",
                       "/p/mirror/include/vellum/view/midi_keyboard.hpp",
                       "/p/mirror/include/vellum/view/widgets/midi_learn_menu.hpp",
                       "/p/mirror/include/pulp/view/widgets/graph_editor_view.hpp"):
            with self.subTest(header=header):
                self.assertTrue(vi.header_findings({"main.o": [header]}, []))
                self.assertTrue(vi.header_findings({}, [header]))
        self.assertFalse(vi.header_findings({"main.o": ["/p/mirror/include/pulp/canvas/canvas.hpp"]},
                                            ["mirror/include/pulp/view/widgets.hpp"]))

    def test_view_audio_symbols_are_found(self) -> None:
        planted = {"consumer": ["pulp::view::Meter::~Meter()"]}
        audio, forward = vi.symbol_findings(planted, view_unit_packaged=True,
                                            floor={"pulp::view::Meter::~Meter()"})
        self.assertTrue(audio)
        self.assertTrue(forward)
        registration = {"consumer": ["pulp::view::register_audio_widgets()"]}
        self.assertTrue(vi.symbol_findings(registration, view_unit_packaged=False)[0])
        product = {"consumer": ["pulp::signal::ColorMapper::interpolate(float)"]}
        self.assertTrue(vi.symbol_findings(product, view_unit_packaged=False)[0])

    def test_any_view_symbol_fails_while_no_view_unit_is_packaged(self) -> None:
        planted = {"consumer": ["pulp::view::Label::Label()"]}
        self.assertTrue(vi.symbol_findings(planted, view_unit_packaged=False)[0])
        self.assertFalse(vi.symbol_findings(planted, view_unit_packaged=True, floor={"x"})[0])
        self.assertFalse(vi.symbol_findings(CLEAN_SYMBOLS, view_unit_packaged=False)[0])

    def test_a_packaged_view_unit_needs_the_floor(self) -> None:
        with self.assertRaises(vi.EvidenceError):
            vi.symbol_findings(CLEAN_SYMBOLS, view_unit_packaged=True)

    def test_bind_virtuals_count_as_forward_declaration_references(self) -> None:
        planted = {"consumer": ["pulp::view::DesignHost::bind_meter(pulp::view::Meter&)"]}
        self.assertTrue(vi.symbol_findings(planted, view_unit_packaged=False)[1])

    def test_floor_splits_weak_definitions_out_and_counts_no_references(self) -> None:
        # A weak-only (W/V) definition is header-inline code, not view-audio
        # code of its own; U, w and v are references, never definitions.
        listing = (
            "lib.a[a.o]: __ZN4pulp4view5MeterD1Ev T 0 0\n"
            "lib.a[a.o]: __ZN4pulp4view5Meter5paintEv W 10 4\n"
            "lib.a[b.o]: __ZN4pulp4view5Meter6layoutEv W 20 8\n"
        )
        self.assertEqual(vi.floor_strength(listing), (
            {"__ZN4pulp4view5MeterD1Ev"},
            {"__ZN4pulp4view5Meter5paintEv", "__ZN4pulp4view5Meter6layoutEv"}))
        references = (
            "lib.a[a.o]: __ZN4pulp6canvas4PathD1Ev U\n"
            "lib.a[a.o]: __ZN4pulp4view4WeakEv w\n"
            "lib.a[b.o]: __ZTIN4pulp4view4WeakE v\n"
        )
        self.assertEqual(vi.floor_strength(references), (set(), set()))

    def test_floor_reads_nm_posix_member_lines(self) -> None:
        listing = (
            "lib.a[a.o]: __ZN4pulp4view5MeterD1Ev T 0 0\n"
            "lib.a[a.o]: __ZN4pulp6canvas4PathD1Ev U\n"
            "lib.a[a.o]: __ZN4pulp4view4WeakEv w\n"
            "lib.a[b.o]: __ZTVN4pulp4view5MeterE S 10 8\n"
            "not a symbol line\n"
        )
        self.assertEqual(vi.floor_strength(listing)[0],
                         {"__ZN4pulp4view5MeterD1Ev", "__ZTVN4pulp4view5MeterE"})


class VendoredNmSymbolsTest(unittest.TestCase):
    """nm_symbols.py is Pulp's file byte for byte, and the floor uses its contamination rule."""

    def setUp(self) -> None:
        self.pin = json.loads((HERE / "nm_symbols.pin.json").read_text(encoding="utf-8"))
        self.vendored = HERE / "nm_symbols.py"

    def test_the_vendored_file_matches_its_pin(self) -> None:
        data = self.vendored.read_bytes()
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        self.assertEqual(blob, self.pin["git_blob"])
        self.assertEqual(self.pin["vendored_path"], "tools/mirror/nm_symbols.py")
        self.assertEqual(self.pin["pulp_path"], "tools/scripts/nm_symbols.py")
        self.assertRegex(self.pin["pulp_commit"], r"^([0-9a-f]{64}|[0-9a-f]{40})$")

    def test_the_vendored_file_matches_pulp_when_a_checkout_is_given(self) -> None:
        root = os.environ.get("VELLUM_PULP_ROOT")
        if not root:
            self.skipTest("VELLUM_PULP_ROOT not set")
        pulp = subprocess.run(["git", "-C", root, "show",
                               f"{self.pin['pulp_commit']}:{self.pin['pulp_path']}"],
                              capture_output=True, check=True).stdout
        self.assertEqual(pulp, self.vendored.read_bytes())

    def test_one_strong_and_two_weak_definitions_split_by_strength(self) -> None:
        listing = (
            "lib.a[m.o]: __ZN4pulp4view5Meter9set_levelEff T 20 0\n"
            "lib.a[m.o]: __ZTIN4pulp4view5MeterE W 0 0\n"
            "lib.a[m.o]: __ZTVN4pulp4view5MeterE W 0 0\n"
            "lib.a[m.o]: __ZN4pulp4view4View5paintEv U 0 0\n"
            "lib.a[m.o]: __ZN4pulp4view4WeakEv w 0 0\n"
        )
        strong, weak = vi.floor_strength(listing)
        self.assertEqual(strong, {"__ZN4pulp4view5Meter9set_levelEff"})
        self.assertEqual(weak, {"__ZTIN4pulp4view5MeterE", "__ZTVN4pulp4view5MeterE"})


# GNU nm on an ELF archive: no leading underscore, `u` for a unique global
# (GNU extension, a definition the dynamic linker keeps one copy of) and `i`
# for an indirect function, both definitions; `w`/`v` and `U` are references.
ELF_FLOOR_LISTING = (
    "libpulp-view-audio.a[meter.cpp.o]: _ZN4pulp4view5Meter9set_levelEff T 0000000000000040 0000000000000010\n"
    "libpulp-view-audio.a[meter.cpp.o]: _ZTIN4pulp4view5MeterE V 0000000000000000 0000000000000018\n"
    "libpulp-view-audio.a[meter.cpp.o]: _ZTVN4pulp4view5MeterE W 0000000000000000 0000000000000030\n"
    "libpulp-view-audio.a[meter.cpp.o]: _ZZN4pulp4view5Meter8instanceEvE1s u 0000000000000000 0000000000000008\n"
    "libpulp-view-audio.a[meter.cpp.o]: _ZN4pulp4view13resolve_simdEv i 0000000000000080 0000000000000004\n"
    "libpulp-view-audio.a[meter.cpp.o]: _ZN4pulp4view4View5paintEv U\n"
    "libpulp-view-audio.a[meter.cpp.o]: _ZN4pulp4view4WeakEv w\n"
    "libpulp-view-audio.a[meter.cpp.o]: _ZN4pulp4view6WeakObjEv v\n"
)
ELF_FLOOR_STRONG = {
    "_ZN4pulp4view5Meter9set_levelEff",
    "_ZZN4pulp4view5Meter8instanceEvE1s", "_ZN4pulp4view13resolve_simdEv",
}
ELF_FLOOR_WEAK = {"_ZTIN4pulp4view5MeterE", "_ZTVN4pulp4view5MeterE"}


class ElfFloorTest(unittest.TestCase):
    """GNU unique (`u`) and indirect (`i`) definitions are strong; W/V are weak."""

    def test_vellum_counts_unique_and_indirect_definitions(self) -> None:
        self.assertEqual(vi.floor_strength(ELF_FLOOR_LISTING), (ELF_FLOOR_STRONG, ELF_FLOOR_WEAK))

    def test_pulp_reads_the_same_floor_when_a_checkout_is_given(self) -> None:
        root = os.environ.get("VELLUM_PULP_ROOT")
        if not root:
            self.skipTest("VELLUM_PULP_ROOT not set")
        pin = json.loads((HERE / "nm_symbols.pin.json").read_text(encoding="utf-8"))
        source = subprocess.run(["git", "-C", root, "show", f"{pin['pulp_commit']}:{pin['pulp_path']}"],
                                capture_output=True, check=True, text=True).stdout
        pulp: dict = {}
        exec(compile(source, pin["pulp_path"], "exec"), pulp)
        _, weak = pulp["strength"](ELF_FLOOR_LISTING)
        self.assertEqual(weak, vi.floor_strength(ELF_FLOOR_LISTING)[1])
        self.assertEqual(pulp["defined_any"](ELF_FLOOR_LISTING) - weak, ELF_FLOOR_STRONG)


# What a Linux pulp-view-audio archive holds of DesignFrameView, a view-core
# class: its inline members and the static inside one of them. OwnedWidget is
# the archive's own.
UNIQUE_LISTING = (
    "libpulp-view-audio.a[keyboard.cpp.o]: _ZN4pulp4view11OwnedWidget5paintEv T 0 10\n"
    "libpulp-view-audio.a[keyboard.cpp.o]: _ZNK4pulp4view15DesignFrameView15intrinsic_widthEv W 0 8\n"
    "libpulp-view-audio.a[keyboard.cpp.o]: _ZGVZNK4pulp4view15DesignFrameView14element_actionB5cxx11EiE6kEmpty u 0 8\n"
    "libpulp-view-audio.a[keyboard.cpp.o]: _ZZNK4pulp4view15DesignFrameView14element_actionB5cxx11EiE6kEmpty u 0 20\n"
)
DESIGN_FRAME_RTTI = ("typeinfo for vellum::view::DesignFrameView", "typeinfo name for vellum::view::DesignFrameView",
                     "vtable for vellum::view::DesignFrameView")


class UniqueSymbolOwnershipTest(unittest.TestCase):
    """GNU unique is vague linkage: it owns no class, and is still a definition."""

    def findings(self, listing: str, *names: str) -> list[str]:
        return vi.symbol_report({"provider": list(names)}, view_unit_packaged=True,
                                floor=vi.build_floor(listing), name_debts=vi.NAME_DEBTS)["audio"]

    def test_an_inline_functions_static_does_not_own_design_frame_view(self) -> None:
        self.assertEqual(self.findings(UNIQUE_LISTING, *DESIGN_FRAME_RTTI), [])
        self.assertEqual(vi.build_floor(UNIQUE_LISTING).owned_classes, {"pulp::view::OwnedWidget"})
        # Mach-O marks the same static weak, and gives the same answer.
        weak = UNIQUE_LISTING.replace(" u 0 ", " V 0 ")
        self.assertEqual(vi.build_floor(weak).owned_classes, {"pulp::view::OwnedWidget"})

    def test_a_strong_method_vtable_or_typeinfo_still_owns_the_class(self) -> None:
        for symbol in ("_ZN4pulp4view15DesignFrameView5paintEv T", "_ZTVN4pulp4view15DesignFrameViewE D",
                       "_ZTIN4pulp4view15DesignFrameViewE R"):
            with self.subTest(symbol=symbol):
                listing = UNIQUE_LISTING + f"libpulp-view-audio.a[frame.cpp.o]: {symbol} 0 10\n"
                self.assertEqual(self.findings(listing, *DESIGN_FRAME_RTTI),
                                 [f"provider: {name}" for name in DESIGN_FRAME_RTTI])

    def test_a_strong_copy_of_a_unique_symbol_still_owns(self) -> None:
        line = UNIQUE_LISTING.splitlines()[-1]
        self.assertIn("pulp::view::DesignFrameView",
                      vi.build_floor(UNIQUE_LISTING + line.replace(" u ", " D ") + "\n").owned_classes)

    def test_a_copy_of_the_unique_symbol_itself_still_fails(self) -> None:
        names = ["vellum::view::DesignFrameView::element_action[abi:cxx11](int) const::kEmpty",
                 "guard variable for vellum::view::DesignFrameView::element_action[abi:cxx11](int) const::kEmpty"]
        self.assertEqual(self.findings(UNIQUE_LISTING, *names), [f"provider: {name}" for name in names])


# `nm -g -P` and `nm -g -m` of one Mach-O archive. Apple's nm prints the weak
# inline definition and the weak vtable with strong letters; only -m marks them.
MACHO_P = (
    "lib.a[engine.o]: __ZN4pulp5audio6Engine5startEv T 0 0\n"
    "lib.a[engine.o]: __ZN4pulp4view4View11on_attachedEv T 10 0\n"
    "lib.a[engine.o]: __ZTVN4pulp5audio6EngineE S 20 0\n"
    "lib.a[engine.o]: __ZTIN4pulp6canvas4PathE S 30 0\n"
    "lib.a[engine.o]: __ZN4pulp6canvas4PathD1Ev U\n"
)
MACHO_M = (
    "lib.a(engine.o):\n"
    "0000000000000000 (__TEXT,__text) external __ZN4pulp5audio6Engine5startEv\n"
    "0000000000000010 (__TEXT,__text) weak external automatically hidden __ZN4pulp4view4View11on_attachedEv\n"
    "0000000000000020 (__DATA,__const) weak external __ZTVN4pulp5audio6EngineE\n"
    "0000000000000030 (__DATA,__const) weak external __ZTIN4pulp6canvas4PathE\n"
    "                 (undefined) external __ZN4pulp6canvas4PathD1Ev\n"
)


class StrengthAwareFloorTest(unittest.TestCase):
    """Only strong floor symbols and RTTI of an owned class are view-audio code."""

    def setUp(self) -> None:
        self.floor = vi.build_floor(MACHO_P, MACHO_M)

    def findings(self, *names: str) -> list[str]:
        return vi.symbol_findings({"provider": list(names)}, view_unit_packaged=True, floor=self.floor)[0]

    def test_floor_reads_weakness_from_nm_m(self) -> None:
        self.assertEqual(set(self.floor), {"pulp::audio::Engine::start()"})
        self.assertEqual(self.floor.owned_classes, {"pulp::audio::Engine"})

    def test_weak_shared_inline_passes(self) -> None:
        self.assertEqual(self.findings("pulp::view::View::on_attached()"), [])

    def test_strong_copy_fails(self) -> None:
        self.assertEqual(self.findings("pulp::audio::Engine::start()"),
                         ["provider: pulp::audio::Engine::start()"])

    def test_weak_owned_rtti_fails(self) -> None:
        self.assertEqual(self.findings("vtable for pulp::audio::Engine", "typeinfo for pulp::canvas::Path"),
                         ["provider: vtable for pulp::audio::Engine"])

    def test_renamed_copies_meet_the_archive_floor(self) -> None:
        # The archive is spelled pulp; a renamed package's strong copy and its
        # owned-class RTTI are the same code and must fail the same way.
        self.assertEqual(
            self.findings("vellum::audio::Engine::start()", "vtable for vellum::audio::Engine",
                          "vellum::view::View::on_attached()", "typeinfo for vellum::canvas::Path"),
            ["provider: vellum::audio::Engine::start()", "provider: vtable for vellum::audio::Engine"])


class NameDebtTest(unittest.TestCase):
    """Audio-named view-core symbols pass only under a declared Phase-6 debt."""

    def setUp(self) -> None:
        self.floor = vi.build_floor(MACHO_P, MACHO_M)

    def report(self, *names: str, floor: set[str] | None = None) -> dict:
        return vi.symbol_report({"provider": list(names)}, view_unit_packaged=True,
                                floor=self.floor if floor is None else floor, name_debts=vi.NAME_DEBTS)

    def test_declared_debt_hit_passes_and_is_listed(self) -> None:
        report = self.report("pulp::view::LevelDisplay::~LevelDisplay()",
                             "vtable for pulp::view::WaveformRecorder")
        self.assertEqual(report["audio"], [])
        self.assertEqual(report["debts"]["view-core-level-display"],
                         ["provider: pulp::view::LevelDisplay::~LevelDisplay()"])
        self.assertEqual(report["debts"]["view-core-waveform-recorder"],
                         ["provider: vtable for pulp::view::WaveformRecorder"])

    def test_undeclared_audio_named_symbol_fails(self) -> None:
        report = self.report("pulp::view::SpectrumAnalyzer::paint()",
                             "pulp::view::WaveformRecorderPanel::paint()")
        self.assertEqual(report["audio"], ["provider: pulp::view::SpectrumAnalyzer::paint()",
                                           "provider: pulp::view::WaveformRecorderPanel::paint()"])
        self.assertEqual(sum(len(hits) for hits in report["debts"].values()), 0)

    # What GNU nm demangles from a Linux provider for the one std::function
    # WaveformRecorder::set_state builds.
    RECORDER_CLOSURE = ("vellum::view::WaveformRecorder::set_state(vellum::view::WaveformRecorder::State, "
                        "vellum::view::Notify)::{lambda()#1}")
    RECORDER_INVOKE = f"std::_Function_handler<void (), {RECORDER_CLOSURE}>::_M_invoke(std::_Any_data const&)"
    RECORDER_MANAGER = (f"std::_Function_handler<void (), {RECORDER_CLOSURE}>::_M_manager("
                        "std::_Any_data&, std::_Any_data const&, std::_Manager_operation)")

    def test_the_libstdcxx_wrapper_of_the_recorder_closure_is_the_same_debt(self) -> None:
        names = [self.RECORDER_INVOKE, self.RECORDER_MANAGER]
        names += [f"{name} [clone .cold]" for name in names]
        names += [name.replace("vellum::", "pulp::") for name in names]
        report = self.report(*names)
        self.assertEqual(report["audio"], [])
        self.assertEqual(sorted(report["debts"]["view-core-waveform-recorder"]),
                         sorted(f"provider: {name}" for name in names))

    def test_any_other_libstdcxx_wrapper_naming_the_recorder_fails(self) -> None:
        invoke = self.RECORDER_INVOKE
        refused = {
            "another method": invoke.replace("::set_state(", "::set_level("),
            "another overload": invoke.replace(", vellum::view::Notify)", ")"),
            "another closure of the method": invoke.replace("#1}", "#2}"),
            "another callable signature": invoke.replace("<void ()", "<void (float)"),
            "another return type": invoke.replace("<void ()", "<bool ()"),
            "another class": invoke.replace("::WaveformRecorder::set_state", "::WaveformView::set_state"),
            "text before the wrapper": "vellum::view::Knob::paint() " + invoke,
            "the wrapper as an argument": f"std::vector<{invoke[:invoke.index('::_M_')]} >::clear()",
            "text after the wrapper": invoke + "::operator()",
            "another member": invoke.replace("_M_invoke(std::_Any_data const&)", "_M_clone()"),
            "another clone": invoke + " [clone .part.0]",
            "text after the cold part": invoke + " [clone .cold]::operator()",
            "the cold part of another method": invoke.replace("::set_state(", "::set_level(") + " [clone .cold]",
            "another member signature": self.RECORDER_MANAGER.replace(", std::_Manager_operation", ""),
        }
        self.assertEqual(self.report(invoke)["audio"], [])
        for change, name in refused.items():
            with self.subTest(change=change):
                self.assertNotEqual(name, invoke)
                report = self.report(name)
                self.assertEqual({*report["audio"], *report["forward"]}, {f"provider: {name}"})
                self.assertEqual(report["debts"]["view-core-waveform-recorder"], [])

    # What DbgHelp undecorates from the type descriptors of a Windows provider.
    MSVC_RECORDER = ("typeinfo for std::_Func_impl_no_alloc<`vellum::view::WaveformRecorder::set_state("
                     "vellum::view::WaveformRecorder::State, vellum::view::Notify)'::`13'::<lambda_1>, void>")
    MSVC_LEVEL = "typeinfo for const vellum::view::LevelDisplay"

    def test_the_msvc_type_descriptors_are_the_same_debts(self) -> None:
        for debt, name in (("view-core-waveform-recorder", self.MSVC_RECORDER),
                           ("view-core-level-display", self.MSVC_LEVEL)):
            for spelled_name in (name, name.replace("vellum::", "pulp::")):
                with self.subTest(name=spelled_name):
                    report = self.report(spelled_name)
                    self.assertEqual(report["audio"], [])
                    self.assertEqual(report["debts"][debt], [f"provider: {spelled_name}"])

    def test_any_other_msvc_type_descriptor_fails(self) -> None:
        recorder, level = self.MSVC_RECORDER, self.MSVC_LEVEL
        for change, name in {
            "another method": recorder.replace("::set_state(", "::set_level("),
            "another overload": recorder.replace(", vellum::view::Notify)", ")"),
            "another closure of the method": recorder.replace("<lambda_1>", "<lambda_2>"),
            "another return type": recorder.replace(", void>", ", bool>"),
            "a callable with an argument": recorder.replace(", void>", ", void, float>"),
            "another class": recorder.replace("::WaveformRecorder::set_state", "::WaveformView::set_state"),
            "another wrapper": recorder.replace("_Func_impl_no_alloc", "vector"),
            "text after the wrapper": recorder + "::operator()",
            "another audio class": level.replace("LevelDisplay", "Meter"),
            "a const of another declared debt": level.replace("LevelDisplay", "WaveformRecorder"),
            "a member of the const type": level + "::Segment",
            "a const that is not a type descriptor": level.removeprefix("typeinfo for "),
        }.items():
            with self.subTest(change=change):
                self.assertNotIn(name, (recorder, level))
                report = self.report(name)
                self.assertEqual({*report["audio"], *report["forward"]}, {f"provider: {name}"})

    def test_floor_symbol_fails_even_when_a_debt_names_it(self) -> None:
        floor = vi.ViewAudioFloor({"pulp::view::LevelDisplay::~LevelDisplay()"})
        report = self.report("pulp::view::LevelDisplay::~LevelDisplay()", floor=floor)
        self.assertEqual(report["audio"], ["provider: pulp::view::LevelDisplay::~LevelDisplay()"])
        self.assertEqual(report["debts"]["view-core-level-display"], [])

    def test_forward_declaration_passes_only_under_its_debt(self) -> None:
        bind = ("pulp::view::NativeImportBindingContext::bind_meter(pulp::view::Meter&, "
                "pulp::view::NativeImportMeterBindingDescriptor const&)")
        report = self.report(bind, "pulp::view::Meter::~Meter()")
        self.assertEqual(report["forward"], ["provider: pulp::view::Meter::~Meter()"])
        self.assertEqual(report["debts"]["design-import-deprecated-bind-virtuals"], [f"provider: {bind}"])

    def test_every_debt_is_declared_for_phase_6_against_a_landed_file(self) -> None:
        repo = HERE.parents[1]
        for debt, entry in vi.NAME_DEBTS.items():
            with self.subTest(debt=debt):
                self.assertEqual(set(entry), {"rules", "pattern", "file", "owner"})
                self.assertEqual(entry["owner"], "Phase 6")
                self.assertTrue(set(entry["rules"]) <= {"no-audio-symbols", "name-only-forward-declarations"})
                # The debts name Pulp's paths; after the transfer the file is
                # in framework/, under the renamed include root.
                landed = (repo / "framework" / entry["file"].replace("/include/pulp/", "/include/vellum/")
                          if (repo / "framework").is_dir() else repo / "mirror" / entry["file"])
                self.assertTrue(landed.is_file(), entry["file"])


class VendoredRttiOwnershipTest(unittest.TestCase):
    """rtti_ownership.py is Pulp's file byte for byte."""

    def setUp(self) -> None:
        self.pin = json.loads((HERE / "rtti_ownership.pin.json").read_text(encoding="utf-8"))
        self.vendored = HERE / "rtti_ownership.py"

    def test_the_vendored_file_matches_its_pin(self) -> None:
        data = self.vendored.read_bytes()
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        self.assertEqual(blob, self.pin["git_blob"])
        self.assertEqual(self.pin["vendored_path"], "tools/mirror/rtti_ownership.py")
        self.assertEqual(self.pin["pulp_path"], "tools/scripts/rtti_ownership.py")
        self.assertRegex(self.pin["pulp_commit"], r"^([0-9a-f]{64}|[0-9a-f]{40})$")

    def test_the_vendored_file_matches_pulp_when_a_checkout_is_given(self) -> None:
        root = os.environ.get("VELLUM_PULP_ROOT")
        if not root:
            self.skipTest("VELLUM_PULP_ROOT not set")
        pulp = subprocess.run(["git", "-C", root, "show",
                               f"{self.pin['pulp_commit']}:{self.pin['pulp_path']}"],
                              capture_output=True, check=True).stdout
        self.assertEqual(pulp, self.vendored.read_bytes())


class FloorAgreementTest(unittest.TestCase):
    """The stand-in rule covers every symbol Pulp's floor attributes to view-audio.

    The fixture is the floor's defined set for a real pulp-view-audio archive.
    """

    def setUp(self) -> None:
        fixture = HERE / "fixtures/view-audio-floor.txt"
        self.floor = [line for line in fixture.read_text(encoding="utf-8").splitlines()
                      if line and not line.startswith("#")]

    def test_fixture_is_a_real_floor(self) -> None:
        owned = [name for name in self.floor if vi.VIEW_AUDIO_OWNED.search(name)]
        self.assertGreater(len(owned), 300)
        self.assertTrue(any("register_audio_widgets" in name for name in owned))

    def test_stand_in_flags_every_owned_floor_symbol(self) -> None:
        owned = [name for name in self.floor if vi.VIEW_AUDIO_OWNED.search(name)]
        flagged, _ = vi.symbol_findings({"image": owned}, view_unit_packaged=False)
        self.assertEqual(len(flagged), len(owned))

    def test_a_renamed_floor_symbol_is_still_caught(self) -> None:
        # The archive spells pulp; the package may spell either root. Every
        # owned floor symbol respelled to each root must still be a floor hit.
        floor = {name for name in self.floor if vi.ARCHIVE_VIEW_AUDIO_OWNED.search(name)}
        self.assertGreater(len(floor), 300)
        for root in vi.MIRROR_ROOTS["namespace"]:
            respelled = [re.sub(r"\bpulp::", f"{root}::", name) for name in sorted(floor)]
            with self.subTest(root=root):
                flagged, _ = vi.symbol_findings({"image": respelled}, view_unit_packaged=True, floor=floor)
                self.assertEqual(len(flagged), len(respelled))
                stand_in, _ = vi.symbol_findings({"image": respelled}, view_unit_packaged=False)
                self.assertEqual(len(stand_in), len(respelled))
        # The planted renamed Meter, the case an intersection by spelling misses.
        planted = "vellum::view::Meter::clear_level_fill()"
        self.assertIn("pulp::view::Meter::clear_level_fill()", floor)
        self.assertNotIn(planted, floor)
        flagged, _ = vi.symbol_findings({"image": [planted]}, view_unit_packaged=True, floor=floor)
        self.assertEqual(flagged, [f"image: {planted}"])

    def test_floor_rule_ignores_shared_inline_definitions(self) -> None:
        shared = [name for name in self.floor if not vi.VIEW_AUDIO_OWNED.search(name)]
        self.assertTrue(any("pulp::canvas::" in name for name in shared))
        floor = {name for name in self.floor if vi.VIEW_AUDIO_OWNED.search(name)}
        flagged, _ = vi.symbol_findings({"image": shared}, view_unit_packaged=True, floor=floor)
        self.assertEqual(flagged, [f"image: {name}" for name in shared if vi.AUDIO_SYMBOL.search(name)])


    def test_depfile_and_ninja_listing_parse(self) -> None:
        self.assertEqual(vi.depfile_includes("a.o: a.cpp \\\n /x/b.hpp /x/c\\ d.hpp\n"),
                         ["a.cpp", "/x/b.hpp", "/x/c d.hpp"])
        listing = "a.o: #deps 2, deps mtime 1 (VALID)\n    a.cpp\n    /x/b.hpp\n\n"
        self.assertEqual(vi.ninja_deps(listing), {"a.o": ["a.cpp", "/x/b.hpp"]})
        with self.assertRaises(vi.EvidenceError):
            vi.ninja_deps("a.o: #deps 2, deps mtime 1 (STALE)\n    a.cpp\n")


class DemanglerTest(unittest.TestCase):
    """Image symbols go through the vendored rtti_ownership demangler."""

    def test_mach_o_and_elf_spellings_both_demangle(self) -> None:
        if not (vi.shutil.which("c++filt") or vi.shutil.which("llvm-cxxfilt")):
            self.skipTest("needs c++filt")
        mach_o, elf = "__ZN4pulp6canvas5Color8from_hsvENS0_3HSVEf", "_ZN4pulp6canvas5Color8from_hsvENS0_3HSVEf"
        out = vi.demangle([mach_o, elf, "_main"])
        self.assertTrue(out[0].startswith("pulp::canvas::Color::from_hsv("), out)
        self.assertTrue(out[1].startswith("pulp::canvas::Color::from_hsv("), out)
        self.assertEqual(len(out), 3)

    def test_a_demangler_that_fails_its_control_is_refused(self) -> None:
        with mock.patch.object(vi.rtti_ownership, "demangle",
                               side_effect=vi.rtti_ownership.DemangleError("control not demangled")):
            with self.assertRaisesRegex(vi.EvidenceError, "cannot demangle"):
                vi.demangle(["__ZN4pulp1xEv"])


@unittest.skipUnless(sys.platform == "darwin" and all(shutil.which(tool) for tool in ("clang", "lipo", "nm")),
                     "requires Apple object tools")
class UniversalImageTest(unittest.TestCase):
    """Apple's nm reads only the host's slice, so every slice must be named."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def image(self, planted: str) -> Path:
        slices = []
        for arch in ("arm64", "x86_64"):
            source = self.root / f"{arch}.c"
            source.write_text("int shared(void) { return 1; }\n" + (f"int only_{arch}(void);\n"
                              f"int uses(void) {{ return only_{arch}(); }}\n" if arch == planted else "")
                              + ("int planted(void) { return 2; }\n" if arch == planted else ""))
            slices.append(self.root / f"{arch}.dylib")
            subprocess.run(["clang", "-arch", arch, "-dynamiclib", "-undefined", "dynamic_lookup",
                            "-o", str(slices[-1]), str(source)], check=True)
        output = self.root / f"universal-{planted}.dylib"
        subprocess.run(["lipo", "-create", *map(str, slices), "-output", str(output)], check=True)
        return output

    def test_a_symbol_in_either_slice_is_read(self) -> None:
        for arch in ("arm64", "x86_64"):
            with self.subTest(arch=arch):
                symbols = vi.image_symbols(self.image(arch))
                self.assertIn("_planted", symbols)
                self.assertIn(f"_only_{arch}", symbols)
                self.assertEqual(symbols.count("_shared"), 1)

    def test_a_definition_missing_from_either_slice_does_not_count(self) -> None:
        for arch in ("arm64", "x86_64"):
            with self.subTest(arch=arch):
                defined = vi.image_defined_symbols(self.image(arch))
                self.assertIn("_shared", defined)
                self.assertNotIn("_planted", defined)

    def test_a_single_architecture_image_reads_as_before(self) -> None:
        self.image("x86_64")
        thin = self.root / "x86_64.dylib"
        self.assertEqual(vi.slice_flags(thin), [[]])
        self.assertIn("_planted", vi.image_defined_symbols(thin))
        self.assertNotIn("_only_x86_64", vi.image_defined_symbols(thin))


@unittest.skipUnless(sys.platform == "darwin" and all(shutil.which(tool) for tool in ("ar", "clang", "ld", "nm", "otool")),
                     "requires Apple object tools")
class ObjectToolsTest(unittest.TestCase):
    """The same rules on what Apple's tools really print."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def compile(self, name: str, source: str, platform: str = "ios16.0") -> Path:
        output = self.root / name
        subprocess.run(["clang", "-target", f"arm64-apple-{platform}", "-Wno-incompatible-sysroot", "-ffreestanding", "-x", "c", "-c", "-",
                        "-o", str(output)], input=source, text=True, check=True)
        return output

    def archive(self, *members: Path) -> Path:
        output = self.root / "library.a"
        output.unlink(missing_ok=True)
        subprocess.run(["ar", "rcs", str(output), *map(str, members)], check=True)
        return output

    def test_a_function_the_prelink_made_local_is_not_an_export(self) -> None:
        member = self.compile("a.o", "int kept(void) { return 1; }\nint localized(void) { return 2; }\n")
        self.assertEqual({"_kept", "_localized"}, set(vi.image_defined_symbols(self.archive(member))))
        prelinked = self.root / "prelinked.o"
        subprocess.run(["ld", "-r", "-arch", "arm64", "-platform_version", "ios", "16.0", "16.0",
                        "-exported_symbol", "_kept", str(member), "-o", str(prelinked)], check=True)
        archive = self.archive(prelinked)
        self.assertEqual(["_kept"], vi.image_defined_symbols(archive))
        self.assertIn("_localized", vi.image_symbols(archive))
        self.assertNotIn("prelinked.o:", vi.image_symbols(archive))

    def test_a_member_for_another_sdk_is_found_behind_any_name(self) -> None:
        source = "int {}(void) {{ return 1; }}\n"
        last = self.compile("last.o", source.format("last"))
        vi.check_image_target(self.archive(self.compile("first(1).o", source.format("first")), last), "ios-device-arm64")
        wrong = self.compile("first(1).o", source.format("first"), "ios16.0-simulator")
        for members in ((wrong, last), (last, wrong)):
            with self.subTest(first=members[0].name), self.assertRaisesRegex(vi.EvidenceError, "is not built for"):
                vi.check_image_target(self.archive(*members), "ios-device-arm64")
        text = self.root / "notes.txt"
        text.write_text("not an object\n")
        subprocess.run(["ar", "rcS", str(self.root / "mixed.a"), str(last), str(text)], check=True)
        with self.assertRaisesRegex(vi.EvidenceError, "did not list every member"):
            vi.check_image_target(self.root / "mixed.a", "ios-device-arm64")


class VerifyTest(unittest.TestCase):
    """End to end over a planted package and consumer, with symbols injected."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.prefix = root / "prefix"
        self.build = root / "build"
        mirror = self.prefix / "mirror"
        (mirror / "lib/cmake/VellumMirror").mkdir(parents=True)
        (mirror / "lib/cmake/VellumMirror/VellumMirrorTargets.cmake").write_text(
            'INTERFACE_COMPILE_DEFINITIONS "PULP_HAS_SKIA=1"\n')
        (mirror / "lib/libvellum-mirror-canvas.dylib").write_bytes(b"\0")
        self.provider = self.prefix / "lib/libvellum-skia-dawn-provider.dylib"
        self.provider.parent.mkdir(parents=True, exist_ok=True)
        self.provider.write_bytes(b"\0")
        (mirror / "include/pulp/canvas").mkdir(parents=True)
        (mirror / "include/pulp/canvas/canvas.hpp").write_text("#pragma once\n")
        (mirror / "share/provenance").mkdir(parents=True)
        (mirror / "share/provenance/receipt.json").write_text(json.dumps({
            "export_id": "x", "units": [{"name": "foundation"}, {"name": "canvas"}],
            "files": [{"pulp_path": "core/canvas/src/canvas.cpp"}, {"pulp_path": "core/runtime/src/log.cpp"}]}))
        self.build.mkdir()
        (self.build / "compile_commands.json").write_text(json.dumps([
            {"file": "main.cpp", "command": "c++ -DPULP_HAS_SKIA=1 -c main.cpp"}]))
        (self.build / "main.cpp.o.d").write_text(
            f"main.cpp.o: main.cpp {mirror}/include/pulp/canvas/canvas.hpp\n")
        self.image = self.build / "consumer"
        self.image.write_bytes(b"\0")
        host_exports = [
            "pulp::view::PluginViewHost::create(pulp::view::View&, pulp::view::PluginViewHost::Size)",
            "pulp::view::PluginViewHost::create(pulp::view::View&, pulp::view::PluginViewHost::Options const&)",
            "pulp::view::PluginViewHost::set_factory()",
            "pulp::view::PluginViewHost::clear_factory()",
            "pulp::view::PluginViewHost::has_factory()",
            "pulp::view::register_platform_plugin_view_host()",
        ]
        self.undefined: dict[Path, set[str]] = {}
        self.symbols = {self.image: CLEAN_SYMBOLS["consumer"],
                        mirror / "lib/libvellum-mirror-canvas.dylib": CLEAN_SYMBOLS["libvellum-mirror-canvas.dylib"],
                        self.provider: ["SkFont::setSize(float)", *host_exports]}

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def run_verify(self, floor: set[str] | None = None,
                   install_libdir: str = "lib") -> dict:
        with mock.patch.object(vi, "image_symbols", side_effect=lambda path: self.symbols[path]), \
                mock.patch.object(vi, "image_defined_symbols",
                                  side_effect=lambda path: [s for s in self.symbols[path]
                                                            if s not in self.undefined.get(path, ())]), \
                mock.patch.object(vi, "view_audio_floor", side_effect=lambda archive: floor):
            return vi.verify(self.prefix, self.build, self.image,
                             Path("libpulp-view-audio.a") if floor is not None else None,
                             install_libdir)

    def test_a_packaged_plugin_view_host_export_is_required(self) -> None:
        clean = self.run_verify()
        self.assertTrue(clean["checks"]["plugin-view-host-exports"])
        self.assertEqual(clean["name_debts"]["view-core-plugin-view-host-declarations"]["matched"], 0)
        reference = "pulp::view::PluginViewHost::create(pulp::view::View&, pulp::view::Size)"
        self.symbols[self.provider] = [*self.symbols[self.provider], reference]
        proof = self.run_verify()
        # A PluginViewHost symbol that is not one of the exports is judged like
        # any other view symbol, not skipped.
        self.assertFalse(proof["inert"])
        self.assertFalse(proof["checks"]["no-audio-symbols"])
        self.assertTrue(proof["checks"]["plugin-view-host-exports"])
        self.assertEqual(proof["name_debts"]["view-core-plugin-view-host-declarations"]["matched"], 1)

    def test_missing_plugin_view_host_exports_are_not_inert(self) -> None:
        exports = self.symbols[self.provider][1:]
        for index, dropped in enumerate(exports):
            with self.subTest(dropped=dropped):
                self.symbols[self.provider] = ["SkFont::setSize(float)",
                                               *exports[:index], *exports[index + 1:]]
                proof = self.run_verify()
                self.assertFalse(proof["checks"]["plugin-view-host-exports"])
                self.assertFalse(proof["inert"])
        self.symbols[self.provider] = ["SkFont::setSize(float)"]
        self.assertFalse(self.run_verify()["inert"])

    def test_a_duplicated_export_does_not_stand_in_for_a_missing_one(self) -> None:
        exports = self.symbols[self.provider][1:]
        self.symbols[self.provider] = ["SkFont::setSize(float)", *exports[:-1], exports[0]]
        self.assertFalse(self.run_verify()["checks"]["plugin-view-host-exports"])

    def test_cold_split_outlines_of_the_exports_stay_exports(self) -> None:
        options = "pulp::view::PluginViewHost::create(pulp::view::View&, pulp::view::PluginViewHost::Options const&)"
        size = "pulp::view::PluginViewHost::create(pulp::view::View&, pulp::view::PluginViewHost::Size)"
        self.symbols[self.provider] = [*self.symbols[self.provider],
                                       f"{options} (.cold.1)", f"{options} (.cold.2)",
                                       f"{size} (.cold.1)",
                                       f"{options} [clone .cold]", f"{size} [clone .cold.3]"]
        proof = self.run_verify()
        self.assertTrue(proof["checks"]["no-pulp-kept-references"])
        self.assertTrue(proof["checks"]["plugin-view-host-exports"])

    def test_the_cold_part_of_anything_else_is_not_an_export(self) -> None:
        other = "pulp::view::PluginViewHost::create(pulp::view::View&, pulp::view::Size)"
        options = "pulp::view::PluginViewHost::create(pulp::view::View&, pulp::view::PluginViewHost::Options const&)"
        exports = self.symbols[self.provider]
        for name in (f"{other} [clone .cold]", f"{options} [clone .part.0]", f"{options} [clone .cold]::x"):
            with self.subTest(name=name):
                self.symbols[self.provider] = [*exports, name]
                self.assertFalse(self.run_verify()["checks"]["no-pulp-kept-references"])

    def test_a_cold_part_does_not_stand_in_for_its_function(self) -> None:
        exports = self.symbols[self.provider]
        for part in ("(.cold.1)", "[clone .cold]"):
            for missing in [name for name in exports if "PluginViewHost" in name]:
                with self.subTest(part=part, missing=missing):
                    self.symbols[self.provider] = [f"{name} {part}" if name == missing else name for name in exports]
                    self.assertFalse(self.run_verify()["checks"]["plugin-view-host-exports"])

    def test_other_plugin_view_host_audio_symbols_are_still_judged(self) -> None:
        self.symbols[self.provider] = [*self.symbols[self.provider],
                                       "pulp::view::PluginViewHost::WaveformView::paint()"]
        self.assertFalse(self.run_verify()["inert"])

    FLOOR = {"pulp::view::Meter::~Meter()"}

    def test_a_non_export_host_reference_fails_under_a_floor(self) -> None:
        reference = "pulp::view::PluginViewHost::create(pulp::view::View&, pulp::view::Size)"
        self.symbols[self.provider] = [*self.symbols[self.provider], reference]
        proof = self.run_verify(floor=self.FLOOR)
        self.assertFalse(proof["checks"]["no-pulp-kept-references"])
        self.assertFalse(proof["inert"])
        self.assertTrue(self.run_verify(floor=self.FLOOR)["checks"]["plugin-view-host-exports"])

    def test_host_nested_audio_symbols_fail_under_a_floor(self) -> None:
        self.symbols[self.provider] = [*self.symbols[self.provider],
                                       "pulp::view::PluginViewHost::WaveformView::paint()"]
        proof = self.run_verify(floor=self.FLOOR)
        self.assertFalse(proof["checks"]["no-audio-symbols"])
        self.assertFalse(proof["inert"])

    def test_exports_that_are_only_referenced_are_not_provided(self) -> None:
        self.undefined[self.provider] = set(self.symbols[self.provider][1:])
        proof = self.run_verify()
        self.assertFalse(proof["checks"]["plugin-view-host-exports"])
        self.assertFalse(proof["inert"])
        self.undefined[self.provider] = {self.symbols[self.provider][1]}
        self.assertFalse(self.run_verify()["checks"]["plugin-view-host-exports"])

    def test_the_consumer_may_reference_plugin_view_host(self) -> None:
        reference = "pulp::view::register_platform_plugin_view_host()"
        self.symbols[self.image] = [*self.symbols[self.image], reference]
        self.assertTrue(self.run_verify()["checks"]["plugin-view-host-exports"])

    def test_clean_package_is_inert_and_records_debt_absence(self) -> None:
        proof = self.run_verify()
        self.assertTrue(proof["inert"], proof["findings"])
        self.assertFalse(proof["debts"]["vellum-header-audio-widgets-include"]["header_in_package"])

    def test_planted_guard_definition_is_not_inert(self) -> None:
        (self.build / "compile_commands.json").write_text(json.dumps([
            {"file": "main.cpp", "command": f"c++ -D{GUARD}=1 -c main.cpp"}]))
        self.assertFalse(self.run_verify()["checks"]["no-widgets-gate-definition"])

    def test_planted_audio_include_is_not_inert(self) -> None:
        depfile = self.build / "main.cpp.o.d"
        depfile.write_text(depfile.read_text().rstrip() + " /x/pulp/view/audio_widgets.hpp\n")
        self.assertFalse(self.run_verify()["checks"]["no-audio-headers"])

    def test_view_core_midi_learn_menu_is_inert(self) -> None:
        header = self.prefix / "mirror/include/vellum/view/midi_learn_menu.hpp"
        header.parent.mkdir(parents=True)
        header.write_text("#pragma once\n")
        depfile = self.build / "main.cpp.o.d"
        depfile.write_text(f"main.cpp.o: main.cpp {header}\n")
        proof = self.run_verify(floor=self.FLOOR)
        self.assertTrue(proof["checks"]["no-audio-headers"], proof["findings"])

    def test_planted_audio_symbol_is_not_inert(self) -> None:
        self.symbols[self.image] = self.symbols[self.image] + ["pulp::view::WaveformView::paint()"]
        proof = self.run_verify()
        self.assertFalse(proof["checks"]["no-audio-symbols"])
        self.assertFalse(proof["checks"]["name-only-forward-declarations"])

    def test_provider_owned_audio_symbol_is_not_inert(self) -> None:
        self.symbols[self.provider].append("pulp::view::WaveformView::paint()")
        proof = self.run_verify()
        self.assertFalse(proof["checks"]["no-audio-symbols"])
        self.assertFalse(proof["checks"]["name-only-forward-declarations"])

    def test_distinct_images_with_the_same_basename_are_refused(self) -> None:
        self.assertTrue(self.run_verify()["inert"])
        duplicate = self.prefix / "mirror/lib" / self.provider.name
        duplicate.write_bytes(b"\0")
        self.symbols[duplicate] = ["pulp::view::WaveformView::paint()"]
        with self.assertRaisesRegex(vi.EvidenceError, "duplicate image basenames"):
            self.run_verify()

    def test_nested_install_library_directory_is_scanned(self) -> None:
        nested_provider = self.prefix / "lib/vellum/libvellum-skia-dawn-provider.dylib"
        nested_provider.parent.mkdir(parents=True)
        nested_provider.write_bytes(b"\0")
        self.provider.unlink()
        self.symbols[nested_provider] = ["pulp::view::WaveformView::paint()"]
        proof = self.run_verify(install_libdir="lib/vellum")
        self.assertFalse(proof["checks"]["no-audio-symbols"])

    def test_a_so_provider_is_scanned(self) -> None:
        so_provider = self.provider.with_suffix(".so")
        so_provider.write_bytes(b"\0")
        self.provider.unlink()
        self.symbols[so_provider] = ["pulp::view::WaveformView::paint()"]
        proof = self.run_verify()
        self.assertFalse(proof["checks"]["no-audio-symbols"])

    def plant_debt_headers(self) -> list[Path]:
        include = self.prefix / "mirror/include/pulp/view"
        include.mkdir(parents=True)
        widgets = include / "widgets.hpp"
        widgets.write_text(
            f"#pragma once\n#if defined({GUARD})\n#include <pulp/view/audio_widgets.hpp>\n#endif\n")
        design = include / "design_import.hpp"
        design.write_text("#pragma once\nnamespace pulp::view {\nclass Meter;\nclass WaveformView;\n}\n")
        receipt = self.prefix / "mirror/share/provenance/receipt.json"
        data = json.loads(receipt.read_text())
        data["units"].append({"name": "view-core"})
        data["files"].append({"pulp_path": "core/view/include/pulp/view/widgets.hpp"})
        receipt.write_text(json.dumps(data))
        return [widgets, design]

    def test_shipped_debt_header_no_consumer_compiled_is_refused(self) -> None:
        self.plant_debt_headers()
        with self.assertRaises(vi.EvidenceError) as caught:
            self.run_verify()
        self.assertIn("no consumer translation unit compiled it", str(caught.exception))

    def test_shipped_debt_headers_compiled_by_the_consumer_are_judged(self) -> None:
        headers = self.plant_debt_headers()
        depfile = self.build / "probe.cpp.o.d"
        depfile.write_text("probe.cpp.o: probe.cpp " + " ".join(str(h) for h in headers) + "\n")
        commands = json.loads((self.build / "compile_commands.json").read_text())
        commands.append({"file": "probe.cpp", "command": "c++ -c probe.cpp"})
        (self.build / "compile_commands.json").write_text(json.dumps(commands))
        proof = self.run_verify(floor={"pulp::view::Meter::~Meter()"})
        self.assertTrue(proof["inert"], proof["findings"])
        self.assertEqual(proof["symbol_rule"], "view_audio_symbol_floor")
        self.assertEqual(proof["debts"]["vellum-header-audio-widgets-include"]["compiled_by"], ["probe.cpp.o.d"])

    def test_debt_probe_includes_every_shipped_debt_header(self) -> None:
        output = Path(self.temporary.name) / "probe.cpp"
        self.assertEqual(vi.write_debt_probe(self.prefix, output), [])
        self.assertNotIn("#include", output.read_text())
        self.plant_debt_headers()
        included = vi.write_debt_probe(self.prefix, output)
        self.assertEqual(included, sorted(vi.DEBTS.values()))
        for header in vi.DEBTS.values():
            self.assertIn(f"#include <{header}>", output.read_text())

    def set_receipt(self, **fields) -> None:
        receipt = self.prefix / "mirror/share/provenance/receipt.json"
        data = json.loads(receipt.read_text())
        data.update(fields)
        receipt.write_text(json.dumps(data))

    def test_view_source_is_read_from_file_rows_not_unit_names(self) -> None:
        # A unit that ships core/view source needs the floor whatever it is called.
        self.set_receipt(units=[{"name": "foundation"}, {"name": "ui-kit"}],
                         files=[{"pulp_path": "core/canvas/src/canvas.cpp"},
                                {"pulp_path": "core/view/src/view.cpp"}])
        with self.assertRaises(vi.EvidenceError) as caught:
            self.run_verify()
        self.assertIn("needs the pulp-view-audio archive", str(caught.exception))
        # A unit merely named for views, shipping no view source, does not.
        self.set_receipt(units=[{"name": "view-free-canvas"}],
                         files=[{"pulp_path": "core/canvas/src/canvas.cpp"}])
        self.assertTrue(self.run_verify()["inert"])

    def test_receipt_without_file_rows_is_refused(self) -> None:
        self.set_receipt(files=[])
        with self.assertRaises(vi.EvidenceError):
            self.run_verify()

    def test_shared_and_static_libraries_on_every_platform_are_read(self) -> None:
        lib = self.prefix / "mirror/lib"
        (lib / "libvellum-mirror-canvas.dylib").unlink()
        del self.symbols[lib / "libvellum-mirror-canvas.dylib"]
        for name in ("libvellum-mirror-canvas.so", "libvellum-mirror-runtime.a",
                     "vellum-mirror-events.dll", "libvellum-mirror-text.so.1"):
            (lib / name).write_bytes(b"\0")
            self.symbols[lib / name] = CLEAN_SYMBOLS["libvellum-mirror-canvas.dylib"]
        self.assertTrue(self.run_verify()["inert"])
        for name in ("libvellum-mirror-runtime.a", "vellum-mirror-events.dll", "libvellum-mirror-text.so.1"):
            with self.subTest(library=name):
                saved = self.symbols[lib / name]
                self.symbols[lib / name] = saved + ["pulp::view::Meter::paint()"]
                self.assertFalse(self.run_verify()["checks"]["no-audio-symbols"])
                self.symbols[lib / name] = saved

    def test_evidence_that_read_nothing_is_refused(self) -> None:
        (self.build / "main.cpp.o.d").unlink()
        with self.assertRaises(vi.EvidenceError):
            self.run_verify()

    def test_consumer_that_never_used_the_package_is_refused(self) -> None:
        (self.build / "main.cpp.o.d").write_text("main.cpp.o: main.cpp /usr/include/stdio.h\n")
        with self.assertRaises(vi.EvidenceError):
            self.run_verify()

    def test_image_without_packaged_symbols_is_refused(self) -> None:
        self.symbols[self.image] = ["_main"]
        with self.assertRaises(vi.EvidenceError):
            self.run_verify()


@unittest.skipUnless(sys.platform == "darwin" and all(shutil.which(tool) for tool in ("clang", "lipo", "nm")),
                     "requires Apple object tools")
class UniversalVerifyTest(unittest.TestCase):
    """The whole proof over real universal images, with no symbol injected."""

    setUp = VerifyTest.setUp
    tearDown = VerifyTest.tearDown
    ARCHITECTURES = ("arm64", "x86_64")
    CANVAS = "namespace pulp::canvas { void shape() {} }\n"
    PROVIDER = """
namespace pulp::view {
struct View;
struct PluginViewHost {
    struct Size {};
    struct Options {};
    static void create(View&, Size);
    static void create(View&, Options const&);
    static void set_factory();
    static void clear_factory();
    static void has_factory();
};
void PluginViewHost::create(View&, Size) {}
void PluginViewHost::create(View&, Options const&) {}
void PluginViewHost::set_factory() {}
void PluginViewHost::clear_factory() {}
void PluginViewHost::has_factory() {}
#ifndef DROP_EXPORT
void register_platform_plugin_view_host() {}
#endif
#ifdef PLANT_AUDIO
struct WaveformView { void paint(); };
void WaveformView::paint() {}
#endif
}
"""

    def build_universal(self, output: Path, source: str, define: str = "", only: str = "") -> None:
        """Compile `source` for both architectures, with `define` set for `only`."""
        slices = []
        for arch in self.ARCHITECTURES:
            slices.append(self.build / f"{output.name}.{arch}")
            subprocess.run(["clang", "-x", "c++", "-std=c++17", "-arch", arch, "-dynamiclib",
                            *([f"-D{define}"] if arch == only else []), "-o", str(slices[-1]), "-"],
                           input=source, text=True, check=True)
        subprocess.run(["lipo", "-create", *map(str, slices), "-output", str(output)], check=True)

    def proof(self, define: str = "", only: str = "") -> dict:
        self.build_universal(self.image, self.CANVAS)
        self.build_universal(self.prefix / "mirror/lib/libvellum-mirror-canvas.dylib", self.CANVAS)
        self.build_universal(self.provider, self.PROVIDER, define, only)
        return vi.verify(self.prefix, self.build, self.image, None)

    def test_a_clean_universal_package_is_inert(self) -> None:
        proof = self.proof()
        self.assertTrue(proof["inert"], proof["findings"])

    def test_a_forbidden_symbol_in_one_slice_is_not_inert(self) -> None:
        for arch in self.ARCHITECTURES:
            with self.subTest(arch=arch):
                proof = self.proof("PLANT_AUDIO", arch)
                self.assertFalse(proof["checks"]["no-audio-symbols"])
                self.assertFalse(proof["inert"])
                self.assertIn("pulp::view::WaveformView::paint()", str(proof["findings"]["no-audio-symbols"]))
                self.assertTrue(proof["checks"]["plugin-view-host-exports"])

    def test_a_host_export_missing_from_one_slice_is_not_inert(self) -> None:
        for arch in self.ARCHITECTURES:
            with self.subTest(arch=arch):
                proof = self.proof("DROP_EXPORT", arch)
                self.assertFalse(proof["checks"]["plugin-view-host-exports"])
                self.assertFalse(proof["inert"])
                self.assertTrue(proof["checks"]["no-audio-symbols"])


def spelled(names: tuple[str, ...]):
    """The checker after the one-line rename edit: MIRROR_ROOTS set to `names`."""
    source = (HERE / "verify_mirror_inertness.py").read_text(encoding="utf-8")
    line = 'MIRROR_ROOTS = {"namespace": ("pulp", "vellum"), "include": ("pulp", "vellum")}\n'
    assert source.count(line) == 1, "MIRROR_ROOTS is no longer the one-line literal this test edits"
    roots = repr(tuple(names))
    module = type(sys)("verify_mirror_inertness_spelled")
    module.__file__ = str(HERE / "verify_mirror_inertness.py")
    code = source.replace(line, f'MIRROR_ROOTS = {{"namespace": {roots}, "include": {roots}}}\n')
    exec(compile(code, module.__file__, "exec"), module.__dict__)
    return module


# Text each root-spelled rule must match, with @namespace@ and @include@
# standing for a root spelling. Keyed by module pattern name or debt id.
ROOT_CONTROLS = {
    "AUDIO_HEADER": ["sdk/mirror/include/@include@/view/audio_widgets.hpp", "include/@include@/view/meter.hpp"],
    "VIEW_HEADER": ["sdk/mirror/include/@include@/view/view.hpp"],
    "AUDIO_SYMBOL": ["@namespace@::view::Meter::paint(Canvas&)"],
    "FORWARD_DECLARED": ["@namespace@::view::WaveformView::~WaveformView()"],
    "VIEW_SYMBOL": ["@namespace@::view::View::layout()"],
    "VIEW_AUDIO_OWNED": ["@namespace@::signal::Biquad::process(float)"],
    "_ROOT_QUALIFIER": ["@namespace@::canvas::Canvas"],
    "PACKAGE_INCLUDE": ["/opt/sdk/mirror/include/@include@/canvas/canvas.hpp"],
    "PACKAGE_SYMBOL": ["@namespace@::canvas::Canvas::save()"],
    "view-core-level-display": ["typeinfo for @namespace@::view::LevelDisplay"],
    "view-core-waveform-recorder": [
        "@namespace@::view::WaveformRecorder::start()",
        "std::_Function_handler<void (), @namespace@::view::WaveformRecorder::set_state("
        "@namespace@::view::WaveformRecorder::State, @namespace@::view::Notify)::{lambda()#1}>::"
        "_M_invoke(std::_Any_data const&)"],
    "view-core-paint-waveform": ["@namespace@::view::painters::paint_waveform(Canvas&)"],
    "design-import-level-display-binding": ["@namespace@::view::bind_imported_level_display(int)"],
    "design-import-deprecated-bind-virtuals": ["@namespace@::view::NativeImportBindingContext::bind_meter(int)"],
    "view-core-plugin-view-host-declarations": ["@namespace@::view::PluginViewHost::create()"],
}
SPELLINGS = (("pulp",), ("vellum",), ("pulp", "vellum"))


def instantiate(template: str, name: str) -> str:
    return template.replace("@namespace@", name).replace("@include@", name)


def root_rules(module) -> dict[str, str]:
    """Every rule the checker builds from MIRROR_ROOTS, as pattern text."""
    rules = {name: value.pattern for name, value in vars(module).items()
             if isinstance(value, re.Pattern) and name.isupper() and not name.startswith("ARCHIVE_")}
    for debts in (module.NAME_DEBTS, module.REFERENCE_DEBTS):
        rules.update({debt: entry["pattern"] for debt, entry in debts.items()})
    return rules


class MirrorRootTest(unittest.TestCase):
    """The checker's rules follow MIRROR_ROOTS, so a renamed package is still checked."""

    def test_roots_are_the_vendored_table_roots(self) -> None:
        table = json.loads((HERE.parent / "provenance/mirror_edge_patterns.json").read_text(encoding="utf-8"))
        self.assertEqual(vi.MIRROR_ROOTS, {kind: tuple(table["roots"][kind]) for kind in ("namespace", "include")})

    def test_the_rtti_demangler_controls_every_root(self) -> None:
        # The vendored demangler checks one control per root namespace; a root
        # it does not control is a spelling nothing proves it can read.
        self.assertEqual(vi.rtti_ownership.ROOT_NAMESPACES, vi.MIRROR_ROOTS["namespace"])
        self.assertEqual([control for control, _ in vi.rtti_ownership.controls()],
                         [f"__ZTIN{len(root)}{root}4rtti7ControlE" for root in vi.MIRROR_ROOTS["namespace"]])
        if not (vi.shutil.which("c++filt") or vi.shutil.which("llvm-cxxfilt")):
            self.skipTest("needs c++filt")
        for control, expected in vi.rtti_ownership.controls():
            with self.subTest(control=control):
                self.assertEqual(vi.rtti_ownership.demangle({control}), {control: expected})

    def test_every_root_spelled_rule_has_controls(self) -> None:
        self.assertEqual(set(root_rules(vi)), set(ROOT_CONTROLS))

    def test_every_control_matches_its_rule_under_every_spelling(self) -> None:
        for names in SPELLINGS:
            module = spelled(names)
            for rule, pattern in root_rules(module).items():
                templates = ROOT_CONTROLS.get(rule, [])
                with self.subTest(spelling=names, rule=rule):
                    self.assertTrue(templates, f"{rule} has no control, so nothing proves it can match")
                for template in templates:
                    for name in names:
                        text = instantiate(template, name)
                        with self.subTest(spelling=names, rule=rule, control=text):
                            self.assertTrue(re.search(pattern, text))

    def test_a_respelled_checker_spells_no_other_root(self) -> None:
        module = spelled(("vellum",))
        for rule, pattern in root_rules(module).items():
            self.assertNotIn("pulp", pattern.lower(), rule)
        self.assertEqual(module.GUARDS, ("VELLUM_VIEW_HAS_AUDIO_WIDGETS",))
        self.assertEqual(set(module.DEBTS.values()), {"vellum/view/widgets.hpp", "vellum/view/design_import.hpp"})

    def test_a_renamed_guard_and_debt_header_are_still_found(self) -> None:
        for names in SPELLINGS:
            module = spelled(names)
            for name in names:
                guard = f"{name.upper()}_VIEW_HAS_AUDIO_WIDGETS"
                with self.subTest(spelling=names, guard=guard):
                    self.assertTrue(module.compile_command_findings(
                        [{"file": "a.cpp", "command": f"c++ -D{guard}=1 -c a.cpp"}]))
                    self.assertTrue(module.package_definition_findings(
                        [("mirror/include/x/config.hpp", f"#define {guard} 1\n")]))
                with tempfile.TemporaryDirectory() as temporary, self.subTest(spelling=names, root=name):
                    prefix = Path(temporary)
                    header = prefix / "mirror/include" / name / "view/widgets.hpp"
                    header.parent.mkdir(parents=True)
                    header.write_text("#pragma once\n", encoding="utf-8")
                    shipped = module.shipped_debt_headers(prefix)
                    self.assertEqual(shipped["vellum-header-audio-widgets-include"], [header])
                    probe = prefix / "probe.cpp"
                    self.assertEqual(module.write_debt_probe(prefix, probe), [f"{name}/view/widgets.hpp"])


def pe_fixture(*, dll=True, exports=(), imports=(), delay=(), type_descriptor=None):
    """One PE32+ section containing the loader's tables and their strings."""
    data = bytearray(0x1200)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 0x80)
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", data, 0x84, 0x8664, 1, 0, 0, 0, 240, 0x2000 if dll else 0)
    optional = 0x98
    struct.pack_into("<H", data, optional, 0x20B)
    struct.pack_into("<I", data, optional + 108, 16)
    struct.pack_into("<4I", data, optional + 240 + 8, 0x1000, 0x1000, 0x1000, 0x200)
    cursor = 0x200

    def reserve(size):
        nonlocal cursor
        offset = cursor
        cursor += size
        return offset, offset + 0xe00

    def string(value):
        offset, address = reserve(len(value) + 1)
        data[offset:offset + len(value)] = value
        return address

    if exports:
        start, start_rva = reserve(40)
        count = len(exports)
        addresses, address_rva = reserve(4 * count)
        names, names_rva = reserve(4 * count)
        ordinals, ordinals_rva = reserve(2 * count)
        for index, name in enumerate(exports):
            name, forwarder = name if isinstance(name, tuple) else (name, None)
            struct.pack_into("<I", data, addresses + 4 * index, string(forwarder) if forwarder else 0x1ff0)
            struct.pack_into("<I", data, names + 4 * index, string(name))
            struct.pack_into("<H", data, ordinals + 2 * index, index)
        struct.pack_into("<6I", data, start + 16, 1, count, count, address_rva, names_rva, ordinals_rva)
        struct.pack_into("<II", data, optional + 112, start_rva, cursor - start)

    for index, entries in ((1, imports), (13, delay)):
        if not entries:
            continue
        step = 20 if index == 1 else 32
        size = step * (len(entries) + 1)
        start, start_rva = reserve(size)
        for slot, (dll_name, symbols) in enumerate(entries):
            name_rva = string(dll_name)
            thunks, thunk_rva = reserve(8 * (len(symbols) + 1))
            for i, name in enumerate(symbols):
                value = (1 << 63) | name if isinstance(name, int) else string(b"\0\0" + name)
                struct.pack_into("<Q", data, thunks + 8 * i, value)
            fields = (thunk_rva, 0, 0, name_rva, thunk_rva) if index == 1 else (
                1, name_rva, 0, thunk_rva, thunk_rva, 0, 0, 0)
            struct.pack_into("<" + "I" * len(fields), data, start + slot * step, *fields)
        struct.pack_into("<II", data, optional + 112 + 8 * index, start_rva, size)
    if type_descriptor is not None:
        string(type_descriptor)
    return bytes(data)


WINDOWS_SYMBOLS = {
    b"?probe@MirrorProof@@YAXXZ": "MirrorProof::probe(void)",
    b"?create@PluginViewHost@view@vellum@@SA?AVResult@@AEAVView@23@USize@123@@Z":
        "vellum::view::PluginViewHost::create(class vellum::view::View &, struct vellum::view::PluginViewHost::Size)",
    b"?create@PluginViewHost@view@vellum@@SA?AVResult@@AEAVView@23@AEBUOptions@123@@Z":
        "vellum::view::PluginViewHost::create(class vellum::view::View &, "
        "struct vellum::view::PluginViewHost::Options const &)",
    b"?set_factory@PluginViewHost@view@vellum@@SAXXZ": "vellum::view::PluginViewHost::set_factory(void)",
    b"?clear_factory@PluginViewHost@view@vellum@@SAXXZ": "vellum::view::PluginViewHost::clear_factory(void)",
    b"?has_factory@PluginViewHost@view@vellum@@SA_NXZ": "vellum::view::PluginViewHost::has_factory(void)",
    b"?register_platform_plugin_view_host@view@vellum@@YAXXZ": "vellum::view::register_platform_plugin_view_host(void)",
    b"?analyze@canvas@vellum@@YAXXZ": "vellum::canvas::analyze(void)",
    b"?start@Engine@audio@pulp@@QEAAXXZ": "pulp::audio::Engine::start(void)",
    b"?start@Engine@audio@vellum@@QEAAXXZ": "vellum::audio::Engine::start(void)",
    b"?stop@Engine@audio@pulp@@QEAAXXZ": "pulp::audio::Engine::stop(void)",
    b"??_R0?AVEngine@audio@vellum@@@8": "class vellum::audio::Engine `RTTI Type Descriptor'",
    b"?paint@Meter@view@vellum@@QEAAXXZ": "vellum::view::Meter::paint(void)",
    b"?create@PluginViewHost@view@vellum@@SAXH@Z": "vellum::view::PluginViewHost::create(int)",
}


class WindowsInertnessTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.prefix = root / "sdk"
        self.build = root / "build"
        self.build.mkdir()
        self.commands = self.build / "compile_commands.json"
        self.commands.write_text(json.dumps([{"file": "a.cpp", "command": "cl /c a.cpp"}]))
        (self.build / ".ninja_deps").touch()
        self.dep = self.prefix / "mirror/include/vellum/view/widgets.hpp"
        self.dep.parent.mkdir(parents=True)
        self.dep.write_text("#pragma once\n")
        self.inputs = [str(self.dep).replace("/", "\\")]
        self.obj = "CMakeFiles\\consumer.dir\\a.cpp.obj"
        provenance = self.prefix / "mirror/share/provenance"
        provenance.mkdir(parents=True)
        (provenance / "export.json").write_text(json.dumps({
            "units": [{"name": "view-core"}], "files": [{"pulp_path": "core/view/src/widgets.cpp"}],
        }))
        (self.prefix / "mirror/lib/cmake/VellumMirror").mkdir(parents=True)
        self.manifest = self.prefix / "share/vellum/runtime-images.json"
        self.manifest.parent.mkdir(parents=True)
        paths = {name: f"mirror/bin/vellum-mirror-{name}.dll" for name in ("canvas", "foundation", "state-core")}
        paths["provider"] = "bin/vellum-skia-dawn-provider.dll"
        self.manifest.write_text(json.dumps(paths))
        self.provider = self.prefix / paths["provider"]
        self.canvas = self.prefix / paths["canvas"]
        for path in paths.values():
            image = self.prefix / path
            image.parent.mkdir(parents=True, exist_ok=True)
            image.write_bytes(pe_fixture(exports=(b"anchor",)))
        self.host_exports = tuple(WINDOWS_SYMBOLS)[1:7]
        self.provider.write_bytes(pe_fixture(exports=self.host_exports))
        self.canvas_export = b"?analyze@canvas@vellum@@YAXXZ"
        self.canvas.write_bytes(pe_fixture(exports=(self.canvas_export,)))
        self.consumer = self.build / "vellum-mirror-consumer.exe"
        self.consumer.write_bytes(pe_fixture(dll=False, imports=((self.canvas.name.encode(), (self.canvas_export,)),)))
        self.floor = root / "pulp-view-audio.lib"
        self.coff_output = (
            "COFF SYMBOL TABLE\n"
            "000 00000000 SECT1 notype Static | .text\n"
            "    Section length 8, #relocs 0, #linenums 0, checksum 0, selection 0\n"
            "001 00000000 SECT1 notype () External | ?start@Engine@audio@pulp@@QEAAXXZ\n"
            "002 00000000 SECT2 notype Static | .text$mn\n"
            "    Section length 4, #relocs 0, #linenums 0, checksum 0, selection 2 (pick any)\n"
            "003 00000000 SECT2 notype () External | ?stop@Engine@audio@pulp@@QEAAXXZ\n"
            "004 00000000 UNDEF notype () External | ?other@Engine@audio@pulp@@QEAAXXZ\n"
        )

    def run_verify(self, target="windows-x64", archive=True):
        def run(args, **kwargs):
            if args[0] == "ninja":
                inputs = "".join(f"    {path}\n" for path in self.inputs)
                stdout = f"{self.obj}: #deps {len(self.inputs)}, deps mtime 1 (VALID)\n{inputs}"
            elif args[0] == "dumpbin":
                stdout = self.coff_output if Path(args[-1]) == self.floor else "COFF SYMBOL TABLE\n"
            else:
                self.fail(f"unexpected inspection command {args}")
            return subprocess.CompletedProcess(args, 0, stdout, "")

        with mock.patch.object(vi.pe_symbols, "undecorate", side_effect=WINDOWS_SYMBOLS.__getitem__), \
                mock.patch.object(vi.shutil, "which", side_effect=lambda name: name), \
                mock.patch.object(vi.subprocess, "run", side_effect=run):
            return vi.verify(self.prefix, self.build, self.consumer, self.floor if archive else None, target=target)

    def test_installed_dll_exports_and_obj_dependencies_complete_the_proof(self):
        proof = self.run_verify()
        self.assertTrue(proof["inert"], proof["findings"])
        self.assertEqual(proof["evidence"]["depfiles"], 1)
        self.assertEqual(proof["evidence"]["view_audio_floor_symbols"], 1)
        self.assertEqual(proof["debts"]["vellum-header-audio-widgets-include"]["compiled_by"], [self.obj])
        self.assertEqual(len(proof["findings"]["plugin-view-host-exports"]), 6)
        self.assertIn(self.provider.name, proof["evidence"]["images"])
        self.assertTrue(self.run_verify(target=None)["inert"])

    def test_each_windows_target_reads_only_its_own_machine(self):
        def set_machine(machine):
            for image in self.prefix.rglob("*.dll"):
                self.set_image_machine(image, machine)
            self.set_image_machine(self.consumer, machine)

        with self.assertRaisesRegex(vi.EvidenceError, "expected a windows-arm64 PE32"):
            self.run_verify(target="windows-arm64")
        set_machine(0xAA64)
        self.assertTrue(self.run_verify(target="windows-arm64")["inert"])
        for target in ("windows-x64", None):
            with self.subTest(target=target), self.assertRaisesRegex(vi.EvidenceError, "expected a windows-x64 PE32"):
                self.run_verify(target=target)
        with self.assertRaisesRegex(vi.EvidenceError, "unknown SDK target 'windows-arm64ec'"):
            self.run_verify(target="windows-arm64ec")

    @staticmethod
    def set_image_machine(path, machine):
        data = bytearray(path.read_bytes())
        struct.pack_into("<H", data, 0x84, machine)
        path.write_bytes(data)

    def test_wrong_target_and_missing_archive_are_refused(self):
        with self.assertRaisesRegex(vi.EvidenceError, "target and runtime image manifest disagree"):
            self.run_verify(target="linux-x64")
        with self.assertRaisesRegex(vi.EvidenceError, "needs the pulp-view-audio archive"):
            self.run_verify(archive=False)

    def test_missing_dll_or_obj_evidence_is_refused(self):
        clean = self.canvas.read_bytes()
        self.canvas.unlink()
        with self.assertRaisesRegex(vi.EvidenceError, "no installed canvas DLL"):
            self.run_verify()
        self.canvas.write_bytes(clean)
        self.obj = self.obj.replace(".obj", ".o")
        with self.assertRaisesRegex(vi.EvidenceError, "not every consumer translation unit"):
            self.run_verify()

    def test_shipped_debt_header_must_be_compiled(self):
        self.inputs = ["C:\\sdk\\mirror\\include\\vellum\\canvas\\canvas.hpp"]
        with self.assertRaisesRegex(vi.EvidenceError, "no consumer translation unit compiled"):
            self.run_verify()

    def test_sdk_guard_definition_and_native_path_audio_include_are_found(self):
        self.commands.write_text(json.dumps([{"file": "a.cpp", "command": f"cl /D{GUARD}=1 /c a.cpp"}]))
        self.inputs.append(r"C:\sdk\mirror\include\vellum\view\meter.hpp")
        proof = self.run_verify()
        self.assertFalse(proof["checks"]["no-widgets-gate-definition"])
        self.assertFalse(proof["checks"]["no-audio-headers"])

    def test_forbidden_definition_and_owned_rtti_are_found(self):
        for kwargs, expected in (
                ({"exports": (b"?start@Engine@audio@vellum@@QEAAXXZ",)}, "Engine::start()"),
                ({"exports": (b"anchor",), "type_descriptor": b".?AVEngine@audio@vellum@@"}, "Engine")):
            with self.subTest(expected=expected):
                self.canvas.with_name("extra.dll").write_bytes(pe_fixture(**kwargs))
                proof = self.run_verify()
                self.assertFalse(proof["checks"]["no-audio-symbols"])
                self.assertIn(expected, " ".join(proof["findings"]["no-audio-symbols"]))

    def test_delayed_forbidden_consumer_import_and_forward_declaration_are_found(self):
        self.consumer.write_bytes(pe_fixture(
            dll=False, imports=((self.canvas.name.encode(), (1,)),),
            delay=((b"unrelated.dll", (b"?paint@Meter@view@vellum@@QEAAXXZ",)),)))
        proof = self.run_verify()
        self.assertFalse(proof["checks"]["no-audio-symbols"])
        self.assertFalse(proof["checks"]["name-only-forward-declarations"])

    def test_non_exported_host_overload_is_a_pulp_kept_reference(self):
        self.canvas.write_bytes(pe_fixture(exports=(self.canvas_export,), imports=(
            (b"pulp.dll", (b"?create@PluginViewHost@view@vellum@@SAXH@Z",)),)))
        self.assertFalse(self.run_verify()["checks"]["no-pulp-kept-references"])

    def test_imports_and_forwarders_do_not_prove_host_ownership(self):
        provider = self.provider.name.encode()
        for export in ((), ((self.host_exports[0], b"other.unowned"),)):
            self.provider.write_bytes(pe_fixture(exports=self.host_exports[1:] + export))
            self.canvas.write_bytes(pe_fixture(exports=(self.canvas_export,), imports=(
                (provider, (self.host_exports[0],)),)))
            self.assertFalse(self.run_verify()["checks"]["plugin-view-host-exports"])

    def test_an_imported_ordinal_requires_a_known_export_name(self):
        self.consumer.write_bytes(pe_fixture(dll=False, imports=((self.canvas.name.encode(), (2,)),)))
        with self.assertRaisesRegex(vi.EvidenceError, "unresolved ordinals:.*ordinal 2"):
            self.run_verify()

    def test_ordinal_import_thunks_reject_reserved_bits_for_both_tables(self):
        for table in ("imports", "delay"):
            with self.subTest(table=table):
                image = pe_fixture(dll=False, **{
                    table: ((b"oleaut32.dll", ((1 << 16) | 2,)),),
                })
                with self.assertRaisesRegex(
                        vi.pe_symbols.WindowsSymbolError,
                        "ordinal import thunk has nonzero reserved bits"):
                    vi.pe_symbols.PEImage(image)

    def test_only_listed_windows_functions_may_be_imported_by_ordinal(self):
        def consumer(library, *ordinals):
            return pe_fixture(dll=False, imports=(
                (self.canvas.name.encode(), (1,)), (library, ordinals)))
        with mock.patch.dict(WINDOWS_SYMBOLS, {b"SysAllocString": "SysAllocString",
                                               b"VariantClear": "VariantClear"}):
            self.consumer.write_bytes(consumer(b"OLEAUT32.dll", 2, 9))
            proof = self.run_verify()
            self.assertTrue(all(proof["checks"].values()), proof["findings"])
            for library, ordinal in ((b"OLEAUT32.dll", 9999), (b"unknown.dll", 9)):
                with self.subTest(library=library, ordinal=ordinal):
                    self.consumer.write_bytes(consumer(library, ordinal))
                    with self.assertRaisesRegex(
                            vi.EvidenceError,
                            f"unresolved ordinals:.*ordinal {ordinal} in {library.decode().lower()}"):
                        self.run_verify()

    def test_a_packaged_dll_is_looked_up_even_under_a_windows_name(self):
        # The packaged DLL's own exports decide, never the list of Windows functions.
        packaged = vi.pe_symbols.PEImage(pe_fixture(exports=(b"own",)))
        importer = vi.pe_symbols.PEImage(pe_fixture(dll=False, imports=((b"oleaut32.dll", (1,)),)))
        self.assertEqual({b"own"}, importer.references({b"oleaut32.dll": packaged}))
        importer = vi.pe_symbols.PEImage(pe_fixture(dll=False, imports=((b"oleaut32.dll", (9,)),)))
        with self.assertRaisesRegex(vi.pe_symbols.WindowsSymbolError, "unresolved ordinals:.*ordinal 9"):
            importer.references({b"oleaut32.dll": packaged})

    def test_the_numbered_imports_of_the_windows_sdk_are_named(self):
        # What the provider and vellum-mirror-foundation import by number: strings,
        # variants, accessibility arrays, window subclasses, file drags and sockets.
        used = {b"oleaut32.dll": (2, 4, 6, 8, 9, 16, 26, 411), b"comctl32.dll": (410, 412, 413),
                b"shell32.dll": (74,),
                b"ws2_32.dll": (*range(1, 8), 9, 10, 13, *range(15, 24), 57, 111, 112, 115, 116, 151)}
        image = vi.pe_symbols.PEImage(pe_fixture(dll=False, imports=tuple(used.items())))
        names = image.references({})
        self.assertEqual(len(names), sum(map(len, used.values())))
        self.assertLessEqual({b"SafeArrayDestroy", b"SHCreateStdEnumFmtEtc", b"WSAStartup"}, names)

    def test_unknown_ordinals_are_reported_together(self):
        self.consumer.write_bytes(pe_fixture(dll=False, imports=(
            (b"oleaut32.dll", (999, 1000)), (b"comctl32.dll", (414,)))))
        with self.assertRaisesRegex(
                vi.EvidenceError,
                r"unresolved ordinals:.*ordinal 414 in comctl32\.dll.*ordinal 999 in oleaut32\.dll.*ordinal 1000 in oleaut32\.dll"):
            self.run_verify()

    def write_sdk_ordinal_fixture(self, extra=(), named_hint=False):
        library = b"comctl32.dll"
        expected = {library: {410: b"SetWindowSubclass", 411: b"GetWindowSubclass"}}
        path = self.build / "ComCtl32.Lib"

        def member(machine, ordinal, name, dll, flags=0, export_name=b""):
            payload = name + b"\0" + dll + b"\0" + export_name
            record = struct.pack("<HHHHIIHH", 0, 0xffff, 0, machine, 0, len(payload), ordinal, flags)
            record += payload
            header = f"{'COMCTL32.dll/':16}{0:<12}{0:<6}{0:<6}{0:<8}{len(record):<10}`\n"
            return header.encode("ascii") + record + b"\n" * (len(record) % 2)

        data = b"!<arch>\n"
        data += member(0xa641, 410, b"#SetWindowSubclass", b"COMCTL32.dll",
                       export_name=b"SetWindowSubclass\0")
        data += member(0xaa64, 411, b"GetWindowSubclass", b"COMCTL32.dll")
        data += member(0xaa64, 410, b"SetWindowSubclass", b"COMCTL32.dll", flags=4 if named_hint else 0)
        data += b"".join(member(*args) for args in extra)
        path.write_bytes(data)
        return path, expected

    def test_sdk_import_libraries_reject_swapped_ordinal_names(self):
        path, expected = self.write_sdk_ordinal_fixture()
        library = b"comctl32.dll"
        with mock.patch.object(vi.pe_symbols, "SYSTEM_ORDINALS", expected):
            vi.pe_symbols.validate_system_ordinals({library: path}, "windows-arm64")
            table = expected[library]
            table[410], table[411] = table[411], table[410]
            with self.assertRaisesRegex(
                    vi.pe_symbols.WindowsSymbolError,
                    r"comctl32\.dll ordinal 410 \(GetWindowSubclass\).*ordinal 411 \(SetWindowSubclass\)"):
                vi.pe_symbols.validate_system_ordinals({library: path}, "windows-arm64")

    def test_sdk_named_hint_does_not_prove_an_ordinal(self):
        path, expected = self.write_sdk_ordinal_fixture(named_hint=True)
        with mock.patch.object(vi.pe_symbols, "SYSTEM_ORDINALS", expected):
            with self.assertRaisesRegex(
                    vi.pe_symbols.WindowsSymbolError, r"ordinal 410 \(SetWindowSubclass\)"):
                vi.pe_symbols.validate_system_ordinals({b"comctl32.dll": path}, "windows-arm64")

    def test_sdk_ordinal_with_conflicting_names_is_ambiguous(self):
        path, expected = self.write_sdk_ordinal_fixture(extra=(
            (0xaa64, 410, b"OtherSetWindowSubclass", b"COMCTL32.dll"),
        ))
        with mock.patch.object(vi.pe_symbols, "SYSTEM_ORDINALS", expected):
            with self.assertRaisesRegex(
                    vi.pe_symbols.WindowsSymbolError, r"ordinal 410 \(SetWindowSubclass\)"):
                vi.pe_symbols.validate_system_ordinals({b"comctl32.dll": path}, "windows-arm64")

    def test_malformed_pe_is_unusable(self):
        self.canvas.write_bytes(self.canvas.read_bytes()[:0x220])
        with self.assertRaisesRegex(vi.EvidenceError, "truncated PE section"):
            self.run_verify()


class BuildTreeConsumerTarget(unittest.TestCase):
    def test_an_arm64_windows_build_names_its_machine_type(self) -> None:
        script = (Path(__file__).resolve().parent / "RunPortableMirrorConsumer.cmake").read_text(encoding="utf-8")
        self.assertIn('if(NOT _elf AND VELLUM_GENERATOR_PLATFORM MATCHES "^(ARM64|arm64)$")\n'
                      "    set(_target_args --target windows-arm64)", script)
        self.assertIn('--image "${_consumer_image}" ${_target_args}', script)


class InstalledIOSPackage(unittest.TestCase):
    """An iOS SDK is static archives, each inspected and each built for the target's SDK."""

    CLEAN = "__ZN6vellum6canvas6Canvas4saveEv"
    HOST = "__ZN6vellum4view14PluginViewHost11has_factoryEv"

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.prefix, self.build = root / "sdk", root / "build"
        self.build.mkdir()
        (self.build / "compile_commands.json").write_text(json.dumps([{"file": "a.cpp", "command": "c++ -c a.cpp"}]))
        (self.build / "a.cpp.o.d").write_text("a.cpp.o: sdk/mirror/include/vellum/canvas/canvas.hpp\n")
        (self.prefix / "mirror/lib/cmake/VellumMirror").mkdir(parents=True)
        (self.prefix / "mirror/share/provenance").mkdir(parents=True)
        (self.prefix / "mirror/share/provenance/export.json").write_text(json.dumps({
            "units": [{"name": "view-core"}], "files": [{"pulp_path": "core/view/src/widgets.cpp"}]}))
        self.manifest = self.prefix / "share/vellum/runtime-images.json"
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_text(json.dumps({"linkage": "static", "provider": "lib/provider.a"}))
        self.consumer = self.build / "vellum-mirror-consumer"
        # Archive members, as (defined names, undefined names, local names); the consumer is one object.
        self.objects = {"provider.a": [([self.CLEAN], []), (["__ZN6vellum4view4View6layoutEv"], [self.CLEAN])],
                        "canvas.a": [([self.CLEAN], [])], "auv3.a": [([self.CLEAN], [])],
                        "vellum-mirror-consumer": [([self.CLEAN], [])]}
        self.platforms, self.processors = {}, {}
        self.member_names, self.unlisted = {}, set()
        self.floor = {"pulp::audio::Engine::start(long, std::__1::vector<int>)"}
        for path in ("lib/provider.a", "lib/auv3.a", "mirror/lib/canvas.a"):
            (self.prefix / path).parent.mkdir(parents=True, exist_ok=True)
            (self.prefix / path).write_bytes(b"!<arch>\n")
        self.consumer.write_bytes(b"")

    def run_verify(self, target: str = "ios-device-arm64"):
        def run(arguments, **_):
            path, tool = Path(arguments[-1]), arguments[0]
            text = ["__.SYMDEF SORTED"] if tool == "ar" else []
            for index, (defined, undefined, *local) in enumerate(self.objects[path.name]):
                local = local[0] if local else []
                member = self.member_names.get((path.name, index), f"member{index}.o")
                if tool == "ar":
                    text.append(member)
                    continue
                if path.suffix == ".a":  # as otool and nm print a member's header
                    listed = (path.name, index) not in self.unlisted
                    text += ([f"{path}({member}){':' if listed else ' is not an object file'}"] if tool == "otool"
                             else ["", f"{member}:"])
                if tool == "otool":
                    platform = self.platforms.get((path.name, index), "2")
                    processor = self.processors.get((path.name, index), "16777228")
                    text += ["Mach header", "      magic  cputype cpusubtype  caps    filetype ncmds sizeofcmds      flags",
                             f" 0xfeedfacf {processor}          0  0x00           1     5       1496 0x00002000",
                             "Load command 1", "      cmd LC_BUILD_VERSION", f" platform {platform}"]
                else:
                    # As nm: -g leaves out the local names, --defined-only the undefined ones and -u the others.
                    text += undefined if "-u" in arguments else [
                        *defined, *([] if "-g" in arguments else local),
                        *([] if "--defined-only" in arguments else undefined)]
            return subprocess.CompletedProcess(arguments, 0, "\n".join(text) + "\n", "")

        with mock.patch.object(vi.shutil, "which", side_effect=lambda name: name), \
                mock.patch.object(vi.subprocess, "run", side_effect=run), \
                mock.patch.object(vi, "view_audio_floor", return_value=vi.ViewAudioFloor(self.floor)), \
                mock.patch.object(vi, "demangle", side_effect=lambda names: [NAMES.get(n, n) for n in names]):
            return vi.verify(self.prefix, self.build, self.consumer, Path("floor.a"), target=target)

    def test_every_archive_is_inspected_without_its_member_headers(self) -> None:
        proof = self.run_verify()
        self.assertEqual(proof["evidence"]["images"],
                         {"provider.a": 3, "canvas.a": 1, "auv3.a": 1, "vellum-mirror-consumer": 1})
        self.assertTrue(proof["checks"]["no-audio-symbols"])
        self.objects["canvas.a"] = [([], [])]
        with self.assertRaisesRegex(vi.EvidenceError, "canvas.a lists no symbols"):
            self.run_verify()

    def test_view_audio_code_in_any_archive_is_found(self) -> None:
        for archive in ("provider.a", "canvas.a", "auv3.a"):
            with self.subTest(archive=archive):
                original = self.objects[archive]
                self.objects[archive] = [*original, (["planted"], [])]
                proof = self.run_verify()
                self.objects[archive] = original
                self.assertFalse(proof["checks"]["no-audio-symbols"])
                self.assertEqual(proof["findings"]["no-audio-symbols"], [f"{archive}: {NAMES['planted']}"])

    def has_host(self) -> bool:
        with mock.patch.object(vi, "PLUGIN_VIEW_HOST_EXPORTS", (r"^vellum::view::PluginViewHost::has_factory\(",)):
            return self.run_verify()["checks"]["plugin-view-host-exports"]

    def test_a_definition_another_member_references_still_counts(self) -> None:
        reference = (["__ZN6vellum4view4View6layoutEv"], [self.HOST])
        self.objects["provider.a"] = [([self.HOST], []), reference]
        self.assertTrue(self.has_host())
        self.objects["provider.a"] = [([self.CLEAN], []), reference]
        self.assertFalse(self.has_host())

    def test_a_definition_other_binaries_cannot_link_does_not_count(self) -> None:
        self.objects["provider.a"] = [([self.CLEAN], [], [self.HOST])]
        self.assertFalse(self.has_host())

    def test_every_member_is_inspected_whatever_its_name(self) -> None:
        self.member_names = {("provider.a", 0): "first(1).o"}
        self.assertEqual(self.run_verify()["evidence"]["images"]["provider.a"], 3)
        self.platforms = {("provider.a", 0): "7"}
        with self.assertRaisesRegex(vi.EvidenceError, "provider.a is not built for ios-device-arm64"):
            self.run_verify()

    def test_a_member_otool_does_not_list_as_an_object_is_refused(self) -> None:
        self.unlisted = {("provider.a", 0)}
        with self.assertRaisesRegex(vi.EvidenceError, "did not list every member"):
            self.run_verify()
        listing = f"{Path('/p/x.a')}(a.o):\nMach header\nMach header\n"
        with mock.patch.object(vi.shutil, "which", side_effect=lambda name: name), \
                mock.patch.object(vi.subprocess, "run", side_effect=lambda arguments, **_:
                                  subprocess.CompletedProcess(arguments, 0, "a.o\n", "")), \
                self.assertRaisesRegex(vi.EvidenceError, "belongs to no object"):
            vi.object_listings(Path("/p/x.a"), listing)

    def test_an_archive_in_any_directory_of_the_sdk_is_inspected(self) -> None:
        for directory in ("lib/extra", "mirror/lib/extra", "share/vellum"):
            with self.subTest(directory=directory):
                nested = self.prefix / directory / "feature.a"
                nested.parent.mkdir(parents=True, exist_ok=True)
                nested.write_bytes(b"!<arch>\n")
                self.objects["feature.a"] = [(["planted"], [])]
                self.assertEqual(self.run_verify()["findings"]["no-audio-symbols"], [f"feature.a: {NAMES['planted']}"])
                self.platforms = {("feature.a", 0): "7"}
                with self.assertRaisesRegex(vi.EvidenceError, "feature.a is not built for ios-device-arm64"):
                    self.run_verify()
                self.platforms = {}
                nested.unlink()

    def test_an_image_for_the_other_ios_sdk_is_refused(self) -> None:
        with self.assertRaisesRegex(vi.EvidenceError, "not built for ios-simulator-arm64"):
            self.run_verify("ios-simulator-arm64")
        for image, index in (("provider.a", 1), ("auv3.a", 0), ("vellum-mirror-consumer", 0)):
            with self.subTest(image=image):
                self.platforms = {(image, index): "7"}
                with self.assertRaisesRegex(vi.EvidenceError, f"{image} is not built for ios-device-arm64"):
                    self.run_verify()

    def test_an_image_for_another_processor_is_refused(self) -> None:
        for image, index in (("provider.a", 1), ("auv3.a", 0), ("vellum-mirror-consumer", 0)):
            with self.subTest(image=image):
                self.processors = {(image, index): "16777223"}  # x86_64
                with self.assertRaisesRegex(vi.EvidenceError, f"{image} is not built for ios-device-arm64"):
                    self.run_verify()
        self.processors = {}
        self.consumer.write_bytes(b"\xca\xfe\xba\xbe")
        with self.assertRaisesRegex(vi.EvidenceError, "holds several architectures"):
            self.run_verify()

    def test_the_target_and_the_static_layout_must_agree(self) -> None:
        for target in ("darwin-arm64", "linux-x64", "android-arm64-v8a", None):
            with self.subTest(target=target), self.assertRaisesRegex(vi.EvidenceError, "static iOS layout"):
                self.run_verify(target)
        for manifest in ({"provider": "lib/provider.a"}, {"linkage": "static", "provider": "lib/provider.dylib"}):
            self.manifest.write_text(json.dumps(manifest))
            with self.subTest(manifest=manifest), self.assertRaisesRegex(vi.EvidenceError, "static iOS layout"):
                self.run_verify()
        with self.assertRaisesRegex(vi.EvidenceError, "unknown SDK target"):
            self.run_verify("ios-device-x86_64")


NAMES = {InstalledIOSPackage.CLEAN: "vellum::canvas::Canvas::save()",
         InstalledIOSPackage.HOST: "vellum::view::PluginViewHost::has_factory()",
         "__ZN6vellum4view4View6layoutEv": "vellum::view::View::layout()",
         "planted": "vellum::audio::Engine::start(long long, std::__1::vector<int>)"}


class PlatformSpelling(unittest.TestCase):
    def test_one_declaration_is_a_floor_hit_as_each_platform_spells_it(self) -> None:
        floor = vi.ViewAudioFloor({vi.platform_neutral(
            "pulp::audio::Engine::start(long long, unsigned long long, std::__1::string)")})
        for name in ("vellum::audio::Engine::start(long long, unsigned long long, std::__1::string)",
                     "vellum::audio::Engine::start(long, unsigned long, std::__ndk1::string)",
                     "vellum::audio::Engine::start[abi:ne190000](long, unsigned long, std::__ndk1::string)"):
            with self.subTest(name=name):
                self.assertTrue(vi.floor_hit(name, floor))
        self.assertFalse(vi.floor_hit("vellum::audio::Engine::start(int, unsigned long, std::__ndk1::string)", floor))

    def test_an_android_image_must_be_built_for_its_machine(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            image = Path(temporary) / "library.so"
            for machine, target in ((183, "android-arm64-v8a"), (62, "android-x86_64")):
                image.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + machine.to_bytes(2, "little"))
                vi.check_image_target(image, target)
                other = next(name for name in vi.ANDROID_MACHINES if name != target)
                with self.subTest(target=target), self.assertRaisesRegex(vi.EvidenceError, f"not built for {other}"):
                    vi.check_image_target(image, other)


if __name__ == "__main__":
    unittest.main()
