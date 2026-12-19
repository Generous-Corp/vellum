#!/usr/bin/env python3
"""Model Actions uploads after publication and an immutable verification retry."""

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_release_dry_run as fixture
from test_sdk_release_draft_lookup import attestation

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/sdk-release.yml"
ARTIFACT = "vellum-immutable-sdk-release"
TAG = "v0.1.10"
DRAFT = "release-assets-draft-verification.json"
FINAL = "release-assets-final-prepublish-verification.json"
PUBLISHED = "release-assets-published-verification.json"

# Native archives and GitHub attestations are fixtures. The publish shell and
# receipt verifiers run unchanged; the upload model reads the workflow inputs.
PUBLISH_GH = '''
if args[:2] in (["release", "verify"], ["release", "verify-asset"]):
    release = state["releases"][0]
    assert not release["draft"] and release["immutable"]
    if "--format" in args:
        print(json.dumps(state["attestation"]))
    sys.exit(0)
if args[:2] == ["release", "download"]:
    Path(option("--dir"), "release-assets-verification.json").write_text(state["verification"])
    sys.exit(0)
if args[:1] == ["api"]:
    path = next(a for a in args[1:] if a.startswith("repos/"))
    if "/rulesets?" in path:
        print(json.dumps([[state["ruleset"]]])); sys.exit(0)
    if "/rulesets/" in path:
        print(json.dumps(state["ruleset"])); sys.exit(0)
    if "/releases/tags/" in path:
        print(json.dumps(state["releases"][0])); sys.exit(0)
    if "PATCH" in args:
        state["verification"] = Path(os.environ["RUNNER_TEMP"], "release-assets-verification.json").read_text()
'''


def upload_inputs(text: str) -> dict:
    steps = yaml.safe_load(text)["jobs"]["finalize-sdk-release"]["steps"]
    step, = [s for s in steps if s.get("name") == "Retain immutable SDK release evidence"]
    if step["if"] != "always()" or not step["uses"].startswith("actions/upload-artifact@"):
        raise AssertionError("evidence must upload even after a failed publish step")
    return step["with"]


def validation_inputs(text: str) -> dict:
    steps = yaml.safe_load(text)["jobs"]["validate-sdk-artifacts"]["steps"]
    step, = [s for s in steps if s.get("name") == "Retain trusted SDK validation"]
    return step["with"]


def expand(value: str, attempt: int, temp: Path) -> str:
    """Evaluate only the Actions expressions used by these upload inputs."""
    expressions = {
        "runner.temp": str(temp),
        "github.run_attempt > 1": str(attempt > 1).lower(),
        "github.run_attempt": str(attempt),
        "matrix.platform": "darwin-arm64",
        "github.run_attempt > 1 && format('-attempt-{0}', github.run_attempt) || ''":
            f"-attempt-{attempt}" if attempt > 1 else "",
    }
    return re.sub(r"\$\{\{\s*(.*?)\s*\}\}", lambda m: expressions[m[1]], value)


def upload(store: dict, inputs: dict, attempt: int, temp: Path) -> str:
    name = expand(inputs["name"], attempt, temp)
    overwrite = expand(str(inputs.get("overwrite", "false")).lower(), attempt, temp) == "true"
    files = [Path(p) for p in expand(inputs["path"], attempt, temp).splitlines()]
    payload = {p.name: p.read_bytes() for p in files if p.is_file()}
    if not payload and inputs["if-no-files-found"] == "error":
        raise AssertionError("no evidence to upload")
    if name in store and not overwrite:
        raise AssertionError("artifact already exists")
    store[name] = payload
    return name


