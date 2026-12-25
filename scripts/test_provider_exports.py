#!/usr/bin/env python3
"""provider_exports keeps the provider's export list covering what consumers use."""

from __future__ import annotations

import contextlib
import io
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import provider_exports as pe  # noqa: E402
from macho_proof import InspectionError, maps_by_arch, match_map  # noqa: E402
import shared_typeinfo  # noqa: E402

PROVIDER = "libvellum-skia-dawn-provider-test.dylib"

VIEW = "__ZN6vellum4view4View8hit_testENS0_5PointE"
GUARD = "__ZGVZN6vellum7runtime8registryEvE8instance"
STATIC = "__ZZN6vellum7runtime8registryEvE8instance"
RUNTIME = "__ZN11gpu_runtime9bootstrapEv"


def macho(filetype: int = 0x6) -> bytes:
    """A thin arm64 Mach-O header of the given file type (a dylib by default)."""
    return b"\xcf\xfa\xed\xfe" + bytes(8) + filetype.to_bytes(4, "little") + bytes(48)


def nm_m(*names: str, hidden: tuple[str, ...] = ()) -> str:
    """`nm -m -U` lines for defined globals; `hidden` ones as private externs."""
    return "".join(f"0000000000001000 (__TEXT,__text) {'weak private ' if n in hidden else ''}external {n}\n"
                   for n in (*names, *hidden))


def link_map_text(provider: str, kept: dict[str, int], dead: tuple[str, ...] = (),
                  inputs: tuple[str, ...] = ()) -> str:
    """A linker map in the shape ld -map writes. Records name input 1, a
    system stub; `inputs` adds input files from index 2."""
    lines = [f"# Path: {provider}", "# Arch: arm64", "# Object files:", "[  0] linker synthesized",
             "[  1] /usr/lib/libSystem.tbd"]
    lines += [f"[{index:3d}] {name}" for index, name in enumerate(inputs, start=2)]
    lines += ["# Sections:", "# Address\tSize    \tSegment\tSection",
             "0x00001000\t0x00000100\t__TEXT\t__text", "# Symbols:", "# Address\tSize    \tFile  Name"]
    lines += [f"0x{address:08X}\t0x00000008\t[  1] {name}" for name, address in kept.items()]
    if dead:
        lines += ["# Dead Stripped Symbols:", "#        \tSize    \tFile  Name"]
        lines += [f"<<dead>>\t0x00000008\t[  1] {name}" for name in dead]
    return "\n".join(lines) + "\n"

FIXUPS = f"""\
/tmp/consumer [arm64]:
    -fixups:
        segment         section          address             type   target
        __DATA_CONST    __const          0x00001000         rebase  0x00002000
        __DATA_CONST    __const          0x00001008           bind  libvellum-skia-dawn-provider-0123456789ab/{VIEW}
        __DATA_CONST    __got            0x00001010           bind  <weak-def-coalesce>/{STATIC}
        __DATA_CONST    __got            0x00001018           bind  <weak-def-coalesce>/{GUARD}
        __DATA_CONST    __got            0x00001020           bind  <weak-def-coalesce>/__Znwm
        __DATA_CONST    __got            0x00001028           bind  libc++/__ZTISt12length_error
"""


class OwnershipTests(unittest.TestCase):
    def test_vellum_and_gpu_runtime_symbols_are_owned(self) -> None:
        for symbol in (VIEW, GUARD, STATIC, RUNTIME, "__ZTVN6vellum4view4ViewE"):
            self.assertTrue(pe.owned(symbol), symbol)

    def test_runtime_and_system_symbols_are_not(self) -> None:
        for symbol in ("__Znwm", "__ZTISt12length_error", "_wgpuDeviceRelease", "_malloc"):
            self.assertFalse(pe.owned(symbol), symbol)

    def test_qualified_locals_guards_and_thunks_are_owned(self) -> None:
        for symbol in (
                # A local static of a const lvalue-ref-qualified member, and its guard.
                "__ZZNKR6vellum4view4View4nameEvE5cache",
                "__ZGVZNKR6vellum4view4View4nameEvE5cache",
                # Rvalue-ref and volatile-const qualified members.
                "__ZZNO6vellum4view4View4takeEvE1s",
                "__ZZNVK6vellum4view4View4peekEvE1s",
                # A local static inside a local static's function (nested Z).
                "__ZZZN6vellum4view4View4initEvENKUlvE_clEvE1s",
                # Thread-local init and wrapper.
                "__ZTHN6vellum7runtime5stateE", "__ZTWN6vellum7runtime5stateE",
                # Typeinfo of a lambda inside a Vellum function, and a VTT.
                "__ZTIZN6vellum4view10SliderCore12notify_valueENS0_6NotifyEEUlvE_",
                "__ZTTN6vellum4view4ViewE",
                # Non-virtual, virtual and covariant thunks.
                "__ZThn8_N6vellum4view4View5paintERNS_6canvas6CanvasE",
                "__ZTv0_n24_N6vellum4view4View5paintERNS_6canvas6CanvasE",
                "__ZTcv0_n24_h8_N6vellum4view4View5cloneEv",
                "__ZGVZN11gpu_runtime9bootstrapEvE4once"):
            self.assertTrue(pe.owned(symbol), symbol)

    def test_lookalike_scopes_are_not_owned(self) -> None:
        for symbol in ("__ZN7vellumx4viewEv", "__ZN4pulp4view4ViewC1Ev",
                       "__ZZN4pulp4view4ViewEvE6vellum", "__ZNSt3__16vectorIiE6vellumEv",
                       "__ZTv0_N6vellum4view4ViewEv",  # malformed call offset
                       "__Z6vellumv"):
            self.assertFalse(pe.owned(symbol), symbol)


class NeededTests(unittest.TestCase):
    def needed(self, defined: set[str]) -> set[str]:
        def fake_run(cmd: list[str]) -> str:
            if cmd[0] == "nm":
                return "\n".join(sorted(defined)) + "\n"
            return FIXUPS
        with mock.patch.object(pe, "run", side_effect=fake_run):
            return pe.needed([Path("/tmp/consumer")], Path("/tmp/provider"), "arm64")

    def test_a_definition_set_replaces_the_provider_image(self) -> None:
        # The provider image no longer defines STATIC (stripped against a
        # trimmed list); its link map still does.
        def fake_run(cmd: list[str]) -> str:
            return f"{VIEW}\n" if cmd[0] == "nm" else FIXUPS
        with mock.patch.object(pe, "run", side_effect=fake_run):
            self.assertNotIn(STATIC, pe.needed([Path("/tmp/c")], Path("/tmp/p"), "arm64"))
            self.assertIn(STATIC, pe.needed([Path("/tmp/c")], Path("/tmp/p"), "arm64", {VIEW, STATIC}))

    def test_bound_and_owned_coalesced_symbols_are_needed(self) -> None:
        self.assertEqual(self.needed({VIEW, STATIC, GUARD}), {VIEW, STATIC, GUARD})

    def test_a_coalesced_symbol_the_provider_does_not_define_is_not_needed(self) -> None:
        # Exporting a symbol the provider lacks would fail its link.
        self.assertEqual(self.needed({VIEW, STATIC}), {VIEW, STATIC})

    def test_a_coalesced_symbol_the_provider_compiles_hidden_is_not_needed(self) -> None:
        defined = pe.Definitions({VIEW, STATIC, GUARD}, hidden={STATIC})
        with mock.patch.object(pe, "run", return_value=FIXUPS):
            self.assertEqual(pe.needed([Path("/tmp/c")], Path("/tmp/p"), "arm64", defined), {VIEW, GUARD})
            self.assertEqual(pe.hidden_coalesced([Path("/tmp/c")], defined, "arm64"), {STATIC})

    def test_coalesced_runtime_symbols_are_left_to_the_cpp_runtime(self) -> None:
        self.assertNotIn("__Znwm", self.needed({VIEW, STATIC, GUARD, "__Znwm"}))


