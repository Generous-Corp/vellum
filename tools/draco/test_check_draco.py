#!/usr/bin/env python3
"""Negative controls for check_draco.py's source and symbol checks."""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_draco as cd  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
FILES = ("CMakeLists.txt", cd.MODULE, "DEPENDENCIES.md", "NOTICE.md", "provenance/third-party-lock.json")


class SourceChecks(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for rel in FILES:
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / rel, self.root / rel)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def edit(self, rel: str, old: str, new: str) -> None:
        path = self.root / rel
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def test_the_real_tree_is_clean(self) -> None:
        self.assertEqual(cd.source_errors(REPO), [])

    def test_default_on_is_refused(self) -> None:
        text = (self.root / "CMakeLists.txt").read_text(encoding="utf-8")
        start = text.index(f"option({cd.OPTION}")
        end = text.index("OFF)", start)
        (self.root / "CMakeLists.txt").write_text(text[:end] + "ON)" + text[end + 4:], encoding="utf-8")
        self.assertTrue(any("must default to OFF" in e for e in cd.source_errors(self.root)))

    def test_fetch_before_the_early_return_is_refused(self) -> None:
        self.edit(cd.MODULE, "include_guard(GLOBAL)", "include_guard(GLOBAL)\nFetchContent_Declare(x URL y)")
        self.assertTrue(any("before its early return" in e for e in cd.source_errors(self.root)))

    def test_a_drifted_digest_is_refused(self) -> None:
        pin = cd.pins(REPO)["sha256"]
        self.edit(cd.MODULE, pin, "0" * 64)
        errors = cd.source_errors(self.root)
        self.assertTrue(any("DEPENDENCIES.md" in e for e in errors))
        self.assertTrue(any("third-party-lock.json" in e for e in errors))

    def test_a_missing_lock_entry_is_refused(self) -> None:
        path = self.root / "provenance/third-party-lock.json"
        lock = json.loads(path.read_text(encoding="utf-8"))
        lock["dependencies"] = [d for d in lock["dependencies"] if d.get("name") != "Draco"]
        path.write_text(json.dumps(lock), encoding="utf-8")
        self.assertTrue(any("exactly one Draco entry" in e for e in cd.source_errors(self.root)))

    def test_a_missing_notice_is_refused(self) -> None:
        self.edit("NOTICE.md", "## Optional native Draco decoding", "## Something else")
        self.assertTrue(any("no Draco section" in e for e in cd.source_errors(self.root)))


    def refused(self, fragment: str) -> None:
        errors = cd.source_errors(self.root)
        self.assertTrue(any(fragment in e for e in errors), (fragment, errors))

    def test_a_digest_changed_everywhere_still_needs_the_module_hash_line(self) -> None:
        self.edit(cd.MODULE, '    URL_HASH "SHA256=${VELLUM_DRACO_SHA256}"\n', "")
        self.refused("URL_HASH")

    def test_a_url_hard_coded_to_another_tag_is_refused(self) -> None:
        self.edit(cd.MODULE, "refs/tags/${VELLUM_DRACO_VERSION}.tar.gz", "refs/tags/1.5.7.tar.gz")
        self.refused("must fetch exactly")

    def test_a_fork_url_is_refused(self) -> None:
        self.edit(cd.MODULE, "https://github.com/google/draco/", "https://github.com/evil/draco/")
        self.refused("must fetch exactly")

    def test_a_floating_branch_url_is_refused(self) -> None:
        self.edit(cd.MODULE, "refs/tags/${VELLUM_DRACO_VERSION}.tar.gz", "refs/heads/main.tar.gz")
        self.refused("must fetch exactly")

    def test_a_git_fetch_is_refused(self) -> None:
        self.edit(cd.MODULE, "    DOWNLOAD_EXTRACT_TIMESTAMP TRUE",
                  "    GIT_REPOSITORY https://github.com/google/draco\n    GIT_TAG main\n    DOWNLOAD_EXTRACT_TIMESTAMP TRUE")
        self.refused("GIT_REPOSITORY")
        self.refused("GIT_TAG")

    def test_a_lock_source_on_a_fork_is_refused(self) -> None:
        path = self.root / "provenance/third-party-lock.json"
        lock = json.loads(path.read_text(encoding="utf-8"))
        for d in lock["dependencies"]:
            if d.get("name") == "Draco":
                d["source"] = "https://github.com/evil/draco/archive/refs/tags/1.5.9.tar.gz"
        path.write_text(json.dumps(lock), encoding="utf-8")
        self.refused("lock entry's source")

    def test_a_lock_commit_of_zeros_is_refused(self) -> None:
        path = self.root / "provenance/third-party-lock.json"
        lock = json.loads(path.read_text(encoding="utf-8"))
        for d in lock["dependencies"]:
            if d.get("name") == "Draco":
                d["commit"] = "0" * 40
        path.write_text(json.dumps(lock), encoding="utf-8")
        self.refused("lock entry's commit")

    def test_the_transcoder_on_is_refused(self) -> None:
        self.edit(cd.MODULE, "set(DRACO_TRANSCODER_SUPPORTED OFF", "set(DRACO_TRANSCODER_SUPPORTED ON")
        self.refused("DRACO_TRANSCODER_SUPPORTED OFF")

    def test_a_non_apache_row_is_refused(self) -> None:
        text = (self.root / "DEPENDENCIES.md").read_text(encoding="utf-8")
        row = next(line for line in text.splitlines() if line.startswith("| Draco "))
        (self.root / "DEPENDENCIES.md").write_text(
            text.replace(row, row.replace("Apache-2.0", "GPL-3.0")), encoding="utf-8")
        self.refused("must name Apache-2.0")

    def test_an_unpinned_download_before_the_guard_is_refused(self) -> None:
        self.edit(cd.MODULE, "include_guard(GLOBAL)",
                  "include_guard(GLOBAL)\nfile(DOWNLOAD https://example.com/x.tgz x.tgz)")
        self.refused("file(DOWNLOAD")

    def test_a_second_fetch_is_refused(self) -> None:
        self.edit(cd.MODULE, "FetchContent_MakeAvailable(vellum_draco)",
                  "FetchContent_MakeAvailable(vellum_draco)\nExternalProject_Add(x URL https://example.com/y.tgz)")
        self.refused("ExternalProject_Add")

    def test_the_root_forcing_the_option_on_is_refused(self) -> None:
        with open(self.root / "CMakeLists.txt", "a", encoding="utf-8") as handle:
            handle.write(f"\nset({cd.OPTION} ON CACHE BOOL \"\" FORCE)\n")
        self.refused("sets VELLUM_ENABLE_DRACO on or forces it")

    def test_an_encoder_symbol_is_recognised(self) -> None:
        self.assertTrue(cd.is_draco_encoder_symbol("__ZN5draco7Encoder6EncodeEv"))
        self.assertTrue(cd.is_draco_encoder_symbol("__ZN5draco11MeshEncoderC2Ev"))
        self.assertFalse(cd.is_draco_encoder_symbol("__ZN5draco7Decoder18DecodeMeshFromBufferEv"))

    def test_a_decoder_closure_method_taking_an_encoder_buffer_is_not_an_encoder(self) -> None:
        # The decoder links these transform methods; EncoderBuffer is only a parameter.
        for symbol in (
            "__ZNK5draco28AttributeOctahedronTransform16EncodeParametersEPNS_13EncoderBufferE",
            "__ZNK5draco30AttributeQuantizationTransform16EncodeParametersEPNS_13EncoderBufferE",
        ):
            self.assertTrue(cd.is_draco_symbol(symbol))
            self.assertFalse(cd.is_draco_encoder_symbol(symbol))



