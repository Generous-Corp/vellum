#!/usr/bin/env python3
"""Tests for check_android_objects.py, including the controls that must fail."""

import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_android_objects as check  # noqa: E402


def elf_header(machine: int, klass: int = 2, data: int = 1) -> bytes:
    ident = b"\x7fELF" + bytes([klass, data, 1, 0]) + bytes(8)
    return ident + struct.pack("<HH", 1, machine) + bytes(8)


def elf_object(machine: int, comment: bytes = b"") -> bytes:
    """Build a minimal ELF64 object with a section string table and comment."""
    names = b"\0.comment\0.shstrtab\0"
    comment = comment + (b"\0" if comment else b"")
    section_offset = 64 + len(comment) + len(names)
    header = bytearray(elf_header(machine) + bytes(36))
    struct.pack_into("<Q", header, 40, section_offset)
    struct.pack_into("<HHH", header, 58, 64, 3, 2)
    null = bytes(64)
    comment_section = struct.pack("<IIQQQQIIQQ", 1, 1, 0, 0, 64, len(comment), 0, 0, 1, 0)
    names_section = struct.pack("<IIQQQQIIQQ", 10, 3, 0, 0, 64 + len(comment), len(names), 0, 0, 1, 0)
    return bytes(header)[:64] + comment + names + null + comment_section + names_section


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

    def test_host_x86_object_has_no_android_compiler_identity(self) -> None:
        self.assertEqual(check.elf_comment(elf_object(check.EM_X86_64)), b"")
        self.assertNotIn(b"Android", elf_object(check.EM_X86_64))

    def test_android_compiler_identity_is_read_from_comment(self) -> None:
        data = elf_object(check.EM_X86_64, b"Android clang version 18")
        self.assertEqual(check.elf_comment(data), b"Android clang version 18\0")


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
        self.assertIn("Android compiler identity", check.check_objects(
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


if __name__ == "__main__":
    unittest.main()