class ConsumerTests(unittest.TestCase):
    def test_the_provider_and_copies_of_it_are_not_consumers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("libvellum-skia-dawn-provider-0123456789ab.dylib",
                         "duplicate-libvellum-skia-dawn-provider-0123456789ab.dylib"):
                path = Path(tmp) / name
                path.write_bytes(macho())
                with mock.patch.object(pe.subprocess, "run") as run:
                    self.assertFalse(pe.links_provider(path))
                    run.assert_not_called()

    def test_only_images_dyld_loads_are_inspected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in (("object.obj", macho(0x1)), ("Consumer", macho(0xA)),
                               ("Main.class", b"\xca\xfe\xba\xbe\x00\x00\x00\x41" + bytes(32))):
                path = Path(tmp) / name
                path.write_bytes(data)
                with mock.patch.object(pe.subprocess, "run") as run:
                    self.assertFalse(pe.links_provider(path), name)
                    run.assert_not_called()
            # A universal file is judged by its first slice.
            fat = b"\xca\xfe\xba\xbe" + (1).to_bytes(4, "big") + bytes(8) + (64).to_bytes(4, "big") \
                + bytes(44) + macho(0x8)
            path = Path(tmp) / "Plugin"
            path.write_bytes(fat)
            self.assertEqual(pe.macho_filetype(path), 0x8)

    def test_sdk_libraries_are_consumers_without_linking_the_provider(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "libvellum-mirror-foundation-0123456789ab.dylib"
            path.write_bytes(macho())
            self.assertTrue(pe.links_provider(path))


class InspectionTests(unittest.TestCase):
    def binds(self, output: str, arch: str = "arm64"):
        with mock.patch.object(pe, "run", return_value=output) as run:
            result = pe.provider_binds(Path("/tmp/consumer"), arch)
            run.assert_called_once_with(["xcrun", "dyld_info", "-arch", arch, "-fixups", "/tmp/consumer"])
            return result

    def test_intel_fixups_use_the_expected_slice(self) -> None:
        intel = FIXUPS.replace("[arm64]", "[x86_64]").replace("__DATA_CONST", "__DATA      ")
        self.assertEqual(self.binds(intel, "x86_64")[0], {VIEW})
        with self.assertRaisesRegex(pe.InspectionError, "expected arm64, found x86_64"):
            self.binds(intel)

    def test_a_well_formed_table_reads(self) -> None:
        bound, coalesced = self.binds(FIXUPS)
        self.assertEqual(bound, {VIEW})
        self.assertIn(STATIC, coalesced)

    def test_a_bind_with_an_addend_reads(self) -> None:
        line = f"        __DATA_CONST    __const    0x00001030    bind  " \
               f"libvellum-skia-dawn-provider-0123456789ab/{RUNTIME} + 0x10\n"
        self.assertEqual(self.binds(FIXUPS + line)[0], {VIEW, RUNTIME})
        weak = line.replace("+ 0x10", "[weak-import]")
        self.assertEqual(self.binds(FIXUPS + weak)[0], {VIEW, RUNTIME})
        both = line.replace("+ 0x10", "+ 0x10 [weak-import]")
        self.assertEqual(self.binds(FIXUPS + both)[0], {VIEW, RUNTIME})
        for bad in ("+ 0x10 extra", "[weak-import] + 0x10", "+", "[lazy]"):
            with self.assertRaises(pe.InspectionError, msg=bad):
                self.binds(FIXUPS + line.replace("+ 0x10", bad))
        with self.assertRaises(pe.InspectionError):
            self.binds(FIXUPS + "        __DATA_CONST    __const    0x00001038    rebase  0x2000 + 0x8\n")

    def test_an_unrecognised_line_is_an_error_not_no_binds(self) -> None:
        with self.assertRaises(pe.InspectionError):
            self.binds(FIXUPS + "        __DATA    __got    0x00001030    weak-bind    x/y\n")
        with self.assertRaises(pe.InspectionError):
            self.binds(FIXUPS + "garbage\n")

    def test_no_table_or_another_slice_is_an_error(self) -> None:
        with self.assertRaises(pe.InspectionError):
            self.binds("")
        with self.assertRaises(pe.InspectionError):
            self.binds(FIXUPS.replace("[arm64]", "[x86_64]"))
        with self.assertRaises(pe.InspectionError):
            self.binds(FIXUPS + FIXUPS.replace("[arm64]", "[x86_64]"))

    def test_a_table_without_its_column_header_is_an_error(self) -> None:
        with self.assertRaises(pe.InspectionError):
            self.binds("/tmp/consumer [arm64]:\n    -fixups:\n")
        records = FIXUPS.replace(
            "        segment         section          address             type   target\n", "")
        with self.assertRaises(pe.InspectionError):
            self.binds(records)

    def test_an_image_without_fixups_reads_as_empty(self) -> None:
        empty = "/tmp/consumer [arm64]:\n    -fixups:\n" \
                "        segment         section          address             type   target\n"
        self.assertEqual(self.binds(empty), (set(), set()))

    def test_a_malformed_bind_target_is_an_error(self) -> None:
        for target in ("libvellum-skia-dawn-provider-0123456789ab", "/" + VIEW,
                       "libvellum-skia-dawn-provider-0123456789ab/"):
            line = f"        __DATA_CONST    __got    0x00001030    bind  {target}\n"
            with self.assertRaises(pe.InspectionError, msg=target):
                self.binds(FIXUPS + line)
        with self.assertRaises(pe.InspectionError):
            self.binds(FIXUPS + "        __DATA_CONST    __got    0x00001030    bind  a/b extra\n")
        with self.assertRaises(pe.InspectionError):
            self.binds(FIXUPS + "        __DATA_CONST    __got    0x00001030    bind  a/b + 16\n")

    def test_a_failing_inspection_beside_a_healthy_consumer_fails_the_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exports = Path(tmp) / "list"
            exports.write_text(pe.render({VIEW}), encoding="utf-8")
            link_map = Path(tmp) / "map"
            link_map.write_text(link_map_text("/tmp/p", {VIEW: 0x1000}), encoding="utf-8")
            manifests = Path(tmp) / "consumers"
            manifests.mkdir()
            (manifests / "a.symbols").write_text(f"{VIEW}\n", encoding="utf-8")
            healthy, broken = Path(tmp) / "a", Path(tmp) / "b"

            def fake_run(cmd: list[str]) -> str:
                if cmd[:2] == ["xcrun", "lipo"]:
                    return "arm64"
                if "-exports" in cmd:
                    return f"x [arm64]:\n    -exports:\n        offset symbol\n    0x1000  {VIEW}\n"
                if cmd[0] == "nm":
                    return ""
                if str(broken) in cmd:
                    raise pe.InspectionError("dyld_info failed")
                return FIXUPS
            argv = ["check", "--manifests", str(manifests), "--exports", str(exports),
                    "--build-dir", tmp, "--provider", "/tmp/p", "--provider-map", str(link_map)]
            with mock.patch.object(pe, "consumers", return_value=[healthy, broken]), \
                    mock.patch.object(pe, "run", side_effect=fake_run):
                self.assertEqual(pe.main(argv), 2)
            with mock.patch.object(pe, "consumers", return_value=[healthy]), \
                    mock.patch.object(pe, "run", side_effect=fake_run):
                self.assertEqual(pe.main(argv), 0)

    def test_an_unreadable_file_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "consumer"
            path.write_bytes(macho())
            with mock.patch.object(Path, "open", side_effect=PermissionError("denied")):
                with self.assertRaises(pe.InspectionError):
                    pe.links_provider(path)

    def test_a_failing_otool_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "consumer"
            path.write_bytes(macho())
            failed = subprocess.CompletedProcess(["otool"], 1, "", "boom")
            with mock.patch.object(pe.subprocess, "run", return_value=failed):
                with self.assertRaises(pe.InspectionError):
                    pe.links_provider(path)

    def otool(self, output: str, archs: str = "arm64") -> bool:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "consumer"
            path.write_bytes(macho())
            with mock.patch.object(pe, "run", side_effect=lambda cmd: archs if cmd[1] == "lipo" else output):
                return pe.links_provider(path)

    def test_otool_listings_are_read_per_library(self) -> None:
        system = "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current version 1.0.0)\n"
        provider = ("\t@rpath/libvellum-skia-dawn-provider-0123456789ab.dylib "
                    "(compatibility version 0.0.0, current version 0.0.0, weak)\n")
        self.assertTrue(self.otool("consumer:\n" + provider + system))
        self.assertFalse(self.otool("consumer:\n" + system))
        self.assertTrue(self.otool("c (architecture arm64):\n" + system + provider))
        # The prefix in the inspected file's own path is not a dependency.
        self.assertFalse(self.otool("/b/libvellum-skia-dawn-provider-x/consumer:\n" + system))

    def test_every_slice_of_a_universal_consumer_must_be_listed(self) -> None:
        system = "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current version 1.0.0)\n"
        provider = ("\t@rpath/libvellum-skia-dawn-provider-0123456789ab.dylib "
                    "(compatibility version 0.0.0, current version 0.0.0)\n")
        both = "arm64 x86_64"
        listing = lambda arm, intel: (f"c (architecture arm64):\n{arm}c (architecture x86_64):\n{intel}")
        # A consumer that binds the provider in only one slice is found.
        self.assertTrue(self.otool(listing(system, system + provider), both))
        self.assertTrue(self.otool(listing(system + provider, system), both))
        self.assertFalse(self.otool(listing(system, system), both))
        # A missing slice, a slice header with no rows, a repeated or unexpected
        # slice must not be masked by another slice's rows.
        for output in ("c (architecture arm64):\n" + system + provider,
                       listing(system + provider, ""),
                       listing("", system + provider),
                       "c (architecture arm64):\n" + system + "c (architecture arm64):\n" + system + provider,
                       "c (architecture arm64):\n" + system + "c (architecture arm64e):\n" + system + provider,
                       "c:\n" + system + provider):
            with self.assertRaises(pe.InspectionError, msg=repr(output)):
                self.otool(output, both)
        # A thin file whose listing is labelled for another architecture omits
        # the real provider dependency from the scan.
        with self.assertRaises(pe.InspectionError):
            self.otool("c (architecture arm64):\n" + system + provider, "x86_64")
        self.assertTrue(self.otool("c (architecture x86_64):\n" + system + provider, "x86_64"))
        # A thin file with a second slice's listing is not what lipo reported.
        with self.assertRaises(pe.InspectionError):
            self.otool(listing(system, system + provider), "arm64")

    def test_a_blank_or_unrecognised_otool_listing_is_an_error(self) -> None:
        system = "\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current version 1.0.0)\n"
        for output in ("", "\n", "consumer:\n", "consumer:\nlibvellum-skia-dawn-provider\n",
                       system, "consumer:\n\t/usr/lib/libSystem.B.dylib\n",
                       "consumer:\n" + system + "garbage\n",
                       "consumer:\n\t@rpath/libvellum-skia-dawn-provider-0123456789ab.dylib\n" + system):
            with self.assertRaises(pe.InspectionError, msg=repr(output)):
                self.otool(output)

    def test_an_unreadable_consumer_beside_a_healthy_one_fails_the_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("a", "b"):
                (Path(tmp) / name).write_bytes(macho())
            healthy = "a:\n\t@rpath/libvellum-skia-dawn-provider-0123456789ab.dylib " \
                      "(compatibility version 0.0.0, current version 0.0.0)\n"
            outputs = iter([healthy, ""])
            with mock.patch.object(pe, "run", side_effect=lambda cmd: "arm64" if cmd[1] == "lipo" else next(outputs)):
                with self.assertRaises(pe.InspectionError):
                    pe.consumers([Path(tmp)])


class UniversalSliceCommandTests(unittest.TestCase):
    """collect, public and prune over a two-slice provider: a symbol the
    provider defines strong in one slice and not in the other is still owed
    in the other slice, and `prune` may drop only what every slice defines
    strong."""
    ONLY_ARM = "__ZN6vellum4view9arm_onlyEv"
    BOTH = "__ZN6vellum4view4bothEv"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.strong = {"arm64": pe.Definitions({self.ONLY_ARM, self.BOTH}),
                       "x86_64": pe.Definitions({self.BOTH})}
        self.consumer = self.root / "consumer"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def slices(self, provider, link_maps, binaries=()):
        for arch in ("arm64", "x86_64"):
            yield arch, self.root / f"{arch}.map", list(binaries), True

    def patched(self):
        class Stack(contextlib.ExitStack):
            pass
        stack = Stack()
        stack.enter_context(mock.patch.object(pe, "build_slices", self.slices))
        stack.enter_context(mock.patch.object(
            pe, "map_definitions", lambda link_map, provider, arch, universal=False: self.strong[arch]))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        return stack

    def test_collect_unions_what_each_slice_still_needs(self) -> None:
        out = self.root / "collected"
        with self.patched(), mock.patch.object(pe, "consumers", return_value=[self.consumer]), \
                mock.patch.object(pe, "needed", lambda binaries, provider, arch, definitions:
                                  {self.ONLY_ARM, self.BOTH}):
            self.assertEqual(pe.main(["collect", "--provider", "/b/p.dylib", "--provider-map", "a.map",
                                      "--provider-map", "b.map", "--out", str(out), str(self.root)]), 0)
        # Strong in arm64, needed (so not strong) in x86_64: it must be collected.
        self.assertEqual(out.read_text(encoding="utf-8").split(), [self.ONLY_ARM])

    def test_public_unions_what_each_slice_still_needs(self) -> None:
        out = self.root / "public"
        args = ["public", "--prefix", str(self.root), "--provider", "/b/p.dylib",
                "--provider-map", "a.map", "--provider-map", "b.map", "--out", str(out)]
        with self.patched(), mock.patch.object(pe, "public_symbols", lambda *a: ({self.ONLY_ARM, self.BOTH}, [])):
            self.assertEqual(pe.main(args), 0)
        self.assertEqual([line for line in out.read_text(encoding="utf-8").split("\n")
                          if line and not line.startswith("#")], [self.ONLY_ARM])

    def test_prune_keeps_a_symbol_that_is_strong_in_only_one_slice(self) -> None:
        manifests = self.root / "manifests"
        manifests.mkdir()
        (manifests / "a.symbols").write_text(f"# header\n{self.ONLY_ARM}\n{self.BOTH}\n", encoding="utf-8")
        with self.patched():
            self.assertEqual(pe.main(["prune", "--provider", "/b/p.dylib", "--provider-map", "a.map",
                                      "--provider-map", "b.map", "--manifests", str(manifests)]), 0)
        self.assertEqual((manifests / "a.symbols").read_text(encoding="utf-8"),
                         f"# header\n{self.ONLY_ARM}\n")


class LinkMapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.map = Path(self.tmp.name) / "provider.map"
        self.provider = Path("/b/libvellum-skia-dawn-provider-0123456789ab.dylib")
        self.exports = f"x [arm64]:\n    -exports:\n        offset      symbol\n" \
                       f"        0x00002000  {VIEW}\n        0x00002008  {RUNTIME} [weak-def]\n"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def definitions(self, text: str, arch: str = "arm64") -> set[str]:
        self.map.write_text(text, encoding="utf-8")
        with mock.patch.object(pe, "run", return_value=self.exports.replace("[arm64]", f"[{arch}]")):
            return pe.map_definitions(self.map, self.provider, arch)

    def test_an_intel_map_reads_and_refuses_an_arm_slice(self) -> None:
        text = link_map_text(self.provider.name, {VIEW: 0x2000, RUNTIME: 0x2008}, dead=(STATIC,))
        intel = text.replace("# Arch: arm64", "# Arch: x86_64").replace("<<dead>>\t", "<<dead>> \t")
        self.assertEqual(self.definitions(intel, "x86_64"), {VIEW, RUNTIME, STATIC})
        with self.assertRaisesRegex(pe.InspectionError, "expected arm64, found x86_64"):
            self.definitions(intel)

    def test_universal_check_does_not_use_the_other_slices_export(self) -> None:
        intel = self.map.with_name("vellum-skia-dawn-provider-Release-x86_64.map")
        self.map = self.map.with_name("vellum-skia-dawn-provider-Release-arm64.map")
        self.map.write_text(link_map_text("/tmp/ld/libvellum-skia-dawn-provider-0123456789ab-arm64.out", {VIEW: 0x2000, RUNTIME: 0x2008}))
        intel.write_text(link_map_text("/tmp/ld/libvellum-skia-dawn-provider-0123456789ab-x86_64-a1B2c3.out", {VIEW: 0x2000}, dead=(RUNTIME,))
                         .replace("# Arch: arm64", "# Arch: x86_64"))
        rules = self.map.with_name("rules")
        rules.write_text("__ZN6vellum*\n")
        consumer = self.map.with_name("consumer")

        def fake_run(cmd):
            if cmd[1] == "lipo":
                return "arm64 x86_64\n"
            if cmd[0] == "nm":
                return ""
            arch = cmd[3]
            if "-fixups" in cmd:
                table = FIXUPS if arch == "arm64" else FIXUPS.replace(VIEW, RUNTIME)
                return table.replace("[arm64]", f"[{arch}]")
            listing = self.exports.replace(" [weak-def]", "")
            if arch == "x86_64":
                listing = listing.replace(f"        0x00002008  {RUNTIME}\n", "")
            return listing.replace("[arm64]", f"[{arch}]")

        argv = ["check", "--exports", str(rules), "--build-dir", self.tmp.name,
                "--provider", str(self.provider), "--provider-map", str(self.map)]
        with mock.patch.object(pe, "consumers", return_value=[consumer]), \
                mock.patch.object(pe, "run", side_effect=fake_run), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(pe.main(argv), 2)
            self.assertIn("link maps: expected ['arm64', 'x86_64']", err.getvalue())
            self.assertEqual(pe.main(argv + ["--provider-map", str(intel)]), 1)
            self.assertIn("in-tree x86_64 consumer(s) need", err.getvalue())
            self.assertIn(RUNTIME, err.getvalue())

    def test_universal_slice_maps_must_come_from_the_providers_own_link(self) -> None:
        arm = self.map.with_name("vellum-skia-dawn-provider-Release-arm64.map")
        intel = self.map.with_name("vellum-skia-dawn-provider-Release-x86_64.map")
        text = link_map_text("/tmp/ld/provider-arm64.out", {VIEW: 0x2000})
        intel_text = link_map_text("/tmp/ld/provider-x86_64.out", {VIEW: 0x2000}).replace("# Arch: arm64", "# Arch: x86_64")
        arm.write_text(text)
        intel.write_text(intel_text)
        self.assertEqual(maps_by_arch([arm, intel], ["arm64", "x86_64"]), {"arm64": arm, "x86_64": intel})
        # Same exports and offsets, but the x86_64 map is another link's output.
        for other in ("/tmp/other/provider-x86_64.out", "/tmp/ld/unrelated-x86_64.out",
                      "/tmp/ld/provider-arm64.out", "/tmp/ld/provider.dylib"):
            with self.subTest(other=other):
                intel.write_text(intel_text.replace("/tmp/ld/provider-x86_64.out", other))
                with self.assertRaises(InspectionError):
                    maps_by_arch([arm, intel], ["arm64", "x86_64"])
        # Matching exports from a map that is not the provider's own file name.
        intel.write_text(intel_text)
        stranger = self.map.with_name("libother-x86_64.map")
        stranger.write_text(intel_text)
        with self.assertRaisesRegex(InspectionError, "not the provider's x86_64 link map"):
            maps_by_arch([arm, stranger], ["arm64", "x86_64"])
        # The per-slice match needs the slice's own architecture in the output name.
        with self.assertRaisesRegex(InspectionError, "map of"):
            match_map(arm, "/tmp/ld/provider-x86_64.out", self.provider, "arm64", True,
                      {VIEW: 0x2000}, {VIEW: {0x2000}})
        with self.assertRaisesRegex(InspectionError, "map of"):
            match_map(arm, "/tmp/ld/other.out", self.provider, "arm64", True,
                      {VIEW: 0x2000}, {VIEW: {0x2000}})

    def test_a_complete_pair_of_another_images_maps_is_rejected(self) -> None:
        # Both slices agree with each other and with the exports, but name the
        # output of a different image than the provider inspected.
        for arch in ("arm64", "x86_64"):
            with self.subTest(arch=arch):
                for stem in ("libother", "libvellum-skia-dawn-provider", "libvellum-skia-dawn-provider-0123"):
                    with self.assertRaisesRegex(InspectionError, "not of libvellum-skia-dawn-provider"):
                        match_map(self.map, f"/tmp/ld/{stem}-{arch}-a1B2c3.out", self.provider, arch, True,
                                  {VIEW: 0x2000}, {VIEW: {0x2000}})
                match_map(self.map, f"/tmp/ld/libvellum-skia-dawn-provider-0123456789ab-{arch}.out",
                          self.provider, arch, True, {VIEW: 0x2000}, {VIEW: {0x2000}})

    def test_the_providers_own_map_gives_kept_and_dead_definitions(self) -> None:
        text = link_map_text(self.provider.name, {VIEW: 0x2000, RUNTIME: 0x2008, GUARD: 0x2010},
                             dead=(STATIC,))
        self.assertEqual(self.definitions(text), {VIEW, RUNTIME, GUARD, STATIC})

    def test_a_map_of_another_image_is_an_error(self) -> None:
        text = link_map_text("libvellum-skia-dawn-provider-ffffffffffff.dylib",
                             {VIEW: 0x2000, RUNTIME: 0x2008})
        with self.assertRaises(pe.InspectionError):
            self.definitions(text)

    def test_a_stale_or_partial_map_is_an_error(self) -> None:
        # Another link of the same name: an export at another address.
        with self.assertRaises(pe.InspectionError):
            self.definitions(link_map_text(self.provider.name, {VIEW: 0x2000, RUNTIME: 0x3000}))
        # A partial map: an exported symbol has no kept record.
        with self.assertRaises(pe.InspectionError):
            self.definitions(link_map_text(self.provider.name, {VIEW: 0x2000}))
        # Cut off mid-record.
        whole = link_map_text(self.provider.name, {VIEW: 0x2000, RUNTIME: 0x2008}, dead=(STATIC,))
        with self.assertRaises(pe.InspectionError):
            self.definitions(whole[:-5])

    def test_a_string_literal_name_with_line_separator_characters_is_one_record(self) -> None:
        # ld names a string literal by its contents, so a record can hold any
        # character but a newline.
        literal = "literal string: a\rb\x0bc\x0cd\x1de\u2028f"
        text = link_map_text(self.provider.name, {VIEW: 0x2000, RUNTIME: 0x2008, literal: 0x2100},
                             dead=("literal string: \x0c\x0c",))
        self.map.write_bytes(text.encode("utf-8"))
        with mock.patch.object(pe, "run", return_value=self.exports):
            found = pe.map_definitions(self.map, self.provider, "arm64")
        self.assertIn(literal, found)
        self.assertIn("literal string: \x0c\x0c", found)

    def test_a_record_naming_an_unlisted_input_is_an_error(self) -> None:
        whole = link_map_text(self.provider.name, {VIEW: 0x2000, RUNTIME: 0x2008})
        with self.assertRaises(pe.InspectionError):
            self.definitions(whole.replace(f"[  1] {VIEW}", f"[  7] {VIEW}"))
        with self.assertRaises(pe.InspectionError):
            self.definitions(whole.replace("[  1] /usr/lib/libSystem.tbd", "[  1]"))

    def complete(self, dead: tuple[str, ...], inputs: tuple[str, ...], nm: dict[str, str]) -> set[str]:
        """map_definitions over a map listing `inputs`, with nm reading `nm`."""
        self.map.write_text(link_map_text(self.provider.name, {VIEW: 0x2000, RUNTIME: 0x2008},
                                          dead=dead, inputs=inputs), encoding="utf-8")

        def fake_run(cmd: list[str]) -> str:
            return nm[cmd[-1]] if cmd[0] == "nm" else self.exports
        with mock.patch.object(pe, "run", side_effect=fake_run):
            return pe.map_definitions(self.map, self.provider, "arm64")

    def test_a_map_must_record_every_owned_definition_its_inputs_carry(self) -> None:
        obj = Path(self.tmp.name) / "unit.o"
        obj.write_bytes(b"")
        nm = {str(obj): nm_m(VIEW, STATIC, "_free_function", "__ZN4pulp1xEv")
              + "0000000000000000 (__TEXT,__text) non-external ltmp0\n"}
        self.assertIn(STATIC, self.complete((STATIC,), (str(obj),), nm))
        # The map kept every export but lost the dead-stripped STATIC record.
        with self.assertRaisesRegex(pe.InspectionError, "omits 1 Vellum-owned"):
            self.complete((), (str(obj),), nm)

    def test_strong_definitions_leave_out_weak_and_hidden_ones(self) -> None:
        out = ("\nunit.o:\n"
               f"0000000000001000 (__TEXT,__text) external {VIEW}\n"
               f"0000000000001010 (__TEXT,__text) weak external {GUARD}\n"
               f"0000000000001020 (__DATA,__data) weak private external {STATIC}\n"
               "0000000000001030 (__TEXT,__text) external __ZN4skia4drawEv\n")
        found = pe._nm_globals(out, None)
        self.assertEqual(found.strong, {VIEW})
        self.assertEqual(found.weak, {GUARD, STATIC})
        self.assertEqual(found.hidden, {STATIC})

    def test_annotated_definitions_are_read_by_name(self) -> None:
        # nm prints a cold or no-dead-strip definition with a marker before its
        # name; the name is what counts.
        out = ("\nunit.o:\n"
               f"0000000000001000 (__TEXT,__text) external [cold func] {VIEW}\n"
               f"0000000000001010 (__TEXT,__text) external [no dead strip] {RUNTIME}\n")
        found = pe._nm_globals(out, None)
        self.assertEqual(found.strong, {VIEW, RUNTIME})

    def test_link_list_leaves_out_a_skipped_archive_member(self) -> None:
        archive = Path(self.tmp.name) / "libevents.a"
        archive.write_bytes(b"!<arch>\n")
        rules = Path(self.tmp.name) / "rules"
        rules.write_text("_vellum_*\n", encoding="utf-8")
        out = Path(self.tmp.name) / "list"
        nm = f"\nloop.cpp.o:\n{nm_m(VIEW)}\nservice_discovery.cpp.o:\n{nm_m(RUNTIME)}"
        with mock.patch.object(pe, "run", return_value=nm):
            self.assertEqual(pe.main(["link-list", "--rules", str(rules), "--out", str(out),
                                      "--skip-member", "service_discovery.cpp.o", str(archive)]), 0)
        lines = out.read_text(encoding="utf-8").splitlines()
        self.assertIn(pe.literal_pattern(VIEW), lines)
        self.assertNotIn(pe.literal_pattern(RUNTIME), lines)

    def link_list_inputs(self) -> tuple[Path, Path, Path, Path]:
        obj = Path(self.tmp.name) / "unit.o"
        obj.write_bytes(b"")
        archive = Path(self.tmp.name) / "libunit.a"
        archive.write_bytes(b"!<arch>\n")
        rules = Path(self.tmp.name) / "rules"
        rules.write_text("_vellum_*\n", encoding="utf-8")
        return obj, archive, rules, Path(self.tmp.name) / "list"

    def test_link_list_adds_the_strong_definitions_to_the_rules(self) -> None:
        obj, archive, rules, out = self.link_list_inputs()
        with mock.patch.object(pe, "run", return_value=nm_m(VIEW, hidden=(STATIC,))):
            self.assertEqual(pe.main(["link-list", "--rules", str(rules), "--out", str(out),
                                      str(obj), str(archive)]), 0)
        lines = out.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "_vellum_*")
        self.assertIn(pe.literal_pattern(VIEW), lines)
        self.assertNotIn(pe.literal_pattern(STATIC), lines)
        missing = Path(self.tmp.name) / "gone.o"
        self.assertEqual(pe.main(["link-list", "--rules", str(rules), "--out", str(out),
                                  str(missing), str(archive)]), 2)

    def test_link_list_fails_without_a_static_library_or_a_strong_definition(self) -> None:
        obj, archive, rules, out = self.link_list_inputs()
        with mock.patch.object(pe, "run", return_value=nm_m(VIEW)):
            # Objects alone: the provider's archives were not passed.
            self.assertEqual(pe.main(["link-list", "--rules", str(rules), "--out", str(out), str(obj)]), 2)
            self.assertEqual(pe.main(["link-list", "--rules", str(rules), "--out", str(out)]), 2)
        with mock.patch.object(pe, "run", return_value=nm_m(hidden=(STATIC,))):
            # Inputs that define nothing exportable.
            self.assertEqual(pe.main(["link-list", "--rules", str(rules), "--out", str(out),
                                      str(obj), str(archive)]), 2)
        self.assertFalse(out.exists())

    def test_link_list_reports_a_definition_it_cannot_list(self) -> None:
        obj, archive, rules, out = self.link_list_inputs()
        odd = "__ZN6vellum4oddsIXadL_Z1fv]EEEvv"
        with mock.patch.object(pe, "run", return_value=nm_m(VIEW, odd)), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(pe.main(["link-list", "--rules", str(rules), "--out", str(out),
                                      str(obj), str(archive)]), 0)
        self.assertIn("1 strong definition(s) not exported", err.getvalue())
        self.assertIn(odd, err.getvalue())
        self.assertNotIn(odd, out.read_text(encoding="utf-8"))

    def test_a_symbol_compiled_hidden_is_a_definition_marked_hidden(self) -> None:
        obj = Path(self.tmp.name) / "unit.o"
        obj.write_bytes(b"")
        found = self.complete((STATIC, GUARD), (str(obj),), {str(obj): nm_m(VIEW, hidden=(STATIC, GUARD))})
        self.assertIn(STATIC, found)
        self.assertEqual(found.hidden, {STATIC, GUARD})

    def test_only_the_archive_members_the_link_loaded_count(self) -> None:
        archive = Path(self.tmp.name) / "libunit.a"
        archive.write_bytes(b"")
        nm = {str(archive): f"\nloaded.o:\n{nm_m(STATIC)}\nunloaded.o:\n{nm_m(GUARD)}"}
        member = f"{archive}(loaded.o)"
        self.assertIn(STATIC, self.complete((STATIC,), (member,), nm))
        with self.assertRaises(pe.InspectionError):
            self.complete((), (member,), nm)

    def test_a_relative_input_is_read_beside_the_map_and_a_missing_one_is_an_error(self) -> None:
        (Path(self.tmp.name) / "CMakeFiles").mkdir()
        (Path(self.tmp.name) / "CMakeFiles" / "unit.o").write_bytes(b"")
        nm = {str(self.map.parent / "CMakeFiles/unit.o"): nm_m(STATIC)}
        self.assertIn(STATIC, self.complete((STATIC,), ("CMakeFiles/unit.o",), nm))
        with self.assertRaisesRegex(pe.InspectionError, "missing"):
            self.complete((STATIC,), ("CMakeFiles/gone.o",), nm)

    def test_a_malformed_symbol_record_is_an_error(self) -> None:
        whole = link_map_text(self.provider.name, {VIEW: 0x2000, RUNTIME: 0x2008}, dead=(STATIC,))
        for bad in ("garbage", "0x1\t[  1] name", f"<<dead>>\t0x00000008\t[  1] {GUARD}"):
            text = whole.replace("# Dead Stripped Symbols:", bad + "\n# Dead Stripped Symbols:")
            with self.assertRaises(pe.InspectionError, msg=bad):
                self.definitions(text)
        with self.assertRaises(pe.InspectionError):
            self.definitions(whole + "0x00002000\t0x00000008\t[  1] " + GUARD + "\n")
        with self.assertRaises(pe.InspectionError):
            self.definitions("# Symbols:\n0x1\t0x8\t[  1] x\n")


