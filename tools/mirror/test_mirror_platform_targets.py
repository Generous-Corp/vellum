"""Evaluates VellumMirror.cmake itself for each declared platform.

The probe in platform_targets/ includes the real module under a forced-compiler
toolchain for the target system, with a stand-in planner and V8 resolver, and
reads back the target properties the module generated. Nothing is compiled.
"""
from __future__ import annotations

import concurrent.futures
import itertools
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

if __package__:
    from . import platform_closures
else:
    import platform_closures

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
PROBE = HERE / "platform_targets"
CC = shutil.which("clang") or shutil.which("cc")
CXX = shutil.which("clang++") or shutil.which("c++")


# The platforms the tests below probe. A declared platform missing from this
# set fails test_every_declared_platform_is_probed instead of going unprobed.
# The SDK is part of an iOS probe identity: device and simulator closures
# share a system and processor but have different packaging rules.
# Each list also drives its platform's configure test, so nothing here counts as
# probed without being configured.
LINUX_PROCESSORS = ("aarch64", "x86_64")
ANDROID_PROCESSORS = ("aarch64", "x86_64")
WINDOWS_PROCESSORS = ("AMD64", "arm64")
# A native Windows ARM64 host reports this spelling. The record holds the other.
WINDOWS_NATIVE_ARM64 = "ARM64"
IOS_SDKS = ("iphoneos", "iphonesimulator")
PROBED_PLATFORMS = {("Linux", processor, "") for processor in LINUX_PROCESSORS} | {
    ("Windows", processor, "") for processor in WINDOWS_PROCESSORS
} | {
    ("Android", processor, "") for processor in ANDROID_PROCESSORS
} | {
    ("iOS", "arm64", sdk) for sdk in IOS_SDKS
}


def declared_non_darwin(record_root: Path | None = None) -> set[tuple[str, str, str]]:
    """The non-Darwin platform and SDK identities the mirror declares."""
    override = f'set(VELLUM_MIRROR_PLATFORM_RECORD_ROOT "{record_root}")\n' if record_root else ""
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "declared.cmake"
        script.write_text(
            'cmake_minimum_required(VERSION 3.24)\n'
            f'include("{HERE / "VellumMirrorPlatform.cmake"}")\n{override}'
            'vellum_mirror_declared_platforms(_identities IDENTITIES)\n'
            'foreach(_identity IN LISTS _identities)\n'
            '    message(STATUS "DECLARED ${_identity}")\n'
            'endforeach()\n', encoding="utf-8")
        result = subprocess.run(["cmake", "-P", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    found = set()
    for line in (result.stdout + result.stderr).splitlines():
        if "DECLARED " in line:
            system, processor, sdk = line.split("DECLARED ", 1)[1].strip().split("|")
            if system != "Darwin":
                found.add((system, processor, sdk))
    return found


def link_tree(source: Path, destination: Path, replace: dict[str, Path]) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for entry in source.iterdir():
        if entry.name in ("__pycache__", ".DS_Store"):
            continue
        if entry.name in replace:
            (destination / entry.name).symlink_to(replace[entry.name])
        else:
            (destination / entry.name).symlink_to(entry)


def make_root(tmp: Path, platform_module: Path | None = None) -> Path:
    """A project root whose mirror module is the real one but whose planner and
    V8 resolver are the probe's stand-ins. `platform_module` replaces
    VellumMirrorPlatform.cmake, to plant a fault in it."""
    root = tmp / "root"
    root.mkdir()
    for name in ("cmake", "provenance", "gpu-runtime", "integrations"):
        (root / name).symlink_to(REPO / name)
    replaced = {"mirror_package.py": PROBE / "stub_mirror_package.py"}
    if platform_module:
        replaced["VellumMirrorPlatform.cmake"] = platform_module
    link_tree(HERE, root / "tools/mirror", replaced)
    framework = root / "framework"
    link_tree(REPO / "framework", framework, {})
    # The framework's tools directory is rebuilt so one resolver can be replaced.
    (framework / "tools").unlink()
    link_tree(REPO / "framework/tools", framework / "tools", {})
    (framework / "tools/cmake").unlink()
    link_tree(REPO / "framework/tools/cmake", framework / "tools/cmake",
              {"VellumV8Provider.cmake": PROBE / "StubV8Provider.cmake"})
    git = ["git", "-C", str(root), "-c", "user.name=probe", "-c", "user.email=probe@example.com"]
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "probe"], check=True)
    return root


def toolchain(system: str, processor: str, path: Path, apple_sdk: str = "") -> None:
    # Windows-Clang enables RC during configure, even without resource sources.
    # This probe never compiles resources and must not need a Windows SDK.
    resource_compiler = ('set(CMAKE_RC_COMPILER "${CMAKE_COMMAND}")\n'
                         if system == "Windows" else "")
    apple = (f'set(CMAKE_OSX_SYSROOT "{apple_sdk}")\n'
             f'set(CMAKE_OSX_ARCHITECTURES "{processor}")\n'
             if system == "iOS" else "")
    # CMake's Android platform module insists on an NDK before project() runs.
    # The probe only needs the target identity and generated properties, so
    # bootstrap that configure as Linux (which supports shared libraries and
    # the link features used by the mirror) and restore Android after project().
    cmake_system = "Linux" if system == "Android" else system
    path.write_text(
        f'set(CMAKE_SYSTEM_NAME {cmake_system})\n'
        f'set(CMAKE_SYSTEM_PROCESSOR {processor})\n'
        f'set(CMAKE_C_COMPILER "{CC}")\nset(CMAKE_CXX_COMPILER "{CXX}")\n'
        'set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)\n'
        f'{apple}'
        f'{resource_compiler}', encoding="utf-8")


