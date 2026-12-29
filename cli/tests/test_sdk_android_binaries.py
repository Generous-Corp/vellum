#!/usr/bin/env python3
"""An Android SDK ships resolved, unhooked libraries and symbols that match them."""

from __future__ import annotations

from pathlib import Path
import struct
import sys
import tarfile
import tempfile
import unittest
import zipfile

SCRIPT_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import sdk_android_binaries as android  # noqa: E402
import sdk_native_binaries as native  # noqa: E402
import sdk_release_matrix as matrix  # noqa: E402

TARGET = "android-arm64-v8a"
COMMIT = "a" * 40
DRAW = "_ZN6vellum6canvas4drawEv"
INIT = "_ZN6vellum4view18init_accessibilityERNS0_4ViewEPv"
SHUTDOWN = "_ZN6vellum4view22shutdown_accessibilityEPv"


def make_library(*, defines=("vellum_anchor",), needs=(), weak=(), local=(), hidden=(),
                 loads=(), debug=b"", build_id=b"\xaa" * 20, machine=183) -> bytes:
    """An ELF64 shared object; `local` names dynamic local symbols, `hidden` static ones."""

    strings = bytearray(b"\0")

    def table(rows) -> bytes:
        out = bytes(24)
        for name, info, section in rows:
            out += struct.pack("<IBBHQQ", len(strings), info, 0, section, 0, 0)
            strings.extend(name.encode() + b"\0")
        return out

    dynamic = table([*((name, 0x02, 1) for name in local), *((name, 0x12, 1) for name in defines),
                     *((name, 0x10, 0) for name in needs), *((name, 0x20, 0) for name in weak)])
    static = table([(name, 0x02, 1) for name in hidden])
    libraries = b""
    for name in loads:
        libraries += struct.pack("<QQ", 1, len(strings))
        strings.extend(name.encode() + b"\0")
    names = b"\0.debug_info\0"
    note = struct.pack("<III", 4, len(build_id), 3) + b"GNU\0" + build_id
    bodies = [(0, b"", 0, 0), (7, note, 0, 0), (3, bytes(strings), 0, 0), (11, dynamic, 2, 0),
              (2, static, 2, 0), (1, debug, 0, 1), (6, libraries, 2, 0), (3, names, 0, 0)]
    data, headers = bytearray(64), b""
    for kind, body, link, name in bodies:
        data += bytes(-len(data) % 8)
        headers += struct.pack("<IIQQQQIIQQ", name, kind, 0, 0, len(data), len(body), link, 0, 8, 0)
        data += body
    data += bytes(-len(data) % 8)
    data[:8] = b"\x7fELF\x02\x01\x01\x00"
    struct.pack_into("<HH", data, 16, 3, machine)
    struct.pack_into("<Q", data, 0x28, len(data))
    struct.pack_into("<HHH", data, 0x3A, 64, len(bodies), len(bodies) - 1)
    return bytes(data + headers)


