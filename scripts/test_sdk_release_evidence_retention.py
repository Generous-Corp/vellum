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


def expand(value: str, attempt: int, temp: Path) -> str:
    """Evaluate only the Actions expressions used by these upload inputs."""
    expressions = {
        "runner.temp": str(temp),
        "github.run_attempt > 1": str(attempt > 1).lower(),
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


if __name__ == "__main__":
    unittest.main()
