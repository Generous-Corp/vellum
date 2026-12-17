"""cmake -P tests for tools/mirror/VellumMirrorPlatform.cmake."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parent / "VellumMirrorPlatform.cmake"

# The flags the Darwin configure has always passed, byte for byte.
DARWIN_PREFIX_FLAGS = ("-ffile-prefix-map=/src=vellum;-ffile-prefix-map=/bld=vellum-build")


def run_cmake(body: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "case.cmake"
        script.write_text('cmake_minimum_required(VERSION 3.24)\n'
                          f'include("{MODULE}")\n{body}\n', encoding="utf-8")
        return subprocess.run(["cmake", "-P", str(script)], capture_output=True, text=True)


class PlatformCmakeTests(unittest.TestCase):
    def test_darwin_packaging_passes_silently(self) -> None:
        result = run_cmake('set(APPLE TRUE)\nset(CMAKE_SYSTEM_NAME Darwin)\n'
                           'vellum_mirror_require_packaging()')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_linux_record_is_accepted_at_packaging(self) -> None:
        result = run_cmake('set(CMAKE_SYSTEM_NAME Linux)\nvellum_mirror_require_packaging()')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_windows_record_is_accepted_at_packaging(self) -> None:
        result = run_cmake('set(CMAKE_SYSTEM_NAME Windows)\nvellum_mirror_require_packaging()')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_undeclared_record_is_refused(self) -> None:
        result = run_cmake('set(CMAKE_SYSTEM_NAME FreeBSD)\nvellum_mirror_require_packaging()')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires a verified platform closure", " ".join(result.stderr.split()))

    def records_root(self, tmp: Path, keep: tuple[str, ...], *, schema: str = "") -> Path:
        """A copy of the platform records limited to `keep`, indexed only by them."""
        source = MODULE.parent.parent.parent / "provenance/framework/platforms"
        root = tmp / "platforms"
        index = {"schema": "vellum.framework-platform-index.v1", "platforms": {}}
        for key in keep:
            (root / key).mkdir(parents=True)
            text = (source / key / "record.json").read_text(encoding="utf-8")
            if schema:
                text = text.replace("vellum.framework-platform-closure.v1", schema)
            (root / key / "record.json").write_text(text, encoding="utf-8")
            index["platforms"][key] = f"provenance/framework/platforms/{key}/record.json"
        (root / "index.json").write_text(json.dumps(index), encoding="utf-8")
        return root

    def run_with_root(self, root: Path, system: str) -> subprocess.CompletedProcess:
        return run_cmake(f'set(VELLUM_MIRROR_PLATFORM_RECORD_ROOT "{root}")\n'
                         f'set(CMAKE_SYSTEM_NAME {system})\nvellum_mirror_require_packaging()')

    def test_packaging_allowlist_follows_the_records_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self.records_root(Path(tmp), ("windows-x64",))
            windows = self.run_with_root(root, "Windows")
            self.assertEqual(windows.returncode, 0, windows.stderr)
            linux = self.run_with_root(root, "Linux")
            self.assertNotEqual(linux.returncode, 0)
            self.assertIn("requires a verified platform closure", " ".join(linux.stderr.split()))
            both = self.records_root(Path(tmp) / "both", ("linux-x64", "windows-x64"))
            self.assertEqual(self.run_with_root(both, "Linux").returncode, 0)

    def test_a_record_the_index_does_not_list_or_that_is_not_a_closure_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self.records_root(Path(tmp), ("linux-x64",))
            unlisted = root / "windows-x64"
            unlisted.mkdir()
            shutil.copy(MODULE.parent.parent.parent / "provenance/framework/platforms/windows-x64/record.json",
                        unlisted / "record.json")
            self.assertNotEqual(self.run_with_root(root, "Windows").returncode, 0)
            wrong = self.records_root(Path(tmp) / "wrong", ("linux-x64",),
                                      schema="vellum.something-else.v1")
            self.assertNotEqual(self.run_with_root(wrong, "Linux").returncode, 0)

    def test_ios_packaging_requires_the_configured_sdks_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for key, sdk, other_sdk in (
                ("ios-device-arm64", "iphoneos", "iphonesimulator"),
                ("ios-simulator-arm64", "iphonesimulator", "iphoneos"),
            ):
                with self.subTest(key=key):
                    record = root / key / "record.json"
                    record.parent.mkdir()
                    record.write_text(json.dumps({
                        "schema": "vellum.framework-platform-closure.v1",
                        "platform": key,
                        "configure": {"identity": {"system": "iOS", "processor": "arm64"}},
                    }), encoding="utf-8")
                    (root / "index.json").write_text(json.dumps({
                        "schema": "vellum.framework-platform-index.v1",
                        "platforms": {key: f"provenance/framework/platforms/{key}/record.json"},
                    }), encoding="utf-8")
                    configure = (f'set(VELLUM_MIRROR_PLATFORM_RECORD_ROOT "{root}")\n'
                                 'set(CMAKE_SYSTEM_NAME iOS)\nset(CMAKE_OSX_ARCHITECTURES arm64)\n')
                    accepted = run_cmake(configure + f"set(CMAKE_OSX_SYSROOT {sdk})\n"
                                        "vellum_mirror_require_packaging()")
                    self.assertEqual(accepted.returncode, 0, accepted.stderr)
                    refused = run_cmake(configure + f"set(CMAKE_OSX_SYSROOT {other_sdk})\n"
                                       "vellum_mirror_require_packaging()")
                    self.assertNotEqual(refused.returncode, 0)
                    self.assertIn("requires a verified platform closure", " ".join(refused.stderr.split()))

    def test_ios_planner_arguments_use_the_configured_target_architecture(self) -> None:
        result = run_cmake('set(CMAKE_SYSTEM_NAME iOS)\nset(CMAKE_SYSTEM_PROCESSOR "")\n'
                           'set(CMAKE_OSX_ARCHITECTURES arm64)\nset(CMAKE_OSX_SYSROOT iphonesimulator)\n'
                           'vellum_mirror_platform_args(args)\nmessage(STATUS "ARGS=${args}")')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ARGS=--system;iOS;--processor;arm64;--apple-sdk=iphonesimulator", result.stdout)

    def test_planner_arguments_keep_an_empty_apple_sdk_as_one_argument(self) -> None:
        # A non-Apple configure has no SDK; a bare "--apple-sdk" followed by an
        # empty value is dropped by CMake and argparse then rejects the flag.
        result = run_cmake('set(CMAKE_SYSTEM_NAME Windows)\nset(CMAKE_SYSTEM_PROCESSOR AMD64)\n'
                           'set(CMAKE_OSX_SYSROOT "")\n'
                           'vellum_mirror_platform_args(args)\nmessage(STATUS "ARGS=${args}")')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ARGS=--system;Windows;--processor;AMD64;--apple-sdk=", result.stdout)

    def test_declared_platforms_name_system_and_processor(self) -> None:
        result = run_cmake('vellum_mirror_declared_platforms(_p)\nmessage(STATUS "P=${_p}")')
        self.assertEqual(result.returncode, 0, result.stderr)
        output = result.stdout + result.stderr
        for platform in ("Darwin|arm64", "Linux|x86_64", "Windows|AMD64"):
            self.assertIn(platform, output)

    def prefix_flags(self, c_id: str, cxx_id: str, variant: str = "") -> str:
        result = run_cmake(
            f'set(CMAKE_C_COMPILER_ID {c_id})\nset(CMAKE_CXX_COMPILER_ID {cxx_id})\n'
            f'set(CMAKE_C_COMPILER_FRONTEND_VARIANT "{variant}")\n'
            f'set(CMAKE_CXX_COMPILER_FRONTEND_VARIANT "{variant}")\n'
            'vellum_mirror_prefix_map_options(flags "/src=vellum" "/bld=vellum-build")\n'
            'message(STATUS "FLAGS=[${flags}]")')
        self.assertEqual(result.returncode, 0, result.stderr)
        line = [l for l in (result.stdout + result.stderr).splitlines() if "FLAGS=[" in l][0]
        return line.split("FLAGS=[", 1)[1].rstrip("]")

    def test_darwin_clang_flags_are_unchanged(self) -> None:
        self.assertEqual(self.prefix_flags("AppleClang", "AppleClang", "GNU"), DARWIN_PREFIX_FLAGS)

    def test_gnu_emits_the_flag(self) -> None:
        self.assertIn("-ffile-prefix-map=", self.prefix_flags("GNU", "GNU"))

    def test_msvc_does_not_emit_the_flag(self) -> None:
        self.assertEqual(self.prefix_flags("MSVC", "MSVC"), "")

    def test_clang_cl_does_not_emit_the_flag(self) -> None:
        self.assertEqual(self.prefix_flags("Clang", "Clang", "MSVC"), "")


class ConfigureDependsTest(unittest.TestCase):
    """Editing anything the plan is derived from must retrigger configure."""

    def test_every_local_module_mirror_package_imports_is_a_configure_dependency(self) -> None:
        import re
        directory = MODULE.parent
        source = (directory / "mirror_package.py").read_text(encoding="utf-8")
        imported = {name for name in re.findall(r"^import (\w+)", source, re.M)
                    if (directory / f"{name}.py").is_file()}
        self.assertIn("platform_closures", imported)
        cmake = (directory / "VellumMirror.cmake").read_text(encoding="utf-8")
        listed = set(re.findall(r'\$\{PROJECT_SOURCE_DIR\}/tools/mirror/(\w+)\.py"', cmake))
        for name in {"mirror_package"} | imported:
            self.assertIn(name, listed, f"{name}.py is not in CMAKE_CONFIGURE_DEPENDS")

    def test_platform_rule_and_records_are_configure_dependencies(self) -> None:
        cmake = (MODULE.parent / "VellumMirror.cmake").read_text(encoding="utf-8")
        self.assertIn("tools/mirror/VellumMirrorPlatform.cmake", cmake)
        self.assertIn("provenance/framework/platforms/*.json", cmake)
        self.assertRegex(
            cmake,
            r"file\(GLOB_RECURSE\s+_vellum_mirror_platform_records\s+"
            r"CONFIGURE_DEPENDS\s+",
            "the platform-record glob must retrigger configure when a record is added",
        )


def run_export_consumer(guard: str, host_system: str | None = None) -> subprocess.CompletedProcess:
    """Runs cmake/RunMirrorExportConsumer.cmake against a package stand-in.

    `guard` is the platform guard at the top of the stand-in VellumConfig.cmake,
    so a case can model a package that refuses, or fails to refuse, a system.
    """
    repo = MODULE.parents[2]
    with tempfile.TemporaryDirectory() as tmp:
        build = Path(tmp)
        (build / "cmake_install.cmake").write_text('''
file(MAKE_DIRECTORY "${CMAKE_INSTALL_PREFIX}/lib/cmake/Vellum"
    "${CMAKE_INSTALL_PREFIX}/mirror/lib/cmake/VellumMirror")
file(WRITE "${CMAKE_INSTALL_PREFIX}/mirror/lib/cmake/VellumMirror/VellumMirrorTargets.cmake" "")
file(WRITE "${CMAKE_INSTALL_PREFIX}/lib/image.stub" "")
file(WRITE "${CMAKE_INSTALL_PREFIX}/lib/cmake/Vellum/VellumConfig.cmake" [=[
''' + guard + '''
add_library(Vellum::Value INTERFACE IMPORTED)
add_library(Vellum::SkiaDawnProvider INTERFACE IMPORTED)
add_library(Vellum::MirrorView_core SHARED IMPORTED)
set_target_properties(Vellum::MirrorView_core PROPERTIES
    INTERFACE_LINK_LIBRARIES Vellum::Value
    IMPORTED_LOCATION_RELEASE "${CMAKE_CURRENT_LIST_DIR}/../../image.stub")
add_library(Vellum::MirrorCanvas INTERFACE IMPORTED)
set_target_properties(Vellum::MirrorCanvas PROPERTIES
    INTERFACE_LINK_LIBRARIES Vellum::SkiaDawnProvider)
]=])
''', encoding="utf-8")
        command = ["cmake", f"-DVELLUM_BUILD_DIR={build}", "-DVELLUM_INSTALL_LIBDIR=lib",
                   f"-DVELLUM_SOURCE_DIR={repo}"]
        if host_system is not None:
            command.append(f"-DVELLUM_MIRROR_CONSUMER_HOST_SYSTEM={host_system}")
        command += ["-P", str(repo / "cmake/RunMirrorExportConsumer.cmake")]
        return subprocess.run(command, capture_output=True, text=True)


REFUSE_EVERY_CROSS_CONSUMER = '''if(CMAKE_CROSSCOMPILING)
    message(FATAL_ERROR "unsupported target platform")
endif()'''
# A package built for Linux accepts a Linux consumer and refuses the rest.
REFUSE_ALL_BUT_LINUX = '''if(CMAKE_CROSSCOMPILING AND NOT CMAKE_SYSTEM_NAME STREQUAL "Linux")
    message(FATAL_ERROR "unsupported target platform")
endif()'''
REFUSE_NOTHING = ""


class ExportConsumerScriptTest(unittest.TestCase):
    def test_the_installed_package_receives_the_android_target_identity(self) -> None:
        result = run_export_consumer('''if(CMAKE_CROSSCOMPILING)
    if(CMAKE_SYSTEM_NAME STREQUAL "Android" AND CMAKE_SYSTEM_PROCESSOR STREQUAL "aarch64")
        message(STATUS "Android consumer reached the installed package")
    else()
        message(FATAL_ERROR "unsupported target platform")
    endif()
endif()''', host_system="Linux")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not refuse a Android consumer", result.stderr)
        self.assertIn("Android consumer reached the installed package", result.stderr)

    def test_script_reaches_the_freebsd_packaging_guard(self) -> None:
        # A package stand-in exercises the script without building a GPU SDK.
        # The real platform module must produce the final FreeBSD refusal.
        result = run_export_consumer(REFUSE_EVERY_CROSS_CONSUMER)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("FreeBSD packaging control: ok", result.stdout)

    def test_linux_built_package_accepts_linux_and_refuses_the_others(self) -> None:
        # Simulates the Linux lane from any host: the Linux platform is the one
        # the package was built for, so it is not asked to refuse itself.
        result = run_export_consumer(REFUSE_ALL_BUT_LINUX, host_system="Linux")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("FreeBSD packaging control: ok", result.stdout)

    def test_the_host_system_is_not_asked_to_refuse_itself(self) -> None:
        # Control: with the Darwin-only skip, a Linux-built package that
        # accepts Linux consumers is wrongly expected to refuse Linux.
        result = run_export_consumer(REFUSE_ALL_BUT_LINUX, host_system="Darwin")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not refuse a Linux consumer", result.stdout + result.stderr)

    def test_a_package_that_refuses_nothing_fails_on_a_linux_host(self) -> None:
        result = run_export_consumer(REFUSE_NOTHING, host_system="Linux")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("package did not refuse a", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
