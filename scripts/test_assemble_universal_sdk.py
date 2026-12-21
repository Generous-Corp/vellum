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
import sdk_release_matrix as matrix
import validate_installed_sdk as installed_validator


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
        archive(self.arm / "vellum-sdk-1.2.3-darwin-arm64.tar.gz", arm_files)
        archive(self.intel / "vellum-sdk-1.2.3-darwin-x64.tar.gz", intel_files)

    def test_assembles_published_sdk_and_records_digest_contract(self):
        self.write_inputs()
        with mock.patch.dict(os.environ, self.env):
            result = assembler.assemble(self.arm, self.intel, self.out, "1.2.3")
        self.assertEqual(len(result["source_archives"]), 1)
        self.assertTrue((self.out / "vellum-sdk-1.2.3-darwin-universal.tar.gz").is_file())
        record = json.loads((self.out / "universal-assembly-verification.json").read_text())
        name = "vellum-sdk-1.2.3-darwin-universal.tar.gz"
        self.assertEqual(record["source_digests"]["darwin-arm64"][name],
                         assembler.digest(self.arm / "vellum-sdk-1.2.3-darwin-arm64.tar.gz"))
        self.assertEqual(record["archives"][name]["sha256"], assembler.digest(self.out / name))

    def test_missing_intel_sdk_slice_fails(self):
        self.write_inputs()
        (self.intel / "vellum-sdk-1.2.3-darwin-x64.tar.gz").unlink()
        with mock.patch.dict(os.environ, self.env), self.assertRaisesRegex(ValueError, "requires both verified"):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3")

    def test_slice_set_mismatch_fails(self):
        self.write_inputs(intel_files={"include/a.h": b"same", "lib/extra.dylib": b"x"})
        with mock.patch.dict(os.environ, self.env), self.assertRaisesRegex(ValueError, "file set differs"):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3")

    def test_release_matrix_keeps_assembly_receipt_distinct(self):
        root = self.root
        (root / "trusted").mkdir()
        (root / "gpu" / "darwin-universal").mkdir(parents=True)
        rows = matrix.asset_rows(root, "1.2.3", ["darwin-arm64", "darwin-x64"])
        self.assertIn("vellum-sdk-1.2.3-darwin-universal.tar.gz", rows)
        self.assertIn("universal-assembly-verification.json", rows)
        self.assertNotIn("sdk-verification-darwin-universal.json", rows)
        self.assertEqual(matrix.archives("1.2.3", "darwin-x64"),
                         ("vellum-sdk-1.2.3-darwin-x64.tar.gz",))
        self.assertFalse(matrix.publication_contract("darwin-x64")["companions"])
        self.assertFalse(matrix.publication_contract("darwin-universal")["companions"])
        self.assertNotIn("vellum-gpu-runtime-1.2.3-darwin-universal.tar.gz", rows)

    def test_universal_slice_validation_covers_non_sdk_images(self):
        archive_path = self.root / "universal.tar.gz"
        archive(archive_path, {"lib/provider.dylib": b"\xcf\xfa\xed\xfe universal"})
        completed = mock.Mock(returncode=0, stdout="arm64 x86_64\n")
        with mock.patch.object(installed_validator.shutil, "which", return_value="lipo"), \
             mock.patch.object(installed_validator.subprocess, "run", return_value=completed) as run:
            installed_validator.verify_universal_slices(archive_path, "darwin-universal")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][0], "lipo")

    def test_attested_digest_mismatch_fails(self):
        self.write_inputs()
        record = self.root / "verification.json"
        record.write_text(json.dumps({"sha256": "0" * 64}))
        with mock.patch.dict(os.environ, self.env), self.assertRaisesRegex(ValueError, "attested digest mismatch"):
            assembler.assemble(self.arm, self.intel, self.out, "1.2.3", record, record)


if __name__ == "__main__":
    unittest.main()