class EvidenceRetentionTest(unittest.TestCase):
    def test_publication_and_immutable_retry_keep_separate_receipts(self) -> None:
        helper = fixture.PublishStep()
        self.addCleanup(helper.doCleanups)
        github = fixture.FakeGitHub(helper, {TAG: fixture.TAG_OBJECT})
        state = github.current()
        state.update(
            attestation=attestation(TAG, TAG, fixture.TAG_OBJECT, "Generous-Corp/vellum"),
            ruleset={"id": 42, "name": f"freeze-{TAG}", "target": "tag",
                     "enforcement": "active", "bypass_actors": [],
                     "conditions": {"ref_name": {"include": [f"refs/tags/{TAG}"], "exclude": []}},
                     "rules": [{"type": t} for t in ("deletion", "non_fast_forward", "update")]},
        )
        github.state.write_text(json.dumps(state))
        marker = 'if args[:2] == ["release", "create"]:'
        self.assertEqual(fixture.FAKE_GH.count(marker), 1)
        (github.root / "bin/gh").write_text(fixture.FAKE_GH.replace(marker, PUBLISH_GH + "\n" + marker))
        inputs = upload_inputs(WORKFLOW.read_text())
        self.assertEqual(inputs["retention-days"], 90)
        store = {}
        first, _ = helper.run_publish("false", tag=TAG, github=github)
        self.assertEqual(first.returncode, 0, first.stderr)
        temp = github.root / "runner-temp"
        self.assertEqual(upload(store, inputs, 1, temp), ARTIFACT)
        original = dict(store[ARTIFACT])
        for receipt in (DRAFT, FINAL, PUBLISHED):
            self.assertIn(receipt, original)
        self.assertFalse(json.loads(original[DRAFT])["immutable"])
        self.assertTrue(json.loads(original[PUBLISHED])["immutable"])
        self.assertEqual(len(json.loads(original[PUBLISHED])["assets"]), 17)
        self.assertEqual(len(github.current()["published"]), 1)

        # A rerun gets a fresh runner, while GitHub keeps the published release.
        shutil.rmtree(temp)
        github.log.write_text("")
        retry, _ = helper.run_publish("false", tag=TAG, github=github)
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(upload(store, inputs, 2, temp), ARTIFACT + "-attempt-2")
        self.assertEqual(store[ARTIFACT], original)
        rerun = store[ARTIFACT + "-attempt-2"]
        self.assertNotIn(DRAFT, rerun)
        self.assertNotIn(FINAL, rerun)
        self.assertEqual(rerun[PUBLISHED], original[PUBLISHED])
        self.assertFalse(any(set(call) & {"PATCH", "POST", "DELETE", "upload", "create"}
                             for call in github.calls()))
        self.assertEqual(len(store), 2)
        for attempt in (3, 10):
            self.assertEqual(upload(store, inputs, attempt, temp), f"{ARTIFACT}-attempt-{attempt}")
        with self.assertRaisesRegex(AssertionError, "artifact already exists"):
            upload(store, inputs, 2, temp)

    def test_overwrite_regression_loses_prepublication_receipts(self) -> None:
        inputs = upload_inputs(WORKFLOW.read_text())
        inputs.update(name=ARTIFACT, overwrite="${{ github.run_attempt > 1 }}")
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            for receipt in (DRAFT, FINAL, PUBLISHED):
                (temp / receipt).write_text("{}")
            store = {}
            upload(store, inputs, 1, temp)
            (temp / DRAFT).unlink()
            (temp / FINAL).unlink()
            upload(store, inputs, 2, temp)
            self.assertEqual(list(store), [ARTIFACT])
            self.assertEqual(set(store[ARTIFACT]), {PUBLISHED})


