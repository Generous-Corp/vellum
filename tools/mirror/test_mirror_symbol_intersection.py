#!/usr/bin/env python3
"""The framework/native symbol-intersection gate: zero passes, a shared name or a blind side fails."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("mirror_symbol_intersection", HERE / "mirror_symbol_intersection.py")
assert spec and spec.loader
si = importlib.util.module_from_spec(spec)
spec.loader.exec_module(si)


class SymbolIntersectionTest(unittest.TestCase):
    def run_gate(self, symbols: dict[str, set[str]], *extra: str,
                 classes: dict[str, set[str]] | None = None) -> int:
        """Run main() over fake archives whose (already demangled) defined names are `symbols`."""
        classes = classes or {}
        argv = ["mirror_symbol_intersection.py", "--old", "pulp", "--new", "vellum",
                "--namespace", "vellum::runtime", "--mirror", "mirror.dylib", "--native", "native.a", *extra]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(si, "defined_symbols", lambda a: symbols.get(a, set())), \
                mock.patch.object(si, "demangle", lambda names: set(names)), \
                mock.patch.object(si, "private_externs", lambda a: 0), \
                mock.patch.object(si, "objc_classes", lambda a: classes.get(a, set())), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return si.main()

    def test_disjoint_sides_pass(self) -> None:
        self.assertEqual(self.run_gate({"mirror.dylib": {"vellum::runtime::log(int)"},
                                        "native.a": {"vellum::runtime::Kernel::run()"}}), 0)

    def test_a_shared_defined_name_fails(self) -> None:
        self.assertEqual(self.run_gate({"mirror.dylib": {"vellum::runtime::Kernel::run()", "vellum::runtime::log(int)"},
                                        "native.a": {"vellum::runtime::Kernel::run()"}}), 1)

    def test_a_pre_rename_mirror_name_is_respelled_before_comparing(self) -> None:
        self.assertEqual(self.run_gate({"mirror.dylib": {"pulp::runtime::Kernel::run()"},
                                        "native.a": {"vellum::runtime::Kernel::run()"}}), 1)

    def test_the_plant_control_makes_a_clean_run_fail(self) -> None:
        clean = {"mirror.dylib": {"vellum::runtime::log(int)"}, "native.a": {"vellum::runtime::Kernel::run()"}}
        self.assertEqual(self.run_gate(clean), 0)
        self.assertEqual(self.run_gate(clean, "--plant"), 1)

    def test_a_blind_side_fails_instead_of_passing(self) -> None:
        # Names outside the namespace do not count, so each of these sees nothing on one side.
        self.assertEqual(self.run_gate({"mirror.dylib": {"vellum::runtime::log(int)"}, "native.a": set()}), 3)
        self.assertEqual(self.run_gate({"mirror.dylib": set(), "native.a": {"vellum::runtime::Kernel::run()"}}), 3)
        self.assertEqual(self.run_gate({"mirror.dylib": {"vellum::graphics::Surface::paint()"},
                                        "native.a": {"vellum::runtime::Kernel::run()"}}), 3)
        # A blind side stays a failure even with the plant, which has nothing to plant from.
        self.assertEqual(self.run_gate({"mirror.dylib": set(), "native.a": {"vellum::runtime::Kernel::run()"}},
                                       "--plant"), 3)

    def test_a_shared_objective_c_class_fails(self) -> None:
        names = {"mirror.dylib": {"vellum::runtime::log(int)"}, "native.a": {"vellum::runtime::Kernel::run()"}}
        self.assertEqual(self.run_gate(names, "--old-class-prefix", "Pulp", "--new-class-prefix", "VellumMirror",
                                       classes={"mirror.dylib": {"PulpView"}, "native.a": {"VellumMirrorView"}}), 1)

    def image_symbols(self, map_text: str, exports: str, image: str = "/p/libprovider.dylib",
                      returncode: int = 0) -> set[str]:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            link_map = Path(tmp) / "provider.map"
            link_map.write_text(map_text, encoding="utf-8")
            result = mock.Mock(stdout=exports, stderr="", returncode=returncode)
            with mock.patch.object(si.subprocess, "run", return_value=result):
                return si.image_mirror_symbols(image, str(link_map), r"(^|/)libpulp-[^/]*\.a\(")

    MAP = ("# Path: libprovider.dylib\n# Arch: arm64\n# Object files:\n[  0] linker synthesized\n"
           "[  1] /b/libpulp-runtime.a(log.o)\n[  2] /b/graphics/libvellum-graphics.a(scene.o)\n"
           "# Sections:\n# Symbols:\n"
           "0x00001000\t0x00000010\t[  1] __ZN6vellum7runtime3logEi\n"
           "0x00001010\t0x00000010\t[  1] __ZTIN6vellum5value10ParamModelE\n"
           "0x00001020\t0x00000010\t[  2] __ZN6vellum8graphics5SceneC1Ev\n"
           "# Dead Stripped Symbols:\n<<dead>>\t0x00000010\t[  1] __ZN6vellum7runtime4deadEv\n")
    EXPORTS = ("x [arm64]:\n    -exports:\n        offset      symbol\n"
               "        0x00001000  __ZN6vellum7runtime3logEi\n        0x00001020  __ZN6vellum8graphics5SceneC1Ev\n")

    def test_an_image_contributes_what_it_exports_from_mirror_archives(self) -> None:
        # The native graphics object linked into the same image is not mirror
        # code; the hidden typeinfo copy cannot meet a native one; a
        # dead-stripped definition is not in the image.
        self.assertEqual(self.image_symbols(self.MAP, self.EXPORTS), {"__ZN6vellum7runtime3logEi"})

    def test_an_image_map_must_be_the_images_own_and_see_mirror_inputs(self) -> None:
        with self.assertRaises(SystemExit):
            self.image_symbols(self.MAP, self.EXPORTS, image="/p/libother.dylib")
        with self.assertRaises(SystemExit):
            self.image_symbols(self.MAP.replace("libpulp-runtime.a", "libsomething.a"), self.EXPORTS)

    def test_a_map_with_an_absolute_path_line_is_found_by_file_name(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp)
            (build / "vellum-skia-dawn-provider-Release.map").write_text(
                self.MAP.replace("# Path: libprovider.dylib", "# Path: /b/build/libprovider.dylib"), encoding="utf-8")
            (build / "vellum-skia-dawn-provider-Debug.map").write_text(
                self.MAP.replace("# Path: libprovider.dylib", "# Path: /b/build/libother.dylib"), encoding="utf-8")
            found = si.find_link_map("/prefix/lib/libprovider.dylib", str(build))
            self.assertEqual(Path(found).name, "vellum-skia-dawn-provider-Release.map")
            # No map of the image, or two, is an error rather than a skipped measurement.
            with self.assertRaises(SystemExit):
                si.find_link_map("/prefix/lib/libmissing.dylib", str(build))
            (build / "vellum-skia-dawn-provider-Copy.map").write_text(self.MAP, encoding="utf-8")
            with self.assertRaises(SystemExit):
                si.find_link_map("/prefix/lib/libprovider.dylib", str(build))

    def test_a_failed_or_unrecognised_export_listing_is_an_error(self) -> None:
        with self.assertRaises(SystemExit):
            self.image_symbols(self.MAP, self.EXPORTS, returncode=1)
        with self.assertRaises(SystemExit):
            self.image_symbols(self.MAP, self.EXPORTS + "garbage row\n")
        with self.assertRaises(SystemExit):
            self.image_symbols(self.MAP, "x [arm64]:\n    -exports:\n        offset      symbol\n")
        with self.assertRaises(SystemExit):
            self.image_symbols(self.MAP, self.EXPORTS.replace("[arm64]", "[x86_64]"))
        flags = self.EXPORTS.replace("3logEi\n", "3logEi [weak-def]\n") + \
            "        [re-export] _wgpuCreateInstance (from libdawn)\n"
        self.assertEqual(self.image_symbols(self.MAP, flags), {"__ZN6vellum7runtime3logEi"})

    def test_a_malformed_or_truncated_map_is_an_error(self) -> None:
        for broken in (self.MAP.replace("[  1] __ZN6vellum7runtime3logEi", "__ZN6vellum7runtime3logEi"),
                       self.MAP.replace("[  1] __ZN6vellum7runtime3logEi", "[  9] __ZN6vellum7runtime3logEi"),
                       self.MAP.replace("[  1] /b/libpulp-runtime.a(log.o)", "garbage"),
                       self.MAP.replace("# Sections:\n", "# Sections:\nnot a section\n"),
                       self.MAP.replace("<<dead>>", "0x00002000"),
                       self.MAP[:-1]):
            with self.subTest(broken=broken[-60:]):
                with self.assertRaises(SystemExit):
                    self.image_symbols(broken, self.EXPORTS)

    def test_an_image_side_takes_part_in_the_gate(self) -> None:
        argv = ["mirror_symbol_intersection.py", "--old", "pulp", "--new", "vellum", "--namespace", "vellum::runtime",
                "--mirror-image", "provider.dylib", "--mirror-map", "provider.map", "--native", "native.a"]
        for native, expected in (({"vellum::runtime::Kernel::run()"}, 0), ({"vellum::runtime::log(int)"}, 1)):
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(si, "image_mirror_symbols", lambda i, m, r: {"vellum::runtime::log(int)"}), \
                    mock.patch.object(si, "defined_symbols", lambda a: native), \
                    mock.patch.object(si, "demangle", lambda names: set(names)), \
                    mock.patch.object(si, "private_externs", lambda a: 0), \
                    mock.patch.object(si, "objc_classes", lambda a: set()), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(si.main(), expected)

    def test_the_defined_symbol_reader_keeps_only_definitions(self) -> None:
        nm = "__ZN6vellum7runtime3logEi T 10 4\n__ZN6vellum7runtime6KernelC1Ev U\n_local t 0 0\n"
        result = mock.Mock(stdout=nm)
        with mock.patch.object(si.subprocess, "run", return_value=result):
            self.assertEqual(si.defined_symbols("x.a"), {"__ZN6vellum7runtime3logEi", "_local"})


if __name__ == "__main__":
    unittest.main()
