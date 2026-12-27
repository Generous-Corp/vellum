#!/usr/bin/env python3
"""Model Actions uploads after publication and an immutable verification retry."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from zipfile import ZipFile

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



VALIDATION_GH = '''
from zipfile import ZipFile

if args[:2] == ["run", "download"]:
    name = option("--name")
    artifact = next(a for page in state["artifact_pages"] for a in page["artifacts"] if a["name"] == name)
    with ZipFile(Path(os.environ["RUNNER_TEMP"], str(artifact["id"]) + ".zip")) as archive:
        archive.extractall(option("--dir"))
    sys.exit(0)
if f"repos/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}/artifacts" in args:
    assert "--paginate" in args
    if "--jq" in args:
        for page in state["artifact_pages"]:
            for artifact in page["artifacts"]:
                if not artifact["expired"]:
                    print(artifact["name"])
    else:
        assert "--slurp" in args
        print(json.dumps(state["artifact_pages"]))
    sys.exit(0)
if args[:1] == ["api"] and len(args) == 2 and args[1].startswith(f"repos/{repo}/actions/artifacts/"):
    artifact_id, suffix = args[1].split("/")[-2:]
    assert suffix == "zip"
    sys.stdout.buffer.write(Path(os.environ["RUNNER_TEMP"], artifact_id + ".zip").read_bytes())
    sys.exit(0)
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
        self.assertEqual(len(json.loads(original[PUBLISHED])["assets"]), 18)
        self.assertIn("vellum-sdk-0.1.10-darwin-arm64-provider.dSYM.zip",
                      json.loads(original[PUBLISHED])["assets"])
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
        self.assertFalse(any(set(call) & {"POST", "DELETE", "upload", "create"}
                             or ("PATCH" in call and "make_latest=true" not in call)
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

    def test_download_validation_accepts_hyphenated_android_platform(self) -> None:
        import sdk_release_matrix as matrix

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "android.zip"
            with ZipFile(archive, "w") as output:
                output.writestr("trusted-sdk-verification.json", "android")
            payload = archive.read_bytes()
            digest = "sha256:" + hashlib.sha256(payload).hexdigest()
            listing = json.dumps([{"artifacts": [{
                "id": 17,
                "name": "vellum-trusted-sdk-validation-android-arm64-v8a-attempt-1",
                "expired": False,
                "digest": digest,
            }]}])
            with mock.patch.object(matrix.subprocess, "check_output", return_value=listing.encode()), \
                 mock.patch.object(matrix.subprocess, "run", side_effect=lambda args, **kwargs: (
                     kwargs["stdout"].write(payload),
                     type("Result", (), {"returncode": 0})(),
                 )[1]):
                matrix.download_validation(root, ["android-arm64-v8a"], "o/r", "42")
            self.assertEqual(
                (root / "trusted" / "vellum-trusted-sdk-validation-android-arm64-v8a-attempt-1" /
                 "trusted-sdk-verification.json").read_text(),
                "android",
            )

    def test_the_finalizer_selects_before_it_reads_any_bundle(self) -> None:
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["finalize-sdk-release"]["steps"]
        names = [step.get("name") for step in steps]
        select = names.index("Select the validation bundle for each leg")
        self.assertLess(names.index("Download validated release coordinates"), select)
        self.assertLess(select, names.index("Load validated release coordinates"))
        self.assertEqual(steps[select]["env"]["RUN_ATTEMPT"], "${{ github.run_attempt }}")
        self.assertIn("sdk_release_matrix.py select-validation", steps[select]["run"])
        self.assertNotIn("overwrite", validation_inputs(WORKFLOW.read_text()))

    def download_step(self) -> dict:
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["finalize-sdk-release"]["steps"]
        return next(step for step in steps if step.get("name") == "Download validated release coordinates")

    def run_download(self, *, digest_override: str | None = None, multiple: bool = False):
        github = fixture.FakeGitHub(self, {})
        marker = 'if args[:2] == ["release", "create"]:'
        (github.root / "bin/gh").write_text(fixture.FAKE_GH.replace(marker, VALIDATION_GH + marker))
        root = github.root / "runner-temp"
        root.mkdir()
        # Use the listing shape and first artifact ID from the single-leg run.
        artifact_id = 17295436665
        store = {}
        pages = []
        for index in range(3 if multiple else 1):
            attempt = index + 1
            name = self.upload_attempt(store, attempt, root, f"attempt-{attempt}")
            archive_id = artifact_id + index
            archive_path = root / f"{archive_id}.zip"
            with ZipFile(archive_path, "w") as archive:
                for member, data in store[name].items():
                    archive.writestr(member, data)
            digest = digest_override if digest_override is not None else (
                f"sha256:{hashlib.sha256(archive_path.read_bytes()).hexdigest()}"
            )
            pages.append({"total_count": 3 if multiple else 1, "artifacts": [{
                "id": archive_id, "name": name, "expired": False, "digest": digest,
                "archive_download_url": f"https://api.github.com/repos/Generous-Corp/vellum/actions/artifacts/{archive_id}/zip",
            }]})
        github.state.write_text(json.dumps({**github.current(), "artifact_pages": pages}))
        env = github.env(RUNNER_TEMP=str(root), GITHUB_RUN_ID="50452530702",
                         RELEASE_MATRIX=fixture.release_matrix(self.PLATFORM),
                         RUN_ATTEMPT="2" if multiple else "1")
        # Use the interpreter running the test, including in the release-policy venv.
        (github.root / "bin/python3").symlink_to(sys.executable)
        step = self.download_step()
        if "run" in step:
            done = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]],
                                  cwd=ROOT, env=env, capture_output=True, text=True)
        else:
            self.assertEqual(step["with"]["path"], "${{ runner.temp }}/trusted")
            # The pinned action flattens the only match into the destination.
            with ZipFile(root / f"{artifact_id}.zip") as archive:
                archive.extractall(root / "trusted")
            done = subprocess.CompletedProcess([], 0, "", "")
        return done, root, env

    def test_single_artifact_download_can_be_selected(self) -> None:
        done, root, env = self.run_download()
        self.assertEqual(done.returncode, 0, done.stderr)
        select = fixture.step_script("sdk-release.yml", "Select the validation bundle for each leg")
        selected = subprocess.run(["bash", "-eo", "pipefail", "-c", select],
                                  cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(selected.returncode, 0, selected.stderr)
        leg = root / "trusted/vellum-trusted-sdk-validation-darwin-arm64"
        self.assertEqual((leg / "trusted-sdk-verification.json").read_text(), "attempt-1")
        self.assertEqual((leg.with_name(leg.name + "-attempt-1") /
                          "trusted-sdk-verification.json").read_text(), "attempt-1")
        self.assertFalse((leg.parent / "trusted-sdk-verification.json").exists())

    def test_download_preserves_attempts_across_pages(self) -> None:
        import sdk_release_matrix as matrix

        done, root, _ = self.run_download(multiple=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(matrix.select_validation(root, [self.PLATFORM], 2), {self.PLATFORM: 2})
        leg = matrix.trusted_leg(root, self.PLATFORM)
        self.assertEqual((leg / "trusted-sdk-verification.json").read_text(), "attempt-2")
        self.assertTrue(leg.with_name(leg.name + "-attempt-3").is_dir())

    def test_download_rejects_a_digest_mismatch_before_extracting(self) -> None:
        done, root, _ = self.run_download(digest_override="sha256:" + "0" * 64)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("digest mismatch", done.stderr)
        self.assertFalse((root / "trusted").exists())

    def test_download_requires_a_sha256_digest(self) -> None:
        done, root, _ = self.run_download(digest_override="")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("invalid metadata", done.stderr)
        self.assertFalse((root / "trusted").exists())

    def test_download_requires_gh_on_the_runner(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            done = subprocess.run([shutil.which("bash"), "-eo", "pipefail", "-c", self.download_step()["run"]],
                                  cwd=ROOT, env={**os.environ, "PATH": directory}, capture_output=True, text=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("gh is required", done.stderr)

    def test_archive_member_aliases_are_rejected_before_extract(self) -> None:
        import sdk_release_matrix as matrix
        for members in (("Readme", "README"), ("cafe\N{COMBINING ACUTE ACCENT}", "caf\N{LATIN SMALL LETTER E WITH ACUTE}"),
                        ("safe/file", "safe/../file")):
            with self.subTest(members=members):
                with self.assertRaises(ValueError):
                    matrix.safe_archive_members(list(members))

    def test_download_uses_the_workflow_token_and_verified_downloader(self) -> None:
        step = self.download_step()
        self.assertEqual(step["env"]["GH_TOKEN"], "${{ github.token }}")
        self.assertNotIn("uses", step)
        self.assertIn("sdk_release_matrix.py download-validation", step["run"])


class RendererBindingTest(unittest.TestCase):
    def test_missing_binding_requires_verified_legacy_arm_selection(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text())
        selector = workflow["jobs"]["release-platforms"]
        finalizer = workflow["jobs"]["finalize-sdk-release"]
        self.assertEqual(selector["outputs"]["legacy-only"],
                         "${{ steps.platforms.outputs.legacy-only }}")
        self.assertEqual(finalizer["env"]["LEGACY_ONLY"],
                         "${{ needs.release-platforms.outputs.legacy-only }}")
        body, = [step["run"] for step in finalizer["steps"]
                 if "verify-renderer-binding" in step.get("run", "")]
        command, = re.findall(r"(python3 -I scripts/sdk_release_matrix\.py verify-renderer-binding[^\n]*)", body)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for legacy, platform, succeeds in (
                ("false", "darwin-arm64", False),
                ("false", "darwin-x64", False),
                ("true", "darwin-arm64", True),
                ("true", "darwin-x64", False),
                ("", "darwin-arm64", False),
                ("unknown", "darwin-arm64", False),
            ):
                with self.subTest(legacy=legacy, platform=platform):
                    env = {**os.environ, "leg_root": str(root), "lock_root": str(root),
                           "jobs": str(root / "source-run-jobs.json"),
                           "RUNNER_TEMP": str(root), "platform": platform,
                           "SOURCE_COMMIT": "a" * 40, "SOURCE_RUN_ID": "42",
                           "LEGACY_ONLY": legacy}
                    done = subprocess.run(["bash", "-euo", "pipefail", "-c", command],
                                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=10)
                    if succeeds:
                        self.assertEqual(done.returncode, 0, done.stderr)
                    else:
                        self.assertNotEqual(done.returncode, 0, done.stderr)
                        self.assertIn("renderer binding is missing" if legacy in ("true", "false")
                                      else "invalid choice", done.stderr)

    def test_each_leg_requires_the_fetched_archive_digest(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text())
        steps = workflow["jobs"]["finalize-sdk-release"]["steps"]
        eligibility, = [step["run"] for step in steps
                        if "renderer-assets.tsv" in step.get("run", "")]
        body, = [step["run"] for step in steps
                 if "verify-renderer-binding" in step.get("run", "")]
        command, = re.findall(r"(python3 -I scripts/sdk_release_matrix\.py verify-renderer-binding[^\n]*)", body, re.S)
        self.assertIn('"$lock_root/renderer-archive"', command)
        self.assertIn('proof+=("--$flag" "$lock_root/renderer-$flag")', eligibility)
        for step in (eligibility, body):
            self.assertIn('lock_root="$RUNNER_TEMP/release-source-renderer-lock"', step)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "renderer-archive").write_bytes(b"fetched renderer archive")
            digest = hashlib.sha256((root / "renderer-archive").read_bytes()).hexdigest()
            (root / "renderer-lock.json").write_text(json.dumps({"platforms": {
                "android-arm64-v8a": {"sha256": digest},
                "android-x86_64": {"sha256": digest},
            }}))
            lock_digest = hashlib.sha256((root / "renderer-lock.json").read_bytes()).hexdigest()
            for platform, job in (("darwin-arm64", "gpu-macos-arm64"),
                                  ("darwin-x64", "sdk-intel-release"),
                                  ("android-arm64-v8a", "sdk-android-release")):
                (root / "source-run-jobs.json").write_text(json.dumps([{"jobs": [{
                    **fixture.RAN, "name": job, "id": 99, "run_id": 42, "conclusion": "success",
                    "head_sha": "a" * 40, "run_attempt": 1}]}]))
                (root / "source-run-attempts.json").write_text(
                    json.dumps([json.loads((root / "source-run-jobs.json").read_text())]))
                binding = {"schema": "vellum.renderer-leg-binding.v1", "platform": platform,
                           "source_job": job, "source_run_id": 42, "source_commit": "a" * 40,
                           "source_job_id": 99, "source_run_attempt": 1,
                           "renderer_lock_sha256": lock_digest,
                           "renderer_archive_sha256": digest}
                env = {**os.environ, "leg_root": str(root), "lock_root": str(root),
                           "jobs": str(root / "source-run-jobs.json"),
                       "RUNNER_TEMP": str(root), "platform": platform,
                       "SOURCE_COMMIT": "a" * 40, "SOURCE_RUN_ID": "42", "LEGACY_ONLY": "false"}
                for supplied in (digest, "0" * 64, "g" * 64, None):
                    with self.subTest(platform=platform, digest=supplied):
                        (root / "renderer-binding.json").write_text(json.dumps(
                            binding | {"renderer_archive_sha256": supplied}))
                        done = subprocess.run(["bash", "-euo", "pipefail", "-c", command],
                                              env=env, capture_output=True, text=True, timeout=10)
                        if supplied == digest:
                            self.assertEqual(done.returncode, 0, done.stderr)
                        else:
                            self.assertNotEqual(done.returncode, 0, done.stderr)
                            self.assertIn("renderer binding does not match", done.stderr)
                (root / "renderer-binding.json").write_text(json.dumps(binding))
                jobs_path = root / "source-run-jobs.json"
                original_jobs = jobs_path.read_text()
                producer = json.loads(original_jobs)[0]["jobs"][0]
                for jobs in ([], [producer, producer]):
                    jobs_path.write_text(json.dumps([{"jobs": jobs}]))
                    done = subprocess.run(["bash", "-euo", "pipefail", "-c", command],
                                          env=env, capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn("requires exactly one producer job", done.stderr)
                    self.assertNotIn("IndexError", done.stderr)
                jobs_path.write_text(original_jobs)
                for bad_run_id in (42.0, True, 0, -1):
                    (root / "renderer-binding.json").write_text(json.dumps(
                        binding | {"source_run_id": bad_run_id}))
                    done = subprocess.run(["bash", "-euo", "pipefail", "-c", command],
                                          env=env, capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(done.returncode, 0)

    def rerun_listings(self) -> list:
        """Three attempts as GitHub listed them for a run whose first job never ran again."""
        ran = {"name": "gpu-macos-arm64", "id": 125818914089, "run_attempt": 1, "run_id": 41606914382,
               "workflow_name": "Locked macOS GPU proof", "head_sha": "6b0bee8e61e49c21076af5d6cd6bfa29a06ed75b",
               "status": "completed", "conclusion": "success", "created_at": "2026-11-03T08:55:33Z",
               "started_at": "2026-11-03T08:55:35Z", "completed_at": "2026-11-03T09:34:41Z",
               "runner_id": 1000455852, "runner_name": "GitHub Actions 1000455852"}
        other = {**ran, "name": "sterile-consumer", "id": 1}
        return [[{"jobs": [other]}, {"jobs": [ran]}],
                [{"jobs": [other, {**ran, "id": 126134481088, "run_attempt": 2,
                                   "created_at": "2026-11-03T18:54:41Z"}]}],
                [{"jobs": [other, {**ran, "id": 126311268944, "run_attempt": 3,
                                   "created_at": "2026-11-04T00:49:09Z"}]}]]

    def verify_rerun(self, attempts: object, latest: dict | None = None, **changes: object) -> str:
        """Run the workflow's command on these listings. Empty means it passed."""
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["finalize-sdk-release"]["steps"]
        body, = [step["run"] for step in steps if "verify-renderer-binding" in step.get("run", "")]
        command, = re.findall(r"(python3 -I scripts/sdk_release_matrix\.py verify-renderer-binding[^\n]*)", body)
        ran = self.rerun_listings()[0][1]["jobs"][0]
        latest = latest or self.rerun_listings()[2][0]["jobs"][1]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "renderer-archive").write_bytes(b"renderer")
            (root / "renderer-lock.json").write_bytes(b"lock")
            (root / "source-run-jobs.json").write_text(json.dumps([{"jobs": [latest]}]))
            if attempts is not None:
                (root / "source-run-attempts.json").write_text(json.dumps(attempts))
            (root / "renderer-binding.json").write_text(json.dumps({
                "schema": "vellum.renderer-leg-binding.v1", "platform": "darwin-arm64",
                "source_job": "gpu-macos-arm64", "source_run_id": ran["run_id"],
                "source_commit": ran["head_sha"], "source_job_id": ran["id"], "source_run_attempt": 1,
                "renderer_lock_sha256": hashlib.sha256(b"lock").hexdigest(),
                "renderer_archive_sha256": hashlib.sha256(b"renderer").hexdigest(), **changes}))
            done = subprocess.run(["bash", "-euo", "pipefail", "-c", command], cwd=ROOT, capture_output=True,
                                  text=True, timeout=10, env={
                                      **os.environ, "leg_root": str(root), "lock_root": str(root),
                                      "jobs": str(root / "source-run-jobs.json"), "RUNNER_TEMP": str(root), "platform": "darwin-arm64",
                                      "SOURCE_COMMIT": ran["head_sha"], "SOURCE_RUN_ID": str(ran["run_id"]),
                                      "LEGACY_ONLY": "false"})
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual(done.returncode == 0, not done.stderr, done.stderr)
        return done.stderr

    def test_a_leg_no_later_attempt_ran_keeps_its_binding(self) -> None:
        self.assertEqual(self.verify_rerun(self.rerun_listings()), "")
        for changes in ({"source_job_id": 126311268944}, {"source_job_id": 7}, {"source_run_id": 42},
                        {"source_commit": "b" * 40}, {"source_run_attempt": 2}, {"source_run_attempt": 4},
                        {"source_run_attempt": 0}, {"source_run_attempt": True},
                        {"renderer_archive_sha256": "0" * 64}):
            with self.subTest(changes):
                self.assertIn("renderer binding", self.verify_rerun(self.rerun_listings(), **changes))

    def test_the_newest_attempt_that_ran_the_leg_decides(self) -> None:
        ran_again = {"id": 126134481088, "run_attempt": 2, "created_at": "2026-11-03T18:54:41Z",
                     "started_at": "2026-11-03T18:54:43Z", "completed_at": "2026-11-03T18:56:26Z",
                     "runner_id": 1000458875, "runner_name": "GitHub Actions 1000458875"}
        copied = {**ran_again, "id": 126311268944, "run_attempt": 3, "created_at": "2026-11-04T00:49:09Z"}
        for first in ("success", "failure"):
            attempts = self.rerun_listings()
            attempts[0][1]["jobs"][0]["conclusion"] = first
            attempts[1][0]["jobs"][1].update(ran_again)
            attempts[2][0]["jobs"][1].update(copied)
            latest = attempts[2][0]["jobs"][1]
            with self.subTest(first=first):
                self.assertEqual(self.verify_rerun(attempts, latest, source_run_attempt=2,
                                                   source_job_id=ran_again["id"]), "")
                # The binding of the attempt before it, and one that names the copy.
                for changes in ({}, {"source_run_attempt": 3, "source_job_id": copied["id"]}):
                    self.assertIn("does not match", self.verify_rerun(attempts, latest, **changes))
        for conclusion in ("failure", "cancelled", "timed_out", "skipped"):
            with self.subTest(newest=conclusion):
                attempts = self.rerun_listings()
                latest = attempts[2][0]["jobs"][1]
                latest.update(ran_again, id=126311268944, run_attempt=3, conclusion=conclusion)
                self.assertIn("attempt 3 has no successful", self.verify_rerun(attempts, latest))

    def test_listings_that_cannot_show_which_attempt_ran_the_leg_refuse(self) -> None:
        for index in range(3):
            for key, wrong in (("run_id", 42), ("head_sha", "b" * 40), ("workflow_name", "Other"),
                               ("run_attempt", 9), ("id", 7), ("status", "in_progress"),
                               ("conclusion", "failure"), ("conclusion", "skipped"), ("name", "other"),
                               ("runner_id", 5), ("runner_id", None), ("runner_name", ""),
                               ("started_at", "2026-11-03T08:55:36Z"), ("started_at", None),
                               ("completed_at", "2026-11-03T09:34:42Z"), ("completed_at", "soon"),
                               ("created_at", "2026-11-03T09:34:41Z"), ("created_at", None)):
                if (index, key) == (1, "id"):
                    continue  # nothing else names the id of a middle attempt's copy
                with self.subTest(attempt=index + 1, key=key, wrong=wrong):
                    attempts = self.rerun_listings()
                    attempts[index][-1]["jobs"][-1][key] = wrong
                    self.assertIn("darwin-arm64: ", self.verify_rerun(attempts))
            for label, rows in (("missing", 0), ("duplicated", 2)):
                with self.subTest(attempt=index + 1, row=label):
                    attempts = self.rerun_listings()
                    attempts[index][-1]["jobs"][-1:] = attempts[index][-1]["jobs"][-1:] * rows
                    self.assertIn("exactly one gpu-macos-arm64 job", self.verify_rerun(attempts))
        whole = self.rerun_listings()
        never = self.rerun_listings()
        never[0][1]["jobs"][0]["created_at"] = "2026-11-03T18:00:00Z"
        for label, attempts in (("short", whole[:2]), ("long", whole + whole[2:]), ("empty", []), ("never ran", never),
                                ("object", {}), ("page", [whole[0], [{}], whole[2]]), ("absent", None)):
            with self.subTest(listing=label):
                self.assertNotEqual(self.verify_rerun(attempts), "")

    def test_the_finalizer_lists_every_attempt_of_the_source_run(self) -> None:
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["finalize-sdk-release"]["steps"]
        body, = [step["run"] for step in steps if step.get("id") == "source"]
        fetch, = re.findall(r'(attempt_count=.*?source-run-attempts\.json")\n', body, re.S)
        gh = ('gh() { [[ "$*" != *"attempts/$FAIL/"* ]] || return 1; '
              '[[ "$1 $2 $3" == "api --paginate --slurp" ]] || return 1; printf \'["%s"]\' "$4"; }\n')
        listing = "repos/o/r/actions/runs/42/attempts/{}/jobs?per_page=100"
        for attempts, fail, succeeds in ((1, 0, True), (3, 0, True), (3, 2, False), (0, 0, False),
                                         (True, 0, False), (None, 0, False), ("1; x", 0, False)):
            with self.subTest(attempts=attempts, fail=fail), tempfile.TemporaryDirectory() as directory:
                Path(directory, "source-run.json").write_text(json.dumps({"run_attempt": attempts}))
                done = subprocess.run(["bash", "-euo", "pipefail", "-c", gh + fetch], capture_output=True, text=True,
                                      timeout=10, env={**os.environ, "RUNNER_TEMP": directory, "FAIL": str(fail),
                                                       "GITHUB_REPOSITORY": "o/r", "SOURCE_RUN_ID": "42"})
                self.assertEqual(done.returncode == 0, succeeds, done.stderr)
                if succeeds:
                    self.assertEqual(json.loads(Path(directory, "source-run-attempts.json").read_text()),
                                     [[listing.format(n + 1)] for n in range(attempts)])

    def test_source_job_id_must_be_a_positive_integer(self) -> None:
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["finalize-sdk-release"]["steps"]
        body, = [step["run"] for step in steps if step.get("id") == "source"]
        check, = re.findall(r"python3 - <<'PY'\n(.*?)\nPY", body, re.S)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sha = "a" * 40
            run = {"id": 42, "name": "Locked macOS GPU proof", "path": ".github/workflows/gpu-macos.yml",
                   "event": "push", "head_branch": "v1.2.3", "head_sha": sha,
                   "status": "completed", "conclusion": "success"}
            (root / "source-run.json").write_text(json.dumps(run))
            env = {**os.environ, "RUNNER_TEMP": directory, "SOURCE_RUN_ID": "42", "SOURCE_COMMIT": sha,
                   "RELEASE_TAG": "v1.2.3", "RELEASE_MATRIX": '{"include":[{"platform":"darwin-x64"}]}'}
            for job_id in (99, 99.0, "99", True, 0, -1, None):
                with self.subTest(job_id=job_id):
                    jobs = [{"name": name, "id": job_id if name == "sdk-intel-release" else 42,
                             "conclusion": "success", "head_sha": sha}
                            for name in ("gpu-macos-arm64", "sterile-consumer", "sdk-intel-release")]
                    (root / "source-run-jobs.json").write_text(json.dumps([{"jobs": jobs}]))
                    result = subprocess.run([sys.executable, "-c", check], env=env,
                                            capture_output=True, text=True)
                    if type(job_id) is int and job_id > 0:
                        self.assertEqual(result.returncode, 0, result.stderr)
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("Intel source job is not bound", result.stderr)

    def test_source_run_id_requires_a_strict_integer_in_both_readers(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text())
        cases = (
            ("validate-sdk-artifacts", "Bind the artifact run to an owner-signed tag before execution"),
            ("finalize-sdk-release", "Bind the exact successful build run and signed tag"),
        )
        sha = "a" * 40
        for source_run_id, payload_id, succeeds in ((42, 42, True), (42, 42.0, False),
                                                    (1, True, False)):
            for job_name, step_name in cases:
                with self.subTest(job=job_name, payload_id=payload_id):
                    steps = workflow["jobs"][job_name]["steps"]
                    step = next(step for step in steps if step.get("name") == step_name)
                    checks = re.findall(r"python3 - <<'PY'\n(.*?)\nPY", step["run"], re.S)
                    marker = "validation-source-run.json" if job_name == "validate-sdk-artifacts" else "source-run.json"
                    check = next(check for check in checks if marker in check)
                    with tempfile.TemporaryDirectory() as directory:
                        run = {"id": payload_id, "name": "Locked macOS GPU proof",
                               "path": ".github/workflows/gpu-macos.yml", "event": "push",
                               "head_branch": "v1.2.3", "head_sha": sha, "status": "completed",
                               "conclusion": "success"}
                        Path(directory, "validation-source-run.json").write_text(json.dumps(run))
                        Path(directory, "source-run.json").write_text(json.dumps(run))
                        jobs = [{"name": name, "id": 99, "conclusion": "success", "head_sha": sha}
                                for name in ("gpu-macos-arm64", "sterile-consumer", "sdk-intel-release")]
                        Path(directory, "source-run-jobs.json").write_text(json.dumps([{"jobs": jobs}]))
                        env = {**os.environ, "RUNNER_TEMP": directory,
                               "SOURCE_RUN_ID": str(source_run_id), "SOURCE_COMMIT": sha,
                               "RELEASE_TAG": "v1.2.3",
                               "RELEASE_MATRIX": '{"include":[{"platform":"darwin-x64"}]}'}
                        result = subprocess.run([sys.executable, "-c", check], env=env,
                                                capture_output=True, text=True)
                        if succeeds:
                            self.assertEqual(result.returncode, 0, result.stderr)
                        else:
                            self.assertNotEqual(result.returncode, 0, result.stderr)

    def test_duplicate_binding_members_are_rejected(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text())
        steps = workflow["jobs"]["finalize-sdk-release"]["steps"]
        body, = [step["run"] for step in steps if "verify-renderer-binding" in step.get("run", "")]
        command, = re.findall(r"(python3 -I scripts/sdk_release_matrix\.py verify-renderer-binding[^\n]*)", body, re.S)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest = hashlib.sha256(b"renderer").hexdigest()
            (root / "renderer-binding.json").write_text('{"schema":"vellum.renderer-leg-binding.v1","schema":"bad"}')
            (root / "renderer-lock.json").write_bytes(b"lock")
            (root / "renderer-archive").write_bytes(b"renderer")
            (root / "source-run-jobs.json").write_text(json.dumps([{"jobs":[{"name":"gpu-macos-arm64"}]}]))
            env = {**os.environ, "leg_root": str(root), "lock_root": str(root),
                           "jobs": str(root / "source-run-jobs.json"),
                   "RUNNER_TEMP": str(root), "platform": "darwin-arm64",
                   "SOURCE_COMMIT": "a" * 40, "SOURCE_RUN_ID": "42", "LEGACY_ONLY": "false"}
            done = subprocess.run(["bash", "-euo", "pipefail", "-c", command], env=env,
                                  capture_output=True, text=True, timeout=10)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("strict receipt", done.stderr)


