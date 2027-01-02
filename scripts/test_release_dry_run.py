#!/usr/bin/env python3
"""A release dry run can never publish, never leave a tag or draft behind, and never touch a v* tag."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_dry_run as dry  # noqa: E402
import release_request as rr  # noqa: E402
import sdk_release_matrix as matrix  # noqa: E402
import verify_release_tag as vrt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"


def add_desktop_policy(root: Path) -> None:
    """Stage the desktop producer, with every leg disabled, in a fixture repository newer than that policy."""
    names = (matrix.DESKTOP_WORKFLOW, matrix.DESKTOP_TABLE_SOURCE)
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text((ROOT / name).read_text().replace('"enabled": True', '"enabled": False'))
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", *names], cwd=root, check=True)


REPOSITORY = "Generous-Corp/vellum"
DRY_TAG = "dry-run/v0.1.10/41-1"
TAG_OBJECT = "c" * 40


# What GitHub lists, besides its names and numbers, for a job of the GPU proof that ran.
RAN = {"workflow_name": "Locked macOS GPU proof", "status": "completed", "runner_id": 7, "runner_name": "fixture",
       "created_at": "2026-11-03T08:55:33Z", "started_at": "2026-11-03T08:55:35Z",
       "completed_at": "2026-11-03T09:34:41Z"}


def signer_evidence() -> dict:
    """The signer record verify_release_tag.py writes for the pinned release signer."""
    return {"principal": matrix.TRUST_PRINCIPAL, "ssh_fingerprint": matrix.TRUST_FINGERPRINT,
            "verification": f'Good "git" signature for {matrix.TRUST_PRINCIPAL} with ED25519 key '
                            f'{matrix.TRUST_FINGERPRINT}'}


def trust_record(tag: str = DRY_TAG, commit: str = "a" * 40, tag_object: str = TAG_OBJECT) -> dict:
    """The complete record verify_release_tag.py writes."""
    return {"schema": "vellum.release-trust.v1", "repository": REPOSITORY, "tag": tag,
            "source_commit": commit, "tag_object_sha": tag_object, "peeled_commit": commit,
            "tag_object_type": "tag",
            "trusted_release_signer": signer_evidence(),
            "github_actions_build_attestation": dict(matrix.TRUST_BUILD_ATTESTATION),
            "github_immutable_release_attestation": dict(matrix.TRUST_IMMUTABLE_ATTESTATION),
            "retained_controls": list(matrix.TRUST_CONTROLS)}


def release_matrix(*platforms: str) -> str:
    artifacts = {"darwin-arm64": "vellum-gpu-macos-arm64-evidence",
                 "darwin-x64": "vellum-gpu-macos-intel-evidence"}
    return json.dumps({"include": [
        {"platform": platform,
         "source_artifact": artifacts.get(platform, f"vellum-gpu-{platform}-evidence")}
        for platform in platforms
    ]})


def step_script(workflow: str, title: str) -> str:
    """The `run: |` text of the named step, dedented, read without a YAML library."""
    lines = (WORKFLOWS / workflow).read_text().splitlines()
    start = next(index for index, line in enumerate(lines) if line.strip() == f"- name: {title}")
    run = next(index for index in range(start, len(lines)) if lines[index].strip() == "run: |")
    body = []
    for line in lines[run + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) < 10:
            break
        body.append(line[10:] if line.strip() else "")
    return "\n".join(body) + "\n"


def job_text(workflow: str, job: str) -> str:
    text = (WORKFLOWS / workflow).read_text()
    start = text.index(f"\n  {job}:\n")
    following = [text.find(f"\n  {name}:\n", start + 1) for name in
                 ("validate-sdk-artifacts", "finalize-sdk-release", "clean-dry-run", "select-release-commit",
                  "sign-release-tag", "sign-dry-run-tag")]
    ends = [index for index in following if index > start]
    return text[start:min(ends) if ends else None]


# A stateful stand-in for `gh`: releases, assets and tags live in a JSON file,
# and every call is logged. It answers exactly the calls the workflow scripts
# make and fails on anything else. One publication starts it and mktemp more
# than a hundred times, so both skip `env` and `site`, and import less.
PYTHON = f"#!{sys.executable} -IS\n"
FAKE_GH = PYTHON + r'''import json, os, sys
from pathlib import Path
state_path = Path(os.environ["FAKE_GH_STATE"])
state = json.loads(state_path.read_text())
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")
repo = os.environ["GITHUB_REPOSITORY"]
def save():
    state_path.write_text(json.dumps(state))
def option(name):
    return args[args.index(name) + 1] if name in args else None
def release_by_id(rid):
    return next(r for r in state["releases"] if r["id"] == rid)
if args[:2] == ["release", "create"]:
    tag = args[2]
    if tag not in state["tags"]:
        sys.exit("tag missing")
    state["next"] += 1
    state["releases"].append({"id": state["next"], "tag_name": tag, "name": option("--title"),
                              "body": Path(option("--notes-file")).read_text(), "draft": "--draft" in args,
                              "immutable": "--draft" not in args, "prerelease": False,
                              "published_at": None if "--draft" in args else "2026-11-04T00:00:00Z",
                              "assets": []})
    save(); sys.exit(0)
if args[:2] == ["release", "upload"]:
    import hashlib
    tag, path = args[2], Path(args[3])
    release = next(r for r in state["releases"] if r["tag_name"] == tag)
    data = path.read_bytes()
    state["next"] += 1
    release["assets"].append({"id": state["next"], "name": path.name, "size": len(data), "state": "uploaded",
                              "digest": "sha256:" + hashlib.sha256(data).hexdigest()})
    save(); sys.exit(0)
if args[:2] == ["release", "verify"]:
    tag = args[2]
    release = next(r for r in state["releases"] if r["tag_name"] == tag)
    if "--format" in args:
        from urllib.parse import quote
        print(json.dumps({"verificationResult": {"statement": {
            "predicate": {"repository": repo, "tag": tag},
            "subject": [{"uri": f"pkg:github/{repo}@{quote(tag, safe='')}",
                         "digest": {"sha1": os.environ.get("TAG_OBJECT_SHA", state["tag_objects"].get(tag, "c" * 40))}}]
        }}}))
    sys.exit(0)
if args[:2] == ["release", "verify-asset"]:
    sys.exit(0)
if args[:1] == ["release"]:
    sys.exit("fake gh: a release command a dry run must never reach: " + " ".join(args))
if args[:1] != ["api"]:
    sys.exit("fake gh: unexpected " + " ".join(args))
method = option("--method") or "GET"
path = next(a for a in args[1:] if a.startswith("repos/"))
jq = option("--jq")
if path == f"repos/{repo}/immutable-releases":
    if state.get("fail_guard_after_promotion") and state.get("promotion_count", 0) >= state.get("fail_guard_after_promotion_at", 1):
        print("false" if jq == ".enabled" else json.dumps({"enabled": False, "enforced_by_owner": False})); sys.exit(0)
    print("true" if jq == ".enabled" else json.dumps({"enabled": True, "enforced_by_owner": False})); sys.exit(0)
if path == f"repos/{repo}/rulesets?includes_parents=true&per_page=100":
    print(json.dumps([state["rulesets"]])); sys.exit(0)
if path.startswith(f"repos/{repo}/rulesets/"):
    print(json.dumps(next(rule for rule in state["rulesets"] if rule["id"] == int(path.rsplit("/", 1)[1]))))
    sys.exit(0)
if path == f"repos/{repo}/contents/provenance/retired-release-tags.json":
    if method != "GET" or option("-H") != "Accept: application/vnd.github.raw+json" or option("-f") != "ref=refs/heads/main":
        sys.exit("retirement lookup must read the raw record from main")
    state["retirement_reads"] += 1
    retired = state["retire_on_read"]
    tags = [{"tag": tag} for tag in state["tags"]] if retired and state["retirement_reads"] >= retired else []
    save()
    print(json.dumps({"schema": "vellum.retired-release-tags.v1", "tags": tags}))
    sys.exit(0)
if path.startswith(f"repos/{repo}/actions/runs/"):
    run = state["runs"].get(path.rsplit("/", 1)[1])
    if run is None:
        sys.exit(1)
    print("\t".join([run["path"], run["event"], run["head_branch"], run["head_sha"]])); sys.exit(0)
if path.startswith(f"repos/{repo}/git/tags/"):
    print(state["tag_objects"][path.rsplit("/", 1)[1]]); sys.exit(0)
if path.startswith(f"repos/{repo}/git/ref/tags/"):
    tag = path[len(f"repos/{repo}/git/ref/tags/"):]
    if tag not in state["tags"]:
        sys.exit(1)
    print(f"tag\t{state['tags'][tag]}" if jq else json.dumps({"object": {"type": "tag", "sha": state["tags"][tag]}}))
    sys.exit(0)
if method == "DELETE" and path.startswith(f"repos/{repo}/git/refs/tags/"):
    state["tags"].pop(path[len(f"repos/{repo}/git/refs/tags/"):]); save(); sys.exit(0)
if path.startswith(f"repos/{repo}/releases?"):
    if state.get("fail_after_promotion_scan") and state.get("promotion_count", 0) >= 1:
        sys.exit("fake gh: post-promotion scan failed")
    if state.get("retire_during_latest_scan") and state["published"] and not state["retire_triggered"]:
        state["retire_on_read"] = state["retirement_reads"] + 1
        state["retire_triggered"] = True
        save()
    # Pages are cut by position, so a draft another job deletes after page one shifts the rest.
    if state.get("never_settles_after", 99) <= state.get("promotion_count", 0):
        state["next"] += 1
        state["releases"].append({"id": state["next"], "tag_name": "other", "draft": True, "assets": []})
    size = state.get("page_size") or len(state["releases"]) or 1
    pages = [state["releases"][:size]]
    gone = state.pop("deleted_after_page_one", None)
    state["releases"] = [r for r in state["releases"] if r["id"] != gone]
    while state["releases"][size * len(pages):]:
        pages.append(state["releases"][size * len(pages):][:size])
    save()
    print(json.dumps(pages)); sys.exit(0)
if path.startswith(f"repos/{repo}/releases/tags/"):
    tag = path[len(f"repos/{repo}/releases/tags/"):]
    print(json.dumps(next(r for r in state["releases"] if r["tag_name"] == tag)))
    sys.exit(0)
if path == f"repos/{repo}/releases/latest":
    if state.get("fail_latest_read") and state.get("promotion_count", 0) >= 1:
        sys.exit("fake gh: latest read failed")
    latest_id = state.get("latest_id")
    if latest_id is None:
        sys.exit("latest release was never promoted")
    if state.get("malformed_latest_read") and state.get("promotion_count", 0) >= 1:
        print("{}")
        sys.exit(0)
    print(json.dumps(release_by_id(latest_id)))
    sys.exit(0)
if method == "DELETE" and path.startswith(f"repos/{repo}/releases/assets/"):
    aid = int(path.rsplit("/", 1)[1])
    for release in state["releases"]:
        release["assets"] = [a for a in release["assets"] if a["id"] != aid]
    save(); sys.exit(0)
if path.startswith(f"repos/{repo}/releases/") and path.rsplit("/", 1)[1].isdigit():
    rid = int(path.rsplit("/", 1)[1])
    if method == "DELETE":
        state["releases"] = [r for r in state["releases"] if r["id"] != rid]; save(); sys.exit(0)
    release = release_by_id(rid)
    if method == "PATCH":
        if "draft=false" in args:
            state["published"].append(rid)
            release.update(draft=False, immutable=True, published_at="2026-11-04T00:00:00Z")
        if "-f" in args and "make_latest=true" in args:
            state["promotion_count"] = state.get("promotion_count", 0) + 1
            if state.get("retire_during_promotion"):
                state["retire_on_read"] = state["retirement_reads"] + 1
                state["retire_during_promotion"] = False
            state["latest_id"] = rid
        if "-f" in args and "make_latest=false" in args and state.get("latest_id") == rid:
            if state.get("fail_rollback"):
                sys.exit("fake gh: rollback failed")
            if not state.get("ineffective_rollback"):
                state["latest_id"] = None
        save()
    print(json.dumps(release)); sys.exit(0)
sys.exit("fake gh: unexpected api " + " ".join(args))
'''


MKTEMP = PYTHON + r'''import os, sys
args = sys.argv[1:]
directory = "-d" in args
template = next((a for a in args if a != "-d"), None)
if template is None:
    template = os.path.join(os.environ.get("TMPDIR", "/tmp"), "tmp.XXXXXX")
start = template.index("XXX")
prefix, suffix = template[:start], template[start:].lstrip("X")
while True:
    path = prefix + os.urandom(6).hex() + suffix
    try:
        if directory:
            os.mkdir(path, 0o700)
        else:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
        break
    except FileExistsError:
        pass
print(path)
'''


class FakeGitHub:
    def __init__(self, case: unittest.TestCase, tags: dict[str, str], releases: list | None = None,
                 runs: dict | None = None, tag_objects: dict | None = None,
                 rulesets: list | None = None, *, retire_on_read: int = 0,
                 retire_during_latest_scan: bool = False,
                 retire_during_promotion: bool = False,
                 fail_guard_after_promotion: bool = False,
                 fail_rollback: bool = False,
                 fail_after_promotion_scan: bool = False,
                 fail_latest_read: bool = False,
                 malformed_latest_read: bool = False,
                 ineffective_rollback: bool = False,
                 initial_latest_id: int | None = None) -> None:
        temporary = tempfile.TemporaryDirectory()
        case.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "bin").mkdir()
        gh = self.root / "bin/gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        # GNU mktemp (the runners') accepts a suffix after the X's; BSD's does not.
        shim = self.root / "bin/mktemp"
        shim.write_text(MKTEMP)
        shim.chmod(0o755)
        # The attestation wait after a publication sleeps; the stand-in never needs it.
        nap = self.root / "bin/sleep"
        nap.write_text("#!/bin/sh\nexit 0\n")
        nap.chmod(0o755)
        self.state = self.root / "state.json"
        self.state.write_text(json.dumps({"tags": tags, "releases": releases or [], "published": [], "next": 100,
                                          "runs": runs or {}, "tag_objects": tag_objects or {},
                                          "rulesets": rulesets or [], "retire_on_read": retire_on_read,
                                          "retirement_reads": 0, "latest_id": initial_latest_id,
                                          "promotion_count": 0,
                                          "retire_during_latest_scan": retire_during_latest_scan,
                                          "retire_triggered": False,
                                          "retire_during_promotion": retire_during_promotion,
                                          "fail_guard_after_promotion": fail_guard_after_promotion,
                                          "fail_rollback": fail_rollback,
                                          "fail_after_promotion_scan": fail_after_promotion_scan,
                                          "fail_latest_read": fail_latest_read,
                                          "malformed_latest_read": malformed_latest_read,
                                          "ineffective_rollback": ineffective_rollback}))
        self.log = self.root / "calls.log"
        self.log.write_text("")

    def env(self, **extra: str) -> dict[str, str]:
        return {**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}", "FAKE_GH_STATE": str(self.state),
                "FAKE_GH_LOG": str(self.log), "GITHUB_REPOSITORY": REPOSITORY, "GH_TOKEN": "fake",
                "GITHUB_STEP_SUMMARY": str(self.root / "summary.md"), **extra}

    def change(self, **state: object) -> None:
        self.state.write_text(json.dumps({**self.current(), **state}))

    def calls(self) -> list[list[str]]:
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def current(self) -> dict:
        return json.loads(self.state.read_text())


class PublishStep(unittest.TestCase):
    """sdk-release's publish step, run for real against a stand-in GitHub."""

    def test_intel_publication_contract_includes_companions_without_web_payload(self) -> None:
        done, github = self.run_publish("true", tag="dry-run/v0.2.14/41-1",
                                        platforms=("darwin-arm64", "darwin-x64"))
        self.assertEqual(done.returncode, 0, done.stderr)
        release, = github.current()["releases"]
        self.assertTrue(release["draft"])
        self.assertEqual({asset["name"] for asset in release["assets"]
                          if "darwin-x64" in asset["name"]}, {
            "vellum-sdk-0.2.14-darwin-x64.tar.gz",
            "vellum-sdk-0.2.14-darwin-x64-provider.dSYM.zip",
            "sdk-verification-darwin-x64.json",
            "sdk-installed-validation-darwin-x64.json",
            "vellum-gpu-runtime-0.2.14-darwin-x64.tar.gz",
            "vellum-rmlui-sdk-0.2.14-darwin-x64.tar.gz",
            "gpu-runtime-verification-darwin-x64.json",
            "rmlui-sdk-verification-darwin-x64.json",
            "vellum-gpu-runtime-darwin-x64.sha256",
            "vellum-rmlui-sdk-darwin-x64.sha256",
        })

    def test_retained_v0213_publishes_only_the_original_companions(self) -> None:
        platforms = ("darwin-arm64", "darwin-x64")
        done, github = self.run_publish("true", tag="dry-run/v0.2.13/41-1",
                                        platforms=platforms, universal=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        release, = github.current()["releases"]
        assets = {asset["name"] for asset in release["assets"]}
        for platform in (*platforms, "darwin-universal"):
            self.assertIn(f"vellum-sdk-0.2.13-{platform}.tar.gz", assets)
        self.assertEqual({name for name in assets if "gpu-runtime" in name or "rmlui-sdk" in name}, {
            "vellum-gpu-runtime-0.2.13-darwin-arm64.tar.gz", "gpu-runtime-verification.json",
            "vellum-gpu-runtime.sha256", "vellum-rmlui-sdk-0.2.13-darwin-arm64.tar.gz",
            "rmlui-sdk-verification.json", "vellum-rmlui-sdk.sha256",
        })

    def test_v0214_refuses_a_missing_universal_companion(self) -> None:
        missing = "vellum-rmlui-sdk-0.2.14-darwin-universal.tar.gz"
        done, github = self.run_publish("true", tag="dry-run/v0.2.14/41-1",
                                        platforms=("darwin-arm64", "darwin-x64"),
                                        universal=True, missing=missing)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(missing, done.stderr)
        self.assertEqual(github.current()["published"], [])

    def run_publish(self, dry_run: str | None, tag: str = DRY_TAG, script: str | None = None,
                    github: "FakeGitHub | None" = None, platforms: tuple[str, ...] = ("darwin-arm64",),
                    *, universal: bool = False, missing: str | None = None):
        github = github or FakeGitHub(self, {tag: TAG_OBJECT})
        temp = github.root / "runner-temp"
        version = "0.1.10" if tag.startswith("publish-rehearsal/") else dry.identity(tag)[1]
        trusted = temp / "trusted"
        trusted.mkdir(parents=True, exist_ok=True)
        (trusted / "install.sh").write_bytes(b"#!/bin/sh\n")
        (trusted / "install_core.py").write_bytes(b"print(1)\n")
        (temp / "immutable-release-preflight.json").write_text("{}\n")
        trust = trust_record(tag)
        (temp / "release-trust.json").write_text(json.dumps(trust))
        for platform in (*platforms, *(("darwin-universal",) if universal else ())):
            gpu = temp / "gpu" / platform
            validation = trusted / f"vellum-trusted-sdk-validation-{platform}"
            for directory in (gpu, validation):
                directory.mkdir(parents=True, exist_ok=True)
            companions = ()
            if platform == "darwin-arm64" or (version == "0.2.14" and platform.startswith("darwin-")):
                companions = ("vellum-gpu-runtime", "vellum-rmlui-sdk")
            for kind in ("vellum-sdk", *companions):
                name = f"{kind}-{version}-{platform}.tar.gz"
                if name != missing:
                    (gpu / name).write_bytes(f"{kind} {platform}".encode())
            if platform.startswith("darwin-"):
                (gpu / f"vellum-sdk-{version}-{platform}-provider.dSYM.zip").write_bytes(b"provider dsym")
            if platform == "darwin-universal":
                (gpu / "universal-assembly-verification.json").write_text("{}")
            evidence = [f"trusted-{kind.removeprefix('vellum-')}-verification" for kind in companions]
            if platform == "darwin-arm64":
                evidence.append("web-payload")
            for name in ("trusted-sdk-verification", "trusted-sdk-installed-validation", *evidence):
                (validation / f"{name}.json").write_text(json.dumps({"target": platform}))
            (validation / "validation-release-trust.json").write_text(json.dumps(trust))
            for kind in companions:
                (validation / f"{kind}.sha256").write_text("sums\n")
        env = github.env(RUNNER_TEMP=str(temp), RELEASE_TAG=tag, RELEASE_VERSION=version,
                         RELEASE_MATRIX=release_matrix(*platforms),
                         RELEASE_NAME=f"Vellum {version} SDK" if tag.startswith("v")
                         else f"Vellum {version} experimental SDK (release dry run)",
                         GITHUB_SHA=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                         TAG_OBJECT_SHA=TAG_OBJECT, SOURCE_COMMIT="a" * 40,
                         VALIDATED_TAG_OBJECT_SHA=TAG_OBJECT)
        for command in ("checksums", "bind-trust"):
            subprocess.run([sys.executable, "-I", "scripts/sdk_release_matrix.py", command],
                           cwd=ROOT, env=env, capture_output=True, text=True, check=True)
        if dry_run is not None:
            env["DRY_RUN"] = dry_run
        else:
            env.pop("DRY_RUN", None)
        text = script if script is not None else step_script("sdk-release.yml",
                                                              "Publish only through live no-bypass controls")
        done = subprocess.run(["bash", "-eo", "pipefail", "-c", text], cwd=ROOT, env=env, capture_output=True,
                              text=True, check=False)
        return done, github

    def test_a_dry_run_builds_and_verifies_the_draft_and_never_publishes(self) -> None:
        done, github = self.run_publish("true")
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        calls = github.calls()
        self.assertIn("--draft", next(call for call in calls if call[:2] == ["release", "create"]))
        uploaded = sorted(asset["name"] for asset in github.current()["releases"][0]["assets"])
        self.assertEqual(uploaded, sorted([
            "vellum-sdk-0.1.10-darwin-arm64.tar.gz", "vellum-sdk-0.1.10-darwin-arm64-provider.dSYM.zip",
            "install.sh", "install_core.py", "SHA256SUMS",
            "sdk-verification.json", "sdk-installed-validation.json", "web-payload.json", "release-trust.json",
            "immutable-release-preflight.json", "release-tag-protection.json", "release-assets-verification.json",
            "vellum-gpu-runtime-0.1.10-darwin-arm64.tar.gz", "vellum-gpu-runtime.sha256",
            "gpu-runtime-verification.json", "vellum-rmlui-sdk-0.1.10-darwin-arm64.tar.gz",
            "vellum-rmlui-sdk.sha256", "rmlui-sdk-verification.json"]))
        self.assertEqual(github.current()["published"], [])
        self.assertFalse(any(call[:2] == ["release", "verify"] for call in calls))
        self.assertFalse(any("draft=false" in call for call in calls))
        self.assertTrue(github.current()["releases"][0]["draft"])

    def test_one_draft_covers_a_two_platform_matrix(self) -> None:
        # The first target carries the companion archives; the second publishes only its SDK.
        platforms = ("darwin-arm64", "linux-x64")
        done, github = self.run_publish("true", platforms=platforms)
        self.assertEqual(done.returncode, 0, done.stderr)
        releases = github.current()["releases"]
        self.assertEqual(len(releases), 1)
        uploaded = {asset["name"] for asset in releases[0]["assets"]}
        root = github.root / "runner-temp"
        lines = []
        for platform in platforms:
            companions = self.assertIn if platform == "darwin-arm64" else self.assertNotIn
            for kind in ("vellum-sdk", "vellum-gpu-runtime", "vellum-rmlui-sdk"):
                name = f"{kind}-0.1.10-{platform}.tar.gz"
                (self.assertIn if kind == "vellum-sdk" else companions)(name, uploaded)
                if kind == "vellum-sdk":
                    lines.append(f"{hashlib.sha256(f'{kind} {platform}'.encode()).hexdigest()}  {name}")
            if platform.startswith("darwin-"):
                sidecar = f"vellum-sdk-0.1.10-{platform}-provider.dSYM.zip"
                lines.append(f"{hashlib.sha256((root / 'gpu' / platform / sidecar).read_bytes()).hexdigest()}  {sidecar}")
            suffix = "" if platform == "darwin-arm64" else f"-{platform}"
            for name in ("sdk-verification", "sdk-installed-validation"):
                self.assertIn(f"{name}{suffix}.json", uploaded)
            for name in ("web-payload", "gpu-runtime-verification", "rmlui-sdk-verification"):
                companions(f"{name}{suffix}.json", uploaded)
            for kind in ("vellum-gpu-runtime", "vellum-rmlui-sdk"):
                companions(f"{kind}{suffix}.sha256", uploaded)
        for name in ("install.sh", "install_core.py"):
            lines.append(f"{hashlib.sha256((root / 'trusted' / name).read_bytes()).hexdigest()}  {name}")
        self.assertEqual((root / "trusted/SHA256SUMS").read_text().splitlines(), sorted(lines))
        recorded = json.loads((root / "release-trust.json").read_text())
        if platforms == ("darwin-arm64",):
            self.assertNotIn("platforms", recorded)
        else:
            self.assertEqual(recorded["platforms"], list(platforms))
        verification = json.loads((root / "release-assets-verification.json").read_text())
        self.assertEqual(set(verification["assets"]), uploaded - {"release-assets-verification.json"})

    def test_a_second_run_resumes_a_draft_that_holds_the_verification_record(self) -> None:
        # Publish rehearsal run 42572076591: a run resuming a complete draft
        # found the earlier run's release-assets-verification.json and stopped.
        first, github = self.run_publish("true")
        self.assertEqual(first.returncode, 0, first.stderr[-1500:])
        names = [asset["name"] for asset in github.current()["releases"][0]["assets"]]
        self.assertIn("release-assets-verification.json", names)
        second, github = self.run_publish("true", github=github)
        self.assertEqual(second.returncode, 0, second.stderr[-1500:])
        self.assertEqual(len(github.current()["releases"]), 1)
        self.assertEqual(sorted(asset["name"] for asset in github.current()["releases"][0]["assets"]),
                         sorted(names))
        self.assertEqual(github.current()["published"], [])

    def test_six_platform_rehearsal_resumes_with_the_same_link_free_notes(self) -> None:
        platforms = ("darwin-arm64", "darwin-x64", "windows-x64", "windows-arm64", "linux-x64", "linux-arm64")
        tag = "publish-rehearsal/41-2"
        first, github = self.run_publish("true", tag=tag, platforms=platforms)
        self.assertEqual(first.returncode, 0, first.stderr[-2000:])
        release = github.current()["releases"][0]
        self.assertEqual(release["body"], "Publish rehearsal: synthetic assets, not an SDK. Deleted when the run ends.\n")
        expected_assets = {"install.sh", "install_core.py", "SHA256SUMS", "release-trust.json",
                           "immutable-release-preflight.json", "release-tag-protection.json"}
        for platform in platforms:
            suffix = "" if platform == "darwin-arm64" else f"-{platform}"
            expected_assets.update({f"vellum-sdk-0.1.10-{platform}.tar.gz"})
            if platform == "darwin-arm64":
                expected_assets.update({f"vellum-gpu-runtime-0.1.10-{platform}.tar.gz",
                                        f"vellum-rmlui-sdk-0.1.10-{platform}.tar.gz",
                                        f"gpu-runtime-verification{suffix}.json",
                                        f"rmlui-sdk-verification{suffix}.json",
                                        f"vellum-gpu-runtime{suffix}.sha256",
                                        f"vellum-rmlui-sdk{suffix}.sha256"})
            expected_assets.update({f"sdk-verification{suffix}.json", f"sdk-installed-validation{suffix}.json"})
            if platform.startswith("darwin-"):
                expected_assets.add(f"vellum-sdk-0.1.10-{platform}-provider.dSYM.zip")
            if platform == "darwin-arm64":
                expected_assets.add(f"web-payload{suffix}.json")
        expected_assets.add("release-assets-verification.json")
        self.assertEqual(len(release["assets"]), len(expected_assets))
        self.assertEqual(len(release["assets"]), 34)
        for platform in ("darwin-arm64", "darwin-x64"):
            self.assertIn(f"vellum-sdk-0.1.10-{platform}-provider.dSYM.zip",
                          {asset["name"] for asset in release["assets"]})
        self.assertEqual({asset["name"] for asset in release["assets"]}, expected_assets)
        before = len(github.calls())
        second, _ = self.run_publish("publish-rehearsal", tag=tag, github=github, platforms=platforms)
        self.assertEqual(second.returncode, 0, second.stderr[-2000:])
        self.assertEqual(github.current()["published"], [101])
        self.assertEqual(github.current()["releases"][0]["body"], release["body"])
        self.assertFalse(any(call[:2] == ["release", "create"] for call in github.calls()[before:]))
        self.assertFalse(any("make_latest=true" in call for call in github.calls()[before:]))

    def test_a_failing_report_only_ruleset_read_does_not_stop_the_dry_run(self) -> None:
        # The newest-freeze lookup is report-only: when it fails (here a
        # python3 that refuses that one inline script), the dry run still
        # builds and verifies the draft, and still never publishes.
        real = subprocess.run(["bash", "-c", "command -v python3"], capture_output=True, text=True).stdout.strip()
        shim_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [path.unlink() for path in shim_dir.iterdir()] and shim_dir.rmdir())
        shim = shim_dir / "python3"
        shim.write_text(f'#!/bin/sh\nif [ "$1" = -I ] && [ "$2" = - ] && [ -d "$3" ]; then exit 3; fi\nexec {real} "$@"\n')
        shim.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{shim_dir}:{old_path}"
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        done, github = self.run_publish("true")
        self.assertEqual(done.returncode, 0, done.stderr[-1500:])
        self.assertIn("did not verify the newest frozen tag", done.stdout + done.stderr)
        self.assertEqual(github.current()["published"], [])
        self.assertEqual(len(github.current()["releases"][0]["assets"]), 18)

    def test_an_unset_or_unexpected_flag_never_publishes(self) -> None:
        for value in (None, "", "yes", "TRUE"):
            with self.subTest(value=value):
                _, github = self.run_publish(value)
                self.assertEqual(github.current()["published"], [])

    def test_removing_the_guard_would_publish(self) -> None:
        # The control: with the guard removed, the same harness records the
        # publication, so its silence above means the dry run did not publish.
        text = step_script("sdk-release.yml", "Publish only through live no-bypass controls")
        stop = text.index('echo "release dry run: $RELEASE_TAG verified as a draft; not published"')
        guard = text[text.rindex("  if [", 0, stop):text.index(
            "  # GitHub exposes no revision/ETag precondition")]
        self.assertIn('if [ "$DRY_RUN" = true ]; then', guard)
        _, github = self.run_publish("true", script=text.replace(guard, ""))
        self.assertEqual(github.current()["published"], [101])

    def test_a_publish_rehearsal_publishes_its_own_draft(self) -> None:
        # release-publish-rehearsal.yml's mode: the same step creates the
        # draft, publishes it, and goes on to the post-publish checks, which
        # this stand-in accepts.
        done, github = self.run_publish("publish-rehearsal", tag="publish-rehearsal/41-1")
        self.assertEqual(github.current()["published"], [101])
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        patch = next(call for call in github.calls() if "draft=false" in call)
        self.assertIn("make_latest=false", patch)
        self.assertFalse(any("make_latest=true" in call for call in github.calls()))

    def test_a_verified_real_release_becomes_latest(self) -> None:
        tag = "v0.1.10"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        done, github = self.run_publish("false", tag=tag, github=FakeGitHub(self, {tag: TAG_OBJECT}, rulesets=[ruleset]))
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertTrue(any("make_latest=true" in call for call in github.calls()))
        self.assertEqual(github.current()["releases"][0]["tag_name"], tag)

    def test_an_older_release_is_not_promoted(self) -> None:
        tag = "v0.1.10"
        newer = {"id": 7, "tag_name": "v0.1.11", "name": "newer", "body": "", "draft": False,
                 "immutable": True, "prerelease": False, "published_at": "2026-11-05T00:00:00Z", "assets": []}
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        github = FakeGitHub(self, {tag: TAG_OBJECT, "v0.1.11": TAG_OBJECT}, [newer], rulesets=[ruleset])
        done, _ = self.run_publish("false", tag=tag, github=github)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertFalse(any("make_latest=true" in call for call in github.calls()))

    def test_promotion_text_follows_attestation_verification(self) -> None:
        text = step_script("sdk-release.yml", "Publish only through live no-bypass controls")
        self.assertLess(text.index("scripts/verify_release_attestation.py"), text.index("make_latest=true"))
        self.assertLess(text.index("--require-published --require-immutable"), text.index("make_latest=true"))

    def test_latest_promotion_serializes_all_release_tags(self) -> None:
        job = job_text("sdk-release.yml", "finalize-sdk-release")
        self.assertEqual({self.exclusion_group("finalize-sdk-release", tag) for tag in ("v0.2.12", "v0.2.13")},
                         {"sdk-release-finalize"})
        self.assertIn("cancel-in-progress: false", job)
        text = (WORKFLOWS / "sdk-release.yml").read_text()
        self.assertIn("releases-after-latest.json", text)
        self.assertIn("was superseded during latest promotion", text)
        self.assertIn("restore_latest", text)
        self.assertIn("published release record does not match the verified release", text)
        self.assertIn("non-unique IDs or tags", text)
        self.assertIn("latest promotion latest read failed", text)
        self.assertIn("latest promotion readback failed", text)

    def exclusion_group(self, job: str, tag: str) -> str:
        """The group Actions would put this job in for a source run of this tag."""
        concurrency = re.search(r"^    concurrency:\n      group: (.+)\n      cancel-in-progress: (.+)$",
                                job_text("sdk-release.yml", job), re.MULTILINE)
        self.assertIsNotNone(concurrency, job)
        self.assertEqual(concurrency.group(2), "false", job)
        branch = r"github\.event\.workflow_run\.head_branch"
        # Only this form is understood, so a run ID, an attempt or another
        # tag-dependent part in the group fails here.
        group = re.fullmatch(rf"\$\{{\{{ startsWith\({branch}, '([^']+)'\) && "
                             rf"format\('([^'{{}}]+)\{{0\}}', {branch}\) \|\| '([^']+)' \}}\}}", concurrency.group(1))
        self.assertIsNotNone(group, concurrency.group(1))
        prefix, dry_run, release = group.groups()
        # Actions compares both the prefix and the group name without case.
        return (dry_run + tag if tag.casefold().startswith(prefix.casefold()) else release).casefold()

    def test_a_dry_run_never_shares_a_release_group(self) -> None:
        jobs = ("finalize-sdk-release", "clean-dry-run")
        releases = {self.exclusion_group(job, tag) for job in jobs for tag in ("v0.2.12", "v0.2.13", "v10.0.0")}
        self.assertEqual(releases, {"sdk-release-finalize"})
        dry_runs = ("dry-run/v0.2.12/51499837468-1", "dry-run/v0.2.12/51499837468-2", "dry-run/v0.2.13/7-1")
        # One dry run's finalizer and cleanup exclude each other in either order.
        groups = [{self.exclusion_group(job, tag) for job in jobs} for tag in dry_runs]
        for tag, shared in zip(dry_runs, groups):
            with self.subTest(tag):
                self.assertEqual(len(shared), 1)
                self.assertTrue(shared.isdisjoint(releases))
        self.assertEqual(len(set.union(*groups)), len(dry_runs))
        # No other job takes a concurrency group.
        self.assertEqual((WORKFLOWS / "sdk-release.yml").read_text().count("concurrency:"), len(jobs))

    def test_promotion_must_change_latest_state(self) -> None:
        tag = "v0.1.10"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        done, github = self.run_publish("false", tag=tag,
                                        github=FakeGitHub(self, {tag: TAG_OBJECT}, rulesets=[ruleset]))
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertEqual(github.current()["latest_id"], github.current()["releases"][0]["id"])
        script = step_script("sdk-release.yml", "Publish only through live no-bypass controls")
        ineffective = script.replace("-f make_latest=true", "-f make_latest=false")
        done, github = self.run_publish("false", tag=tag, script=ineffective,
                                        github=FakeGitHub(self, {tag: TAG_OBJECT}, rulesets=[ruleset]))
        self.assertNotEqual(done.returncode, 0)
        self.assertIsNone(github.current()["latest_id"])

    def test_failed_published_asset_verification_never_promotes(self) -> None:
        script = step_script("sdk-release.yml", "Publish only through live no-bypass controls")
        needle = ("python3 scripts/verify_release_assets.py " + "\\\n"
                  + '  --release-json "$RUNNER_TEMP/release-published.json"')
        mutation = "python3 - \"$RUNNER_TEMP/release-published.json\" <<'PY'\n"
        mutation += "import json\nimport sys\nfrom pathlib import Path\n"
        mutation += "path = Path(sys.argv[1])\nrelease = json.loads(path.read_text())\n"
        mutation += "release[\"immutable\"] = False\npath.write_text(json.dumps(release))\nPY\n"
        mutation += needle
        self.assertIn(needle, script)
        tag = "v0.1.10"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        done, github = self.run_publish("false", tag=tag,
                                        script=script.replace(needle, mutation, 1),
                                        github=FakeGitHub(self, {tag: TAG_OBJECT}, rulesets=[ruleset]))
        self.assertNotEqual(done.returncode, 0)
        self.assertIsNone(github.current()["latest_id"])

    def test_noncanonical_higher_tag_cannot_suppress_promotion(self) -> None:
        tag = "v0.1.10"
        noncanonical = {"id": 7, "tag_name": "v01.1.11", "name": "newer", "body": "", "draft": False,
                        "immutable": True, "prerelease": False, "published_at": "2026-11-05T00:00:00Z", "assets": []}
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        github = FakeGitHub(self, {tag: TAG_OBJECT, noncanonical["tag_name"]: TAG_OBJECT}, [noncanonical], rulesets=[ruleset])
        done, _ = self.run_publish("false", tag=tag, github=github)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertEqual(github.current()["latest_id"], github.current()["releases"][-1]["id"])

    def test_incomplete_higher_release_metadata_fails_closed(self) -> None:
        tag = "v0.1.10"
        incomplete = {"id": 7, "tag_name": "v0.1.11", "name": "newer", "body": "", "draft": False,
                      "immutable": True, "prerelease": False, "published_at": None, "assets": []}
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        github = FakeGitHub(self, {tag: TAG_OBJECT, incomplete["tag_name"]: TAG_OBJECT}, [incomplete], rulesets=[ruleset])
        done, _ = self.run_publish("false", tag=tag, github=github)
        self.assertNotEqual(done.returncode, 0)
        self.assertIsNone(github.current()["latest_id"])
        self.assertFalse(any("make_latest=true" in call for call in github.calls()))

    def test_legacy_stable_retries_keep_metadata_through_the_publish_branch(self) -> None:
        from test_sdk_release_draft_lookup import LEGACY_NOTES

        tag = "v0.1.10"
        name = "Vellum 0.1.10 experimental SDK"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        for draft in (True, False):
            with self.subTest(draft=draft):
                existing = {"id": 7, "tag_name": tag, "name": name, "body": LEGACY_NOTES, "draft": draft,
                            "immutable": not draft, "prerelease": False,
                            "published_at": None if draft else "2026-11-04T00:00:00Z", "assets": []}
                github = FakeGitHub(self, {tag: TAG_OBJECT}, [existing], rulesets=[ruleset])
                done, _ = self.run_publish("false", tag=tag, github=github)
                if draft:
                    self.assertEqual(done.returncode, 0, done.stderr[-2000:])
                else:
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn("release download", done.stderr)
                state = github.current()
                self.assertEqual(state["published"], [7] if draft else [])
                self.assertEqual(state["releases"][0]["name"], name)
                self.assertEqual(state["releases"][0]["body"], LEGACY_NOTES)
                calls = github.calls()
                self.assertFalse(any(call[:2] == ["release", "create"] for call in calls))
                if draft:
                    self.assertEqual(len(state["releases"][0]["assets"]), 18)
                else:
                    self.assertFalse(any(call[:2] == ["release", "upload"] or
                                         "PATCH" in call or "DELETE" in call for call in calls))

    def test_retirement_after_workflow_start_prevents_release_writes(self) -> None:
        tag = "v0.1.10"
        self.assertNotIn(tag, vrt.retired_release_tags(vrt.RETIRED_RELEASE_TAGS))
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        for retire_on_read in (1, 2):
            with self.subTest(retire_on_read=retire_on_read):
                github = FakeGitHub(self, {tag: TAG_OBJECT}, rulesets=[ruleset], retire_on_read=retire_on_read)
                done, _ = self.run_publish("false", tag=tag, github=github)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(f"release tag {tag!r} is retired", done.stderr)
                state = github.current()
                self.assertEqual(state["retirement_reads"], retire_on_read)
                self.assertEqual(state["releases"], [])
                self.assertEqual(state["published"], [])
                calls = github.calls()
                self.assertEqual(any(f"repos/{REPOSITORY}/releases?per_page=100" in call for call in calls),
                                 retire_on_read == 2)
                self.assertFalse(any(call[:2] in (["release", "create"], ["release", "upload"])
                                     or {"POST", "PATCH", "DELETE", "PUT"}.intersection(call)
                                     for call in calls))

    def test_retirement_during_latest_scan_prevents_promotion(self) -> None:
        tag = "v0.1.10"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        github = FakeGitHub(self, {tag: TAG_OBJECT}, rulesets=[ruleset], retire_during_latest_scan=True)
        done, _ = self.run_publish("false", tag=tag, github=github)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f"release tag {tag!r} is retired", done.stderr)
        self.assertIsNone(github.current()["latest_id"])
        self.assertFalse(any("make_latest=true" in call for call in github.calls()))

    def test_retirement_during_promotion_is_reverted(self) -> None:
        tag = "v0.1.10"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        github = FakeGitHub(self, {tag: TAG_OBJECT}, rulesets=[ruleset], retire_during_promotion=True)
        done, _ = self.run_publish("false", tag=tag, github=github)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("promotion reverted", done.stdout + done.stderr)
        self.assertIsNone(github.current()["latest_id"])
        self.assertTrue(any("make_latest=false" in call for call in github.calls()))

    def test_recovery_preserves_preexisting_latest_on_scan_or_read_failure(self) -> None:
        tag = "v0.1.10"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        old = {"id": 7, "tag_name": "v0.1.9", "name": "old", "body": "", "draft": False,
               "immutable": True, "prerelease": False, "published_at": "2026-11-04T00:00:00Z", "assets": []}
        for failure in ("fail_after_promotion_scan", "fail_latest_read"):
            with self.subTest(failure=failure):
                github = FakeGitHub(self, {tag: TAG_OBJECT, "v0.1.9": TAG_OBJECT}, [old],
                                    rulesets=[ruleset], initial_latest_id=7, **{failure: True})
                done, _ = self.run_publish("false", tag=tag, github=github)
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(github.current()["latest_id"], 7)

    def test_an_unsettled_release_list_publishes_nothing_or_restores_latest(self) -> None:
        tag = "v0.1.10"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        old = {"id": 7, "tag_name": "v0.1.9", "name": "old", "body": "", "draft": False,
               "immutable": True, "prerelease": False, "published_at": "2026-11-04T00:00:00Z", "assets": []}
        # Before the promotion the job stops; after it, the previous latest is restored.
        for promotions in (0, 1):
            with self.subTest(promotions=promotions):
                github = FakeGitHub(self, {tag: TAG_OBJECT, "v0.1.9": TAG_OBJECT}, [old],
                                    rulesets=[ruleset], initial_latest_id=7)
                github.change(never_settles_after=promotions)
                done, _ = self.run_publish("false", tag=tag, github=github)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("did not settle", done.stderr)
                self.assertEqual(github.current()["latest_id"], 7)
                # Restoring the previous latest is a second promotion.
                self.assertEqual(github.current()["promotion_count"], 2 * promotions)
                self.assertEqual("latest promotion re-check could not read releases" in done.stdout + done.stderr,
                                 promotions == 1)

    def test_recovery_preserves_preexisting_latest_on_malformed_latest_read(self) -> None:
        tag = "v0.1.10"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        old = {"id": 7, "tag_name": "v0.1.9", "name": "old", "body": "", "draft": False,
               "immutable": True, "prerelease": False, "published_at": "2026-11-04T00:00:00Z", "assets": []}
        github = FakeGitHub(self, {tag: TAG_OBJECT, "v0.1.9": TAG_OBJECT}, [old],
                            rulesets=[ruleset], initial_latest_id=7, malformed_latest_read=True)
        done, _ = self.run_publish("false", tag=tag, github=github)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("rollback failed; manual latest correction required", done.stdout + done.stderr)
        self.assertEqual(github.current()["latest_id"], 7)
        calls = github.calls()
        self.assertTrue(any("make_latest=false" in call for call in calls))
        self.assertTrue(any("make_latest=true" in call for call in calls))

    def test_recovery_keeps_a_retry_that_was_already_latest(self) -> None:
        tag = "v0.1.10"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        github = FakeGitHub(self, {tag: TAG_OBJECT}, rulesets=[ruleset])
        seeded, _ = self.run_publish("false", tag=tag, github=github)
        self.assertEqual(seeded.returncode, 0, seeded.stderr[-2000:])
        state = github.current()
        self.assertEqual(state["latest_id"], state["releases"][0]["id"])
        state["fail_guard_after_promotion"] = True
        state["fail_guard_after_promotion_at"] = state["promotion_count"] + 1
        github.state.write_text(json.dumps(state))
        done, _ = self.run_publish("false", tag=tag, github=github)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(github.current()["latest_id"], state["latest_id"])
        calls = github.calls()
        self.assertGreaterEqual(sum("make_latest=true" in call for call in calls), 2)
        self.assertGreaterEqual(sum("releases/latest" in " ".join(call) for call in calls), 2)

    def test_post_promotion_guard_failure_is_reverted(self) -> None:
        tag = "v0.1.10"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        github = FakeGitHub(self, {tag: TAG_OBJECT}, rulesets=[ruleset], fail_guard_after_promotion=True)
        done, _ = self.run_publish("false", tag=tag, github=github)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("latest promotion guard failed; promotion reverted", done.stdout + done.stderr)
        self.assertIsNone(github.current()["latest_id"])
        self.assertTrue(any("make_latest=false" in call for call in github.calls()))

    def test_failed_promotion_rollback_is_reported(self) -> None:
        tag = "v0.1.10"
        ruleset = json.loads((ROOT / "scripts/fixtures/freeze-v0.1.9-ruleset-readback.json").read_text())
        ruleset["name"] = f"freeze-{tag}"
        ruleset["conditions"]["ref_name"]["include"] = [f"refs/tags/{tag}"]
        github = FakeGitHub(self, {tag: TAG_OBJECT}, rulesets=[ruleset],
                            fail_guard_after_promotion=True, fail_rollback=True)
        done, _ = self.run_publish("false", tag=tag, github=github)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("rollback failed; manual latest correction required", done.stdout + done.stderr)
        self.assertEqual(github.current()["latest_id"], github.current()["releases"][0]["id"])

    def test_a_publish_rehearsal_mode_on_a_dry_run_tag_never_publishes(self) -> None:
        done, github = self.run_publish("publish-rehearsal")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(github.current()["published"], [])
        self.assertEqual(github.calls(), [])

    def test_a_published_release_on_a_dry_run_tag_is_refused(self) -> None:
        github = FakeGitHub(self, {DRY_TAG: TAG_OBJECT})
        text = step_script("sdk-release.yml", "Publish only through live no-bypass controls")
        self.assertIn('if [ "$DRY_RUN" = true ] && [ "$draft" != true ]; then', text)
        self.assertLess(text.index('if [ "$DRY_RUN" = true ] && [ "$draft" != true ]; then'),
                        text.index('if [ "$draft" = true ]; then'))
        del github

    def test_finalizer_refuses_conflicting_matrix_evidence(self) -> None:
        platforms = ("darwin-arm64", "linux-x64")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "env"
            coordinates = {"schema": "vellum.trusted-release-source.v1", "source_run_id": 41,
                           "release_tag": DRY_TAG, "source_commit": "a" * 40, "tag_object_sha": TAG_OBJECT}
            trust = trust_record(commit=coordinates["source_commit"])
            for platform in platforms:
                leg = root / "trusted" / f"vellum-trusted-sdk-validation-{platform}"
                leg.mkdir(parents=True)
                (leg / "trusted-release-source.json").write_text(json.dumps(coordinates))
                (leg / "validation-release-trust.json").write_text(json.dumps(trust))
            (root / "release-trust.json").write_text(json.dumps(trust))
            env = dict(os.environ, RELEASE_MATRIX=release_matrix(*platforms),
                       RUNNER_TEMP=temp, GITHUB_ENV=str(output), GITHUB_REPOSITORY=REPOSITORY,
                       RELEASE_TAG=DRY_TAG, SOURCE_COMMIT=coordinates["source_commit"],
                       VALIDATED_TAG_OBJECT_SHA=TAG_OBJECT, TRIGGER_RUN_ID="41",
                       TRIGGER_RELEASE_TAG=DRY_TAG, TRIGGER_SOURCE_COMMIT=coordinates["source_commit"])
            load = ["bash", "-eo", "pipefail", "-c",
                    step_script("sdk-release.yml", "Load validated release coordinates")]
            bind = [sys.executable, "-I", "scripts/sdk_release_matrix.py", "bind-trust"]
            for command in (load, bind):
                done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
            other = root / "trusted/vellum-trusted-sdk-validation-linux-x64"
            (other / "trusted-release-source.json").write_text(json.dumps({**coordinates, "source_run_id": 42}))
            done = subprocess.run(load, cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("differ", done.stdout)
            (root / "release-trust.json").write_text(json.dumps(trust))
            (other / "validation-release-trust.json").write_text(json.dumps({**trust, "trusted_release_signer": {**trust["trusted_release_signer"], "verification": signer_evidence()["verification"] + "\nextra"}}))
            done = subprocess.run(bind, cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("linux-x64 trust differs", done.stderr)

    def test_bind_trust_refuses_incomplete_or_foreign_verifier_records(self) -> None:
        # Two identical records are not verified trust unless they are the verifier's
        # schema and name this release's repository, tag, commit and tag object.
        cases = {
            "empty": {},
            "no schema": {k: v for k, v in trust_record().items() if k != "schema"},
            "other repository": {**trust_record(), "repository": "Other/repo"},
            "other tag": {**trust_record(), "tag": "dry-run/v0.1.10/99-1"},
            "other commit": trust_record(commit="b" * 40),
            "other tag object": trust_record(tag_object="d" * 40),
            "unpeeled": {**trust_record(), "peeled_commit": "b" * 40},
            "lightweight": {**trust_record(), "tag_object_type": "commit"},
            "no signer evidence": {k: v for k, v in trust_record().items() if k != "trusted_release_signer"},
            "empty verification": {**trust_record(), "trusted_release_signer": {
                **trust_record()["trusted_release_signer"], "verification": ""}},
            "malformed fingerprint": {**trust_record(), "trusted_release_signer": {
                **trust_record()["trusted_release_signer"], "ssh_fingerprint": "abc"}},
            "other principal": {**trust_record(), "trusted_release_signer": {
                **signer_evidence(), "principal": "release@example.test"}},
            "other fingerprint": {**trust_record(), "trusted_release_signer": {
                **signer_evidence(), "ssh_fingerprint": "SHA256:" + "A" * 43}},
            "verification names another signer": {**trust_record(), "trusted_release_signer": {
                **signer_evidence(),
                "verification": f'Good "git" signature for release@example.test with ED25519 key '
                                f'{matrix.TRUST_FINGERPRINT}'}},
            "verification names another key": {**trust_record(), "trusted_release_signer": {
                **signer_evidence(),
                "verification": f'Good "git" signature for {matrix.TRUST_PRINCIPAL} with ED25519 key '
                                f'SHA256:{"A" * 43}'}},
            "verification is not a good signature": {**trust_record(), "trusted_release_signer": {
                **signer_evidence(),
                "verification": f'BAD "git" signature for {matrix.TRUST_PRINCIPAL} with ED25519 key '
                                f'{matrix.TRUST_FINGERPRINT}'}},
            "altered controls": {**trust_record(), "retained_controls": []},
            "altered attestation": {**trust_record(), "github_immutable_release_attestation": {"status": "none"}},
            "extra field": {**trust_record(), "unreviewed": True},
        }
        for name, bad in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                leg = root / "trusted/vellum-trusted-sdk-validation-darwin-arm64"
                leg.mkdir(parents=True)
                (leg / "validation-release-trust.json").write_text(json.dumps(bad))
                (root / "release-trust.json").write_text(json.dumps(bad))
                env = dict(os.environ, RELEASE_MATRIX=release_matrix("darwin-arm64"), RUNNER_TEMP=temp,
                           GITHUB_REPOSITORY=REPOSITORY, RELEASE_TAG=DRY_TAG, SOURCE_COMMIT="a" * 40,
                           VALIDATED_TAG_OBJECT_SHA=TAG_OBJECT)
                done = subprocess.run([sys.executable, "-I", "scripts/sdk_release_matrix.py", "bind-trust"],
                                      cwd=ROOT, env=env, capture_output=True, text=True)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn("release trust", done.stderr)

    def bind(self, temp: str, platforms: tuple[str, ...], release: str, legs: dict[str, str]):
        root = Path(temp)
        for platform, text in legs.items():
            leg = root / "trusted" / f"vellum-trusted-sdk-validation-{platform}"
            leg.mkdir(parents=True)
            (leg / "validation-release-trust.json").write_text(text)
        (root / "release-trust.json").write_text(release)
        env = dict(os.environ, RELEASE_MATRIX=release_matrix(*platforms), RUNNER_TEMP=temp,
                   GITHUB_REPOSITORY=REPOSITORY, RELEASE_TAG=DRY_TAG, SOURCE_COMMIT="a" * 40,
                   VALIDATED_TAG_OBJECT_SHA=TAG_OBJECT)
        return subprocess.run([sys.executable, "-I", "scripts/sdk_release_matrix.py", "bind-trust"],
                              cwd=ROOT, env=env, capture_output=True, text=True)

    def test_bind_trust_refuses_a_repeated_key_in_a_verifier_record(self) -> None:
        good = json.dumps(trust_record())
        repeated = good[:-1] + ', "tag": "%s"}' % DRY_TAG
        with tempfile.TemporaryDirectory() as temp:
            done = self.bind(temp, ("darwin-arm64",), good, {"darwin-arm64": repeated})
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("duplicate key", done.stderr)

    def test_a_darwin_only_release_keeps_the_verifier_bytes(self) -> None:
        # A replay compares this file with the asset the previous finalizer published.
        text = json.dumps(trust_record(), indent=2, sort_keys=True) + "\n"
        with tempfile.TemporaryDirectory() as temp:
            done = self.bind(temp, ("darwin-arm64",), text, {"darwin-arm64": text})
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual((Path(temp) / "release-trust.json").read_text(), text)

    def test_a_multi_platform_release_records_its_platforms(self) -> None:
        text = json.dumps(trust_record())
        with tempfile.TemporaryDirectory() as temp:
            done = self.bind(temp, ("darwin-arm64", "linux-x64"), text,
                             {"darwin-arm64": text, "linux-x64": text})
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads((Path(temp) / "release-trust.json").read_text())["platforms"],
                             ["darwin-arm64", "linux-x64"])

    def test_the_binder_accepts_what_the_verifier_writes_for_the_pinned_signer(self) -> None:
        # The producer-consumer contract: a record emitted by verify_release_tag.py
        # for a really signed annotated tag passes the binder, which pins the signer.
        if not all(shutil.which(tool) for tool in ("git", "ssh-keygen")):
            self.skipTest("git and ssh-keygen are required")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = root / "repo"
            repo.mkdir()
            key = root / "key"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "x", "-f", str(key)],
                           check=True, capture_output=True)
            fingerprint = subprocess.run(["ssh-keygen", "-lf", str(key) + ".pub"], check=True,
                                         capture_output=True, text=True).stdout.split()[1]
            signers = root / "release-signers.allowed_signers"
            signers.write_text(f"{matrix.TRUST_PRINCIPAL} {(root / 'key.pub').read_text()}")
            git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                   "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false"]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "c"], check=True)
            commit = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True,
                                    text=True).stdout.strip()
            subprocess.run([*git, "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}",
                            "tag", "-s", "-m", "release", DRY_TAG], check=True, capture_output=True)
            tag_object = subprocess.run([*git, "rev-parse", DRY_TAG], check=True, capture_output=True,
                                        text=True).stdout.strip()
            record = vrt.verify(repo=repo, repository=REPOSITORY, tag_name=DRY_TAG,
                                tag_object_sha=tag_object, source_commit=commit, allowed_signers=signers,
                                expected_principal=matrix.TRUST_PRINCIPAL, expected_fingerprint=fingerprint)
            env = {"GITHUB_REPOSITORY": REPOSITORY, "RELEASE_TAG": DRY_TAG, "SOURCE_COMMIT": commit,
                   "VALIDATED_TAG_OBJECT_SHA": tag_object}
            with mock.patch.dict(os.environ, env), \
                    mock.patch.object(matrix, "TRUST_FINGERPRINT", fingerprint):
                matrix.check_trust(record, "verifier record")
                # The same real record fails once the pinned key differs from the signer's.
                with mock.patch.object(matrix, "TRUST_FINGERPRINT", "SHA256:" + "A" * 43):
                    with self.assertRaises(ValueError):
                        matrix.check_trust(record, "verifier record")

    def test_the_binder_pins_the_signer_both_workflow_verifier_calls_pin(self) -> None:
        text = (WORKFLOWS / "sdk-release.yml").read_text()
        calls = text.count("scripts/verify_release_tag.py")
        self.assertEqual(calls, 2)
        self.assertEqual(text.count(f"--expected-principal {matrix.TRUST_PRINCIPAL}"), calls)
        self.assertEqual(len(re.findall(rf"--expected-fingerprint \\\n\s+{re.escape(matrix.TRUST_FINGERPRINT)}",
                                        text)), calls)

    def test_the_coordinate_loader_binds_the_triggering_event_before_writing(self) -> None:
        for tag in ("v0.1.10", DRY_TAG):
            good = {"schema": "vellum.trusted-release-source.v1", "source_run_id": 41,
                    "release_tag": tag, "source_commit": "a" * 40, "tag_object_sha": TAG_OBJECT}
            cases = {"matching": {}, "source_run_id": {"source_run_id": 42},
                     "release_tag": {"release_tag": tag + "1"},
                     "source_commit": {"source_commit": "b" * 40}}
            for name, edits in cases.items():
                with self.subTest(tag=tag, coordinate=name), tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    for platform in ("darwin-arm64", "linux-x64"):
                        leg = root / "trusted" / f"vellum-trusted-sdk-validation-{platform}"
                        leg.mkdir(parents=True)
                        (leg / "trusted-release-source.json").write_text(json.dumps({**good, **edits}))
                    output = root / "env"
                    output.write_text("EXISTING=value\n")
                    env = dict(os.environ, RELEASE_MATRIX=release_matrix("darwin-arm64", "linux-x64"),
                               RUNNER_TEMP=temp, GITHUB_ENV=str(output), TRIGGER_RUN_ID="41",
                               TRIGGER_RELEASE_TAG=tag, TRIGGER_SOURCE_COMMIT="a" * 40)
                    done = subprocess.run(["bash", "-eo", "pipefail", "-c",
                                           step_script("sdk-release.yml", "Load validated release coordinates")],
                                          cwd=ROOT, env=env, capture_output=True, text=True)
                    if edits:
                        self.assertNotEqual(done.returncode, 0, done.stdout)
                        self.assertIn(f"{name} differs from triggering workflow run", done.stderr)
                        self.assertEqual(output.read_text(), "EXISTING=value\n")
                    else:
                        self.assertEqual(done.returncode, 0, done.stderr)
                        self.assertIn(f"RELEASE_TAG={tag}\n", output.read_text())
                        self.assertIn("SOURCE_RUN_ID=41\n", output.read_text())
                        self.assertIn("DRY_RUN=" + ("true" if tag == DRY_TAG else "false") + "\n",
                                      output.read_text())

    def test_the_coordinate_loader_refuses_malformed_receipts_before_writing_the_environment(self) -> None:
        good = {"schema": "vellum.trusted-release-source.v1", "source_run_id": 41, "release_tag": DRY_TAG,
                "source_commit": "a" * 40, "tag_object_sha": TAG_OBJECT}
        encoded = json.dumps(good)
        cases = {
            "boolean run id": json.dumps({**good, "source_run_id": True}),
            "zero run id": json.dumps({**good, "source_run_id": 0}),
            "repeated member": encoded[:-1] + ', "source_run_id": 41}',
            "not an object": "[]",
        }
        for name, text in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                leg = root / "trusted/vellum-trusted-sdk-validation-darwin-arm64"
                leg.mkdir(parents=True)
                (leg / "trusted-release-source.json").write_text(text)
                output = root / "env"
                env = dict(os.environ, RELEASE_MATRIX=release_matrix("darwin-arm64"), RUNNER_TEMP=temp,
                           GITHUB_ENV=str(output), TRIGGER_RUN_ID="41",
                           TRIGGER_RELEASE_TAG=DRY_TAG, TRIGGER_SOURCE_COMMIT="a" * 40)
                done = subprocess.run(["bash", "-eo", "pipefail", "-c",
                                       step_script("sdk-release.yml", "Load validated release coordinates")],
                                      cwd=ROOT, env=env, capture_output=True, text=True)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertFalse(output.exists() and output.read_text(), output.read_text() if output.exists() else "")

    def test_matrix_parser_refuses_duplicate_keys_and_unknown_leg_fields(self) -> None:
        leg = '{"platform":"darwin-arm64","source_artifact":"vellum-gpu-macos-arm64-evidence"'
        for name, matrix in {
            "duplicate platform": '{"include":[' + leg + ',"platform":"linux-x64"}]}',
            "duplicate include": '{"include":[' + leg + '}],"include":[' + leg + '}]}',
            "extra leg field": '{"include":[' + leg + ',"runner":"x"}]}',
            "missing field": '{"include":[{"platform":"darwin-arm64"}]}',
            "non-object leg": '{"include":["darwin-arm64"]}',
            "numeric platform": '{"include":[{"platform":1,"source_artifact":"vellum-gpu-a-evidence"}]}',
        }.items():
            with self.subTest(name):
                done = subprocess.run([sys.executable, "-I", "scripts/sdk_release_matrix.py", "legs"],
                                      cwd=ROOT, env=dict(os.environ, RELEASE_MATRIX=matrix),
                                      capture_output=True, text=True)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn("sdk-release-matrix:", done.stderr)

    def test_the_dry_run_flag_comes_only_from_the_validated_tag(self) -> None:
        load = step_script("sdk-release.yml", "Load validated release coordinates")
        self.assertIn('"DRY_RUN": "true" if dry_run else "false"', load)
        derive = step_script("sdk-release.yml", "Derive the release name from the tag")
        self.assertIn('dry-run/*) test "$DRY_RUN" = true', derive)
        self.assertIn('*) test "$DRY_RUN" = false', derive)


