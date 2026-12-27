"""The Windows ARM64 record spells its processor arm64, in every place that names one."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

MIRROR = Path(__file__).resolve().parent
sys.path.insert(0, str(MIRROR))
import platform_closures as pc  # noqa: E402

KEY = "windows-arm64"


class WindowsArm64ProcessorTest(unittest.TestCase):
    """Runs on a copy of the committed record, with its digests renewed after each edit."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        shutil.copytree(MIRROR.parents[1] / pc.ROOT / KEY, self.repo / pc.ROOT / KEY)
        (self.repo / pc.INDEX).write_text(json.dumps({
            "schema": pc.INDEX_SCHEMA, "platforms": {KEY: f"{pc.ROOT}/{KEY}/record.json"}}), encoding="utf-8")

    def rewrite(self, edit_manifest=lambda closure: None, edit_record=lambda record: None) -> None:
        path = self.repo / pc.ROOT / KEY / "record.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        for unit in record["units"]:
            manifest = self.repo / unit["closure_manifest"]
            closure = json.loads(manifest.read_text(encoding="utf-8"))
            edit_manifest(closure)
            manifest.write_text(json.dumps(closure), encoding="utf-8")
            unit["closure_sha256"] = pc.sha256_file(manifest)
            record["configure"]["options_sha256"] = pc.options_sha256(closure["configure"]["options"])
        record["export"]["manifest_sha256"] = pc.manifest_binding_sha256(
            record["export"]["artifact_sha256"], record["units"])
        edit_record(record)
        path.write_text(json.dumps(record), encoding="utf-8")

    def test_the_committed_record_and_its_manifests_load(self) -> None:
        record, closures = pc.load_record(self.repo, KEY)
        self.assertEqual(record["configure"]["identity"]["processor"], "arm64")
        self.assertEqual(len(closures), len(record["units"]))

    def test_a_rewritten_record_still_loads(self) -> None:
        # Control: the renewed digests are right, so the refusals below are about the processor.
        self.rewrite()
        pc.load_record(self.repo, KEY)

    def test_uppercase_in_the_configure_options_is_refused(self) -> None:
        self.rewrite(lambda closure: closure["configure"]["options"].update(CMAKE_SYSTEM_PROCESSOR="ARM64"))
        with self.assertRaisesRegex(pc.RecordError, "configure options target processor 'ARM64', but windows-arm64"):
            pc.load_record(self.repo, KEY)

    def test_uppercase_in_a_manifest_identity_is_refused(self) -> None:
        self.rewrite(lambda closure: closure["configure"]["identity"].update(processor="ARM64"))
        with self.assertRaisesRegex(pc.RecordError, r"(?<!record)\.json: .* configure identity is Windows ARM64"):
            pc.load_record(self.repo, KEY)

    def test_uppercase_in_the_record_identity_is_refused(self) -> None:
        self.rewrite(edit_record=lambda record: record["configure"]["identity"].update(processor="ARM64"))
        with self.assertRaisesRegex(pc.RecordError, r"record\.json: .* configure identity is Windows ARM64"):
            pc.load_record(self.repo, KEY)


if __name__ == "__main__":
    unittest.main()
