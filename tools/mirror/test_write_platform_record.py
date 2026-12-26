#!/usr/bin/env python3
"""Original ZIP import and successful-run binding controls."""
import copy
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
import zipfile

import write_platform_record as writer


class WriterTest(unittest.TestCase):
    def setUp(self):
        self.temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temporary)
        self.pulp = self.root / "pulp"
        self.pulp.mkdir()
        self.git("init", "-q", "-b", "main")
        exporter = self.pulp / writer.records.EXPORTER
        exporter.parent.mkdir(parents=True)
        exporter.write_text("# fixture exporter\n")
        self.git("add", ".")
        self.git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "Fixture exporter")
        self.sha = self.git("rev-parse", "HEAD")
        self.blob = self.git("rev-parse", f"{self.sha}:{writer.records.EXPORTER}")
        self.git("update-ref", "refs/remotes/origin/main", self.sha)
        self.key = "macos-arm64"
        self.run = "https://github.com/Generous-Corp/pulp/actions/runs/123456789"
        self.lock = {"platforms": {self.key: {"asset": "skia-build-mac-universal-gpu-release.zip",
                     "release": "chrome/m161-attested.3", "sha256": "c" * 64}},
                     "sources": {"skia": "a" * 40, "dawn": "b" * 40}}
        (self.root / "gpu-runtime").mkdir()
        (self.root / "gpu-runtime/renderer-lock.json").write_text(json.dumps(self.lock))
        self.meta = {"platform": self.key, "pulp_sha": self.sha,
                     "renderer_asset_name": self.lock["platforms"][self.key]["asset"],
                     "runner_image": {"name": "macos-15", "version": "1"},
                     "candidate_toolchain": {"release_tag": "chrome/m161-attested.3",
                        "renderer_asset_sha256": "c" * 64, "skia_commit": "a" * 40, "built_dawn": "b" * 40}}
        self.closure = {"schema": "pulp.vellum.closure.v1", "targets": [], "configure": {
            "identity": {"system": "Darwin", "processor": "arm64", "build_type": "Release",
                         "gpu": True, "skia": True},
            "options": {"CMAKE_SYSTEM_NAME": "Darwin", "CMAKE_SYSTEM_PROCESSOR": "arm64",
                        "CMAKE_BUILD_TYPE": "Release", "PULP_ENABLE_GPU": "ON", "PULP_HAS_SKIA": "ON"}}}
        path = Path(writer.__file__).resolve().parents[1] / "provenance/verify_extraction.py"
        spec = importlib.util.spec_from_file_location("verify_extraction", path)
        self.verifier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.verifier)
        self.output = self.root / "output"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.pulp), *args], text=True).strip()

    def archive(self, extra=False):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as bundle:
            bundle.writestr("export.json", json.dumps(self.meta))
            for unit in writer.UNITS:
                bundle.writestr(f"{unit}.json", json.dumps(self.closure))
            if extra:
                bundle.writestr("unexpected.json", "{}")
        return stream.getvalue()

    def stage(self, archive=None, run_change=None, downloaded=None, comparison={"status": "ahead"}):
        archive = archive or self.archive()
        run = {"id": 123456789, "head_sha": self.sha, "status": "completed", "conclusion": "success",
               "repository": {"full_name": "Generous-Corp/pulp"},
               "head_repository": {"full_name": "Generous-Corp/pulp"},
               "path": ".github/workflows/vellum-platform-closure.yml"}
        run.update(run_change or {})
        listing = {"total_count": 1, "artifacts": [{"id": 42, "name": f"vellum-closure-{self.key}",
                   "expired": False, "workflow_run": {"id": 123456789}}]}
        def gh_api(path):
            responses = {
                f"repos/Generous-Corp/pulp/compare/{self.sha}...main": comparison,
                f"repos/Generous-Corp/pulp/contents/{writer.records.EXPORTER}?ref={self.sha}":
                    {"type": "file", "path": writer.records.EXPORTER, "sha": self.blob},
                "repos/Generous-Corp/pulp/actions/runs/123456789": run,
                "repos/Generous-Corp/pulp/actions/runs/123456789/artifacts?per_page=100": listing,
            }
            return responses[path]
        with mock.patch.object(writer, "load_verifier", return_value=self.verifier), \
             mock.patch.object(self.verifier, "gh_api", side_effect=gh_api), \
             mock.patch.object(self.verifier, "gh_download", return_value=downloaded or archive):
            return writer.stage(self.root, self.pulp, self.key, self.run, archive, self.output)

    def test_original_zip_is_authenticated_and_staged_without_editing_checkout(self):
        archive = self.archive()
        output = self.stage(archive)
        record, _ = writer.records.load_record(output, self.key)
        self.assertEqual(record["pulp_sha"], self.sha)
        writer.records.verify_export_artifact(output, self.key, record, archive)
        self.assertFalse((self.root / writer.records.INDEX).exists())
        with self.assertRaisesRegex(writer.records.RecordError, "output must not exist"):
            self.stage()

    def test_wrong_run_or_download_digest_never_publishes(self):
        for change in ({"head_sha": "f" * 40}, {"id": 1}, {"conclusion": "failure"}):
            with self.subTest(change=change), self.assertRaisesRegex(writer.records.RecordError, "successful"):
                self.stage(run_change=change)
            self.assertFalse(self.output.exists())
        with self.assertRaisesRegex(writer.records.RecordError, "digest differs"):
            self.stage(downloaded=b"different original ZIP")
        self.assertFalse(self.output.exists())
        self.stage()

    def test_wrong_renderer_and_unexpected_zip_member_are_refused(self):
        original = copy.deepcopy(self.meta)
        self.meta["candidate_toolchain"]["skia_commit"] = "f" * 40
        with self.assertRaisesRegex(writer.records.RecordError, "does not match the lock"):
            self.stage()
        self.meta = original
        with self.assertRaisesRegex(writer.records.RecordError, "unexpected ZIP members"):
            self.stage(self.archive(extra=True))
        self.assertFalse(self.output.exists())
        self.stage()

    def test_local_exporter_contents_cannot_change_the_canonical_blob_pin(self):
        exporter = self.pulp / writer.records.EXPORTER
        exporter.write_text("# locally replaced exporter\n")
        output = self.stage()
        record, _ = writer.records.load_record(output, self.key)
        self.assertEqual(record["tool"]["pulp_blob"], self.blob)

    def test_oversized_archive_is_rejected_before_authentication(self):
        with mock.patch.object(writer, "load_verifier") as load_verifier:
            with self.assertRaisesRegex(writer.records.RecordError, "size limit"):
                writer.stage(self.root, self.pulp, self.key, self.run,
                             b"x" * (writer.records.MAX_ARCHIVE_BYTES + 1), self.output)
        load_verifier.assert_not_called()

    def test_oversized_member_is_rejected_before_publication(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as bundle:
            bundle.writestr("export.json", json.dumps(self.meta))
            bundle.writestr("foundation.json", b"x" * (writer.records.MAX_MEMBER_BYTES + 1))
            for unit in writer.UNITS:
                if unit != "foundation":
                    bundle.writestr(f"{unit}.json", json.dumps(self.closure))
        with self.assertRaisesRegex(writer.records.RecordError, "member size limit"):
            self.stage(archive=stream.getvalue())
        self.assertFalse(self.output.exists())

    def test_local_main_cannot_override_authenticated_ancestry(self):
        self.git("merge-base", "--is-ancestor", self.sha, "origin/main")
        for comparison in ({"status": "diverged"}, {"status": "behind"},
                           {"status": "unknown"}, {}, None, [], {"status": []}):
            with self.subTest(comparison=comparison):
                with self.assertRaisesRegex(writer.records.RecordError, "authenticated Generous-Corp/pulp main"):
                    self.stage(comparison=comparison)
                self.assertFalse(self.output.exists())

    def test_authenticated_main_does_not_require_a_local_remote_ref(self):
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.stage(comparison={"status": "identical"})


if __name__ == "__main__":
    unittest.main()
