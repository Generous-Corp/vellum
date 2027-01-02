#!/usr/bin/env python3
"""Assemble the publication assets for the validated SDK release matrix."""

from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Iterable
import unicodedata
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile

SCRIPT_DIR = Path(__file__).resolve().parent
SUPPORT_ROOT = SCRIPT_DIR / "sterile-support"
if not SUPPORT_ROOT.is_dir():
    SUPPORT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SUPPORT_ROOT / "tools/mirror"))
sys.path.insert(0, str(SCRIPT_DIR))
from install_core import (  # noqa: E402
    InstallError, RUNTIME_IMAGES_MANIFEST, WEB_VIEW_INVENTORY, WEB_VIEW_SKIA_ARCHIVES, runtime_images, web_view_problem,
)
from verify_mirror_inertness import (  # noqa: E402
    DEBTS, DEBT_SPELLINGS, LIBRARY_GLOBS, NAME_DEBTS, REFERENCE_DEBTS,
    SCHEMA as INERTNESS_SCHEMA, has_complete_plugin_view_host_exports,
)


# CMake architecture list, renderer-lock row and RmlUi renderer per target.
# A new renderer-backed platform is added here before its producer is enabled.
COMPANION_TARGETS = {
    "darwin-arm64": ("arm64", "macos-arm64", "Metal"),
    "darwin-x64": ("x86_64", "macos-arm64", "Metal"),
    "darwin-universal": ("arm64;x86_64", "macos-arm64", "Metal"),
    "linux-x64": ("x86_64", "linux-x64", None),
    "linux-arm64": ("aarch64", "linux-arm64", None),
    "windows-x64": ("AMD64", "windows-x64", None),
    "windows-arm64": ("ARM64", "windows-arm64", None),
}
# The 0.2.17 builder imports this name when a later verifier retries a tagged release.
GPU_RUNTIME_TARGETS = COMPANION_TARGETS
LINUX_GPU_RUNTIME_MIN_VERSION = (0, 2, 18)
WINDOWS_GPU_RUNTIME_MIN_VERSION = (0, 2, 18)


INSTALLERS = ("install.sh", "install_core.py")
LEGACY_PLATFORM = "darwin-arm64"
UNIVERSAL_PLATFORM = "darwin-universal"
PULP_REPOSITORY = "Generous-Corp/pulp"
ANDROID_RELEASE_LEGS = (
    ("android-arm64-v8a", "vellum-gpu-android-arm64-v8a-evidence"),
    ("android-x86_64", "vellum-gpu-android-x86_64-evidence"),
)
# The Linux and Windows legs, whose SDKs come from their own workflow run on
# the release tag instead of the macOS GPU proof. This equals
# sdk_target_profile.DESKTOP_RELEASE_LEGS, which a policy file may not import;
# cli/tests/test_gpu_mirror_validation.py holds the two equal. Whether a leg is
# enabled is read from the tagged commit's table, never from this copy.
DESKTOP_RELEASE_LEGS = {
    "linux-x64": {"enabled": True, "runner": "ubuntu-22.04"},
    "linux-arm64": {"enabled": True, "runner": "ubuntu-24.04-arm"},
    "windows-x64": {"enabled": True, "runner": "windows-2022"},
    "windows-arm64": {"enabled": True, "runner": "windows-11-arm"},
}
# The browser SDK. The desktop producer's run builds it too, so the release finds,
# waits for and binds that run the same way. It holds no native library, mirror,
# installer or view-audio archive, so verify_web_sdk checks it instead of verify_sdk.
WEB_RELEASE_LEGS = {
    "web-wasm32": {"enabled": True, "runner": "ubuntu-24.04"},
}
# Every leg whose SDK comes from the desktop producer's run.
PRODUCER_LEGS = {**DESKTOP_RELEASE_LEGS, **WEB_RELEASE_LEGS}
# The hosted images that built a leg in earlier releases. A finalizer from main
# also finishes a release tagged before its leg moved, and holds that release's
# job to the image its own table names.
EARLIER_DESKTOP_RUNNERS = {"linux-x64": ("ubuntu-24.04",)}
DESKTOP_TABLE_SOURCE = "scripts/sdk_target_profile.py"
DESKTOP_WORKFLOW = ".github/workflows/sdk-desktop-release.yml"
DESKTOP_WORKFLOW_NAME = "Desktop SDK producer"
# The last commit on main before the workflow and the table landed.
DESKTOP_HISTORICAL_TIP = "fe2eb00c0ee0e64fcf183f439367d7d3de47682c"
# A commit on main from before the web table landed: v0.2.16, the last release
# without a browser SDK. A retry of a release up to it has no web leg.
WEB_HISTORICAL_TIP = "7e34218e2b8d48c04fedac31e7374fee9d87382c"
# How long the release waits for the producer run its tag started, and how long
# that run may take to appear in the runs list.
DESKTOP_RUN_TIMEOUT = 3 * 60 * 60
DESKTOP_RUN_GRACE = 10 * 60
DESKTOP_RUN_INTERVAL = 60


def reject_duplicates(pairs: list[tuple[str, object]]) -> dict:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate key in the release matrix")
    return dict(pairs)


def safe_archive_members(members: list[str]) -> None:
    """Reject paths that can alias after platform extraction normalization."""
    canonical: set[str] = set()
    for member in members:
        if not isinstance(member, str) or not member or member.startswith(("/", "\\")) or "\\" in member:
            raise ValueError("invalid archive paths")
        parts = member.rstrip("/").split("/")
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise ValueError("invalid archive paths")
        normalized_parts = []
        for part in parts:
            if (any(ord(char) < 32 for char in part)
                    or any(char in '<>:"|?*' for char in part)
                    or part != part.rstrip(" .")):
                raise ValueError("nonportable archive path component")
            normalized_parts.append(unicodedata.normalize("NFKC", part).casefold())
            # Windows also reserves "CON .txt" and, by NFKC, a superscript port digit.
            if re.fullmatch(r"con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9]",
                            normalized_parts[-1].split(".", 1)[0].rstrip()):
                raise ValueError("reserved archive path component")
        normalized = "/".join(normalized_parts)
        if normalized in canonical:
            raise ValueError("archive paths collide after normalization")
        canonical.add(normalized)


def legs(matrix: str) -> list[tuple[str, str]]:
    value = json.loads(matrix, object_pairs_hook=reject_duplicates)
    entries = value.get("include") if isinstance(value, dict) else None
    if set(value) != {"include"} or not isinstance(entries, list) or not entries:
        raise ValueError("expected a nonempty release matrix")
    if not all(isinstance(entry, dict) and set(entry) == {"platform", "source_artifact"}
               for entry in entries):
        raise ValueError("each release matrix entry needs exactly platform and source_artifact")
    result = []
    for entry in entries:
        platform, artifact = entry["platform"], entry["source_artifact"]
        if (not isinstance(platform, str) or not isinstance(artifact, str)
                or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9_]+)+", platform)
                or not re.fullmatch(r"vellum-gpu-[a-z0-9_-]+-evidence", artifact)):
            raise ValueError("invalid release matrix entry")
        result.append((platform, artifact))
    if any(len(set(column)) != len(result) for column in zip(*result)):
        raise ValueError("duplicate release platform or source artifact")
    validate_platform_pair([platform for platform, _ in result])
    return result


def require_android_release_legs(matrix: str) -> list[tuple[str, str]]:
    """Require both Android ABI legs before a release matrix can proceed."""

    selected = legs(matrix)
    expected = dict(ANDROID_RELEASE_LEGS)
    actual = {platform: artifact for platform, artifact in selected
              if platform in expected}
    if actual != expected:
        missing = sorted(set(expected) - set(actual))
        unexpected = sorted(set(actual) - set(expected))
        details = []
        if missing:
            details.append("missing " + ", ".join(missing))
        if unexpected:
            details.append("unexpected " + ", ".join(unexpected))
        raise ValueError("Android release matrix is incomplete: " + "; ".join(details))
    return selected


def desktop_job(platform: str) -> str:
    """The producer job that builds a desktop platform's SDK."""
    return f"sdk-{platform}-release"


def desktop_legs_from_table(text: str, *, before_web: bool = False) -> list[tuple[str, str]]:
    """The enabled desktop and web legs a tagged sdk_target_profile.py declares, read without running it.

    Only a source proven to be from `before_web` may lack the web row this release enables.
    """
    found = []
    for label, legs_here, table in (("desktop", DESKTOP_RELEASE_LEGS, desktop_release_table(text)),
                                    ("web", WEB_RELEASE_LEGS, web_release_table(text))):
        missing = [platform for platform, row in legs_here.items() if row["enabled"] and platform not in table]
        if missing and not (label == "web" and before_web and not table):
            # Leaving a leg out takes an explicit disabled row in the tagged source.
            raise ValueError(f"the tagged {label} release table does not mention {', '.join(missing)}, "
                             "which this release workflow enables")
        found += [(platform, f"vellum-gpu-{platform}-evidence")
                  for platform in legs_here if table.get(platform, {}).get("enabled")]
    return found


def desktop_release_table(text: str) -> dict[str, dict[str, object]]:
    """Read the literal desktop policy used by producer and finalizer."""
    return read_release_table(text, "DESKTOP_RELEASE_LEGS", DESKTOP_RELEASE_LEGS)


def web_release_table(text: str, *, required: bool = False) -> dict[str, dict[str, object]]:
    """Older tags predate the web producer."""
    return read_release_table(text, "WEB_RELEASE_LEGS", WEB_RELEASE_LEGS, required=required)


def read_release_table(text: str, name: str, known: dict[str, dict[str, object]], *,
                       required: bool = True) -> dict[str, dict[str, object]]:
    label = "desktop release" if name == "DESKTOP_RELEASE_LEGS" else "web release"
    try:
        module = ast.parse(text)
        values = [node.value for node in module.body
                  if isinstance(node, (ast.Assign, ast.AnnAssign))
                  and any(isinstance(target, ast.Name) and target.id == name
                          for target in (node.targets if isinstance(node, ast.Assign) else [node.target]))]
        names = [node for node in ast.walk(module) if isinstance(node, ast.Name) and node.id == name]
        if not names and not required:
            return {}
        if len(values) != 1 or len(names) != 1 or not isinstance(values[0], ast.Dict):
            raise ValueError("expected one literal table that nothing else uses")
        for row in (values[0], *values[0].values):
            keys = [ast.unparse(key) for key in getattr(row, "keys", ()) if key is not None]
            if len(keys) != len(set(keys)):
                raise ValueError("the table repeats a key")
        table = ast.literal_eval(values[0])
    except (SyntaxError, TypeError, ValueError) as error:
        raise ValueError(f"the tagged {label} table is unreadable: {error}") from error
    if not table:
        raise ValueError(f"the tagged {label} table is empty")
    for platform, row in table.items():
        if platform not in known:
            raise ValueError(f"the tagged {label} table names an unknown platform {platform!r}")
        if (not isinstance(row, dict) or set(row) != {"enabled", "runner"} or type(row["enabled"]) is not bool
                or row["runner"] not in (known[platform]["runner"], *EARLIER_DESKTOP_RUNNERS.get(platform, ()))):
            raise ValueError(f"the tagged {label} table has a malformed {platform} row")
    return table