class LiteralPatternTests(unittest.TestCase):
    def test_a_literal_pattern_matches_only_its_symbol(self) -> None:
        import fnmatch
        pattern = pe.literal_pattern(VIEW)
        self.assertNotEqual(pattern, VIEW)
        self.assertTrue(fnmatch.fnmatchcase(VIEW, pattern))
        self.assertFalse(fnmatch.fnmatchcase(VIEW + "x", pattern))
        self.assertFalse(fnmatch.fnmatchcase(VIEW[:-1], pattern))

    def test_a_symbol_with_a_wildcard_character_is_refused(self) -> None:
        for symbol in ("__ZN6vellum*", "__ZN6vellum?x", "__ZN6vellum[1]", "a b", ""):
            with self.assertRaises(pe.UsageError):
                pe.literal_pattern(symbol)


class ExportListTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.manifests = root / "consumers"
        self.manifests.mkdir()
        (self.manifests / "a.symbols").write_text(f"{VIEW}\n{STATIC}\n", encoding="utf-8")
        (self.manifests / "b.symbols").write_text(f"{GUARD}\n_vellum_version\n", encoding="utf-8")
        self.exports = root / "provider.exports"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self) -> int:
        return pe.main(["write", "--manifests", str(self.manifests), "--out", str(self.exports)])

    def check(self) -> int:
        return pe.main(["check", "--manifests", str(self.manifests), "--exports", str(self.exports)])

    def test_the_written_list_covers_every_manifest(self) -> None:
        self.assertEqual(self.write(), 0)
        self.assertEqual(self.check(), 0)
        rules = pe.export_rules(self.exports)
        self.assertIn(pe.literal_pattern(VIEW), rules)
        self.assertIn(pe.literal_pattern(GUARD), rules)
        # The C entry points stay a pattern, not an enumerated list.
        self.assertIn("_vellum_*", rules)
        self.assertNotIn("_vellum_version", rules)

    def test_a_needed_symbol_missing_from_the_list_fails_the_check(self) -> None:
        self.write()
        text = self.exports.read_text(encoding="utf-8").replace(f"{pe.literal_pattern(STATIC)}\n", "")
        self.exports.write_text(text, encoding="utf-8")
        self.assertEqual(self.check(), 1)

    def test_a_list_that_differs_from_the_manifests_is_stale(self) -> None:
        self.write()
        (self.manifests / "c.symbols").write_text(f"{RUNTIME}\n", encoding="utf-8")
        argv = ["write", "--manifests", str(self.manifests), "--out", str(self.exports), "--check"]
        self.assertEqual(pe.main(argv), 1)
        self.assertEqual(self.check(), 1)
        self.write()
        self.assertEqual(pe.main(argv), 0)

    def test_a_list_with_an_extra_export_is_stale(self) -> None:
        self.write()
        with self.exports.open("a", encoding="utf-8") as handle:
            handle.write(pe.literal_pattern(RUNTIME) + "\n")
        self.assertEqual(self.check(), 1)

    def build_check(self, argv_manifests: list[str], need: set[str], exported: set[str],
                    default: Path | None = None) -> int:
        argv = ["check", *argv_manifests, "--exports", str(self.exports),
                "--build-dir", self.tmp.name, "--provider", "/tmp/provider",
                "--provider-map", "/tmp/provider.map"]
        with mock.patch.object(pe, "consumers", return_value=[Path("/tmp/consumer")]), \
                mock.patch.object(pe, "build_slices", return_value=[("arm64", Path("/tmp/provider.map"), [Path("/tmp/consumer")], False)]), \
                mock.patch.object(pe, "map_definitions", return_value=need), \
                mock.patch.object(pe, "needed", return_value=need), \
                mock.patch.object(pe, "image_exports", return_value=exported), \
                mock.patch.object(pe, "weak_exports", return_value=[]), \
                mock.patch.object(pe, "run", return_value=""), \
                mock.patch.object(pe, "DEFAULT_MANIFESTS", default or Path(self.tmp.name) / "absent"):
            return pe.main(argv)

    def test_a_build_check_reads_the_built_exports(self) -> None:
        self.write()
        manifests = ["--manifests", str(self.manifests)]
        self.assertEqual(self.build_check(manifests, {VIEW}, {VIEW}), 0)
        # The source list names RUNTIME, but the built provider does not export
        # it: the built image decides.
        self.assertEqual(self.build_check(manifests, {VIEW, RUNTIME}, {VIEW}), 1)
        argv = ["check", *manifests, "--exports", str(self.exports), "--build-dir", self.tmp.name,
                "--provider", "/tmp/provider"]
        self.assertEqual(pe.main(argv), 2)  # no --provider-map

    def weak_check(self, weak: int, *extra: str, nm_weak: int | None = None, nm_private: int = 0) -> int:
        exports = "x [arm64]:\n    -exports:\n        offset      symbol\n" + "".join(
            f"        0x{0x1000 + i:08X}  __ZN6vellum6inline{i}Ev [weak-def]\n" for i in range(weak)) + \
            f"        0x00000F00  {VIEW}\n"
        nm = "".join(f"{0x1000 + i:016x} (__TEXT,__text) weak external __ZN6vellum6inline{i}Ev\n"
                     for i in range(weak if nm_weak is None else nm_weak))
        nm += "".join(f"{0x2000 + i:016x} (__TEXT,__text) weak private external __ZN6vellum6hidden{i}Ev\n"
                      for i in range(nm_private))
        self.write()
        argv = ["check", "--manifests", str(self.manifests), "--exports", str(self.exports),
                "--build-dir", self.tmp.name, "--provider", "/tmp/provider",
                "--provider-map", "/tmp/provider.map", *extra]
        with mock.patch.object(pe, "consumers", return_value=[Path("/tmp/consumer")]), \
                mock.patch.object(pe, "build_slices", return_value=[("arm64", Path("/tmp/provider.map"), [Path("/tmp/consumer")], False)]), \
                mock.patch.object(pe, "map_definitions", return_value={VIEW}), \
                mock.patch.object(pe, "needed", return_value={VIEW}), \
                mock.patch.object(pe, "run", side_effect=lambda cmd: nm if cmd[0] == "nm" else exports):
            return pe.main(argv)

    def test_the_provider_may_export_no_weak_definition(self) -> None:
        self.assertEqual(self.weak_check(0), 0)
        self.assertEqual(self.weak_check(1), 1)
        # A namespace-wide rule exported about 2,000.
        self.assertEqual(self.weak_check(2090), 1)
        self.assertEqual(self.weak_check(2090, "--max-weak-exports", "3000"), 0)

    def test_the_two_weak_readers_must_agree(self) -> None:
        # A changed dyld_info listing would read as no weak exports and pass;
        # nm's view of the same image must agree with it.
        self.assertEqual(self.weak_check(3, "--max-weak-exports", "3", nm_weak=3), 0)
        self.assertEqual(self.weak_check(0, nm_weak=3), 2)
        self.assertEqual(self.weak_check(3, nm_weak=0), 2)

    def test_a_weak_private_extern_is_not_an_export(self) -> None:
        # nm can list a retained weak definition the provider keeps hidden;
        # dyld_info does not export it, so the two readers still agree.
        self.assertEqual(self.weak_check(3, "--max-weak-exports", "3", nm_private=2), 0)
        self.assertEqual(self.weak_check(0, nm_private=4), 0)
        # An exported weak definition nm sees and dyld_info misses still fails.
        self.assertEqual(self.weak_check(0, nm_weak=1, nm_private=2), 2)

    def test_a_weak_thread_local_is_refused(self) -> None:
        # dyld_info lists a thread-local variable as [per-thread], not weak, but
        # one is enough to put the provider in dyld's weak search.
        tlv = "0000000000003000 (__DATA,__thread_vars) weak external __ZN6vellum3tlvE\n"
        out = ("x [arm64]:\n    -exports:\n        offset      symbol\n"
               "        0x00003000  __ZN6vellum3tlvE [per-thread]\n"
               f"        0x00000F00  {VIEW}\n")
        self.write()
        argv = ["check", "--manifests", str(self.manifests), "--exports", str(self.exports),
                "--build-dir", self.tmp.name, "--provider", "/tmp/provider", "--provider-map", "/tmp/provider.map"]
        with mock.patch.object(pe, "consumers", return_value=[Path("/tmp/consumer")]), \
                mock.patch.object(pe, "build_slices", return_value=[("arm64", Path("/tmp/provider.map"), [Path("/tmp/consumer")], False)]), \
                mock.patch.object(pe, "map_definitions", return_value={VIEW}), \
                mock.patch.object(pe, "needed", return_value={VIEW}), \
                mock.patch.object(pe, "run", side_effect=lambda cmd: tlv if cmd[0] == "nm" else out):
            self.assertEqual(pe.main(argv), 1)
            self.assertEqual(pe.main([*argv, "--max-weak-exports", "1"]), 0)

    def test_only_weak_definitions_count(self) -> None:
        out = ("x [arm64]:\n    -exports:\n        offset      symbol\n"
               "        0x00001000  __ZN6vellum1aEv [weak-def]\n"
               "        0x00001008  __ZN6vellum1bEv\n"
               "        0x00001010  __ZN6vellum1cEv [weak-def] [per-thread]\n"
               "        0x00001018  __ZN6vellum1dEv [per-thread]\n"
               "        [re-export] _wgpuCreateInstance (from libdawn)\n")
        with mock.patch.object(pe, "run", return_value=out):
            self.assertEqual(pe.weak_exports(Path("/tmp/p"), "arm64"), ["__ZN6vellum1aEv", "__ZN6vellum1cEv"])

    def test_a_hand_written_list_before_any_manifest_needs_none(self) -> None:
        self.exports.write_text("# Vellum.\n__ZN6vellum*\n", encoding="utf-8")
        self.assertEqual(self.build_check([], {VIEW}, {VIEW}), 0)
        self.assertEqual(self.build_check([], {VIEW, RUNTIME}, {VIEW}), 1)

    def test_a_generated_list_requires_its_manifests(self) -> None:
        self.write()
        # The default manifest directory deleted, or replaced by a file.
        self.assertEqual(self.build_check([], {VIEW}, {VIEW}), 2)
        stand_in = Path(self.tmp.name) / "file"
        stand_in.write_text(f"{VIEW}\n", encoding="utf-8")
        self.assertEqual(self.build_check([], {VIEW}, {VIEW}, default=stand_in), 2)
        self.assertEqual(self.build_check([], {VIEW}, {VIEW}, default=self.manifests), 0)

    def test_an_explicit_manifest_path_is_required(self) -> None:
        self.exports.write_text("# Vellum.\n__ZN6vellum*\n", encoding="utf-8")
        absent = ["--manifests", str(Path(self.tmp.name) / "absent")]
        self.assertEqual(self.build_check(absent, {VIEW}, {VIEW}), 2)

    def test_no_manifests_is_a_usage_error_not_a_pass(self) -> None:
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        self.assertEqual(pe.main(["check", "--manifests", str(empty), "--exports", str(self.exports)]), 2)

    def test_a_missing_export_list_is_a_usage_error(self) -> None:
        self.assertEqual(pe.main(["check", "--manifests", str(self.manifests),
                                  "--exports", str(Path(self.tmp.name) / "absent")]), 2)


