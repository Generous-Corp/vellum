from __future__ import annotations
import json
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_latest_validation as validation

class ReleaseLatestValidation(unittest.TestCase):
    def write(self, directory: Path, name: str, value: str) -> Path:
        path = directory / name
        path.write_text(value)
        return path

    def row(self, **kwargs):
        row = {"id": 1, "tag_name": "v1.2.3", "draft": False,
               "prerelease": False, "published_at": "2026-12-20T00:00:00Z"}
        row.update(kwargs)
        return row

    def test_rejects_non_timestamp_publication_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self.write(Path(temp), "releases.json", json.dumps([self.row(published_at="soon")]))
            with self.assertRaisesRegex(ValueError, "publication metadata"):
                validation.rows(path)

    def test_rejects_duplicate_json_members(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self.write(Path(temp), "releases.json",
                              '[{"id":1,"id":2,"tag_name":"v1.2.3","draft":false,"prerelease":false,"published_at":"2026-12-20T00:00:00Z"}]')
            with self.assertRaisesRegex(ValueError, "duplicate JSON member"):
                validation.rows(path)

    def test_recovery_requires_live_tag_and_retirement_record(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            release = self.write(root, "release.json", json.dumps(self.row()))
            retired = self.write(root, "retired.json", json.dumps({"schema": "vellum.retired-release-tags.v1",
                                                                     "tags": [{"tag": "v1.2.3"}]}))
            with self.assertRaisesRegex(ValueError, "retired"):
                validation.validate_recovery(release, 1, "v1.2.3", retired)
            with self.assertRaisesRegex(ValueError, "wrong release tag"):
                validation.validate_recovery(release, 1, "v9.9.9", None)

if __name__ == "__main__":
    unittest.main()
