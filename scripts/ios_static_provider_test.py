"""The iOS provider archive: what a prelink keeps and refuses, and what an installed SDK may define."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ios_static_provider as tool  # noqa: E402

PROVIDER = "libvellum-skia-dawn-provider-ab12.a"
CANVAS = "__ZN8SkCanvasD1Ev"
HAS_IOS_SDK = sys.platform == "darwin" and subprocess.run(
    ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], capture_output=True).returncode == 0


class ArchiveRules(unittest.TestCase):
    def errors(self, archives, registering=()):
        return tool.check_archives({PROVIDER: [("strong", CANVAS), ("strong", "_wgpuCreateInstance")], **archives},
                                   set(registering))

    def test_one_provider_and_plain_archives_pass(self):
        self.assertEqual(self.errors({"libvellum-gpu.a": [("strong", "_vellum_gpu_anchor"),
                                                          ("undefined", CANVAS)]}), [])

    def test_a_planted_second_renderer_is_refused(self):
        for kind, symbol in (("strong", "__ZN8SkCanvas4drawEv"), ("local", "__ZN4dawn6native8InstanceD1Ev"),
                             ("weak", "__ZTV7SkPaint"), ("strong", "_wgpuDeviceRelease")):
            with self.subTest(symbol=symbol):
                (error,) = self.errors({"libother.a": [(kind, symbol)]})
                self.assertIn("libother.a defines a Skia or Dawn symbol the provider owns", error)

    def test_a_name_that_only_starts_like_the_renderers_is_not_one(self):
        self.assertEqual(self.errors({"libapp.a": [("strong", "__ZN6vellum10SkCanvasOKEv"),
                                                   ("strong", "__ZN9SkeletonsC1Ev"),
                                                   ("strong", "_wgpu_like")]}), [])

    def test_a_symbol_with_two_strong_definitions_is_refused(self):
        self.assertEqual(self.errors({"liba.a": [("strong", "_twice")], "libb.a": [("strong", "_twice")]}),
                         ["_twice is defined by liba.a, libb.a"])
        self.assertEqual(self.errors({"liba.a": [("weak", "_twice")], "libb.a": [("weak", "_twice")]}), [])

    def test_exactly_one_provider_must_hold_the_renderer(self):
        self.assertIn("expected one provider archive", tool.check_archives({}, set())[0])
        second = PROVIDER.replace("ab12", "cd34")
        self.assertIn("expected one provider archive", self.errors({second: []})[0])
        self.assertEqual(tool.check_archives({PROVIDER: [("strong", "_x")]}, set()),
                         [f"{PROVIDER} defines no Skia or Dawn symbol"])

    def test_a_self_registering_archive_needs_its_anchor(self):
        name, anchor = "libvellum-ios-auv3.a", tool.ANCHORS["libvellum-ios-auv3.a"]
        self.assertEqual(self.errors({name: [("strong", anchor)]}, [name, PROVIDER]), [])
        self.assertIn("does not define its anchor", self.errors({name: []}, [name])[0])
        self.assertIn("nothing makes the linker load it", self.errors({"libnew.a": []}, ["libnew.a"])[0])

    def test_a_class_that_another_copy_would_define_needs_the_identity_tag(self):
        for kind, name in (("local", "SDL_uikitview"), ("strong", "PulpRenderLoopDisplayLinkTarget"),
                           ("local", "GpuRuntimeMetalView"), ("local", "VellumMirrorMetalView"),
                           ("local", "SDLUITextField_cd34"), ("local", "HIDBLEManager")):
            with self.subTest(name=name):
                (error,) = self.errors({"libother.a": [(kind, "_OBJC_CLASS_$_" + name)]})
                self.assertIn(f"libother.a: the Objective-C class {name} lacks", error)
        self.assertEqual(self.errors({"libother.a": [
            ("local", "_OBJC_CLASS_$_SDL_uikitview_ab12"), ("strong", "_OBJC_CLASS_$_VellumTouchView"),
            ("undefined", "_OBJC_CLASS_$_UIView")]}), [])

    def test_every_anchor_is_defined_and_forced_by_its_target(self):
        cmake = (ROOT / "integrations/vellum-auv3-ios/CMakeLists.txt").read_text()
        source = (ROOT / "integrations/vellum-auv3-ios/ios_au_editor_controller.mm").read_text()
        self.assertEqual(set(tool.ANCHORS), {"libvellum-ios-auv3.a"})
        self.assertIn('INTERFACE "LINKER:-u,_vellum_ios_auv3_anchor"', cmake)
        self.assertIn('extern "C" void vellum_ios_auv3_anchor()', source)

    def test_nm_output_is_read_by_visibility(self):
        listing = "\n".join((
            "0000000000000010 (__TEXT,__text) external _strong",
            "0000000000000020 (__TEXT,__text) private external _hidden",
            "0000000000000030 (__TEXT,__text) weak external _weak",
            "0000000000000040 (__TEXT,__text) non-external _local",
            "                 (undefined) external _needed",
            "0000000000000004 (common) (alignment 2^2) external _common",
        ))
        self.assertEqual(tool.parse_symbols(listing), [
            ("strong", "_strong"), ("strong", "_hidden"), ("weak", "_weak"), ("local", "_local"),
            ("undefined", "_needed"), ("strong", "_common")])

    def test_an_xcode_product_path_is_completed_from_the_build_setting(self):
        text = "/b/Release${EFFECTIVE_PLATFORM_NAME}/liba.a"
        with mock.patch.dict(os.environ, {"EFFECTIVE_PLATFORM_NAME": "-iphoneos"}):
            self.assertEqual(tool.archive_path(text), Path("/b/Release-iphoneos/liba.a"))
        with mock.patch.dict(os.environ, clear=True), self.assertRaises(tool.argparse.ArgumentTypeError):
            tool.archive_path(text)
        self.assertEqual(tool.archive_path("/b/liba.a"), Path("/b/liba.a"))

    def test_the_export_rules_keep_vellum_and_the_skia_tripwires_only(self):
        rules = tool.read_rules(ROOT / "cmake/skia_dawn_provider_ios.exports")
        names = {"_vellum_x", "_wgpuCreateInstance", "__ZN6vellum4view4ViewC1Ev", CANVAS,
                 "__ZN8SkCanvas4drawEv", "_deflate", "_YGNodeNew", "_png_read_info"}
        self.assertEqual(tool.kept(names, rules),
                         {"_vellum_x", "_wgpuCreateInstance", "__ZN6vellum4view4ViewC1Ev", CANVAS})


@unittest.skipUnless(HAS_IOS_SDK, "needs Xcode's iPhoneOS SDK")
class Prelink(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.rules = self.root / "rules"
        self.rules.write_text("# visible\n_vellum_*\n")

    def archive(self, name: str, source: str, minimum: str = "16.3", suffix: str = ".c") -> Path:
        path = self.root / name
        path.with_suffix(suffix).write_text(source)
        subprocess.run(["xcrun", "--sdk", "iphoneos", "clang", "-c", "-fcommon", "-fvisibility=hidden", "-target",
                        f"arm64-apple-ios{minimum}", "-o", str(path.with_suffix(".o")),
                        str(path.with_suffix(suffix))], check=True)
        subprocess.run(["xcrun", "libtool", "-static", "-o", str(path), str(path.with_suffix(".o"))],
                       check=True, capture_output=True)
        return path

    def prelink(self, whole, archives=(), beside=(), output="out.o") -> Path:
        arguments = ["--output", str(self.root / output), "--exports", str(self.rules), "--sdk", "iphoneos",
                     "--minimum-os", "16.3"]
        for flag, paths in (("--whole", whole), ("--archive", archives), ("--beside", beside)):
            for path in paths:
                arguments += [flag, str(path)]
        tool.prelink(tool.argument_parser().parse_args(["prelink", *arguments]))
        return self.root / output

    def test_dependencies_become_local_and_registering_code_survives(self):
        code = self.archive("libcode.a", "int inflate(void); int vellum_draw(void) { return inflate(); }\n"
                            "__attribute__((constructor)) static void vellum_register(void) {}\n")
        zlib = self.archive("libz.a", "int table[4]; int inflate(void) { return table[0]; }\n")
        first = self.prelink([code], [zlib])
        found = dict((name, kind) for kind, name in tool.symbols(first))
        self.assertEqual((found["_vellum_draw"], found["_inflate"], found["_table"]), ("strong", "local", "local"))
        self.assertTrue(tool.self_registering(first))
        self.assertEqual(first.read_bytes(), self.prelink([code], [zlib], output="again.o").read_bytes())

    def test_a_class_made_local_is_still_reported(self):
        source = ("#import <Foundation/Foundation.h>\n@interface SDL_uikitview : NSObject\n@end\n"
                  "@implementation SDL_uikitview\n@end\nint vellum_draw(void) { return 1; }\n")
        code = self.archive("libcode.a", source, suffix=".m")
        found = tool.symbols(self.prelink([code]))
        self.assertIn(("local", "_OBJC_CLASS_$_SDL_uikitview"), found)
        (error,) = tool.untagged_classes({PROVIDER: found}, PROVIDER)
        self.assertIn("SDL_uikitview lacks", error)

    def test_a_missing_symbol_of_ours_is_refused_unless_an_archive_beside_defines_it(self):
        code = self.archive("libcode.a", "int vellum_other(void); int vellum_draw(void) { return vellum_other(); }\n")
        with self.assertRaisesRegex(tool.ProviderError, "_vellum_other"):
            self.prelink([code])
        self.prelink([code], beside=[self.archive("libother.a", "int vellum_other(void) { return 1; }\n")])

    def test_a_hidden_tripwire_collides_with_a_second_copy(self):
        self.rules.write_text("_vellum_*\n_wgpu[A-Z]*\n")
        code = "int wgpuDraw(void) { return 1; }\n__attribute__((visibility(\"default\")))\n"
        ours = self.prelink([self.archive("libcode.a", code + "int vellum_draw(void) { return wgpuDraw(); }\n")])
        other = self.archive("libother.a", '__attribute__((visibility("default"))) ' + code
                             + "int other(void) { return wgpuDraw(); }\n").with_suffix(".o")
        listing = subprocess.run(["xcrun", "nm", "-m", str(ours)], capture_output=True, text=True, check=True).stdout
        self.assertRegex(listing, r"\) external _wgpuDraw")
        sdk = tool.output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"]).strip()
        for order in ((ours, other), (other, ours)):
            linked = subprocess.run(["xcrun", "--sdk", "iphoneos", "clang", "-target", "arm64-apple-ios16.3",
                                     "-isysroot", sdk, "-dynamiclib", "-o", str(self.root / "x.dylib"),
                                     *map(str, order)], capture_output=True, text=True)
            self.assertNotEqual(linked.returncode, 0)
            self.assertIn("duplicate symbol", linked.stderr)

    def test_unused_code_can_be_dropped(self):
        table = ".globl _table\n.data\n_table: .quad 1\n"
        code = self.archive("libcode.a", "extern long table; long vellum_draw(void) { return table; }\n")
        with self.assertRaisesRegex(tool.ProviderError, "without .subsections_via_symbols"):
            self.prelink([code, self.archive("libplain.a", table, suffix=".s")])
        with self.assertRaisesRegex(tool.ProviderError, "without .subsections_via_symbols"):
            self.prelink([code, self.archive("libicudtl_dat.a", table + ".globl _two\n_two: .quad 2\n", suffix=".s")])
        data = self.archive("libicudtl_dat.a", table, suffix=".s")
        before = data.read_bytes()
        flags = self.prelink([code, data]).read_bytes()[24:28]
        self.assertTrue(int.from_bytes(flags, "little") & tool.SUBSECTIONS_VIA_SYMBOLS)
        self.assertEqual(data.read_bytes(), before)

    def test_only_the_arm64_part_of_a_fat_archive_is_used(self):
        thin = self.archive("libcode.a", "int vellum_draw(void) { return 1; }\n")
        for arch in ("arm64", "arm64e"):
            subprocess.run(["xcrun", "--sdk", "iphoneos", "clang", "-c", "-arch", arch, "-miphoneos-version-min=16.3",
                            "-o", str(self.root / f"{arch}.o"), str(self.root / "libcode.c")], check=True)
        fat = self.root / "libfat.a"
        subprocess.run(["xcrun", "libtool", "-static", "-o", str(fat), str(self.root / "arm64.o"),
                        str(self.root / "arm64e.o")], check=True, capture_output=True)
        self.assertEqual(fat.read_bytes()[:4], b"\xca\xfe\xba\xbe")
        self.assertEqual(tool.symbols(self.prelink([fat])), tool.symbols(self.prelink([thin], output="thin.o")))

    def test_two_definitions_are_refused(self):
        first = self.archive("liba.a", "int vellum_draw(void) { return 1; }\n")
        second = self.archive("libb.a", "int vellum_draw(void) { return 2; }\n")
        with self.assertRaisesRegex(tool.ProviderError, "duplicate symbol"):
            self.prelink([first, second])

    def test_an_input_for_a_newer_ios_is_refused(self):
        with self.assertRaisesRegex(tool.ProviderError, "newer iOS than 16.3"):
            self.prelink([self.archive("libnew.a", "int vellum_draw(void) { return 1; }\n", "18.0")])

    def test_an_installed_tree_with_a_planted_renderer_is_refused(self):
        source = 'int draw(void) __asm__("__ZN8SkCanvas4drawEv"); int draw(void) { return 1; }\n'
        self.archive(PROVIDER, source)
        self.assertEqual(tool.check(self.root), [])
        self.archive("libother.a", source.replace("SkCanvas4draw", "SkCanvas4skew"))
        self.assertIn("libother.a defines a Skia or Dawn symbol", tool.check(self.root)[0])
        (self.root / "libvellum-gpu.dylib").write_bytes(b"")
        self.assertIn("shared library", tool.check(self.root)[0])


if __name__ == "__main__":
    unittest.main()