PROVIDER_SOURCE = """\
namespace vellum {
inline int& counter() { static int value = 0; return value; }
int keep() { return 1; }
int bump() { return ++counter(); }
}
"""

CONSUMER_SOURCE = """\
namespace vellum {
inline int& counter() { static int value = 0; return value; }
int keep();
}
int main() { return vellum::keep() + ++vellum::counter(); }
"""

STATIC_SYMBOL = "__ZZN6vellum7counterEvE5value"
KEEP = "__ZN6vellum4keepEv"
BUMP = "__ZN6vellum4bumpEv"


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("clang++") and shutil.which("xcrun"),
                     "needs the macOS toolchain to link a fixture provider")
class LinkedControlTests(unittest.TestCase):
    """A real provider and consumer that share a Vellum inline static, linked
    with -dead_strip and a link map the way the provider is."""

    def build(self, root: Path, exports: list[str], provider_flags: tuple[str, ...] = (),
              generate: bool = False, provider_source: str = PROVIDER_SOURCE,
              consumer_source: str = CONSUMER_SOURCE, arch: str = platform.machine()) -> list[str]:
        (root / "provider.cpp").write_text(provider_source, encoding="utf-8")
        (root / "consumer.cpp").write_text(consumer_source, encoding="utf-8")
        list_file = root / "exports"
        list_file.write_text(pe.render(set(exports)), encoding="utf-8")
        link_list = list_file
        provider = root / "libvellum-skia-dawn-provider-0123456789ab.dylib"
        link_map = root / "provider.map"
        # Compiled, then linked, as a build does: the map names the object,
        # and the check reads the object's definitions back.
        subprocess.run(["clang++", "-arch", arch, "-std=c++17", "-O1", *provider_flags, "-c", str(root / "provider.cpp"),
                        "-o", str(root / "provider.o")], check=True, capture_output=True)
        if generate:
            # As the provider's pre-link step does: the committed rules plus
            # the strong definitions of the link's own inputs.
            link_list = root / "link.exports"
            # The provider's inputs include static libraries, as a build's do.
            subprocess.run(["libtool", "-static", "-o", str(root / "libprovider.a"), str(root / "provider.o")],
                           check=True, capture_output=True)
            self.assertEqual(pe.main(["link-list", "--rules", str(list_file), "--out", str(link_list),
                                      str(root / "libprovider.a")]), 0)
        subprocess.run(["clang++", "-arch", arch, "-dynamiclib", str(root / "provider.o"),
                        "-o", str(provider), "-install_name",
                        "@rpath/libvellum-skia-dawn-provider-0123456789ab.dylib",
                        "-Wl,-dead_strip", f"-Wl,-exported_symbols_list,{link_list}",
                        f"-Wl,-map,{link_map}"], check=True, capture_output=True)
        subprocess.run(["clang++", "-arch", arch, "-std=c++17", "-O1", str(root / "consumer.cpp"), "-o",
                        str(root / "consumer"), str(provider), f"-Wl,-rpath,{root}"],
                       check=True, capture_output=True)
        manifests = root / "consumers"
        manifests.mkdir()
        (manifests / "fixture.symbols").write_text("".join(f"{e}\n" for e in exports), encoding="utf-8")
        return ["check", "--manifests", str(manifests), "--exports", str(list_file),
                "--build-dir", str(root), "--provider", str(provider), "--provider-map", str(link_map)]

    def run_check(self, exports: list[str], provider_flags: tuple[str, ...] = (),
                  generate: bool = False) -> tuple[int, set[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            argv = self.build(Path(tmp), exports, provider_flags, generate)
            provider = Path(argv[argv.index("--provider") + 1])
            return pe.main(argv), pe.image_exports(provider, platform.machine())

    def test_the_shared_static_exported_is_covered_but_refused_as_weak(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status, exported = self.run_check([KEEP, STATIC_SYMBOL])
        self.assertIn(STATIC_SYMBOL, exported)
        self.assertIn("consumer(s) covered", stderr.getvalue())
        self.assertIn("exports 1 weak definitions", stderr.getvalue())
        self.assertEqual(status, 1)

    def test_a_shared_static_stripped_from_the_provider_still_fails(self) -> None:
        # Only keep() is exported: dead-stripping removes bump() and the
        # provider's copy of the static, so the trimmed image no longer
        # defines it. The link map still does, and the consumer still links.
        status, exported = self.run_check([KEEP])
        self.assertNotIn(STATIC_SYMBOL, exported)
        self.assertEqual(status, 1)

    def test_a_map_that_lost_a_dead_stripped_record_is_refused(self) -> None:
        # The provider strips its copy of the static, so only the map's
        # dead-stripped record shows the consumer coalesces with it. Without
        # that record the check would wrongly pass; the inputs prove it is lost.
        for arch in ("arm64", "x86_64"):
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as tmp:
                argv = self.build(Path(tmp), [KEEP], arch=arch)
                link_map = Path(argv[argv.index("--provider-map") + 1])
                lines = link_map.read_bytes().split(b"\n")
                kept = [line for line in lines
                        if not (line.startswith(b"<<dead>>") and line.endswith(STATIC_SYMBOL.encode()))]
                self.assertEqual(len(lines) - len(kept), 1)
                self.assertEqual(pe.main(argv), 1)
                link_map.write_bytes(b"\n".join(kept))
                self.assertEqual(pe.main(argv), 2)

    def test_a_static_the_provider_compiles_hidden_is_reported_not_failed(self) -> None:
        # With inline functions compiled hidden the provider's copy of the
        # static is a private extern: no list can export it, and the consumer
        # keeping its own copy is the compiler's choice. Default visibility
        # with the same list still fails (the next test).
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status, exported = self.run_check([KEEP, BUMP], ("-fvisibility-inlines-hidden",))
        self.assertNotIn(STATIC_SYMBOL, exported)
        self.assertEqual(status, 0)
        self.assertIn("compiles hidden", stderr.getvalue())
        self.assertIn(STATIC_SYMBOL, stderr.getvalue())

    LATER_PROVIDER = PROVIDER_SOURCE.replace("int keep() { return 1; }",
                                             "int keep() { return 1; }\nint later() { return 2; }")
    LATER_CONSUMER = """\
namespace vellum { int keep(); int later(); }
int main() { return vellum::keep() + vellum::later(); }
"""

    def test_a_strong_function_a_consumer_starts_calling_exports_without_a_list_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            argv = self.build(Path(tmp), [KEEP], generate=True, provider_source=self.LATER_PROVIDER,
                              consumer_source=self.LATER_CONSUMER)
            provider = Path(argv[argv.index("--provider") + 1])
            self.assertIn("__ZN6vellum5laterEv", pe.image_exports(provider, platform.machine()))
            self.assertEqual(pe.main(argv), 0)

    def test_without_the_generated_list_that_consumer_does_not_link(self) -> None:
        # The control for the test above: the committed list alone does not
        # name later(), so the consumer's link fails.
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(subprocess.CalledProcessError):
                self.build(Path(tmp), [KEEP], generate=False, provider_source=self.LATER_PROVIDER,
                           consumer_source=self.LATER_CONSUMER)

    def test_a_weak_static_still_needs_its_list_entry_with_the_generated_list(self) -> None:
        # The generated list exports strong definitions only: a
        # default-visibility weak static the consumer coalesces still fails.
        status, exported = self.run_check([KEEP], generate=True)
        self.assertIn(BUMP, exported)
        self.assertNotIn(STATIC_SYMBOL, exported)
        self.assertEqual(status, 1)

    # Two versions of a class defined in one source file. The older one's vtable
    # is weak and has another virtual function in the slot where the later one
    # has ready(). anchor() out of line would make the later one's strong, and
    # sits in the slot where the older one has ready().
    SURFACE_SOURCE = """\
namespace vellum {
int keep() { return 1; }
inline int shared = 0;
int* share() { return &shared; }
struct Surface { %s virtual int ready() { return 1; } %s };
%s
__attribute__((optnone, noinline)) int ask(Surface* surface) { return surface->ready(); }
}
extern "C" int vellum_%s_ready() { return vellum::ask(new vellum::Surface); }
"""
    OLDER = ("virtual int removed() { return 0; }", "", "")
    LATER_WEAK = ("", "", "")
    LATER_STRONG = ("", "virtual int anchor();", "int Surface::anchor() { return 0; }")
    TWO_PROVIDERS_HOST = """\
#include <dlfcn.h>
#include <cstdio>
int main(int, char** argv) {
    void* first = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    void* second = dlopen(argv[2], RTLD_NOW | RTLD_LOCAL);
    if (!first || !second) { std::puts(dlerror()); return 2; }
    std::printf("%d%d\\n", ((int (*)())dlsym(first, "ready"))(),
                ((int (*)())dlsym(second, "ready"))());
}
"""
    WEAK_VTABLES = "__ZTVN6vellum*\n"
    WEAK_SHARED = "__ZN6vellum6sharedE\n"

    def two_providers(self, *versions: tuple[tuple[str, str, str], str]) -> str:
        """Whether each provider version finds its own surface ready, as one
        digit each, when a host opens a plug-in linked to each, in this order,
        in one process. A version is its source and the export rules it adds."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugins = []
            for index, (source, extra_rules) in enumerate(versions):
                name = f"v{index}"
                (root / "rules").write_text(pe.render(set()) + extra_rules, encoding="utf-8")
                (root / f"{name}.cpp").write_text(self.SURFACE_SOURCE % (*source, name), encoding="utf-8")
                subprocess.run(["clang++", "-std=c++17", "-O1", "-c", str(root / f"{name}.cpp"),
                                "-o", str(root / f"{name}.o")], check=True, capture_output=True)
                subprocess.run(["libtool", "-static", "-o", str(root / f"{name}.a"), str(root / f"{name}.o")],
                               check=True, capture_output=True)
                self.assertEqual(pe.main(["link-list", "--rules", str(root / "rules"), "--out",
                                          str(root / f"{name}.exports"), str(root / f"{name}.a")]), 0)
                subprocess.run(["clang++", "-dynamiclib", str(root / f"{name}.o"), "-o",
                                str(root / f"{name}.dylib"), "-Wl,-dead_strip",
                                f"-Wl,-exported_symbols_list,{root / f'{name}.exports'}"],
                               check=True, capture_output=True)
                (root / "plugin.cpp").write_text(f'extern "C" int vellum_{name}_ready();\n'
                                                 f'extern "C" int ready() {{ return vellum_{name}_ready(); }}\n',
                                                 encoding="utf-8")
                plugins.append(str(root / f"{name}.plugin"))
                subprocess.run(["clang++", "-bundle", str(root / "plugin.cpp"), "-o", plugins[-1],
                                str(root / f"{name}.dylib")], check=True, capture_output=True)
            (root / "host.cpp").write_text(self.TWO_PROVIDERS_HOST, encoding="utf-8")
            subprocess.run(["clang++", "-std=c++17", str(root / "host.cpp"), "-o", str(root / "host")],
                           check=True, capture_output=True)
            return subprocess.run([str(root / "host"), *plugins], check=True, capture_output=True,
                                  text=True).stdout.strip()

    def test_a_later_provider_keeps_its_vtables_beside_an_older_one(self) -> None:
        older = (self.OLDER, self.WEAK_VTABLES)
        self.assertEqual(self.two_providers(older, (self.LATER_WEAK, "")), "11")
        # The control: a later provider that exports its weak vtable calls
        # through the older one's, and its surface is not ready.
        self.assertEqual(self.two_providers(older, (self.LATER_WEAK, self.WEAK_VTABLES)), "10")

    def test_an_older_provider_keeps_its_vtables_beside_a_later_one(self) -> None:
        older = (self.OLDER, self.WEAK_VTABLES)
        self.assertEqual(self.two_providers((self.LATER_STRONG, ""), older), "11")
        # The control: one weak export of any name puts the later provider in
        # dyld's search, and the older one's weak vtable finds its strong one.
        self.assertEqual(self.two_providers((self.LATER_STRONG, self.WEAK_SHARED), older), "10")

    # Across the provider's border: catch its exception by type, cast its knob to
    # a mixin, and have it cast the consumer's widget to that mixin. The base is
    # defined once, in the provider; the exception and the mixin are not.
    BORDER_HEADER = """\
#include <stdexcept>
namespace vellum {
struct Refused : std::runtime_error { using std::runtime_error::runtime_error; };
struct View { virtual ~View(); };
struct Shaded { virtual ~Shaded() = default; int shade = 1; };
struct Knob : View, Shaded { ~Knob() override; };
void refuse(); View* knob(); bool shaded(View*);
}
"""
    BORDER_PROVIDER = """\
namespace vellum {
View::~View() = default;
Knob::~Knob() = default;
void refuse() { throw Refused("no"); }
View* knob() { return new Knob; }
bool shaded(View* view) { return dynamic_cast<Shaded*>(view) != nullptr; }
}
"""
    BORDER_CONSUMER = """\
#include <cstdio>
struct Mine : vellum::View, vellum::Shaded {};
int main() {
    int caught = 0;
    try { vellum::refuse(); } catch (const vellum::Refused&) { caught = 1; } catch (const std::exception&) {}
    Mine mine;
    std::printf("%d%d%d\\n", caught, dynamic_cast<vellum::Shaded*>(vellum::knob()) != nullptr, vellum::shaded(&mine));
}
"""

    def border(self, arch: str, rules: str) -> tuple[str, list[str]]:
        """The consumer's three results, one digit each (empty when this host
        cannot run `arch`), and release_problems() of the provider."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "rules").write_text(rules, encoding="utf-8")
            (root / "p.cpp").write_text(self.BORDER_HEADER + self.BORDER_PROVIDER, encoding="utf-8")
            (root / "c.cpp").write_text(self.BORDER_HEADER + self.BORDER_CONSUMER, encoding="utf-8")
            build = ["clang++", "-arch", arch, "-std=c++17", "-O1"]
            for command in ([*build, "-c", str(root / "p.cpp"), "-o", str(root / "p.o")],
                            ["libtool", "-static", "-o", str(root / "p.a"), str(root / "p.o")]):
                subprocess.run(command, check=True, capture_output=True)
            self.assertEqual(pe.main(["link-list", "--rules", str(root / "rules"), "--out",
                                      str(root / "p.exports"), str(root / "p.a")]), 0)
            for command in ([*build, "-dynamiclib", str(root / "p.o"), "-o", str(root / PROVIDER), "-Wl,-dead_strip",
                             f"-Wl,-exported_symbols_list,{root / 'p.exports'}"],
                            [*build, str(root / "c.cpp"), str(root / PROVIDER), "-o", str(root / "c")]):
                subprocess.run(command, check=True, capture_output=True)
            runs = subprocess.run(["/usr/bin/arch", f"-{arch}", "/usr/bin/true"], capture_output=True).returncode == 0
            digits = subprocess.run([str(root / "c")], check=True, capture_output=True,
                                    text=True).stdout.strip() if runs else ""
            (root / "list").write_text("", encoding="utf-8")
            if arch == "x86_64":
                shared_typeinfo.record(root / PROVIDER, root / "list")
            with mock.patch.object(shared_typeinfo, "LIST", root / "list"):
                return digits, pe.release_problems(root / PROVIDER)

    def test_types_match_across_the_border_and_the_provider_may_ship(self) -> None:
        for arch in ("arm64", "x86_64"):
            with self.subTest(arch=arch):
                digits, problems = self.border(arch, pe.render(set()))
                self.assertIn(digits, ("111", ""))
                self.assertEqual(problems, [])

    def test_intel_types_do_not_match_when_typeinfo_is_private(self) -> None:
        # The control, and why Intel's weak typeinfo is allowed out.
        rules = "".join(line + "\n" for line in pe.render(set()).splitlines()
                        if line not in pe.TYPE_METADATA_PATTERNS)
        self.assertIn(self.border("x86_64", rules)[0], ("000", ""))
        self.assertIn(self.border("arm64", rules)[0], ("111", ""))

    def test_a_weak_vtable_export_may_not_ship(self) -> None:
        for arch in ("arm64", "x86_64"):
            with self.subTest(arch=arch):
                problems = self.border(arch, pe.render(set()) + self.WEAK_VTABLES)[1]
                self.assertEqual(len(problems), 1)
                # Refused and Shaded; the typeinfo Intel shares is not counted.
                self.assertIn(f"the {arch} slice of {PROVIDER} exports 2 weak definition(s)", problems[0])
                self.assertIn("such as __ZTVN6vellum", problems[0])

    SHARED_TYPES = """\
namespace vellum {
struct Plain { virtual ~Plain() = default; };
struct Other { virtual ~Other() = default; };
struct Pair %s { };
%s
Plain* plain() { return new Plain; }
Pair* pair() { return new Pair; }
}
"""

    def shared(self, root: Path, bases: str = ": Plain, Other", more: str = "", rules: str = "",
               archs: tuple[str, ...] = ("x86_64",), name: str = PROVIDER) -> list[str]:
        """release_problems() of a library with these types, against root/list,
        which the first library built there writes."""
        (root / "p.cpp").write_text(self.SHARED_TYPES % (bases, more), encoding="utf-8")
        (root / "exports").write_text("__ZN6vellum[1-9]*[a-z]Ev\n__ZTIN6vellum*\n__ZTSN6vellum*\n" + rules, encoding="utf-8")
        subprocess.run(["clang++", *(a for arch in archs for a in ("-arch", arch)), "-std=c++17", "-O1", "-dynamiclib",
                        str(root / "p.cpp"), "-o", str(root / name),
                        f"-Wl,-exported_symbols_list,{root / 'exports'}"], check=True, capture_output=True)
        committed = root / "list"
        if not committed.exists():
            committed.write_text("__ZTVN6vellum5OtherE reserved\n", encoding="utf-8")
            self.assertEqual(shared_typeinfo.record(root / name, committed), 3)
        with mock.patch.object(shared_typeinfo, "LIST", committed):
            return pe.release_problems(root / name)

    def test_intel_shares_only_recorded_types_with_the_same_bases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.shared(root), [])
            self.assertIn("__ZTIN6vellum4PairE multiple 0 N6vellum5PlainE@2 N6vellum5OtherE@2050",
                          (root / "list").read_text(encoding="utf-8"))
            for bases in (": Plain", ": Other, Plain", ": Plain, virtual Other"):
                with self.subTest(bases=bases):
                    found = self.shared(root, bases)
                    self.assertEqual(len(found), 1)
                    self.assertIn("changes the bases of __ZTIN6vellum4PairE", found[0])
            found = self.shared(root, more="struct Added { virtual ~Added() = default; }; Added* added() { return new Added; }")
            self.assertEqual(len(found), 1)
            self.assertIn("shares 1 type(s) not in list, such as __ZTIN6vellum5AddedE", found[0])

    def test_intel_may_not_export_a_name_older_releases_look_up(self) -> None:
        # Out of line, Other's destructor makes its vtable a strong export.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.shared(root)
            source = self.SHARED_TYPES.replace("virtual ~Other() = default;", "virtual ~Other();")
            with mock.patch.object(type(self), "SHARED_TYPES", source):
                found = self.shared(root, more="Other::~Other() = default;", rules="__ZTVN6vellum5OtherE\n")
            self.assertEqual(len(found), 1)
            self.assertIn("older releases look up process-wide, such as __ZTVN6vellum5OtherE", found[0])

    def test_each_half_of_a_universal_library_is_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.shared(root)
            self.assertEqual(self.shared(root, archs=("arm64", "x86_64")), [])
            self.assertEqual(len(self.shared(root, ": Plain", archs=("arm64", "x86_64"))), 1)

    def test_only_the_provider_may_share_types(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.shared(root)
            found = self.shared(root, name="libvellum-other.dylib")
            self.assertEqual(len(found), 1)
            self.assertIn("libvellum-other.dylib exports 6 weak definition(s)", found[0])

    def test_a_consumers_own_weak_vtable_is_not_needed_from_the_provider(self) -> None:
        header = "namespace vellum { struct Shape { virtual ~Shape() {} virtual int sides() { return 3; } }; }\n"
        with tempfile.TemporaryDirectory() as tmp:
            argv = self.build(Path(tmp), [KEEP],
                              provider_source=header + "namespace vellum { int keep() { return 1; } "
                                                       "Shape* make() { return new Shape; } }\n",
                              consumer_source=header + "namespace vellum { int keep(); }\n"
                                                       "vellum::Shape* volatile shape = new vellum::Shape;\n"
                                                       "int main() { return vellum::keep() + shape->sides(); }\n")
            self.assertEqual(pe.main(argv), 0)

    def test_a_shared_static_the_provider_keeps_private_fails(self) -> None:
        # bump() keeps the provider's copy alive but unexported: two copies.
        status, exported = self.run_check([KEEP, BUMP])
        self.assertNotIn(STATIC_SYMBOL, exported)
        self.assertEqual(status, 1)


FIXTURE_HEADER = """\
#pragma once
namespace vellum { namespace fixture {
struct Widget {
    Widget();
    ~Widget();
    void paint();
    void inline_member() {}
    Widget(const Widget&) = default;
    static int count;
    static constexpr int kLimit = 1;
};
struct Shape {
    virtual ~Shape();
    virtual void draw() = 0;
};
struct Base {
    virtual ~Base() = 0;
};
int free_function(int);
inline int inline_function() { return 1; }
template <class T> T templated(T value);
extern int global_value;
namespace detail { void helper(); }
}}
"""


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("xcrun"), "needs the macOS clang")
class PublicApiTests(unittest.TestCase):
    def prefix(self, root: Path, headers: dict[str, str]) -> Path:
        for relative, text in headers.items():
            path = root / "mirror" / "include" / "vellum" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return root

    def symbols(self, headers: dict[str, str]) -> set[str]:
        with tempfile.TemporaryDirectory() as tmp:
            found, failures = pe.public_symbols(self.prefix(Path(tmp), headers), 2, ["xcrun", "clang++"])
            self.assertEqual(failures, [])
            return found

    def test_out_of_line_declarations_are_public(self) -> None:
        found = self.symbols({"fixture/api.hpp": FIXTURE_HEADER})
        for symbol in ("__ZN6vellum7fixture6WidgetC1Ev", "__ZN6vellum7fixture6WidgetC2Ev",
                       "__ZN6vellum7fixture6WidgetD1Ev", "__ZN6vellum7fixture6WidgetD2Ev",
                       "__ZN6vellum7fixture6Widget5paintEv", "__ZN6vellum7fixture6Widget5countE",
                       "__ZN6vellum7fixture13free_functionEi", "__ZN6vellum7fixture12global_valueE",
                       "__ZN6vellum7fixture6detail6helperEv", "__ZN6vellum7fixture5ShapeD0Ev",
                       # A pure virtual destructor is defined out of line and
                       # called by every derived destructor.
                       "__ZN6vellum7fixture4BaseD1Ev", "__ZN6vellum7fixture4BaseD2Ev"):
            self.assertIn(symbol, found)

    def test_inline_defaulted_pure_template_and_constexpr_are_not(self) -> None:
        found = self.symbols({"fixture/api.hpp": FIXTURE_HEADER})
        for fragment in ("inline_member", "inline_function", "templated", "kLimit", "4drawEv",
                         "WidgetC1ERKS1_"):
            self.assertFalse([s for s in found if fragment in s], fragment)

    def test_a_header_outside_the_supported_surface_is_skipped(self) -> None:
        found = self.symbols({
            "mirror/gpu_surface_unsupported.hpp": '#pragma once\n#error "outside the supported surface"\n',
            "render/unsupported.hpp": "#include <vellum/mirror/gpu_surface_unsupported.hpp>\n",
            "fixture/api.hpp": FIXTURE_HEADER})
        self.assertIn("__ZN6vellum7fixture13free_functionEi", found)

    def test_a_prefix_inside_a_mirror_directory_still_reads_its_headers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prefix = self.prefix(Path(tmp) / "mirror" / "sdk", {"fixture/api.hpp": FIXTURE_HEADER})
            (prefix / "include" / "vellum").mkdir(parents=True)
            (prefix / "include" / "vellum" / "own.hpp").write_text(
                "#pragma once\nnamespace vellum { int own_function(int); }\n", encoding="utf-8")
            found, failures = pe.public_symbols(prefix, 2, ["xcrun", "clang++"])
            self.assertEqual(failures, [])
            self.assertIn("__ZN6vellum12own_functionEi", found)

    def test_a_header_that_does_not_compile_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prefix = self.prefix(Path(tmp), {"fixture/broken.hpp": "namespace vellum { int f( }\n"})
            _, failures = pe.public_symbols(prefix, 1, ["xcrun", "clang++"])
            self.assertEqual(len(failures), 1)
            self.assertEqual(pe.main(["public", "--prefix", str(prefix)]), 2)

    def public_check(self, defined: "pe.Definitions", exported: set[str]) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            prefix = self.prefix(Path(tmp), {"fixture/api.hpp": FIXTURE_HEADER})
            argv = ["public", "--prefix", str(prefix), "--provider", "/tmp/p", "--provider-map", "/tmp/m"]
            stderr = io.StringIO()
            with mock.patch.object(pe, "build_slices", return_value=[("arm64", Path("/tmp/m"), [], False)]), \
                    mock.patch.object(pe, "map_definitions", return_value=defined), \
                    mock.patch.object(pe, "image_exports", return_value=exported), \
                    contextlib.redirect_stderr(stderr):
                return pe.main(argv), stderr.getvalue()

    def test_a_public_symbol_another_image_exports_counts(self) -> None:
        paint = "__ZN6vellum7fixture6Widget5paintEv"
        with tempfile.TemporaryDirectory() as tmp:
            prefix = self.prefix(Path(tmp), {"fixture/api.hpp": FIXTURE_HEADER})
            base = ["public", "--prefix", str(prefix), "--provider", "/tmp/p", "--provider-map", "/tmp/m"]
            exports = {"/tmp/p": set(), "/tmp/sd": {paint}}
            with mock.patch.object(pe, "build_slices", return_value=[("arm64", Path("/tmp/m"), [], False)]), \
                    mock.patch.object(pe, "map_definitions", return_value=pe.Definitions({paint})), \
                    mock.patch.object(pe, "image_exports", side_effect=lambda image, arch: exports[str(image)]), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(pe.main(base), 1)
                self.assertEqual(pe.main(base + ["--also-exported-by", "/tmp/sd"]), 0)

    def test_a_public_symbol_the_provider_compiles_hidden_is_reported_not_failed(self) -> None:
        paint = "__ZN6vellum7fixture6Widget5paintEv"
        status, err = self.public_check(pe.Definitions({paint}, hidden={paint}), set())
        self.assertEqual(status, 0, err)
        self.assertIn("compiles hidden", err)
        self.assertIn(paint, err)
        # The same symbol at default visibility and not exported still fails.
        status, err = self.public_check(pe.Definitions({paint}), set())
        self.assertEqual(status, 1)
        self.assertIn(paint, err)

    def test_type_metadata_is_exported_by_pattern(self) -> None:
        rules = [r for r in pe.render({"__ZN6vellum7fixture13free_functionEi"}).splitlines()
                 if r and not r.startswith("#")]
        for symbol in ("__ZTIN6vellum7fixture5ShapeE", "__ZTSN11gpu_runtime10GpuSurfaceE"):
            self.assertTrue(any(__import__("fnmatch").fnmatchcase(symbol, r) for r in rules), symbol)
        # A pattern cannot tell a weak vtable from a strong one; link-list can.
        for symbol in ("__ZTVN6vellum7fixture5ShapeE", "__ZTVN11gpu_runtime10GpuSurfaceE"):
            self.assertFalse(any(__import__("fnmatch").fnmatchcase(symbol, r) for r in rules), symbol)
class CommittedListTests(unittest.TestCase):
    def test_the_committed_list_matches_the_committed_manifests(self) -> None:
        self.assertEqual(pe.main(["write", "--check"]), 0)
        self.assertEqual(pe.main(["check"]), 0)


if __name__ == "__main__":
    unittest.main()
