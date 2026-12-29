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
        """Build the production Linux mirror wiring and inspect its ELF images.

        The temporary plan keeps the test small, but the targets and link
        options come from the production VellumDraco and VellumMirror modules.
        A second provider deliberately omits the production option so the
        export check has a planted negative control.
        """
        repo = REPO
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mirror = root / "mirror"
            (mirror / "tools/cmake").mkdir(parents=True)
            (mirror / "core/canvas/include/vellum/canvas").mkdir(parents=True)
            (mirror / "tools/cmake/PulpEmbedData.cmake").write_text("", encoding="utf-8")
            (mirror / "core/canvas/include/vellum/canvas/canvas.hpp").write_text(
                "namespace vellum::canvas { struct Color { static Color from_hsv(float, float, float); }; }\n",
                encoding="utf-8")

            (root / "draco").mkdir()
            (root / "draco/CMakeLists.txt").write_text(
                "add_library(draco_static STATIC draco.cpp)\n"
                "set_target_properties(draco_static PROPERTIES POSITION_INDEPENDENT_CODE ON)\n",
                encoding="utf-8")
            (root / "draco/draco.cpp").write_text(
                "namespace draco { int decode() { return 7; } }\n", encoding="utf-8")
            (root / "render.cpp").write_text(
                "#ifndef PULP_HAS_DRACO\n#error production Draco enablement is missing\n#endif\n"
                "namespace draco { int decode(); }\n"
                "extern \"C\" int mirror_render_decode() { return draco::decode(); }\n",
                encoding="utf-8")
            (root / "canvas.cpp").write_text(
                "#include \"" + str(mirror / "core/canvas/include/vellum/canvas/canvas.hpp") + "\"\n"
                "vellum::canvas::Color vellum::canvas::Color::from_hsv(float, float, float) { return {}; }\n",
                encoding="utf-8")
            for name in ("foundation", "state_core"):
                (root / f"{name}.cpp").write_text(
                    f"extern \"C\" int mirror_{name}_probe() {{ return 0; }}\n", encoding="utf-8")
            (root / "provider.cpp").write_text(
                "extern \"C\" int mirror_render_decode();\n"
                "extern \"C\" int provider_decode() { return mirror_render_decode(); }\n",
                encoding="utf-8")
            (root / "image_probe.cpp").write_text(
                "extern \"C\" int mirror_render_decode();\n"
                "extern \"C\" int mirror_image_decoder_probe() { return mirror_render_decode(); }\n",
                encoding="utf-8")
            (root / "mirror_package_stub.py").write_text("raise SystemExit(0)\n", encoding="utf-8")

            # Use the production module verbatim except for the package-planner
            # executable, which is replaced by a no-op because this fixture
            # supplies its own minimal generated plan below.
            module_dir = root / "tools/mirror"
            module_dir.mkdir(parents=True)
            for name in ("VellumMirror.cmake", "VellumMirrorPlatform.cmake",
                         "VellumProviderLink.cmake", "VellumWindowsExports.cmake",
                         "VellumRuntimeSource.cmake", "runtime_source_untracked.py"):
                source = repo / "tools/mirror" / name
                text = source.read_text(encoding="utf-8")
                if name == "VellumMirror.cmake":
                    text = text.replace(
                        '"${PROJECT_SOURCE_DIR}/tools/mirror/mirror_package.py"',
                        '"' + str(root / "mirror_package_stub.py") + '"')
                (module_dir / name).write_text(text, encoding="utf-8")

            generated = root / "build/generated/vellum-mirror"
            generated.mkdir(parents=True)
            plan = generated / "plan.cmake"
            plan.write_text(
                "set(VELLUM_MIRROR_SOURCE_DIR \"" + str(mirror) + "\")\n"
                "set(VELLUM_MIRROR_ROOT_NAMESPACE vellum)\n"
                "set(VELLUM_MIRROR_RECEIPT provenance/mirror/receipts/20261025-46cee5e4e6e2.json)\n"
                "set(VELLUM_MIRROR_CLOSURES)\n"
                "set(VELLUM_MIRROR_BUILD_INFO_DIR framework)\n"
                "set(VELLUM_MIRROR_CHOC_ROOT \"\")\n"
                "set(VELLUM_MIRROR_CHOC_HEADERS)\n"
                "set(VELLUM_MIRROR_LICENSED_DEPENDENCIES)\n"
                "set(VELLUM_MIRROR_DEPENDENCIES)\n"
                "set(VELLUM_MIRROR_BINARY_DATA_TARGETS)\n"
                "set(VELLUM_MIRROR_GPU_GUARD_CONFIG_DIR \"\")\n"
                "set(VELLUM_MIRROR_GPU_GUARD_MANIFEST \"" + str(repo / "framework/tools/cmake/PulpEmbedData.cmake") + "\")\n"
                "set(VELLUM_MIRROR_GPU_GUARD_COUNT 0)\n"
                "set(VELLUM_MIRROR_UNITS render-2d canvas foundation state-core)\n"
                "set(VELLUM_MIRROR_EXECUTABLES)\n"
                "set(VELLUM_MIRROR_UNIT_RENDER_2D_TARGETS pulp-render)\n"
                "set(VELLUM_MIRROR_UNIT_CANVAS_TARGETS pulp-canvas)\n"
                "set(VELLUM_MIRROR_UNIT_FOUNDATION_TARGETS pulp-foundation)\n"
                "set(VELLUM_MIRROR_UNIT_STATE_CORE_TARGETS pulp-state-core)\n"
                "set(VELLUM_MIRROR_UNIT_RENDER_2D_DEFINITIONS)\n"
                "set(VELLUM_MIRROR_UNIT_CANVAS_DEFINITIONS)\n"
                "set(VELLUM_MIRROR_UNIT_FOUNDATION_DEFINITIONS)\n"
                "set(VELLUM_MIRROR_UNIT_STATE_CORE_DEFINITIONS)\n"
                "set(VELLUM_MIRROR_TARGET_PULP_RENDER_SOURCES \"" + str(root / "render.cpp") + "\")\n"
                "set(VELLUM_MIRROR_TARGET_PULP_RENDER_INCLUDE_DIRS)\n"
                "set(VELLUM_MIRROR_TARGET_PULP_RENDER_DEFINITIONS)\n"
                "set(VELLUM_MIRROR_TARGET_PULP_RENDER_INTERNAL_LINKS)\n"
                "set(VELLUM_MIRROR_TARGET_PULP_RENDER_EXTERNAL_LINKS)\n"
                "set(VELLUM_MIRROR_TARGET_PULP_RENDER_SKIA ON)\n"
                "set(VELLUM_MIRROR_TARGET_PULP_RENDER_IN_TREE_INTERFACES)\n"
                "set(VELLUM_MIRROR_TARGET_PULP_RENDER_OPTION_SOURCE_COUNT 0)\n"
                "set(VELLUM_MIRROR_TARGET_PULP_RENDER_UNIT render-2d)\n"
                "set(VELLUM_MIRROR_TARGET_PULP_RENDER_TYPE STATIC_LIBRARY)\n"
                "set(VELLUM_MIRROR_TARGET_PULP_RENDER_DECLARED OFF)\n",
                encoding="utf-8")
            plan.write_text(
                plan.read_text(encoding="utf-8")
                + "set(VELLUM_MIRROR_TARGET_PULP_CANVAS_SOURCES \"" + str(root / "canvas.cpp") + "\")\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_CANVAS_INCLUDE_DIRS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_CANVAS_DEFINITIONS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_CANVAS_INTERNAL_LINKS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_CANVAS_EXTERNAL_LINKS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_CANVAS_SKIA ON)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_CANVAS_IN_TREE_INTERFACES)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_CANVAS_OPTION_SOURCE_COUNT 0)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_CANVAS_UNIT canvas)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_CANVAS_TYPE STATIC_LIBRARY)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_CANVAS_DECLARED OFF)\n",
                encoding="utf-8")
            plan.write_text(
                plan.read_text(encoding="utf-8")
                + "set(VELLUM_MIRROR_TARGET_PULP_FOUNDATION_SOURCES \"" + str(root / "foundation.cpp") + "\")\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_FOUNDATION_INCLUDE_DIRS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_FOUNDATION_DEFINITIONS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_FOUNDATION_INTERNAL_LINKS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_FOUNDATION_EXTERNAL_LINKS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_FOUNDATION_SKIA ON)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_FOUNDATION_IN_TREE_INTERFACES)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_FOUNDATION_OPTION_SOURCE_COUNT 0)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_FOUNDATION_UNIT foundation)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_FOUNDATION_TYPE STATIC_LIBRARY)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_FOUNDATION_DECLARED OFF)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_STATE_CORE_SOURCES \"" + str(root / "state_core.cpp") + "\")\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_STATE_CORE_INCLUDE_DIRS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_STATE_CORE_DEFINITIONS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_STATE_CORE_INTERNAL_LINKS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_STATE_CORE_EXTERNAL_LINKS)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_STATE_CORE_SKIA ON)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_STATE_CORE_IN_TREE_INTERFACES)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_STATE_CORE_OPTION_SOURCE_COUNT 0)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_STATE_CORE_UNIT state-core)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_STATE_CORE_TYPE STATIC_LIBRARY)\n"
                + "set(VELLUM_MIRROR_TARGET_PULP_STATE_CORE_DECLARED OFF)\n",
                encoding="utf-8")

            (root / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.24)\n"
                "set(CMAKE_SYSTEM_NAME Linux)\n"
                "set(CMAKE_SYSTEM_PROCESSOR x86_64)\n"
                "project(draco_visibility LANGUAGES CXX)\n"
                "set(CMAKE_BUILD_TYPE Release)\n"
                "set(CMAKE_INSTALL_LIBDIR lib)\nset(CMAKE_INSTALL_BINDIR bin)\nset(CMAKE_INSTALL_DATADIR share)\n"
                "set(VELLUM_BUILD_TESTS OFF)\nset(VELLUM_ENABLE_MIRROR ON)\n"
                "set(VELLUM_ENABLE_DRACO ON)\nset(VELLUM_ENABLE_V8 OFF)\n"
                "set(VELLUM_ENABLE_TRACING OFF)\nset(VELLUM_ENABLE_GRAPHICS OFF)\n"
                "set(VELLUM_ENABLE_GPU OFF)\nset(VELLUM_ENABLE_DEV_HOOKS OFF)\n"
                "set(VELLUM_ENABLE_ADDRESS_SANITIZER OFF)\n"
                "set(CMAKE_BUILD_WITH_INSTALL_RPATH ON)\n"
                "set(VELLUM_MACOS_DEPLOYMENT_TARGET 13.3)\n"
                "set(PROJECT_SOURCE_DIR \"" + str(repo) + "\")\n"
                "set(VELLUM_MIRROR_SOURCE_DIR \"" + str(mirror) + "\")\n"
                "set(VELLUM_MIRROR_PLATFORM_RECORD_ROOT \"" + str(repo / "provenance/framework/platforms") + "\")\n"
                "set(VELLUM_MIRROR_DEPS_DIR \"${CMAKE_BINARY_DIR}/deps\")\n"
                "set(VELLUM_SKIA_DIR \"${CMAKE_BINARY_DIR}/skia\")\n"
                "set(VELLUM_HAS_SKIA_DAWN ON)\nset(_vellum_expected_archive_sha256 probe)\n"
                "set(VELLUM_PROVIDER_CODE vellum-skia-dawn-provider)\n"
                "add_library(vellum-value INTERFACE)\n"
                "add_library(Vellum::Value ALIAS vellum-value)\n"
                "add_library(vellum-skia-dawn-provider SHARED provider.cpp)\n"
                "add_library(Vellum::SkiaDawnProvider ALIAS vellum-skia-dawn-provider)\n"
                "install(TARGETS vellum-value vellum-skia-dawn-provider EXPORT VellumMirrorTargets)\n"
                "include(\"" + str(repo / "cmake/VellumDraco.cmake") + "\")\n"
                "include(\"" + str(module_dir / "VellumMirror.cmake") + "\")\n"
                "target_sources(vellum-mirror-render-2d PRIVATE \"" + str(root / "image_probe.cpp") + "\")\n"
                "add_library(vellum-skia-dawn-provider-negative SHARED provider.cpp)\n"
                "target_link_libraries(vellum-skia-dawn-provider-negative PRIVATE pulp-render vellum-draco)\n",
                encoding="utf-8")

            configured = subprocess.run(
                ["cmake", "-S", str(root), "-B", str(root / "build"), "-G", "Ninja",
                 f"-DFETCHCONTENT_SOURCE_DIR_VELLUM_DRACO={root / 'draco'}"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(configured.returncode, 0, configured.stderr)
            built = subprocess.run(
                ["cmake", "--build", str(root / "build"), "--target",
                 "vellum-skia-dawn-provider", "vellum-mirror-render-2d",
                 "vellum-skia-dawn-provider-negative"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            providers = [path for path in (root / "build").glob("libvellum-skia-dawn-provider-*.so")
                         if path.name != "libvellum-skia-dawn-provider-negative.so"]
            self.assertEqual(len(providers), 1, providers)
            provider = providers[0]
            image = next((root / "build").glob("libvellum-mirror-render-2d-*.so"))
            negative = root / "build/libvellum-skia-dawn-provider-negative.so"

            def nm(*arguments: str) -> str:
                done = subprocess.run(["nm", *arguments], capture_output=True, text=True, check=False)
                self.assertEqual(done.returncode, 0, done.stderr)
                return done.stdout.lower()

            provider_exports = nm("-D", "--defined-only", str(provider))
            self.assertIn("mirror_render_decode", provider_exports)
            self.assertNotIn("draco", provider_exports)
            provider_symbols = nm("--defined-only", str(provider))
            self.assertIn("mirror_render_decode", provider_symbols)
            self.assertIn("draco", provider_symbols)
            image_exports = nm("-D", "--defined-only", str(image))
            self.assertNotIn("draco", image_exports)
            image_undefined = nm("-D", "--undefined-only", str(image))
            self.assertIn("mirror_render_decode", image_undefined)
            self.assertNotIn("draco", image_undefined)
            needed = subprocess.run(["readelf", "-d", str(image)], capture_output=True, text=True, check=False)
            self.assertEqual(needed.returncode, 0, needed.stderr)
            self.assertIn(provider.name, needed.stdout)
            negative_exports = nm("-D", "--defined-only", str(negative))
            self.assertIn("draco", negative_exports)

            # The production condition must be causal, rather than merely
            # present in the copied module.  Disable that exact Linux branch,
            # rebuild the same provider, and require the private Draco symbol
            # to become visible as the negative control.
            module_path = module_dir / "VellumMirror.cmake"
            module_text = module_path.read_text(encoding="utf-8")
            linux_option = (
                'if(CMAKE_SYSTEM_NAME STREQUAL "Linux")\n'
                '        target_link_options(vellum-skia-dawn-provider PRIVATE\n'
                '            "LINKER:--exclude-libs,$<TARGET_FILE_NAME:draco_static>")\n'
                '    endif()'
            )
            self.assertEqual(module_text.count(linux_option), 1)
            module_path.write_text(module_text.replace(linux_option, "if(FALSE)\n    endif()", 1),
                                   encoding="utf-8")
            reconfigured = subprocess.run(
                ["cmake", "-S", str(root), "-B", str(root / "build"), "-G", "Ninja"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(reconfigured.returncode, 0, reconfigured.stderr)
            rebuilt = subprocess.run(
                ["cmake", "--build", str(root / "build"), "--target",
                 "vellum-skia-dawn-provider"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)
            exposed = nm("-D", "--defined-only", str(provider))
            self.assertIn("draco", exposed)


if __name__ == "__main__":
    unittest.main()