class Cleanup(unittest.TestCase):
    """clean-dry-run deletes the dry run's draft and tag, and nothing else."""

    SOURCE = "e" * 40

    def run_cleanup(self, tag: str, tags: dict[str, str], releases: list, run: dict | None = None,
                    tagged_commit: str | None = None, script: str | None = None, **state: object):
        source = {"path": ".github/workflows/gpu-macos.yml", "event": "push", "head_branch": tag,
                  "head_sha": self.SOURCE, **(run or {})}
        github = FakeGitHub(self, tags, releases, runs={"55": source},
                            tag_objects={sha: tagged_commit or self.SOURCE for sha in tags.values()})
        github.change(**state)
        temp = github.root / "runner-temp"
        temp.mkdir()
        done = subprocess.run(["bash", "-eo", "pipefail", "-c",
                               script or step_script("sdk-release.yml", "Delete the dry run's draft and tag")],
                              cwd=ROOT, env=github.env(RUNNER_TEMP=str(temp), DRY_RUN_TAG=tag, SOURCE_RUN_ID="55",
                                                       SOURCE_SHA=self.SOURCE),
                              capture_output=True, text=True, check=False)
        return done, github

    def test_a_run_not_started_by_that_tag_push_deletes_nothing(self) -> None:
        # A branch named like a live dry-run tag, or another workflow, must not
        # get the dry run's tag or draft deleted.
        for change in ({"path": ".github/workflows/other.yml"}, {"event": "workflow_dispatch"},
                       {"head_branch": "dry-run/v0.1.10/42-1"}, {"head_sha": "f" * 40}):
            with self.subTest(change=change):
                done, github = self.run_cleanup(DRY_TAG, {DRY_TAG: TAG_OBJECT}, [self.release(7, DRY_TAG, True)],
                                                run=change)
                self.assertNotEqual(done.returncode, 0)
                self.assertFalse(any(option == "DELETE" for call in github.calls() for option in call))
        done, github = self.run_cleanup(DRY_TAG, {DRY_TAG: TAG_OBJECT}, [self.release(7, DRY_TAG, True)],
                                        tagged_commit="f" * 40)
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse(any(option == "DELETE" for call in github.calls() for option in call))

    @staticmethod
    def release(rid: int, tag: str, draft: bool) -> dict:
        return {"id": rid, "tag_name": tag, "draft": draft, "assets": []}

    def test_the_draft_and_the_tag_are_deleted(self) -> None:
        done, github = self.run_cleanup(DRY_TAG, {DRY_TAG: TAG_OBJECT, "v0.1.10": "d" * 40},
                                        [self.release(7, DRY_TAG, True), self.release(8, "v0.1.10", False)])
        self.assertEqual(done.returncode, 0, done.stderr)
        state = github.current()
        self.assertEqual([r["id"] for r in state["releases"]], [8])
        self.assertEqual(set(state["tags"]), {"v0.1.10"})

    # The one-pass read that read_releases.sh replaced.
    READER = 'bash scripts/read_releases.sh "$GITHUB_REPOSITORY" "$RUNNER_TEMP/releases.json"'
    ONE_PASS = 'gh api --paginate --slurp "repos/$GITHUB_REPOSITORY/releases?per_page=100" > "$RUNNER_TEMP/releases.json"'

    def test_a_draft_deleted_between_two_pages_hides_no_release(self) -> None:
        # Another dry run's draft 5 goes after page one is read, so draft 7 moves onto that page.
        releases = [self.release(5, "dry-run/v0.1.10/9-1", True), self.release(8, "v0.1.9", False),
                    self.release(7, DRY_TAG, True), self.release(9, "v0.1.8", False)]
        script = step_script("sdk-release.yml", "Delete the dry run's draft and tag")
        self.assertEqual(script.count(self.READER), 1)
        for text, left in ((script, [8, 9]), (script.replace(self.READER, self.ONE_PASS), [8, 7, 9])):
            done, github = self.run_cleanup(DRY_TAG, {DRY_TAG: TAG_OBJECT}, releases, script=text,
                                            page_size=2, deleted_after_page_one=5)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual([row["id"] for row in github.current()["releases"]], left)

    def test_a_list_that_never_settles_deletes_nothing(self) -> None:
        done, github = self.run_cleanup(DRY_TAG, {DRY_TAG: TAG_OBJECT}, [self.release(7, DRY_TAG, True)],
                                        never_settles_after=0)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("the release list did not settle in 6 reads", done.stderr)
        self.assertFalse(any("DELETE" in call for call in github.calls()))
        self.assertIn(DRY_TAG, github.current()["tags"])

    def test_a_dry_run_that_made_nothing_is_cleaned_without_error(self) -> None:
        done, github = self.run_cleanup(DRY_TAG, {"v0.1.10": "d" * 40}, [self.release(8, "v0.1.10", False)])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(github.current()["releases"]), 1)

    def test_a_release_tag_is_never_touched(self) -> None:
        for tag in ("v0.1.10", "dry-run/v0.1.10", "dry-run/../v0.1.10/1-1", "authority/x", "dry-run/v0.1.10/0-1"):
            with self.subTest(tag=tag):
                done, github = self.run_cleanup(tag, {"v0.1.10": "d" * 40, tag: TAG_OBJECT},
                                                [self.release(8, "v0.1.10", False), self.release(9, tag, True)])
                self.assertNotEqual(done.returncode, 0)
                self.assertFalse(any(option == "DELETE" for call in github.calls() for option in call))
                self.assertIn("v0.1.10", github.current()["tags"])

    def test_a_published_release_on_a_dry_run_tag_is_not_deleted(self) -> None:
        done, github = self.run_cleanup(DRY_TAG, {DRY_TAG: TAG_OBJECT}, [self.release(7, DRY_TAG, False)])
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(len(github.current()["releases"]), 1)

    def test_cleanup_runs_whatever_happened_before(self) -> None:
        job = job_text("sdk-release.yml", "clean-dry-run")
        self.assertIn("needs: [validate-sdk-artifacts, finalize-sdk-release]", job)
        self.assertIn("always() &&", job)
        self.assertIn("startsWith(github.event.workflow_run.head_branch, 'dry-run/v')", job)
        self.assertNotIn("python", job)
        # A failed cleanup fails this workflow, and the release watchdog opens
        # an issue for any failed finalizer run at once.
        watchdog = (WORKFLOWS / "release-watchdog.yml").read_text()
        self.assertIn("      || github.event.workflow_run.name == 'Finalize immutable SDK release'", watchdog)
        # A dry run whose GPU proof or provenance fails is reported too.
        self.assertIn("&& (startsWith(github.event.workflow_run.head_branch, 'v')\n"
                      "          || startsWith(github.event.workflow_run.head_branch, 'dry-run/v')))", watchdog)


