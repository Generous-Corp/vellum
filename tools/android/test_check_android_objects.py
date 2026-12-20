#!/usr/bin/env python3
"""Tests for check_android_objects.py, including the controls that must fail."""

import argparse
import json
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_android_objects as check  # noqa: E402


def elf_header(machine: int, klass: int = 2, data: int = 1) -> bytes:
    ident = b"\x7fELF" + bytes([klass, data, 1, 0]) + bytes(8)
    return ident + struct.pack("<HH", 1, machine) + bytes(8)


def elf_object(machine: int, marker: bytes | None = None) -> bytes:
    """Build a minimal ELF64 object with a section string table and comment."""
    names = b"\0.vellum.android.target\0.shstrtab\0"
    marker = marker + b"\0" if marker is not None else b""
    section_offset = 64 + len(marker) + len(names)
    header = bytearray(elf_header(machine) + bytes(36))
    struct.pack_into("<Q", header, 40, section_offset)
    struct.pack_into("<HHH", header, 58, 64, 3, 2)
    null = bytes(64)
    marker_section = struct.pack("<IIQQQQIIQQ", 1, 1, 0, 0, 64, len(marker), 0, 0, 1, 0)
    names_section = struct.pack("<IIQQQQIIQQ", 24, 3, 0, 0, 64 + len(marker), len(names), 0, 0, 1, 0)
    return bytes(header)[:64] + marker + names + null + marker_section + names_section


class ClassifyTests(unittest.TestCase):
    def test_aarch64_elf64_passes(self) -> None:
        self.assertEqual(check.classify(elf_header(check.EM_AARCH64)), "ok")

    def test_x86_64_elf64_passes_for_x86_64_target(self) -> None:
        self.assertEqual(check.classify(elf_header(check.EM_X86_64), check.EM_X86_64), "ok")

    def test_x86_64_object_is_refused_for_aarch64_target(self) -> None:
        self.assertIn("x86_64", check.classify(elf_header(check.EM_X86_64)))

    def test_host_architecture_object_is_refused(self) -> None:
        self.assertIn("x86_64", check.classify(elf_header(check.EM_X86_64)))

    def test_mach_o_object_is_refused(self) -> None:
        macho = bytes.fromhex("cffaedfe0c000001") + bytes(12)
        self.assertIn("not ELF", check.classify(macho))

    def test_32_bit_elf_is_refused(self) -> None:
        self.assertEqual(check.classify(elf_header(check.EM_AARCH64, klass=1)), "not ELF64")

    def test_truncated_header_is_refused(self) -> None:
        self.assertIn("shorter", check.classify(b"\x7fELF"))

    def test_host_x86_object_has_no_android_target_marker(self) -> None:
        self.assertIsNone(check.android_target(elf_object(check.EM_X86_64)))

    def test_android_target_is_read_from_compiler_marker(self) -> None:
        data = elf_object(check.EM_X86_64, b"x86_64")
        self.assertEqual(check.android_target(data), "x86_64")


class BuildDirTests(unittest.TestCase):
    def build(self, headers: list[bytes]) -> Path:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        for index, header in enumerate(headers):
            target = root / "CMakeFiles" / "unit.dir"
            target.mkdir(parents=True, exist_ok=True)
            (target / f"{index}.o").write_bytes(header)
        return root

    def test_all_aarch64_with_expected_count_passes(self) -> None:
        root = self.build([elf_header(check.EM_AARCH64)] * 3)
        self.assertEqual(check.check_objects(root, 3), [])

    def test_android_identity_is_required_for_cli_objects(self) -> None:
        root = self.build([elf_header(check.EM_AARCH64)])
        self.assertIn("missing Android target", check.check_objects(
            root, 1, check.EM_AARCH64, require_android=True)[0])

    def test_wrong_android_target_marker_fails_selected_abi(self) -> None:
        root = self.build([elf_object(check.EM_AARCH64, b"x86_64")])
        self.assertIn("missing Android target aarch64", check.check_objects(
            root, 1, check.EM_AARCH64, require_android=True)[0])

    def test_all_x86_64_with_expected_machine_passes(self) -> None:
        root = self.build([elf_header(check.EM_X86_64)] * 3)
        self.assertEqual(check.check_objects(root, 3, check.EM_X86_64), [])

    def test_aarch64_object_is_refused_for_x86_64_target(self) -> None:
        root = self.build([elf_header(check.EM_AARCH64)])
        problems = check.check_objects(root, 1, check.EM_X86_64)
        self.assertIn("aarch64", problems[0])

    def test_one_host_object_fails_the_lane(self) -> None:
        root = self.build([elf_header(check.EM_AARCH64), elf_header(check.EM_X86_64)])
        problems = check.check_objects(root, 2)
        self.assertEqual(len(problems), 1)
        self.assertIn("wrong architecture", problems[0])

    def test_missing_object_fails_the_lane(self) -> None:
        root = self.build([elf_header(check.EM_AARCH64)] * 2)
        self.assertIn("expected 3 objects", check.check_objects(root, 3)[0])

    def test_compiler_probe_objects_are_not_counted(self) -> None:
        root = self.build([elf_header(check.EM_AARCH64)])
        probe = root / "CMakeFiles" / "4.0" / "CompilerIdCXX"
        probe.mkdir(parents=True)
        (probe / "CMakeCXXCompilerId.o").write_bytes(elf_header(check.EM_X86_64))
        self.assertEqual(check.check_objects(root, 1), [])

    def test_empty_build_directory_fails_the_lane(self) -> None:
        self.assertTrue(check.check_objects(self.build([]), 1))


class GpuTargetTests(unittest.TestCase):
    compile_commands: Path | None = None

    def test_gpu_flags_do_not_mark_x86_64_linux_as_android(self) -> None:
        if self.compile_commands is None:
            self.skipTest("pass --gpu-compile-commands to test the configured GPU target")

        entries = json.loads(self.compile_commands.read_text(encoding="utf-8"))
        entry, = [
            entry for entry in entries
            if Path(entry["file"]).name == "android_gpu_surface.cpp"
            and "CMakeFiles/vellum-android-gpu-surface.dir/" in entry["output"]
        ]
        command = shlex.split(entry["command"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root / "host.cpp"
            source.write_text("int host_gpu_object() { return 1; }\n", encoding="utf-8")
            obj = root / "CMakeFiles" / "host.dir" / "host.o"
            obj.parent.mkdir(parents=True)

            # Keep the target's options and defines while the last --target selects Linux.
            command[command.index(entry["file"])] = str(source)
            command[command.index("-o") + 1] = str(obj)
            command.append("--target=x86_64-linux-gnu")
            subprocess.run(command, cwd=entry["directory"], check=True)

            result = subprocess.run([
                sys.executable, "-I", str(Path(check.__file__)),
                "--build-dir", str(root), "--expect-sources", "1", "--machine", "x86_64",
            ], capture_output=True, encoding="utf-8", check=False)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(result.stderr.strip(),
                             "FAIL CMakeFiles/host.dir/host.o: missing Android target x86_64")
            self.assertEqual(check.android_target(obj.read_bytes()), "not-android")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--gpu-compile-commands", type=Path)
    options, unittest_args = parser.parse_known_args()
    GpuTargetTests.compile_commands = options.gpu_compile_commands
    unittest.main(argv=[sys.argv[0], *unittest_args])