class SymbolChecks(unittest.TestCase):
    def test_draco_symbols_are_recognised_and_skia_is_not(self) -> None:
        self.assertTrue(cd.is_draco_symbol("__ZN5draco7Decoder18DecodeMeshFromBufferEPNS_13DecoderBufferE"))
        self.assertFalse(cd.is_draco_symbol("__ZN6vellum6render12decode_dracoEPKhm"))

    def test_a_missing_library_is_an_inspection_error_not_an_empty_list(self) -> None:
        with self.assertRaises(cd.InspectionError):
            cd.defined_symbols(Path("/nonexistent/libvellum-skia-dawn-provider.dylib"))


class PlatformGate(unittest.TestCase):
    """Draco admits only supported native architectures."""

    def configure(self, system: str, processor: str, architectures: str = "") -> subprocess.CompletedProcess:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "draco").mkdir()
        (root / "draco/CMakeLists.txt").write_text("add_library(draco_static INTERFACE)\n", encoding="utf-8")
        (root / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.24)\nproject(gate LANGUAGES NONE)\n"
            f'set(CMAKE_SYSTEM_NAME "{system}")\nset(CMAKE_SYSTEM_PROCESSOR "{processor}")\n'
            f'set(CMAKE_OSX_ARCHITECTURES "{architectures}")\n'
            "set(VELLUM_ENABLE_DRACO ON)\nset(VELLUM_ENABLE_MIRROR ON)\n"
            f'include("{REPO / cd.MODULE}")\n', encoding="utf-8")
        return subprocess.run(["cmake", "-S", str(root), "-B", str(root / "build"),
                               f"-DFETCHCONTENT_SOURCE_DIR_VELLUM_DRACO={root / 'draco'}"],
                              capture_output=True, text=True, check=False)

    def test_one_macos_architecture_is_admitted(self) -> None:
        for arguments in (("Darwin", "arm64"), ("Darwin", "arm64", "arm64"),
                          ("Darwin", "x86_64", "x86_64"), ("Darwin", "arm64", "x86_64")):
            with self.subTest(arguments=arguments):
                done = self.configure(*arguments)
                self.assertEqual(done.returncode, 0, done.stderr)

    def test_linux_x64_and_arm64_are_admitted(self) -> None:
        for processor in ("x86_64", "aarch64", "arm64"):
            with self.subTest(processor=processor):
                done = self.configure("Linux", processor)
                self.assertEqual(done.returncode, 0, done.stderr)

    def test_other_platforms_and_a_two_architecture_build_are_refused(self) -> None:
        for arguments in (("Linux", "i686"), ("Android", "aarch64"), ("Windows", "AMD64"),
                          ("iOS", "arm64"), ("Darwin", "i386"),
                          ("Darwin", "arm64", "arm64;x86_64"), ("Darwin", "arm64", "arm64e")):
            with self.subTest(arguments=arguments):
                done = self.configure(*arguments)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("VELLUM_ENABLE_DRACO is supported only on macOS and Linux", " ".join(done.stderr.split()))