class ReleaseList(unittest.TestCase):
    """read_releases.sh: a read counts only when the next one agrees with it."""

    def read(self, *answers: str) -> tuple[int, str, int]:
        """The reader's exit status, output and number of reads when `gh` gives these answers in turn."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for number, answer in enumerate(answers, 1):
                (root / f"answer-{number}").write_text(answer)
            for name, body in (("gh", 'echo x >> "$ROOT/reads"; cat "$ROOT/answer-$(grep -c x "$ROOT/reads")"'),
                               ("sleep", "exit 0")):
                (root / name).write_text(f"#!/bin/sh\n{body}\n")
                (root / name).chmod(0o755)
            done = subprocess.run(["bash", "scripts/read_releases.sh", REPOSITORY, str(root / "out")], cwd=ROOT,
                                  env={**os.environ, "ROOT": directory, "PATH": f"{root}:{os.environ['PATH']}"},
                                  capture_output=True, text=True, check=False)
            output = (root / "out").read_text() if (root / "out").exists() else ""
            return done.returncode, output, len((root / "reads").read_text().splitlines())

    def test_two_agreeing_reads_are_needed(self) -> None:
        def row(number: int, **changed: object) -> dict:
            return {"id": number, "tag_name": f"v0.0.{number}", "draft": False, "prerelease": False,
                    "published_at": "2026-11-04T00:00:00Z", **changed}
        good = json.dumps([[row(3), row(2)], [row(1)]])
        self.assertEqual(self.read(good, good), (0, good, 2))
        self.assertEqual(self.read("[[]]", "[[]]"), (0, "[[]]", 2))
        # Where the pages are cut does not matter.
        self.assertEqual(self.read(json.dumps([[row(3), row(2), row(1)]]), good), (0, good, 2))
        repeated = json.dumps([[row(3), row(2)], [row(2)]])
        for other in ([[row(3), row(2)]], [[row(2), row(3)], [row(1)]],
                      *([[row(3), row(2)], [row(1, **{name: value})]] for name, value in (
                          ("id", 9), ("tag_name", "x"), ("draft", True), ("prerelease", True), ("published_at", None)))):
            with self.subTest(other=other):
                self.assertEqual(self.read(json.dumps(other), good, good), (0, good, 3))
        self.assertEqual(self.read(repeated, good, good), (0, good, 3))
        for never in ([repeated] * 6, [good, repeated] * 3, [good, json.dumps([[row(3)]])] * 3, [""] * 6):
            self.assertEqual(self.read(*never), (1, "", 6))
        # An answer that is not a list of pages, or a failed read, stops at once.
        self.assertNotEqual(self.read("not json", good, good)[0], 0)
        self.assertEqual(self.read()[1:], ("", 1))

    def test_every_workflow_reads_the_list_this_way(self) -> None:
        for path in WORKFLOWS.glob("*.yml"):
            self.assertNotRegex(path.read_text(), r"--paginate[^|]*?/releases\?", path.name)
        for path, job in (("sdk-release.yml", "clean-dry-run"), ("release-publish-rehearsal.yml", "clean-rehearsal")):
            job = (WORKFLOWS / path).read_text().split(f"\n  {job}:\n")[1]
            self.assertLess(job.index("uses: actions/checkout@"), job.index("scripts/read_releases.sh"))


class Attestation(unittest.TestCase):
    """A dry run's signed message can never pass for the release it rehearses."""

    def inner(self) -> dict:
        return {"kind": "vellum-mirror-promotion-attestation", "attestation_id": "x"}

    def test_the_wrapper_names_the_dry_run_and_only_a_matching_identity(self) -> None:
        import release_request as rr  # noqa: PLC0415
        wrapped = rr.dry_run_attestation(self.inner(), DRY_TAG, "v0.1.10")
        self.assertEqual(wrapped, {"schema": rr.DRY_RUN_SCHEMA, "dry_run": True, "dry_run_tag": DRY_TAG,
                                   "release_identity": "v0.1.10", "attestation": self.inner()})
        for tag, identity in ((DRY_TAG, "v0.1.11"), ("v0.1.10", "v0.1.10"), ("dry-run/v0.1.10", "v0.1.10")):
            with self.subTest(tag=tag), self.assertRaises(rr.ReleaseRequestError):
                rr.dry_run_attestation(self.inner(), tag, identity)

    def test_the_release_verifier_refuses_a_wrapped_attestation(self) -> None:
        import release_request as rr  # noqa: PLC0415
        sys.path.insert(0, str(ROOT / "tools/provenance"))
        import verify_authority_expansion as vae  # noqa: PLC0415
        amendment = json.loads((ROOT / "provenance/authority/expansions/full-design-import-render-v1/"
                                "exact-boundary-amendment-1.json").read_text())
        wrapped = rr.dry_run_attestation(self.inner(), DRY_TAG, "v0.1.10")
        self.assertTrue(vae.validate_mirror_promotion_attestation(wrapped, amendment, delivery_retired=True))
        self.assertTrue(vae.validate_authority_promotion_attestation(wrapped, amendment, delivery_retired=True))

    def test_provenance_unwraps_only_on_the_named_dry_run_tag(self) -> None:
        text = (WORKFLOWS / "provenance.yml").read_text()
        self.assertIn('raise SystemExit("a release tag carries a dry-run attestation")', text)
        self.assertIn('data["dry_run_tag"] != dry_run.group(1)', text)
        job = job_text("release-tag.yml", "sign-dry-run-tag")
        self.assertIn('--tag "$identity" --dry-run-tag "$tag"', job)

    def test_the_push_token_can_only_write_contents(self) -> None:
        job = job_text("release-tag.yml", "sign-dry-run-tag")
        mint = job[job.index("- name: Mint the release App token for the push"):job.index("- name: Push the dry-run tag")]
        self.assertIn("repositories: vellum", mint)
        self.assertIn("permission-contents: write", mint)
        self.assertEqual(mint.count("permission-"), 1)


