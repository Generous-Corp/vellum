#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.append(str(Path(__file__).resolve().parent))

from git_test_environment import run_git
from verify_import_receipts import ReceiptError, _rows, validate_format, validate_history

ROOT = Path(__file__).resolve().parents[2]


class ImportReceiptTests(unittest.TestCase):
    def test_provenance_workflow_does_not_skip_history_verification(self) -> None:
        workflow = (ROOT / ".github/workflows/provenance.yml").read_text(encoding="utf-8")
        self.assertIn(
            'python3 -I tools/provenance/verify_import_receipts.py \\\n            ${MIRROR_PULP_ROOT:+--pulp-root "$MIRROR_PULP_ROOT"}',
            workflow,
        )
        self.assertNotIn('if [ -n "$MIRROR_PULP_ROOT" ]; then', workflow)

    def test_repository_receipts_are_format_valid(self) -> None:
        validate_format()

    def test_blob_id_is_rejected(self) -> None:
        record = json.loads((ROOT / "provenance/importers/generate-js.json").read_text())
        record["files"][0]["pulp_sha256"] = "a" * 40
        with self.assertRaisesRegex(ReceiptError, "64 lowercase"):
            _rows(record)

    def test_missing_and_empty_files_are_rejected(self) -> None:
        base = {"schema": "vellum.importer-origin.v1", "origin_commit": "a" * 40}
        for files in (None, []):
            record = dict(base)
            if files is not None:
                record["files"] = files
            with self.subTest(files=files), self.assertRaisesRegex(ReceiptError, "nonempty files"):
                _rows(record)

    def test_declared_paths_require_exact_digest_coverage(self) -> None:
        record = {
            "schema": "vellum.importer-provenance.v1",
            "pulp_commit": "a" * 40,
            "pulp_paths": ["one.cpp", "two.cpp"],
            "files": [{"pulp_path": "one.cpp", "pulp_sha256": "0" * 64}],
        }
        with self.assertRaisesRegex(ReceiptError, "cover pulp_paths exactly once"):
            _rows(record)

    def test_per_file_source_commit_is_honoured(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            run_git(repo, "init", "-q")
            source = repo / "source.cpp"
            source.write_bytes(b"first\n")
            run_git(repo, "add", "source.cpp")
            run_git(repo, "commit", "-qm", "first")
            first = run_git(repo, "rev-parse", "HEAD").strip()
            source.write_bytes(b"second\n")
            run_git(repo, "add", "source.cpp")
            run_git(repo, "commit", "-qm", "second")
            second = run_git(repo, "rev-parse", "HEAD").strip()
            record = {"schema": "vellum.importer-origin.v1", "origin_commit": first, "files": [{"pulp_path": "source.cpp", "source_commit": second, "pulp_sha256": hashlib.sha256(b"second\n").hexdigest()}]}
            with tempfile.TemporaryDirectory() as records:
                path = Path(records) / "receipt.json"
                path.write_text(json.dumps(record))
                validate_history(Path(records), repo)

    def test_missing_history_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as records:
            path = Path(records) / "receipt.json"
            path.write_text(json.dumps({"schema": "vellum.importer-origin.v1", "origin_commit": "a" * 40, "files": [{"pulp_path": "source.cpp", "pulp_sha256": "0" * 64}]}))
            with self.assertRaisesRegex(ReceiptError, "history is required"):
                validate_history(Path(records))

    def test_wrong_digest_is_rejected_against_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            run_git(repo, "init", "-q")
            source = repo / "source.cpp"
            source.write_bytes(b"correct\n")
            run_git(repo, "add", "source.cpp")
            run_git(repo, "commit", "-qm", "source")
            commit = run_git(repo, "rev-parse", "HEAD").strip()
            record = {"schema": "vellum.importer-origin.v1", "origin_commit": commit, "files": [{"pulp_path": "source.cpp", "pulp_sha256": "0" * 64}]}
            with tempfile.TemporaryDirectory() as records:
                path = Path(records) / "receipt.json"
                path.write_text(json.dumps(record))
                with self.assertRaisesRegex(ReceiptError, "receipt says"):
                    validate_history(Path(records), repo)

    def test_missing_path_is_rejected_against_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            run_git(repo, "init", "-q")
            (repo / "present").write_bytes(b"present")
            run_git(repo, "add", "present")
            run_git(repo, "commit", "-qm", "source")
            commit = run_git(repo, "rev-parse", "HEAD").strip()
            record = {"schema": "vellum.importer-origin.v1", "origin_commit": commit, "files": [{"pulp_path": "missing", "pulp_sha256": "0" * 64}]}
            with tempfile.TemporaryDirectory() as records:
                path = Path(records) / "receipt.json"
                path.write_text(json.dumps(record))
                with self.assertRaisesRegex(ReceiptError, "missing"):
                    validate_history(Path(records), repo)


if __name__ == "__main__":
    unittest.main()