def probe(tmp: Path, system: str, processor: str, v8: bool,
          apple_sdk: str = "", platform_module: Path | None = None) -> dict[tuple[str, str], str]:
    root = make_root(tmp, platform_module)
    report = tmp / "report.txt"
    command = ["cmake", "-S", str(PROBE), "-B", str(tmp / "build"),
               f"-DPROBE_ROOT={root}", f"-DPROBE_REPORT={report}",
               f"-DPROBE_TARGET_SYSTEM={system}",
               f"-DPROBE_TARGET_PROCESSOR={processor}",
               f"-DPROBE_V8={'ON' if v8 else 'OFF'}", "-DCMAKE_BUILD_TYPE=Release"]
    if system == "Darwin":
        command.append(f"-DCMAKE_OSX_ARCHITECTURES={processor}")
    else:
        toolchain(system, processor, tmp / "toolchain.cmake", apple_sdk)
        command.append(f"-DCMAKE_TOOLCHAIN_FILE={tmp / 'toolchain.cmake'}")
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError(f"{system} probe configure failed:\n{result.stdout}\n{result.stderr}")
    properties = {}
    for line in report.read_text(encoding="utf-8").splitlines():
        target, prop, value = line.split("|", 2)
        properties[(target, prop)] = value
    # What the generate step wrote: the runtime image manifest and the install
    # rules that place the files it names.
    properties[("runtime-images.json", "")] = (tmp / "build/runtime-images.json").read_text(encoding="utf-8")
    properties[("cmake_install.cmake", "")] = (tmp / "build/cmake_install.cmake").read_text(encoding="utf-8")
    return properties


def v8_provider_path(props) -> str:
    """The provider path the module compiles into pulp-view-script."""
    match = re.search(r'PULP_V8_PROVIDER_PATH=\\*"([^"\\]*)',
                      props[("pulp-view-script", "COMPILE_DEFINITIONS")])
    assert match, "pulp-view-script carries no PULP_V8_PROVIDER_PATH"
    return match.group(1)