class Names(unittest.TestCase):
    def test_only_well_formed_dry_run_names_are_dry_runs(self) -> None:
        self.assertEqual(dry.identity("v0.1.10"), ("release", "0.1.10"))
        self.assertEqual(dry.identity("dry-run/v0.1.10/41-1"), ("dry-run", "0.1.10"))
        for name in ("dry-run/v0.1.10", "dry-run/v0.1.10/0-1", "dry-run/v0.1.10/41-0", "dry-run/v0.1/41-1",
                     "dry-run/v0.1.10/41-1/x", "v0.1.10/41-1", "dry-run/0.1.10/41-1", "authority/x", "v01.1.10"):
            with self.subTest(name=name), self.assertRaises(dry.DryRunError):
                dry.identity(name)
        self.assertEqual(dry.tag_name("0.1.11", "7", "2"), "dry-run/v0.1.11/7-2")

    def test_the_tag_verifier_reads_dry_runs_against_the_release_key_only(self) -> None:
        self.assertEqual(vrt.required_signers_file(DRY_TAG), "release-signers.allowed_signers")
        self.assertEqual(vrt.required_signers_file("v0.1.10"), "release-signers.allowed_signers")
        self.assertEqual(vrt.required_signers_file("authority/x"), "authority-signers.allowed_signers")
        for name in ("dry-run/v0.1.10", "dry-run/anything", "dry-run/v0.1.10/41-1 "):
            with self.subTest(name=name), self.assertRaises(vrt.ReleaseTagVerificationError):
                vrt.required_signers_file(name)


class Gate(unittest.TestCase):
    """The dry run starts by itself only on release-path pushes, weekly and by hand, never beside a release."""

    def runs(self, *rows: dict) -> list:
        return [{"workflow_runs": list(rows)}]

    def push(self, files: dict[str, str], runs: list | None = None) -> tuple[bool, str]:
        """A change landed on main, then the receiver's reconcile of it: the cursor push the gate judges."""
        import test_release_request as trr  # noqa: PLC0415
        history = trr.History(self)
        history.branch(history.main)
        for path, text in files.items():
            history.write(path, text)
        landed = history.land(history.commit("change"))
        before = history.main
        after = history.land(history.reconcile(landed))
        self.history = history
        return dry.gate(history.root, "push", before, after, runs or self.runs())

    def test_a_push_runs_a_dry_run_only_when_it_changes_a_release_path_file(self) -> None:
        for path in (
            ".github/workflows/gpu-macos.yml",
            ".github/workflows/provenance.yml",
            ".github/workflows/release-tag.yml",
            ".github/workflows/sdk-release.yml",
            "scripts/check_release_policy.py",
            "scripts/collect_release_tag_rulesets.py",
            "scripts/pretag_checks.py",
            "scripts/release_dry_run.py",
            "scripts/release_request.py",
            "scripts/sdk_release_matrix.py",
            "scripts/select_exact_provenance_run.py",
            "scripts/select_release.py",
            "scripts/verify_exact_provenance_artifact.py",
            "scripts/verify_immutable_release_preflight.py",
            "scripts/verify_release_assets.py",
            "scripts/verify_release_tag.py",
            "scripts/verify_release_tag_ruleset.py",
            "scripts/version_at_land.py",
            "gpu-runtime/renderer-lock.json",
            "scripts/build_sdk_artifact.py",
            "scripts/build_release_companions.py",
            "scripts/verify_gpu_runtime_release.py",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.push({path: "x\n"})[0], True)
        for files in ({"docs/x.md": "x\n"}, {"scripts/release_cadence.py": "x\n"},
                      {".github/workflows/version-at-land.yml": "x\n"}):
            with self.subTest(files=files):
                run, reason = self.push(files)
                self.assertFalse(run)
                self.assertIn("changes no release-path file", reason)

    def test_every_script_the_release_legs_name_is_a_release_path(self) -> None:
        text = (WORKFLOWS / "gpu-macos.yml").read_text()
        legs = text[text.index("\n  sdk-intel-release:\n"):text.index("\n  sterile-consumer:\n")]
        legs += (WORKFLOWS / "sdk-desktop-release.yml").read_text()
        named = set(re.findall(r"\b(?:scripts|tools/mirror)/[\w./-]+\.(?:py|sh|cmake)\b", legs))
        self.assertLessEqual({"scripts/build_sdk_artifact.py", "scripts/desktop_sdk_producer.py",
                              "scripts/verify_sdk_renderer_platform.sh"}, named)
        # Every version bump rewrites install.sh, and a bump's push starts a dry run anyway; install_core.py
        # is a payload the legs copy unchanged.
        self.assertEqual(named - set(dry.RELEASE_PATHS), {"scripts/install.sh", "scripts/install_core.py"})
        for path in dry.RELEASE_PATHS:
            self.assertTrue((ROOT / path).is_file(), path)

    def test_a_release_notes_renderer_only_change_triggers_a_dry_run(self) -> None:
        run, reason = self.push({"scripts/render_release_notes.py": "x\n"})
        self.assertTrue(run, reason)

    def test_the_push_switch_stops_only_pushes_that_make_no_release(self) -> None:
        self.assertTrue(self.push({"scripts/release_request.py": "x\n"})[0])
        root, after = self.history.root, self.history.main

        def gate(event: str, on_push: str, tag: str | None = None, green: str | None = None) -> bool:
            return dry.gate(root, event, f"{after}^1", after, self.runs(), tag, green, on_push)[0]

        self.assertFalse(gate("push", "off"))
        for value in ("", "on", "OFF", "false"):
            with self.subTest(value=value):
                self.assertTrue(gate("push", value))
        for event in ("schedule", "workflow_dispatch"):
            with self.subTest(event=event):
                self.assertTrue(gate(event, "off"))
        # require_green refuses a release whose own push started no dry run.
        self.assertTrue(gate("push", "off", "v9.9.9"))
        self.assertFalse(gate("push", "off", "v9.9.9", DRY_TAG))

    def test_the_gate_command_passes_the_push_switch_on(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            runs = Path(temp) / "runs.json"
            runs.write_text(json.dumps(self.runs()))
            for tag, extra, expected in ((None, ["--on-push=off"], "run=false\n"),
                                         ("v9.9.9", ["--on-push=off"], "run=true\n")):
                with self.subTest(tag=tag), mock.patch.object(dry, "waiting_release", return_value=tag), \
                        mock.patch.object(dry, "already_green", return_value=None), \
                        contextlib.redirect_stdout(io.StringIO()) as out, \
                        contextlib.redirect_stderr(io.StringIO()) as reason:
                    self.assertEqual(dry.main(["gate", "--event", "push", "--after", "a" * 40,
                                               "--runs", str(runs), *extra]), 0)
                    self.assertEqual(out.getvalue(), expected)
                    self.assertIn("switched off" if tag is None else "waiting for a green", reason.getvalue())

    def test_no_spelling_of_the_push_switch_stops_a_release(self) -> None:
        # The listed step's own arguments: joined, a value that starts with a dash is still only a value.
        import check_release_policy as policy  # noqa: PLC0415
        steps = [step["run"] for variant in policy.RUN_ALLOWLIST[("release-tag.yml", "dry-run-gate")]
                 for step in variant if "--on-push" in step.get("run", "")]
        self.assertEqual(len(steps), 1)
        command = steps[0].split("release_dry_run.py ", 1)[1].split(" > ", 1)[0].replace("\\\n", " ")
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "runs.json").write_text(json.dumps(self.runs()))
            for value in ("off", "", "--off", "-h", "--runs=x", "off --event schedule"):
                variables = {"EVENT": "push", "BEFORE": "", "GITHUB_SHA": "a" * 40, "RUNNER_TEMP": temp,
                             "ON_PUSH": value}
                argv = [re.sub(r"\$(\w+)", lambda match: variables[match[1]], word) for word in shlex.split(command)]
                with self.subTest(value=value), mock.patch.object(dry, "waiting_release", return_value="v9.9.9"), \
                        mock.patch.object(dry, "already_green", return_value=None), \
                        contextlib.redirect_stdout(io.StringIO()) as out, \
                        contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(dry.main(argv), 0)
                    self.assertEqual(out.getvalue(), "run=true\n")

    def test_the_dry_run_tags_a_commit_that_contains_the_change(self) -> None:
        run, _ = self.push({"scripts/release_request.py": "x\n"})
        self.assertTrue(run)
        target = dry.reconciled_target(self.history.root, self.history.main)
        self.assertEqual(target, self.history.main)
        self.assertEqual(self.history.git("show", f"{target}:scripts/release_request.py"), "x")

    def test_a_record_behind_another_merge_repeats_no_dry_run_and_loses_no_change(self) -> None:
        import test_release_request as trr  # noqa: PLC0415
        history = trr.History(self)
        first = history.main
        tested = dry.reconciled_target(history.root, first)

        def change(path: str) -> str:
            history.branch(history.main)
            history.write(path, "x\n")
            return history.commit(f"change {path}")

        landed = history.land(change("scripts/release_request.py"))
        record = history.reconcile(landed)
        between = history.land(change("docs/x.md"))
        late = history.land(record)
        # The record covers the release file, but the merge before it is not reconciled.
        self.assertNotEqual(dry.rr.observatory_cursor(history.root, between),
                            dry.rr.observatory_cursor(history.root, late))
        self.assertEqual(dry.reconciled_target(history.root, late), tested)
        run, reason = dry.gate(history.root, "push", between, late, self.runs())
        self.assertFalse(run)
        self.assertIn(f"no new commit: the newest reconciled one is still {tested[:12]}", reason)
        # Only a document is new to the next record, and its dry run still tests the release file.
        after = history.land(history.reconcile(late))
        self.assertEqual(dry.reconciled_target(history.root, after), after)
        run, reason = dry.gate(history.root, "push", late, after, self.runs())
        self.assertTrue(run, reason)
        self.assertIn("scripts/release_request.py", reason)

    def test_a_push_without_a_commit_to_tag_runs_nothing_and_says_why(self) -> None:
        with mock.patch.object(dry, "SEARCH_LIMIT", 0):
            run, reason = self.push({"scripts/release_request.py": "x\n"})
        self.assertFalse(run)
        self.assertIn("there is no commit a dry run could tag", reason)

    def test_a_refused_dry_run_says_so_in_the_summary(self) -> None:
        github = FakeGitHub(self, {})
        temp = github.root / "runner-temp"
        temp.mkdir()
        row = {"name": dry.FINALIZER, "head_branch": "main", "status": "in_progress", "id": 3}
        (temp / "runs.json").write_text(json.dumps(self.runs(row)))
        output = temp / "out"
        output.write_text("")
        done = subprocess.run(["bash", "-eo", "pipefail", "-c",
                               step_script("release-tag.yml", "Decide whether to run a dry run")], cwd=ROOT,
                              env=github.env(RUNNER_TEMP=str(temp), GITHUB_REF="refs/heads/main", GITHUB_SHA="a" * 40,
                                             EVENT="workflow_dispatch", BEFORE="", GITHUB_OUTPUT=str(output)),
                              capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr[-500:])
        self.assertEqual(output.read_text(), "run=false\n")
        self.assertIn("dry run: false (refused, because a release run may be in flight: "
                      "Finalize immutable SDK release on main (run 3))", (github.root / "summary.md").read_text())

    def test_a_push_that_is_not_a_new_reconcile_runs_nothing(self) -> None:
        import test_release_request as trr  # noqa: PLC0415
        history = trr.History(self)
        before = history.main
        history.branch(before)
        history.write("scripts/release_request.py", "x\n")
        landed = history.land(history.commit("a release-path change, not yet reconciled"))
        run, reason = dry.gate(history.root, "push", before, landed, self.runs())
        self.assertFalse(run)
        self.assertIn("no new Vellum commit", reason)

    def test_schedule_and_dispatch_run_and_nothing_else_does(self) -> None:
        for event in ("schedule", "workflow_dispatch"):
            self.assertEqual(dry.gate(ROOT, event, "", "a" * 40, self.runs())[0], True)
        for event in ("pull_request", "merge_group", "workflow_run"):
            self.assertEqual(dry.gate(ROOT, event, "", "a" * 40, self.runs())[0], False)

    def test_no_dry_run_while_a_release_may_be_in_flight(self) -> None:
        busy = [{"name": "Locked macOS GPU proof", "head_branch": "v0.1.11", "status": "in_progress", "id": 1},
                {"name": "Provenance and forbidden dependencies", "head_branch": "v0.1.11", "status": "queued", "id": 2},
                {"name": "Finalize immutable SDK release", "head_branch": "main", "status": "in_progress", "id": 3}]
        for row in busy:
            with self.subTest(row=row["name"]):
                for event in ("schedule", "workflow_dispatch"):
                    run, reason = dry.gate(ROOT, event, "", "a" * 40, self.runs(row))
                    self.assertFalse(run)
                    self.assertIn("in flight", reason)
                run, reason = self.push({"scripts/release_request.py": "x\n"}, self.runs(row))
                self.assertFalse(run)
                self.assertIn("in flight", reason)
                # The run's summary shows the first line only, so all of it has to be there.
                self.assertIn(f"No later record makes up for {self.history.main[:12]}: start a dry run by hand",
                              reason.splitlines()[0])
                # Nothing was refused if no dry run was due.
                self.assertIn("changes no release-path file", self.push({"docs/x.md": "x\n"}, self.runs(row))[1])
        idle = [{"name": "Locked macOS GPU proof", "head_branch": "main", "status": "in_progress", "id": 4},
                {"name": "Locked macOS GPU proof", "head_branch": "dry-run/v0.1.10/1-1", "status": "in_progress",
                 "id": 5},
                {"name": "Locked macOS GPU proof", "head_branch": "v0.1.11", "status": "completed", "id": 6}]
        self.assertEqual(dry.gate(ROOT, "schedule", "", "a" * 40, self.runs(*idle))[0], True)

    def test_no_scheduled_or_manual_dry_run_beside_an_unfinished_push_run(self) -> None:
        row = {"name": dry.TAG_WORKFLOW, "path": dry.TAG_WORKFLOW_PATH, "head_branch": "main", "event": "push",
               "status": "in_progress", "id": 7}
        self.assertIn(f"name: {dry.TAG_WORKFLOW}\n", (WORKFLOWS / "release-tag.yml").read_text())
        self.assertEqual(ROOT / dry.TAG_WORKFLOW_PATH, WORKFLOWS / "release-tag.yml")

        def without(*fields):
            return {name: value for name, value in row.items() if name not in fields}

        waits = [{**row, "status": status} for status in dry.ACTIVE]
        # A renamed workflow and a path with its ref are still this one. A missing field never rules a row out.
        waits += [{**row, "name": "renamed"}, {**row, "path": dry.TAG_WORKFLOW_PATH + "@refs/heads/main"},
                  *(without(name) for name in ("name", "path", "event", "status")), without("name", "path"), {"id": 7},
                  *({**row, "event": value} for value in (7, ["push"], {}, "", "unknown")),
                  {**without("path"), "name": 7}, {**without("path"), "name": " "}]
        # A path that names no file is a missing one, so the name decides.
        unusable = (7, "", " ", "@", "@refs/heads/main", " @refs/heads/main")
        waits += [{**row, "path": path} for path in unusable] + [{**without("name"), "path": path} for path in unusable]
        # This run lists itself, a finished push run waits for nothing, and another workflow can have the same name.
        ignored = [{**row, "event": "schedule"}, {**row, "event": "workflow_dispatch"}, {**row, "status": "completed"},
                   {**row, "path": ".github/workflows/other.yml"}, {**without("path"), "name": "Other"},
                   {**row, "path": "@refs/heads/main", "name": "Other"}]
        for event in ("schedule", "workflow_dispatch"):
            for other in waits:
                with self.subTest(event=event, waits=other):
                    run, reason = dry.gate(ROOT, event, "", "a" * 40, self.runs(other))
                    self.assertFalse(run)
                    self.assertIn("waiting for its own dry run: Sign the release tag (run 7)", reason)
            for other in ignored:
                with self.subTest(event=event, ignored=other):
                    self.assertTrue(dry.gate(ROOT, event, "", "a" * 40, self.runs(other))[0])
            for listing in ([None], [{}], [{"workflow_runs": ["x"]}], [{"workflow_runs": []}, 7]):
                with self.subTest(event=event, listing=listing):
                    run, reason = dry.gate(ROOT, event, "", "a" * 40, listing)
                    self.assertFalse(run)
                    self.assertIn("cannot be read", reason)
            with self.assertRaises(TypeError):
                dry.gate(ROOT, event, "", "a" * 40, [{"workflow_runs": None}])
        # A push run lists itself too; it must still start the dry run its change needs.
        self.assertTrue(self.push({"scripts/release_request.py": "x\n"}, self.runs(row))[0])

    def test_push_runs_of_the_tag_workflow_share_one_queue(self) -> None:
        # So only a scheduled or manual dry run can start beside a waiting push run, and the gate stops those.
        self.assertIn("\nconcurrency:\n  group: ${{ github.event_name == 'push' && 'release-tag' || 'release-dry-run' }}\n"
                      "  cancel-in-progress: false\n", (WORKFLOWS / "release-tag.yml").read_text())

    def test_a_missing_or_zero_before_falls_back_to_the_first_parent(self) -> None:
        import test_release_request as trr  # noqa: PLC0415
        history = trr.History(self)
        history.branch(history.main)
        history.write("scripts/release_request.py", "x\n")
        landed = history.land(history.commit("change"))
        after = history.land(history.reconcile(landed))
        for before in (dry.ZERO, "", "not-a-sha"):
            with self.subTest(before=before):
                run, reason = dry.gate(history.root, "push", before, after, self.runs())
                self.assertTrue(run, reason)
                self.assertIn("scripts/release_request.py", reason)

    def test_every_unfinished_run_state_counts_as_in_flight(self) -> None:
        for status in (*dry.ACTIVE, "action_required", "some_future_state"):
            with self.subTest(status=status):
                row = {"name": "Locked macOS GPU proof", "head_branch": "v0.1.11", "status": status, "id": 1}
                self.assertFalse(dry.gate(ROOT, "schedule", "", "a" * 40, self.runs(row))[0])
        done = {"name": "Locked macOS GPU proof", "head_branch": "v0.1.11", "status": "completed", "id": 1}
        self.assertTrue(dry.gate(ROOT, "schedule", "", "a" * 40, self.runs(done))[0])

    def test_the_gate_refuses_any_ref_but_main(self) -> None:
        github = FakeGitHub(self, {})
        temp = github.root / "runner-temp"
        temp.mkdir()
        (temp / "runs.json").write_text(json.dumps(self.runs()))
        script = step_script("release-tag.yml", "Decide whether to run a dry run")
        for ref, ok in (("refs/heads/main", True), ("refs/heads/feature", False), ("refs/tags/v0.1.10", False)):
            with self.subTest(ref=ref):
                output = temp / f"out-{ok}-{ref.replace('/', '_')}"
                output.write_text("")
                done = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=ROOT,
                                      env=github.env(RUNNER_TEMP=str(temp), GITHUB_REF=ref, GITHUB_SHA="a" * 40,
                                                     EVENT="schedule", BEFORE="", GITHUB_OUTPUT=str(output)),
                                      capture_output=True, text=True, check=False)
                self.assertEqual(done.returncode == 0, ok, done.stderr[-500:])
                self.assertEqual(output.read_text(), "run=true\n" if ok else "")

    def test_push_runs_serialize_as_one_and_dry_runs_queue_apart(self) -> None:
        # One workflow-level group keeps a run's select and sign together, as
        # before; scheduled and manual dry runs never take a push run's slot.
        text = (WORKFLOWS / "release-tag.yml").read_text()
        self.assertIn("concurrency:\n  group: ${{ github.event_name == 'push' && 'release-tag' || 'release-dry-run' }}\n"
                      "  cancel-in-progress: false\n", text)
        self.assertEqual(text.count("concurrency:"), 1)
        trigger = text[text.index("\non:\n"):text.index("\npermissions:")]
        self.assertIn("  push:\n    branches: [main]\n    paths: [provenance/pulp-observatory/cursor.json]\n", trigger)
        self.assertIn("  schedule:\n    - cron: '17 9 * * 1'\n", trigger)
        self.assertIn("  workflow_dispatch:\n", trigger)
        gate = job_text("release-tag.yml", "dry-run-gate")
        self.assertNotIn("environment", gate)
        self.assertNotIn("secrets.", gate)
        # Without the token no dry run is known to be green, and every push repeats one.
        self.assertIn("        id: gate\n        env:\n          GH_TOKEN: ${{ github.token }}\n", gate)
        for status in dry.ACTIVE:
            self.assertIn(status, gate)

    def test_an_unreadable_previous_commit_runs_nothing_and_says_why(self) -> None:
        import test_release_request as trr  # noqa: PLC0415
        history = trr.History(self)
        history.branch(history.main)
        history.write("scripts/release_request.py", "x\n")
        landed = history.land(history.commit("change"))
        after = history.land(history.reconcile(landed))
        run, reason = dry.gate(history.root, "push", "f" * 40, after, self.runs())
        self.assertFalse(run)
        self.assertIn("cannot be read", reason)


