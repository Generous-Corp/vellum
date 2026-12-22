#!/usr/bin/env python3
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.append(str(Path(__file__).resolve().parent))

from verify_import_receipts import ReceiptError, _rows, validate_format, validate_history

ROOT = Path(__file__).resolve().parents[2]


class ImportReceiptTests(unittest.TestCase):
    def test_repository_receipts_are_format_valid(self) -> None:
        validate_format()

    def test_blob_id_is_rejected(self) -> None:
        record = json.loads((ROOT / "provenance/importers/generate-js.json").read_text())
        record["files"][0]["pulp_sha256"] = "a" * 40
        with self.assertRaisesRegex(ReceiptError, "64 lowercase"):
            _rows(record)

    def test_per_file_source_commit_is_honoured(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            source = repo / "source.cpp"
            source.write_bytes(b"first\n")
            subprocess.run(["git", "-C", str(repo), "add", "source.cpp"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "first"], check=True)
            first = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            source.write_bytes(b"second\n")
            subprocess.run(["git", "-C", str(repo), "add", "source.cpp"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "second"], check=True)
            second = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            record = {"schema": "vellum.importer-origin.v1", "origin_commit": first, "files": [{"pulp_path": "source.cpp", "source_commit": second, "pulp_sha256": __import__("hashlib").sha256(b"second\n").hexdigest()}]}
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
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            source = repo / "source.cpp"
            source.write_bytes(b"correct\n")
            subprocess.run(["git", "-C", str(repo), "add", "source.cpp"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "source"], check=True)
            commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            record = {"schema": "vellum.importer-origin.v1", "origin_commit": commit, "files": [{"pulp_path": "source.cpp", "pulp_sha256": "0" * 64}]}
            with tempfile.TemporaryDirectory() as records:
                path = Path(records) / "receipt.json"
                path.write_text(json.dumps(record))
                with self.assertRaisesRegex(ReceiptError, "receipt says"):
                    validate_history(Path(records), repo)

    def test_missing_path_is_rejected_against_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "present").write_bytes(b"present")
            subprocess.run(["git", "-C", str(repo), "add", "present"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "source"], check=True)
            commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            record = {"schema": "vellum.importer-origin.v1", "origin_commit": commit, "files": [{"pulp_path": "missing", "pulp_sha256": "0" * 64}]}
            with tempfile.TemporaryDirectory() as records:
                path = Path(records) / "receipt.json"
                path.write_text(json.dumps(record))
                with self.assertRaisesRegex(ReceiptError, "missing"):
                    validate_history(Path(records), repo)


if __name__ == "__main__":
    unittest.main()