@unittest.skipUnless(shutil.which("c++") and shutil.which("nm"), "requires a C++ compiler and nm")
class BuildChecks(unittest.TestCase):
    """The build check reads the shared libraries of the platform it runs on."""

    SUFFIX = ".dylib" if sys.platform == "darwin" else ".so"
    DRACO = "namespace draco { struct Decoder { int Decode(); }; int Decoder::Decode() { return 1; } }\n"

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.build = Path(temporary.name)

    def library(self, stem: str, source: str) -> None:
        text = self.build / f"{stem}.cpp"
        text.write_text(source, encoding="utf-8")
        subprocess.run(["c++", "-shared", "-fPIC", str(text), "-o",
                        str(self.build / f"{stem}-0123abcd{self.SUFFIX}")], check=True)

    def test_an_off_build_without_draco_passes_and_a_planted_symbol_fails(self) -> None:
        (self.build / "CMakeCache.txt").write_text(f"{cd.OPTION}:BOOL=OFF\n", encoding="utf-8")
        self.library("libvellum-skia-dawn-provider", "int provider() { return 0; }\n")
        self.library("libvellum-mirror-canvas", "int canvas() { return 0; }\n")
        self.assertEqual(cd.build_errors(self.build, "off"), [])
        self.library("libvellum-mirror-canvas", self.DRACO)
        self.assertTrue(any("libvellum-mirror-canvas" in e for e in cd.build_errors(self.build, "off")))
        self.library("libvellum-skia-dawn-provider", self.DRACO)
        self.assertTrue(any("libvellum-skia-dawn-provider" in e for e in cd.build_errors(self.build, "off")))

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cmake"),
                         "requires the Linux linker and CMake")
    def test_linux_enabled_provider_hides_draco_exports(self) -> None:
        """Link the mirror render archive into providers and inspect ELF exports.

        The source assertion keeps this fixture coupled to the real Linux
        VellumMirror option. The negative provider omits it, proving that the
        inspection would catch removal of --exclude-libs.
        """
        mirror = (Path(__file__).resolve().parents[1] / "mirror/VellumMirror.cmake").read_text(encoding="utf-8")
        production_lines = (
            'target_link_libraries(pulp-render PRIVATE vellum-draco)',
            'target_link_libraries(vellum-skia-dawn-provider PRIVATE vellum-draco)',
            'target_link_options(vellum-skia-dawn-provider PRIVATE\n'
            '            "LINKER:--exclude-libs,$<TARGET_FILE_NAME:draco_static>")',
        )
        for line in production_lines:
            self.assertIn(line, mirror, f"production Draco wiring is missing: {line}")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "CMakeLists.txt").write_text(
                r"""cmake_minimum_required(VERSION 3.24)
project(draco_visibility LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 17)
add_library(draco_static STATIC draco.cpp)
set_target_properties(draco_static PROPERTIES POSITION_INDEPENDENT_CODE ON)
add_library(vellum-draco INTERFACE)
target_link_libraries(vellum-draco INTERFACE draco_static)
add_library(pulp-render STATIC render.cpp)
target_link_libraries(pulp-render PRIVATE vellum-draco)
add_library(vellum-skia-dawn-provider SHARED provider.cpp)
target_link_libraries(vellum-skia-dawn-provider PRIVATE pulp-render)
target_link_libraries(vellum-skia-dawn-provider PRIVATE vellum-draco)
target_link_options(vellum-skia-dawn-provider PRIVATE
    "LINKER:--exclude-libs,$<TARGET_FILE_NAME:draco_static>")
add_library(vellum-skia-dawn-provider-negative SHARED provider.cpp)
target_link_libraries(vellum-skia-dawn-provider-negative PRIVATE pulp-render)
target_link_libraries(vellum-skia-dawn-provider-negative PRIVATE vellum-draco)
""", encoding="utf-8")
            (root / "draco.cpp").write_text(
                r"""namespace draco { int decode() { return 7; } }
""", encoding="utf-8")
            (root / "render.cpp").write_text(
                r"""namespace draco { int decode(); }
extern "C" int mirror_render_decode() { return draco::decode(); }
""",
                encoding="utf-8")
            (root / "provider.cpp").write_text(
                r"""extern "C" int mirror_render_decode();
extern "C" int provider_decode() { return mirror_render_decode(); }
""",
                encoding="utf-8")
            configured = subprocess.run(
                ["cmake", "-S", str(root), "-B", str(root / "build"), "-G", "Ninja"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(configured.returncode, 0, configured.stderr)
            built = subprocess.run(
                ["cmake", "--build", str(root / "build")],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(built.returncode, 0, built.stderr)
            provider = root / "build/libvellum-skia-dawn-provider.so"
            negative = root / "build/libvellum-skia-dawn-provider-negative.so"
            exported = subprocess.run(
                ["nm", "-D", "--defined-only", str(provider)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(exported.returncode, 0, exported.stderr)
            self.assertNotIn("draco", exported.stdout.lower())
            resolved = subprocess.run(
                ["nm", "--defined-only", str(provider)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(resolved.returncode, 0, resolved.stderr)
            self.assertIn("draco", resolved.stdout.lower())
            negative_exported = subprocess.run(
                ["nm", "-D", "--defined-only", str(negative)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(negative_exported.returncode, 0, negative_exported.stderr)
            self.assertIn("draco", negative_exported.stdout.lower())


if __name__ == "__main__":
    unittest.main()