class ValidationRetentionTest(unittest.TestCase):
    """A rerun keeps each attempt's validation bundle, and the finalizer binds to one."""

    PLATFORM = "darwin-arm64"

    def upload_attempt(self, store: dict, attempt: int, temp: Path, body: str) -> str:
        inputs = validation_inputs(WORKFLOW.read_text())
        (temp / "trusted-sdk-verification.json").write_text(body)
        inputs = {**inputs, "path": f"{temp}/trusted-sdk-verification.json", "if-no-files-found": "error"}
        return upload(store, inputs, attempt, temp)

    def download(self, store: dict, root: Path) -> None:
        for name, payload in store.items():
            leg = root / "trusted" / name
            leg.mkdir(parents=True)
            for member, data in payload.items():
                (leg / member).write_bytes(data)

    def test_a_full_rerun_keeps_the_first_bundle_and_binds_to_the_newest(self) -> None:
        import sdk_release_matrix as matrix

        store: dict = {}
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            first = self.upload_attempt(store, 1, temp, "attempt-1")
            second = self.upload_attempt(store, 2, temp, "attempt-2")
            self.assertNotEqual(first, second)
            self.assertEqual({k: v["trusted-sdk-verification.json"] for k, v in store.items()},
                             {first: b"attempt-1", second: b"attempt-2"})
            with self.assertRaisesRegex(AssertionError, "already exists"):
                self.upload_attempt(store, 2, temp, "again")
            root = temp / "download"
            self.download(store, root)
            self.assertEqual(matrix.select_validation(root, [self.PLATFORM], 2), {self.PLATFORM: 2})
            self.assertEqual((matrix.trusted_leg(root, self.PLATFORM) / "trusted-sdk-verification.json").read_text(),
                             "attempt-2")

    def test_a_finalizer_only_retry_binds_to_the_bundle_it_used_before(self) -> None:
        import sdk_release_matrix as matrix

        store: dict = {}
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            self.upload_attempt(store, 1, temp, "attempt-1")
            root = temp / "download"
            self.download(store, root)
            self.assertEqual(matrix.select_validation(root, [self.PLATFORM], 3), {self.PLATFORM: 1})
            self.assertEqual((matrix.trusted_leg(root, self.PLATFORM) / "trusted-sdk-verification.json").read_text(),
                             "attempt-1")
            with self.assertRaisesRegex(ValueError, "already selected"):
                matrix.select_validation(root, [self.PLATFORM], 3)

    def test_a_missing_or_later_bundle_is_never_selected(self) -> None:
        import sdk_release_matrix as matrix

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "trusted").mkdir()
            with self.assertRaisesRegex(ValueError, "no validation bundle"):
                matrix.select_validation(root, [self.PLATFORM], 1)
            (root / "trusted" / f"vellum-trusted-sdk-validation-{self.PLATFORM}-attempt-2").mkdir()
            (root / "trusted" / f"vellum-trusted-sdk-validation-{self.PLATFORM}-attemptx").mkdir()
            with self.assertRaisesRegex(ValueError, "no validation bundle"):
                matrix.select_validation(root, [self.PLATFORM], 1)
            with self.assertRaisesRegex(ValueError, "run attempt"):
                matrix.select_validation(root, [self.PLATFORM], 0)

    def test_a_single_named_artifact_retains_its_attempt(self) -> None:
        import sdk_release_matrix as matrix

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trusted = root / "trusted"
            trusted.mkdir()
            (trusted / "trusted-sdk-verification.json").write_text("flat")
            with self.assertRaisesRegex(ValueError, "no validation bundle"):
                matrix.select_validation(root, [self.PLATFORM], 1)
            bundle = trusted / f"vellum-trusted-sdk-validation-{self.PLATFORM}-attempt-1"
            bundle.mkdir()
            (bundle / "trusted-sdk-verification.json").write_text("attempt-1")
            self.assertEqual(matrix.select_validation(root, [self.PLATFORM], 1),
                             {self.PLATFORM: 1})
            self.assertEqual((matrix.trusted_leg(root, self.PLATFORM) /
                              "trusted-sdk-verification.json").read_text(), "attempt-1")

    def test_the_finalizer_selects_before_it_reads_any_bundle(self) -> None:
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["finalize-sdk-release"]["steps"]
        names = [step.get("name") for step in steps]
        select = names.index("Select the validation bundle for each leg")
        self.assertLess(names.index("Download validated release coordinates"), select)
        self.assertLess(select, names.index("Load validated release coordinates"))
        self.assertEqual(steps[select]["env"]["RUN_ATTEMPT"], "${{ github.run_attempt }}")
        self.assertIn("sdk_release_matrix.py select-validation", steps[select]["run"])
        self.assertNotIn("overwrite", validation_inputs(WORKFLOW.read_text()))

    def test_finalizer_downloads_each_artifact_into_its_named_directory(self) -> None:
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["finalize-sdk-release"]["steps"]
        download = next(step for step in steps
                        if step.get("name") == "Download validated release coordinates")
        self.assertNotIn("uses", download)
        run = download["run"]
        self.assertIn("gh api --paginate", run)
        self.assertIn("gh run download", run)
        self.assertIn('--dir "$RUNNER_TEMP/trusted/$artifact"', run)
        self.assertIn("GITHUB_RUN_ID/artifacts", run)
        self.assertIn("vellum-trusted-sdk-validation-([a-z0-9]+-[a-z0-9_]+)-attempt-", run)


if __name__ == "__main__":
    unittest.main()