class FailureReport(unittest.TestCase):
    """The first error a failed job printed, not the exit code that ended it."""

    STEP_TIME = "2026-12-24T03:26:27Z"
    LOG = "\n".join(f"2026-12-24T03:26:27.0Z {line}" for line in (
        "##[group]Run set -e", "\x1b[36;1mecho error: the script itself\x1b[0m",
        "##[endgroup]", "-- Configuring",
        "CMake Error at tools/mirror/VellumMirror.cmake:125 (message):", "  the mirror `cannot` be packaged",
        "", "  @someone record\x07", "Call Stack", "##[error]Process completed with exit code 1."))

    def job(self, name: str = "sdk-ios-device-release", step: str = "Build it", conclusion: str = "failure") -> dict:
        return {"id": 7, "name": name, "conclusion": conclusion, "html_url": "https://example/job/7",
                "steps": [{"name": "Check out", "conclusion": "success"}, {"name": step, "conclusion": conclusion,
                          "started_at": self.STEP_TIME, "completed_at": self.STEP_TIME}]}

    def report(self, *jobs: dict, nightly: bool = False, log=None) -> str:
        return dry.failures("5", nightly, lambda path, key: list(jobs), log or (lambda job: self.LOG))

    def test_the_first_error_of_the_failed_step_is_reported(self) -> None:
        self.assertEqual(dry.error_lines(dry.step_log(self.LOG, self.job()["steps"][1])), [
            "CMake Error at tools/mirror/VellumMirror.cmake:125 (message):", "  the mirror `cannot` be packaged",
            "  @someone record\\x07"])
        text = self.report(self.job(), self.job("passed", conclusion="success"))
        self.assertIn('**sdk-ios-device-release** concluded `failure` at step "Build it": https://example/job/7', text)
        self.assertIn("\n      CMake Error at", text)
        self.assertNotIn("**passed**", text)
        self.assertNotIn("Process completed", text)

    def test_another_steps_error_is_not_reported(self) -> None:
        def step(second: int, *lines: str) -> list[str]:
            return [f"2026-12-24T03:26:{second:02}.5000000Z {line}"
                    for line in ("##[group]Run x", "##[endgroup]", *lines, "##[error]Process completed with exit code 1.")]

        ignored, real, cleanup = (step(10, "error: ignored"), step(20, "error: the real one"), step(30, "error: cleanup"))
        times = {"started_at": "2026-12-24T03:26:20Z", "completed_at": "2026-12-24T03:26:20Z"}
        # continue-on-error leaves the steps before and after with their own errors.
        log = "\n".join((*ignored, *real, *cleanup))
        self.assertEqual(dry.error_lines(dry.step_log(log, times)), ["error: the real one"])
        job = self.job()
        job["steps"][1].update(times)
        text = self.report(job, log=lambda number: log)
        self.assertIn("the real one", text)
        self.assertNotIn("ignored", text)
        self.assertNotIn("cleanup", text)

    def test_same_second_cleanup_does_not_supply_the_failed_steps_error(self) -> None:
        log = "\n".join(f"2026-12-24T03:26:20.5Z {line}" for line in (
            "##[group]Run build", "##[endgroup]", "error: build failed",
            "##[error]Process completed with exit code 1.",
            "##[group]Run cleanup", "##[endgroup]", "error: cleanup failed",
            "##[error]Process completed with exit code 1."))
        job = self.job()
        job["steps"][1].update(started_at="2026-12-24T03:26:20Z", completed_at="2026-12-24T03:26:20Z")
        text = self.report(job, log=lambda _: log)
        self.assertIn('at step "Build it"', text)
        self.assertIn("excerpt is ambiguous", text)
        self.assertNotIn("cleanup failed", text)

    def test_a_step_with_no_known_error_reports_its_last_line(self) -> None:
        self.assertEqual(dry.error_lines(["##[endgroup]", "first", "100% Unzipping",
                                          "##[error]Process completed with exit code 1."]), ["100% Unzipping"])
        self.assertEqual(dry.error_lines(["##[error]Process completed with exit code 1."]), [])
        self.assertEqual(dry.error_lines(["##[endgroup]", "##[error]the tag is wrong"]), ["##[error]the tag is wrong"])
        self.assertIsNone(dry.step_log(self.LOG, {}))

    def test_an_unreadable_log_still_names_the_leg(self) -> None:
        def log(job: int) -> str:
            raise subprocess.CalledProcessError(1, "gh")

        self.assertIn("**sdk-ios-device-release**", self.report(self.job(), log=log))
        self.assertIn("could not be read", self.report(self.job(), log=log))

    def test_a_nightly_reports_release_legs_and_reproducibility_only(self) -> None:
        self.assertIn("sdk-ios", self.report(self.job(), nightly=True))
        self.assertIn("gpu-macos", self.report(self.job("gpu-macos-arm64", dry.REPRODUCIBLE_STEP), nightly=True))
        self.assertEqual(self.report(self.job("gpu-macos-arm64", "Run tests"), nightly=True), "")
        self.assertIn(f"- name: {dry.REPRODUCIBLE_STEP}\n", (WORKFLOWS / "gpu-macos.yml").read_text())

    def test_the_log_is_read_by_both_gh_generations(self) -> None:
        refused, read = subprocess.CompletedProcess([], 1, "", ""), subprocess.CompletedProcess([], 0, "log", "")
        for answers in ([read], [refused, read]):
            with mock.patch.object(dry.subprocess, "run", side_effect=answers) as run:
                self.assertEqual(dry.job_log(7), "log")
                self.assertEqual(run.call_count, len(answers))


class Watchdog(unittest.TestCase):
    """The watchdog step, run as written against a stand-in gh and report script."""

    GH = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
open(os.environ["CALLS"], "a").write(json.dumps(args) + "\\n")
if "issues" == args[3].rsplit("/", 1)[-1] and "GET" in args:
    if os.environ["TITLE"] in os.environ["OPEN"].split("|"):
        print(9)
elif args[2].endswith("/jobs?per_page=100"):
    if os.environ["JOBS"] == "unreadable":
        sys.exit(1)
    print(os.environ["JOBS"].replace(" ", "\\n"))
"""

    def run_step(self, workflow: str = "Locked macOS GPU proof", conclusion: str = "failure", event: str = "push",
                 branch: str = DRY_TAG, opened: str = "", report: str = "- **sdk-intel-release** differs",
                 jobs: str = "", exits: int = 0) -> tuple[list[list[str]], str]:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "bin").mkdir()
            (root / "scripts").mkdir()
            (root / "bin/gh").write_text(self.GH)
            (root / "bin/gh").chmod(0o755)
            (root / "scripts/release_dry_run.py").write_text(
                f"import sys\nopen({str(root / 'asked')!r}, 'w').write(' '.join(sys.argv[1:]))\n"
                f"print({report!r}, end='')\nsys.exit({exits})\n")
            (root / "calls").write_text("")
            done = subprocess.run(
                ["bash", "-e", "-c", step_script("release-watchdog.yml", "Maintain the tracking issue")], cwd=root,
                env={**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}", "CALLS": str(root / "calls"),
                     "OPEN": opened, "JOBS": jobs, "RUNNER_TEMP": str(root), "GITHUB_REPOSITORY": REPOSITORY,
                     "WORKFLOW": workflow, "CONCLUSION": conclusion, "EVENT": event, "HEAD_BRANCH": branch,
                     "RUN_URL": "https://example/runs/5", "RUN_ID": "5", "HEAD_SHA": "a" * 40, "OWNER": "the owner"},
                capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            calls = [json.loads(line) for line in (root / "calls").read_text().splitlines()]
            self.asked = (root / "asked").read_text() if (root / "asked").exists() else ""
            body = (root / "body.md").read_text() if (root / "body.md").exists() else ""
        return [call for call in calls if "POST" in call or "PATCH" in call], body

    def test_a_failed_dry_run_opens_its_own_issue_with_the_leg_and_an_owner(self) -> None:
        writes, body = self.run_step(opened="Release pipeline failed: Locked macOS GPU proof")
        self.assertEqual(len(writes), 1)
        self.assertIn("title=Release rehearsal failed: Locked macOS GPU proof", writes[0])
        for text in ("- **sdk-intel-release** differs", "Owner: the owner.", "https://example/runs/5",
                     "No release tag was made."):
            self.assertIn(text, body)
        self.assertNotIn("retire the tag", body)
        self.assertEqual(self.asked, "failures --run-id 5")

    def test_a_repeated_failure_updates_the_issue_and_notifies(self) -> None:
        writes, _ = self.run_step(opened="Release rehearsal failed: Locked macOS GPU proof")
        self.assertEqual([(call[2], call[3].rsplit("issues", 1)[1]) for call in writes],
                         [("PATCH", "/9"), ("POST", "/9/comments")])

    def test_a_release_tag_failure_keeps_its_own_issue_and_advice(self) -> None:
        writes, body = self.run_step(branch="v0.1.10")
        self.assertIn("title=Release pipeline failed: Locked macOS GPU proof", writes[0])
        self.assertIn("retire the tag", body)

    def test_a_refused_tag_is_not_called_frozen(self) -> None:
        writes, body = self.run_step("Sign the release tag", branch="main")
        self.assertIn("title=Release pipeline failed: Sign the release tag", writes[0])
        self.assertIn("no release tag was made", body)
        self.assertNotIn("retire the tag", body)

    RELEASE, REHEARSAL = "Release pipeline failed: ", "Release rehearsal failed: "

    UNKNOWN = "Release run kind unknown: "

    def test_unclassified_finalizer_startup_failure_leaves_publication_issue_alone(self) -> None:
        for jobs in ("unreadable", "", "release-platforms=failure finalize-sdk-release=skipped"):
            with self.subTest(jobs=jobs):
                writes, body = self.run_step(
                    dry.FINALIZER, conclusion="startup_failure", event="workflow_run", branch="main",
                    opened=self.RELEASE + dry.FINALIZER, jobs=jobs)
                self.assertEqual(len(writes), 1)
                self.assertIn("title=" + self.UNKNOWN + dry.FINALIZER, writes[0])
                self.assertNotIn("retire the tag", body)
                self.assertIn("Close this issue after", body)

    def closed(self, workflow: str, jobs: str) -> list[str]:
        """Which of the workflow's two issues, when both are open, a successful run with these jobs closes."""
        found = []
        for title in (self.RELEASE + workflow, self.REHEARSAL + workflow):
            writes, _ = self.run_step(workflow, "success", "workflow_run", "main", title, jobs=jobs)
            if any("state=closed" in call for call in writes):
                found.append(title)
        return found

    def test_a_dry_runs_finalizer_and_a_releases_have_separate_issues(self) -> None:
        for jobs, title, advice, other in (
                ("finalize-sdk-release=failure clean-dry-run=success", self.REHEARSAL, "No release tag", "retire the tag"),
                ("finalize-sdk-release=success clean-dry-run=failure", self.REHEARSAL, "No release tag", "retire the tag"),
                ("finalize-sdk-release=failure clean-dry-run=skipped", self.RELEASE, "retire the tag", "No release tag"),
                ("unreadable", self.UNKNOWN, "could not classify", "retire the tag")):
            with self.subTest(jobs=jobs):
                writes, body = self.run_step(dry.FINALIZER, event="workflow_run", branch="main", jobs=jobs)
                self.assertIn(f"title={title}{dry.FINALIZER}", writes[0])
                self.assertIn(advice, body)
                self.assertNotIn(other, body)
        for jobs, closes in (("finalize-sdk-release=success clean-dry-run=success", [self.REHEARSAL]),
                             ("finalize-sdk-release=success clean-dry-run=skipped", [self.RELEASE]),
                             # The GPU run of a dry run failed, so only the cleanup ran.
                             ("finalize-sdk-release=skipped clean-dry-run=success", []), ("unreadable", []), ("", [])):
            with self.subTest(jobs=jobs):
                self.assertEqual(self.closed(dry.FINALIZER, jobs), [title + dry.FINALIZER for title in closes])
        jobs = (WORKFLOWS / "sdk-release.yml").read_text()
        self.assertIn("    name: finalize-sdk-release\n", jobs)
        self.assertIn("\n    name: clean-dry-run\n    needs: [validate-sdk-artifacts, finalize-sdk-release]\n    if: >-\n"
                      "      always() &&\n      github.event.workflow_run.event == 'push' &&\n"
                      "      startsWith(github.event.workflow_run.head_branch, 'dry-run/v')\n", jobs)

    def test_a_red_nightly_leg_opens_an_owned_issue_and_other_nightly_failures_do_not(self) -> None:
        writes, body = self.run_step(event="schedule", branch="main")
        self.assertIn("title=Nightly release legs failed", writes[0])
        self.assertIn("Owner: the owner.", body)
        self.assertEqual(self.asked, "failures --run-id 5 --nightly")
        self.assertEqual(self.run_step(event="schedule", branch="main", report="")[0], [])

    def test_a_run_whose_jobs_cannot_be_read_is_still_reported(self) -> None:
        for event, branch in (("push", DRY_TAG), ("schedule", "main")):
            writes, body = self.run_step(event=event, branch=branch, report="", exits=1)
            self.assertEqual(len(writes), 1)
            self.assertIn("could not be read", body)

    def test_only_a_success_of_the_same_kind_closes_an_issue(self) -> None:
        nightly, rehearsal = "Nightly release legs failed", "Release rehearsal failed: Locked macOS GPU proof"
        for opened, event, branch, closes in (
                (rehearsal, "push", DRY_TAG, True), (rehearsal, "push", "v0.1.10", False),
                (rehearsal, "schedule", "main", False), (nightly, "schedule", "main", True),
                (nightly, "push", DRY_TAG, False)):
            with self.subTest(opened=opened, event=event, branch=branch):
                writes, _ = self.run_step(conclusion="success", event=event, branch=branch, opened=opened)
                self.assertEqual(any("state=closed" in call for call in writes), closes)

    def test_the_tag_workflow_closes_only_the_issue_of_what_it_signed(self) -> None:
        workflow = "Sign the release tag"
        for jobs, closes in (
                ("select-release-commit=success dry-run-gate=success sign-release-tag=skipped", []), ("unreadable", []),
                ("sign-release-tag=skipped sign-dry-run-tag=success", [self.REHEARSAL]),
                ("sign-release-tag=success sign-dry-run-tag=skipped", [self.RELEASE]),
                ("sign-release-tag=success sign-dry-run-tag=success", [self.RELEASE, self.REHEARSAL])):
            with self.subTest(jobs=jobs):
                self.assertEqual(self.closed(workflow, jobs), [title + workflow for title in closes])

    def test_a_failed_canary_is_a_rehearsal_and_a_refused_release_is_not(self) -> None:
        workflow = "Sign the release tag"
        for jobs, title in (("sign-dry-run-tag=failure select-release-commit=skipped", self.REHEARSAL),
                            ("dry-run-gate=cancelled select-release-commit=success", self.REHEARSAL),
                            ("sign-dry-run-tag=failure select-release-commit=failure", self.RELEASE),
                            ("sign-dry-run-tag=success select-release-commit=failure", self.RELEASE),
                            ("unreadable", self.RELEASE)):
            with self.subTest(jobs=jobs):
                writes, _ = self.run_step(workflow, branch="main", jobs=jobs)
                self.assertIn(f"title={title}{workflow}", writes[0])
        text = (WORKFLOWS / "release-tag.yml").read_text()
        for name in ("select-release-commit", "release-policy-check", "sign-release-tag", "dry-run-gate",
                     "dry-run-policy-check", "sign-dry-run-tag"):
            self.assertIn(f"\n  {name}:\n    name: {name}\n", text)

    def test_a_desktop_run_that_built_nothing_closes_nothing(self) -> None:
        opened = self.REHEARSAL + "Desktop SDK producer"
        for jobs, closes in (("select=success", False), ("select=success sdk-linux-x64-release=skipped", False),
                             ("unreadable", False), ("select=success sdk-linux-x64-release=success", True)):
            with self.subTest(jobs=jobs):
                writes, _ = self.run_step("Desktop SDK producer", "success", opened=opened, jobs=jobs)
                self.assertEqual(any("state=closed" in call for call in writes), closes)

    def test_the_watchdog_admits_the_nightly_and_can_read_runs(self) -> None:
        text = (WORKFLOWS / "release-watchdog.yml").read_text()
        self.assertIn("  actions: read\n", text)
        self.assertIn("&& github.event.workflow_run.event == 'schedule'\n"
                      "        && github.event.workflow_run.head_branch == 'main')", text)


GPU_RUN, PROVENANCE_RUN = dry.REQUIRED_JOBS


