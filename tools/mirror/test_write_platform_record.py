"""The record writer reproduces a committed record from its export, and refuses any other export untouched."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("write_platform_record", HERE / "write_platform_record.py")
writer = importlib.util.module_from_spec(spec)
sys.modules.setdefault("write_platform_record", writer)
spec.loader.exec_module(writer)

KEY = "linux-x64"
PLATFORMS = "provenance/framework/platforms"


class WritePlatformRecordTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "vellum"
        self.zip = Path(temporary.name) / "export.zip"
        shutil.copytree(HERE.parents[1] / PLATFORMS / KEY, self.root / PLATFORMS / KEY)
        self.record_path = self.root / PLATFORMS / KEY / "record.json"
        self.record = json.loads(self.record_path.read_text(encoding="utf-8"))
        self.write_index({KEY: f"{PLATFORMS}/{KEY}/record.json"})
        asset = self.record["renderer_asset"]
        self.lock = {"asset": asset["name"], "sha256": asset["sha256"]}
        (self.root / "gpu-runtime").mkdir()
        (self.root / "gpu-runtime/renderer-lock.json").write_text(
            json.dumps({"platforms": {KEY: self.lock}}), encoding="utf-8")
        self.export = {
            "platform": KEY, "pulp_sha": self.record["pulp_sha"], "runner_image": self.record["runner_image"],
            "renderer_asset_name": asset["name"], "candidate_toolchain": {"renderer_asset_sha256": asset["sha256"]}}
        self.members = {f"{unit['name']}.json": (self.root / unit["closure_manifest"]).read_bytes()
                        for unit in self.record["units"]}

    def write_index(self, platforms: dict[str, str]) -> None:
        (self.root / PLATFORMS / "index.json").write_text(json.dumps(
            {"schema": "vellum.framework-platform-index.v1", "platforms": platforms}), encoding="utf-8")

    def tree(self) -> dict[str, bytes]:
        return {str(path.relative_to(self.root)): path.read_bytes()
                for path in sorted(self.root.rglob("*")) if path.is_file()}

    def write(self, **options: str) -> tuple[int, str]:
        with zipfile.ZipFile(self.zip, "w") as bundle:
            bundle.writestr("export.json", json.dumps(self.export))
            for name, data in self.members.items():
                bundle.writestr(name, data)
        arguments = {"root": str(self.root), "platform": KEY, "pulp-sha": self.record["pulp_sha"], "run-id": "4242",
                     "exporter-blob": self.record["tool"]["pulp_blob"], "export-zip": str(self.zip), **options}
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
            status = writer.main([f"--{name}={value}" for name, value in arguments.items()])
        return status, errors.getvalue()

    def assert_refused(self, message: str, **options: str) -> None:
        before = self.tree()
        status, errors = self.write(**options)
        self.assertEqual(status, 1)
        self.assertIn(message, errors)
        self.assertEqual(self.tree(), before)

    def test_the_committed_record_is_reproduced_from_its_export(self) -> None:
        before = self.tree()
        shutil.rmtree(self.root / PLATFORMS / KEY)
        self.write_index({})
        self.assertEqual(self.write(), (0, ""))
        after = self.tree()
        written = json.loads(after.pop(f"{PLATFORMS}/{KEY}/record.json"))
        before.pop(f"{PLATFORMS}/{KEY}/record.json")
        self.assertEqual(json.loads(after.pop(f"{PLATFORMS}/index.json")),
                         json.loads(before.pop(f"{PLATFORMS}/index.json")))
        self.assertEqual(after, before)
        # The ZIP here is rebuilt, so only the export's own identity differs.
        self.assertEqual(written.pop("export")["run_url"], "https://github.com/Generous-Corp/pulp/actions/runs/4242")
        self.record.pop("export")
        self.assertEqual(written, self.record)

    def test_an_export_of_another_commit_is_refused(self) -> None:
        self.assert_refused("the export is of Pulp", **{"pulp-sha": "c" * 40})

    def test_an_export_of_another_platform_is_refused(self) -> None:
        self.export["platform"] = "linux-arm64"
        self.assert_refused("the export is for linux-arm64")

    def test_another_renderer_than_the_locks_is_refused(self) -> None:
        for toolchain in ({"renderer_asset_sha256": "0" * 64}, None):
            with self.subTest(toolchain=toolchain):
                self.export["candidate_toolchain"] = toolchain
                self.assert_refused("not the locked")

    def test_a_missing_or_unexpected_member_is_refused(self) -> None:
        dropped = self.members.pop("dataplane.json")
        self.assert_refused("the current record")
        self.members.update({"dataplane.json": dropped, "../escape.json": b"{}"})
        self.assert_refused("unexpected export members")

    def test_a_record_the_checker_rejects_changes_nothing(self) -> None:
        self.assert_refused("git blob", **{"exporter-blob": "not-a-blob"})
        self.members["view-core.json"] = b"{}"
        self.assert_refused("view-core.json")


if __name__ == "__main__":
    unittest.main()
