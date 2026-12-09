#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


PATH = Path(__file__).with_name("docs_sync.py")
SPEC = importlib.util.spec_from_file_location("docs_sync", PATH)
assert SPEC and SPEC.loader
docs_sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(docs_sync)


class Tests(unittest.TestCase):
    def test_repository_readme_is_generated(self) -> None:
        rows = docs_sync.load(docs_sync.SOURCE)
        current = docs_sync.README.read_text(encoding="utf-8")
        self.assertEqual(
            current,
            docs_sync.replace(current, docs_sync.render(rows)),
        )

    def test_stale_generated_table_is_detected(self) -> None:
        current = docs_sync.README.read_text(encoding="utf-8")
        stale = current.replace(
            "| macOS on Apple silicon | shipped |",
            "| macOS on Apple silicon | planned |",
            1,
        )
        self.assertNotEqual(
            stale,
            docs_sync.replace(
                stale,
                docs_sync.render(docs_sync.load(docs_sync.SOURCE)),
            ),
        )

    def test_stale_control_targets_the_generated_table(self) -> None:
        current = docs_sync.README.read_text(encoding="utf-8")
        self.assertIn("| macOS on Apple silicon | shipped |", current)

    def write_rows(self, directory: str, rows: list[dict]) -> Path:
        path = Path(directory) / "status.yaml"
        path.write_text(json.dumps({"schema": docs_sync.SCHEMA, "rows": rows}),
                        encoding="utf-8")
        return path

    @staticmethod
    def row(status: str, evidence: list[str], **fields: str) -> dict:
        return {"id": "test", "label": "Test", "status": status,
                "ships": "fixture", "missing": "fixture", "evidence": evidence,
                **fields}

    def load_row(self, row: dict) -> list[dict]:
        with tempfile.TemporaryDirectory() as directory:
            return docs_sync.load(self.write_rows(directory, [row]))

    # The literals are spelled out so that weakening the rule in docs_sync
    # cannot also remove the case that tests it.
    def test_shipped_or_partial_without_a_check_fails(self) -> None:
        for status in ("shipped", "partial"):
            with self.subTest(status=status):
                with self.assertRaisesRegex(docs_sync.Error, "requires"):
                    self.load_row(self.row(status, []))

    def test_in_progress_without_a_check_says_none_yet(self) -> None:
        rows = self.load_row(self.row("in progress", []))
        self.assertIn("| fixture | fixture | none yet |", docs_sync.render(rows))

    def test_planned_without_a_check_says_none(self) -> None:
        rows = self.load_row(self.row("planned", []))
        self.assertIn("| fixture | fixture | none |", docs_sync.render(rows))

    def test_planned_with_a_check_fails(self) -> None:
        with self.assertRaisesRegex(docs_sync.Error, "cannot name"):
            self.load_row(self.row("planned", ["linux.yml:linux"]))

    def test_check_must_name_a_real_job(self) -> None:
        self.assertEqual(len(self.load_row(self.row("shipped", ["linux.yml:linux"]))), 1)
        for evidence in ("linux.yml:no-such-job", "no-such.yml:linux", "linux"):
            with self.subTest(evidence=evidence):
                with self.assertRaises(docs_sync.Error):
                    self.load_row(self.row("shipped", [evidence]))

    def test_workflow_jobs_accept_yaml_comments(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflows = root / docs_sync.WORKFLOWS
            workflows.mkdir(parents=True)
            for jobs_key in ("jobs:", "jobs: # top-level mapping"):
                with self.subTest(jobs_key=jobs_key):
                    (workflows / "fixture.yml").write_text(
                        f"{jobs_key}\n"
                        "  first:\n"
                        "    runs-on: ubuntu-latest\n"
                        "# a comment between job declarations\n"
                        "  second: # job comment\n"
                        "    runs-on: ubuntu-latest\n",
                        encoding="utf-8",
                    )
                    row = self.row("shipped", ["fixture.yml:second"])
                    self.assertEqual(docs_sync.load(self.write_rows(directory, [row]), root), [row])

    def test_workflow_jobs_accept_runner_and_reusable_declarations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflows = root / docs_sync.WORKFLOWS
            workflows.mkdir(parents=True)
            (workflows / "fixture.yml").write_text(
                "---\n"
                "'jobs': {'normal': {runs-on: ubuntu-latest, steps: [{run: echo ok}]}, "
                '"reusable": {uses: ./.github/workflows/shared.yml}, '
                '"remote": {uses: owner/repo/.github/workflows/shared.yaml@refs/heads/main}, '
                '"expression": {runs-on: "${{ fromJSON(matrix.runner) }}"}, '
                '"sequence": {runs-on: [self-hosted, "${{ matrix.arch }}"]}, '
                '"mapping": {runs-on: {group: gpu, labels: [self-hosted, macOS]}}, '
                '"group-only": {runs-on: {group: "${{ inputs.group }}"}}, '
                '"labels-only": {runs-on: {labels: "${{ inputs.labels }}"}}} # jobs\n'
                "...\n",
                encoding="utf-8",
            )
            row = self.row("shipped", [
                f"fixture.yml:{name}" for name in (
                    "normal", "reusable", "remote", "expression", "sequence",
                    "mapping", "group-only", "labels-only",
                )
            ])
            self.assertEqual(docs_sync.load(self.write_rows(directory, [row]), root), [row])

    def test_workflow_evidence_rejects_invalid_jobs_and_documents(self) -> None:
        valid = "jobs: {fixture: {runs-on: ubuntu-latest}}\n"
        cases = {
            "null job": "jobs: {fixture: null}\n",
            "omitted job value": "jobs:\n  fixture:\n",
            "scalar job": "jobs: {fixture: runner}\n",
            "sequence job": "jobs: {fixture: [runner]}\n",
            "empty job mapping": "jobs: {fixture: {}}\n",
            "non-job mapping": "jobs: {fixture: {name: label only}}\n",
            "null runner": "jobs: {fixture: {runs-on: null}}\n",
            "omitted runner": "jobs:\n  fixture:\n    runs-on:\n",
            "boolean runner": "jobs: {fixture: {runs-on: true}}\n",
            "empty runner": "jobs: {fixture: {runs-on: ''}}\n",
            "null runner label": "jobs: {fixture: {runs-on: [self-hosted, null]}}\n",
            "wrong runner mapping": "jobs: {fixture: {runs-on: {runner: ubuntu-latest}}}\n",
            "empty runner labels": "jobs: {fixture: {runs-on: {labels: []}}}\n",
            "null runner group": "jobs: {fixture: {runs-on: {group: null}}}\n",
            "duplicate runner field": "jobs: {fixture: {runs-on: {group: first, group: second}}}\n",
            "malformed reusable reference": "jobs: {fixture: {uses: invalid}}\n",
            "remote workflow without ref": "jobs: {fixture: {uses: owner/repo/.github/workflows/shared.yml}}\n",
            "local workflow with ref": "jobs: {fixture: {uses: ./.github/workflows/shared.yml@main}}\n",
            "both job kinds": "jobs: {fixture: {runs-on: ubuntu-latest, uses: ./.github/workflows/shared.yml}}\n",
            "invalid job id": "jobs: {fixture: {runs-on: ubuntu-latest}, "
                "9invalid: {runs-on: ubuntu-latest}}\n",
            "non-scalar job id": "jobs: {[fixture]: {runs-on: ubuntu-latest}, "
                "fixture: {runs-on: ubuntu-latest}}\n",
            "duplicate jobs key": valid + "'jobs': {another: {runs-on: ubuntu-latest}}\n",
            "duplicate job id": "jobs: {fixture: {runs-on: ubuntu-latest}, "
                "'fixture': {uses: ./.github/workflows/shared.yml}}\n",
            "duplicate job field": "jobs: {fixture: {runs-on: ubuntu-latest, "
                "'runs-on': macos-latest}}\n",
            "multiple documents": valid + "---\n" + valid,
            "empty trailing document": valid + "---\n",
            "malformed trailing document": valid + "---\njobs: [\n",
            "malformed first document": "jobs: {fixture: [}\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflows = root / docs_sync.WORKFLOWS
            workflows.mkdir(parents=True)
            workflow = workflows / "fixture.yml"
            row = self.row("shipped", ["fixture.yml:fixture"])
            source = self.write_rows(directory, [row])
            workflow.write_text(valid, encoding="utf-8")
            self.assertEqual(docs_sync.load(source, root), [row])
            for name, invalid in cases.items():
                with self.subTest(case=name):
                    workflow.write_text(invalid, encoding="utf-8")
                    with self.assertRaisesRegex(docs_sync.Error, "cannot read jobs in fixture.yml"):
                        docs_sync.load(source, root)

    def test_platform_rows_keep_ci_claims_at_job_scope(self) -> None:
        rows = {row["id"]: row for row in docs_sync.load(docs_sync.SOURCE)}
        self.assertEqual(rows["macos-arm64"]["status"], "shipped")
        for target in ("windows", "linux", "ios", "macos-x86-64", "android"):
            with self.subTest(target=target):
                self.assertEqual(rows[target]["status"], "in progress")
        for target, job in (
            ("windows", "windows.yml:windows"),
            ("linux", "linux.yml:linux"),
            ("android", "android.yml:android-framework-arm64"),
        ):
            with self.subTest(target=target):
                self.assertEqual(rows[target]["ships"], "No published SDK.")
                self.assertEqual(rows[target]["evidence"], [job])

    def test_browser_commands_and_capture_are_capability_dependent(self) -> None:
        rows = {row["id"]: row for row in docs_sync.load(docs_sync.SOURCE)}
        browser = rows["browser-wasm"]
        self.assertTrue(browser["ships"].startswith("With web support in the installed SDK,"))
        self.assertIn("`test` requires Chrome", browser["ships"])
        self.assertIn("`run` gives local serving instructions", browser["ships"])
        self.assertIn("GPU rendering.", browser["missing"])
        self.assertIn("Web capture requires an SDK with a web capture backend and a compatible browser.",
                      browser["missing"])
        guide = (docs_sync.ROOT / "docs/cli/install-artifact.md").read_text()
        self.assertIn("Web capture depends on an SDK that provides a web capture backend", guide)

    def test_check_renders_as_a_link_to_its_workflow(self) -> None:
        rows = self.load_row(self.row("shipped", ["linux.yml:linux"]))
        self.assertIn("[`linux`](.github/workflows/linux.yml)", docs_sync.render(rows))

    def test_cells_with_a_pipe_or_line_break_fail(self) -> None:
        for field in ("label", "ships", "missing"):
            for value in ("a | b", "a\nb"):
                with self.subTest(field=field, value=value):
                    with self.assertRaisesRegex(docs_sync.Error, "pipe or line break"):
                        self.load_row(self.row("planned", [], **{field: value}))

    def test_unknown_status_fails(self) -> None:
        with self.assertRaisesRegex(docs_sync.Error, "status is invalid"):
            self.load_row(self.row("experimental", ["linux.yml:linux"]))

    def test_duplicate_identifier_fails(self) -> None:
        row = {
            "id": "test",
            "label": "Test",
            "status": "planned",
            "ships": "fixture",
            "missing": "fixture",
            "evidence": [],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.yaml"
            path.write_text(json.dumps({
                "schema": docs_sync.SCHEMA,
                "rows": [row, row],
            }), encoding="utf-8")
            with self.assertRaisesRegex(docs_sync.Error, "duplicate"):
                docs_sync.load(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