class GreenRehearsal(unittest.TestCase):
    """No release tag without a dry run of the same source that passed every leg."""

    SIGNED = "2026-12-24T01:00:00Z"
    BOUNDARY = dry.LEGACY_BOUNDARY
    RELEASE_GPU = (WORKFLOWS / "gpu-macos.yml").read_text()
    GPU = re.sub(r"(?ms)^  sdk-(?:ios-device|ios-simulator|android)-release:\n.*?(?=^  [\w-]+:\n)", "", RELEASE_GPU)

    def setUp(self) -> None:
        import test_release_request as trr  # noqa: PLC0415
        self.history = trr.History(self)
        self.legacy = self.history.land(self.history.reconcile(self.workflow("jobs:\n  gpu-macos-arm64:\n")))
        add_desktop_policy(self.history.root)
        self.workflow(self.GPU)
        self.commit = self.history.land(self.history.reconcile(self.history.bump()))
        boundary = mock.patch.object(dry, "LEGACY_BOUNDARY", self.legacy)
        boundary.start()
        self.addCleanup(boundary.stop)
        self.runs: list[dict] = []
        self.finalizers: list[dict] = []
        self.jobs: dict[int, list[dict]] = {}
        self.earlier: dict[tuple[int, int], list[dict]] = {}  # An attempt whose jobs differ from the run's newest.
        self.slept, self.asked = 0, self.commit
        self.sign("completed", "success")

    def workflow(self, text: str) -> str:
        """Land this GPU workflow on the scratch main."""
        self.history.branch(self.history.main)
        self.history.write(GPU_RUN, text)
        return self.history.land(self.history.commit("workflow"))

    def sign(self, status: str, conclusion: str | None) -> None:
        self.jobs[41] = [{"name": "select-release-commit", "status": "in_progress", "conclusion": None},
                         {"name": dry.SIGN_JOB, "status": status, "conclusion": conclusion, "started_at": self.SIGNED}]

    def dry_run(self, tag: str = DRY_TAG, commit: str | None = None, created: str = "2026-12-24T01:01:00Z",
                status: str = "completed", required: dict | None = None, **conclusions: str | None) -> None:
        """Both runs of dry-run tag `tag`; `conclusions` overrides a job's (None: unfinished, "absent": no row).

        A GPU run that succeeds also starts a green finalizer run.
        """
        required = required or dry.required_jobs(self.history.root, self.commit)
        for path, names in required.items():
            if path == dry.FINALIZER_PATH:
                continue
            number = 100 + len(self.runs)
            green = status == "completed" and all(conclusions.get(self.key(name), "success") == "success"
                                                  for name in names)
            self.runs.append({"id": number, "run_attempt": 1, "path": path, "head_branch": tag, "head_sha": commit or self.commit,
                              "status": status, "created_at": created, "html_url": f"https://example/runs/{number}",
                              "conclusion": None if status != "completed" else "success" if green else "failure"})
            self.jobs[number] = self.rows(names, conclusions)
            if path == matrix.DESKTOP_WORKFLOW:
                for row in self.jobs[number]:
                    platform = next(name for name in matrix.PRODUCER_LEGS if matrix.desktop_job(name) == row["name"])
                    row.update(id=1000 + len(self.jobs), workflow_name=matrix.DESKTOP_WORKFLOW_NAME, runner_id=7, runner_name="hosted 7",
                               labels=[matrix.PRODUCER_LEGS[platform]["runner"]], created_at="2026-12-24T01:02:00Z",
                               started_at="2026-12-24T01:02:05Z", completed_at="2026-12-24T01:30:00Z")
            if path in dry.REQUIRED_JOBS:
                self.name_tag(number)
            if path == GPU_RUN and green:
                self.finalizer(number, extra=required[dry.FINALIZER_PATH][len(dry.FINALIZER_JOBS):])

    def name_tag(self, run: int, objects: tuple[str, ...] = (TAG_OBJECT,)) -> None:
        """Make `run`'s first job name these tag objects, or the usual one."""
        steps = self.jobs[run][0]["steps"] if self.jobs[run] else []
        steps[:] = [step for step in steps if "tag object" not in step["name"]] + [
            {"name": f"Signed tag object {name}", "conclusion": "success"} for name in objects]

    @staticmethod
    def key(name: str) -> str:
        return re.sub(r"[^a-z0-9]+", "_", name).strip("_")

    def rows(self, names: tuple[str, ...], conclusions: dict) -> list[dict]:
        found = [(name, conclusions.get(self.key(name), "success")) for name in names]
        return [{"name": name, "status": "completed" if result else "in_progress", "conclusion": result,
                 "steps": [{"name": "Check out", "conclusion": "success"}, {"name": "Build it", "conclusion": result}]}
                for name, result in found if result != "absent"]

    def finalizer(self, source: int, status: str = "completed", extra: tuple[str, ...] = (), attempt: int = 1,
                  producer: tuple[int, int] = (102, 1), **conclusions: str | None) -> int:
        """A finalizer run started by GPU run `source`; `conclusions` as for dry_run."""
        number = 500 + len(self.finalizers)
        failed = status == "completed" and set(conclusions.values()) - {"success"}
        self.finalizers.append({"id": number, "run_attempt": 1, "head_sha": "d" * 40, "path": dry.FINALIZER_PATH, "head_branch": "main", "status": status,
                                "conclusion": None if status != "completed" else "failure" if failed else "success",
                                "html_url": f"https://example/runs/{number}"})
        self.jobs[number] = [{"name": dry.SOURCE_JOB, "status": "completed", "conclusion": "success", "steps": [
            {"name": dry.SOURCE_STEP.format(source, attempt), "conclusion": "success"}]},
            *self.rows((*dry.FINALIZER_JOBS, *extra), conclusions)]
        for row in self.jobs[number]:
            if row["name"] in extra:
                row["steps"].append({"name": dry.PRODUCER_STEP.format(*producer), "conclusion": "success"})
        self.name_tag(number)
        return number

    def read(self, path: str, key: str, timeout: float = 1) -> list[dict]:
        self.assertTrue(0 < timeout <= dry.READ_SECONDS)
        if key == "jobs":
            number, attempt = (int(part) for part in re.fullmatch(
                r"runs/(\d+)/attempts/(\d+)/jobs\?per_page=100", path).groups())
            head = next((run["head_sha"] for run in self.runs + self.finalizers if run["id"] == number), self.asked)
            return [{"run_id": number, "run_attempt": attempt, "head_sha": head, **row}
                    for row in self.earlier.get((number, attempt), self.jobs[number])]
        if path.startswith("workflows/"):
            self.assertRegex(path, r"^workflows/sdk-release\.yml/runs\?event=workflow_run&created=%3E%3D2026-12-24T")
            return self.finalizers
        self.assertIn("&event=push&", path)
        return [run for run in self.runs if f"head_sha={run['head_sha']}&" in path]

    def sleep(self, seconds: float) -> None:
        self.slept += seconds

    def require(self, commit: str | None = None, sleep=None) -> str:
        self.asked = commit or self.commit
        with contextlib.redirect_stdout(io.StringIO()):
            return dry.require_green(self.history.root, self.asked, "0.1.10", 41, 1, self.read,
                                     lambda: self.slept, sleep or self.sleep)

    def refusal(self, commit: str | None = None) -> str:
        with self.assertRaises(dry.DryRunError) as caught:
            self.require(commit)
        return str(caught.exception)

    def test_a_dry_run_that_passed_every_leg_lets_the_tag_be_made(self) -> None:
        self.dry_run()
        self.assertEqual(self.require(), DRY_TAG)
        self.assertEqual(self.slept, 0)

    def test_any_leg_that_did_not_pass_refuses_and_is_named(self) -> None:
        for path, required in dry.REQUIRED_JOBS.items():
            for name in required:
                for result in ("failure", "skipped", "cancelled", "timed_out", "absent"):
                    with self.subTest(name=name, result=result):
                        self.runs = []
                        self.dry_run(**{name.replace("-", "_"): result})
                        message = self.refusal()
                        self.assertIn(f"{name} concluded ", message)
                        self.assertIn(next(run["html_url"] for run in self.runs if run["path"] == path), message)
                        if result == "failure":
                            self.assertIn("'Build it'", message)

    def test_every_failed_leg_is_named(self) -> None:
        self.dry_run(sdk_intel_release="failure", provenance_verify="failure")
        message = self.refusal()
        self.assertIn("sdk-intel-release", message)
        self.assertIn("provenance-verify", message)

    def test_a_run_with_two_different_rows_never_counts_as_green(self) -> None:
        for listing in ("runs", "finalizers"):
            for change in ({"conclusion": "failure"}, {"status": "in_progress", "conclusion": None}, {"head_branch": "other"}):
                for first in (True, False):
                    with self.subTest(listing=listing, change=change, first=first):
                        self.runs, self.finalizers, self.slept = [], [], 0
                        self.dry_run()
                        self.assertEqual(self.require(), DRY_TAG)
                        rows = getattr(self, listing)
                        rows.insert(0 if first else len(rows), dict(rows[0]))  # A page can repeat a row.
                        self.assertEqual(self.require(), DRY_TAG)
                        rows[0 if first else -1].update(change)
                        self.assertIn("answer could not be read (ValueError)", self.refusal())

    def test_a_run_listed_under_two_commits_never_counts_as_green(self) -> None:
        # One answer per equivalent commit: the contradicting row can belong to a commit or a tag that is left out.
        later = self.history.land(self.history.reconcile(self.commit))
        self.dry_run(commit=later)
        self.assertEqual(self.require(later), DRY_TAG)
        for change in ({}, {"conclusion": "failure"}, {"head_branch": "main"}, {"path": ".github/workflows/other.yml"}):
            with self.subTest(change=change):
                self.slept, extra = 0, {**self.runs[0], "head_sha": self.commit, **change}
                with mock.patch.object(self, "runs", [*self.runs, extra]):
                    self.assertIn("answer could not be read (ValueError)", self.refusal(later))

    def test_a_finalizer_listed_as_a_run_of_the_dry_run_never_counts_as_green(self) -> None:
        self.dry_run()
        self.finalizers.append({**self.finalizers[0], "id": self.runs[0]["id"]})
        self.assertIn("answer could not be read (ValueError)", self.refusal())

    def test_a_push_run_excluded_by_tag_selection_cannot_match_finalizer(self) -> None:
        self.dry_run()
        self.runs.append({**self.finalizers[0], "head_sha": self.commit,
                          "path": ".github/workflows/other.yml", "head_branch": "other"})
        required = dry.required_jobs(self.history.root, self.commit)
        tag, selected, push_listing = dry.newest_dry_run([self.commit], "0.1.10", required, self.read)

        def read(path: str, key: str, timeout: float = 1) -> list[dict]:
            if path.startswith("runs/500/attempts/"):
                return [{"run_id": 500, "run_attempt": 1, "head_sha": self.finalizers[0]["head_sha"], **row}
                        for row in self.jobs[500]]
            return self.read(path, key, timeout)

        with self.assertRaises(ValueError):
            dry.judge(self.history.root, tag, selected, required, read, push_listing)

    def finalized(self, *args, **conclusions) -> int:
        """A dry run whose GPU and provenance runs are green, with this finalizer run instead of a green one."""
        self.runs, self.finalizers, self.slept = [], [], 0
        self.dry_run()
        self.finalizers = []
        return self.finalizer(100, *args, **conclusions)

    def test_every_finalizer_job_must_succeed(self) -> None:
        self.finalized()
        self.assertEqual(self.require(), DRY_TAG)
        for name in dry.FINALIZER_JOBS:
            for result in ("failure", "skipped", "cancelled", "timed_out", "absent"):
                with self.subTest(name=name, result=result):
                    number = self.finalized(**{self.key(name): result})
                    message = self.refusal()
                    self.assertIn(f"{name} concluded {'missing' if result == 'absent' else result}", message)
                    self.assertIn(f"https://example/runs/{number}", message)
                    self.assertEqual(self.slept, 0)

    def test_every_leg_the_finalizer_validates_must_succeed(self) -> None:
        leg = f"{dry.VALIDATE_JOB}linux-x64)"
        rows = [{"platform": name} for name in ("darwin-arm64", "darwin-x64", "linux-x64")]
        answer = {"legacy-only": "false", "matrix": json.dumps({"include": rows})}
        with mock.patch.object(dry, "finalizer_selection", return_value=answer):
            self.finalized(extra=(leg,))
            self.assertEqual(self.require(), DRY_TAG)
            self.finalized(extra=(leg,), **{self.key(leg): "failure"})
            self.assertIn(f"{leg} concluded failure", self.refusal())
            # A selected leg that the finalizer never reports is required all the same.
            self.finalized()
            self.assertIn(f"{leg} concluded missing", self.refusal())

    def test_a_running_finalizer_is_waited_for(self) -> None:
        for name in dry.FINALIZER_JOBS:
            for result in (None, "absent"):
                with self.subTest(name=name, result=result):
                    self.finalized("in_progress", **{self.key(name): result})
                    message = self.refusal()
                    self.assertIn("no green dry run in 5 hours", message)
                    self.assertIn(name, message)
        self.finalized("in_progress", finalize_sdk_release=None)

        def sleep(seconds: float) -> None:
            self.sleep(seconds)
            self.finalizers = []
            self.finalizer(100)

        self.assertEqual(self.require(sleep=sleep), DRY_TAG)
        self.assertEqual(self.slept, dry.POLL_SECONDS)

    def test_the_finalizer_run_itself_must_succeed(self) -> None:
        # Its required jobs passed, but another one, such as the cleanup, did not or still runs.
        for conclusion in ("failure", "cancelled", "timed_out"):
            with self.subTest(conclusion=conclusion):
                number = self.finalized()
                self.finalizers[0]["conclusion"] = conclusion
                self.assertIn(f"the {dry.FINALIZER_PATH} run concluded {conclusion}: https://example/runs/{number}", self.refusal())
                self.assertEqual(self.slept, 0)
        number = self.finalized("in_progress")
        self.assertIn(f"has not finished {dry.FINALIZER_PATH} (run {number})", self.refusal())

        def sleep(seconds: float) -> None:
            self.sleep(seconds)
            self.finalizers[0].update(status="completed", conclusion="success")

        self.slept = 0
        self.assertEqual(self.require(sleep=sleep), DRY_TAG)
        self.assertEqual(self.slept, dry.POLL_SECONDS)

    def test_only_a_finalizer_that_names_this_gpu_run_counts(self) -> None:
        # Another run's green finalizer, one without the name, and none at all are never green.
        self.dry_run()
        # Nor is the right step name in another job, or a selector job that has no steps yet.
        other = [{"name": "other", "steps": [{"name": dry.SOURCE_STEP.format(100, 1)}]}]
        for source in (99, 1000, 10, None):
            with self.subTest(source=source):
                self.finalizers, self.slept = [], 0
                if source:
                    self.jobs[self.finalizer(source)] += other
                message = self.refusal()
                self.assertIn("no green dry run in 5 hours", message)
                self.assertIn("no run of it names GPU run 100 attempt 1", message)

    def test_the_newest_finalizer_of_the_gpu_run_decides(self) -> None:
        self.finalized(finalize_sdk_release="failure")
        self.finalizer(100)
        self.assertEqual(self.require(), DRY_TAG)
        self.finalizer(100, validate_universal_sdk="failure")
        self.finalizers.append({"id": 900, "head_sha": "d" * 40, "conclusion": "skipped"})
        self.assertIn("validate-universal-sdk concluded failure", self.refusal())

    def test_a_gpu_run_that_did_not_succeed_starts_no_finalizer(self) -> None:
        self.dry_run()
        self.runs[0]["conclusion"] = "failure"
        self.assertIn(f"the {GPU_RUN} run concluded failure", self.refusal())
        self.assertEqual(self.slept, 0)

    def test_the_provenance_run_itself_must_succeed(self) -> None:
        self.dry_run()
        for conclusion in ("failure", "cancelled"):
            self.runs[1]["conclusion"] = conclusion
            self.assertIn(f"the {PROVENANCE_RUN} run concluded {conclusion}", self.refusal())
        self.runs[1].update(status="in_progress", conclusion=None)
        self.assertIn(f"has not finished {PROVENANCE_RUN} (run 101)", self.refusal())

    def test_an_older_attempts_finalizer_never_counts(self) -> None:
        self.dry_run()
        self.runs[0]["run_attempt"] = 2
        self.assertIn("no run of it names GPU run 100 attempt 2", self.refusal())
        self.slept = 0
        self.finalizer(100, attempt=2)
        self.assertEqual(self.require(), DRY_TAG)
        self.finalizer(100)  # a late rerun for attempt 1 does not replace it
        self.assertEqual(self.require(), DRY_TAG)

    def test_job_rows_must_be_unique_and_the_runs_own(self) -> None:
        for number in (41, 100, 101, 500):
            for change in ({"run_id": 7}, {"run_attempt": 9}, {"head_sha": "e" * 40}, None):
                with self.subTest(run=number, change=change):
                    self.runs, self.finalizers, self.slept = [], [], 0
                    self.sign("completed", "failure")
                    if number != 41:
                        self.dry_run()
                    rows = self.jobs[number]
                    rows.append(dict(rows[-1])) if change is None else rows[-1].update(change)
                    message = self.refusal()
                    self.assertIn("no green dry run in 5 hours", message)
                    self.assertIn("the result is unknown", message)

    def test_every_run_must_name_one_signed_tag_object(self) -> None:
        # Never green, and never an error that ends the wait: the last case turns green later.
        for runs in ((100,), (101,), (500,), (100, 101, 500)):
            for objects in ((), ("e" * 40,) * len(runs), (TAG_OBJECT, TAG_OBJECT), (TAG_OBJECT, "e" * 40), ("not-an-object",)):
                with self.subTest(runs=runs, objects=objects):
                    self.runs, self.finalizers, self.slept = [], [], 0
                    self.dry_run()
                    for run in runs:
                        self.name_tag(run, objects)
                    message = self.refusal()
                    self.assertIn("no green dry run in 5 hours", message)
                    self.assertIn("do not each name the same commit and signed tag object", message)
        self.slept = 0
        self.assertEqual(self.require(sleep=lambda seconds: (self.sleep(seconds), [self.name_tag(run) for run in runs])), DRY_TAG)
        # A failed step names nothing.
        self.jobs[500][0]["steps"][-1]["conclusion"] = "failure"
        self.assertIn("do not each name", self.refusal())

    def test_runs_of_two_equivalent_commits_never_combine(self) -> None:
        later = self.history.land(self.history.reconcile(self.commit))
        self.dry_run()
        self.assertEqual(self.require(later), DRY_TAG)
        self.runs[1]["head_sha"] = later
        self.assertIn("do not each name the same commit", self.refusal(later))

    def test_the_tag_object_is_named_only_after_its_signature_was_checked(self) -> None:
        for path, job in ((GPU_RUN, "gpu-macos-arm64"), (PROVENANCE_RUN, "provenance-verify"),
                          (dry.FINALIZER_PATH, "finalize-sdk-release")):
            with self.subTest(path=path):
                text = job_text(Path(path).name, job)
                self.assertEqual((ROOT / path).read_text().count("- name: Signed tag object ${{"), 1)
                before, _, after = text.partition("- name: Signed tag object ${{ ")
                self.assertIn("verify_release_tag.py", before.rsplit("\n      - name: ", 1)[1])
                self.assertIn(after.split(" }}")[0], (
                    "env.VELLUM_TAG_OBJECT_SHA", "steps.promotion-tag.outputs.object", "steps.source.outputs.tag-object"))

    def test_an_unreadable_finalizer_is_unknown_and_refuses(self) -> None:
        self.dry_run()
        for broken in ("workflows/", "runs/500/"):
            self.slept = 0

            def read(path: str, key: str, timeout: float, prefix: str = broken) -> list[dict]:
                if path.startswith(prefix):
                    raise subprocess.CalledProcessError(1, "gh")
                return self.read(path, key)

            with self.subTest(broken=broken), self.assertRaisesRegex(dry.DryRunError, "the result is unknown"), \
                    contextlib.redirect_stdout(io.StringIO()):
                dry.require_green(self.history.root, self.commit, "0.1.10", 41, 1, read, lambda: self.slept, self.sleep)

    def test_a_dry_run_of_another_commit_never_counts(self) -> None:
        self.sign("completed", "skipped")
        self.dry_run(commit="f" * 40)
        self.assertIn("no dry run of equivalent source exists", self.refusal())
        # Even when the API returns it for this commit.
        with mock.patch.object(self, "read", side_effect=lambda path, key, _: self.runs if key == "workflow_runs"
                               else GreenRehearsal.read(self, path, key)):
            self.assertIn("no dry run of equivalent source exists", self.refusal())

    def test_without_a_dry_run_the_tag_is_refused(self) -> None:
        for conclusion in ("skipped", "failure"):
            self.sign("completed", conclusion)
            self.assertIn(f"this run started no dry run ({dry.SIGN_JOB}: {conclusion})", self.refusal())
        self.assertEqual(self.slept, 0)

    def test_the_run_waits_for_its_own_dry_run_and_then_signs_the_same_commit(self) -> None:
        self.sign("queued", None)
        steps = iter((lambda: self.sign("completed", "success"),
                      lambda: self.dry_run(status="in_progress", sdk_intel_release=None),
                      lambda: (self.runs.clear(), self.dry_run())))

        def sleep(seconds: float) -> None:
            self.sleep(seconds)
            next(steps)()

        self.assertEqual(self.require(sleep=sleep), DRY_TAG)
        self.assertEqual(self.slept, 3 * dry.POLL_SECONDS)

    def test_a_failed_leg_refuses_before_the_rest_finish(self) -> None:
        self.dry_run(status="in_progress", sdk_intel_release=None, gpu_macos_arm64="failure")
        self.assertIn("gpu-macos-arm64 concluded failure", self.refusal())
        self.assertEqual(self.slept, 0)

    def test_a_dry_run_that_never_finishes_is_refused_at_the_deadline(self) -> None:
        self.dry_run(status="in_progress", sdk_intel_release=None)
        message = self.refusal()
        self.assertIn("no green dry run in 5 hours", message)
        self.assertIn("sdk-intel-release", message)

    def test_an_unreadable_answer_is_never_green(self) -> None:
        self.dry_run()
        for error in (subprocess.CalledProcessError(1, "gh"), subprocess.TimeoutExpired("gh", 120), KeyError("jobs"),
                      ValueError("not JSON")):
            self.slept = 0
            with self.subTest(error=error), mock.patch.object(self, "read", side_effect=error):
                self.assertIn("could not be read", self.refusal())

    def test_re_running_the_whole_run_replaces_a_failed_dry_run(self) -> None:
        # The first attempt's dry run predates this attempt's signing job, so it does not decide.
        self.dry_run(created="2026-12-24T00:10:00Z", sdk_intel_release="failure")

        def sleep(seconds: float) -> None:
            self.sleep(seconds)
            if len(self.runs) == 2:
                self.dry_run("dry-run/v0.1.10/41-2")

        self.assertEqual(self.require(sleep=sleep), "dry-run/v0.1.10/41-2")

    def test_a_green_dry_run_of_an_earlier_attempt_still_counts(self) -> None:
        # Re-running failed jobs keeps attempt 1's signing job and tag, relisted under attempt 2. Re-running all
        # jobs signs a new tag, but the same source has already passed.
        self.dry_run("dry-run/v0.1.10/41-1")
        for status, conclusion in (("completed", "success"), ("queued", None)):
            self.sign(status, conclusion)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(dry.require_green(self.history.root, self.commit, "0.1.10", 41, 2, self.read,
                                                   lambda: self.slept, self.sleep), DRY_TAG)
        self.assertEqual(self.slept, 0)

    def test_the_newest_dry_run_decides(self) -> None:
        self.dry_run("dry-run/v0.1.10/9-1")
        self.dry_run("dry-run/v0.1.10/41-1", sterile_consumer="failure")
        message = self.refusal()
        self.assertIn("dry-run/v0.1.10/41-1: sterile-consumer", message)
        self.assertIn("re-run all jobs of this Sign the release tag run", message)

    def test_only_a_dry_run_tag_of_the_same_version_counts(self) -> None:
        self.sign("completed", "skipped")
        for tag in ("main", "v0.1.10", "dry-run/v0.1.9/41-1", "dry-run/v0.1.10/x", "dry-run/v0.1.10/41-1/x"):
            self.runs = []
            self.dry_run(tag)
            with self.subTest(tag=tag):
                self.assertIn("no dry run of equivalent source exists", self.refusal())

    def test_only_observatory_evidence_may_differ_from_the_rehearsed_source(self) -> None:
        # A later evidence-only reconcile keeps the green dry run; any other change needs a new one.
        self.sign("completed", "skipped")
        self.dry_run()
        later = self.history.land(self.history.reconcile(self.commit))
        self.assertEqual(self.require(later), DRY_TAG)
        for path in ("src/app.txt", rr.RETIRED_TAGS, f"{rr.OBSERVATORY}/vellum-native-paths.json",
                     f"{rr.EVENTS_PREFIX}nested/x.yaml", f"{rr.EVENTS_PREFIX}x.json"):
            with self.subTest(path=path):
                self.history.main = self.commit
                self.history.branch(self.commit)
                self.history.write(path, "changed\n")
                changed = self.history.land(self.history.commit("change"))
                self.assertIn("no dry run of equivalent source exists",
                              self.refusal(self.history.land(self.history.reconcile(changed))))

    def enable_desktop_legs(self, *platforms: str) -> dict[str, tuple[str, ...]]:
        """Land a source whose own leg table enables `platforms`; returns the jobs that then decide its tag."""
        tables = "".join(f"{name} = { {leg: {**row, 'enabled': leg in platforms} for leg, row in legs.items()}!r}\n"
                         for name, legs in (("DESKTOP_RELEASE_LEGS", matrix.DESKTOP_RELEASE_LEGS),
                                            ("WEB_RELEASE_LEGS", matrix.WEB_RELEASE_LEGS)))
        self.history.branch(self.history.main)
        self.history.write(matrix.DESKTOP_WORKFLOW, "name: x\n")
        self.history.write(matrix.DESKTOP_TABLE_SOURCE, tables)
        self.commit = self.history.land(self.history.reconcile(self.history.land(self.history.commit("legs"))))
        return dry.required_jobs(self.history.root, self.commit)

    def test_a_disabled_desktop_leg_is_not_required(self) -> None:
        macos = {**dry.REQUIRED_JOBS, dry.FINALIZER_PATH: dry.FINALIZER_JOBS}
        self.assertEqual(dry.required_jobs(self.history.root, self.commit), macos)
        self.assertEqual(self.enable_desktop_legs(), macos)
        self.dry_run()
        self.assertEqual(self.require(), DRY_TAG)

    def test_enabling_a_desktop_leg_makes_it_required(self) -> None:
        required = self.enable_desktop_legs("linux-x64", "web-wasm32")
        legs = ("sdk-linux-x64-release", "sdk-web-wasm32-release")
        checks = ("validate-sdk-artifacts (linux-x64)", "validate-sdk-artifacts (web-wasm32)")
        self.assertEqual(required, {**dry.REQUIRED_JOBS, matrix.DESKTOP_WORKFLOW: legs,
                                    dry.FINALIZER_PATH: (*dry.FINALIZER_JOBS, *checks)})
        self.dry_run(required=required)
        self.assertEqual(self.require(), DRY_TAG)
        self.assertEqual(self.green(), DRY_TAG)
        for name in (*legs, *checks):
            for result in ("failure", "skipped", "absent"):
                with self.subTest(name=name, result=result):
                    self.runs, self.finalizers = [], []
                    self.dry_run(required=required, **{self.key(name): result})
                    if name in checks:
                        self.finalizers = []
                        self.finalizer(100, extra=checks, **{self.key(name): result})
                    self.assertIn(f"{name} concluded ", self.refusal())
                    self.assertIsNone(self.green())
        self.runs, self.finalizers = [], []
        self.dry_run(required={path: names for path, names in required.items() if path != matrix.DESKTOP_WORKFLOW})
        self.assertIn(f"has not finished {matrix.DESKTOP_WORKFLOW}", self.refusal())

    def test_phone_proof_is_required_only_when_the_source_produces_the_sdks(self) -> None:
        without_phones = self.enable_desktop_legs(*matrix.DESKTOP_RELEASE_LEGS)
        self.dry_run("dry-run/v0.2.16/41-1", required=without_phones)
        self.assertEqual(dry.already_green(self.history.root, self.commit, "0.2.16", self.read),
                         "dry-run/v0.2.16/41-1")
        self.commit = self.history.land(self.history.reconcile(self.workflow(self.RELEASE_GPU)))
        required = dry.required_jobs(self.history.root, self.commit)
        self.assertEqual(required[matrix.DESKTOP_WORKFLOW], without_phones[matrix.DESKTOP_WORKFLOW])
        producers = ("sdk-ios-device-release", "sdk-ios-simulator-release", "sdk-android-release")
        phone_checks = tuple(f"{dry.VALIDATE_JOB}{platform})" for platform in (*matrix.IOS_PLATFORMS, *matrix.ANDROID_PLATFORMS))
        self.assertEqual(required[GPU_RUN], (*without_phones[GPU_RUN], *producers))
        self.assertEqual(set(required[dry.FINALIZER_PATH]) - set(without_phones[dry.FINALIZER_PATH]), set(phone_checks))
        for missing in (None, *producers, *phone_checks):
            with self.subTest(missing=missing):
                self.runs, self.finalizers = [], []
                self.dry_run(required=required, **({self.key(missing): "absent"} if missing in producers else {}))
                if missing in phone_checks:
                    self.finalizers = []
                    self.finalizer(100, extra=required[dry.FINALIZER_PATH][len(dry.FINALIZER_JOBS):],
                                   **{self.key(missing): "absent"})
                self.assertEqual(self.green(), DRY_TAG if missing is None else None)

    def test_a_validation_of_another_producer_attempt_does_not_count(self) -> None:
        required = self.enable_desktop_legs("linux-x64", "web-wasm32")
        checks = ("validate-sdk-artifacts (linux-x64)", "validate-sdk-artifacts (web-wasm32)")
        for attempt, checked, passes in ((1, (102, 1), True), (2, (102, 2), True), (2, (102, 1), False),
                                         (1, (102, 2), False), (1, (7, 1), False)):
            with self.subTest(attempt=attempt, checked=checked):
                self.runs, self.finalizers = [], []
                self.dry_run(required=required)
                desktop = next(run for run in self.runs if run["path"] == matrix.DESKTOP_WORKFLOW)
                self.assertEqual(desktop["id"], 102)
                desktop["run_attempt"] = attempt
                self.finalizers = []
                number = self.finalizer(100, extra=checks, producer=checked)
                if passes:
                    self.assertEqual(self.require(), DRY_TAG)
                    continue
                message = self.refusal()
                for name in checks:
                    self.assertIn(f"{name} did not check the SDK of desktop producer run 102 attempt {attempt}", message)
                self.assertIn(f"https://example/runs/{number}. To start a new dry run, re-run all jobs of the "
                              "Sign the release tag run", message)
                self.assertIsNone(self.green())
        # The workflow writes that step's name from what the download reported.
        text = (ROOT / dry.FINALIZER_PATH).read_text()
        outputs = (f"${{{{ steps.source-sdk.outputs.{key} }}}}" for key in ("run-id", "run-attempt"))
        self.assertEqual(text.count(f"      - name: {dry.PRODUCER_STEP.format(*outputs)}\n"), 1)
        self.assertIn("        id: source-sdk\n", text)

    def test_a_rerun_of_one_leg_keeps_the_others_to_the_attempt_that_built_them(self) -> None:
        required = self.enable_desktop_legs("linux-x64", "windows-arm64")
        checks = ("validate-sdk-artifacts (linux-x64)", "validate-sdk-artifacts (windows-arm64)")
        # Attempt 2 ran only the Windows leg, so the Linux SDK is still the one of attempt 1.
        for linux, windows, refused in ((1, 2, ()), (2, 2, ("linux",)), (1, 1, ("windows",)), (2, 1, ("linux", "windows"))):
            with self.subTest(linux=linux, windows=windows):
                self.runs, self.finalizers = [], []
                self.dry_run(required=required)
                desktop = next(run for run in self.runs if run["path"] == matrix.DESKTOP_WORKFLOW)
                desktop["run_attempt"] = 2
                first = self.jobs[desktop["id"]]
                self.earlier = {(desktop["id"], 1): first}
                later = {"id": 2001, "created_at": "2026-12-24T03:00:00Z"}
                self.jobs[desktop["id"]] = [
                    {**row, **later} if "linux" in row["name"] else
                    {**row, "id": 2002, "created_at": "2026-12-24T03:00:00Z", "started_at": "2026-12-24T03:00:05Z",
                     "completed_at": "2026-12-24T03:30:00Z", "runner_id": 8} for row in first]
                self.finalizers = []
                number = self.finalizer(100, extra=checks)
                for row in self.jobs[number]:
                    if row["name"] in checks:
                        row["steps"][-1]["name"] = dry.PRODUCER_STEP.format(
                            desktop["id"], linux if "linux" in row["name"] else windows)
                if not refused:
                    self.assertEqual(self.require(), DRY_TAG)
                    continue
                message = self.refusal()
                for name, built in (("linux", 1), ("windows", 2)):
                    check = next(check for check in checks if name in check)
                    said = f"{check} did not check the SDK of desktop producer run {desktop['id']} attempt {built}"
                    (self.assertIn if name in refused else self.assertNotIn)(said, message)
                self.assertIsNone(self.green())

    def test_the_dry_run_holds_a_leg_to_the_image_its_own_source_names(self) -> None:
        old, new = "ubuntu-24.04", "ubuntu-22.04"
        for named, ran in ((old, old), (new, new), (new, old), (old, new)):
            with self.subTest(named=named, ran=ran):
                self.runs, self.finalizers = [], []
                rows = {**matrix.DESKTOP_RELEASE_LEGS, "linux-x64": {"enabled": True, "runner": named}}
                with mock.patch.dict(matrix.DESKTOP_RELEASE_LEGS, rows):
                    required = self.enable_desktop_legs("linux-x64")
                self.dry_run(required=required)
                desktop = next(run for run in self.runs if run["path"] == matrix.DESKTOP_WORKFLOW)
                self.jobs[desktop["id"]][0]["labels"] = [ran]
                if named == ran:
                    self.assertEqual(self.require(), DRY_TAG)
                    continue
                # Another image's job answers nothing, so the dry run is never green.
                self.assertIn("the result is unknown", self.refusal())

    def test_conflicting_producer_markers_do_not_count(self) -> None:
        required = self.enable_desktop_legs("linux-x64")
        checks = ("validate-sdk-artifacts (linux-x64)",)
        self.dry_run(required=required)
        self.finalizers = []
        number = self.finalizer(100, extra=checks)
        for row in self.jobs[number]:
            if row["name"] in checks:
                row["steps"].append({"name": dry.PRODUCER_STEP.format(7, 1), "conclusion": "success"})
        message = self.refusal()
        self.assertIn(f"{checks[0]} did not check the SDK of desktop producer run 102 attempt 1", message)

    def test_an_unreadable_desktop_table_refuses(self) -> None:
        self.enable_desktop_legs("linux-x64")
        self.history.branch(self.commit)
        self.history.write(matrix.DESKTOP_TABLE_SOURCE, "DESKTOP_RELEASE_LEGS = dict(a=1)\n")
        self.commit = self.history.commit("computed")
        self.assertIn("the tagged desktop release table is unreadable", self.refusal())
        self.assertIsNone(self.green())

    def test_the_required_jobs_are_every_job_the_tags_own_runs_need(self) -> None:
        def jobs(path: str) -> dict[str, str]:
            text = (ROOT / path).read_text()
            parts = re.split(r"(?m)^  ([a-z0-9-]+):\n", text[text.index("\njobs:\n") + 6:])
            return dict(zip(parts[1::2], parts[2::2]))

        gpu = jobs(GPU_RUN)
        tag_only = {name for name, body in gpu.items() if "startsWith(github.ref, 'refs/tags/dry-run/v')" in body}
        source = self.workflow(self.RELEASE_GPU)
        required = dry.required_jobs(self.history.root, source)
        self.assertEqual(set(required[GPU_RUN]), tag_only | {"gpu-macos-arm64", "sterile-consumer"})
        self.assertEqual(set(required[PROVENANCE_RUN]), set(jobs(PROVENANCE_RUN)))
        for path in (GPU_RUN, PROVENANCE_RUN):
            for name in required[path]:
                shown = re.search(r"(?m)^    name: (.*)$", jobs(path)[name])
                self.assertEqual(shown[1] if shown else name, name)
        finalizer = jobs(dry.FINALIZER_PATH)
        self.assertEqual({name.split(" (")[0] for name in dry.FINALIZER_JOBS},
                         set(finalizer) - {"release-platforms", "clean-dry-run"})
        self.assertIn(f"    name: {dry.VALIDATE_JOB}${{{{ matrix.platform }}}})\n", finalizer["validate-sdk-artifacts"])
        self.assertNotIn("\n    name:", finalizer[dry.SOURCE_JOB])
        step = dry.SOURCE_STEP.format("${{ github.event.workflow_run.id }}", "${{ github.event.workflow_run.run_attempt }}")
        self.assertIn(f"      - name: {step}\n", finalizer[dry.SOURCE_JOB])
        self.assertIn(f"\n  {dry.SIGN_JOB}:\n    name: {dry.SIGN_JOB}\n", (WORKFLOWS / "release-tag.yml").read_text())

    def test_the_validated_legs_are_the_ones_the_finalizer_selects(self) -> None:
        import yaml  # noqa: PLC0415
        steps = yaml.safe_load((ROOT / dry.FINALIZER_PATH).read_text())["jobs"]["release-platforms"]["steps"]
        body, = [step["run"] for step in steps if step.get("id") == "platforms"]
        root, source = self.history.root, self.workflow(self.RELEASE_GPU)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            subprocess.run(["bash", "-euo", "pipefail", "-c", body], cwd=root, check=True, timeout=30,
                           env={**os.environ, "SOURCE_COMMIT": source, "GITHUB_OUTPUT": str(output),
                                "GITHUB_WORKSPACE": str(ROOT)})
            outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
        required = dry.required_jobs(root, source)[dry.FINALIZER_PATH]
        self.assertEqual([f"{dry.VALIDATE_JOB}{row['platform']})" for row in json.loads(outputs["matrix"])["include"]],
                         [name for name in required if name.startswith(dry.VALIDATE_JOB)])
        # The step that chose these legs is also what allows a run without the Intel and universal jobs.
        self.assertEqual(outputs["legacy-only"], "false")

    def test_a_run_without_the_intel_or_universal_jobs_is_refused(self) -> None:
        self.dry_run(sdk_intel_release="skipped")
        self.assertIn("sdk-intel-release concluded skipped", self.refusal())
        intel, universal = f"{dry.VALIDATE_JOB}darwin-x64)", "validate-universal-sdk"
        for name, result in ((intel, "skipped"), (intel, "absent"), (universal, "skipped")):
            with self.subTest(name=name, result=result):
                self.finalized(**{self.key(name): result})
                self.assertIn(f"{name} concluded {'missing' if result == 'absent' else result}", self.refusal())

    def test_a_legacy_source_is_refused_before_any_run_is_read(self) -> None:
        # Each has a green dry run, so only the source check can refuse it.
        dropped = self.workflow(self.GPU.replace("\n  sdk-intel-release:\n", "\n  # sdk-intel-release:\n  other:\n"))
        history = self.history
        history.branch(history.main)
        history.git("rm", "-q", GPU_RUN)
        missing = history.land(history.commit("no workflow"))
        # One that has the job is still refused at or before the boundary.
        for commit, boundary, reason in (
                (self.legacy, self.legacy, f"is {self.legacy} or older"), (history.base, self.legacy, "or older"),
                (self.commit, self.commit, "or older"), (self.commit, history.main, "or older"),
                (dropped, self.legacy, "outside the pinned legacy history"),
                (missing, self.legacy, "cannot be shown"), (self.commit, "f" * 40, "cannot be shown"),
                ("f" * 40, self.legacy, "cannot be shown")):
            self.runs, self.finalizers = [], []
            self.dry_run(commit=commit)
            with self.subTest(commit=commit, boundary=boundary, reason=reason), \
                    mock.patch.object(dry, "LEGACY_BOUNDARY", boundary), \
                    mock.patch.object(self, "read", side_effect=AssertionError("a run was read")):
                self.assertIn(reason, self.refusal(commit))
                self.assertEqual(self.slept, 0)
        self.runs, self.finalizers = [], []
        self.dry_run()
        self.assertEqual(self.require(), DRY_TAG)

    def test_the_intel_job_is_found_as_the_finalizer_finds_it(self) -> None:
        job, end = "\n  sdk-intel-release:\n", self.GPU.rstrip("\n")
        shapes = {
            "comment on jobs": (self.GPU.replace("\njobs:\n", "\njobs:  # every job\n"), None),
            "quoted key": (self.GPU.replace(job, '\n  "sdk-intel-release":  # Intel\n'), None),
            "malformed": (end + "\n  broken: [\n", "unreadable"),
            "duplicate": (end + job + "    runs-on: macos-15-intel\n", "duplicate"),
            "only in a string": (end.replace(job, "\n  other:\n") + "\nnotes: |1" + job,
                                 "outside the pinned legacy history"),
        }
        for shape, (text, reason) in shapes.items():
            with self.subTest(shape=shape):
                self.assertNotEqual(text, self.GPU)
                commit = self.workflow(text)
                if reason:
                    with self.assertRaisesRegex(dry.DryRunError, f"{commit} cannot be shown .*{reason}"):
                        dry.refuse_legacy_source(self.history.root, commit)
                else:
                    dry.refuse_legacy_source(self.history.root, commit)
        # An answer without the Intel SDK refuses, whatever led to it.
        both = json.dumps({"include": [{"platform": "darwin-arm64"}, {"platform": "darwin-x64"}]})
        for answer, accepted in (({"legacy-only": "false", "matrix": both}, True),
                                 ({"legacy-only": "true", "matrix": both}, False),
                                 ({"legacy-only": "false", "matrix": '{"include":[{"platform":"darwin-arm64"}]}'}, False),
                                 ({"matrix": both}, False), ({}, False)):
            with self.subTest(answer=answer), mock.patch.object(dry, "finalizer_selection", return_value=answer), \
                    contextlib.nullcontext() if accepted else self.assertRaises(dry.DryRunError):
                dry.refuse_legacy_source(self.history.root, self.commit)

    def test_nothing_is_accepted_after_the_deadline(self) -> None:
        self.dry_run(status="in_progress", sdk_intel_release=None)

        def late(seconds: float) -> None:
            # The sleep overran, and the dry run turned green meanwhile.
            self.slept += dry.WAIT_SECONDS
            self.runs, self.finalizers = [], []
            self.dry_run()

        with self.assertRaisesRegex(dry.DryRunError, "no green dry run in 5 hours"):
            self.require(sleep=late)
        # Reads that are each in time can still end after it, the last one included.
        for spent, accepted in ((1, True), (dry.WAIT_SECONDS / 4, False)):
            self.slept, reads = 0, []

            def slow(path: str, key: str, timeout: float) -> list[dict]:
                reads.append(timeout)
                self.slept += spent
                return GreenRehearsal.read(self, path, key, timeout)

            with mock.patch.object(self, "read", slow):
                if accepted:
                    self.assertEqual(self.require(), DRY_TAG)
                    count = len(reads)
                else:
                    self.refusal()
        self.slept, spent = 0, dry.WAIT_SECONDS / count
        with mock.patch.object(self, "read", slow):
            self.assertIn("no green dry run", self.refusal())
        self.assertEqual(self.slept, dry.WAIT_SECONDS)

    def test_reads_and_sleeps_end_by_the_deadline(self) -> None:
        self.dry_run(status="in_progress", sdk_intel_release=None)
        sleeps, reads = [], []

        def read(path: str, key: str, timeout: float) -> list[dict]:
            reads.append((self.slept, timeout))
            return GreenRehearsal.read(self, path, key, timeout)

        with mock.patch.object(dry, "WAIT_SECONDS", 650), mock.patch.object(self, "read", read), \
                self.assertRaises(dry.DryRunError):
            self.require(sleep=lambda seconds: (sleeps.append(seconds), self.sleep(seconds)))
        self.assertEqual(sleeps, [300, 300, 50])
        self.assertEqual({at: timeout for at, timeout in reads}, {0: 120, 300: 120, 600: 50})
        # The platform selection before the first read is bounded too.
        self.slept, given = 0, []

        def select(root: Path, commit: str, timeout: float) -> dict[str, str]:
            given.append(timeout)
            self.slept += 60
            raise subprocess.TimeoutExpired("bash", timeout)

        with mock.patch.object(dry, "WAIT_SECONDS", 50), mock.patch.object(dry, "finalizer_selection", select):
            self.assertIn("cannot be shown", self.refusal())
        self.assertEqual(given, [50])

    def test_a_legacy_dry_run_source_is_refused_too(self) -> None:
        # The commit is current, and an equivalent one a dry run could have tagged is not.
        later = self.history.land(self.history.reconcile(self.commit))
        self.dry_run()
        self.assertEqual(self.require(later), DRY_TAG)
        with mock.patch.object(dry, "LEGACY_BOUNDARY", self.commit), \
                mock.patch.object(self, "read", side_effect=AssertionError("a run was read")):
            self.assertIn(f"{self.commit} is {self.commit} or older", self.refusal(later))

    def test_the_selector_cannot_pass_a_legacy_commit(self) -> None:
        import pretag_checks as pc  # noqa: PLC0415
        with mock.patch.object(dry, "newest_dry_run", side_effect=AssertionError("a run was read")), \
                self.assertRaisesRegex(pc.PretagError, "A new release must ship the Intel and universal SDKs"):
            pc.require_dry_run(self.history.root, "v0.1.10", self.legacy)
        # The checks that end there are a plain step of the job the signing job needs.
        select = job_text("release-tag.yml", "select-release-commit")
        self.assertIn('python3 -I scripts/pretag_checks.py --tag "$TAG" --commit "$GITHUB_SHA"', select)
        self.assertNotIn("continue-on-error", select)
        self.assertNotIn("|| true", select)
        self.assertIn("    needs: [select-release-commit, release-policy-check]\n",
                      job_text("release-tag.yml", "sign-release-tag"))
        # Finalizing a tag that already exists never asks for a dry run.
        for path in WORKFLOWS.glob("*.yml"):
            if path.name != "release-tag.yml":
                self.assertNotRegex(path.read_text(), r"python3 .*(pretag_checks|release_request)\.py", path.name)
        # One boundary, spelled in both files.
        self.assertIn("legacy_boundary=" + self.BOUNDARY + "\n", (ROOT / dry.FINALIZER_PATH).read_text())

    def test_a_release_candidate_always_starts_its_own_dry_run(self) -> None:
        root = self.history.root
        self.history.git("remote", "add", "origin", str(root))
        self.assertEqual(dry.waiting_release(root, self.commit), "v0.1.10")
        before = self.history.git("rev-parse", f"{self.commit}^1")
        busy = [{"workflow_runs": [{"name": dry.FINALIZER, "head_branch": "main", "status": "queued", "id": 1}]}]
        self.assertFalse(dry.gate(root, "push", before, self.commit, busy)[0])
        run, reason = dry.gate(root, "push", before, self.commit, busy, "v0.1.10")
        self.assertTrue(run)
        self.assertIn("v0.1.10 is waiting for a green dry run", reason)
        self.history.git("tag", "v0.1.10", self.commit)
        self.assertIsNone(dry.waiting_release(root, self.commit))

    def green(self, commit: str | None = None) -> str | None:
        with contextlib.redirect_stderr(io.StringIO()):
            return dry.already_green(self.history.root, commit or self.commit, "0.1.10", self.read)

    def test_a_green_dry_run_of_the_same_source_is_not_repeated(self) -> None:
        self.assertIsNone(self.green())
        self.dry_run()
        later = self.history.land(self.history.reconcile(self.commit))
        for commit in (self.commit, later):
            self.assertEqual(self.green(commit), DRY_TAG)
        run, reason = dry.gate(self.history.root, "push", self.commit, later, [], "v0.1.10", DRY_TAG)
        self.assertFalse(run)
        self.assertIn(f"{DRY_TAG} already passed", reason)

    def test_a_dry_run_starts_unless_the_newest_one_is_known_to_be_green(self) -> None:
        self.dry_run("dry-run/v0.1.10/9-1")
        self.dry_run("dry-run/v0.1.10/41-1", sdk_intel_release="failure")
        self.assertIsNone(self.green())
        self.finalized(finalize_sdk_release="failure")
        self.assertIsNone(self.green())
        self.finalized("in_progress", finalize_sdk_release=None)
        self.assertIsNone(self.green())
        self.finalized()
        self.assertEqual(self.green(), DRY_TAG)
        changed = self.history.land(self.history.reconcile(self.history.change("other source\n")))
        self.assertIsNone(self.green(changed))
        for error in (subprocess.CalledProcessError(4, "gh"), subprocess.TimeoutExpired("gh", 120),
                      FileNotFoundError("gh"), KeyError("jobs"), ValueError("not JSON")):
            with self.subTest(error=error), mock.patch.object(self, "read", side_effect=error):
                self.assertIsNone(self.green())
        self.assertTrue(dry.gate(self.history.root, "push", self.commit, self.commit, [], "v0.1.10", None)[0])

    def test_a_dry_run_is_repeated_unless_every_selected_leg_passed(self) -> None:
        leg = f"{dry.VALIDATE_JOB}linux-x64)"
        rows = [{"platform": name} for name in ("darwin-arm64", "darwin-x64", "linux-x64")]
        answer = {"legacy-only": "false", "matrix": json.dumps({"include": rows})}
        with mock.patch.object(dry, "finalizer_selection", return_value=answer):
            self.finalized()
            self.assertIsNone(self.green())
            self.finalized(extra=(leg,))
            self.assertEqual(self.green(), DRY_TAG)
        with mock.patch.object(dry, "finalizer_selection", return_value={**answer, "legacy-only": "true"}):
            self.assertIsNone(self.green())

    def test_the_selector_job_can_read_runs_and_does_not_block_its_dry_run(self) -> None:
        select = job_text("release-tag.yml", "select-release-commit")
        self.assertIn("      actions: read\n", select)
        self.assertIn("--pretag-replay", select)
        self.assertNotIn("timeout-minutes", select)
        gate = (WORKFLOWS / "release-tag.yml").read_text().split("\n  dry-run-gate:\n", 1)[1].split("steps:", 1)[0]
        self.assertNotIn("needs:", gate)