@unittest.skipIf(os.name == "nt", "the probe root is assembled from symlinks")
@unittest.skipUnless(CC and CXX, "the probe needs a C and C++ compiler to identify")
class MirrorPlatformTargetTests(unittest.TestCase):
    def run_platform(self, system: str, processor: str, v8: bool = True,
                     apple_sdk: str = "", platform_module: Path | None = None):
        with tempfile.TemporaryDirectory() as tmp:
            return probe(Path(tmp), system, processor, v8, apple_sdk, platform_module)

    def test_every_declared_platform_is_probed(self) -> None:
        declared = declared_non_darwin()
        self.assertEqual(declared - PROBED_PLATFORMS, set())
        self.assertLessEqual(PROBED_PLATFORMS - declared, {("Android", "x86_64", "")})

    def test_a_declared_platform_that_is_not_probed_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "platforms"
            keys = ("android-arm64-v8a", "linux-x64", "windows-x64")
            for key in keys:
                shutil.copytree(REPO / "provenance/framework/platforms" / key, root / key)
            index = {"schema": "vellum.framework-platform-index.v1", "platforms": {
                key: f"provenance/framework/platforms/{key}/record.json" for key in keys}}
            (root / "index.json").write_text(json.dumps(index), encoding="utf-8")
            declared = declared_non_darwin(root)
        unprobed = {("Android", "aarch64", "")}
        self.assertEqual(declared - (PROBED_PLATFORMS - unprobed), unprobed)

    def test_windows_arm64_refuses_tampered_and_missing_manifest(self) -> None:
        root = REPO / platform_closures.ROOT
        record, units = platform_closures.load_record(REPO, "windows-arm64")
        self.assertEqual(len(units), 9)
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            staged = repo / platform_closures.ROOT
            staged.mkdir(parents=True)
            shutil.copyfile(root / "index.json", staged / "index.json")
            shutil.copytree(root / "windows-arm64", staged / "windows-arm64")
            manifest = repo / record["units"][0]["closure_manifest"]

            manifest.write_bytes(manifest.read_bytes() + b"\n")
            with self.assertRaisesRegex(platform_closures.RecordError, "does not match the record's digest"):
                platform_closures.load_record(repo, "windows-arm64")

            manifest.unlink()
            with self.assertRaisesRegex(platform_closures.RecordError, "is missing"):
                platform_closures.load_record(repo, "windows-arm64")

    def test_linux_generates_origin_rpath_x11_host_and_so_provider(self) -> None:
        for processor in LINUX_PROCESSORS:
            with self.subTest(processor=processor):
                props = self.run_platform("Linux", processor)
                for unit in ("view-core", "view-script", "canvas"):
                    rpath = props[(f"vellum-mirror-{unit}", "INSTALL_RPATH")]
                    self.assertIn("$ORIGIN", rpath)
                    self.assertNotIn("@loader_path", rpath)
                    self.assertEqual(props[(f"vellum-mirror-{unit}", "OSX_ARCHITECTURES")], "")
                    self.assertNotIn("exported_symbols_list",
                                     props[(f"vellum-mirror-{unit}", "LINK_OPTIONS")])
                self.assertEqual(v8_provider_path(props), "libv8.so")
                sources = props[("pulp-view-core", "SOURCES")]
                self.assertIn("gpu_plugin_editor_host_x11.cpp", sources)
                self.assertIn("plugin_view_host.cpp", sources)
                self.assertNotIn("gpu_plugin_editor_host_win.cpp", sources)
                self.assertIn("X11::X11", props[("pulp-view-core", "LINK_LIBRARIES")])
                self.assertIn("Vellum::SkiaDawnProvider",
                              props[("vellum-mirror-canvas", "INTERFACE_LINK_LIBRARIES")])
                self.assertIn("vellum-v8", props[("vellum-skia-dawn-provider", "LINK_LIBRARIES")])
                foundation = props[("vellum-mirror-foundation", "LINK_LIBRARIES")].split(";")
                self.assertNotIn("android", foundation)
                self.assertNotIn("log", foundation)
                self.assertNotIn("gpu-runtime-device-api", props[("pulp-render", "LINK_LIBRARIES")].split(";"))

    def check_windows(self, processor: str, platform_module: Path | None = None) -> None:
        props = self.run_platform("Windows", processor, platform_module=platform_module)
        self.assertEqual(props[("platform", "identity")], f"Windows|{processor}|")
        for unit in ("view-core", "view-script", "canvas"):
            self.assertEqual(props[(f"vellum-mirror-{unit}", "INSTALL_RPATH")], "")
            self.assertEqual(props[(f"vellum-mirror-{unit}", "OSX_ARCHITECTURES")], "")
        self.assertEqual(v8_provider_path(props), "v8.dll")
        sources = props[("pulp-view-core", "SOURCES")]
        self.assertIn("gpu_plugin_editor_host_win.cpp", sources)
        self.assertNotIn("gpu_plugin_editor_host_x11.cpp", sources)
        self.assertIn("Vellum::SkiaDawnProvider",
                      props[("vellum-mirror-canvas", "INTERFACE_LINK_LIBRARIES")])

    def test_windows_generates_win32_host_and_dll_provider(self) -> None:
        for processor in (*WINDOWS_PROCESSORS, WINDOWS_NATIVE_ARM64):
            with self.subTest(processor=processor):
                self.check_windows(processor)

    def test_a_fault_in_one_declared_windows_spelling_is_detected(self) -> None:
        module = (HERE / "VellumMirrorPlatform.cmake").read_text(encoding="utf-8")
        function = "function(vellum_mirror_platform_args out_var)\n"
        self.assertEqual(module.count(function), 1)
        for broken in WINDOWS_PROCESSORS:
            with tempfile.TemporaryDirectory() as tmp:
                planted = Path(tmp) / "VellumMirrorPlatform.cmake"
                planted.write_text(module.replace(
                    function, function + f'    if(CMAKE_SYSTEM_PROCESSOR STREQUAL "{broken}")\n'
                                         '        message(FATAL_ERROR "planted fault")\n    endif()\n'),
                    encoding="utf-8")
                for processor in (*WINDOWS_PROCESSORS, WINDOWS_NATIVE_ARM64):
                    with self.subTest(broken=broken, processor=processor):
                        if processor == broken:
                            with self.assertRaisesRegex(AssertionError, "planted fault"):
                                self.check_windows(processor, planted)
                        else:
                            self.check_windows(processor, planted)

    def test_ios_device_and_simulator_probe_their_declared_sdk(self) -> None:
        for sdk in IOS_SDKS:
            with self.subTest(sdk=sdk):
                props = self.run_platform("iOS", "arm64", v8=False, apple_sdk=sdk)
                self.assertEqual(props[("vellum-ios-auv3", "TYPE")], "STATIC_LIBRARY")
                self.assertIn("Vellum::MirrorView_core", props[("vellum-ios-auv3", "LINK_LIBRARIES")])
                self.assertIn("ios_au_editor_controller.mm", props[("vellum-ios-auv3", "SOURCES")])
                identity = props[("platform", "identity")].split("|", 2)
                self.assertEqual(identity[:2], ["iOS", "arm64"])
                self.assertTrue(Path(identity[2]).name.lower().startswith(sdk))
                self.assertIn("ios_accessibility_bridge.mm",
                              props[("pulp-view-core", "SOURCES")])
                self.assertNotIn("gpu_plugin_editor_host_mac.mm",
                                 props[("pulp-view-core", "SOURCES")])

    def test_ios_units_are_archives_that_link_the_provider(self) -> None:
        for sdk, target in (("iphoneos", "ios-device-arm64"), ("iphonesimulator", "ios-simulator-arm64")):
            with self.subTest(sdk=sdk):
                props = self.run_platform("iOS", "arm64", v8=False, apple_sdk=sdk)
                self.assertEqual(props[("vellum-skia-dawn-provider", "TYPE")], "STATIC_LIBRARY")
                # An archive records no system libraries, so the package must.
                interface = props[("vellum-skia-dawn-provider", "INTERFACE_LINK_LIBRARIES")]
                for framework in ("Metal", "UIKit", "QuartzCore", "CoreText"):
                    self.assertIn(f"-framework {framework}", interface)
                for unit in ("view-core", "view-script", "canvas"):
                    self.assertEqual(props[(f"vellum-mirror-{unit}", "TYPE")], "STATIC_LIBRARY")
                    self.assertIn("Vellum::SkiaDawnProvider",
                                  props[(f"vellum-mirror-{unit}", "INTERFACE_LINK_LIBRARIES")])
                    self.assertEqual(props[(f"vellum-mirror-{unit}", "INSTALL_RPATH")], "")
                images = self.runtime_images_as_installed(props, target)
                self.assertRegex(images["provider"], r"\Alib/libvellum-skia-dawn-provider-[0-9a-f]+\.a\Z")
                for unit in ("canvas", "foundation", "state-core"):
                    self.assertRegex(images[unit], rf"\Amirror/lib/libvellum-mirror-{unit}-[0-9a-f]+\.a\Z")
                rules = props[("cmake_install.cmake", "")]
                self.assertNotIn("SHARED_LIBRARY", rules)

    def test_the_ios_auv3_library_installs_outside_the_mirror(self) -> None:
        # install_core.py refuses audio framework use anywhere under mirror/.
        text = (REPO / "integrations/vellum-auv3-ios/CMakeLists.txt").read_text(encoding="utf-8")
        self.assertNotIn("VELLUM_MIRROR_INSTALL_DIR", text)
        self.assertIn("EXPORT VellumIOSAUv3Targets", text)
        header = (REPO / "integrations/vellum-auv3-ios/ios_au_editor_controller.h").read_text(encoding="utf-8")
        self.assertNotRegex(header, r"#\s*(?:include|import)\s*<vellum/")
        config = (REPO / "cmake/VellumConfig.cmake.in").read_text(encoding="utf-8")
        self.assertLess(config.index("VellumMirrorTargets.cmake"), config.index("VellumIOSAUv3Targets.cmake"))

    def test_ios_refuses_the_shared_v8(self) -> None:
        with self.assertRaisesRegex(AssertionError, r"installs only\s+archives"):
            self.run_platform("iOS", "arm64", v8=True, apple_sdk="iphoneos")

    def test_darwin_keeps_loader_path_arm64_and_dylib_provider(self) -> None:
        if os.uname().sysname != "Darwin":
            self.skipTest("the Darwin control needs a macOS host")
        props = self.run_platform("Darwin", "arm64")
        # The units' objects live in the provider: a unit's package target is
        # an interface on it, and its installed file is a forwarding image.
        for unit in ("view-core", "view-script", "canvas"):
            self.assertEqual(props[(f"vellum-mirror-{unit}", "TYPE")], "INTERFACE_LIBRARY")
            self.assertIn("Vellum::SkiaDawnProvider",
                          props[(f"vellum-mirror-{unit}", "INTERFACE_LINK_LIBRARIES")])
            self.assertEqual(props[(f"vellum-mirror-{unit}-image", "TYPE")], "SHARED_LIBRARY")
        self.assertIn("pulp-view-core", props[("vellum-skia-dawn-provider", "LINK_LIBRARIES")])
        self.assertIn("@loader_path", props[("vellum-mirror-view-core-image", "INSTALL_RPATH")])
        self.assertEqual(props[("vellum-mirror-view-core-image", "OSX_ARCHITECTURES")], "arm64")
        self.assertEqual(v8_provider_path(props), "@rpath/libv8.dylib")
        self.assertIn("exported_symbols_list",
                      props[("vellum-mirror-canvas-image", "LINK_OPTIONS")])
        self.assertIn("reexport_library",
                      props[("vellum-mirror-canvas-image", "LINK_OPTIONS")])

    def test_android_generates_hostless_runtime_and_so_provider(self) -> None:
        for processor in ANDROID_PROCESSORS:
            with self.subTest(processor=processor):
                props = self.run_platform("Android", processor)
                self.assertEqual(props[("platform", "identity")], f"Android|{processor}|")
                for unit in ("view-core", "view-script", "canvas"):
                    self.assertEqual(props[(f"vellum-mirror-{unit}", "INSTALL_RPATH")], "")
                    self.assertEqual(props[(f"vellum-mirror-{unit}", "OSX_ARCHITECTURES")], "")
                self.assertEqual(v8_provider_path(props), "libv8.so")
                sources = props[("pulp-view-core", "SOURCES")]
                self.assertIn("src/plugin_view_host.cpp", sources)
                self.assertIn("plugin_view_host_android.cpp", sources)
                self.assertIn("/window_host_android.cpp", sources)
                self.assertNotIn("gpu_plugin_editor_host_x11.cpp", sources)
                self.assertNotIn("gpu_plugin_editor_host_win.cpp", sources)
                self.assertIn("Vellum::SkiaDawnProvider",
                              props[("vellum-mirror-canvas", "INTERFACE_LINK_LIBRARIES")])
                foundation = props[("vellum-mirror-foundation", "LINK_LIBRARIES")].split(";")
                self.assertIn("android", foundation)
                self.assertIn("log", foundation)
                self.assertIn("gpu-runtime-device-api", props[("pulp-render", "LINK_LIBRARIES")].split(";"))

    def runtime_images_as_installed(self, props, target: str) -> dict[str, str]:
        """The manifest the module generated, read by the installer that ships with it."""
        import runpy
        install_core = runpy.run_path(str(REPO / "scripts/install_core.py"))
        return install_core["runtime_images"](
            props[("runtime-images.json", "")].encode("utf-8"), target)

    def test_windows_dlls_install_to_bin_where_the_manifest_names_them(self) -> None:
        props = self.run_platform("Windows", "AMD64")
        images = self.runtime_images_as_installed(props, "windows-x64")
        self.assertRegex(images["provider"], r"\Abin/vellum-skia-dawn-provider-[0-9a-f]+\.dll\Z")
        for unit in ("canvas", "foundation", "state-core"):
            self.assertRegex(images[unit], rf"\Amirror/bin/vellum-mirror-{unit}-[0-9a-f]+\.dll\Z")
        rules = props[("cmake_install.cmake", "")]
        self.assertRegex(rules, r'DESTINATION "\$\{CMAKE_INSTALL_PREFIX\}/mirror/bin" TYPE SHARED_LIBRARY')

    def test_linux_shared_objects_install_to_lib_where_the_manifest_names_them(self) -> None:
        props = self.run_platform("Linux", "x86_64")
        images = self.runtime_images_as_installed(props, "linux-x64")
        self.assertRegex(images["provider"], r"\Alib/libvellum-skia-dawn-provider-[0-9a-f]+\.so\Z")
        for unit in ("canvas", "foundation", "state-core"):
            self.assertRegex(images[unit], rf"\Amirror/lib/libvellum-mirror-{unit}-[0-9a-f]+\.so\Z")
        self.assertNotIn("/mirror/bin", props[("cmake_install.cmake", "")])

    def test_darwin_runtime_images_stay_in_lib(self) -> None:
        if os.uname().sysname != "Darwin":
            self.skipTest("the Darwin control needs a macOS host")
        props = self.run_platform("Darwin", "arm64")
        images = self.runtime_images_as_installed(props, "darwin-arm64")
        self.assertRegex(images["provider"], r"\Alib/libvellum-skia-dawn-provider-[0-9a-f]+\.dylib\Z")
        for unit in ("canvas", "foundation", "state-core"):
            self.assertRegex(images[unit], rf"\Amirror/lib/libvellum-mirror-{unit}-[0-9a-f]+\.dylib\Z")
        self.assertNotIn("/mirror/bin", props[("cmake_install.cmake", "")])

    def test_an_undeclared_system_is_refused_by_the_module(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(AssertionError) as raised:
                probe(Path(tmp), "FreeBSD", "amd64", False)
        self.assertIn("requires a verified platform closure", " ".join(str(raised.exception).split()))

    def test_darwin_mirror_images_use_the_requested_intel_architecture(self) -> None:
        if os.uname().sysname != "Darwin":
            self.skipTest("the probe needs macOS")
        props = self.run_platform("Darwin", "x86_64", v8=False)
        for unit in ("view-core", "view-script", "canvas"):
            self.assertEqual(props[(f"vellum-mirror-{unit}-image", "OSX_ARCHITECTURES")], "x86_64")


FRAMEWORK_TESTS = HERE.parent / "framework-tests"
PROBE_SYSTEMS = ("Windows", "Linux", "Darwin")
# The configuration switches the framework-tests file branches on. Every
# combination is configured: tracing (VELLUM_ENABLE_TRACING and its targets),
# V8, the GPU targets, the design importer target and Draco.
PROBE_SWITCHES = ("tracing", "v8", "gpu", "design", "draco")
PROBE_CONFIGURATIONS = list(itertools.product((False, True), repeat=len(PROBE_SWITCHES)))
PROBE_COMMANDS = ("add_executable add_test set_target_properties "
                  "target_link_libraries target_include_directories target_compile_definitions "
                  "target_compile_options target_sources find_package find_program")
PROBE_TOP = """cmake_minimum_required(VERSION 3.24)
set(CMAKE_SYSTEM_NAME @SYSTEM@)
project(framework_tests_probe NONE)
# The file under test only declares targets, so its target commands do nothing
# here. Everything else, including set_property(), foreach(), if() and the
# registration check at its end, is CMake's own.
foreach(_command @COMMANDS@)
    cmake_language(EVAL CODE "function(${_command})\\nendfunction()")
endforeach()
# CMake writes down each test it gives a skip code, in the order it does so.
function(set_tests_properties)
    list(FIND ARGV PROPERTIES _at)
    list(SUBLIST ARGV 0 ${_at} _names)
    math(EXPR _at "${_at} + 1")
    list(SUBLIST ARGV ${_at} -1 _properties)
    while(_properties)
        list(POP_FRONT _properties _property _value)
        if(_property STREQUAL "SKIP_RETURN_CODE")
            foreach(_name IN LISTS _names)
                file(APPEND "${CMAKE_BINARY_DIR}/skip-codes" "${_name} ${_value}\n")
            endforeach()
        endif()
    endwhile()
endfunction()
set(CMAKE_NM nm)
foreach(_target Vellum::MirrorFoundation Vellum::MirrorView_core Vellum::MirrorView_script
        Vellum::MirrorCanvas Vellum::MirrorRender_2d Vellum::MirrorGpu_device_api Vellum::Value
        Vellum::DawnHeaders Vellum::Gpu vellum-skia-dawn-provider)
    add_library(${_target} INTERFACE IMPORTED)
endforeach()
if(PROBE_TRACING)
    add_library(vellum-tracing INTERFACE)
    add_library(vellum-scene-capture-harness INTERFACE)
endif()
if(PROBE_GPU)
    add_library(vellum-dawn-headers INTERFACE)
    add_library(vellum-gpu INTERFACE)
endif()
if(PROBE_DESIGN)
    add_library(pulp-design-import INTERFACE)
endif()
add_subdirectory(tests)
"""
UNREGISTERED = re.compile(r"no vellum_add_framework_test\(\) registers\s+(.*?)(?:\n\s*\n|\Z)", re.S)


def configure_framework_tests(text: str, present: list[str], system: str, configuration: tuple[bool, ...],
                              skip_codes: dict[str, str] | None = None) -> list[str]:
    """Configure `text` as tools/framework-tests/CMakeLists.txt would be on one platform and configuration.

    Returns the test sources CMake itself reports as unregistered, [] when its
    registration check passes. Any other configure failure is an error here.
    `skip_codes` receives the SKIP_RETURN_CODE CMake gave each test.
    """
    tracing, v8, gpu, design, draco = (int(flag) for flag in configuration)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tests").mkdir()
        (root / "CMakeLists.txt").write_text(
            PROBE_TOP.replace("@SYSTEM@", system).replace("@COMMANDS@", PROBE_COMMANDS), encoding="utf-8")
        (root / "tests/CMakeLists.txt").write_text(text, encoding="utf-8")
        for name in present:
            (root / "tests" / name).write_text("", encoding="utf-8")
        result = subprocess.run(
            ["cmake", "-S", str(root), "-B", str(root / "build"),
             f"-DPROBE_TRACING={tracing}", f"-DVELLUM_ENABLE_TRACING={tracing}",
             f"-DVELLUM_ENABLE_V8={v8}", f"-DPROBE_GPU={gpu}", f"-DPROBE_DESIGN={design}",
             f"-DVELLUM_ENABLE_DRACO={draco}"],
            capture_output=True, text=True)
        if skip_codes is not None and (root / "build/skip-codes").exists():
            skip_codes.update(line.split() for line in
                              (root / "build/skip-codes").read_text(encoding="utf-8").splitlines())
    if result.returncode == 0:
        return []
    found = UNREGISTERED.search(result.stderr)
    if not found:
        raise AssertionError(f"{system} {configuration}: configure failed for another reason\n{result.stderr}")
    return re.split(r"[\s;]+", found.group(1).strip())


@unittest.skipUnless(shutil.which("cmake"), "no cmake")
class FrameworkTestsRegisterOnEveryPlatformTest(unittest.TestCase):
    """CMake's own registration check passes on every platform and configuration.

    tools/framework-tests/CMakeLists.txt ends by refusing a configure when a
    *_test.cpp / *_test.mm is named by no vellum_add_framework_test() or
    VELLUM_FRAMEWORK_TEST_SOURCES write that the configure ran. A source
    registered only on some platforms or configurations must be recorded on the
    rest. This test configures the real file under each system and each
    combination of the switches it branches on, so the answer is CMake's.
    """

    def setUp(self) -> None:
        self.text = (FRAMEWORK_TESTS / "CMakeLists.txt").read_text(encoding="utf-8")
        self.present = sorted(path.name for pattern in ("*_test.cpp", "*_test.mm")
                              for path in FRAMEWORK_TESTS.glob(pattern))

    def unregistered(self, text: str, system: str, **switches: bool) -> list[str]:
        configuration = tuple(switches.get(name, False) for name in PROBE_SWITCHES)
        return configure_framework_tests(text, self.present, system, configuration)

    def mutate(self, old: str, new: str) -> str:
        self.assertEqual(self.text.count(old), 1, f"the control's anchor changed: {old!r}")
        return self.text.replace(old, new)

    def test_every_test_source_is_registered_on_every_platform_and_configuration(self) -> None:
        jobs = [(system, configuration) for system in PROBE_SYSTEMS for configuration in PROBE_CONFIGURATIONS]
        with concurrent.futures.ThreadPoolExecutor() as pool:
            results = list(pool.map(
                lambda job: configure_framework_tests(self.text, self.present, *job), jobs))
        for (system, configuration), missing in zip(jobs, results):
            with self.subTest(system=system, **dict(zip(PROBE_SWITCHES, configuration))):
                self.assertEqual(missing, [])

    def test_the_containment_seam_source_is_recorded_on_windows(self) -> None:
        text = self.mutate("    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES\n"
                           "        design_asset_containment_seam_test.cpp)\n", "")
        self.assertEqual(self.unregistered(text, "Windows", design=True),
                         ["design_asset_containment_seam_test.cpp"])
        self.assertEqual(self.unregistered(self.text, "Windows", design=True), [])

    def test_controls_a_tracing_disabled_fallback_is_checked_apart_from_the_enabled_branch(self) -> None:
        text = self.mutate('    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES\n'
                           '        "native_trace_test.cpp")\n', "")
        self.assertEqual(self.unregistered(text, "Linux", tracing=True), [])
        self.assertEqual(self.unregistered(text, "Linux", tracing=False), ["native_trace_test.cpp"])

    def test_controls_an_executable_alone_is_not_a_registration(self) -> None:
        text = self.mutate("set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES\n"
                           "    web_view_header_consumer_test.cpp)\n", "")
        self.assertIn("add_executable(vellum-framework-web-view-header-consumer-test", text)
        for system in PROBE_SYSTEMS:
            self.assertEqual(self.unregistered(text, system), ["web_view_header_consumer_test.cpp"], system)

    def test_controls_each_foreach_item_registers_its_own_source(self) -> None:
        text = self.mutate("foreach(_vellum_threejs_name IN ITEMS scene render)",
                           "foreach(_vellum_threejs_name IN ITEMS scene)")
        self.assertEqual(self.unregistered(text, "Linux", v8=True, gpu=True), ["threejs_render_test.cpp"])
        self.assertEqual(self.unregistered(text, "Linux", v8=True, gpu=False), [])

    def test_controls_a_bracket_comment_registers_nothing(self) -> None:
        seam = ("    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES\n"
                "        design_asset_containment_seam_test.cpp)\n")
        for opener, closer in (("#[[", "]]"), ("#[==[", "]==]")):
            text = self.mutate(seam, f"    {opener}\n{seam}    {closer}\n")
            self.assertEqual(self.unregistered(text, "Windows"), ["design_asset_containment_seam_test.cpp"], opener)
        line_comment = self.mutate(seam, "    # set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES\n"
                                         "    #     design_asset_containment_seam_test.cpp)\n")
        self.assertEqual(self.unregistered(line_comment, "Windows"), ["design_asset_containment_seam_test.cpp"])

    def test_controls_a_fallback_removed_from_the_other_platforms_is_caught(self) -> None:
        # The list names every Windows-only test, so read it instead of fixing its text here.
        fallback = re.search(r"else\(\)\n    set_property\(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES\n"
                             r"        (windows_accessibility_test\.cpp[^()]*)\)\nendif\(\)\n", self.text)
        self.assertIsNotNone(fallback, "the control's anchor changed")
        text = self.mutate(fallback.group(0), "endif()\n")
        self.assertEqual(self.unregistered(text, "Windows"), [])
        for system in ("Linux", "Darwin"):
            self.assertCountEqual(self.unregistered(text, system), fallback.group(1).split(), system)


def evaluate_guard(condition: str, system: str) -> bool:
    """A CMake `if()` made only of AND terms: STREQUAL on CMAKE_SYSTEM_NAME, NOT, and TARGET (taken as present).

    Anything else (an OR, parentheses, another variable) is refused, so a guard
    that also enables another platform cannot slip past the check.
    """
    result = True
    for term in condition.split(" AND "):
        words = term.split()
        negate = words[:1] == ["NOT"]
        if negate:
            words = words[1:]
        if len(words) == 3 and words[:2] == ["CMAKE_SYSTEM_NAME", "STREQUAL"] and words[2].startswith('"'):
            value = system == words[2].strip('"')
        elif len(words) == 2 and words[0] == "TARGET":
            value = True
        else:
            raise AssertionError(f"guard term {term!r} is not a plain platform or TARGET test: {condition!r}")
        result = result and (value != negate)
    return result


def display_missing_cases(source: str) -> list[str]:
    """Cases that open an X display without skipping when none opens."""
    bad = []
    for match in re.finditer(r"FRAMEWORK_TEST\((\w+)\) \{(.*?)\n\}\n", source, re.S):
        body = match.group(2)
        if "XOpenDisplay" in body and not re.search(
                r"if \(!display\) \{\s*framework_test::skip_case\(", body):
            bad.append(match.group(1))
    return bad


def tests_without_skip_code(cmake: str, names: list[str]) -> list[str]:
    """Tests on Linux whose exit 77 ctest would report as a failure, not as a skip, by CMake's own account."""
    present = [path.name for pattern in ("*_test.cpp", "*_test.mm") for path in FRAMEWORK_TESTS.glob(pattern)]
    codes: dict[str, str] = {}
    configure_framework_tests(cmake, present, "Linux", tuple(name == "gpu" for name in PROBE_SWITCHES), codes)
    return [name for name in names if codes.get(f"vellum.framework.{name}") != "77"]


class GpuRuntimeTestsBuildWhereTheTypesAreOneTest(unittest.TestCase):
    """Tests that use a gpu_runtime type need PULP_GPU_RUNTIME, which only macOS has."""

    def test_every_test_naming_a_gpu_runtime_type_is_registered_on_apple_only(self) -> None:
        tests = HERE.parent / "framework-tests"
        text = (tests / "CMakeLists.txt").read_text(encoding="utf-8")
        # wgsl_validate_test.cpp is a build tool that links the device layer itself.
        names = [path.name for path in sorted(tests.glob("*_test.cpp"))
                 if "gpu_runtime::" in path.read_text(encoding="utf-8") and path.name != "wgsl_validate_test.cpp"]
        self.assertGreaterEqual(len(names), 8)
        unguarded = []
        for name in names:
            at = text.index(f"SOURCES {name}")
            guard = text.rindex("\nif(", 0, at)
            open_guard = text[guard:at]
            condition = re.match(r"\nif\((.*)\)\n", open_guard)
            if (not condition or "\nendif()" in open_guard
                    or not evaluate_guard(condition.group(1), "Darwin")
                    or any(evaluate_guard(condition.group(1), system)
                           for system in ("Linux", "Windows", "iOS", "Android"))):
                unguarded.append(name)
        self.assertEqual(unguarded, [])

    @unittest.skipUnless(shutil.which("cmake"), "no cmake")
    def test_the_x11_host_test_skips_when_no_display_opens(self) -> None:
        tests = HERE.parent / "framework-tests"
        source = (tests / "linux_plugin_view_host_x11_test.cpp").read_text(encoding="utf-8")
        self.assertEqual(display_missing_cases(source), [])
        self.assertIn("FRAMEWORK_TEST(x11_stale_resize_echo_is_not_reported)", source)
        # ctest reports exit 77 as a skip only for a test that says so.
        cmake = (tests / "CMakeLists.txt").read_text(encoding="utf-8")
        names = [path.name.removesuffix("_test.cpp").replace("_", "-")
                 for path in sorted(tests.glob("linux_*_x11*_test.cpp"))
                 if re.search(r"x11_display\.hpp|XOpenDisplay", path.read_text(encoding="utf-8"))]
        self.assertIn("linux-plugin-view-host-x11", names)
        self.assertEqual(tests_without_skip_code(cmake, names), [])
        self.assertEqual(tests_without_skip_code(cmake, [*names, "linux-new-x11"]), ["linux-new-x11"])

    @unittest.skipUnless(shutil.which("cmake"), "no cmake")
    def test_controls_a_skip_code_cmake_does_not_set_does_not_count(self) -> None:
        cmake = (FRAMEWORK_TESTS / "CMakeLists.txt").read_text(encoding="utf-8")
        name = "linux-plugin-view-host-x11"
        loop = ("        set_tests_properties(vellum.framework.${_linux_host_test} PROPERTIES\n"
                "            SKIP_RETURN_CODE 77 LABELS \"framework;linux-host\" TIMEOUT 90)\n")
        probe = "        set_tests_properties(vellum.framework.${name} PROPERTIES SKIP_RETURN_CODE 77)\n"
        for call, test in ((loop, name), (probe, f"{name}-pixels")):
            self.assertEqual(cmake.count(call), 1, f"the control's anchor changed: {call!r}")
            commented = "".join(f"# {line}\n" for line in call.splitlines())
            for control, text in {
                "removed": "", "commented": commented, "bracket comment": f"#[[\n{call}]]\n",
                "inactive branch": f"if(FALSE)\n{call}endif()\n", "other code": call.replace("77", "0"),
                "taken back": call + call.replace("77", "0"),
            }.items():
                with self.subTest(test=test, control=control):
                    self.assertEqual(tests_without_skip_code(cmake.replace(call, text), [test]), [test])

    def test_the_skip_check_refuses_a_case_that_fails_without_a_display(self) -> None:
        # Control: the form the hold named, CHECK on a null display, is flagged.
        old = ("FRAMEWORK_TEST(a) {\n    Display* display = XOpenDisplay(nullptr);\n"
               "    CHECK(display != nullptr);\n    if (!display) return;\n}\n")
        self.assertEqual(display_missing_cases(old), ["a"])

    def test_the_guard_check_refuses_a_guard_that_also_enables_linux(self) -> None:
        # Control: an OR branch, or a bare APPLE, is not a Darwin-only guard.
        with self.assertRaises(AssertionError):
            evaluate_guard('CMAKE_SYSTEM_NAME STREQUAL "Darwin" OR UNIX', "Linux")
        with self.assertRaises(AssertionError):
            evaluate_guard("APPLE AND TARGET vellum-gpu", "Linux")
        self.assertTrue(evaluate_guard('CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET a', "Darwin"))
        self.assertFalse(evaluate_guard('CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET a', "Linux"))
        self.assertTrue(evaluate_guard('NOT CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET a', "Linux"))
        self.assertFalse(evaluate_guard('NOT CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET a', "Darwin"))

    def test_no_gpu_runtime_guard_names_bare_apple(self) -> None:
        # APPLE is also true on iOS, where the macOS-only device layer is not built.
        text = (HERE.parent / "framework-tests" / "CMakeLists.txt").read_text(encoding="utf-8")
        guards = [line.strip() for line in text.splitlines()
                  if re.match(r"\s*if\(.*(vellum-dawn-headers|MirrorGpu_device_api)", line)]
        guards.append(text[text.rindex("\nif(", 0, text.index("SOURCES gpu_environment_variables_test.cpp")):].splitlines()[1])
        self.assertGreaterEqual(len(guards), 3)
        conditions = [re.match(r"if\((.*)\)$", g).group(1) for g in guards
                      if "Darwin" in g or "TARGET Vellum::MirrorGpu_device_api" in g]
        # The device-layer link is the exact inverse of the Darwin-only tests.
        link = [c for c in conditions if "MirrorGpu_device_api" in c]
        self.assertEqual(len(link), 1)
        for system in ("Darwin", "Linux", "Windows", "iOS"):
            self.assertEqual(evaluate_guard(link[0], system), system != "Darwin", system)
        self.assertEqual([g for g in guards if re.search(r"\bAPPLE\b", g)], [])

    def test_every_framework_test_that_registers_cases_has_a_main(self) -> None:
        missing = [path.name for path in sorted((HERE.parent / "framework-tests").glob("*_test.cpp"))
                   if "FRAMEWORK_TEST(" in path.read_text(encoding="utf-8")
                   and not re.search(r"\bint main\(", path.read_text(encoding="utf-8"))]
        self.assertEqual(missing, [])

    def test_only_the_wgsl_validate_tool_links_the_gpu_runtime_device_layer(self) -> None:
        text = (HERE.parent / "framework-tests" / "CMakeLists.txt").read_text(encoding="utf-8")
        linkers = re.findall(r"target_link_libraries\(([\w-]+)[^)]*VellumGpuRuntime::", text)
        # The Dawn surface test compiles the framework's own surface, so it links Dawn
        # itself, but neither the device layer nor a mirror library that carries another.
        surface = "vellum-framework-dawn-surface-errors-test"
        self.assertEqual(sorted(set(linkers)), [surface, "vellum-wgsl-validate"])
        libraries = " ".join(re.findall(rf"target_link_libraries\({surface}\s([^)]*)\)", text))
        self.assertEqual(re.findall(r"\bVellum\w*::\w+", libraries), ["VellumGpuRuntime::Dawn"])


if __name__ == "__main__":
    unittest.main()
