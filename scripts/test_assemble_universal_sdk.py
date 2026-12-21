import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest import mock
import gzip
import io
import tarfile

import assemble_universal_sdk as assembler


def archive(path: Path, files: dict[str, bytes]) -> None:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as handle:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            info.uid = info.gid = 0
            handle.addfile(info, io.BytesIO(data))
    with path.open("wb") as output, gzip.GzipFile(fileobj=output, mode="wb", filename="", mtime=0) as zipped:
        zipped.write(raw.getvalue())


class UniversalAssemblyTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.arm = self.root / "arm"
        self.intel = self.root / "intel"
        self.out = self.root / "out"
        self.arm.mkdir()
        self.intel.mkdir()
        self.fake_lipo = self.root / "lipo"
        self.fake_lipo.write_text("#!/bin/sh\ncat \"$2\" \"$3\" > \"$5\"\n")
        self.fake_lipo.chmod(self.fake_lipo.stat().st_mode | stat.S_IEXEC)
        self.env = dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}")

    def tearDown(self):
        self.temp.cleanup()

    def write_inputs(self, arm_files=None, intel_files=None):
        arm_files = arm_files or {"include/a.h": b"same", "lib/a.dylib": b"\xcf\xfa\xed\xfe arm"}
        intel_files = intel_files or {"include/a.h": b"same", "lib/a.dylib": b"\xcf\xfa\xed\xfe intel"}
        for kind in assembler.ARCHIVES:
            archive(self.arm / f"{kind}-1.2.3-darwin-arm64.tar.gz", arm_files)
            archive(self.intel / f"{kind}-1.2.3-darwin-x64.tar.gz", intel_files)

    def test_assembles_all_three_archives_and_records_digests(self):
        self.write_inputs()
        with mock.patch.dict(os.environ, self.env):
            result = assembler.assemble(self.arm, self.intel, self.out, "1.2.3")
        self.assertEqual(len(result["source_archives"]), 3)
        self.assertTrue((self.out / "vellum-sdk-1.2.3-darwin-universal.tar.gz").is_file())
        record = json.loads((self.out / "universal-assembly-verification.json").read_text())
        self.assertEqual(record["source_digests"]["darwin-arm64"]["vellum-sdk-1.2.3-darwin-universal.tar.gz"],
                         assembler.digest(self.arm / "vellum-sdk-1.2.3-darwin-arm64.tar.gz"))

    def test_missing_slice_fails(self):
        self.write_inputs()
        (self.intel / "vellum-rmlui-sdk-1.2.3-darwin-x64.tar.gz").unlink()
        with mock.patch.dict(os.environ, self.env), self.assertRaisesRegex(ValueError, "requires both verified"):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3")

    def test_slice_set_mismatch_fails(self):
        self.write_inputs(intel_files={"include/a.h": b"same", "lib/extra.dylib": b"x"})
        with mock.patch.dict(os.environ, self.env), self.assertRaisesRegex(ValueError, "file set differs"):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3")

    def test_attested_digest_mismatch_fails(self):
        self.write_inputs()
        record = self.root / "verification.json"
        record.write_text(json.dumps({"sha256": "0" * 64}))
        with mock.patch.dict(os.environ, self.env), self.assertRaisesRegex(ValueError, "attested digest mismatch"):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3", record, record)


if __name__ == "__main__":
    unittest.main()
