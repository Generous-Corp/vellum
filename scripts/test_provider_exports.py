#!/usr/bin/env python3
"""provider_exports keeps the provider's export list covering what consumers use."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import provider_exports as pe  # noqa: E402

VIEW = "__ZN6vellum4view4View8hit_testENS0_5PointE"
GUARD = "__ZGVZN6vellum7runtime8registryEvE8instance"
STATIC = "__ZZN6vellum7runtime8registryEvE8instance"
RUNTIME = "__ZN11gpu_runtime9bootstrapEv"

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
            return pe.needed([Path("/tmp/consumer")], Path("/tmp/provider"))

    def test_a_definition_set_replaces_the_provider_image(self) -> None:
        # The provider image no longer defines STATIC (stripped against a
        # trimmed list); its link map still does.
        def fake_run(cmd: list[str]) -> str:
            return f"{VIEW}\n" if cmd[0] == "nm" else FIXUPS
        with mock.patch.object(pe, "run", side_effect=fake_run):
            self.assertNotIn(STATIC, pe.needed([Path("/tmp/c")], Path("/tmp/p")))
            self.assertIn(STATIC, pe.needed([Path("/tmp/c")], Path("/tmp/p"), {VIEW, STATIC}))

    def test_bound_and_owned_coalesced_symbols_are_needed(self) -> None:
        self.assertEqual(self.needed({VIEW, STATIC, GUARD}), {VIEW, STATIC, GUARD})

    def test_a_coalesced_symbol_the_provider_does_not_define_is_not_needed(self) -> None:
        # Exporting a symbol the provider lacks would fail its link.
        self.assertEqual(self.needed({VIEW, STATIC}), {VIEW, STATIC})

    def test_coalesced_runtime_symbols_are_left_to_the_cpp_runtime(self) -> None:
        self.assertNotIn("__Znwm", self.needed({VIEW, STATIC, GUARD, "__Znwm"}))


class ConsumerTests(unittest.TestCase):
    def test_the_provider_and_copies_of_it_are_not_consumers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("libvellum-skia-dawn-provider-0123456789ab.dylib",
                         "duplicate-libvellum-skia-dawn-provider-0123456789ab.dylib"):
                path = Path(tmp) / name
                path.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(60))
                with mock.patch.object(pe.subprocess, "run") as run:
                    self.assertFalse(pe.links_provider(path))
                    run.assert_not_called()

    def test_sdk_libraries_are_consumers_without_linking_the_provider(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "libvellum-mirror-foundation-0123456789ab.dylib"
            path.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(60))
            self.assertTrue(pe.links_provider(path))


class InspectionTests(unittest.TestCase):
    def binds(self, output: str):
        with mock.patch.object(pe, "run", return_value=output):
            return pe.provider_binds(Path("/tmp/consumer"))

    def test_a_well_formed_table_reads(self) -> None:
        bound, coalesced = self.binds(FIXUPS)
        self.assertEqual(bound, {VIEW})
        self.assertIn(STATIC, coalesced)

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

    def test_a_failing_inspection_beside_a_healthy_consumer_fails_the_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exports = Path(tmp) / "list"
            exports.write_text(pe.render({VIEW}), encoding="utf-8")
            link_map = Path(tmp) / "map"
            link_map.write_text("# Symbols:\n0x1\t0x8\t[  1] " + VIEW + "\n# Dead Stripped Symbols:\n",
                                encoding="utf-8")
            healthy, broken = Path(tmp) / "a", Path(tmp) / "b"

            def fake_run(cmd: list[str]) -> str:
                if cmd[:2] == ["xcrun", "dyld_info"] and cmd[2] == "-exports":
                    return f"    0x1000  {VIEW}\n"
                if str(broken) in cmd:
                    raise pe.InspectionError("dyld_info failed")
                return FIXUPS
            argv = ["check", "--manifests", str(Path(tmp) / "none"), "--exports", str(exports),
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
            path.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(60))
            with mock.patch.object(Path, "open", side_effect=PermissionError("denied")):
                with self.assertRaises(pe.InspectionError):
                    pe.links_provider(path)

    def test_a_failing_otool_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "consumer"
            path.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(60))
            failed = subprocess.CompletedProcess(["otool"], 1, "", "boom")
            with mock.patch.object(pe.subprocess, "run", return_value=failed):
                with self.assertRaises(pe.InspectionError):
                    pe.links_provider(path)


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

    def test_a_build_check_reads_the_built_exports_and_needs_no_manifests(self) -> None:
        self.write()
        absent_dir = Path(self.tmp.name) / "no-manifests"
        link_map = Path(self.tmp.name) / "map"
        link_map.write_text("# Symbols:\n0x1\t0x8\t[  1] x\n# Dead Stripped Symbols:\n", encoding="utf-8")
        argv = ["check", "--manifests", str(absent_dir), "--exports", str(self.exports),
                "--build-dir", self.tmp.name, "--provider", "/tmp/provider",
                "--provider-map", str(link_map)]
        with mock.patch.object(pe, "consumers", return_value=[Path("/tmp/consumer")]), \
                mock.patch.object(pe, "needed", return_value={VIEW}), \
                mock.patch.object(pe, "image_exports", return_value={VIEW}):
            self.assertEqual(pe.main(argv), 0)
        # The source list names RUNTIME, but the built provider does not export
        # it: the built image decides.
        with mock.patch.object(pe, "consumers", return_value=[Path("/tmp/consumer")]), \
                mock.patch.object(pe, "needed", return_value={VIEW, RUNTIME}), \
                mock.patch.object(pe, "image_exports", return_value={VIEW}):
            self.assertEqual(pe.main(argv), 1)
        self.assertEqual(pe.main(argv[:-2]), 2)  # no --provider-map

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

    def build(self, root: Path, exports: list[str]) -> list[str]:
        (root / "provider.cpp").write_text(PROVIDER_SOURCE, encoding="utf-8")
        (root / "consumer.cpp").write_text(CONSUMER_SOURCE, encoding="utf-8")
        list_file = root / "exports"
        list_file.write_text(pe.render(set(exports)), encoding="utf-8")
        provider = root / "libvellum-skia-dawn-provider-0123456789ab.dylib"
        link_map = root / "provider.map"
        subprocess.run(["clang++", "-std=c++17", "-O1", "-dynamiclib", str(root / "provider.cpp"),
                        "-o", str(provider), "-install_name",
                        "@rpath/libvellum-skia-dawn-provider-0123456789ab.dylib",
                        "-Wl,-dead_strip", f"-Wl,-exported_symbols_list,{list_file}",
                        f"-Wl,-map,{link_map}"], check=True, capture_output=True)
        subprocess.run(["clang++", "-std=c++17", "-O1", str(root / "consumer.cpp"), "-o",
                        str(root / "consumer"), str(provider), f"-Wl,-rpath,{root}"],
                       check=True, capture_output=True)
        return ["check", "--manifests", str(root / "no-manifests"), "--exports", str(list_file),
                "--build-dir", str(root), "--provider", str(provider), "--provider-map", str(link_map)]

    def run_check(self, exports: list[str]) -> tuple[int, set[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            argv = self.build(Path(tmp), exports)
            provider = Path(argv[argv.index("--provider") + 1])
            return pe.main(argv), pe.image_exports(provider)

    def test_the_shared_static_exported_passes(self) -> None:
        status, exported = self.run_check([KEEP, STATIC_SYMBOL])
        self.assertIn(STATIC_SYMBOL, exported)
        self.assertEqual(status, 0)

    def test_a_shared_static_stripped_from_the_provider_still_fails(self) -> None:
        # Only keep() is exported: dead-stripping removes bump() and the
        # provider's copy of the static, so the trimmed image no longer
        # defines it. The link map still does, and the consumer still links.
        status, exported = self.run_check([KEEP])
        self.assertNotIn(STATIC_SYMBOL, exported)
        self.assertEqual(status, 1)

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
                       "__ZN6vellum7fixture6detail6helperEv", "__ZN6vellum7fixture5ShapeD0Ev"):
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

    def test_a_header_that_does_not_compile_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prefix = self.prefix(Path(tmp), {"fixture/broken.hpp": "namespace vellum { int f( }\n"})
            _, failures = pe.public_symbols(prefix, 1, ["xcrun", "clang++"])
            self.assertEqual(len(failures), 1)
            self.assertEqual(pe.main(["public", "--prefix", str(prefix)]), 2)

    def test_type_metadata_is_exported_by_pattern(self) -> None:
        rules = [r for r in pe.render({"__ZN6vellum7fixture13free_functionEi"}).splitlines()
                 if r and not r.startswith("#")]
        for symbol in ("__ZTIN6vellum7fixture5ShapeE", "__ZTVN6vellum7fixture5ShapeE",
                       "__ZTSN11gpu_runtime10GpuSurfaceE"):
            self.assertTrue(any(__import__("fnmatch").fnmatchcase(symbol, r) for r in rules), symbol)
class CommittedListTests(unittest.TestCase):
    def test_the_committed_list_matches_the_committed_manifests(self) -> None:
        self.assertEqual(pe.main(["write", "--check"]), 0)
        self.assertEqual(pe.main(["check"]), 0)


if __name__ == "__main__":
    unittest.main()