class Target(unittest.TestCase):
    def test_the_newest_reconciled_commit_is_tagged(self) -> None:
        import test_release_request as trr  # noqa: PLC0415
        history = trr.History(self)
        reconciled = history.land(history.reconcile(history.change()))
        later = history.change("three\n")
        self.assertEqual(dry.reconciled_target(history.root, later), reconciled)
        again = history.land(history.reconcile(later))
        self.assertEqual(dry.reconciled_target(history.root, again), again)


class ObservatoryHealth(unittest.TestCase):
    """The dry run signs only a commit whose ledger its tag's provenance run would pass."""

    def setUp(self) -> None:
        sys.path.append(str(ROOT / "tools/provenance"))
        import test_observatory as tob  # noqa: PLC0415
        self.tob = tob
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        top = Path(temporary.name)
        self.pulp, self.vellum, self.root = top / "pulp", top / "vellum", top / "state"
        pulp_base, self.pulp_head = tob.init_repo(self.pulp, "core/render/render.cpp")
        self.vellum_base, _ = tob.init_repo(self.vellum, "graphics/render.cpp")
        tob.make_state(self.root, pulp_base, self.vellum_base)
        tob.run(self.root, "git", "init", "-q", "-b", "main")
        tob.run(self.root, "git", "config", "user.email", "observatory@example.invalid")
        tob.run(self.root, "git", "config", "user.name", "Observatory Test")
        self.discovered = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=1)

    def ledger(self, mapped: int, *, committed_after: timedelta, resolve: str | None = None) -> str:
        """A reconciled ledger with `mapped` observations, committed `committed_after` discovery.

        Each observation stays pending, or with `resolve` is classified with that
        disposition a minute after its discovery.
        """
        for index in range(mapped - 1):
            self.tob.write(self.pulp / "core/render/render.cpp", f"int value = {index + 100};\n")
            self.pulp_head = self.tob.commit_all(self.pulp, f"pulp change {index}")
        self.tob.observatory.reconcile(
            root=self.root, pulp_repo=self.pulp, vellum_repo=self.vellum,
            pulp_target=self.pulp_head, vellum_target=self.vellum_base,
            now_text=self.discovered.strftime("%Y-%m-%dT%H:%M:%SZ"), write=True)
        if resolve is not None:
            events = self.root / "provenance/pulp-observatory/events"
            for path in sorted(events.glob("*.yaml")):
                observation = json.loads(path.read_text())
                self.tob.write_json(events / f"resolution-{observation['event_id']}.yaml", {
                    "schema_version": 1, "event_id": f"resolution-{observation['event_id']}",
                    "kind": "resolution",
                    "created_at": (self.discovered + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "resolves": observation["event_id"], "disposition": resolve,
                    "rationale": "Classified.", "owner": "@danielraffel",
                    "linked_commits": [observation["source_commit"]], "linked_pull_requests": [],
                    "contract_tests": observation["contract_tests"],
                    "shared_contract_release_blocker": False, "effort_minutes": 5,
                })
        stamp = (self.discovered + committed_after).strftime("%Y-%m-%dT%H:%M:%SZ")
        subprocess.run(["git", "-C", str(self.root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-q", "-m", "reconciled ledger"], check=True,
                       env={**os.environ, "GIT_COMMITTER_DATE": stamp, "GIT_AUTHOR_DATE": stamp})
        return self.tob.run(self.root, "git", "rev-parse", "HEAD")

    def test_a_healthy_ledger_passes(self) -> None:
        self.assertEqual(dry.observatory_problems(self.root, self.ledger(1, committed_after=timedelta(hours=1))), [])

    def test_a_ledger_over_the_pending_budget_is_refused(self) -> None:
        problems = dry.observatory_problems(self.root, self.ledger(21, committed_after=timedelta(hours=1)))
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("pending-event-count-exceeded", problems[0])

    def test_a_ledger_overdue_at_its_commit_time_is_refused(self) -> None:
        problems = dry.observatory_problems(self.root, self.ledger(1, committed_after=timedelta(days=30)))
        self.assertEqual(sorted(problem.split()[0] for problem in problems),
                         ["overdue-event-count-exceeded", "pending-event-age-exceeded"])

    def test_a_burst_of_repeated_generic_fixes_is_refused(self) -> None:
        problems = dry.observatory_problems(
            self.root, self.ledger(3, committed_after=timedelta(hours=1), resolve="port-required"))
        self.assertEqual([problem.split()[0] for problem in problems],
                         ["repeated-generic-fix-threshold-exceeded"])

    def test_repeated_generic_fixes_older_than_the_window_pass(self) -> None:
        self.assertEqual(dry.observatory_problems(
            self.root, self.ledger(3, committed_after=timedelta(days=15), resolve="port-required")), [])

    def test_a_tree_without_a_ledger_is_refused(self) -> None:
        bare = self.root.parent / "bare"
        self.tob.init_repo(bare, "README.md")
        problems = dry.observatory_problems(bare, self.tob.run(bare, "git", "rev-parse", "HEAD"))
        self.assertEqual(len(problems), 1)
        self.assertIn("cannot be judged", problems[0])

    def test_plan_refuses_an_unhealthy_commit_before_naming_a_tag(self) -> None:
        head = dry.rr.git(ROOT, "rev-parse", "HEAD")
        args = ["plan", "--head", head, "--run-id", "41", "--attempt", "1"]
        with mock.patch.object(dry, "reconciled_target", return_value=head):
            for problems, code in ((["pending-event-count-exceeded"], 1), ([], 0)):
                with self.subTest(problems=problems), \
                        mock.patch.object(dry, "observatory_problems", return_value=problems) as judged, \
                        contextlib.redirect_stdout(io.StringIO()) as out, \
                        contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(dry.main(args), code)
                    judged.assert_called_once_with(dry.ROOT, head)
                    if code:
                        self.assertEqual(out.getvalue(), "")
                        self.assertIn("unhealthy", err.getvalue())
                    else:
                        self.assertIn(f"commit={head}", out.getvalue())


class Wiring(unittest.TestCase):
    def test_production_and_rehearsal_share_the_release_matrix(self) -> None:
        script = step_script("sdk-release.yml", "Select release platforms")
        source = dry.rr.git(ROOT, "rev-parse", "HEAD")
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output"
            subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=ROOT,
                           env={**os.environ, "GITHUB_OUTPUT": str(output), "GITHUB_WORKSPACE": str(ROOT),
                                "SOURCE_COMMIT": source}, check=True)
            outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
            enabled = [platform for platform, _ in matrix.desktop_legs(source)]  # As HEAD's own table says.
            self.assertEqual(json.loads(outputs["matrix"]),
                             json.loads(release_matrix("darwin-arm64", "darwin-x64", *matrix.ANDROID_PLATFORMS, *matrix.IOS_PLATFORMS, *enabled)))
            self.assertEqual(outputs["legacy-only"], "false")
        validation = job_text("sdk-release.yml", "validate-sdk-artifacts")
        self.assertIn("matrix: ${{ fromJSON(needs.release-platforms.outputs.matrix) }}", validation)
        self.assertIn("RELEASE_PLATFORM: ${{ matrix.platform }}", validation)
        self.assertIn("RELEASE_MATRIX: ${{ needs.release-platforms.outputs.matrix }}", validation)
        rehearsal = (WORKFLOWS / "release-publish-rehearsal.yml").read_text()
        selector = rehearsal.split("- name: Load the finalizer's release matrix", 1)[1].split("- name:", 1)[0]
        self.assertIn("SOURCE_COMMIT: ${{ github.sha }}", selector)
        self.assertIn('--job release-platforms --step "Select release platforms"', selector)
        self.assertEqual(rehearsal.count("RELEASE_MATRIX: ${{ steps.platforms.outputs.matrix }}"), 3)

    def test_the_dry_run_tag_is_signed_only_by_hand_on_main_and_never_frozen(self) -> None:
        text = (WORKFLOWS / "release-tag.yml").read_text()
        self.assertIn("  workflow_dispatch:\n", text)
        select = job_text("release-tag.yml", "select-release-commit")
        self.assertIn("if: github.event_name == 'push'", select)
        job = job_text("release-tag.yml", "sign-dry-run-tag")
        self.assertIn("needs: [dry-run-gate, dry-run-policy-check]\n", job)
        self.assertIn("\n    if: needs.dry-run-gate.outputs.run == 'true'\n", job)
        self.assertIn("environment: release", job)
        self.assertIn('test "$GITHUB_REF" = refs/heads/main', job)
        self.assertNotIn("rulesets", job)
        self.assertNotIn("freeze", job)
        push = step_script("release-tag.yml", "Push the dry-run tag")
        self.assertIn('case "$TAG" in dry-run/v*) ;; *)', push)
        self.assertIn('"refs/tags/$TAG:refs/tags/$TAG"', push)
        self.assertNotIn("python", push)
        sign = step_script("release-tag.yml", "Sign the dry-run tag")
        self.assertIn('case "$TAG" in dry-run/v*) ;; *) exit 1 ;; esac', sign)

    def test_the_tag_pipeline_accepts_the_dry_run_namespace(self) -> None:
        for workflow in ("gpu-macos.yml", "provenance.yml"):
            with self.subTest(workflow=workflow):
                text = (WORKFLOWS / workflow).read_text()
                self.assertIn("tags: ['v[0-9]*', 'authority/**', 'dry-run/**']", text)
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text()
        # Release (v*) and dry-run tags: every tag gpu-macos runs on but authority/ ones,
        # written without `||` so the merge-queue reuse rule can read it.
        self.assertEqual(gpu.count("startsWith(github.ref, 'refs/tags/') && "
                                   "!startsWith(github.ref, 'refs/tags/authority/')"), 2)
        provenance = (WORKFLOWS / "provenance.yml").read_text()
        self.assertIn('release_readiness+=(--release-tag "${BASH_REMATCH[1]}" --dry-run-tag "$GITHUB_REF_NAME")',
                      provenance)


class IOSSdkReleaseContract(unittest.TestCase):
    def test_publication_companion_gate_windows_exact_stdout(self) -> None:
        for version, package_args, expected in (
            ("0.2.17", [], b"false"),
            ("0.2.18", [], b"true"),
            ("0.2.17", ["--package", "vellum-rmlui-sdk"], b"false"),
            ("0.2.18", ["--package", "vellum-rmlui-sdk"], b"false"),
        ):
            with self.subTest(version=version, package=package_args):
                done = subprocess.run(
                    [sys.executable, "-I", "scripts/sdk_release_matrix.py", "publication-companions",
                     "--platform", "windows-x64", *package_args],
                    cwd=ROOT, env={**os.environ, "RELEASE_VERSION": version},
                    capture_output=True, check=True)
                self.assertEqual(done.stdout, expected)

    def test_publication_companion_gate_matches_each_platform_contract(self) -> None:
        platforms = ("darwin-x64", "darwin-universal", *matrix.IOS_PLATFORMS,
                     *matrix.PRODUCER_LEGS, "darwin-arm64")
        for version, platform in ((v, p) for v in ("0.2.13", "0.2.14") for p in platforms):
            with self.subTest(version=version, platform=platform):
                done = subprocess.run(
                    [sys.executable, "-I", "scripts/sdk_release_matrix.py", "publication-companions",
                     "--platform", platform], cwd=ROOT, env={**os.environ, "RELEASE_VERSION": version},
                    capture_output=True, text=True, check=True)
                expected = "true" if matrix.publication_contract(version, platform)["companions"] else "false"
                self.assertEqual(done.stdout.strip(), expected)

    def test_release_validation_and_finalization_skip_sdk_only_legs(self) -> None:
        validation = job_text("sdk-release.yml", "validate-sdk-artifacts")
        finalizer = job_text("sdk-release.yml", "finalize-sdk-release")
        gpu_hold = step_script("sdk-release.yml", "Hold the gpu-runtime archive to the release source")
        rmlui_hold = step_script("sdk-release.yml", "Hold the RmlUi SDK archive to the release source")
        self.assertIn("publication-companions --platform \"$RELEASE_PLATFORM\"", validation)
        self.assertIn("publication-companions --platform \"$RELEASE_PLATFORM\"", gpu_hold)
        self.assertIn("publication-companions --package vellum-rmlui-sdk --platform \"$RELEASE_PLATFORM\"", rmlui_hold)
        self.assertIn("publication-companions --platform \"$platform\"", finalizer)
        self.assertNotIn("if: matrix.platform != 'darwin-x64'", gpu_hold)
        self.assertNotIn("if: matrix.platform != 'darwin-x64'", rmlui_hold)
        self.assertNotIn("[ \"$platform\" = darwin-x64 ]", finalizer)
        guard = 'if [ "$publish_companion" != true ]; then'
        for text in (gpu_hold, rmlui_hold):
            start = text.index(guard)
            self.assertLess(text.index("exit 0", start), text.index("fi", start))
        start = finalizer.index(guard)
        self.assertLess(finalizer.index("continue", start), finalizer.index("fi", start))

    def test_sdk_source_receipt_is_checked_for_desktop_and_mobile(self) -> None:
        import fetch_view_audio_archive as fetch

        descriptor = {
            "source_sha": "a" * 40,
            "archive": {"name": "view-audio.tar.gz", "sha256": "b" * 64},
            "manifest": {"name": "manifest.json"},
            "workflow_run_id": 7,
            "export_receipt": "export.json",
        }
        descriptor_digest = "c" * 64
        for platform in ("darwin-universal", "darwin-arm64", *matrix.DESKTOP_RELEASE_LEGS,
                         "darwin-x64", *matrix.IOS_PLATFORMS, *matrix.ANDROID_PLATFORMS):
            required = platform != "darwin-x64"
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                trusted = root / "trusted"
                trusted.mkdir()
                for name, _, _ in matrix.RECEIPTS:
                    (trusted / name).write_text(json.dumps({"mirror": {}}))
                runner_temp = PureWindowsPath(r"D:\a\_temp") if platform.startswith("windows-") else root
                receipt = fetch.fetch_receipt(descriptor, descriptor_digest, runner_temp / "pulp-view-audio")
                (trusted / "pulp-view-audio-archive.json").write_text(json.dumps(receipt))
                rendering = trusted / "trusted-installed-rendering.json"
                rendering.write_text(json.dumps(matrix.LINUX_RENDERING))
                index = root / fetch.INDEX_PATH
                index.parent.mkdir(parents=True)
                index.write_text((ROOT / fetch.INDEX_PATH).read_text())
                source = root / "source-fetch.json"

                def verify() -> None:
                    matrix.verify_sdk_receipts(
                        trusted, "0.2.11", platform, "a" * 40, "d" * 64, mock.sentinel.archive,
                        root, source_fetch_receipt=source)

                with mock.patch.object(matrix, "assess_sdk"), \
                        mock.patch.object(fetch, "check_descriptor", return_value=(descriptor, descriptor_digest)) as pinned, \
                        mock.patch.object(matrix, "check_mirror_install") as mirror:
                    source.write_text(json.dumps(receipt))
                    verify()
                    desktop = platform in matrix.DESKTOP_RELEASE_LEGS
                    self.assertEqual(pinned.call_args.args[2], platform if desktop else "darwin-arm64")
                    self.assertEqual(mirror.call_args.args[2], root / (
                        fetch.newest_receipt_path(json.loads(index.read_text())) if desktop else "export.json"))
                    if platform.startswith("linux-"):
                        rendering.write_text(json.dumps({**matrix.LINUX_RENDERING, "requested_vulkan_driver": "other"}))
                        with self.assertRaisesRegex(ValueError, "software Vulkan driver"):
                            verify()
                        rendering.unlink()
                        with self.assertRaises(FileNotFoundError):
                            verify()
                        rendering.write_text(json.dumps(matrix.LINUX_RENDERING))
                    source.write_text(json.dumps({**receipt, "archive_sha256": "e" * 64}))
                    if required:
                        with self.assertRaisesRegex(ValueError, "differs from the release source descriptor"):
                            verify()
                    else:
                        verify()
                    source.unlink()
                    if required:
                        with self.assertRaises(FileNotFoundError):
                            verify()
                    else:
                        verify()

    def test_ios_renderer_downloads_use_target_specific_lock_entries(self) -> None:
        workflow = (WORKFLOWS / "gpu-macos.yml").read_text()
        reader = step_script("gpu-macos.yml", "Download and verify the locked Skia and Dawn archive")
        self.assertIn("platform_name = os.environ.get(\"VELLUM_RENDERER_PLATFORM\", \"macos-arm64\")", reader)
        self.assertIn("platform = lock[\"platforms\"][platform_name]", reader)
        self.assertIn("VELLUM_RENDERER_PLATFORM=ios-device-arm64 bash", workflow)
        self.assertIn("VELLUM_RENDERER_PLATFORM=ios-simulator-arm64 bash", workflow)
        for platform in matrix.IOS_PLATFORMS:
            self.assertRegex(
                workflow,
                rf'VELLUM_RENDERER_PLATFORM={re.escape(platform)} bash[^\n]*\n',
            )
        self.assertNotIn(
            'VELLUM_RENDERER_PLATFORM=macos-arm64 bash',
            workflow,
            "iOS release legs must not bind the macOS renderer archive",
        )

    def test_ios_renderer_lock_contains_both_release_platforms(self) -> None:
        lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text())
        for platform in matrix.IOS_PLATFORMS:
            with self.subTest(platform=platform):
                self.assertIn(platform, lock["platforms"])

    def test_ios_validate_command_accepts_each_matrix_leg(self) -> None:
        previous = sys.argv
        try:
            for platform in matrix.IOS_PLATFORMS:
                with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temp:
                    os.environ.update({
                        "RELEASE_MATRIX": release_matrix("darwin-arm64", *matrix.IOS_PLATFORMS),
                        "RUNNER_TEMP": temp,
                        "RELEASE_VERSION": "0.2.11",
                        "SOURCE_COMMIT": "a" * 40,
                    })
                    sys.argv = ["sdk_release_matrix.py", "verify-sdk", "--platform", platform]
                    with mock.patch.object(matrix, "verify_sdk") as verify:
                        self.assertEqual(matrix.main(), 0)
                        verify.assert_called_once_with(Path(temp), "0.2.11", platform, "a" * 40)
        finally:
            sys.argv = previous

    def test_universal_cli_guards_remain_bound_to_their_commands(self) -> None:
        previous = sys.argv
        environment = {
            "RELEASE_MATRIX": release_matrix("darwin-arm64", "darwin-x64"),
            "RUNNER_TEMP": tempfile.gettempdir(),
            "RELEASE_VERSION": "0.2.11",
            "SOURCE_COMMIT": "a" * 40,
            "SOURCE_RUN_ID": "7",
            "GITHUB_REPOSITORY": REPOSITORY,
        }
        try:
            with mock.patch.dict(os.environ, environment, clear=False), \
                    mock.patch.object(matrix, "verify_sdk") as verify_sdk:
                sys.argv = ["sdk_release_matrix.py", "verify-sdk", "--platform", "darwin-universal"]
                self.assertEqual(matrix.main(), 0)
                verify_sdk.assert_called_once_with(
                    Path(environment["RUNNER_TEMP"]), "0.2.11", "darwin-universal", "a" * 40)

            with mock.patch.dict(os.environ, environment, clear=False), \
                    mock.patch.object(matrix, "download_source") as download_source:
                sys.argv = ["sdk_release_matrix.py", "download-source", "--platform", "darwin-universal"]
                self.assertEqual(matrix.main(), 1)
                download_source.assert_not_called()
        finally:
            sys.argv = previous

    def test_profiles_and_release_assets_cover_both_ios_families(self) -> None:
        import sdk_target_profile
        for platform in matrix.IOS_PLATFORMS:
            with self.subTest(platform=platform):
                self.assertIn(platform, sdk_target_profile.PROFILES)
                self.assertEqual(matrix.archives("0.2.11", platform), (
                    f"vellum-sdk-0.2.11-{platform}.tar.gz",
                ))
        self.assertTrue(matrix.application_profile("darwin-universal"))

    def test_sdk_only_publication_has_only_sdk_assets_and_receipts(self) -> None:
        # The gpu-runtime and RmlUi companions are built for darwin-arm64 only.
        for platform in (*matrix.IOS_PLATFORMS, *matrix.DESKTOP_RELEASE_LEGS):
            with self.subTest(platform=platform):
                self.assertEqual(matrix.publication_contract("0.2.11", platform),
                                 {"companions": False, "web_payload": False})
                rows = matrix.asset_rows(Path("unused"), "0.2.11", [platform])
                self.assertEqual(set(rows), {
                    "install.sh", "install_core.py", "SHA256SUMS", "release-trust.json",
                    "immutable-release-preflight.json", "release-tag-protection.json",
                    f"vellum-sdk-0.2.11-{platform}.tar.gz",
                    f"sdk-verification-{platform}.json", f"sdk-installed-validation-{platform}.json",
                })

    def test_ios_workflow_checksums_pass_sdk_verification(self) -> None:
        for family in ("device", "simulator"):
            with self.subTest(family=family), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                platform = f"ios-{family}-arm64"
                gpu = root / "gpu" / platform
                gpu.mkdir(parents=True)
                (root / f"sdk-ios-{family}").symlink_to(gpu, target_is_directory=True)
                trusted = root / "trusted"
                trusted.mkdir()
                for name in matrix.INSTALLERS:
                    shutil.copyfile(ROOT / "scripts" / name, trusted / name)
                    shutil.copyfile(trusted / name, gpu / name)
                archive = gpu / f"vellum-sdk-0.2.11-{platform}.tar.gz"
                with tarfile.open(archive, "w:gz"):
                    pass
                for name in ("SHA256SUMS", "provider.dSYM.zip", "sdk-builder-paths.json"):
                    (gpu / name).write_text("unrelated output\n")
                script = step_script("gpu-macos.yml", f"Build the {family} SDK release artifact")
                checksum = next(line for line in script.splitlines()
                                if "sort > SHA256SUMS" in line)
                subprocess.run(["bash", "-euo", "pipefail", "-c", checksum], check=True,
                               env={**os.environ, "RUNNER_TEMP": str(root)})
                expected = "".join(sorted(matrix.checksum_line(gpu / name) for name in
                                          (*matrix.INSTALLERS, archive.name)))
                self.assertEqual((gpu / "SHA256SUMS").read_text(), expected)
                # Receipt contents are checked separately; exercise the producer asset boundary here.
                with mock.patch.object(matrix, "verify_sdk_receipts") as receipts:
                    matrix.verify_sdk(root, "0.2.11", platform, "a" * 40)
                    receipts.assert_called_once()
                    (gpu / "SHA256SUMS").write_text(expected + matrix.checksum_line(gpu / "provider.dSYM.zip"))
                    with self.assertRaisesRegex(ValueError, "source checksums differ"):
                        matrix.verify_sdk(root, "0.2.11", platform, "a" * 40)

    def test_release_matrix_refuses_a_single_ios_leg(self) -> None:
        complete = release_matrix("darwin-arm64", *matrix.IOS_PLATFORMS)
        self.assertEqual([platform for platform, _ in matrix.legs(complete)][-2:], list(matrix.IOS_PLATFORMS))
        missing = release_matrix("darwin-arm64", "ios-device-arm64")
        with self.assertRaisesRegex(ValueError, "both iOS SDK legs"):
            matrix.legs(missing)

    def test_the_selector_reads_the_ios_legs_the_release_builds(self) -> None:
        workflow = (WORKFLOWS / "gpu-macos.yml").read_text()
        self.assertIn("sdk-ios-device-release:", workflow)
        self.assertIn("sdk-ios-simulator-release:", workflow)
        self.assertIn("vellum-gpu-ios-device-arm64-evidence", workflow)
        self.assertIn("vellum-gpu-ios-simulator-arm64-evidence", workflow)
        selector = step_script("sdk-release.yml", "Select release platforms")
        self.assertIn("sdk-ios-device-release", selector)
        self.assertIn("sdk-ios-simulator-release", selector)
        self.assertIn("ios-device-arm64", selector)
        self.assertIn("ios-simulator-arm64", selector)

    def test_android_publication_uses_only_the_sdk_and_symbols(self) -> None:
        for platform in matrix.ANDROID_PLATFORMS:
            with self.subTest(platform=platform):
                sdk = f"vellum-sdk-0.2.11-{platform}"
                self.assertEqual(matrix.archives("0.2.11", platform), (f"{sdk}.tar.gz",))
                self.assertEqual(matrix.sdk_assets("0.2.11", platform), (f"{sdk}.tar.gz", f"{sdk}-symbols.zip"))
                self.assertFalse(matrix.publication_contract("0.2.14", platform)["web_payload"])

    def test_mobile_view_audio_fetch_creates_output_directories_before_redirect(self) -> None:
        legs = {"sdk-ios-device-release": ("sdk-ios-device",),
                "sdk-ios-simulator-release": ("sdk-ios-simulator",),
                "sdk-android-release": matrix.ANDROID_PLATFORMS}
        for job, directories in legs.items():
            with self.subTest(job=job), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                fake_bin = root / "bin"
                fake_bin.mkdir()
                fake_python = fake_bin / "python3"
                fake_python.write_text("#!/bin/sh\nprintf '{}\n'")
                fake_python.chmod(0o755)
                section = re.split(r"\n  [A-Za-z0-9_-]+:\n",
                                   (WORKFLOWS / "gpu-macos.yml").read_text().split(f"  {job}:\n", 1)[1],
                                   maxsplit=1)[0]
                lines = section.splitlines()
                start = next(i for i, line in enumerate(lines)
                             if line.strip() == "- name: Fetch and verify the pinned Pulp view-audio archive")
                run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
                body = []
                for line in lines[run + 1:]:
                    if line.strip() and len(line) - len(line.lstrip()) < 10:
                        break
                    body.append(line[10:] if line.strip() else "")
                script = "\n".join(body) + "\n"
                done = subprocess.run(
                    ["bash", "-euo", "pipefail", "-c", script], cwd=ROOT,
                    env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}",
                         "RUNNER_TEMP": str(root), "GITHUB_WORKSPACE": str(ROOT), "GH_TOKEN": "test"},
                    capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                for directory in directories:
                    output = f"sdk-{directory}" if directory.startswith("android-") else directory
                    self.assertTrue((root / output / "pulp-view-audio-archive.json").is_file())
                    if job == "sdk-android-release":
                        retention = section.split(f"name: vellum-gpu-{directory}-evidence", 1)[1]
                        self.assertIn(f"path: ${{{{ runner.temp }}}}/{output}/*", retention.split("retention-days:", 1)[0])

    def test_ios_sdk_legs_retain_complete_release_evidence(self) -> None:
        workflow = (WORKFLOWS / "gpu-macos.yml").read_text()
        for job, platform, label in (("sdk-ios-device-release", "ios-device-arm64", "iOS device"),
                                     ("sdk-ios-simulator-release", "ios-simulator-arm64", "iOS simulator")):
            with self.subTest(job=job):
                section = re.split(r"\n  [A-Za-z0-9_-]+:\n", workflow.split(f"  {job}:\n", 1)[1], maxsplit=1)[0]
                self.assertIn(f"Bind renderer evidence to the {label} build", section)
                self.assertIn(f'"platform": "{platform}"', section)
                self.assertIn("scan_sdk_builder_paths.py", section)
                self.assertIn("sdk-builder-paths.json", section)
                self.assertIn("build_sterile_acceptance_bundle.py", section)
                self.assertIn("vellum-sterile-acceptance.tar.gz", section)
                self.assertIn("shasum -a 256 -c INSTALLER_SHA256SUMS", section)
                self.assertIn("renderer-binding.json", section)
                self.assertIn("fetch_view_audio_archive.py", section)
                self.assertIn("pulp-view-audio-archive.json", section)
                output_dir = "sdk-ios-device" if platform == "ios-device-arm64" else "sdk-ios-simulator"
                self.assertIn(f'--output-dir "$RUNNER_TEMP/{output_dir}/pulp-view-audio"', section)

    def test_finalizer_checks_platform_renderer_bindings(self) -> None:
        finalizer = step_script("sdk-release.yml", "Bind each renderer leg to its source job")
        command = next(line.strip() for line in finalizer.splitlines()
                       if " verify-renderer-binding " in line)
        lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text())
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            lock_root = root / "lock"
            lock_root.mkdir()
            lock_path = lock_root / "renderer-lock.json"
            archive = lock_root / "renderer-archive"
            archive.write_bytes(b"attested desktop renderer")
            desktop_digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            source = "a" * 40
            for platform, job in (("darwin-arm64", "gpu-macos-arm64"),
                                  ("darwin-x64", "sdk-intel-release"),
                                  ("ios-device-arm64", "sdk-ios-device-release"),
                                  ("ios-simulator-arm64", "sdk-ios-simulator-release"),
                                  ("android-arm64-v8a", "sdk-android-release"),
                                  ("android-x86_64", "sdk-android-release")):
                with self.subTest(platform=platform):
                    leg = root / "gpu" / platform
                    leg.mkdir(parents=True)
                    binding_path = leg / "renderer-binding.json"
                    lock_path.write_text(json.dumps(lock))
                    expected = (lock["platforms"][platform]["sha256"]
                                if platform in matrix.PLATFORM_RENDERER_DIGESTS else desktop_digest)
                    binding = {"schema": "vellum.renderer-leg-binding.v1", "platform": platform,
                               "source_job": job, "source_run_id": 41, "source_job_id": 52,
                               "source_run_attempt": 1, "source_commit": source,
                               "renderer_archive_sha256": expected,
                               "renderer_lock_sha256": hashlib.sha256(lock_path.read_bytes()).hexdigest()}
                    jobs = [{"jobs": [{**RAN, "name": job, "id": 52, "run_id": 41, "run_attempt": 1,
                                       "head_sha": source, "conclusion": "success"}]}]
                    (root / "source-run-jobs.json").write_text(json.dumps(jobs))
                    (root / "source-run-attempts.json").write_text(json.dumps([jobs]))
                    env = dict(os.environ, RUNNER_TEMP=temp, SOURCE_COMMIT=source,
                               SOURCE_RUN_ID="41", LEGACY_ONLY="false", platform=platform,
                               leg_root=str(leg), lock_root=str(lock_root),
                               jobs=str(root / "source-run-jobs.json"))

                    def verify(value: dict) -> subprocess.CompletedProcess:
                        binding_path.write_text(json.dumps(value))
                        return subprocess.run(["bash", "-euo", "pipefail", "-c", command],
                                              cwd=ROOT, env=env, capture_output=True, text=True)

                    done = verify(binding)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    wrong_digests = {"0" * 64, desktop_digest,
                                     *(lock["platforms"][p]["sha256"] for p in matrix.IOS_PLATFORMS)}
                    for digest in wrong_digests - {expected}:
                        done = verify({**binding, "renderer_archive_sha256": digest})
                        self.assertNotEqual(done.returncode, 0)
                        self.assertIn("does not match the tagged source", done.stderr)
                    for field, wrong in (("source_commit", "b" * 40), ("source_job_id", 53),
                                         ("source_run_id", 42), ("source_run_attempt", 2),
                                         ("renderer_lock_sha256", "0" * 64)):
                        done = verify({**binding, field: wrong})
                        self.assertNotEqual(done.returncode, 0)
                    if platform in matrix.PLATFORM_RENDERER_DIGESTS:
                        for row in (None, {}, {"sha256": None}, {"sha256": "bad"}):
                            bad_lock = {**lock, "platforms": {**lock["platforms"], platform: row}}
                            lock_path.write_text(json.dumps(bad_lock))
                            done = verify({**binding, "renderer_lock_sha256":
                                           hashlib.sha256(lock_path.read_bytes()).hexdigest()})
                            self.assertNotEqual(done.returncode, 0)
                            self.assertIn("lacks a valid platform archive digest", done.stderr)

    def test_renderer_binding_uses_the_family_specific_source_jobs(self) -> None:
        source = (ROOT / "scripts/sdk_release_matrix.py").read_text()
        self.assertIn('"ios-device-arm64": "sdk-ios-device-release"', source)
        self.assertIn('"ios-simulator-arm64": "sdk-ios-simulator-release"', source)
        self.assertIn('"android-arm64-v8a": "sdk-android-release"', source)
        self.assertIn('"android-x86_64": "sdk-android-release"', source)


if __name__ == "__main__":
    sys.path.append(str(ROOT / "tools/provenance"))
    from git_test_environment import parallel_unittest_main
    parallel_unittest_main()
