"""The Android provider links the real VellumSkiaDawn.cmake and exports no JNI load hook
or Java method of SDL.

The locked archives are replaced by stubs, one defining the hooks SDL defines.
A Linux host links with its own compiler, any other host with an Android NDK.
Without either, the filter the link is given is still checked.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
KEY = "android-arm64-v8a"
PROJECT = """cmake_minimum_required(VERSION 3.24)
project(AndroidProviderProbe LANGUAGES C CXX)
set(CMAKE_SYSTEM_NAME Android)
set(ANDROID ON)
set(ANDROID_ABI arm64-v8a)
include(GNUInstallDirs)
foreach(name IN ITEMS vulkan log android)
    add_library(${name} SHARED stub.c)
endforeach()
include(cmake/VellumSkiaDawn.cmake)
get_target_property(options vellum-skia-dawn-provider LINK_OPTIONS)
file(WRITE "${CMAKE_BINARY_DIR}/link-options.txt" "${options}")
"""
FILTER = '"LINKER:--version-script=${_vellum_provider_version_script}"'


def elf_tools() -> tuple[str, str] | None:
    """A C++ compiler that links ELF libraries, and an nm that reads them."""
    if os.uname().sysname == "Linux":
        cxx, nm = shutil.which("c++"), shutil.which("nm")
        return (cxx, nm) if cxx and nm else None
    roots = [Path(os.environ[name]) for name in ("ANDROID_NDK_ROOT", "ANDROID_NDK_HOME") if os.environ.get(name)]
    sdk = Path(os.environ.get("ANDROID_HOME") or Path.home() / "Library/Android/sdk")
    for root in roots + sorted((sdk / "ndk").glob("*"), reverse=True):
        for cxx in root.glob("toolchains/llvm/prebuilt/*/bin/aarch64-linux-android26-clang++"):
            return str(cxx), str(cxx.with_name("llvm-nm"))
    return None


def run(*command: object) -> str:
    result = subprocess.run([str(part) for part in command], capture_output=True, text=True)
    if result.returncode:
        raise AssertionError(f"{command} failed:\n{result.stdout}\n{result.stderr}")
    return result.stdout


def configure(tmp: Path, cxx: str, drop: str = "") -> str:
    """Configures the provider and returns its link options; `drop` is cut from the module."""
    shutil.copytree(REPO / "cmake", tmp / "cmake")
    shutil.copytree(REPO / "gpu-runtime/cmake", tmp / "gpu-runtime/cmake")
    if drop:
        module = tmp / "cmake/VellumSkiaDawn.cmake"
        text = module.read_text(encoding="utf-8")
        assert text.count(drop) == 1, drop
        module.write_text(text.replace(drop, ""), encoding="utf-8")
    (tmp / "cmake/skia_dawn_provider.cpp").write_text("int vellum_provider_probe;\n", encoding="utf-8")
    (tmp / "CMakeLists.txt").write_text(PROJECT, encoding="utf-8")
    (tmp / "stub.c").write_text("int vellum_stub;\n", encoding="utf-8")
    (tmp / "hooks.c").write_text("int JNI_OnLoad(void) { return 1; }\nvoid JNI_OnUnload(void) {}\n"
                                 "void Java_org_libsdl_app_SDLActivity_nativeQuit(void) {}\n"
                                 "void Java_com_vellum_probe(void) {}\n"
                                 "int skia_probe(void) { return 2; }\n", encoding="utf-8")
    cc = cxx.removesuffix("++") if cxx.endswith("clang++") else shutil.which("cc")
    assert cc, "no C compiler"
    lock = json.loads((REPO / "gpu-runtime/renderer-lock.json").read_text(encoding="utf-8"))
    row = lock["platforms"][KEY]
    skia = tmp / "skia"
    libraries = skia / row["archive_root"]
    for path in ("include/core/SkCanvas.h", "third_party/externals/dawn/include/dawn/native/DawnNative.h"):
        (skia / "build/include" / path).parent.mkdir(parents=True)
        (skia / "build/include" / path).touch()
    libraries.mkdir(parents=True)
    run(cc, "-fPIC", "-c", tmp / "hooks.c", "-o", tmp / "hooks.o")
    for name in row["archives"]:
        # An empty archive, but for the one that holds the hooks.
        archive = b"!<arch>\n"
        if name == "libskia.a":
            data = (tmp / "hooks.o").read_bytes()
            data += b"\n" * (len(data) % 2)
            archive += f"{'hooks.o/':<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(data):<10}`\n".encode() + data
        (libraries / name).write_bytes(archive)
        row["archives"][name] = hashlib.sha256(archive).hexdigest()
    (tmp / "gpu-runtime/renderer-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    # The Linux identity avoids CMake's own NDK setup; the project sets Android.
    run("cmake", "-S", tmp, "-B", tmp / "build", "-DCMAKE_SYSTEM_NAME=Linux", "-DCMAKE_SYSTEM_PROCESSOR=aarch64",
        f"-DCMAKE_C_COMPILER={cc}", f"-DCMAKE_CXX_COMPILER={cxx}", "-DCMAKE_BUILD_TYPE=Release",
        "-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY",
        f"-DVELLUM_SKIA_DIR={skia}", "-DVELLUM_REQUIRE_GPU=ON")
    return (tmp / "build/link-options.txt").read_text(encoding="utf-8")


def provider_exports(tmp: Path, nm: str) -> set[str]:
    run("cmake", "--build", tmp / "build", "--target", "vellum-skia-dawn-provider")
    names = run(nm, "-D", "--defined-only", tmp / "build/libvellum-skia-dawn-provider.so")
    return {line.split()[-1].split("@")[0] for line in names.splitlines() if line.strip()}


@unittest.skipIf(os.name == "nt", "the probe needs a Unix compiler")
class AndroidProviderExportsTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name).resolve()

    def exports(self, drop: str = "") -> set[str]:
        tools = elf_tools()
        if not tools:
            self.skipTest("neither a Linux host compiler nor an Android NDK is installed")
        configure(self.tmp, tools[0], drop)
        return provider_exports(self.tmp, tools[1])

    def test_the_provider_keeps_sdls_hooks_and_java_methods_to_itself(self) -> None:
        exports = self.exports()
        self.assertLessEqual({"skia_probe", "vellum_provider_probe", "Java_com_vellum_probe"}, exports)
        self.assertEqual({name for name in exports if name.startswith(("JNI_", "Java_org_libsdl"))}, set())

    def test_control_without_the_filter_the_hooks_are_exported(self) -> None:
        self.assertLessEqual({"skia_probe", "JNI_OnLoad", "JNI_OnUnload", "Java_org_libsdl_app_SDLActivity_nativeQuit"},
                             self.exports(FILTER))

    def test_the_link_is_given_a_filter_that_hides_the_hooks(self) -> None:
        # Needs no ELF linker, so it judges the module on every host.
        cxx = shutil.which("clang++") or shutil.which("c++")
        options = configure(self.tmp, cxx).split(";")
        scripts = [option.split("=", 1)[1] for option in options if option.startswith("LINKER:--version-script=")]
        self.assertEqual(len(scripts), 1, options)
        text = re.sub(r"/\*.*?\*/", "", Path(scripts[0]).read_text(encoding="utf-8"), flags=re.S)
        self.assertEqual("".join(text.split()), "{local:JNI_On*;Java_org_libsdl_app_*;};")


if __name__ == "__main__":
    unittest.main()
