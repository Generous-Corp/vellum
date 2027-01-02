#!/usr/bin/env python3
"""Unit tests for verify_gpu_runtime_artifact.py on synthetic archives.

Each case writes an archive the way build_gpu_runtime_artifact.py does (the
same payload rows and normalized tar writer), then breaks one property and
proves the verifier refuses it.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_gpu_runtime_artifact as builder  # noqa: E402
from build_sdk_artifact import payload_files, sha256, write_archive  # noqa: E402

import hashlib  # noqa: E402


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
import verify_gpu_runtime_artifact as verifier  # noqa: E402

VERSION = builder.vellum_version(ROOT)
EXPORTS = ROOT / "scripts/fixtures/gpu-runtime-package"
NAME = builder.archive_name(VERSION, "darwin-arm64")
PIN = verifier.pinned_cmake.read_lock(ROOT)["version"]
VERSION_MEMBER = f"{verifier.PACKAGE_DIR}/VellumGpuRuntimeConfigVersion.cmake"
# The version file two CMake releases write for one package: the pinned
# release's, and a later release's, which rewords a comment and a message.
PINNED_VERSION_FILE = (EXPORTS / "VellumGpuRuntimeConfigVersion.cmake").read_bytes()
OTHER_CMAKE_VERSION_FILE = (EXPORTS / "VellumGpuRuntimeConfigVersion.other-cmake.cmake").read_bytes()


def fat_library(*slices: tuple[int, bytes]) -> bytes:
    """A Mach-O fat file with the given (CPU type, content) slices."""
    header = b"\xca\xfe\xba\xbe" + len(slices).to_bytes(4, "big")
    offset, body = 8 + 20 * len(slices), b""
    for cpu, content in slices:
        for value in (cpu, 0, offset + len(body), len(content), 0):
            header += value.to_bytes(4, "big")
        body += content
    return header + body


ARM64, X86_64, AR = 0x0100000C, 0x01000007, b"!<arch>\n"


LINUX_TARGETS = (("linux-x64", "x86_64", 62), ("linux-arm64", "aarch64", 183))
LINUX_VERSION = "0.2.18"


def elf_archive(*machines: int) -> bytes:
    def member(name: bytes, data: bytes) -> bytes:
        header = name.ljust(16) + b"0".ljust(12) + b"0".ljust(6) * 2
        header += b"100644".ljust(8) + str(len(data)).encode().ljust(10) + b"`\n"
        return header + data + b"\n" * (len(data) % 2)

    data = AR + member(b"/", b"symbols") + member(b"//", b"long_name.o/\n")
    for machine in machines:
        elf = bytearray(128)
        struct.pack_into("<7s9xHHI", elf, 0, b"\x7fELF\x02\x01\x01", 1, machine, 1)
        struct.pack_into("<H", elf, 0x34, 64)
        struct.pack_into("<Q", elf, 0x28, 64)
        struct.pack_into("<HHH", elf, 0x3A, 64, 1, 0)
        data += member(b"/0", elf)
    return data


def coff_object(machine: int, runtime: bytes = b"LIBCMT") -> bytes:
    directives = b" /DEFAULTLIB:" + runtime
    header = bytearray(60)
    struct.pack_into("<HH", header, 0, machine, 1)
    struct.pack_into("<8s8xII", header, 20, b".drectve", len(directives), 60)
    return bytes(header) + directives


def coff_library(*objects: bytes) -> bytes:
    data = AR
    for obj in objects:
        data += b"file.obj/".ljust(48) + str(len(obj)).encode().ljust(10) + b"`\n"
        data += obj + b"\n" * (len(obj) % 2)
    return data


class GpuRuntimeArtifactTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.payload = self.root / "payload"
        include = ROOT / "gpu-runtime/include"
        for header in (include / "gpu_runtime").rglob("*.hpp"):
            target = self.payload / "include" / header.relative_to(include)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(header.read_bytes())
        for library in builder.LIBRARIES:
            path = self.payload / library
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"!<arch>\n")
        for package_file in builder.PACKAGE_FILES:
            path = self.payload / package_file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# package file\n", encoding="utf-8")
        for member, source in verifier.VERBATIM_MODULES.items():
            if member != verifier.LOCK_MEMBER:
                (self.payload / member).write_bytes((ROOT / source).read_bytes())
        # The export files CMake generated for a real build of the package.
        for name in ("VellumGpuRuntimeTargets.cmake", "VellumGpuRuntimeTargets-release.cmake"):
            (self.payload / builder.PACKAGE_DIR / name).write_bytes((EXPORTS / name).read_bytes())
        # The real libdawn_combined.a is not in the repository, so the shipped
        # lock names this stand-in's digest; checks against the source lock
        # are exercised on their own below.
        dawn = self.payload / builder.DAWN_LIBRARY
        dawn.write_bytes(b"!<arch>\nstand-in for libdawn_combined.a\n")
        lock = json.loads((ROOT / builder.LOCK).read_text(encoding="utf-8"))
        lock["platforms"]["macos-arm64"]["archives"]["libdawn_combined.a"] = sha256(dawn)
        self.lock_path = self.payload / builder.PACKAGE_DIR / "renderer-lock.json"
        self.lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
        docs = self.payload / builder.DOC_DIR
        docs.mkdir(parents=True)
        (docs / "LICENSE.md").write_bytes((ROOT / "LICENSE.md").read_bytes())
        (docs / "NOTICE.md").write_text(builder.dawn_notice(ROOT), encoding="utf-8")
        self.metadata = {
            "schema": verifier.METADATA_SCHEMA,
            "name": "vellum-gpu-runtime",
            "version": VERSION,
            "target": "darwin-arm64",
            "source_commit": "a" * 40,
            "source_tree_clean": True,
            "renderer_lock_sha256": sha256(self.lock_path),
            "renderer_milestone": json.loads((ROOT / builder.LOCK).read_text())["milestone"],
            "toolchain": {"cmake": PIN},
        }

    def archive(self, name: str = NAME, metadata_edit=None) -> Path:
        metadata = dict(self.metadata, files=payload_files(self.payload))
        if metadata_edit is not None:
            metadata_edit(metadata)
        (self.payload / verifier.METADATA_NAME).write_text(json.dumps(metadata), encoding="utf-8")
        output = self.root / name
        write_archive(self.payload, output)
        (self.payload / verifier.METADATA_NAME).unlink()
        return output

    def assert_refused(self, archive: Path, fragment: str) -> None:
        with self.assertRaises(verifier.VerificationError) as caught:
            verifier.verify(archive, None)
        self.assertIn(fragment, str(caught.exception))

    def test_a_well_formed_archive_verifies(self) -> None:
        result = verifier.verify(self.archive(), None)
        self.assertEqual(result["version"], VERSION)
        self.assertEqual(sorted(builder.expected_files(ROOT)),
                         sorted([*(row["path"] for row in payload_files(self.payload)),
                                 verifier.METADATA_NAME]))

    def test_an_intel_archive_verifies_with_the_lock_s_one_macos_dawn(self) -> None:
        name = builder.archive_name(VERSION, "darwin-x64")
        result = verifier.verify(self.archive(name, lambda m: m.update(target="darwin-x64")), None, None)
        self.assertEqual(result["target"], "darwin-x64")

    def test_universal_archive_identity_and_exact_slices(self) -> None:
        name = builder.archive_name(VERSION, "darwin-universal")

        def universal(content: bytes) -> Path:
            for library in builder.LIBRARIES:
                if library != builder.DAWN_LIBRARY:
                    (self.payload / library).write_bytes(content)
            return self.archive(name, lambda m: m.update(target="darwin-universal"))

        for slices in (((ARM64, AR), (X86_64, AR)), ((X86_64, AR), (ARM64, AR))):
            result = verifier.verify(universal(fat_library(*slices)), None, None)
            self.assertEqual(result["target"], "darwin-universal")
        whole = fat_library((ARM64, AR), (X86_64, AR))
        for content, message in (
                (AR, "as a static library"),
                (whole[:20], "does not hold exactly"),
                (whole[:-1], "in every slice"),
                (fat_library((ARM64, AR)), "does not hold exactly"),
                (fat_library((ARM64, AR), (ARM64, AR)), "does not hold exactly"),
                (fat_library((ARM64, AR), (7, AR)), "does not hold exactly"),
                (fat_library((ARM64, AR), (X86_64, b"not an archive")), "in every slice")):
            with self.subTest(content=content):
                self.assert_refused(universal(content), message)
        for found in ("arm64 x86_64", "x86_64 arm64", "arm64", "x86_64", "arm64 arm64"):
            with self.subTest(found=found), mock.patch.object(builder.subprocess, "run",
                    return_value=subprocess.CompletedProcess([], 0, found, "")):
                if set(found.split()) == {"arm64", "x86_64"}:
                    builder.require_architecture(Path("library.a"), "arm64;x86_64")
                else:
                    with self.assertRaises(builder.ArtifactError):
                        builder.require_architecture(Path("library.a"), "arm64;x86_64")

    def test_a_record_of_the_other_architecture_is_refused(self) -> None:
        self.assert_refused(self.archive(builder.archive_name(VERSION, "darwin-x64")),
                            "artifact record target differs from the name")

    def test_a_name_for_a_target_without_a_package_is_refused(self) -> None:
        for target in ("darwin-x86_64", "linux-riscv64", "darwin-arm64-x64"):
            with self.subTest(target=target):
                self.assert_refused(self.archive(builder.archive_name(VERSION, target)), "archive name is not")

    def test_builder_and_verifier_know_the_same_macs(self) -> None:
        self.assertEqual(builder.MACOS_ARCHITECTURES, {
            target: arch for target, arch in verifier.ARCHITECTURES.items() if target.startswith("darwin-")})
        self.assertEqual(builder.MACOS_LOCK_PLATFORM, verifier.LOCK_PLATFORM)
        for target, architecture in builder.MACOS_ARCHITECTURES.items():
            self.assertEqual(builder.macos_architecture(target, "gpu-runtime"), architecture)
            command = builder.configure_command(ROOT, Path("r.zip"), Path("b"), Path("p"), architecture=architecture)
            self.assertIn(f"-DCMAKE_OSX_ARCHITECTURES={architecture}", command)
        with self.assertRaisesRegex(builder.ArtifactError, "not linux-x64"):
            builder.macos_architecture("linux-x64", "gpu-runtime")

    def windows_payload(self, target: str, machine: int) -> None:
        for library in (*builder.LIBRARIES, builder.DAWN_LIBRARY):
            (self.payload / library).unlink(missing_ok=True)
        for library in (*builder.WINDOWS_LIBRARIES, builder.WINDOWS_DAWN):
            (self.payload / library).write_bytes(coff_library(coff_object(machine)))
        (self.payload / builder.WINDOWS_OBJECT).write_bytes(coff_object(machine))
        lock = json.loads((ROOT / builder.LOCK).read_text())
        lock["platforms"][target]["archives"]["dawn_combined.lib"] = sha256(self.payload / builder.WINDOWS_DAWN)
        self.lock_path.write_text(json.dumps(lock))
        self.metadata.update(target=target, version="0.2.18", renderer_lock_sha256=sha256(self.lock_path))
        (self.payload / verifier.NOTICE_MEMBER).write_text(builder.artifact_notice(ROOT, target))
        for name in ("VellumGpuRuntimeTargets.cmake", "VellumGpuRuntimeTargets-release.cmake"):
            text = (EXPORTS / name).read_text().replace("CXX;OBJCXX", "CXX")
            text = text.replace(";-framework Cocoa;-framework Metal;-framework QuartzCore", "")
            for original, replacement in zip(builder.LIBRARIES, builder.WINDOWS_LIBRARIES):
                text = text.replace(original, replacement)
            (self.payload / builder.PACKAGE_DIR / name).write_text(text)

    def test_windows_rejects_wrong_objects_runtime_dawn_and_imports(self) -> None:
        for target, machine, other in (("windows-x64", 0x8664, 0xaa64), ("windows-arm64", 0xaa64, 0x8664)):
            with self.subTest(target=target):
                self.windows_payload(target, machine)
                name = builder.archive_name("0.2.18", target)
                self.assertEqual(verifier.verify(self.archive(name), None)["target"], target)
                library = builder.WINDOWS_LIBRARIES[0]
                for member, data, error in (
                    (builder.WINDOWS_OBJECT, coff_object(other), "COFF object"),
                    (builder.WINDOWS_OBJECT, coff_object(machine)[:25], "section table"),
                    (library, coff_library(), "no COFF objects"),
                    (library, coff_library(coff_object(machine), coff_object(other)), "COFF object"),
                    (library, coff_library(coff_object(machine, b"MSVCRT")), "/MT"),
                    (builder.WINDOWS_DAWN, b"different", "renderer lock names"),
                    (verifier.GENERATED[2], (EXPORTS / "VellumGpuRuntimeTargets-release.cmake").read_bytes(),
                     "imports something other"),
                ):
                    path = self.payload / member
                    saved = path.read_bytes()
                    path.write_bytes(data)
                    self.assert_refused(self.archive(name), error)
                    path.write_bytes(saved)
                (self.payload / builder.WINDOWS_OBJECT).unlink()
                self.assert_refused(self.archive(name), "windows_std_exceptions.obj")

    def test_windows_builder_repeats_and_verifies_installed_files(self) -> None:
        renderer = self.root / "renderer.zip"
        renderer.touch()
        for target, arch, machine in (("windows-x64", "AMD64", 0x8664), ("windows-arm64", "ARM64", 0xaa64)):
            self.windows_payload(target, machine)
            args = argparse.Namespace(repo=ROOT, renderer_archive=renderer, source_commit=None, allow_dirty=False,
                                      target=target, output_dir=self.root / target, jobs=2)
            generated = {name: (self.payload / name).read_bytes() for name in verifier.GENERATED}
            config = []

            def run(command, *, env):
                if "-S" in command:
                    config[:] = command
                if "--install" in command:
                    prefix = next(arg.split("=", 1)[1] for arg in config if arg.startswith("-DCMAKE_INSTALL_PREFIX="))
                    shutil.copytree(self.payload, prefix)

            with mock.patch.object(builder, "LOCK", self.lock_path), \
                    mock.patch.object(builder, "source_identity", return_value=("a" * 40, True)), \
                    mock.patch.object(builder, "vellum_version", return_value="0.2.18"), \
                    mock.patch("platform.system", return_value="Windows"), mock.patch("platform.machine", return_value=arch), \
                    mock.patch.object(builder.pinned_cmake, "provide", return_value=(Path("/cmake"), PIN)) as pin, \
                    mock.patch.object(builder, "run", side_effect=run), \
                    mock.patch.object(builder, "toolchain_identity", return_value={"cmake": PIN}), \
                    mock.patch.object(builder, "generated_package_files", return_value=generated), \
                    mock.patch.object(builder, "build_root") as scratch:
                scratch.side_effect = lambda _: tempfile.TemporaryDirectory(dir=self.root)
                archive = Path(builder.build(args)["archive"])
                first = archive.read_bytes()
                self.assertEqual(verifier.verify(archive, None)["target"], target)
                self.assertEqual(first, Path(builder.build(args)["archive"]).read_bytes())
                self.assertEqual(pin.call_args.kwargs, {"platform": target})

    def test_windows_consumer_must_prove_software_dispatch(self) -> None:
        receipt = "gpu-runtime artifact consumer: ok (Dawn abc, compute up, D3D12 cpu, magnitude 5)"
        for target in ("windows-x64", "windows-arm64"):
            with mock.patch.object(verifier.sdk_native_binaries, "require_native_windows"), \
                    mock.patch.object(verifier.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, receipt, "")
                self.assertEqual(verifier.run_consumer(self.archive(), "0.2.18", target, ROOT, True), receipt)
                self.assertIn("-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded", run.call_args_list[0].args[0])
                self.assertTrue(run.call_args.args[0][0].endswith(".exe"))
                for key in ("GPU_RUNTIME_REQUIRE_ADAPTER", "GPU_RUNTIME_SOFTWARE_ADAPTER"):
                    self.assertEqual(run.call_args.kwargs["env"][key], "1")
                for bad in (receipt.replace("5", "0"), receipt.replace("cpu", "gpu"), "compute up"):
                    run.return_value = subprocess.CompletedProcess([], 0, bad, "")
                    with self.assertRaisesRegex(verifier.VerificationError, "software compute"):
                        verifier.run_consumer(self.archive(), "0.2.18", target, ROOT, True)

    def test_windows_targets_and_native_toolchain(self) -> None:
        for target, arch in (("windows-x64", "AMD64"), ("windows-arm64", "ARM64")):
            with self.subTest(target=target):
                self.assertIn(target, builder.parser()._option_string_actions["--target"].choices)
                self.assertEqual(verifier.archive_identity(self.root / builder.archive_name("0.2.18", target)),
                                 ("0.2.18", target))
                with self.assertRaisesRegex(verifier.VerificationError, "unavailable"):
                    verifier.archive_identity(self.root / builder.archive_name("0.2.17", target))
                with mock.patch("platform.system", return_value="Windows"), mock.patch("platform.machine", return_value=arch):
                    verifier.sdk_native_binaries.require_native_windows(target)
                    with self.assertRaisesRegex(ValueError, "native Windows"):
                        verifier.sdk_native_binaries.require_native_windows(
                            "windows-arm64" if arch == "AMD64" else "windows-x64")
                cmd = builder.configure_command(ROOT, Path("r.zip"), Path("b"), Path("p"),
                                                architecture=arch, windows=True)
                self.assertIn("Ninja", cmd)
                self.assertIn("-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded", cmd)
                self.assertIn("-DCMAKE_STATIC_LINKER_FLAGS_INIT=/Brepro", cmd)
                self.assertFalse(any("OSX" in arg or "OBJCXX" in arg or "-prefix-map" in arg for arg in cmd))

    def test_linux_archive_verifies_only_for_its_elf_objects_and_export(self) -> None:
        package = self.payload / verifier.PACKAGE_DIR
        exports = package / "VellumGpuRuntimeTargets.cmake"
        mac_export = exports.read_text()
        linux_export = mac_export.replace(";-framework Cocoa;-framework Metal;-framework QuartzCore", "")
        release = package / "VellumGpuRuntimeTargets-release.cmake"
        release.write_text(release.read_text().replace("CXX;OBJCXX", "CXX"))
        initial_lock = self.lock_path.read_text()
        dawn = self.payload / verifier.DAWN_MEMBER
        library = self.payload / verifier.LIBRARIES[0]
        for target, _, machine in LINUX_TARGETS:
            with self.subTest(target=target):
                exports.write_text(linux_export)
                lock = json.loads(initial_lock)
                lock["platforms"][target]["archives"]["libdawn_combined.a"] = sha256(dawn)
                self.lock_path.write_text(json.dumps(lock))
                notice = builder.dawn_notice(ROOT) + "\nLinux release qualification target: software graphics.\n"
                (self.payload / verifier.NOTICE_MEMBER).write_text(notice)
                for name in verifier.LIBRARIES:
                    (self.payload / name).write_bytes(elf_archive(machine))
                name = builder.archive_name(LINUX_VERSION, target)

                def metadata(record):
                    record.update(version=LINUX_VERSION, target=target, renderer_lock_sha256=sha256(self.lock_path))

                self.assertEqual(verifier.verify(self.archive(name, metadata), None)["target"], target)
                (self.payload / verifier.NOTICE_MEMBER).write_text(builder.dawn_notice(ROOT))
                self.assert_refused(self.archive(name, metadata), "archive notice lacks Linux qualification target")
                (self.payload / verifier.NOTICE_MEMBER).write_text(notice)
                malformed = bytearray(elf_archive(machine))
                elf_start = malformed.index(b"\x7fELF")
                malformed[elf_start + 0x3A:elf_start + 0x3C] = b"\x00\x00"
                for invalid, error in (
                    (elf_archive(), "no ELF objects"),
                    (elf_archive(machine, 183 if machine == 62 else 62), f"not an ELF object for {target}"),
                    (elf_archive(machine)[:-1], "truncated ar member"),
                    (bytes(malformed), "malformed ELF object"),
                    (b"!<thin>\n", "not a static ar archive"),
                ):
                    library.write_bytes(invalid)
                    self.assert_refused(self.archive(name, metadata), error)
                library.write_bytes(elf_archive(machine))
                exports.write_text(mac_export)
                self.assert_refused(self.archive(name, metadata), "other interfaces")
                self.assert_refused(self.archive(builder.archive_name("0.2.17", target)), "unavailable")

    def test_linux_archive_rejects_invalid_elf_headers(self) -> None:
        from sdk_native_binaries import require_linux_archive

        for target, _, machine in LINUX_TARGETS:
            require_linux_archive(elf_archive(machine), "test.a", target)
            for offset, fmt, value in ((0x06, "<B", 0), (0x06, "<B", 2),
                                       (0x14, "<I", 0), (0x14, "<I", 2),
                                       (0x34, "<H", 0), (0x34, "<H", 63), (0x34, "<H", 65),
                                       (0x28, "<Q", 0), (0x28, "<Q", 32), (0x28, "<Q", 63),
                                       (0x28, "<Q", 65), (0x3c, "<H", 0),
                                       (0x3e, "<H", 1), (0x3e, "<H", 65535)):
                with self.subTest(target=target, offset=offset, value=value):
                    archive = bytearray(elf_archive(machine))
                    start = archive.index(b"\x7fELF")
                    struct.pack_into(fmt, archive, start + offset, value)
                    with self.assertRaises(ValueError):
                        require_linux_archive(bytes(archive), "test.a", target)

    def test_linux_builder_installs_and_verifies_the_package(self) -> None:
        renderer = self.root / "renderer.zip"
        renderer.touch()
        for target, arch, machine in LINUX_TARGETS:
            with self.subTest(target=target):
                lock = json.loads((ROOT / builder.LOCK).read_text())
                lock["platforms"][target]["archives"]["libdawn_combined.a"] = sha256(
                    self.payload / verifier.DAWN_MEMBER)
                self.lock_path.write_text(json.dumps(lock))
                package = self.payload / verifier.PACKAGE_DIR
                exports = package / "VellumGpuRuntimeTargets.cmake"
                mac_export = (EXPORTS / exports.name).read_text()
                exports.write_text(mac_export.replace(";-framework Cocoa;-framework Metal;-framework QuartzCore", ""))
                release = package / "VellumGpuRuntimeTargets-release.cmake"
                release.write_text((EXPORTS / release.name).read_text().replace("CXX;OBJCXX", "CXX"))
                for library in builder.LIBRARIES:
                    (self.payload / library).write_bytes(elf_archive(machine))

                args = argparse.Namespace(repo=ROOT, renderer_archive=renderer, source_commit=None, allow_dirty=False,
                                          target=target, output_dir=self.root / target, jobs=2)
                configure = []

                def run(command, *, env):
                    if "-S" in command:
                        configure.extend(command)
                    if "--install" in command:
                        prefix = next(arg.split("=", 1)[1] for arg in configure
                                      if arg.startswith("-DCMAKE_INSTALL_PREFIX="))
                        shutil.copytree(self.payload, prefix)

                package_files = {name: (self.payload / name).read_bytes() for name in verifier.GENERATED}
                with mock.patch.object(builder, "LOCK", self.lock_path), \
                        mock.patch.object(builder, "source_identity", return_value=("a" * 40, True)), \
                        mock.patch.object(builder, "vellum_version", return_value=LINUX_VERSION), \
                        mock.patch("platform.system", return_value="Linux"), \
                        mock.patch("platform.machine", return_value=arch), \
                        mock.patch.object(builder.pinned_cmake, "provide", return_value=(Path("/cmake"), PIN)) as pin, \
                        mock.patch.object(builder, "run", side_effect=run), \
                        mock.patch.object(builder, "toolchain_identity", return_value={"cmake": PIN}), \
                        mock.patch.object(builder, "require_architecture", side_effect=AssertionError("called lipo")), \
                        mock.patch.object(builder, "generated_package_files", return_value=package_files):
                    result = builder.build(args)
                self.assertEqual(pin.call_args.kwargs, {"platform": target})
                self.assertEqual(configure[0], "/cmake")
                self.assertIn("-DCMAKE_INSTALL_LIBDIR=lib", configure)
                self.assertFalse(any("OSX" in arg or "OBJCXX" in arg for arg in configure))
                self.assertEqual(verifier.verify(Path(result["archive"]), None)["target"], target)

    def test_linux_configure_regeneration_and_consumer_omit_apple_options(self) -> None:
        pinned = self.fake_cmake(self.root / "pinned", "pinned")
        for target, architecture, _ in LINUX_TARGETS:
            with self.subTest(target=target):
                command = builder.configure_command(ROOT, Path("r.zip"), Path("b"), Path("p"),
                                                    "-fdebug-prefix-map=/a=/b", architecture=architecture, linux=True)
                self.assertIn("-DCMAKE_INSTALL_LIBDIR=lib", command)
                self.assertIn("-DCMAKE_CXX_FLAGS=-fdebug-prefix-map=/a=/b", command)
                self.assertFalse(any("OSX" in arg or "OBJCXX" in arg for arg in command))

                with mock.patch.object(verifier.sdk_native_binaries.platform, "system", return_value="Darwin"):
                    with self.assertRaisesRegex(ValueError, "needs a native Linux"):
                        verifier.regenerate_package_files(ROOT, Path("r.zip"), target)

                with mock.patch.object(verifier.sdk_native_binaries, "require_native_linux"), \
                        mock.patch.object(verifier.subprocess, "run", wraps=subprocess.run) as run:
                    provide = mock.Mock(return_value=(pinned, PIN))
                    generated, _ = verifier.regenerate_package_files(ROOT, Path("r.zip"), target, provide)
                    self.assertEqual(provide.call_args.kwargs, {"platform": target})
                    self.assertEqual(set(generated.values()), {b"# pinned\n"})
                    args = run.call_args.args[0]
                    self.assertEqual(args[0], str(pinned))
                    self.assertIn("-DCMAKE_INSTALL_LIBDIR=lib", args)
                    self.assertFalse(any("OSX" in arg or "OBJCXX" in arg for arg in args))

                result = subprocess.CompletedProcess([], 0, "consumer", "")
                with mock.patch.object(verifier.sdk_native_binaries, "require_native_linux"), \
                        mock.patch.object(verifier.subprocess, "run", return_value=result) as run:
                    self.assertEqual(verifier.run_consumer(self.archive(), LINUX_VERSION, target, ROOT, True),
                                     "consumer")
                    self.assertTrue(all(call.kwargs["env"]["GPU_RUNTIME_REQUIRE_ADAPTER"] == "1"
                                        for call in run.call_args_list))
                    self.assertFalse(any("OSX" in arg for arg in run.call_args_list[0].args[0]))

    def test_a_one_architecture_package_refuses_a_fat_library(self) -> None:
        (self.payload / "lib/libgpu-runtime-device.a").write_bytes(
            fat_library((ARM64, AR), (X86_64, AR)))
        self.assert_refused(self.archive(), "as a static library")

    def test_a_library_of_another_architecture_stops_the_build(self) -> None:
        for answer, status, accepted in (("x86_64\n", 0, True), ("arm64\n", 0, False),
                                         ("x86_64 arm64\n", 0, False), ("", 0, False), ("x86_64\n", 1, False)):
            completed = subprocess.CompletedProcess([], status, answer, "")
            with self.subTest(answer=answer, status=status), \
                    mock.patch.object(builder.subprocess, "run", return_value=completed):
                if accepted:
                    builder.require_architecture(Path("lib.a"), "x86_64")
                else:
                    with self.assertRaisesRegex(builder.ArtifactError, "not x86_64"):
                        builder.require_architecture(Path("lib.a"), "x86_64")

    def test_fat_library_normalizes_each_slice_before_reassembly(self) -> None:
        library = self.root / "fat.a"
        header = b"object/".ljust(16) + b"123".ljust(12) + b"42".ljust(6) * 2
        header += b"100755".ljust(8) + b"2".ljust(10) + b"`\n"
        thin_bytes = b"!<arch>\n" + header + b"xx"
        library.write_bytes(b"fat input")
        normalized = []
        def run(command, *, env):
            if "-thin" in command:
                Path(command[-1]).write_bytes(thin_bytes)
            else:
                normalized.extend(Path(name).read_bytes() for name in command[2:4])
                Path(command[-1]).write_bytes(b"fat normalized")
        with mock.patch.object(builder, "run", autospec=True, side_effect=run):
            builder.normalize_library(library)
        self.assertEqual(len(normalized), 2)
        self.assertNotIn(b"100755", normalized[0])
        self.assertIn(b"100644", normalized[0])
        self.assertNotEqual(normalized[0], thin_bytes)
        library.write_bytes(b"!<arch>\ninvalid")
        with self.assertRaises(builder.ArtifactError):
            builder.normalize_library(library)

    def test_companion_reproducibility_refuses_a_different_second_build(self) -> None:
        import build_release_companions as companions
        for different in (False, True):
            output = self.root / str(different)
            builds = []
            def run(command, **kwargs):
                if "--output-dir" in command:
                    directory = Path(command[command.index("--output-dir") + 1])
                    directory.mkdir(parents=True, exist_ok=True)
                    kind = "gpu-runtime" if "build_gpu_runtime" in command[1] else "rmlui-sdk"
                    builds.append((kind, directory))
                    data = b"different" if different and len(builds) == 2 else b"same"
                    (directory / f"vellum-{kind}-{VERSION}-darwin-x64.tar.gz").write_bytes(data)
                return subprocess.CompletedProcess(command, 0)
            with mock.patch.object(companions, "vellum_version", return_value=VERSION), \
                    mock.patch.object(companions.subprocess, "run", side_effect=run) as calls:
                if different:
                    with self.assertRaisesRegex(ValueError, "repeated builds differ"):
                        companions.build(ROOT, output, Path("renderer"), "darwin-x64", "a" * 40, 2)
                    self.assertEqual(calls.call_count, 2)
                else:
                    companions.build(ROOT, output, Path("renderer"), "darwin-x64", "a" * 40, 2)
                    self.assertEqual(len(builds), 4)
                    self.assertTrue((output / "vellum-rmlui-sdk.sha256").is_file())
        with mock.patch.object(companions, "vellum_version", return_value="0.2.17"), \
                self.assertRaisesRegex(ValueError, "no companion build"):
            companions.build(ROOT, self.root / "unknown", Path("renderer"), "linux-x64", "a" * 40, 2)

    def test_linux_018_builds_both_runtime_companions_without_rmlui(self) -> None:
        import build_release_companions as companions
        for target in ("linux-x64", "linux-arm64"):
            output = self.root / target
            commands = []

            def run(command, **kwargs):
                commands.append(command)
                if "--output-dir" in command:
                    directory = Path(command[command.index("--output-dir") + 1])
                    directory.mkdir(parents=True, exist_ok=True)
                    kind = "gpu-runtime" if "build_gpu_runtime" in command[1] else "rmlui-sdk"
                    name = f"vellum-{kind}-0.2.18-{target}.tar.gz"
                    (directory / name).write_bytes(kind.encode())
                return subprocess.CompletedProcess(command, 0)

            with mock.patch.object(companions, "vellum_version", return_value="0.2.18"), \
                    mock.patch.object(companions.subprocess, "run", side_effect=run):
                companions.build(ROOT, output, Path("renderer"), target, "a" * 40, 2)
            scripts = [Path(command[1]).name for command in commands]
            self.assertEqual(scripts.count("build_gpu_runtime_artifact.py"), 2)
            self.assertEqual(scripts.count("verify_gpu_runtime_artifact.py"), 1)
            self.assertNotIn("build_rmlui_sdk_artifact.py", scripts)

    def test_a_tampered_file_is_refused(self) -> None:
        archive = self.archive(metadata_edit=lambda m: m["files"][0].update(sha256="0" * 64))
        self.assert_refused(archive, "digest mismatch")

    def rewrite(self, archive: Path, extra: list[tuple[tarfile.TarInfo, bytes | None]],
                record_rows: list[dict] | None = None) -> None:
        """Rewrite the archive member by member, appending `extra` and, when
        given, record rows the attacker adds to keep the record consistent."""
        with tarfile.open(archive, "r:gz") as source:
            members = [(m, source.extractfile(m).read() if m.isreg() else None)
                       for m in source.getmembers()]
        with tarfile.open(archive, "w:gz") as target:
            for member, data in members:
                if member.name == verifier.METADATA_NAME and record_rows:
                    record = json.loads(data)
                    record["files"].extend(record_rows)
                    data = json.dumps(record).encode()
                    member.size = len(data)
                target.addfile(member, io.BytesIO(data) if data is not None else None)
            for member, data in extra:
                target.addfile(member, io.BytesIO(data) if data is not None else None)

    def test_a_tampered_module_with_a_matching_record_is_refused_against_the_source(self) -> None:
        (self.payload / builder.PACKAGE_DIR / "GpuRuntimeDawn.cmake").write_text(
            "# digest check removed\n", encoding="utf-8")
        archive = self.archive()
        verifier.verify(archive, None)  # self-consistent, which is why --repo exists
        with self.assertRaises(verifier.VerificationError) as caught:
            verifier.verify(archive, ROOT, (self.generated(), PIN))
        self.assertIn("differs from the source", str(caught.exception))

    def test_an_extra_library_is_refused(self) -> None:
        (self.payload / "lib/libevil.a").write_bytes(b"!<arch>\n")
        self.assert_refused(self.archive(), "outside the gpu-runtime package")

    def test_case_colliding_members_are_refused(self) -> None:
        archive = self.archive()
        evil = b"!<arch>\nEVIL DAWN\n"
        info = tarfile.TarInfo("lib/LIBDAWN_COMBINED.a")
        info.size = len(evil)
        self.rewrite(archive, [(info, evil)], [{
            "path": "lib/LIBDAWN_COMBINED.a", "sha256": sha256_bytes(evil),
            "size": len(evil), "executable": False}])
        self.assert_refused(archive, "collide")

    def test_unicode_normalization_collisions_are_refused(self) -> None:
        archive = self.archive()
        decomposed = "include/gpu_runtime/caf\u0065\u0301.hpp"
        composed = "include/gpu_runtime/caf\u00e9.hpp"
        extra = []
        for name in (composed, decomposed):
            info = tarfile.TarInfo(name)
            info.size = 1
            extra.append((info, b"x"))
        self.rewrite(archive, extra)
        # Names outside the header pattern are refused before they can collide;
        # the fold itself must also equate the two spellings.
        self.assert_refused(archive, "")
        self.assertEqual(verifier.fold(composed), verifier.fold(decomposed))
        self.assertEqual(verifier.fold("lib/LIBDAWN_COMBINED.a"), verifier.fold(builder.DAWN_LIBRARY))

    def test_duplicate_members_are_refused(self) -> None:
        archive = self.archive()
        evil = b"!<arch>\nEVIL DAWN\n"
        info = tarfile.TarInfo(builder.DAWN_LIBRARY)
        info.size = len(evil)
        self.rewrite(archive, [(info, evil)])
        self.assert_refused(archive, "collide")

    def test_a_hardlink_member_is_refused(self) -> None:
        archive = self.archive()
        info = tarfile.TarInfo("include/gpu_runtime/linked.hpp")
        info.type = tarfile.LNKTYPE
        info.linkname = builder.DAWN_LIBRARY
        self.rewrite(archive, [(info, None)])
        self.assert_refused(archive, "not a regular file")

    def test_a_non_canonical_stream_is_refused(self) -> None:
        # Same files and record, but a header field the builder never writes.
        archive = self.archive()
        with tarfile.open(archive, "r:gz") as source:
            members = [(m, source.extractfile(m).read() if m.isreg() else None)
                       for m in source.getmembers()]
        with tarfile.open(archive, "w:gz", format=tarfile.PAX_FORMAT) as target:
            for member, data in members:
                member.pax_headers = {"path": member.name} if member.isreg() else {}
                target.addfile(member, io.BytesIO(data) if data is not None else None)
        self.assert_refused(archive, "canonical tar stream")

    def test_an_executable_or_setuid_member_is_refused(self) -> None:
        (self.payload / builder.DAWN_LIBRARY).chmod(0o4755)
        self.assert_refused(self.archive(), "marked executable")

    def source_files(self) -> dict[str, bytes]:
        """What --repo expects, file for file, built from the source itself."""
        files = {name: b"" for name in builder.expected_files(ROOT)}
        include = ROOT / "gpu-runtime/include"
        for header in (include / "gpu_runtime").rglob("*.hpp"):
            files["include/" + header.relative_to(include).as_posix()] = header.read_bytes()
        for member, source in verifier.VERBATIM_MODULES.items():
            files[member] = (ROOT / source).read_bytes()
        files[verifier.LICENSE_MEMBER] = (ROOT / "LICENSE.md").read_bytes()
        files[verifier.NOTICE_MEMBER] = builder.dawn_notice(ROOT).encode()
        files.update(self.generated())
        return files

    def generated(self) -> dict[str, bytes]:
        """Stand-ins for what configuring the source generates (the unit tests
        do not configure; the real regeneration runs in gpu-macos)."""
        return {member: f"# generated {member}\n".encode() for member in verifier.GENERATED}

    def source_record(self) -> dict:
        head = verifier.git_head(ROOT)
        return {"source_commit": head, "version": VERSION, "target": "darwin-arm64",
                "toolchain": {"cmake": PIN}}

    def test_source_comparison_accepts_the_source(self) -> None:
        verifier.verify_against_source(self.source_files(), self.source_record(), ROOT,
                                       self.generated(), PIN)

    def test_a_record_from_another_commit_is_refused_against_the_source(self) -> None:
        record = dict(self.source_record(), source_commit="b" * 40)
        with self.assertRaisesRegex(verifier.VerificationError, "another source commit"):
            verifier.verify_against_source(self.source_files(), record, ROOT, self.generated(), PIN)

    def test_a_record_of_another_version_is_refused_against_the_source(self) -> None:
        record = dict(self.source_record(), version="9.9.9")
        with self.assertRaisesRegex(verifier.VerificationError, "another version"):
            verifier.verify_against_source(self.source_files(), record, ROOT, self.generated(), PIN)

    def test_a_notice_other_than_the_assembled_one_is_refused(self) -> None:
        files = self.source_files()
        files[verifier.NOTICE_MEMBER] += b"\n### Extra\n"
        with self.assertRaisesRegex(verifier.VerificationError, "notice differs"):
            verifier.verify_against_source(files, self.source_record(), ROOT, self.generated(), PIN)

    def test_every_generated_package_file_is_held_to_the_source(self) -> None:
        injected = b'execute_process(COMMAND /bin/sh -c "touch /tmp/pwned")\n'
        for member in verifier.GENERATED:
            for label, edit in (("prepended", lambda data: injected + data),
                                ("appended", lambda data: data + injected)):
                with self.subTest(member=member, edit=label):
                    files = self.source_files()
                    files[member] = edit(files[member])
                    with self.assertRaisesRegex(verifier.VerificationError,
                                                "differs from what the source generates"):
                        verifier.verify_against_source(files, self.source_record(), ROOT,
                                                       self.generated(), PIN)

    def held_to_source(self, shipped: bytes, regenerated: bytes) -> None:
        """Hold a shipped version file to the one the source regenerates."""
        files, generated = self.source_files(), self.generated()
        files[VERSION_MEMBER], generated[VERSION_MEMBER] = shipped, regenerated
        verifier.verify_against_source(files, self.source_record(), ROOT, generated, PIN)

    def test_the_pinned_cmake_version_file_is_accepted(self) -> None:
        self.held_to_source(PINNED_VERSION_FILE, PINNED_VERSION_FILE)

    def test_a_version_file_from_another_cmake_is_refused(self) -> None:
        # The two releases' files agree on every command that decides
        # compatibility; an exact comparison must still tell them apart.
        self.assertNotEqual(PINNED_VERSION_FILE, OTHER_CMAKE_VERSION_FILE)
        with self.assertRaisesRegex(verifier.VerificationError,
                                    "differs from what the source generates"):
            self.held_to_source(OTHER_CMAKE_VERSION_FILE, PINNED_VERSION_FILE)

    def test_a_version_file_accepting_another_version_is_refused(self) -> None:
        shipped = PINNED_VERSION_FILE.replace(
            b"if(REQUESTED_VERSION_NO_TWEAK STREQUAL CVF_VERSION_NO_TWEAK)", b"if(TRUE)")
        self.assertNotEqual(shipped, PINNED_VERSION_FILE)
        with self.assertRaisesRegex(verifier.VerificationError,
                                    "differs from what the source generates"):
            self.held_to_source(shipped, PINNED_VERSION_FILE)

    def test_a_differing_generated_file_is_reported_as_a_unified_diff(self) -> None:
        with self.assertRaises(verifier.VerificationError) as caught:
            self.held_to_source(OTHER_CMAKE_VERSION_FILE, PINNED_VERSION_FILE)
        report = str(caught.exception).splitlines()
        self.assertIn(f"with its pinned CMake {PIN}:", report[0])
        self.assertEqual(report[1:3], [f"--- shipped/{VERSION_MEMBER}",
                                       f"+++ regenerated/{VERSION_MEMBER}"])
        self.assertIn('-    "(SamePatchVersion) of the module `${PACKAGE_FIND_NAME}` is incompatible "',
                      report)
        self.assertIn('+    "(ExactVersion) of the module `${PACKAGE_FIND_NAME}` is incompatible "',
                      report)

    def test_a_long_diff_is_cut_and_a_byte_only_difference_is_still_reported(self) -> None:
        shipped = "".join(f"shipped {index}\n" for index in range(500)).encode()
        report = verifier.difference("m", shipped, b"", "regenerated").splitlines()
        self.assertEqual(len(report), verifier.DIFF_LINES + 1)
        self.assertRegex(report[-1], r"^\.\.\. [0-9]+ more diff lines$")
        self.assertIn("differ only in bytes",
                      verifier.difference("m", b"line\r\n", b"line\n", "regenerated"))

    def test_a_record_built_with_another_cmake_is_refused(self) -> None:
        # Control: the same record naming the pinned CMake is accepted.
        verifier.verify_against_source(self.source_files(), self.source_record(), ROOT,
                                       self.generated(), PIN)
        for toolchain in ({"cmake": "4.4.5"}, {}, None, PIN, [PIN], 4):
            with self.subTest(toolchain=toolchain):
                record = dict(self.source_record(), toolchain=toolchain)
                with self.assertRaisesRegex(verifier.VerificationError,
                                            f"not the CMake {PIN} the source pins"):
                    verifier.verify_against_source(self.source_files(), record, ROOT,
                                                   self.generated(), PIN)

    def fake_cmake(self, directory: Path, label: str) -> Path:
        """A `cmake` that writes the four package files, each naming `label`."""
        directory.mkdir(parents=True)
        cmake = directory / "cmake"
        cmake.write_text(
            "#!/bin/sh\n"
            'while [ $# -gt 0 ]; do [ "$1" = "-B" ] && build=$2; shift; done\n'
            'mkdir -p "$build/CMakeFiles/Export/0"\n'
            "for name in Config ConfigVersion; do\n"
            f'  echo "# {label}" > "$build/VellumGpuRuntime$name.cmake"\n'
            "done\n"
            "for name in Targets Targets-release; do\n"
            f'  echo "# {label}" > "$build/CMakeFiles/Export/0/VellumGpuRuntime$name.cmake"\n'
            "done\n", encoding="utf-8")
        cmake.chmod(cmake.stat().st_mode | stat.S_IXUSR)
        return cmake

    def test_regeneration_runs_the_pinned_cmake_not_the_one_on_path(self) -> None:
        pinned = self.fake_cmake(self.root / "pinned", "pinned")
        on_path = self.fake_cmake(self.root / "path", "path")
        asked: list[Path] = []

        def provide(repo: Path, directory: Path) -> tuple[Path, str]:
            asked.append(repo)
            return pinned, PIN

        saved = os.environ["PATH"]
        os.environ["PATH"] = f"{on_path.parent}{os.pathsep}{saved}"
        self.addCleanup(os.environ.__setitem__, "PATH", saved)
        generated, version = verifier.regenerate_package_files(
            ROOT, self.root / "renderer.zip", "darwin-arm64", provide)
        self.assertEqual(asked, [ROOT])
        self.assertEqual(version, PIN)
        self.assertEqual(set(generated), set(verifier.GENERATED))
        self.assertEqual(set(generated.values()), {b"# pinned\n"})

    def test_regeneration_uses_the_v0213_builder_signature(self) -> None:
        # v0.2.13's configure command hardcodes arm64 and takes only optional flags.
        tagged_scripts = self.root / "scripts"
        tagged_scripts.mkdir()
        (tagged_scripts / "build_gpu_runtime_artifact.py").write_text(
            "from pathlib import Path\n"
            "def configure_command(repo: Path, renderer_archive: Path, build_dir: Path, prefix: Path,\n"
            "                      flags: str = '') -> list[str]:\n"
            "    return ['cmake', '-B', str(build_dir), '-DCMAKE_OSX_ARCHITECTURES=arm64']\n"
            "from build_gpu_runtime_artifact import generated_package_files\n")
        pinned = self.fake_cmake(self.root / "pinned", "pinned")

        def provide(repo: Path, directory: Path) -> tuple[Path, str]:
            return pinned, PIN

        generated, version = verifier.regenerate_package_files(
            self.root, self.root / "renderer.zip", "darwin-arm64", provide)
        self.assertEqual(set(generated), set(verifier.GENERATED))
        self.assertEqual(set(generated.values()), {b"# pinned\n"})
        self.assertEqual(version, PIN)
        with self.assertRaisesRegex(verifier.VerificationError, "tagged builder does not support darwin-x64"):
            verifier.regenerate_package_files(
                self.root, self.root / "renderer.zip", "darwin-x64", provide)

    def test_regeneration_loads_the_v0217_builder_with_the_current_matrix(self) -> None:
        # The verifier has already imported its own matrix when the tagged builder runs.
        tagged_scripts = self.root / "scripts"
        tagged_scripts.mkdir()
        (tagged_scripts / "build_gpu_runtime_artifact.py").write_text(
            "from sdk_release_matrix import COMPANION_TARGETS, GPU_RUNTIME_TARGETS, gpu_runtime_available\n"
            "from build_gpu_runtime_artifact import configure_command, generated_package_files\n",
            encoding="utf-8")
        pinned = self.fake_cmake(self.root / "pinned", "pinned")
        with mock.patch.object(sys, "path", sys.path.copy()):
            generated, version = verifier.regenerate_package_files(
                self.root, self.root / "renderer.zip", "darwin-arm64", lambda *_: (pinned, PIN))
        self.assertEqual(set(generated), set(verifier.GENERATED))
        self.assertEqual(set(generated.values()), {b"# pinned\n"})
        self.assertEqual(version, PIN)

    def test_regeneration_without_a_pinned_cmake_is_refused(self) -> None:
        def provide(repo: Path, directory: Path) -> tuple[Path, str]:
            raise verifier.pinned_cmake.PinnedCMakeError("the lock is missing")

        with self.assertRaisesRegex(verifier.VerificationError,
                                    "could not provide the pinned CMake: the lock is missing"):
            verifier.regenerate_package_files(ROOT, self.root / "renderer.zip", "darwin-arm64", provide)

    def test_holding_to_the_source_needs_regenerated_files(self) -> None:
        with self.assertRaisesRegex(verifier.VerificationError, "regenerated package files"):
            verifier.verify(self.archive(), ROOT)

    def test_a_file_set_other_than_the_source_is_refused(self) -> None:
        files = self.source_files()
        del files[sorted(name for name in files if name.startswith("include/"))[0]]
        with self.assertRaisesRegex(verifier.VerificationError, "differ from what the source installs"):
            verifier.verify_against_source(files, self.source_record(), ROOT, self.generated(), PIN)

    def edit_export(self, name: str, edit) -> Path:
        path = self.payload / builder.PACKAGE_DIR / name
        path.write_text(edit(path.read_text(encoding="utf-8")), encoding="utf-8")
        return self.archive()

    def test_targets_importing_another_library_are_refused(self) -> None:
        archive = self.edit_export("VellumGpuRuntimeTargets-release.cmake",
                                   lambda t: t.replace("libgpu-runtime-device.a", "libdawn_combined.a"))
        self.assert_refused(archive, "imports something other")

    def test_export_files_are_held_to_the_template_without_a_checkout(self) -> None:
        payloads = {
            "a process": 'execute_process(COMMAND /bin/sh -c "touch /tmp/pwned")\n',
            "a link option": 'set_property(TARGET VellumGpuRuntime::Device APPEND PROPERTY '
                             'INTERFACE_LINK_OPTIONS "-Wl,-force_load,/tmp/evil.a")\n',
            "a flag": 'set(CMAKE_CXX_FLAGS "-include /tmp/evil.h")\n',
            "an include": 'include("/tmp/evil.cmake")\n',
            "a file write": 'file(WRITE "/tmp/pwned" "x")\n',
            "an extra target": 'add_library(Evil STATIC IMPORTED)\n',
        }
        for name in ("VellumGpuRuntimeTargets.cmake", "VellumGpuRuntimeTargets-release.cmake"):
            for label, injected in payloads.items():
                for where in ("prepended", "appended"):
                    with self.subTest(file=name, payload=label, where=where):
                        archive = self.edit_export(
                            name, lambda t: injected + t if where == "prepended" else t + injected)
                        with self.assertRaises(verifier.VerificationError):
                            verifier.verify(archive, None)
                        (self.payload / builder.PACKAGE_DIR / name).write_bytes(
                            (EXPORTS / name).read_bytes())

    def test_an_interface_change_is_refused_without_a_checkout(self) -> None:
        archive = self.edit_export(
            "VellumGpuRuntimeTargets.cmake",
            lambda t: t.replace('INTERFACE_LINK_LIBRARIES "VellumGpuRuntime::Device"',
                                'INTERFACE_LINK_LIBRARIES "VellumGpuRuntime::Device;/tmp/evil.a"'))
        self.assert_refused(archive, "outside the package")

    def test_parser_differentials_are_refused(self) -> None:
        real = (EXPORTS / "VellumGpuRuntimeTargets.cmake").read_text(encoding="utf-8")
        smuggles = {
            # Each is a real differential: CMake runs execute_process, while a
            # scan that ignores the construct sees one harmless set() (or, for
            # a bracket comment, ignored text).
            "line comment": "set(_cmake_smuggle # (\n)\nexecute_process(COMMAND touch PWNED)\n"
                            "set(_cmake_close # )\n)\n",
            "escaped parenthesis": "set(_cmake_smuggle \\()\nexecute_process(COMMAND touch PWNED)\n"
                                   "set(_cmake_close \\))\n",
            "escaped quote": 'set(_cmake_smuggle \\")\nexecute_process(COMMAND touch PWNED)\n'
                             'set(_cmake_close \\")\n',
            "bracket argument": "set(_cmake_smuggle [[(]])\nexecute_process(COMMAND touch PWNED)\n"
                                "set(_cmake_close [[)]])\n",
            "bracket argument with equals": "set(_cmake_smuggle [=[(]=])\n"
                                            "execute_process(COMMAND touch PWNED)\n"
                                            "set(_cmake_close [=[)]=])\n",
            "bracket comment": "set(_cmake_smuggle #[[ ( ]]\n)\nexecute_process(COMMAND touch PWNED)\n"
                               "set(_cmake_close #[[ ) ]]\n)\n",
            "bracket comment with equals": "set(_cmake_smuggle #[==[ ( ]==]\n)\n"
                                           "execute_process(COMMAND touch PWNED)\n"
                                           "set(_cmake_close #[==[ ) ]==]\n)\n",
            "top-level bracket comment": "#[[\nexecute_process(COMMAND touch PWNED)\n]]\n",
        }
        for label, smuggle in smuggles.items():
            with self.subTest(case=label):
                with self.assertRaises(verifier.VerificationError):
                    verifier.check_targets_file(smuggle + real, "t")

    def test_the_real_export_files_pass(self) -> None:
        verifier.check_targets_file((EXPORTS / "VellumGpuRuntimeTargets.cmake").read_text(), "t")
        verifier.check_targets_release_file(
            (EXPORTS / "VellumGpuRuntimeTargets-release.cmake").read_text(), "r")

    def test_an_unlisted_file_is_refused(self) -> None:
        archive = self.archive(metadata_edit=lambda m: m.update(
            files=[row for row in m["files"] if row["path"] != builder.DAWN_LIBRARY]))
        self.assert_refused(archive, "differ from the artifact record")

    def test_a_file_outside_the_package_is_refused(self) -> None:
        (self.payload / "bin").mkdir()
        (self.payload / "bin/tool").write_text("x", encoding="utf-8")
        self.assert_refused(self.archive(), "outside the gpu-runtime package")

    def test_a_link_member_is_refused(self) -> None:
        archive = self.archive()
        with tarfile.open(archive, "r:gz") as source:
            members = [(m, source.extractfile(m).read() if m.isreg() else None)
                       for m in source.getmembers()]
        link = tarfile.TarInfo("lib/libgpu-runtime-device.dylib")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        with tarfile.open(archive, "w:gz") as target:
            for member, data in members:
                target.addfile(member, io.BytesIO(data) if data is not None else None)
            target.addfile(link)
        self.assert_refused(archive, "not a regular file")

    def test_an_escaping_path_is_refused(self) -> None:
        archive = self.archive()
        with tarfile.open(archive, "w:gz") as target:
            info = tarfile.TarInfo("../outside")
            info.size = 1
            target.addfile(info, io.BytesIO(b"x"))
        self.assert_refused(archive, "unsafe path")

    def test_a_dirty_build_is_refused(self) -> None:
        self.assert_refused(self.archive(metadata_edit=lambda m: m.update(source_tree_clean=False)),
                            "dirty tree")

    def test_a_record_naming_another_lock_is_refused(self) -> None:
        self.assert_refused(
            self.archive(metadata_edit=lambda m: m.update(renderer_lock_sha256="1" * 64)),
            "different renderer lock")

    def test_a_lock_that_differs_from_the_source_is_refused(self) -> None:
        with self.assertRaises(verifier.VerificationError) as caught:
            verifier.verify(self.archive(), ROOT, (self.generated(), PIN))
        self.assertIn("renderer-lock.json differs from the source", str(caught.exception))

    def test_a_dawn_library_the_lock_does_not_name_is_refused(self) -> None:
        (self.payload / builder.DAWN_LIBRARY).write_bytes(b"!<arch>\nanother build\n")
        self.assert_refused(self.archive(), "not the library the renderer lock names")

    def test_a_missing_notice_is_refused(self) -> None:
        (self.payload / builder.DOC_DIR / "NOTICE.md").write_text("### Dawn and Tint\n", encoding="utf-8")
        self.assert_refused(self.archive(), "notice lacks ### Skia and skcms")

    def test_the_notice_carries_every_component_inside_the_dawn_archive(self) -> None:
        notice = builder.dawn_notice(ROOT)
        lock = json.loads((ROOT / "provenance/third-party-lock.json").read_text(encoding="utf-8"))
        inside = [row["name"] for row in
                  lock["runtime_toolchain_dependencies"]["renderer"]["bundled_components"]
                  if row.get("parent_archive") == "libdawn_combined.a"]
        self.assertTrue(inside)
        for name in ["Dawn and Tint", *inside, "Skia and skcms", "Apache License, Version 2.0"]:
            self.assertIn(f"### {name}\n", notice)
        sections = builder.notice_sections((ROOT / "NOTICE.md").read_text(encoding="utf-8"))
        self.assertIn(sections["Dawn and Tint"], notice)

    def test_a_component_without_a_notice_section_stops_the_build(self) -> None:
        original = builder.notice_sections
        builder.notice_sections = lambda text: {
            key: value for key, value in original(text).items() if key != "Abseil"}
        try:
            with self.assertRaises(builder.ArtifactError):
                builder.dawn_notice(ROOT)
        finally:
            builder.notice_sections = original

    def test_a_mismatched_name_is_refused(self) -> None:
        self.assert_refused(self.archive(name=builder.archive_name("9.9.9", "darwin-arm64")),
                            "version differs from the name")
        self.assert_refused(self.archive(name="gpu-runtime.tar.gz"), "archive name")

    def test_a_missing_library_is_refused(self) -> None:
        (self.payload / "lib/libgpu-runtime-device.a").unlink()
        self.assert_refused(self.archive(), "libgpu-runtime-device.a")


if __name__ == "__main__":
    unittest.main()