def desktop_legs(source: str, root: Path | None = None) -> list[tuple[str, str]]:
    """The desktop legs the release source enables.

    A source in the pinned history from before the producer workflow existed has
    none. Any other source, or one Git cannot place, must carry both the workflow
    and a readable table. One from before the web table has no web leg.
    """
    if not re.fullmatch(r"(?:[0-9a-f]{64}|[0-9a-f]{40})", source):
        raise ValueError("the release source is not a full commit")
    def is_before(tip: str) -> bool:
        return subprocess.run(["git", "merge-base", "--is-ancestor", source, tip], cwd=root).returncode == 0

    if is_before(DESKTOP_HISTORICAL_TIP):
        return []
    present = subprocess.check_output(
        ["git", "ls-tree", "--full-tree", "--name-only", source, "--", DESKTOP_WORKFLOW, DESKTOP_TABLE_SOURCE],
        cwd=root, text=True).splitlines()
    for name in (DESKTOP_WORKFLOW, DESKTOP_TABLE_SOURCE):
        if name not in present:
            raise ValueError(f"the release source has no {name}")
    return desktop_legs_from_table(desktop_table_text(source, root), before_web=is_before(WEB_HISTORICAL_TIP))


def desktop_table_text(source: str, root: Path | None = None) -> str:
    return subprocess.check_output(["git", "show", f"{source}:{DESKTOP_TABLE_SOURCE}"], cwd=root, text=True,
                                   encoding="utf-8")


def desktop_runner(platform: str, source: str, root: Path | None = None) -> str:
    """The hosted image the release source's own table builds a producer leg on."""
    if not re.fullmatch(r"(?:[0-9a-f]{64}|[0-9a-f]{40})", source):
        raise ValueError("the release source is not a full commit")
    try:
        text = desktop_table_text(source, root)
        table = web_release_table(text) if platform in WEB_RELEASE_LEGS else desktop_release_table(text)
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError(f"cannot read the desktop release table of {source}") from error
    if platform not in table:
        raise ValueError(f"the desktop release table of {source} has no {platform} row")
    return table[platform]["runner"]


def selected_desktop_platforms(platforms: list[str]) -> list[str]:
    return [platform for platform in platforms if platform in PRODUCER_LEGS]


def producer_run_id(platform: str) -> int:
    """The workflow run that built a platform's SDK: the desktop producer's or the GPU proof's."""
    name = "DESKTOP_RUN_ID" if platform in PRODUCER_LEGS else "SOURCE_RUN_ID"
    value = os.environ.get(name, "")
    if not re.fullmatch(r"[1-9][0-9]*", value):
        raise ValueError(f"{platform}: {name} is not a workflow run ID")
    return int(value)


def gh_json(*args: str, timeout: float | None = None) -> object:
    return json.loads(subprocess.check_output(["gh", "api", *args], timeout=timeout),
                      object_pairs_hook=reject_duplicates)


def find_desktop_run(repository: str, tag: str, source: str, *, timeout: float | None = None) -> dict | None:
    """The one producer run a push of this tag started, or None before GitHub lists it."""
    pages = gh_json("--paginate", "--slurp",
                    f"repos/{repository}/actions/workflows/{DESKTOP_WORKFLOW.rsplit('/', 1)[1]}/runs"
                    f"?event=push&head_sha={source}&branch={quote(tag, safe='')}&per_page=100", timeout=timeout)
    if not isinstance(pages, list) or not all(
            isinstance(page, dict) and isinstance(page.get("workflow_runs"), list) for page in pages):
        raise ValueError("invalid desktop producer run listing")
    rows = [row for page in pages for row in page["workflow_runs"]
            if isinstance(row, dict) and row.get("head_branch") == tag and row.get("head_sha") == source]
    if len(rows) > 1:
        raise ValueError(f"more than one desktop producer run exists for {tag}")
    return rows[0] if rows else None


def await_desktop_run(repository: str, tag: str, source: str, *, clock=time.monotonic, sleep=time.sleep) -> int:
    """Wait, for a bounded time, until the tag's producer run succeeded, and return its ID."""
    start = clock()
    while True:
        elapsed = clock() - start
        state = "unreadable"
        remaining = DESKTOP_RUN_TIMEOUT - elapsed
        try:
            run = find_desktop_run(repository, tag, source, timeout=remaining)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, json.JSONDecodeError):
            pass  # An API failure is retried until the deadline.
        else:
            if clock() - start >= DESKTOP_RUN_TIMEOUT:
                raise ValueError(f"the desktop producer run for {tag} did not finish in time (last state: unreadable)")
            if run is None:
                if elapsed >= DESKTOP_RUN_GRACE:
                    raise ValueError(f"no desktop producer run started for {tag}")
                state = "not listed"
            else:
                state = str(run.get("status"))
                if state == "completed":
                    if run.get("conclusion") != "success" or not positive_count(run.get("id")):
                        raise ValueError(f"the desktop producer run for {tag} ended as {run.get('conclusion')}")
                    return run["id"]
        if elapsed >= DESKTOP_RUN_TIMEOUT:
            raise ValueError(f"the desktop producer run for {tag} did not finish in time (last state: {state})")
        print(f"desktop producer run for {tag}: {state}; waiting", file=sys.stderr)
        sleep(min(DESKTOP_RUN_INTERVAL, max(0, DESKTOP_RUN_TIMEOUT - (clock() - start))))


def check_desktop_run(run: object, pages: object, *, run_id: int, tag: str, source: str,
                      platforms: list[str]) -> None:
    """Hold a producer run, and the job of every selected leg, to the release tag and commit."""
    expected = {"id": run_id, "name": DESKTOP_WORKFLOW_NAME, "path": DESKTOP_WORKFLOW, "event": "push",
                "head_branch": tag, "head_sha": source, "status": "completed", "conclusion": "success"}
    if not isinstance(run, dict):
        raise ValueError("invalid desktop producer run")
    for key, value in expected.items():
        if type(run.get(key)) is not type(value) or run[key] != value:
            raise ValueError(f"desktop producer run {key} differs from the release")
    for platform in platforms:
        producer_attempt(pages, platform, run.get("run_attempt"), run_id, source)


def verify_desktop_run(root: Path, repository: str, tag: str, source: str, platforms: list[str]) -> None:
    """Read the producer run live, check it, and keep both records for the release evidence."""
    run_id = producer_run_id(platforms[0])
    run = gh_json(f"repos/{repository}/actions/runs/{run_id}")
    pages = gh_json("--paginate", "--slurp", f"repos/{repository}/actions/runs/{run_id}/jobs?per_page=100")
    check_desktop_run(run, pages, run_id=run_id, tag=tag, source=source, platforms=platforms)
    attempts = run_attempts(repository, run)
    for platform in platforms:
        newest_job(attempts, platform, run_id, source)
        # The listing shows the newest attempt, which after a partial rerun holds a copy of the job that built the SDK.
        current, newest = (producer_attempt(listing, platform, len(attempts), run_id, source)
                           for listing in (pages, attempts[-1]))
        if job_evidence(current) != job_evidence(newest):
            raise ValueError(f"{platform}: the job listing is not the one of attempt {len(attempts)}")
    for name, value in (("desktop-run.json", run), ("desktop-run-jobs.json", pages),
                        ("desktop-run-attempts.json", attempts)):
        (root / name).write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def trusted_leg(root: Path, platform: str) -> Path:
    return root / "trusted" / f"vellum-trusted-sdk-validation-{platform}"