class AndroidTree(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.install, self.symbols = self.root / "install", self.root / "symbols"

    def write(self, relative: str, data: bytes, tree: Path | None = None) -> Path:
        path = (tree or self.install) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class InstalledLibraries(AndroidTree):
    def refuse(self, message: str) -> None:
        with self.assertRaisesRegex(android.ArtifactError, message):
            android.check_android_libraries(self.install, TARGET)

    def test_libraries_that_resolve_one_another_pass(self):
        self.write("lib/libprovider.so", make_library(defines=(DRAW,), needs=("malloc",)))
        self.write("mirror/lib/libcanvas.so", make_library(
            needs=(DRAW,), weak=("_ZN6vellum4hookEv",), loads=("libc.so", "libprovider.so")))
        self.write("mirror/lib/libview.so", make_library(needs=(DRAW,), loads=("libcanvas.so",)))
        android.check_android_libraries(self.install, TARGET)

    def test_a_symbol_of_a_library_that_is_not_loaded_is_refused(self):
        self.write("lib/libprovider.so", make_library(defines=(DRAW,)))
        self.write("lib/libcanvas.so", make_library(needs=(DRAW,), loads=("libc.so",)))
        self.refuse(f"lib/libcanvas.so needs symbols no installed library it loads exports: {DRAW}")

    def test_two_libraries_of_one_name_are_refused(self):
        for directory in ("lib", "mirror/lib"):
            self.write(f"{directory}/libcanvas.so", make_library())
        self.refuse("carries two libraries named libcanvas.so")

    def test_an_exported_jni_load_hook_is_refused(self):
        for hook in ("JNI_OnLoad", "JNI_OnUnload", "JNI_OnLoad_vellum"):
            with self.subTest(hook=hook):
                self.write("lib/libprovider.so", make_library(defines=("vellum_anchor", hook)))
                self.refuse(f"lib/libprovider.so exports a JNI load hook: {hook}")

    def test_a_hidden_jni_load_hook_and_jni_methods_pass(self):
        self.write("lib/libprovider.so", make_library(
            defines=("Java_com_vellum_render_VellumGpuSurface_nativeCreate",),
            local=("JNI_OnLoad",), hidden=("JNI_OnLoad",)))
        android.check_android_libraries(self.install, TARGET)

    def test_an_accessibility_provider_entry_point_is_refused(self):
        for name in (INIT, SHUTDOWN):
            for use in ("defines", "needs", "hidden"):
                with self.subTest(name=name, use=use):
                    self.write("lib/libprovider.so", make_library(**{use: (name,)}))
                    self.refuse(f"accessibility provider entry point {TARGET} does not have: {name}")

    def test_an_unresolved_vellum_symbol_is_refused(self):
        for name in (DRAW, "_ZN11gpu_runtime6attachEv", "_ZNSt6vectorIN6vellum4viewEE4pushEv"):
            with self.subTest(name=name):
                self.write("lib/libprovider.so", make_library(needs=(name,), local=(name,)))
                self.refuse(f"needs symbols no installed library it loads exports: {name}")

    WINDOW_HOST = (android.WINDOW_HOST_INSTALL, android.WINDOW_HOST_CREATE)

    def test_a_tree_without_the_window_host_header_needs_none_of_its_exports(self):
        # The SDK before the window host: the WindowHost::create stub, some of
        # the Java methods, and SDL's.
        self.write("lib/libprovider.so", make_library(defines=(
            android.WINDOW_HOST_CREATE, "Java_com_pulp_PulpActivity_nativeOnPermissionResult",
            "Java_org_libsdl_app_SDLActivity_nativeQuit")))
        android.check_android_libraries(self.install, TARGET)
        self.write(android.WINDOW_HOST_HEADER, b"")
        self.refuse("do not export the Android window host")

    def test_the_window_host_header_needs_the_window_and_editor_entry_points(self):
        self.write(android.WINDOW_HOST_HEADER, b"")
        every = (*self.WINDOW_HOST, *android.EDITOR_HOST_CREATE, *android.JAVA_METHODS)
        for names, message in ((self.WINDOW_HOST, "the Android window host"),
                               (android.EDITOR_HOST_CREATE, "PluginViewHost::create")):
            for missing in names:
                with self.subTest(missing=missing):
                    self.write("lib/libprovider.so", make_library(defines=[n for n in every if n != missing]))
                    self.refuse(f"do not export {message}: {missing}$")
        self.write("lib/libprovider.so", make_library(defines=every))
        android.check_android_libraries(self.install, TARGET)

    def test_the_java_methods_are_exactly_the_listed_ones(self):
        hosts = (*self.WINDOW_HOST, *android.EDITOR_HOST_CREATE)
        extra = "Java_com_vellum_view_VellumView_nativeTouch"
        self.write(android.WINDOW_HOST_HEADER, b"")
        self.write("lib/libprovider.so", make_library(defines=(*hosts, *android.JAVA_METHODS, extra)))
        self.refuse(f"export unlisted Java methods: {extra}$")
        for name in sorted(android.JAVA_METHODS):
            with self.subTest(missing=name):
                self.write("lib/libprovider.so", make_library(defines=(*hosts, *(android.JAVA_METHODS - {name}))))
                self.refuse(f"do not export Java methods: {name}$")

    def test_a_tree_without_checkable_libraries_is_refused(self):
        self.install.mkdir()
        self.refuse("carries no shared library")
        self.write("lib/libprovider.so", make_library(defines=()))
        self.refuse("no dynamic symbols")

    def test_another_machine_is_refused(self):
        self.write("lib/libprovider.so", make_library(machine=62))
        self.refuse(f"not built for {TARGET}")
        with self.assertRaisesRegex(android.ArtifactError, f"not built for {TARGET}"):
            native.normalize_native_binaries(self.install, COMMIT, TARGET, {})

    def test_a_builder_path_is_refused(self):
        ndk = self.root / "sdk/ndk/30"
        self.write("lib/libvalue.a", b"!<arch>\n/android-ndk/sysroot/usr/include")
        android.check_no_builder_paths(self.install, [ndk])
        self.write("lib/libvalue.a", f"!<arch>\n{ndk}/sysroot/usr/include".encode())
        with self.assertRaisesRegex(android.ArtifactError, "names a builder path .*: lib/libvalue.a"):
            android.check_no_builder_paths(self.install, [ndk])


class DebugSymbols(AndroidTree):
    LIBRARY = "lib/libprovider.so"

    def archive(self, *, library=None, debug=None, build_ids=(COMMIT, COMMIT)):
        """Normalize both trees as the builder does, then write both archives."""
        self.write(self.LIBRARY, library or make_library())
        self.write(self.LIBRARY, debug or make_library(debug=b"dwarf"), self.symbols)
        self.write("lib/libvalue.a", b"!<arch>\n", self.symbols)
        for tree, commit in zip((self.install, self.symbols), build_ids):
            native.normalize_native_binaries(tree, commit, TARGET, {})
        sdk = self.root / f"vellum-sdk-1.2.3-{TARGET}.tar.gz"
        with tarfile.open(sdk, "w:gz") as bundle:
            bundle.add(self.install / self.LIBRARY, "framework/" + self.LIBRARY)
        symbols = self.root / android.symbols_archive_name(sdk.name)
        return sdk, android.write_symbols_archive(self.install, self.symbols, symbols, TARGET)

    def test_symbols_match_their_library_by_build_id(self):
        sdk, symbols = self.archive()
        self.assertEqual(matrix.sdk_assets("1.2.3", TARGET), (sdk.name, symbols.name))
        prefix = symbols.name.removesuffix(".zip")
        with zipfile.ZipFile(symbols) as bundle:
            self.assertEqual(bundle.namelist(), [f"{prefix}/{self.LIBRARY}", f"{prefix}/lib/libvalue.a"])
            debug = bundle.read(f"{prefix}/{self.LIBRARY}")
        installed = (self.install / self.LIBRARY).read_bytes()
        self.assertEqual(android.elf_build_id(debug, symbols, TARGET),
                         android.elf_build_id(installed, sdk, TARGET))
        self.assertNotEqual(android.elf_build_id(debug, symbols, TARGET), b"\xaa" * 20)
        receipt = matrix.validate_provider_sidecar(sdk, symbols)
        self.assertEqual(receipt["sidecar"], symbols.name)

    def test_symbols_of_another_build_are_refused(self):
        with self.assertRaisesRegex(android.ArtifactError, "another build-id"):
            self.archive(build_ids=(COMMIT, "b" * 40))

    def test_symbols_without_debug_information_are_refused(self):
        with self.assertRaisesRegex(android.ArtifactError, "no debug information"):
            self.archive(debug=make_library())

    def test_a_library_without_symbols_is_refused(self):
        self.write("lib/libextra.so", make_library())
        with self.assertRaisesRegex(android.ArtifactError, "differ: lib/libextra.so"):
            self.archive()

    def test_a_published_archive_with_other_contents_is_refused(self):
        sdk, symbols = self.archive()
        prefix = symbols.name.removesuffix(".zip") + "/"
        wrong = native.native_identity("vellum-elf", self.LIBRARY, "b" * 40, TARGET)[:20]
        for name, data, message in (
            (prefix + self.LIBRARY, make_library(debug=b"dwarf", build_id=wrong), "another build-id"),
            (prefix + "../" + self.LIBRARY, make_library(debug=b"dwarf"), "unsafe or unexpected"),
            (prefix + "lib/notes.txt", b"", "unsafe or unexpected"),
            (prefix + "lib/libother.so", make_library(debug=b"dwarf"), "no single debug file"),
        ):
            with self.subTest(name=name, message=message):
                info = zipfile.ZipInfo(name)
                info.external_attr = 0o100644 << 16
                with zipfile.ZipFile(symbols, "w") as bundle:
                    bundle.writestr(info, data)
                with self.assertRaisesRegex(android.ArtifactError, message):
                    android.validate_symbols_archive(sdk, symbols, TARGET)

    def test_the_split_strips_the_library_and_keeps_its_debug_information(self):
        ndk = self.root / "ndk"
        tools = ndk / "toolchains/llvm/prebuilt/host/bin"
        library = self.write(self.LIBRARY, make_library(debug=b"dwarf"))
        static = self.write("lib/libvalue.a", b"unstripped")
        calls = []
        with self.assertRaisesRegex(android.ArtifactError, "one NDK llvm-objcopy, found 0"):
            android.split_debug_info(self.install, self.symbols, [static], ndk, calls.append)
        for name in ("llvm-objcopy", "llvm-strip"):
            self.write(name, b"", tools)
        android.split_debug_info(self.install, self.symbols, [static], ndk, calls.append)
        self.assertEqual(calls, [
            [str(tools / "llvm-objcopy"), "--only-keep-debug", str(library), str(self.symbols / self.LIBRARY)],
            [str(tools / "llvm-strip"), "--strip-debug", str(library)],
            [str(tools / "llvm-strip"), "--strip-debug", str(static)],
        ])
        self.assertEqual((self.symbols / "lib/libvalue.a").read_bytes(), b"unstripped")


if __name__ == "__main__":
    unittest.main()
