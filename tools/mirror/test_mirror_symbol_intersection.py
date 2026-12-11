#!/usr/bin/env python3
"""The framework/native symbol-intersection gate: zero passes, a shared name or a blind side fails."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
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
                mock.patch.object(si, "defined_symbols", lambda a, arch: symbols.get(a, set())), \
                mock.patch.object(si, "demangle", lambda names: set(names)), \
                mock.patch.object(si, "private_externs", return_value=0), \
                mock.patch.object(si, "objc_classes", lambda a, arch: classes.get(a, set())), \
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
                      returncode: int = 0, arch: str = "arm64") -> set[str]:
        with tempfile.TemporaryDirectory() as tmp:
            link_map = Path(tmp) / "provider.map"
            link_map.write_text(map_text, encoding="utf-8")
            result = mock.Mock(stdout=exports, stderr="", returncode=returncode)
            with mock.patch.object(si.subprocess, "run", return_value=result) as run:
                symbols = si.image_mirror_symbols(image, str(link_map), r"(^|/)libpulp-[^/]*\.a\(", arch, False)
                self.assertEqual(run.call_args.args[0], ["xcrun", "dyld_info", "-arch", arch, "-exports", image])
                return symbols

    MAP = ("# Path: libprovider.dylib\n# Arch: arm64\n# Object files:\n[  0] linker synthesized\n"
           "[  1] /b/libpulp-runtime.a(log.o)\n[  2] /b/graphics/libvellum-graphics.a(scene.o)\n"
           "# Sections:\n# Symbols:\n"
           "0x00001000\t0x00000010\t[  1] __ZN6vellum7runtime3logEi\n"
           "0x00001010\t0x00000010\t[  1] __ZTIN6vellum5value10ParamModelE\n"
           "0x00001020\t0x00000010\t[  2] __ZN6vellum8graphics5SceneC1Ev\n"
           "# Dead Stripped Symbols:\n<<dead>>\t0x00000010\t[  1] __ZN6vellum7runtime4deadEv\n")
    EXPORTS = ("x [arm64]:\n    -exports:\n        offset      symbol\n"
               "        0x00001000  __ZN6vellum7runtime3logEi\n        0x00001020  __ZN6vellum8graphics5SceneC1Ev\n")
    INTEL_MAP = (MAP.replace("# Arch: arm64", "# Arch: x86_64").replace("0x00001000", "0x000020A0")
                 .replace("<<dead>>\t", "<<dead>> \t"))
    INTEL_EXPORTS = EXPORTS.replace("[arm64]", "[x86_64]").replace("0x00001000", "0x000020a0")

    def test_intel_map_and_exports_must_match_the_slice(self) -> None:
        self.assertEqual(self.image_symbols(self.INTEL_MAP, self.INTEL_EXPORTS, arch="x86_64"),
                         {"__ZN6vellum7runtime3logEi"})
        with self.assertRaisesRegex(si.InspectionError, "expected x86_64, found arm64"):
            self.image_symbols(self.MAP, self.INTEL_EXPORTS, arch="x86_64")
        with self.assertRaisesRegex(si.InspectionError, "absent or at another address"):
            self.image_symbols(self.INTEL_MAP, self.INTEL_EXPORTS.replace("0x000020a0", "0x000020b0"), arch="x86_64")

    def test_an_image_contributes_what_it_exports_from_mirror_archives(self) -> None:
        # The native graphics object linked into the same image is not mirror
        # code; the hidden typeinfo copy cannot meet a native one; a
        # dead-stripped definition is not in the image.
        self.assertEqual(self.image_symbols(self.MAP, self.EXPORTS), {"__ZN6vellum7runtime3logEi"})

    def test_an_image_map_must_be_the_images_own_and_see_mirror_inputs(self) -> None:
        with self.assertRaises(si.InspectionError):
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
        with self.assertRaises(si.InspectionError):
            self.image_symbols(self.MAP, self.EXPORTS, returncode=1)
        with self.assertRaises(si.InspectionError):
            self.image_symbols(self.MAP, self.EXPORTS + "garbage row\n")
        with self.assertRaises(si.InspectionError):
            self.image_symbols(self.MAP, "x [arm64]:\n    -exports:\n        offset      symbol\n")
        with self.assertRaises(si.InspectionError):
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
        with tempfile.TemporaryDirectory() as tmp:
            arm_map = Path(tmp) / "vellum-skia-dawn-provider-arm64.map"
            arm_map.write_text(self.MAP.replace("libprovider.dylib", "/tmp/ld/libprovider-arm64.out"))
            intel_map = Path(tmp) / "vellum-skia-dawn-provider-x86_64.map"
            intel_map.write_text(self.INTEL_MAP.replace("libprovider.dylib", "/tmp/ld/libprovider-x86_64.out"))
            argv = ["mirror_symbol_intersection.py", "--old", "pulp", "--new", "vellum", "--namespace", "vellum::runtime",
                    "--mirror-image", "libprovider.dylib", "--native", "native.a", "--mirror-map", str(arm_map)]
            mirror = "__ZN6vellum7runtime3logEi"
            other = "__ZN6vellum7runtime6KernelC1Ev"

            def fake_run(command):
                if command[1] == "lipo":
                    return "arm64 x86_64"
                return self.EXPORTS if command[3] == "arm64" else self.INTEL_EXPORTS

            def fake_demangle(names):
                return {"vellum::runtime::" + name for name in names}

            with mock.patch.object(si, "run", side_effect=fake_run), \
                    mock.patch.object(si, "defined_symbols", side_effect=lambda archive, arch:
                                      {mirror} if arch == "x86_64" else {other}), \
                    mock.patch.object(si, "demangle", side_effect=fake_demangle), \
                    mock.patch.object(si, "private_externs", return_value=0), \
                    mock.patch.object(si, "objc_classes", return_value=set()), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with mock.patch.object(sys, "argv", argv):
                    self.assertEqual(si.main(), 3)
                with mock.patch.object(sys, "argv", argv + ["--mirror-map", str(intel_map)]):
                    self.assertEqual(si.main(), 1)

    def test_a_failed_demangle_is_an_error_even_beside_healthy_inputs(self) -> None:
        ok = {"mirror.dylib": {"vellum::runtime::log(int)"}, "other.a": {"vellum::runtime::log(int)"},
              "native.a": {"vellum::runtime::log(int)"}}
        calls = []

        def filt(command, input, **kwargs):
            calls.append(input)
            # The mirror input's demangle fails; the native one is healthy.
            if "mirror" in input or input == "mirror.dylib":
                return mock.Mock(stdout="", stderr="boom", returncode=1)
            return mock.Mock(stdout=input, stderr="", returncode=0)

        names = {"mirror.dylib": {"mirror"}, "native.a": {"vellum::runtime::Kernel::run()"}}
        argv = ["mirror_symbol_intersection.py", "--old", "pulp", "--new", "vellum", "--namespace",
                "vellum::runtime", "--mirror", "mirror.dylib", "--native", "native.a"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(si, "defined_symbols", lambda a, arch: names[a]), \
                mock.patch.object(si.subprocess, "run", side_effect=filt), \
                mock.patch.object(si, "private_externs", return_value=0), \
                mock.patch.object(si, "objc_classes", lambda a, arch: set()), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(si.main(), 3)
        self.assertIn("c++filt failed", err.getvalue())
        with mock.patch.object(si.subprocess, "run", return_value=mock.Mock(stdout="", stderr="", returncode=0)):
            with self.assertRaisesRegex(si.InspectionError, "returned 0 names for 1"):
                si.demangle({"_x"})
        with mock.patch.object(si.subprocess, "run", return_value=mock.Mock(stdout="a\nb\n", stderr="", returncode=0)):
            self.assertEqual(si.demangle({"_x", "_y"}), {"a", "b"})

    def test_the_defined_symbol_reader_keeps_only_definitions(self) -> None:
        nm = "__ZN6vellum7runtime3logEi T 10 4\n__ZN6vellum7runtime6KernelC1Ev U\n_local t 0 0\n"
        result = mock.Mock(stdout=nm, returncode=0)
        with mock.patch.object(si.subprocess, "run", return_value=result):
            self.assertEqual(si.defined_symbols("x.a"), {"__ZN6vellum7runtime3logEi", "_local"})


if __name__ == "__main__":
    unittest.main()