def download_validation(root: Path, platforms: list[str], repository: str, run_id: str) -> None:
    endpoint = f"repos/{repository}/actions"
    listing = subprocess.check_output([
        "gh", "api", "--paginate", "--slurp", f"{endpoint}/runs/{run_id}/artifacts",
    ])
    pages = json.loads(listing, object_pairs_hook=reject_duplicates)
    trusted = root / "trusted"
    if trusted.exists() or trusted.is_symlink():
        raise ValueError("the validation download directory already exists")
    if not isinstance(pages, list):
        raise ValueError("invalid validation artifact listing")
    platform_pattern = "|".join(re.escape(platform) for platform in platforms)
    pattern = re.compile(
        rf"vellum-trusted-sdk-validation-({platform_pattern})-attempt-[1-9][0-9]*"
    )
    downloads = {}
    for page in pages:
        artifacts = page["artifacts"]
        if not isinstance(artifacts, list):
            raise ValueError("invalid validation artifact listing")
        for artifact in artifacts:
            name = artifact["name"]
            match = pattern.fullmatch(name)
            if not match or match[1] not in platforms or artifact["expired"] is True:
                continue
            artifact_id, digest = artifact["id"], artifact["digest"]
            if (artifact["expired"] is not False or type(artifact_id) is not int or artifact_id < 1
                    or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
                raise ValueError(f"invalid metadata for {name}")
            if name in downloads:
                raise ValueError(f"duplicate artifact name {name}")
            downloads[name] = (artifact_id, digest)

    with tempfile.TemporaryDirectory(dir=root) as directory:
        staging = Path(directory) / "trusted"
        staging.mkdir()
        for name, (artifact_id, digest) in downloads.items():
            with tempfile.TemporaryFile(dir=directory) as stream:
                subprocess.run(["gh", "api", f"{endpoint}/artifacts/{artifact_id}/zip"],
                               stdout=stream, check=True)
                stream.seek(0)
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
                if f"sha256:{actual}" != digest:
                    raise ValueError(f"digest mismatch for {name}")
                stream.seek(0)
                with ZipFile(stream) as archive:
                    members = archive.namelist()
                    if (not members or len(set(members)) != len(members)
                            or any(not re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.json", member)
                                   for member in members)):
                        raise ValueError(f"invalid receipt paths in {name}")
                    safe_archive_members(members)
                    archive.extractall(staging / name)
        staging.rename(trusted)


def download_source(root: Path, repository: str, run_id: int, name: str, platform: str,
                    *, validated: bool, missing_ok: bool = False, selected: dict | None = None) -> bool:
    """Download one artifact of a run and check its bytes.

    `selected` is the row the caller has already checked; this listing must show the same artifact.
    """
    endpoint = f"repos/{repository}/actions"
    identity_name = "trusted-source-artifact.json"
    listing = subprocess.check_output([
        "gh", "api", "--paginate", "--slurp",
        f"{endpoint}/runs/{run_id}/artifacts?name={name}&per_page=100",
    ])
    pages = json.loads(listing, object_pairs_hook=reject_duplicates)
    if not isinstance(pages, list) or not all(
            isinstance(page, dict) and isinstance(page.get("artifacts"), list) for page in pages):
        raise ValueError("invalid source artifact listing")
    artifacts = [row for page in pages for row in page["artifacts"]]
    if missing_ok:
        if pages and not artifacts:
            return False
        if len(artifacts) != 1:
            raise ValueError(f"expected one source artifact for {name}")
    rows = [row for row in artifacts if isinstance(row, dict) and row.get("expired") is not True]
    if len(rows) != 1 or rows[0].get("expired") is not False:
        raise ValueError(f"expected one active source artifact for {name}")
    row = rows[0]
    workflow_run = row.get("workflow_run")
    if (row.get("name") != name or type(row.get("id")) is not int or row["id"] < 1
            or not isinstance(workflow_run, dict) or type(workflow_run.get("id")) is not int
            or workflow_run["id"] != run_id or not isinstance(row.get("digest"), str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", row["digest"])):
        raise ValueError(f"source artifact listing is not bound to run {run_id}")
    if selected is not None and any(
            type(row[key]) is not type(selected.get(key)) or row[key] != selected.get(key)
            for key in ("id", "digest", "name")):
        raise ValueError(f"source artifact {name} changed after it was checked")
    if validated:
        identity = read_json(trusted_leg(root, platform) / identity_name)
        if (any(type(identity.get(key)) is not type(row[key]) or identity.get(key) != row[key]
                for key in ("id", "digest", "name"))
                or type(identity.get("source_run_id")) is not type(run_id)
                or identity.get("source_run_id") != run_id):
            raise ValueError(f"validated source artifact identity differs from run {run_id}")
    else:
        identity = {"id": row["id"], "digest": row["digest"], "name": row["name"],
                    "source_run_id": run_id}

    if (set(identity) != {"id", "digest", "name", "source_run_id"}
            or not positive_count(identity["id"]) or not positive_count(identity["source_run_id"])
            or identity["source_run_id"] != run_id or identity["name"] != name
            or not isinstance(identity["digest"], str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", identity["digest"])):
        raise ValueError(f"invalid source artifact identity for {name}")

    target = root / "gpu"
    if validated:
        target /= platform
    if target.exists() or target.is_symlink():
        raise ValueError(f"source download directory already exists for {platform}")
    with tempfile.TemporaryFile(dir=root) as stream:
        subprocess.run(["gh", "api", f"{endpoint}/artifacts/{identity['id']}/zip"],
                       stdout=stream, check=True)
        stream.seek(0)
        if f"sha256:{hashlib.file_digest(stream, 'sha256').hexdigest()}" != identity["digest"]:
            raise ValueError(f"digest mismatch for {name}")
        stream.seek(0)
        with ZipFile(stream) as archive:
            members = archive.namelist()
            if not members or len(set(members)) != len(members):
                raise ValueError(f"invalid archive paths for {name}")
            safe_archive_members(members)
            archive.extractall(target)
    if not validated:
        (root / identity_name).write_text(json.dumps(identity, sort_keys=True) + "\n", encoding="utf-8")
    return True


def download_universal(root: Path, repository: str, run_id: int, run_attempt: int) -> None:
    """Use the newest retained universal validation from this workflow run."""
    pages = json.loads(subprocess.check_output([
        "gh", "api", "--paginate", "--slurp", f"repos/{repository}/actions/runs/{run_id}/artifacts",
    ]), object_pairs_hook=reject_duplicates)
    attempts = []
    for page in pages:
        for row in page["artifacts"]:
            match = re.fullmatch(r"vellum-universal-sdk-attempt-([1-9][0-9]*)", row["name"])
            if match and row["expired"] is False and int(match[1]) <= run_attempt:
                attempts.append(int(match[1]))
    if not attempts:
        raise ValueError("no retained universal SDK validation for this attempt")
    download_source(root, repository, run_id, f"vellum-universal-sdk-attempt-{max(attempts)}",
                    UNIVERSAL_PLATFORM, validated=False)


def select_validation(root: Path, platforms: list[str], run_attempt: int) -> dict[str, int]:
    """Bind each leg to the newest validation bundle uploaded by this run.

    A validation upload is named by platform and attempt, so a rerun that
    includes validation keeps the earlier bundles and a finalizer-only retry
    finds the bundle its predecessor used. The selected bundle is copied to the
    leg's canonical path, which every later finalizer step reads."""
    if type(run_attempt) is not int or run_attempt < 1:
        raise ValueError("the workflow run attempt is invalid")
    selected = {}
    for platform in platforms:
        canonical = trusted_leg(root, platform)
        if canonical.exists() or canonical.is_symlink():
            raise ValueError(f"the {platform} validation bundle is already selected")
        pattern = re.compile(re.escape(canonical.name) + r"-attempt-([1-9][0-9]*)")
        attempts = {int(match[1]): path for path in canonical.parent.iterdir()
                    if (match := pattern.fullmatch(path.name)) and path.is_dir() and not path.is_symlink()}
        attempts = {attempt: path for attempt, path in attempts.items() if attempt <= run_attempt}
        if not attempts:
            raise ValueError(f"no validation bundle for {platform} by attempt {run_attempt}")
        selected[platform] = max(attempts)
        shutil.copytree(attempts[selected[platform]], canonical, symlinks=False)
    return selected


def gpu_runtime_available(version: str, target: str) -> bool:
    return "vellum-gpu-runtime" in publication_companions(version, target)


def companion_kinds(platform: str) -> tuple[str, ...]:
    row = COMPANION_TARGETS.get(platform)
    if row is None:
        return ()
    return ("vellum-gpu-runtime",) + (("vellum-rmlui-sdk",) if row[2] else ())


def publication_companions(version: str, platform: str) -> tuple[str, ...]:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("invalid release version")
    if platform in WEB_RELEASE_LEGS:  # The browser SDK is one archive and has no native profile.
        return ()
    application_profile(platform)
    release = tuple(map(int, version.split(".")))
    if platform.startswith("windows-") and release < WINDOWS_GPU_RUNTIME_MIN_VERSION:
        return ()
    if platform.startswith("linux-") and release < LINUX_GPU_RUNTIME_MIN_VERSION:
        return ()
    if platform != LEGACY_PLATFORM and release < (0, 2, 14):
        return ()
    return companion_kinds(platform)


def archives(version: str, platform: str) -> tuple[str, ...]:
    kinds = ("vellum-sdk", *publication_companions(version, platform))
    return tuple(f"{kind}-{version}-{platform}.tar.gz" for kind in kinds)


def sdk_assets(version: str, platform: str) -> tuple[str, ...]:
    sdk = archives(version, platform)[0]
    if platform.startswith("darwin-"):
        return sdk, sdk.removesuffix(".tar.gz") + "-provider.dSYM.zip"
    if platform in ANDROID_PLATFORMS:
        return sdk, sdk.removesuffix(".tar.gz") + "-symbols.zip"
    return (sdk,)


def validate_provider_dwarf(provider: Path, dwarf: Path, output=None) -> None:
    tool = shutil.which("dwarfdump") or shutil.which("llvm-dwarfdump")
    if tool is None:
        raise ValueError("provider validation requires dwarfdump")
    if output is None:
        def output(args):
            return subprocess.run(args, check=True, capture_output=True, text=True).stdout

    def uuids(path):
        rows = re.findall(r"(?m)^UUID: ([0-9A-Fa-f-]{36}) \(([^)]+)\)(?: |$)",
                          output([tool, "--uuid", str(path)]))
        if not rows or len({arch for _, arch in rows}) != len(rows):
            raise ValueError("provider debug UUID coverage is missing or duplicate")
        return {arch: uuid.lower() for uuid, arch in rows}

    expected = uuids(provider)
    if expected != uuids(dwarf):
        raise ValueError("provider and dSYM UUIDs differ")
    output([tool, "--verify", str(dwarf)])
    for arch in expected:
        info = output([tool, "--arch=" + arch, "--debug-info", str(dwarf)])
        if not re.search(r"(?m)^\s*0x[0-9a-fA-F]+:\s+DW_TAG_compile_unit\s*$", info):
            raise ValueError("dSYM contains no usable DWARF compile-unit information")


def validate_provider_sidecar(archive: Path, sidecar: Path) -> dict:
    """Validate the debug sidecar against the libraries of the SDK checked by this job."""
    android = next((platform for platform in ANDROID_PLATFORMS
                    if archive.name.endswith(f"-{platform}.tar.gz")), None)
    if android:
        from sdk_android_binaries import validate_symbols_archive
        validate_symbols_archive(archive, sidecar, android)
        return {"schema": "vellum.provider-debug.v1", "sdk_sha256": checksum_line(archive).split()[0],
                "sidecar": sidecar.name, "sha256": checksum_line(sidecar).split()[0]}
    with tempfile.TemporaryDirectory(prefix="vellum-provider-debug-") as temporary:
        root = Path(temporary)
        with tarfile.open(archive, "r:gz") as sdk:
            providers = [m for m in sdk.getmembers()
                         if re.fullmatch(r"libvellum-skia-dawn-provider[^/]*\.dylib", PurePosixPath(m.name).name)
                         and m.isfile()]
            if len(providers) != 1:
                raise ValueError("SDK must contain one regular provider image")
            provider = root / "provider"
            provider.write_bytes(sdk.extractfile(providers[0]).read())
        prefix = sidecar.name.removesuffix(".zip") + "/"
        dwarf_name = prefix + "Contents/Resources/DWARF/" + PurePosixPath(providers[0].name).name
        with ZipFile(sidecar) as bundle:
            names = bundle.namelist()
            if len(names) != len(set(names)):
                raise ValueError("duplicate dSYM archive entry")
            for member in bundle.infolist():
                name = member.filename
                mode = member.external_attr >> 16
                if (not name.startswith(prefix) or ".." in PurePosixPath(name).parts
                        or "\\" in name or name.startswith("/")
                        or stat.S_IFMT(mode) not in (stat.S_IFREG, stat.S_IFDIR)):
                    raise ValueError("unsafe dSYM archive entry")
                if not member.is_dir() and name not in (dwarf_name, prefix + "Contents/Info.plist"):
                    raise ValueError("unexpected dSYM archive file")
            if dwarf_name not in names or prefix + "Contents/Info.plist" not in names:
                raise ValueError("incomplete dSYM archive")
            dwarf = root / "debug"
            dwarf.write_bytes(bundle.read(dwarf_name))
            if not dwarf.stat().st_size:
                raise ValueError("empty provider DWARF")
        validate_provider_dwarf(provider, dwarf)
    return {"schema": "vellum.provider-debug.v1", "sdk_sha256": checksum_line(archive).split()[0],
            "sidecar": sidecar.name, "sha256": checksum_line(sidecar).split()[0]}


def verify_provider_sidecar_receipt(archive: Path, sidecar: Path, trusted: Path) -> None:
    expected = {"schema": "vellum.provider-debug.v1", "sdk_sha256": checksum_line(archive).split()[0],
                "sidecar": sidecar.name, "sha256": checksum_line(sidecar).split()[0]}
    if read_json(trusted / "trusted-provider-debug.json") != expected:
        raise ValueError("trusted provider debug receipt differs")


def asset_rows(root: Path, version: str, platforms: list[str]) -> dict[str, Path]:
    trusted = root / "trusted"
    rows = {name: trusted / name for name in (*INSTALLERS, "SHA256SUMS")}
    for name in ("release-trust.json", "immutable-release-preflight.json", "release-tag-protection.json"):
        rows[name] = root / name
    release_platforms = [*platforms]
    if {"darwin-arm64", "darwin-x64"}.issubset(platforms) and (root / "gpu" / UNIVERSAL_PLATFORM).is_dir():
        release_platforms.append(UNIVERSAL_PLATFORM)
    for platform in release_platforms:
        contract = publication_contract(version, platform)
        companions = publication_companions(version, platform)
        rows.update({name: root / "gpu" / platform / name for name in archives(version, platform)})
        for sidecar in sdk_assets(version, platform)[1:]:
            rows[sidecar] = root / "gpu" / platform / sidecar
        suffix = "" if platform == LEGACY_PLATFORM else f"-{platform}"
        if platform == UNIVERSAL_PLATFORM:
            rows["universal-assembly-verification.json"] = (
                root / "gpu" / platform / "universal-assembly-verification.json")
        names = ["sdk-verification"]
        if platform not in WEB_RELEASE_LEGS:  # Its one record also holds the producer's browser run.
            names.append("sdk-installed-validation")
        names.extend(kind.removeprefix("vellum-") + "-verification" for kind in companions)
        if contract["web_payload"]:
            names.append("web-payload")
        for name in names:
            local = name if name == "web-payload" else f"trusted-{name}"
            rows[f"{name}{suffix}.json"] = trusted_leg(root, platform) / f"{local}.json"
        for name in companions:
            rows[f"{name}{suffix}.sha256"] = trusted_leg(root, platform) / f"{name}.sha256"
    return rows


def checksum_line(path: Path) -> str:
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return f"{digest.hexdigest()}  {path.name}\n"


def write_checksums(root: Path, version: str, platforms: list[str]) -> None:
    lines = [checksum_line(root / "trusted" / name) for name in INSTALLERS]
    release_platforms = [*platforms]
    if {"darwin-arm64", "darwin-x64"}.issubset(platforms) and (root / "gpu" / UNIVERSAL_PLATFORM).is_dir():
        release_platforms.append(UNIVERSAL_PLATFORM)
    for platform in release_platforms:
        for name in sdk_assets(version, platform):
            lines.append(checksum_line(root / "gpu" / platform / name))
    (root / "trusted/SHA256SUMS").write_bytes("".join(sorted(lines)).encode("ascii"))


def read_json(path: Path) -> dict:
    """Read a receipt object, refusing a repeated member that a last-wins read would hide."""
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=reject_duplicates)
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return value


def view_audio_platform(platform: str) -> str:
    """The platform whose view-audio archive an SDK is checked against."""
    return platform if platform in DESKTOP_RELEASE_LEGS else LEGACY_PLATFORM


def view_audio_archive(root: Path) -> str:
    """The archive this job's own fetch verified, from its receipt: the name differs on Windows."""
    archive = Path(read_json(root / "pulp-view-audio-archive.json")["archive"])
    if archive.parent.resolve() != (root / "pulp-view-audio").resolve() or not archive.is_file():
        raise ValueError("the view-audio fetch receipt names no archive in this job's fetch directory")
    return archive.as_posix()


def materialize_release_pin(source: str, pin_root: Path, platforms: Iterable[str] = ()) -> None:
    """Copy the files that pin each platform's view-audio archive out of the release source."""
    from fetch_view_audio_archive import DESCRIPTOR_PATH, INDEX_PATH, descriptor_path, newest_receipt_path

    if not re.fullmatch(r"(?:[0-9a-f]{64}|[0-9a-f]{40})", source):
        raise ValueError("SOURCE_COMMIT is not a full commit")

    def copy(relative: str) -> None:
        result = subprocess.run(["git", "show", f"{source}:{relative}"], check=True, stdout=subprocess.PIPE)
        destination = pin_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(result.stdout)

    copy(INDEX_PATH)
    copy(newest_receipt_path(read_json(pin_root / INDEX_PATH)))
    copy(DESCRIPTOR_PATH)
    desktop = [platform for platform in dict.fromkeys(platforms) if platform in DESKTOP_RELEASE_LEGS]
    if not desktop:
        return
    from platform_closures import INDEX as RECORDS_INDEX, ROOT as RECORDS_ROOT

    copy(RECORDS_INDEX)
    for platform in desktop:
        record = f"{RECORDS_ROOT}/{platform}/record.json"
        if read_json(pin_root / RECORDS_INDEX).get("platforms", {}).get(platform) != record:
            raise ValueError(f"the release source has no {platform} closure record")
        copy(record)
        copy(descriptor_path(platform))


# The receipts the trusted validation job writes, by file name: the schema each
# must carry, and the key that holds the archive digest.
RECEIPTS = (("trusted-sdk-verification.json", "vellum.sdk-artifact-verification.v1", "sha256"),
            ("trusted-sdk-installed-validation.json", "vellum.installed-sdk-validation.v1",
             "artifact_sha256"))


# What install_linux_sdk_deps.sh records when it prepares the installed check: a
# hosted Linux runner has no GPU, so the release never claims a hardware readback.
LINUX_RENDERING = {"hardware_readback": "omitted", "requested_vulkan_driver": "lavapipe"}


# Matched to validate_installed_sdk.py's emitted checks; the fixture reads that producer independently.
INSTALLED_CHECKS = set("""checksum_and_payload_manifest runner_has_no_framework_checkout artifact_contamination_scan
clean_prefix_install transactional_exact_reinstall transactional_install_verification
transactional_uninstall_preserves_unrelated installed_artifact_identity installed_cli_identity
installed_tree_contamination_scan relocatable_cmake_package gpu_authoring_ui_payload native_backend_payload
installed_diagnose_gpu custom_component_abi installed_mirror_units installed_mirror_consumer
installed_mirror_phase6_debts_inert installed_mirror_single_skia_provider installed_rmlui_consumer
installed_rmlui_missing_package_refused sterile_consumer_configure sterile_consumer_build
sterile_consumer_test project_created_by_installed_cli installed_blank_template_selected
project_lock_matches_sdk project_lock_pins_artifact_sha installed_cli_doctor installed_cli_import
installed_cli_reimport active_reimport_revision authored_behavior_survives_reimport
installed_cli_pulp_zip_create_from installed_imported_template_selected installed_pulp_zip_snapshot
native_capability_claim_consistent installed_native_build installed_native_finite_run
installed_native_scenario installed_phase3_unchanged_scenario installed_imported_design_bundle
installed_native_capture installed_native_montage installed_native_package web_backend_payload
installed_web_build installed_web_real_chrome_scenario installed_web_run_instructions
installed_web_reproducible_package installed_web_exact_wasm installed_sdk_local_node
installed_web_same_source_imported_behavior installed_phase3_browser_scenario installed_custom_cpp_component
installed_cpp_component_template_selected""".split())
# A GPU + mirror SDK has no native application to drive, so its installed
# validation is a receipt of its own: sdk_installed_consumer.py emits these checks.
GPU_MIRROR_SCHEMA = "vellum.installed-gpu-mirror-sdk-validation.v1"
GPU_MIRROR_CHECKS = set("""checksum_and_payload_manifest artifact_contamination_scan extracted_without_activation
installed_gpu_package relocatable_cmake_package sterile_consumer_configure sterile_consumer_build
sterile_consumer_test installed_mirror_consumer installed_mirror_phase6_debts_inert
installed_mirror_single_skia_provider""".split())
INTEL_GPU_MIRROR_CHECKS = GPU_MIRROR_CHECKS | {"installed_x64_binaries", "installed_cli_identity"}
PROBED_GPU_MIRROR_CHECKS = GPU_MIRROR_CHECKS | {"installed_diagnose_gpu"}
# A mobile SDK's consumers are linked but not run, and its receipt says so.
LINKED_GPU_MIRROR_CHECKS = (GPU_MIRROR_CHECKS - {"sterile_consumer_test", "installed_mirror_consumer"}
                            | {"installed_mirror_consumer_linked"})
IOS_GPU_MIRROR_CHECKS = LINKED_GPU_MIRROR_CHECKS | {
    "installed_app_and_extension_linked", "installed_second_skia_refused", "other_ios_sdk_refused"}
ANDROID_GPU_MIRROR_CHECKS = LINKED_GPU_MIRROR_CHECKS | {
    "installed_android_app_linked", "installed_android_runtime_dependencies_available"}
NATIVE_RELEASE_COMMANDS = ("build", "run", "test", "capture", "package")
INERT_CHECKS = set("""no-widgets-gate-definition no-audio-headers no-audio-symbols
name-only-forward-declarations no-pulp-kept-references plugin-view-host-exports""".split())


def success_checks(value: object, required: set[str]) -> bool:
    return isinstance(value, dict) and set(value) == required and all(v is True for v in value.values())


def nonempty_strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)


def positive_count(value: object) -> bool:
    return type(value) is int and value > 0


def check_mirror_evidence(evidence: object) -> None:
    if not isinstance(evidence, dict) or set(evidence) != {
        "compile_commands", "depfiles", "package_headers", "view_headers_in_package", "images",
        "view_audio_floor_symbols",
    }:
        raise ValueError("SDK mirror inspection evidence fields differ")
    if (not all(positive_count(evidence[key]) for key in (
            "compile_commands", "depfiles", "package_headers", "view_audio_floor_symbols"))
            or evidence["depfiles"] < evidence["compile_commands"]
            or type(evidence["view_headers_in_package"]) is not int
            or not 0 <= evidence["view_headers_in_package"] <= evidence["package_headers"]):
        raise ValueError("SDK mirror inspection counts are inconsistent")
    images = evidence["images"]
    if (not isinstance(images, dict) or len(images) < 2
            or not all(isinstance(name, str) and name.strip() and Path(name).name == name and positive_count(count)
                       for name, count in images.items())):
        raise ValueError("SDK mirror inspection image names or counts are invalid")
    libraries = {name for name in images if any(Path(name).match(pattern) for pattern in LIBRARY_GLOBS)}
    if not 0 < len(libraries) < len(images):
        raise ValueError("SDK mirror inspection must cover the consumer and packaged libraries")


def check_mirror_debts(mirror: dict, proof: dict) -> None:
    includes = mirror["debt_probe_includes"]
    spellings = {header for headers in DEBT_SPELLINGS.values() for header in headers}
    evidence = proof["evidence"]
    if (not nonempty_strings(includes) or includes != sorted(set(includes))
            or not set(includes) <= spellings or len(includes) > evidence["view_headers_in_package"]):
        raise ValueError("SDK mirror debt probe includes are invalid")
    debts = proof["debts"]
    if not isinstance(debts, dict) or set(debts) != set(DEBTS):
        raise ValueError("SDK mirror header debt coverage differs")
    compiled_by = set()
    for key, debt in debts.items():
        if not isinstance(debt, dict) or set(debt) != {"header", "header_in_package", "compiled_by"}:
            raise ValueError(f"SDK mirror header debt fields differ for {key}")
        shipped = any(header in includes for header in DEBT_SPELLINGS[key])
        units = debt["compiled_by"]
        if (debt["header"] != DEBTS[key] or debt["header_in_package"] is not shipped
                or not nonempty_strings(units) or units != sorted(set(units))
                or bool(units) is not shipped):
            raise ValueError(f"SDK mirror header debt coverage is inconsistent for {key}")
        compiled_by.update(units)
    if len(compiled_by) > evidence["depfiles"]:
        raise ValueError("SDK mirror header debts name more translation units than inspected")

    definitions = NAME_DEBTS | REFERENCE_DEBTS
    debts = proof["name_debts"]
    if not isinstance(debts, dict) or set(debts) != set(definitions):
        raise ValueError("SDK mirror symbol debt coverage differs")
    for key, definition in definitions.items():
        debt = debts[key]
        if not isinstance(debt, dict) or set(debt) != set(definition) | {"matched", "symbols"}:
            raise ValueError(f"SDK mirror symbol debt fields differ for {key}")
        symbols = debt["symbols"]
        if (any(debt[field] != expected for field, expected in definition.items())
                or not nonempty_strings(symbols) or type(debt["matched"]) is not int
                or debt["matched"] != len(symbols) or (key in REFERENCE_DEBTS and symbols)):
            raise ValueError(f"SDK mirror symbol debt is inconsistent for {key}")
        for symbol in symbols:
            image, _, name = symbol.partition(": ")
            if image not in evidence["images"] or not re.search(definition["pattern"], name):
                raise ValueError(f"SDK mirror symbol debt lacks inspection evidence for {key}")


def gpu_mirror_checks(platform: str) -> set[str]:
    """The checks a GPU + mirror SDK's installed receipt must carry, no more and no fewer."""
    if platform in IOS_PLATFORMS:
        return IOS_GPU_MIRROR_CHECKS
    if platform in ANDROID_PLATFORMS:
        return ANDROID_GPU_MIRROR_CHECKS
    if platform.startswith(("linux-", "windows-")):
        return PROBED_GPU_MIRROR_CHECKS
    return INTEL_GPU_MIRROR_CHECKS if platform == "darwin-x64" else GPU_MIRROR_CHECKS


def linked_consumer_output(platform: str) -> str:
    """What the receipt records for a mirror consumer no build host can run."""
    return f"linked for {platform}, not run"


def check_mirror(mirror: object, platform: str) -> None:
    if not isinstance(mirror, dict) or set(mirror) != {
        "export_id", "origin_commit", "mirror_sha", "consumer_output", "consumer_ran",
        "two_providers_refused", "inertness", "debt_probe_includes",
    }:
        raise ValueError("SDK mirror receipt fields differ")
    output = mirror["consumer_output"]
    if platform in (*IOS_PLATFORMS, *ANDROID_PLATFORMS):
        consumer = mirror["consumer_ran"] is False and output == linked_consumer_output(platform)
    else:
        consumer = (mirror["consumer_ran"] is True and isinstance(output, str)
                    and output.startswith("mirror consumer: ok"))
    if (not consumer or mirror["two_providers_refused"] is not True
            or not isinstance(mirror["export_id"], str) or not mirror["export_id"].strip()
            or any(not isinstance(mirror[key], str) or not re.fullmatch(r"(?:[0-9a-f]{64}|[0-9a-f]{40})", mirror[key])
                   for key in ("origin_commit", "mirror_sha"))):
        raise ValueError("SDK mirror receipt has incomplete consumer evidence")
    proof = mirror["inertness"]
    if not isinstance(proof, dict) or set(proof) != {
        "schema", "inert", "export_id", "pulp_sha", "mirror_sha", "packaged_units",
        "debts", "name_debts", "symbol_rule", "checks", "evidence", "findings",
    }:
        raise ValueError("SDK mirror inertness proof fields differ")
    units, findings = proof["packaged_units"], proof["findings"]
    if (proof["schema"] != INERTNESS_SCHEMA or proof["inert"] is not True
            or proof["symbol_rule"] != "view_audio_symbol_floor"
            or not units or not nonempty_strings(units) or units != sorted(units)
            or not success_checks(proof["checks"], INERT_CHECKS)
            or not isinstance(findings, dict) or set(findings) != INERT_CHECKS
            or any(v != [] for k, v in findings.items() if k != "plugin-view-host-exports")
            or not nonempty_strings(findings["plugin-view-host-exports"])
            or not has_complete_plugin_view_host_exports(findings["plugin-view-host-exports"])
            or any(mirror[k] != proof[v] for k, v in (
                ("export_id", "export_id"), ("origin_commit", "pulp_sha"), ("mirror_sha", "mirror_sha")))):
        raise ValueError("SDK mirror receipt has incomplete inertness proof")
    check_mirror_evidence(proof["evidence"])
    check_mirror_debts(mirror, proof)


# Whether each target's SDK is the native application SDK (True) or the GPU +
# mirror SDK (False): sdk_target_profile.PROFILES, which a policy file may not
# import; cli/tests/test_gpu_mirror_validation.py holds the two equal.
APPLICATION_PROFILES = {
    "darwin-arm64": True,
    "darwin-universal": True,
    "darwin-x64": False,
    "linux-x64": False,
    "linux-arm64": False,
    "windows-x64": False,
    "windows-arm64": False,
    "ios-device-arm64": False,
    "ios-simulator-arm64": False,
    "android-arm64-v8a": False,
    "android-x86_64": False,
}


IOS_PLATFORMS = ("ios-device-arm64", "ios-simulator-arm64")
ANDROID_PLATFORMS = ("android-arm64-v8a", "android-x86_64")
SOURCE_WORKFLOW_NAME = "Locked macOS GPU proof"
TIMESTAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"
PLATFORM_RENDERER_DIGESTS = frozenset((*IOS_PLATFORMS, *ANDROID_PLATFORMS, *DESKTOP_RELEASE_LEGS))


def parse_timestamp(value: object) -> datetime:
    """Parse one GitHub UTC timestamp as an instant, including calendar validity."""
    if not isinstance(value, str) or not re.fullmatch(TIMESTAMP, value):
        raise ValueError("invalid UTC timestamp")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as error:
        raise ValueError("invalid UTC timestamp") from error


def validate_platform_pair(platforms: list[str]) -> None:
    """Require the device and simulator SDK legs whenever either is selected."""
    selected = set(platforms)
    if selected & set(IOS_PLATFORMS) and not set(IOS_PLATFORMS) <= selected:
        raise ValueError("release matrix must include both iOS SDK legs")


def application_profile(platform: str) -> bool:
    """Whether the platform's SDK is the native application SDK rather than the GPU + mirror SDK."""
    if platform not in APPLICATION_PROFILES:
        raise ValueError(f"no pinned-Skia SDK profile for target {platform!r}")
    return APPLICATION_PROFILES[platform]


def publication_contract(version: str, platform: str) -> dict[str, bool]:
    """Return the companion assets and web evidence this target publishes."""
    return {"companions": bool(publication_companions(version, platform)),
            "web_payload": platform == LEGACY_PLATFORM}


def installed_receipt_schema(platform: str) -> str:
    """The installed-validation receipt schema the platform's SDK profile produces."""
    return RECEIPTS[1][1] if application_profile(platform) else GPU_MIRROR_SCHEMA


def claimed_application_commands(claims: object) -> list[str]:
    """The native and web application commands the claims name, which a GPU + mirror SDK must not.

    The claims must have the producer's exact shape first: the macOS and web
    targets, each naming every release command as an explicit boolean.
    """
    targets = claims.get("targets") if isinstance(claims, dict) else None
    if not isinstance(targets, dict) or set(targets) != {"macos", "web"} or any(
            not isinstance(target, dict) or set(target) != {"commands"}
            or not isinstance(target["commands"], dict) or set(target["commands"]) != set(NATIVE_RELEASE_COMMANDS)
            or any(type(value) is not bool for value in target["commands"].values())
            for target in targets.values()):
        raise ValueError("SDK claims do not name every target command as a boolean")
    return sorted(f"targets.{name}.commands.{command}" for name in ("macos", "web")
                  for command, value in targets[name]["commands"].items() if value)


def assess_sdk(record: dict, schema: str, digest: str, version: str, platform: str, commit: str,
               artifact: dict | None = None) -> None:
    """Check the SDK producer's recorded evidence against the platform's SDK profile."""
    if not isinstance(record, dict):
        raise ValueError("SDK receipt is not an object")
    application = application_profile(platform)
    installed = schema != RECEIPTS[0][1]
    if installed and schema != installed_receipt_schema(platform):
        raise ValueError("SDK receipt schema differs from the platform's SDK profile")
    key = "artifact_sha256" if installed else "sha256"
    expected = {"schema": schema, "ok": True, "source_tree_clean": True, key: digest,
                "artifact": archives(version, platform)[0], "target": platform, "source_commit": commit,
                "framework_version": version, "cli_version": version}
    receipt = ({"checks", "mirror"} | ({"gpu_claims_required", "rmlui"} if application else set()) if installed
               else {"file_count", "contamination_free", "contamination_findings"})
    fields = set(expected) | {"claims"} | receipt
    if set(record) != fields:
        raise ValueError("SDK receipt fields differ from the producer")
    if record.get("framework_version") != version or record.get("cli_version") != version:
        raise ValueError("SDK receipt version differs from the release")
    if any(type(record.get(k)) is not type(v) or record[k] != v for k, v in expected.items()):
        raise ValueError("SDK receipt differs from the release")
    claims = record.get("claims")
    commands = claims
    for member in ("targets", "macos", "commands"):
        commands = commands.get(member, {}) if isinstance(commands, dict) else {}
    commands = commands if isinstance(commands, dict) else {}
    if not isinstance(claims, dict) or claims.get("gpu_renderer") is not True or (
        any(commands.get(k) is not True for k in NATIVE_RELEASE_COMMANDS) if application
        else claimed_application_commands(claims)
    ):
        raise ValueError("SDK receipt lacks the required target profile")
    if installed:
        if artifact is None or json.dumps(claims, sort_keys=True, allow_nan=False) != json.dumps(
            artifact.get("claims"), sort_keys=True, allow_nan=False
        ):
            raise ValueError("SDK receipt claims differ from the verified artifact")
        check_mirror(record["mirror"], platform)
        if not application:
            if not success_checks(record.get("checks"), gpu_mirror_checks(platform)):
                raise ValueError("SDK receipt has incomplete installed checks")
            return
        rmlui = record["rmlui"]
        if (record.get("gpu_claims_required") is not True or not success_checks(record.get("checks"), INSTALLED_CHECKS)
                or not isinstance(rmlui, dict) or rmlui.get("consumer_ran") is not True
                or rmlui.get("missing_package_refused") is not True
                or not isinstance(rmlui.get("consumer_output"), str)
                or not rmlui["consumer_output"].startswith("installed VellumRmlUi soft render ok")):
            raise ValueError("SDK receipt has incomplete installed checks")
    elif (record.get("contamination_free") is not True or record.get("contamination_findings") != []
          or type(record.get("file_count")) is not int or record["file_count"] <= 0):
        raise ValueError("SDK receipt has incomplete artifact checks")


def archived_debt_includes(installed_paths: list[PurePosixPath]) -> list[str]:
    """The debt header spellings the archive ships, by the producer's path rules."""
    shipped = set()
    for debt, spellings in DEBT_SPELLINGS.items():
        name = PurePosixPath(DEBTS[debt]).name
        for path in installed_paths:
            if path.name == name:
                shipped.update(header for header in spellings if path.as_posix().endswith(f"/include/{header}"))
    return sorted(shipped)


def check_mirror_install(mirror: dict, archive: tarfile.TarFile, export_path: Path, platform: str) -> None:
    proof = mirror["inertness"]
    export = read_json(export_path)
    units = sorted(unit["name"] for unit in export["units"])
    if (proof["packaged_units"] != units or any(proof[key] != export[key] for key in
            ("export_id", "pulp_sha", "mirror_sha"))):
        raise ValueError("SDK mirror export identity or units differ from the release source")

    installed_paths = [PurePosixPath(member.name) for member in archive.getmembers() if member.isfile()]
    if mirror["debt_probe_includes"] != archived_debt_includes(installed_paths):
        raise ValueError("SDK mirror debt probe includes differ from the debt headers the archive ships")
    mirror = PurePosixPath("sdk/mirror")
    receipts = [path for path in installed_paths
                if path.parent == mirror / "share/provenance" and path.suffix == ".json"]
    if receipts != [mirror / "share/provenance" / export_path.name]:
        raise ValueError("SDK archive mirror export receipt coverage differs")
    expected = export_path.read_bytes()
    with archive.extractfile(receipts[0].as_posix()) as stream:
        if stream.read(len(expected) + 1) != expected:
            raise ValueError("SDK archive mirror export receipt differs from the release source")

    manifest_path = PurePosixPath("sdk") / RUNTIME_IMAGES_MANIFEST
    manifest = None
    if manifest_path in installed_paths:
        with archive.extractfile(manifest_path.as_posix()) as stream:
            manifest = stream.read()
        json.loads(manifest, object_pairs_hook=reject_duplicates)
    images = {PurePosixPath("sdk") / name for name in runtime_images(manifest, platform).values()}
    # verify_mirror_inertness.py inspects an iOS SDK's libraries at any depth.
    libraries = {path for path in installed_paths if any(path.match(pattern) for pattern in LIBRARY_GLOBS)
                 and (path.parent == mirror / "lib"
                      or platform in IOS_PLATFORMS and path.is_relative_to("sdk"))}
    windows = platform.startswith("windows-")
    if windows:
        libraries.update(path for path in installed_paths if path.parent == mirror / "bin"
                         and path.suffix.lower() == ".dll")
    image_paths = libraries | images
    consumer = "vellum-mirror-consumer.exe" if windows else "vellum-mirror-consumer"
    expected_images = {path.name for path in image_paths} | {consumer}
    distinct = {name.lower() for name in expected_images} if windows else expected_images
    if len(distinct) != len(image_paths) + 1:
        raise ValueError("SDK mirror inspection has duplicate image basenames")
    if not images.issubset(installed_paths) or set(proof["evidence"]["images"]) != expected_images:
        raise ValueError("SDK mirror inspection images differ from the installed package and consumer")


def check_view_audio_receipt(record: dict, descriptor: dict, descriptor_sha256: str,
                             output_dir: Path | None, platform: str) -> None:
    from fetch_view_audio_archive import fetch_receipt

    archive = record.get("archive")
    if not isinstance(archive, str):
        raise ValueError("view-audio fetch receipt has no archive path")
    # A receipt written on Windows names a drive path, which the finalizer on
    # Linux must read by the rules of the runner that wrote it.
    flavour = PureWindowsPath if platform.startswith("windows-") else Path
    parent = flavour(archive).parent
    if (not parent.is_absolute() or ".." in parent.parts or parent.name != "pulp-view-audio"
            or (output_dir is not None and parent != flavour(output_dir.resolve()))):
        raise ValueError("view-audio fetch receipt names an unexpected output directory")
    expected = fetch_receipt(descriptor, descriptor_sha256, parent)
    if set(record) != set(expected) or any(type(record[key]) is not type(value) or record[key] != value
                                          for key, value in expected.items()):
        raise ValueError("view-audio fetch receipt differs from the release source descriptor")


def verify_sdk_receipts(trusted: Path, version: str, platform: str, commit: str, digest: str,
                        archive: tarfile.TarFile, pin_root: Path, *, source_fetch_receipt: Path,
                        view_audio_dir: Path | None = None) -> None:
    from fetch_view_audio_archive import INDEX_PATH, Mismatch, Unusable, check_descriptor, newest_receipt_path

    artifact_name, artifact_schema, _ = RECEIPTS[0]
    installed_name, installed_schema = RECEIPTS[1][0], installed_receipt_schema(platform)
    artifact = read_json(trusted / artifact_name)
    assess_sdk(artifact, artifact_schema, digest, version, platform, commit)
    if platform.startswith("linux-") and read_json(trusted / "trusted-installed-rendering.json") != LINUX_RENDERING:
        raise ValueError(f"{platform} was not validated on the software Vulkan driver")
    installed = read_json(trusted / installed_name)
    assess_sdk(installed, installed_schema, digest, version, platform, commit, artifact)
    try:
        descriptor, descriptor_sha256 = check_descriptor(pin_root, PULP_REPOSITORY, view_audio_platform(platform))
        check_view_audio_receipt(read_json(trusted / "pulp-view-audio-archive.json"),
                                 descriptor, descriptor_sha256, view_audio_dir, platform)
        if platform != "darwin-x64":
            check_view_audio_receipt(read_json(source_fetch_receipt), descriptor, descriptor_sha256,
                                     None, platform)
        # A desktop archive is pinned to its closure record; the mirror's identity is
        # the export receipt's on every platform.
        export = (newest_receipt_path(read_json(pin_root / INDEX_PATH)) if platform in DESKTOP_RELEASE_LEGS
                  else descriptor["export_receipt"])
        check_mirror_install(installed["mirror"], archive, pin_root / export, platform)
    except (InstallError, Mismatch, Unusable) as error:
        raise ValueError(str(error)) from error


# Everything in the browser SDK outside web/, whose files web/manifest.json lists.
WEB_SDK_FILES = frozenset((
    "LICENSE.md", "NOTICE.md", "DEPENDENCIES.md", "README.md",
    *(f"example/{name}" for name in ("CMakeLists.txt", "editor.cpp", "index.html")),
    *(f"licenses/{name}.txt" for name in ("choc", "compiler-rt", "emscripten", "libcxx", "libcxxabi", "musl",
                                          "nanosvg", "nanosvgrast", "yoga")),
))
WEB_PAYLOAD_FILES = frozenset((
    "browser_component_adapter.cpp", "check_wasm_no_engine.py", "index.html", "style.css", "text_semantics.js",
    "vellum_host.js", "vellum_web_core.js", "vellum_web_core.wasm",
))
# The producer's browser run of the installed example: the pinned Chrome, and
# all three checks of the page with no failure line before them.
WEB_BROWSER = {"schema": "vellum.browser-runtime-provenance.v1", "product": "Google Chrome",
               "version": "151.0.7922.47", "requested_version": "151.0.7922.47",
               "source_action": "browser-actions/setup-chrome@2e1d749697dd1612b833dba4a722266286fbefcd"}
WEB_BROWSER_RESULT = "index.html?test: 3 checks\n"


def same_json(left: object, right: object) -> bool:
    """Whether two values are the same JSON, where Python's == takes 1, 1.0 and true for equal."""
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)


def web_renderer(source: str) -> dict:
    """The renderer lock's WebAssembly row at the release source."""
    if not re.fullmatch(r"(?:[0-9a-f]{64}|[0-9a-f]{40})", source):
        raise ValueError("the release source is not a full commit")
    lock = json.loads(subprocess.check_output(["git", "show", f"{source}:gpu-runtime/renderer-lock.json"]),
                      object_pairs_hook=reject_duplicates)
    row = lock["platforms"]["wasm32"]
    if not isinstance(row["archives"], dict) or not all(
            isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
            for digest in (row["sha256"], *(row["archives"].get(name) for name in WEB_VIEW_SKIA_ARCHIVES))):
        raise ValueError("the renderer lock has no complete wasm32 row")
    return row


def verify_web_sdk(evidence: Path, version: str, platform: str, commit: str, renderer: dict) -> dict:
    """Check the producer's evidence folder against the release, reading the archive without running it."""
    archive = evidence / archives(version, platform)[0]
    expected = {archive.name, "SHA256SUMS", "web-sdk-build.json", "browser-provenance.json", "browser-result.txt"}
    if {path.name for path in evidence.iterdir()} != expected or any(
            path.is_symlink() or not path.is_file() for path in evidence.iterdir()):
        raise ValueError("web SDK evidence files differ")
    line = checksum_line(archive)
    if (evidence / "SHA256SUMS").read_bytes() != line.encode("ascii"):
        raise ValueError("web SDK checksum differs from the archive")

    files = {}
    with tarfile.open(archive, "r:gz") as package:
        members = package.getmembers()
        safe_archive_members([member.name for member in members])
        if any(not (member.isfile() or member.isdir()) for member in members):
            raise ValueError("web SDK archive holds more than files and folders")
        for member in members:
            if member.isfile():
                with package.extractfile(member) as stream:
                    files[member.name] = stream.read()
    payload = {name.removeprefix("web/"): data for name, data in files.items() if name.startswith("web/")}
    if {name for name in files if not name.startswith("web/")} != WEB_SDK_FILES or not all(
            files[name].strip() for name in WEB_SDK_FILES):
        raise ValueError("web SDK license, document or example files differ")

    manifest = json.loads(payload.pop("manifest.json", b"null"), object_pairs_hook=reject_duplicates)
    records = {name: {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)} for name, data in payload.items()}
    view = {name: record for name, record in records.items() if name.startswith("view/")}
    top = {name: record for name, record in records.items() if name not in view}
    if (not isinstance(manifest, dict)
            or set(manifest) != {"schema", "source_commit", "compiler", "backend", "files", "view"}
            or manifest["schema"] != "vellum.web-payload.v1" or manifest["source_commit"] != commit
            or manifest["backend"] != "wasm-shared-cpp-core+canvas2d-shell"
            or not isinstance(manifest["compiler"], str) or not manifest["compiler"].strip()):
        raise ValueError("web SDK manifest differs from the release")
    if set(top) != WEB_PAYLOAD_FILES or not same_json([manifest["files"], manifest["view"]], [top, view]):
        raise ValueError("web SDK files differ from its manifest")
    if problem := web_view_problem(set(view), payload.get(WEB_VIEW_INVENTORY, b"")) if view else "no files":
        raise ValueError(f"web SDK View library: {problem}")
    for name in sorted(WEB_VIEW_SKIA_ARCHIVES):
        if view[f"view/lib/{name}"]["sha256"] != renderer["archives"][name]:
            raise ValueError(f"web SDK Skia archive differs from the renderer lock: {name}")

    build = {"source_commit": commit, "renderer_sha256": renderer["sha256"], "archive": archive.name,
             "archive_sha256": line.split()[0], "archive_bytes": archive.stat().st_size,
             "content_bytes": sum(map(len, files.values())), "core_wasm_bytes": len(payload["vellum_web_core.wasm"])}
    if not same_json(read_json(evidence / "web-sdk-build.json"), build):
        raise ValueError("web SDK build receipt differs from the archive or the release")
    browser = read_json(evidence / "browser-provenance.json")
    executable = browser.get("executable_sha256")
    if (not isinstance(executable, str) or not re.fullmatch(r"[0-9a-f]{64}", executable)
            or not same_json(browser, {**WEB_BROWSER, "executable_sha256": executable})):
        raise ValueError("web SDK browser is not the pinned Chrome")
    if (evidence / "browser-result.txt").read_bytes() != WEB_BROWSER_RESULT.encode("ascii"):
        raise ValueError("web SDK browser run did not pass its three checks")
    return {"schema": "vellum.web-sdk-verification.v1", "ok": True, "target": platform, "framework_version": version,
            "build": build, "browser": browser, "browser_checks": 3, "file_count": len(files)}


def verify_sdk(root: Path, version: str, platform: str, commit: str) -> None:
    gpu = root / "gpu" / platform
    trusted = trusted_leg(root, platform)
    if platform in WEB_RELEASE_LEGS:
        record = verify_web_sdk(gpu, version, platform, commit, web_renderer(commit))
        if not same_json(read_json(trusted / RECEIPTS[0][0]), record):
            raise ValueError(f"{platform} verification differs from the validated one")
        return
    archive = gpu / archives(version, platform)[0]
    archive_line = checksum_line(archive)
    digest = archive_line.split()[0]
    lines = [archive_line]
    for name in INSTALLERS:
        line = checksum_line(root / "trusted" / name)
        if checksum_line(gpu / name) != line:
            raise ValueError(f"{platform} source installer differs: {name}")
        lines.append(line)
    for name in sdk_assets(version, platform)[1:]:
        sidecar = gpu / name
        lines.append(checksum_line(sidecar))
        verify_provider_sidecar_receipt(archive, sidecar, trusted)
    if (gpu / "SHA256SUMS").read_bytes() != "".join(sorted(lines)).encode("ascii"):
        raise ValueError(f"{platform} source checksums differ")

    evidence = None
    if publication_contract(version, platform)["web_payload"]:
        evidence = read_json(gpu / "web-payload.json")
        if set(evidence) != {"schema", "source_commit", "compiler", "backend", "files", "view", "output"}:
            raise ValueError("web payload evidence fields differ")
        if not isinstance(evidence["view"], dict) or not evidence["view"]:
            raise ValueError("web payload evidence has no View library")
        if evidence["source_commit"] != commit or not isinstance(evidence["output"], str):
            raise ValueError("web payload evidence source differs")
    with tarfile.open(archive, "r:gz") as handle:
        verify_sdk_receipts(trusted, version, platform, commit, digest, handle, root / "release-source-pin",
                            source_fetch_receipt=gpu / "pulp-view-audio-archive.json")
        if evidence is not None:
            matches = [member for member in handle.getmembers() if member.name == "web/manifest.json"]
            if len(matches) != 1 or not matches[0].isfile():
                raise ValueError("SDK archive web manifest coverage differs")
            with handle.extractfile(matches[0]) as stream:
                manifest = json.loads(stream.read().decode("utf-8"), object_pairs_hook=reject_duplicates)
            staged = {key: evidence[key] for key in evidence if key != "output"}
            if json.dumps(staged, sort_keys=True, allow_nan=False) != json.dumps(
                manifest, sort_keys=True, allow_nan=False
            ):
                raise ValueError("published web payload evidence differs from SDK archive")
    if evidence is not None:
        (trusted / "web-payload.json").write_text(
            json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")


TRUST_SCHEMA = "vellum.release-trust.v1"
# The release signer both workflow verifier calls pin with --expected-principal
# and --expected-fingerprint; test_ci_runner_policy holds the workflow to these.
TRUST_PRINCIPAL = "vellum-release-ci"
TRUST_FINGERPRINT = "SHA256:yPC5V994gP+0WBk2haLnDFFr6b4pNRcWIB3GbBv34k8"
TRUST_BINDINGS = (("repository", "GITHUB_REPOSITORY"), ("tag", "RELEASE_TAG"),
                  ("source_commit", "SOURCE_COMMIT"), ("tag_object_sha", "VALIDATED_TAG_OBJECT_SHA"))
# The verifier's (scripts/verify_release_tag.py) complete record: every field,
# the constant sub-records it writes, and the signer evidence it adds.
TRUST_FIELDS = {
    "schema", "repository", "source_commit", "tag", "tag_object_sha", "tag_object_type",
    "peeled_commit", "trusted_release_signer", "github_actions_build_attestation",
    "github_immutable_release_attestation", "retained_controls",
}
TRUST_BUILD_ATTESTATION = {
    "status": "not-generated",
    "reason_code": "release-workflow-does-not-generate-build-attestations",
    "documentation": ("https://docs.github.com/en/code-security/getting-started/"
                      "github-security-features#artifact-attestations"),
}
TRUST_IMMUTABLE_ATTESTATION = {
    "status": "required",
    "documentation": ("https://docs.github.com/en/code-security/concepts/"
                      "supply-chain-security/immutable-releases"),
}
TRUST_CONTROLS = [
    "trusted-ssh-signed-annotated-tag-bound-to-source-commit",
    "remote-tag-object-rechecked-before-release-mutation",
    "same-run-byte-repeatability-bound-to-source-commit",
    "github-immutable-release-attestation",
    "github-release-asset-digests",
    "sha256sums",
    "sterile-installed-sdk-validation",
]


read_trust = read_json

def check_trust(trust: dict, source: str) -> None:
    """Accept only the verifier's complete record, bound to this release's coordinates."""
    if trust.get("schema") != TRUST_SCHEMA or set(trust) != TRUST_FIELDS:
        raise ValueError(f"{source} is not a complete {TRUST_SCHEMA} record")
    for field, variable in TRUST_BINDINGS:
        if trust[field] != os.environ[variable]:
            raise ValueError(f"{source} {field} differs from the validated release {variable}")
    if trust["peeled_commit"] != trust["source_commit"] or trust["tag_object_type"] != "tag":
        raise ValueError(f"{source} does not bind the annotated tag to the source commit")
    signer = trust["trusted_release_signer"]
    if (not isinstance(signer, dict) or set(signer) != {"principal", "ssh_fingerprint", "verification"}
            or signer["principal"] != TRUST_PRINCIPAL
            or signer["ssh_fingerprint"] != TRUST_FINGERPRINT
            or not isinstance(signer["verification"], str)
            or not re.search(
                rf'^Good "git" signature for {re.escape(TRUST_PRINCIPAL)} with \S+ key '
                rf'{re.escape(TRUST_FINGERPRINT)}$', signer["verification"], re.MULTILINE)):
        raise ValueError(f"{source} lacks verification by the pinned release signer")
    if (trust["github_actions_build_attestation"] != TRUST_BUILD_ATTESTATION
            or trust["github_immutable_release_attestation"] != TRUST_IMMUTABLE_ATTESTATION
            or trust["retained_controls"] != TRUST_CONTROLS):
        raise ValueError(f"{source} differs from the verifier's retained controls")


def bind_trust(root: Path, platforms: list[str]) -> None:
    path = root / "release-trust.json"
    trust = read_trust(path)
    check_trust(trust, "release trust")
    for platform in platforms:
        leg_trust = read_trust(trusted_leg(root, platform) / "validation-release-trust.json")
        check_trust(leg_trust, f"{platform} release trust")
        if leg_trust != trust:
            raise ValueError(f"{platform} trust differs from the verified release tag")
    if platforms == [LEGACY_PLATFORM]:
        # A Darwin-only release keeps the verifier's bytes: a replay against the
        # release the previous finalizer published compares this file's digest
        # with the immutable asset, so rewriting it would make that differ.
        return
    path.write_text(json.dumps({**trust, "platforms": platforms}, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def producer_job(platform: str) -> str:
    """The job that builds a platform's SDK."""
    return {
        "darwin-x64": "sdk-intel-release",
        "ios-device-arm64": "sdk-ios-device-release",
        "ios-simulator-arm64": "sdk-ios-simulator-release",
        "android-arm64-v8a": "sdk-android-release",
        "android-x86_64": "sdk-android-release",
        **{name: desktop_job(name) for name in PRODUCER_LEGS},
    }.get(platform, "gpu-macos-arm64")


JOB_EVIDENCE = ("id", "run_id", "run_attempt", "head_sha", "workflow_name", "status", "conclusion", "labels",
                "runner_id", "runner_name", "created_at", "started_at", "completed_at")


def job_evidence(job: dict) -> str:
    """A job's evidence as JSON text, which keeps 1, 1.0 and true apart where Python's == does not."""
    return json.dumps([job.get(key) for key in JOB_EVIDENCE])


def producer_attempt(pages: object, platform: str, attempt: object, run_id: int, source: str,
                     root: Path | None = None) -> dict:
    """The job a listing shows for a platform's SDK in this attempt.

    A producer leg is also held to the hosted image the release source names.
    """
    desktop = platform in PRODUCER_LEGS
    try:
        job = attempt_job(pages, producer_job(platform), attempt, run_id, source,
                          DESKTOP_WORKFLOW_NAME if desktop else SOURCE_WORKFLOW_NAME)
        if desktop and job.get("labels") != [runner := desktop_runner(platform, source, root)]:
            raise ValueError(f"attempt {attempt} did not build on the hosted runner {runner}")
    except ValueError as error:
        raise ValueError(f"{platform}: {error}") from error
    return job


def attempt_job(pages: object, name: str, attempt: object, run_id: int, source: str, workflow: str) -> dict:
    """The one successful `name` job GitHub lists for this attempt of a producer run."""
    if (not isinstance(pages, list) or not all(
            isinstance(page, dict) and isinstance(page.get("jobs"), list)
            and all(isinstance(row, dict) for row in page["jobs"]) for page in pages)):
        raise ValueError(f"attempt {attempt} job listing is malformed")
    rows = [row for page in pages for row in page["jobs"] if row.get("name") == name]
    if len(rows) != 1:
        raise ValueError(f"attempt {attempt} does not list exactly one {name} job")
    job = rows[0]
    try:
        for key in ("created_at", "started_at", "completed_at"):
            parse_timestamp(job.get(key))
    except ValueError:
        invalid_times = True
    else:
        invalid_times = False
    if (any(not positive_count(job.get(key)) for key in ("id", "run_attempt", "run_id", "runner_id"))
            or job["run_attempt"] != attempt or job["run_id"] != run_id
            or job.get("head_sha") != source or job.get("workflow_name") != workflow
            or job.get("status") != "completed" or job.get("conclusion") != "success"
            or not isinstance(job.get("runner_name"), str) or not job["runner_name"]
            or invalid_times):
        raise ValueError(f"attempt {attempt} has no successful {name} job for the source run")
    return job


def newest_job(attempts: object, platform: str, run_id: int, source: str, root: Path | None = None) -> dict:
    """The job that last built a platform's SDK in this run, which must have succeeded.

    A partial rerun lists a job it did not run under a new id and attempt number.
    The copy is created after the original finished and keeps the original's
    times and runner. A job that ran is created before it starts. The newest
    attempt that ran the job decides, so a failure is never passed over for an
    older success. Attempts before it do not matter.
    """
    name = producer_job(platform)
    if not isinstance(attempts, list) or not attempts:
        raise ValueError(f"{platform}: the producer run lists no attempt")
    newer = None
    for attempt in range(len(attempts), 0, -1):
        job = producer_attempt(attempts[attempt - 1], platform, attempt, run_id, source, root)
        if newer is not None and (job["id"] == newer["id"] or any(
                job[key] != newer[key] for key in ("started_at", "completed_at", "runner_id", "runner_name"))):
            raise ValueError(f"{platform}: attempt {attempt + 1} copies a {name} job that attempt {attempt} does not list")
        created_at = parse_timestamp(job["created_at"])
        started_at = parse_timestamp(job["started_at"])
        completed_at = parse_timestamp(job["completed_at"])
        if created_at <= started_at <= completed_at:
            return job
        if created_at <= completed_at:
            raise ValueError(f"{platform}: attempt {attempt} does not show whether it ran {name}")
        newer = job
    raise ValueError(f"{platform}: no attempt ran {name}")


def run_attempts(repository: str, run: dict) -> list:
    """GitHub's job listing for every attempt of a run, oldest first."""
    count = run.get("run_attempt")
    if not positive_count(count) or count > 99:
        raise ValueError(f"run {run['id']} has an unexpected attempt number")
    return [gh_json("--paginate", "--slurp",
                    f"repos/{repository}/actions/runs/{run['id']}/attempts/{attempt}/jobs?per_page=100")
            for attempt in range(1, count + 1)]


def source_artifact(repository: str, run_id: int, name: str, job: dict) -> dict:
    """The listing row of the artifact that this run of a leg's job uploaded.

    A partial rerun leaves earlier attempts' artifacts in the run. They are
    allowed and never used. Any other artifact under the leg's name is refused.
    """
    pages = gh_json("--paginate", "--slurp", f"repos/{repository}/actions/runs/{run_id}/artifacts?per_page=100")
    if not isinstance(pages, list) or not all(
            isinstance(page, dict) and isinstance(page.get("artifacts"), list)
            and all(isinstance(row, dict) and isinstance(row.get("name"), str) for row in page["artifacts"])
            for page in pages):
        raise ValueError("invalid source artifact listing")
    attempt = job["run_attempt"]
    rows = [row for page in pages for row in page["artifacts"] if row["name"].startswith(name)]
    names = [row["name"] for row in rows]
    if name in names:
        raise ValueError(f"source artifact {name} has no attempt number: this tag predates attempt-numbered "
                         "artifacts, so this finalizer cannot release it; make a new tag")
    for found in names:
        match = re.fullmatch(rf"{re.escape(name)}-attempt-([1-9][0-9]?)", found)
        if match is None or int(match[1]) > attempt:
            raise ValueError(f"unexpected source artifact {found!r}: attempt {attempt} built this leg")
    wanted = f"{name}-attempt-{attempt}"
    if len(names) != len(set(names)) or wanted not in names:
        raise ValueError(f"expected exactly one source artifact {wanted}")
    row = rows[names.index(wanted)]
    try:
        created = parse_timestamp(row.get("created_at"))
        started = parse_timestamp(job.get("started_at"))
        completed = parse_timestamp(job.get("completed_at"))
    except ValueError:
        created = started = completed = None
    if created is None or not started <= created <= completed:
        raise ValueError(f"source artifact {wanted} was not uploaded while attempt {attempt} ran its job")
    return row


def verify_renderer_binding(root: Path, platform: str, source: str, lock_path: Path,
                            jobs_path: Path, attempts_path: Path, archive_path: Path, legacy_only: str) -> None:
    if legacy_only not in ("true", "false"):
        raise ValueError("legacy-only must be true or false")
    root, jobs_path = Path(root), Path(jobs_path)
    rows = list(root.rglob("renderer-binding.json"))
    if len(rows) != 1:
        if legacy_only == "true" and platform == "darwin-arm64" and len(rows) == 0:
            return  # positively identified legacy ARM release
        raise ValueError(f"{platform}: renderer binding is missing or duplicated")
    try:
        value = read_json(rows[0])
    except (OSError, ValueError) as error:
        raise ValueError(f"{platform}: renderer binding is not a strict receipt: {error}")
    pages = json.loads(jobs_path.read_text(), object_pairs_hook=reject_duplicates)
    jobs = [row for page in pages for row in page.get("jobs", [])]
    expected_name = producer_job(platform)
    matches = [row for row in jobs if row.get("name") == expected_name]
    expected_lock = hashlib.sha256(Path(lock_path).read_bytes()).hexdigest()
    if platform in PLATFORM_RENDERER_DIGESTS:
        # Platform-specific producers use their lock row, not the common archive.
        lock = read_json(Path(lock_path))
        platforms = lock.get("platforms")
        row = platforms.get(platform) if isinstance(platforms, dict) else None
        expected_archive = row.get("sha256") if isinstance(row, dict) else None
        if not isinstance(expected_archive, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_archive):
            raise ValueError(f"{platform}: renderer lock lacks a valid platform archive digest")
    else:
        expected_archive = hashlib.sha256(Path(archive_path).read_bytes()).hexdigest()
    if len(matches) != 1:
        raise ValueError(f"{platform}: renderer binding requires exactly one producer job")
    attempts = json.loads(Path(attempts_path).read_text(), object_pairs_hook=reject_duplicates)
    producer = newest_job(attempts, platform, producer_run_id(platform), str(source))
    current, latest = (producer_attempt(listing, platform, len(attempts), producer["run_id"], str(source))
                       for listing in (pages, attempts[-1]))
    if job_evidence(current) != job_evidence(latest):
        raise ValueError(f"{platform}: the attempt listings differ from the latest job listing")
    if (value.get("schema") != "vellum.renderer-leg-binding.v1"
            or value.get("platform") != platform
            or value.get("source_job") != expected_name
            or type(value.get("source_job_id")) is not int
            or value["source_job_id"] <= 0
            or value["source_job_id"] != producer.get("id")
            or type(value.get("source_run_attempt")) is not int
            or value["source_run_attempt"] < 1
            or value["source_run_attempt"] != producer.get("run_attempt")
            or type(value.get("source_run_id")) is not int
            or value["source_run_id"] <= 0
            or value["source_run_id"] != producer_run_id(platform)
            or value.get("source_commit") != str(source)
            or value.get("renderer_lock_sha256") != expected_lock
            or value.get("renderer_archive_sha256") != expected_archive):
        raise ValueError(f"{platform}: renderer binding does not match the tagged source")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("legs", "require-android", "publication-companions", "assets", "checksums", "verify-sdk", "bind-trust",
                                            "validate-web-sdk",
                                            "materialize-pin", "download-validation", "select-validation",
                                            "verify-renderer-binding", "download-source",
                                            "desktop-legs", "desktop-runner", "await-desktop-run", "verify-desktop-run",
                                            "view-audio-archive", "view-audio-platform"))
    parser.add_argument("--validated", action="store_true")
    parser.add_argument("--platform")
    parser.add_argument("--package", choices=("vellum-gpu-runtime", "vellum-rmlui-sdk"), default="vellum-gpu-runtime")
    parser.add_argument("--matrix")
    parser.add_argument("--legacy-only", choices=("true", "false"))
    parser.add_argument("--binding-root", type=Path)
    parser.add_argument("--source")
    parser.add_argument("--lock", type=Path)
    parser.add_argument("--jobs", type=Path)
    parser.add_argument("--attempts", type=Path)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "require-android":
            if args.matrix is None:
                raise ValueError("require-android needs --matrix")
            require_android_release_legs(args.matrix)
            return 0
        if args.command == "publication-companions":
            if args.platform is None:
                raise ValueError("publication-companions needs --platform")
            companions = publication_companions(os.environ["RELEASE_VERSION"], args.platform)
            # Bash compares the exact value on Windows, including any carriage return.
            print("true" if args.package in companions else "false", end="")
            return 0
        if args.command == "verify-renderer-binding":
            if any(value is None for value in (args.binding_root, args.platform, args.source,
                                               args.lock, args.jobs, args.attempts, args.archive, args.legacy_only)):
                raise ValueError("renderer binding verification requires all binding inputs")
            verify_renderer_binding(args.binding_root, args.platform, args.source,
                                    args.lock, args.jobs, args.attempts, args.archive, args.legacy_only)
            return 0
        if args.command == "materialize-pin":
            from fetch_view_audio_archive import Unusable

            try:
                pinned = [name for name, _ in legs(os.environ["RELEASE_MATRIX"])] if "RELEASE_MATRIX" in os.environ else []
                pinned += [os.environ["RELEASE_PLATFORM"]] if "RELEASE_PLATFORM" in os.environ else []
                materialize_release_pin(os.environ["SOURCE_COMMIT"],
                                        Path(os.environ["RUNNER_TEMP"]) / "release-source-pin", pinned)
            except Unusable as error:
                raise ValueError(str(error)) from error
            return 0
        if args.command == "view-audio-platform":
            sys.stdout.buffer.write(f"{view_audio_platform(os.environ['RELEASE_PLATFORM'])}\n".encode())
            return 0
        if args.command == "view-audio-archive":
            sys.stdout.buffer.write(f"{view_audio_archive(Path(os.environ['RUNNER_TEMP']))}\n".encode())
            return 0
        if args.command == "desktop-legs":
            if args.source is None:
                raise ValueError("desktop-legs needs --source")
            print(json.dumps([{"platform": platform, "source_artifact": artifact}
                              for platform, artifact in desktop_legs(args.source)], separators=(",", ":")))
            return 0
        if args.command == "desktop-runner":
            if args.source is None or args.platform is None:
                raise ValueError("desktop-runner needs --source and --platform")
            print(desktop_runner(args.platform, args.source))
            return 0
        matrix = legs(os.environ["RELEASE_MATRIX"])
        platforms = [platform for platform, _ in matrix]
        if args.command == "legs":
            for platform, artifact in matrix:
                print(platform, artifact)
            return 0
        if args.command in ("await-desktop-run", "verify-desktop-run"):
            if args.platform is not None and args.platform not in platforms:
                raise ValueError("desktop run platform is outside the release matrix")
            selected = selected_desktop_platforms([args.platform] if args.platform else platforms)
            if not selected:
                return 0
            coordinates = [os.environ[name] for name in ("GITHUB_REPOSITORY", "RELEASE_TAG", "SOURCE_COMMIT")]
            if args.command == "await-desktop-run":
                print(await_desktop_run(*coordinates))
            else:
                verify_desktop_run(Path(os.environ["RUNNER_TEMP"]), *coordinates, selected)
            return 0
        root = Path(os.environ["RUNNER_TEMP"])
        if args.command == "bind-trust":
            bind_trust(root, platforms)
            return 0
        if args.command == "download-source":
            if args.platform not in platforms:
                raise ValueError("source download platform is outside the release matrix")
            repository, run_id = os.environ["GITHUB_REPOSITORY"], producer_run_id(args.platform)
            run = gh_json(f"repos/{repository}/actions/runs/{run_id}")
            if not isinstance(run, dict) or run.get("id") != run_id:
                raise ValueError(f"GitHub did not return run {run_id}")
            job = newest_job(run_attempts(repository, run), args.platform, run_id, os.environ["SOURCE_COMMIT"])
            row = source_artifact(repository, run_id, dict(matrix)[args.platform], job)
            download_source(root, repository, run_id, row["name"], args.platform, validated=args.validated,
                            selected=row)
            if not args.validated:
                # The next step's name shows both; release_dry_run.judge reads it there. The attempt is the one that
                # built this SDK, not the run's newest, which a rerun of another leg raises.
                with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                    output.write(f"run-id={run_id}\nrun-attempt={job['run_attempt']}\n")
            return 0
        if args.command == "download-validation":
            download_validation(root, platforms, os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"])
            return 0
        if args.command == "select-validation":
            for platform, attempt in select_validation(root, platforms, int(os.environ["RUN_ATTEMPT"])).items():
                print(f"{platform} validation bundle: attempt {attempt}")
            return 0
        version = os.environ["RELEASE_VERSION"]
        if args.command == "assets":
            for name, path in asset_rows(root, version, platforms).items():
                print(f"{name}={path}")
        elif args.command == "checksums":
            write_checksums(root, version, platforms)
        elif args.command == "validate-web-sdk":
            if args.platform not in platforms or args.platform not in WEB_RELEASE_LEGS:
                raise ValueError("not a web leg of the release matrix")
            commit = os.environ["SOURCE_COMMIT"]
            record = verify_web_sdk(root / "gpu", version, args.platform, commit, web_renderer(commit))
            (root / RECEIPTS[0][0]).write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
        else:
            if args.platform not in platforms and not (args.platform == UNIVERSAL_PLATFORM
                    and {"darwin-arm64", "darwin-x64"}.issubset(platforms)):
                raise ValueError("SDK verification platform is outside the release matrix")
            verify_sdk(root, version, args.platform, os.environ["SOURCE_COMMIT"])
    except (KeyError, OSError, TypeError, ValueError,
            subprocess.CalledProcessError, tarfile.TarError, BadZipFile) as error:
        print(f"sdk-release-matrix: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
