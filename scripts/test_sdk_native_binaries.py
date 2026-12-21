#!/usr/bin/env python3
"""Every native byte a Linux or Windows SDK archives passes the target's checks."""

from __future__ import annotations

import hashlib
from pathlib import Path
import struct
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import sdk_native_binaries as native  # noqa: E402
from test_build_sdk_artifact import COMMIT, make_elf, make_pe, write  # noqa: E402


def signed(data: bytes) -> bytes:
    """The image with a security directory, as an Authenticode-signed file carries."""
    data = bytearray(data)
    struct.pack_into("<II", data, 0x58 + 112 + 4 * 8, 0x300, 0x100)
    return bytes(data)


def listed(*paths: Path, root: Path) -> dict[str, str]:
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in paths}


class SignedVendorImagesPassTheTargetChecks(unittest.TestCase):
    def test_a_matching_digest_does_not_admit_another_machine(self):
        for target, relative, data in (
            ("windows-x64", "bin/vendor.dll", signed(make_pe(machine=0xAA64))),
            ("linux-x64", "lib/libvendor.so", make_elf(machine=183)),
        ):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as text:
                tree = Path(text)
                vendor = write(tree, relative, data)
                with self.assertRaisesRegex(native.ArtifactError, f"not built for {target}"):
                    native.normalize_native_binaries(tree, COMMIT, target, listed(vendor, root=tree))

    def test_a_matching_digest_does_not_admit_a_malformed_image(self):
        data = bytearray(signed(make_pe()))
        struct.pack_into("<H", data, 0x58, 0x10B)  # PE32, not PE32+
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            vendor = write(tree, "bin/vendor.dll", bytes(data))
            with self.assertRaisesRegex(native.ArtifactError, "PE32\\+"):
                native.normalize_native_binaries(tree, COMMIT, "windows-x64", listed(vendor, root=tree))

    def test_a_matching_digest_does_not_admit_another_platforms_format(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            vendor = write(tree, "bin/vendor.so", make_elf())
            with self.assertRaisesRegex(native.ArtifactError, "carries an ELF file"):
                native.normalize_native_binaries(tree, COMMIT, "windows-x64", listed(vendor, root=tree))

    def test_a_listed_path_that_is_no_native_image_is_refused(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            vendor = write(tree, "bin/vendor.dll", b"not an image\n")
            with self.assertRaisesRegex(native.ArtifactError, "not an ELF or PE image"):
                native.normalize_native_binaries(tree, COMMIT, "windows-x64", listed(vendor, root=tree))

    def test_a_listed_image_for_the_target_is_kept_verbatim(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            vendor = write(tree, "bin/vendor.dll", signed(make_pe()))
            own = write(tree, "bin/vellum-gpu.dll", make_pe())
            self.assertEqual(native.normalize_native_binaries(tree, COMMIT, "windows-x64",
                                                              listed(vendor, root=tree)),
                             ["bin/vellum-gpu.dll"])
            self.assertEqual(vendor.read_bytes(), signed(make_pe()))
            self.assertNotEqual(own.read_bytes(), make_pe())


class SymlinksTheCopyFollows(unittest.TestCase):
    def test_a_link_to_a_file_inside_the_tree_is_read_under_its_own_path(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            write(tree, "lib/libvellum-gpu.so.1.2", make_elf())
            (tree / "lib/libvellum-gpu.so.1").symlink_to("libvellum-gpu.so.1.2")
            (tree / "share").mkdir()
            (tree / "share/libs").symlink_to("../lib", target_is_directory=True)
            self.assertEqual(native.normalize_native_binaries(tree, COMMIT, "linux-x64", {}),
                             ["lib/libvellum-gpu.so.1.2"])

    def test_a_link_out_of_the_tree_is_refused(self):
        with tempfile.TemporaryDirectory() as outside_text, tempfile.TemporaryDirectory() as text:
            outside = write(Path(outside_text), "libforeign.so", make_elf(machine=183))
            tree = Path(text)
            (tree / "lib").mkdir()
            (tree / "lib/libforeign.so").symlink_to(outside)
            with self.assertRaisesRegex(native.ArtifactError, "symlink out of the tree: lib/libforeign.so"):
                native.normalize_native_binaries(tree, COMMIT, "linux-x64", {})
            (tree / "lib/libforeign.so").unlink()
            (tree / "lib/escape").symlink_to(Path(outside_text), target_is_directory=True)
            with self.assertRaisesRegex(native.ArtifactError, "symlink out of the tree: lib/escape"):
                native.normalize_native_binaries(tree, COMMIT, "linux-x64", {})

    def test_a_broken_link_is_refused(self):
        with tempfile.TemporaryDirectory() as text:
            tree = Path(text)
            (tree / "bin").mkdir()
            (tree / "bin/vellum-gpu.dll").symlink_to("missing.dll")
            with self.assertRaisesRegex(native.ArtifactError, "broken symlink: bin/vellum-gpu.dll"):
                native.normalize_native_binaries(tree, COMMIT, "windows-x64", {})


if __name__ == "__main__":
    unittest.main()
