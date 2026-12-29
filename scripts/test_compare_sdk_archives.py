#!/usr/bin/env python3
"""compare_sdk_archives.py names each kind of archive difference."""

from __future__ import annotations

import gzip
import importlib.util
import io
import random
import struct
import warnings
import tarfile
import tempfile
import unittest
from pathlib import Path
import zipfile

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("compare_sdk_archives", HERE / "compare_sdk_archives.py")
assert spec and spec.loader
compare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compare)


def write_archive(path: Path, members: list[dict], gzip_mtime: int = 0,
                  level: int = 9, end_padding: bytes = b"") -> None:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as handle:
        for spec_ in members:
            info = tarfile.TarInfo(spec_["name"])
            data = spec_.get("data", b"")
            info.type = spec_.get("type", tarfile.REGTYPE)
            info.linkname = spec_.get("linkname", "")
            info.uname = spec_.get("uname", "")
            if info.type != tarfile.REGTYPE:
                data = b""
            info.size = len(data)
            info.mode = spec_.get("mode", 0o644)
            info.mtime = spec_.get("mtime", 0)
            info.uid = spec_.get("uid", 0)
            info.gid = spec_.get("gid", 0)
            handle.addfile(info, io.BytesIO(data))
    with open(path, "wb") as out, gzip.GzipFile(
        fileobj=out, mode="wb", mtime=gzip_mtime, filename="", compresslevel=level
    ) as zipped:
        zipped.write(raw.getvalue() + end_padding)


BASE = [{"name": "a.txt", "data": b"one"}, {"name": "b.txt", "data": b"two"}]


class CompareSdkArchivesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.first = self.root / "first.tar.gz"
        self.second = self.root / "second.tar.gz"
        write_archive(self.first, BASE)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def diff(self, members: list[dict], gzip_mtime: int = 0) -> list[str]:
        write_archive(self.second, members, gzip_mtime)
        return compare.differences(self.first, self.second)

    def test_identical_archives_pass(self) -> None:
        write_archive(self.second, BASE)
        self.assertEqual(compare.main(["x", str(self.first), str(self.second)]), 0)

    def test_member_mtime_is_named(self) -> None:
        found = self.diff([{**BASE[0], "mtime": 5}, BASE[1]])
        self.assertEqual(found, ["a.txt: mtime 0 != 5"])

    def test_owner_ids_are_named(self) -> None:
        found = self.diff([BASE[0], {**BASE[1], "uid": 501, "gid": 20}])
        self.assertEqual(found, ["b.txt: uid 0 != 501, gid 0 != 20"])

    def test_content_is_named(self) -> None:
        found = self.diff([{**BASE[0], "data": b"uno"}, BASE[1]])
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith("a.txt: sha256 "))

    def test_member_order_is_named(self) -> None:
        self.assertEqual(self.diff([BASE[1], BASE[0]]), ["member order differs"])

    def test_gzip_header_is_named(self) -> None:
        found = self.diff(BASE, gzip_mtime=1234)
        self.assertEqual(len(found), 1)
        self.assertIn("gzip header", found[0])
        self.assertIn("'mtime': 1234", found[0])

    def test_added_member_is_named(self) -> None:
        self.assertEqual(self.diff([*BASE, {"name": "c.txt"}]), ["c.txt: only in second"])

    def test_link_type_and_owner_name_are_named(self) -> None:
        link = {"name": "c", "type": tarfile.SYMTYPE, "linkname": "a.txt"}
        write_archive(self.first, [*BASE, link])
        self.assertEqual(self.diff([*BASE, {**link, "linkname": "b.txt"}]), ["c: linkname 'a.txt' != 'b.txt'"])
        found = self.diff([*BASE, {"name": "c", "data": b"a.txt"}])
        self.assertEqual(len(found), 1)
        self.assertIn("type b'2' != b'0'", found[0])
        found = self.diff([*BASE, {**link, "uname": "builder"}])
        self.assertEqual(found, ["c: uname '' != 'builder'"])

    def test_only_the_compressed_bytes_differ(self) -> None:
        # gzip levels 2 through 8 share one header (XFL 0) but deflate
        # differently, so only the compressed bytes can tell them apart.
        rng = random.Random(7)
        words = [bytes(rng.choice(b"abcdefgh") for _ in range(rng.randint(2, 7))) for _ in range(400)]
        members = [{"name": "text.txt", "data": b" ".join(rng.choice(words) for _ in range(20000))}]
        write_archive(self.first, members, level=2)
        write_archive(self.second, members, level=8)
        self.assertNotEqual(self.first.read_bytes(), self.second.read_bytes())
        self.assertEqual(compare.differences(self.first, self.second),
                         ["the tar streams are equal; only the compressed bytes differ"])
        self.assertEqual(compare.main(["x", str(self.first), str(self.second)]), 1)

    def test_tar_streams_that_differ_beyond_their_members(self) -> None:
        write_archive(self.second, BASE, end_padding=b"\0" * 512)
        self.assertEqual(compare.differences(self.first, self.second),
                         ["every tar header and member is equal; the uncompressed tar streams differ"])
        self.assertEqual(compare.main(["x", str(self.first), str(self.second)]), 1)

    def test_an_unreadable_archive_is_named(self) -> None:
        self.second.write_bytes(b"not a gzip archive")
        found = compare.differences(self.first, self.second)
        self.assertTrue(any(line.startswith("cannot read both archives") for line in found), found)
        self.assertEqual(compare.main(["x", str(self.first), str(self.second)]), 1)

    def test_provider_zip_names_member_and_macho_offset(self) -> None:
        first = self.root / "first.dSYM.zip"
        second = self.root / "second.dSYM.zip"
        header = b"\xcf\xfa\xed\xfe" + b"\0" * 28
        with zipfile.ZipFile(first, "w") as archive:
            archive.writestr("bundle/Contents/Resources/DWARF/provider", header + b"one")
        with zipfile.ZipFile(second, "w") as archive:
            archive.writestr("bundle/Contents/Resources/DWARF/provider", header + b"two")
        found = compare.differences(first, second)
        self.assertEqual(len(found), 1)
        self.assertIn("bundle/Contents/Resources/DWARF/provider", found[0])
        self.assertIn("offset 32", found[0])
        self.assertIn("first 24:", found[0])
        self.assertIn("second 24:", found[0])

    def test_provider_zip_inventories_empty_directories(self) -> None:
        for names in (([], []), (["empty/"], []), ([], ["empty/"]),
                      (["empty/"], ["empty/"]), (["empty/"], ["empty"])):
            with self.subTest(names=names):
                first, second = self.root / "one.zip", self.root / "two.zip"
                for path, members in zip((first, second), names):
                    with zipfile.ZipFile(path, "w") as archive:
                        for name in members:
                            archive.writestr(name, b"")
                found = compare.differences(first, second)
                if names[0] == names[1]:
                    self.assertEqual(found, ["provider dSYM ZIP members are byte-identical"])
                else:
                    self.assertTrue(any("empty/" in row and "only in" in row for row in found), found)

    def test_provider_zip_rejects_duplicate_directories(self) -> None:
        first, second = self.root / "one.zip", self.root / "two.zip"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(first, "w") as archive:
                archive.writestr("empty/", b"")
                archive.writestr("empty/", b"")
        with zipfile.ZipFile(second, "w"):
            pass
        for one, two in ((first, second), (second, first)):
            self.assertIn("duplicate member 'empty/'", compare.differences(one, two)[0])

    def test_provider_zip_names_load_command_and_section(self) -> None:
        data = bytearray(188)
        struct.pack_into("<I", data, 0, 0xfeedfacf)
        struct.pack_into("<II", data, 16, 1, 152)
        struct.pack_into("<II16s", data, 32, 0x19, 152, b"__DWARF")
        struct.pack_into("<I", data, 96, 1)
        struct.pack_into("<16s16sQQI", data, 104, b"__debug_info", b"__DWARF", 0, 4, 184)
        for offset, location in ((56, "load command 0 (0x19) at offset 32"),
                                 (185, "section __DWARF,__debug_info at offset 184")):
            with self.subTest(offset=offset):
                changed = bytearray(data)
                changed[offset] = 1
                first, second = self.root / "one.zip", self.root / "two.zip"
                for path, payload in ((first, data), (second, changed)):
                    with zipfile.ZipFile(path, "w") as archive:
                        archive.writestr("bundle/DWARF/provider", payload)
                for one, two in ((first, second), (second, first)):
                    found = compare.differences(one, two)
                    self.assertEqual(len(found), 1)
                    self.assertIn(location, found[0])
                    self.assertIn(f"offset {offset};", found[0])

    def test_provider_zip_rejects_symlink(self) -> None:
        first = self.root / "first.dSYM.zip"
        second = self.root / "second.dSYM.zip"
        with zipfile.ZipFile(first, "w") as archive:
            info = zipfile.ZipInfo("bundle/link")
            info.external_attr = 0o120777 << 16
            archive.writestr(info, b"target")
        with zipfile.ZipFile(second, "w") as archive:
            archive.writestr("bundle/file", b"ok")
        found = compare.differences(first, second)
        self.assertTrue(found[0].startswith("cannot read both provider dSYM ZIPs: ZIP contains symlink"))

if __name__ == "__main__":
    unittest.main()