@mock.patch.dict(os.environ, GITHUB_WORKSPACE=str(ROOT))
class InlinePlatformSelectorTest(unittest.TestCase):
    def test_selector_checks_out_full_history(self) -> None:
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["release-platforms"]["steps"]
        selector, = [step for step in steps if step.get("id") == "platforms"]
        checkout, = [step for step in steps if step.get("uses", "").startswith("actions/checkout@")]
        self.assertLess(steps.index(checkout), steps.index(selector))
        self.assertEqual(checkout["with"]["fetch-depth"], 0)

    def test_only_a_valid_legacy_mapping_omits_intel(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text())
        steps = workflow["jobs"]["release-platforms"]["steps"]
        body, = [step["run"] for step in steps if step.get("id") == "platforms"]
        pin = "ba6155af35c659356d557b55a5def33d598f64b6"
        self.assertIn("legacy_boundary=" + pin, body)
        legacy = ("jobs:\n  gpu-macos-arm64:\n    name: gpu-macos-arm64\n"
                  "    runs-on: macos-15\n    steps:\n      - uses: actions/checkout@v4\n      - run: echo fixture\n")
        cases = [
            ("intel", "jobs:\n  sdk-intel-release:\n    name: sdk-intel-release\n    runs-on: macos-15-intel\n    steps:\n      - uses: actions/checkout@v4\n      - run: compare_sdk_archives.py\n      - uses: actions/upload-artifact@v4\n", 0, 2),
            ("legacy", legacy, 0, 1),
            ("multiple documents", legacy + "---\n" + legacy, 2, None),
            ("null runner", legacy.replace("macos-15", "null"), 2, None),
            ("mapping runner", legacy.replace("macos-15", "{}"), 2, None),
            ("missing steps", legacy.split("    steps:")[0], 2, None),
            ("malformed legacy declaration", "jobs:\n  gpu-macos-arm64: []\n", 2, None),
            ("unnamed legacy declaration", "jobs:\n  gpu-macos-arm64:\n    runs-on: macos-15\n", 2, None),
            ("missing jobs", "name: build\n", 2, None),
            ("malformed jobs", "jobs: []\n", 2, None),
            ("null jobs", "jobs: null\n", 2, None),
            ("non-hash declaration", "jobs:\n  sdk-intel-release: []\n", 2, None),
            ("null declaration", "jobs:\n  sdk-intel-release: null\n", 2, None),
            ("wrong runner", "jobs:\n  sdk-intel-release:\n    runs-on: macos-15\n", 2, None),
            ("missing runner", "jobs:\n  sdk-intel-release: {}\n", 2, None),
            ("invalid YAML", "jobs: [\n", 2, None),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args: str) -> str:
                return subprocess.check_output(["git", *args], cwd=root, text=True,
                                               stderr=subprocess.PIPE).strip()
            git("init", "-q")
            git("config", "user.name", "Selector Test")
            git("config", "user.email", "selector@example.invalid")
            tagged = root / ".github/workflows/gpu-macos.yml"
            tagged.parent.mkdir(parents=True)
            tagged.write_text(legacy)
            fixture.add_desktop_policy(root)
            git("add", ".github")
            git("commit", "-qm", "legacy source")
            legacy_source = git("rev-parse", "HEAD")
            git("commit", "-qm", "legacy boundary", "--allow-empty")
            boundary = git("rev-parse", "HEAD")
            body = body.replace(pin, boundary)
            output = root / "output"
            for name, text, status, count in cases:
                with self.subTest(case=name):
                    tagged.write_text(text)
                    git("add", ".github")
                    git("commit", "-qm", "workflow fixture", "--allow-empty")
                    source = legacy_source if name == "legacy" else git("rev-parse", "HEAD")
                    output.write_text("")
                    env = {**os.environ, "SOURCE_COMMIT": source,
                           "GITHUB_OUTPUT": str(output)}
                    done = subprocess.run(["bash", "-euo", "pipefail", "-c", body], cwd=root,
                                          env=env, capture_output=True, text=True, timeout=10)
                    self.assertEqual(done.returncode, status, done.stderr)
                    if count is None:
                        self.assertEqual(output.read_text(), "")
                    else:
                        outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
                        self.assertEqual(outputs["legacy-only"], "true" if count == 1 else "false")
                        matrix = json.loads(outputs["matrix"])
                        self.assertEqual(len(matrix["include"]), count)
                        self.assertEqual(matrix["include"][0]["platform"], "darwin-arm64")
                        if count == 2:
                            self.assertEqual(matrix["include"][1]["platform"], "darwin-x64")

    def test_legacy_requires_pinned_ancestry(self) -> None:
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["release-platforms"]["steps"]
        body, = [step["run"] for step in steps if step.get("id") == "platforms"]
        pin = "ba6155af35c659356d557b55a5def33d598f64b6"
        self.assertIn("legacy_boundary=" + pin, body)
        legacy = ("jobs:\n  gpu-macos-arm64:\n    name: gpu-macos-arm64\n"
                  "    runs-on: macos-15\n    steps:\n      - uses: actions/checkout@v4\n      - run: echo fixture\n")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args: str) -> str:
                return subprocess.check_output(["git", *args], cwd=root, text=True,
                                               stderr=subprocess.PIPE).strip()
            git("init", "-q")
            git("config", "user.name", "Selector Test")
            git("config", "user.email", "selector@example.invalid")
            tagged = root / ".github/workflows/gpu-macos.yml"
            tagged.parent.mkdir(parents=True)
            fixture.add_desktop_policy(root)
            commits = []
            def commit(text: str) -> str:
                tagged.write_text(text)
                git("add", ".github")
                git("commit", "-qm", f"fixture {len(commits)}", "--allow-empty")
                commits.append(text)
                return git("rev-parse", "HEAD")
            ancestor = commit(legacy)
            boundary = commit(legacy)
            deleted = commit(legacy)
            renamed = commit(legacy + "  renamed-intel: {}\n")
            git("checkout", "--orphan", "unrelated")
            unrelated = commit(legacy)
            body = body.replace(pin, boundary)
            for source, succeeds in ((ancestor, True), (boundary, True), (deleted, False),
                                      (renamed, False), (unrelated, False), ("a" * 40, False)):
                with self.subTest(source=source):
                    output = root / "output"
                    output.write_text("")
                    result = subprocess.run(["bash", "-c", body], cwd=root, text=True,
                        capture_output=True, timeout=10,
                        env={**os.environ, "SOURCE_COMMIT": source, "GITHUB_OUTPUT": str(output)})
                    self.assertEqual(result.returncode == 0, succeeds, result.stderr)
                    if succeeds:
                        self.assertIn("legacy-only=true", output.read_text())
                    else:
                        self.assertEqual(output.read_text(), "")

    def test_legacy_requires_the_pinned_workflow_content(self) -> None:
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["release-platforms"]["steps"]
        body, = [step["run"] for step in steps if step.get("id") == "platforms"]
        pin = "ba6155af35c659356d557b55a5def33d598f64b6"
        legacy = ("jobs:\n  gpu-macos-arm64:\n    name: gpu-macos-arm64\n"
                  "    runs-on: macos-15\n    steps:\n      - uses: actions/checkout@v4\n      - run: echo fixture\n")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args: str) -> str:
                return subprocess.check_output(["git", *args], cwd=root, text=True,
                                               stderr=subprocess.PIPE).strip()
            git("init", "-q")
            git("config", "user.name", "Selector Test")
            git("config", "user.email", "selector@example.invalid")
            tagged = root / ".github/workflows/gpu-macos.yml"
            tagged.parent.mkdir(parents=True)
            tagged.write_text(legacy)
            git("add", ".github")
            git("commit", "-qm", "legacy")
            source = git("rev-parse", "HEAD")
            tagged.write_text(legacy.replace("echo fixture", "echo changed"))
            git("add", ".github")
            git("commit", "-qm", "changed legacy workflow")
            boundary = git("rev-parse", "HEAD")
            git("merge-base", "--is-ancestor", source, boundary)
            output = root / "output"
            output.write_text("")
            result = subprocess.run(
                ["bash", "-c", body.replace(pin, boundary)], cwd=root, text=True,
                capture_output=True, timeout=10,
                env={**os.environ, "SOURCE_COMMIT": source, "GITHUB_OUTPUT": str(output)})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("does not match the pinned legacy workflow", result.stderr)
            self.assertEqual(output.read_text(), "")

    def test_duplicate_yaml_key_is_rejected(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text())
        steps = workflow["jobs"]["release-platforms"]["steps"]
        body, = [step["run"] for step in steps if step.get("id") == "platforms"]
        body = body.replace('git show "$SOURCE_COMMIT:.github/workflows/gpu-macos.yml"', 'cat "$TAGGED_WORKFLOW"')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tagged, output = root / "workflow.yml", root / "output"
            tagged.write_text(
                "jobs:\n  sdk-intel-release: {}\n  sdk-intel-release:\n"
                "    name: sdk-intel-release\n    runs-on: macos-15-intel\n"
                "    steps:\n      - uses: actions/checkout@v4\n"
                "      - run: compare_sdk_archives.py\n      - uses: actions/upload-artifact@v4\n"
            )
            output.write_text("")
            env = {**os.environ, "SOURCE_COMMIT": "a" * 40,
                   "TAGGED_WORKFLOW": str(tagged), "GITHUB_OUTPUT": str(output)}
            done = subprocess.run(["bash", "-euo", "pipefail", "-c", body],
                                  env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(done.returncode, 2)
            self.assertEqual(output.read_text(), "")

    def test_a_selector_crash_never_reads_as_legacy(self) -> None:
        # Ruby exits 1 on an uncaught error or a failed require; that must fail
        # the job instead of selecting the ARM-only matrix.
        workflow = yaml.safe_load(WORKFLOW.read_text())
        steps = workflow["jobs"]["release-platforms"]["steps"]
        body, = [step["run"] for step in steps if step.get("id") == "platforms"]
        body = body.replace('git show "$SOURCE_COMMIT:.github/workflows/gpu-macos.yml"', 'cat "$TAGGED_WORKFLOW"')
        self.assertIn("ruby -ryaml", body)
        body = body.replace("ruby -ryaml", "ruby -rvellum_missing_library_for_test")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tagged, output = root / "workflow.yml", root / "output"
            tagged.write_text("jobs:\n  gpu-macos-arm64: {}\n")
            output.write_text("")
            env = {**os.environ, "SOURCE_COMMIT": "a" * 40,
                   "TAGGED_WORKFLOW": str(tagged), "GITHUB_OUTPUT": str(output)}
            done = subprocess.run(["bash", "-euo", "pipefail", "-c", body],
                                  env=env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(done.returncode, 0, done.stderr)
            self.assertEqual(output.read_text(), "")


class PlatformSelectorTest(unittest.TestCase):
    PIN = "ba6155af35c659356d557b55a5def33d598f64b6"
    LEGACY = ("jobs:\n  gpu-macos-arm64:\n    name: gpu-macos-arm64\n"
              "    runs-on: macos-15\n    steps:\n      - uses: actions/checkout@v4\n      - run: echo fixture\n")

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Selector Test")
        self.git("config", "user.email", "selector@example.invalid")
        self.tagged = self.root / ".github/workflows/gpu-macos.yml"
        self.tagged.parent.mkdir(parents=True)
        self.output = self.root / "output"
        scripts = self.root / "scripts"
        scripts.mkdir()
        (scripts / "sdk_release_matrix.py").symlink_to(ROOT / "scripts/sdk_release_matrix.py")
        self.selector = ROOT / "scripts/select_sdk_release_platforms.py"
        self.fixture_selector = scripts / self.selector.name
        self.source_code = self.selector.read_text()
        self.assertIn(f'LEGACY_BOUNDARY = "{self.PIN}"', self.source_code)
        self.step = 'python3 -I "$GITHUB_WORKSPACE/scripts/select_sdk_release_platforms.py"'

    def git(self, *args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=self.root, text=True,
                                       stderr=subprocess.PIPE).strip()

    def commit(self, text: str, message: str = "workflow fixture") -> str:
        self.tagged.write_text(text)
        self.git("add", ".github")
        self.git("commit", "-qm", message, "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def select(self, source: str, boundary: str, *, path: str | None = None) -> subprocess.CompletedProcess:
        self.fixture_selector.write_text(self.source_code.replace(self.PIN, boundary))
        self.output.write_text("")
        env = {**os.environ, "GITHUB_WORKSPACE": str(self.root), "SOURCE_COMMIT": source,
               "GITHUB_OUTPUT": str(self.output), "PATH": path or os.environ["PATH"]}
        return subprocess.run(["bash", "-euo", "pipefail", "-c", self.step], cwd=self.root,
                              env=env, capture_output=True, text=True, timeout=10)

    def test_only_a_valid_legacy_mapping_omits_intel(self) -> None:
        legacy = self.LEGACY
        legacy_source = self.commit(legacy)
        boundary = self.commit(legacy)
        cases = [
            ("intel", "jobs:\n  sdk-intel-release:\n    name: sdk-intel-release\n    runs-on: macos-15-intel\n    steps:\n      - uses: actions/checkout@v4\n      - run: compare_sdk_archives.py\n      - uses: actions/upload-artifact@v4\n", 0, 2),
            ("legacy", legacy, 0, 1),
            ("multiple documents", legacy + "---\n" + legacy, 2, None),
            ("null runner", legacy.replace("macos-15", "null"), 2, None),
            ("mapping runner", legacy.replace("macos-15", "{}"), 2, None),
            ("missing steps", legacy.split("    steps:")[0], 2, None),
            ("malformed legacy declaration", "jobs:\n  gpu-macos-arm64: []\n", 2, None),
            ("unnamed legacy declaration", "jobs:\n  gpu-macos-arm64:\n    runs-on: macos-15\n", 2, None),
            ("missing jobs", "name: build\n", 2, None),
            ("malformed jobs", "jobs: []\n", 2, None),
            ("null jobs", "jobs: null\n", 2, None),
            ("non-hash declaration", "jobs:\n  sdk-intel-release: []\n", 2, None),
            ("null declaration", "jobs:\n  sdk-intel-release: null\n", 2, None),
            ("wrong runner", "jobs:\n  sdk-intel-release:\n    runs-on: macos-15\n", 2, None),
            ("missing runner", "jobs:\n  sdk-intel-release: {}\n", 2, None),
            ("invalid YAML", "jobs: [\n", 2, None),
        ]
        for name, text, status, count in cases:
            with self.subTest(case=name):
                head = self.commit(text)
                result = self.select(legacy_source if name == "legacy" else head, boundary)
                self.assertEqual(result.returncode, status, result.stderr)
                if count is None:
                    self.assertEqual(self.output.read_text(), "")
                else:
                    outputs = dict(line.split("=", 1) for line in self.output.read_text().splitlines())
                    self.assertEqual(outputs["legacy-only"], "true" if count == 1 else "false")
                    self.assertEqual([leg["platform"] for leg in json.loads(outputs["matrix"])["include"]],
                                     ["darwin-arm64", "darwin-x64"][:count])

    def test_android_runner_matches_pinned_and_older_tags(self) -> None:
        boundary = self.commit(self.LEGACY)
        intel = (
            "  sdk-intel-release:\n    name: sdk-intel-release\n    runs-on: macos-15-intel\n"
            "    steps:\n      - uses: actions/checkout@v4\n      - run: compare_sdk_archives.py\n"
            "      - uses: actions/upload-artifact@v4\n"
        )
        for runner in ("ubuntu-24.04", "ubuntu-latest", "ubuntu-26.04"):
            with self.subTest(runner=runner):
                source = self.commit(
                    self.LEGACY + intel + "  sdk-android-release:\n    name: sdk-android-release\n"
                    f"    runs-on: {runner}\n    steps:\n      - uses: actions/checkout@v4\n"
                    "      - uses: actions/upload-artifact@v4\n")
                result = self.select(source, boundary)
                if runner == "ubuntu-26.04":
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(self.output.read_text(), "")
                    continue
                self.assertEqual(result.returncode, 0, result.stderr)
                outputs = dict(line.split("=", 1) for line in self.output.read_text().splitlines())
                self.assertEqual([leg["platform"] for leg in json.loads(outputs["matrix"])["include"]],
                                 ["darwin-arm64", "darwin-x64", "android-arm64-v8a", "android-x86_64"])

    def test_legacy_requires_pinned_ancestry(self) -> None:
        ancestor = self.commit(self.LEGACY)
        boundary = self.commit(self.LEGACY)
        deleted = self.commit(self.LEGACY)
        renamed = self.commit(self.LEGACY + "  renamed-intel: {}\n")
        self.git("checkout", "--orphan", "unrelated")
        unrelated = self.commit(self.LEGACY, "unrelated workflow fixture")
        for source, succeeds in ((ancestor, True), (boundary, True), (deleted, False),
                                 (renamed, False), (unrelated, False), ("a" * 40, False)):
            with self.subTest(source=source):
                result = self.select(source, boundary)
                self.assertEqual(result.returncode == 0, succeeds, result.stderr)
                if succeeds:
                    self.assertIn("legacy-only=true", self.output.read_text())
                else:
                    self.assertEqual(self.output.read_text(), "")

    def test_legacy_requires_the_pinned_workflow_content(self) -> None:
        source = self.commit(self.LEGACY)
        boundary = self.commit(self.LEGACY.replace("echo fixture", "echo changed"))
        self.git("merge-base", "--is-ancestor", source, boundary)
        result = self.select(source, boundary)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match the pinned legacy workflow", result.stderr)
        self.assertEqual(self.output.read_text(), "")

    def test_duplicate_yaml_key_is_rejected(self) -> None:
        source = self.commit("jobs:\n  sdk-intel-release: {}\n  sdk-intel-release: {}\n")
        result = self.select(source, source)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.output.read_text(), "")

    def test_a_selector_crash_never_reads_as_legacy(self) -> None:
        source = self.commit(self.LEGACY)
        ruby = self.root / "ruby"
        ruby.write_text("#!/bin/sh\nexit 1\n")
        ruby.chmod(0o755)
        result = self.select(source, source, path=f"{self.root}:{os.environ['PATH']}")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.output.read_text(), "")


if __name__ == "__main__":
    unittest.main()
