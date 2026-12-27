#!/usr/bin/env python3
"""Evidence for the non-macOS rows of gpu-runtime/renderer-lock.json.

The macOS row is checked against provenance/third-party-lock.json and
provenance/renderer-attestation.json. Every other row is a build input too, so
it is checked against a pinned record of what skia-builder published for the
release the row names, field by field:

  offline   check_rows() compares each non-macOS row with
            provenance/renderer-platform-evidence.json. It needs no network, so
            the gate and ctest can run it. A row whose digest, archive digest,
            archive_root, asset, configuration, release or builder commit
            differs from the evidence is refused, and so is a row without
            evidence or evidence without a row.
  derive    `derive` rebuilds that evidence from the release itself: the
            release's build-provenance statement names every asset and legal
            manifest by digest and the builder commit; each legal manifest,
            checked against that digest, lists the static libraries and their
            digests.
  verify    `verify` derives the evidence again, refuses any difference from
            the committed file, and verifies each separate attestation with
            Sigstore. It needs network access and `gh`, and is not part of the
            offline gates; run it when evidence or a row changes.

The offline check cannot tell a signed digest from an edited one, so the
signature is checked by `verify`: for every platform selected explicitly it
runs `gh attestation verify`, pinned to the builder's repository, workflow,
ref and commit by tools/provenance/verify_renderer_dependency.py, for the ZIP
and legal manifest against that platform's bundle. Android, Linux ARM64 and
WASM use the release's shared bundle. WASM also verifies its emsdk receipt.
With no platform selection, `verify` checks the separate iOS bundles and WASM.
iOS derivation also verifies the complete ZIP and legal inventory before selecting a
supported archive root. Derive and verify cover every platform; repeat --platform to select some.
Derivation never changes lock rows.

Usage:
  renderer_platform_evidence.py derive --release chrome/m158-attested.2 --out <file>
  renderer_platform_evidence.py verify --release chrome/m158-attested.2 [--evidence <file>]
                                   [--expected-digest <sha256>] --platform <platform>
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Protocol

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "scripts"))  # Keep sibling imports available under python -I.
EVIDENCE = "provenance/renderer-platform-evidence.json"
SCHEMA = "gpu-runtime.renderer-platform-evidence.v1"
PLATFORM_FILE = "cmake/VellumSkiaDawnPlatform.cmake"
MACOS = "macos-arm64"
HEX_64 = re.compile(r"[0-9a-f]{64}")


def is_digest(value: object) -> bool:
    """A SHA-256 string; a JSON number of 64 digits is not one."""
    return isinstance(value, str) and HEX_64.fullmatch(value) is not None
HEX_40 = re.compile(r"(?:[0-9a-f]{64}|[0-9a-f]{40})")
EMSDK_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
ATTESTED = re.compile(r"chrome/m[0-9]+-attested\.[0-9]+")
BUILD_WORKFLOW = ".github/workflows/build-skia.yml"
# The skia-builder asset each lock key is published as. A row naming another
# platform's asset (swapped rows) differs from this table.
PLATFORM_ASSETS = {
    "ios-device-arm64": "skia-build-ios-device-arm64-gpu-release.zip",
    "ios-simulator-arm64": "skia-build-ios-simulator-arm64-x86_64-gpu-release.zip",
    "linux-x64": "skia-build-linux-x64-gpu-release.zip",
    "linux-arm64": "skia-build-linux-arm64-gpu-release.zip",
    "windows-x64": "skia-build-win-x64-gpu-release.zip",
    "windows-arm64": "skia-build-win-arm64-gpu-release.zip",
    "android-arm64-v8a": "skia-build-android-arm64-v8a-gpu-release.zip",
    "android-x86_64": "skia-build-android-x86_64-gpu-release.zip",
    "wasm32": "skia-build-wasm-wasm32-gpu-release.zip",
    "wasm32-simd": "skia-build-wasm-wasm32-gpu-simd-release.zip",
}

WASM_PLATFORMS = frozenset({"wasm32", "wasm32-simd"})
TOOLCHAIN_PLATFORMS = WASM_PLATFORMS

# A release may carry a separate iOS statement. All other platforms share one.
SEPARATE_ATTESTATION_PLATFORMS = frozenset({"ios-device-arm64", "ios-simulator-arm64"})
SHARED_ATTESTATION_PLATFORMS = frozenset({
    "android-arm64-v8a", "android-x86_64", "linux-arm64", "linux-x64", "windows-arm64",
    "windows-x64"}) | WASM_PLATFORMS


def platform_keys(root: Path) -> set[str]:
    """The keys cmake/VellumSkiaDawnPlatform.cmake can select."""
    text = (root / PLATFORM_FILE).read_text(encoding="utf-8")
    return set(re.findall(r'set\(_(?:ios_)?key "([a-z0-9_-]+)"\)', text))


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- offline check

def check_evidence_shape(evidence: object, problems: list[str]) -> dict | None:
    label = EVIDENCE
    if not isinstance(evidence, dict) or evidence.get("schema") != SCHEMA:
        problems.append(f"{label}: schema is not {SCHEMA}")
        return None
    release = evidence.get("release")
    if not isinstance(release, str) or not ATTESTED.fullmatch(release):
        problems.append(f"{label}: release is not chrome/mNNN-attested.N")
    builder = evidence.get("builder")
    if not isinstance(builder, dict) or not isinstance(builder.get("commit"), str) \
            or not HEX_40.fullmatch(builder["commit"]):
        problems.append(f"{label}: builder.commit is not a 40-character commit")
    attestation = evidence.get("attestation")
    if not isinstance(attestation, dict) or not is_digest(attestation.get("sha256")):
        problems.append(f"{label}: attestation digest is missing or malformed")
    if not isinstance(evidence.get("platforms"), dict):
        problems.append(f"{label}: platforms is not an object")
        return None
    return evidence


def check_evidence_record(key: str, record: object, problems: list[str]) -> None:
    label = f"{EVIDENCE}: {key}"
    if not isinstance(record, dict):
        problems.append(f"{label} is not an object")
        return
    if record.get("asset") != PLATFORM_ASSETS.get(key):
        problems.append(f"{label} asset is {record.get('asset')!r}, "
                        f"expected {PLATFORM_ASSETS.get(key)!r}")
    if not is_digest(record.get("sha256")):
        problems.append(f"{label} asset digest is missing or malformed")
    attestation = record.get("attestation")
    if key not in SEPARATE_ATTESTATION_PLATFORMS:
        if "attestation" in record:
            problems.append(f"{label} must use the release's shared attestation")
    elif not isinstance(attestation, dict) or set(attestation) != {"sha256"} \
            or not is_digest(attestation["sha256"]):
        problems.append(f"{label} attestation digest is missing or malformed")
    manifest = record.get("legal_manifest")
    stem = str(record.get("asset", "")).removesuffix(".zip")
    if not isinstance(manifest, dict) or not is_digest(manifest.get("sha256")) \
            or manifest.get("name") != f"{stem}.legal-manifest.sha256-{manifest.get('sha256')}.json":
        problems.append(f"{label} legal manifest name does not carry its own digest")
    toolchain = record.get("toolchain_manifest")
    if key in TOOLCHAIN_PLATFORMS:
        if not isinstance(toolchain, dict) or not is_digest(toolchain.get("sha256")) \
                or toolchain.get("name") != f"{stem}.emsdk-toolchain.sha256-{toolchain.get('sha256')}.json":
            problems.append(f"{label} emsdk toolchain manifest name does not carry its own digest")
        elif not EMSDK_VERSION.fullmatch(str(toolchain.get("emscripten_version"))):
            problems.append(f"{label} emsdk toolchain version is missing or malformed")
    elif "toolchain_manifest" in record and key not in WASM_PLATFORMS:
        problems.append(f"{label} must not declare an emsdk toolchain manifest")
    if record.get("configuration") != "Release":
        problems.append(f"{label} configuration is {record.get('configuration')!r}, not Release")
    root = record.get("archive_root")
    if not isinstance(root, str) or not re.fullmatch(r"build/[A-Za-z0-9_./-]+", root) or ".." in root:
        problems.append(f"{label} archive_root is not a build/ relative path")
    archives = record.get("archives")
    if not isinstance(archives, dict) or not archives or not all(
            is_digest(value) for value in archives.values()):
        problems.append(f"{label} archives are missing or malformed")


def check_rows(lock: dict, evidence_text: str | None, keys: set[str], lock_path: str,
               problems: list[str]) -> None:
    """Compare every non-macOS row of `lock` with the pinned evidence."""
    platforms = lock.get("platforms") or {}
    rows = {key: row for key, row in platforms.items() if key != MACOS}
    for key in sorted(rows):
        if key not in keys:
            problems.append(f"{lock_path}: platform {key} is not one cmake/VellumSkiaDawnPlatform.cmake selects")
        elif key not in PLATFORM_ASSETS:
            problems.append(f"{lock_path}: platform {key} has no known skia-builder asset")
    roots: dict[str, str] = {}
    for key, row in sorted(rows.items()):
        if not isinstance(row, dict):
            continue
        if row.get("configuration") != "Release":
            problems.append(f"{lock_path}: {key} configuration is {row.get('configuration')!r}, "
                            "not Release")
        root = row.get("archive_root")
        if isinstance(root, str):
            if root in roots:
                problems.append(f"{lock_path}: {key} archive_root {root} repeats {roots[root]}")
            else:
                roots[root] = key
        expected_asset = PLATFORM_ASSETS.get(key)
        if expected_asset and row.get("asset") != expected_asset:
            problems.append(f"{lock_path}: {key} asset is {row.get('asset')!r}, "
                            f"skia-builder publishes {expected_asset!r} for it")
    if not rows and evidence_text is None:
        return
    if evidence_text is None:
        problems.append(f"{EVIDENCE}: missing, so the non-macOS rows ({', '.join(sorted(rows))}) "
                        "have nothing to be checked against")
        return
    try:
        evidence = check_evidence_shape(json.loads(evidence_text), problems)
    except ValueError as error:
        problems.append(f"{EVIDENCE}: cannot be read: {error}")
        return
    if evidence is None:
        return
    records = evidence["platforms"]
    for key, record in sorted(records.items()):
        if key not in keys or key == MACOS:
            problems.append(f"{EVIDENCE}: {key} is not a non-macOS platform cmake selects")
        else:
            check_evidence_record(key, record, problems)
    for key in sorted(set(records) - set(rows)):
        problems.append(f"{EVIDENCE}: {key} has evidence but the lock has no {key} row")
    for key in sorted(set(rows) - set(records)):
        problems.append(f"{lock_path}: {key} has no evidence in {EVIDENCE}")
    for key in sorted(set(rows) & set(records)):
        compare_row(key, rows[key], records[key], evidence, lock_path, problems)


def compare_row(key: str, row: object, record: object, evidence: dict, lock_path: str,
                problems: list[str]) -> None:
    if not isinstance(row, dict) or not isinstance(record, dict):
        return
    pairs = (("asset", row.get("asset"), record.get("asset")),
             ("asset digest", row.get("sha256"), record.get("sha256")),
             ("configuration", row.get("configuration"), record.get("configuration")),
             ("archive_root", row.get("archive_root"), record.get("archive_root")),
             ("release", row.get("release"), evidence.get("release")),
             ("builder_commit", row.get("builder_commit"),
              (evidence.get("builder") or {}).get("commit")))
    for field, actual, expected in pairs:
        if actual != expected:
            problems.append(f"{lock_path}: {key} {field} is {actual!r}, the release evidence "
                            f"says {expected!r}")
    archives = row.get("archives") if isinstance(row.get("archives"), dict) else {}
    wanted = record.get("archives") if isinstance(record.get("archives"), dict) else {}
    # A row locks the libraries the build links, a subset of what the release
    # holds; scripts/check_renderer_lock.py requires the linked set.
    for name in sorted(archives):
        if name not in wanted:
            problems.append(f"{lock_path}: {key} locks {name}, which the release evidence "
                            "does not list")
        elif archives[name] != wanted[name]:
            problems.append(f"{lock_path}: {key} {name} digest is {archives[name]}, the release "
                            f"evidence says {wanted[name]}")


# ------------------------------------------------------------------- derivation

class Fetcher(Protocol):
    def assets(self, repository: str, release: str) -> dict[str, str]:
        """Asset name -> sha256 as the release publishes it."""

    def get(self, repository: str, release: str, name: str) -> bytes: ...


API_HOST = "https://api.github.com/"
RETRY_DELAYS = (2, 8, 30)


def open_with_retry(url: str, timeout: float, *, sleep: Callable[[float], None] = time.sleep) -> bytes:
    """GET a fixed https URL, retrying a rate limit, a server error or a dropped connection.

    GitHub allows a shared address 60 anonymous API calls an hour, so an API call
    sends GH_TOKEN or GITHUB_TOKEN when one is set. The header is left off
    redirects and other hosts, and no message here includes it.
    """
    request = urllib.request.Request(url)
    token = os.environ.get("GH_TOKEN", "").strip() or os.environ.get("GITHUB_TOKEN", "").strip()
    if token and url.startswith(API_HOST):
        if not re.fullmatch(r"[!-~]+", token):
            # The HTTP client refuses such a header with an error that quotes it.
            raise OSError("the GitHub token has whitespace or unprintable characters in it")
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    for delay in (*RETRY_DELAYS, None):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https host
                return response.read()
        except urllib.error.HTTPError as error:
            # GitHub answers a rate limit with 403 or 429.
            if delay is None or not (error.code in (403, 429) or error.code >= 500):
                raise
            reason = f"HTTP {error.code}"
        except (OSError, http.client.HTTPException) as error:
            if delay is None:
                raise OSError(f"{url}: {type(error).__name__}: {error}") from error
            reason = type(error).__name__
        print(f"renderer platform evidence: {url}: {reason}; retrying in {delay}s", file=sys.stderr)
        sleep(delay)
    raise AssertionError("unreachable")


class HttpFetcher:
    def assets(self, repository: str, release: str) -> dict[str, str]:
        slug = repository.removeprefix("https://github.com/")
        payload = json.loads(open_with_retry(f"{API_HOST}repos/{slug}/releases/tags/{release}", 60))
        return {asset["name"]: str(asset.get("digest", "")).removeprefix("sha256:")
                for asset in payload["assets"]}

    def get(self, repository: str, release: str, name: str) -> bytes:
        return open_with_retry(f"{repository}/releases/download/{release}/{name}", 600)


class DeriveError(Exception):
    pass


def statement_of(bundle: bytes) -> dict:
    envelope = json.loads(bundle)["dsseEnvelope"]
    return json.loads(base64.b64decode(envelope["payload"]))


def derive(repository: str, release: str, fetcher: Fetcher,
           keys: dict[str, str] | None = None,
           source_expectations: dict[str, str] | None = None) -> dict:
    keys = PLATFORM_ASSETS if keys is None else keys
    for key, asset in keys.items():
        if key not in PLATFORM_ASSETS or asset != PLATFORM_ASSETS[key]:
            raise DeriveError(f"unsupported platform or swapped asset: {key}: {asset}")
    published = fetcher.assets(repository, release)
    platforms: dict[str, dict] = {}
    builder_commits: set[str] = set()
    attestations: dict[str, str] = {}
    for key, asset in sorted(keys.items()):
        stem = asset.removesuffix(".zip")
        zip_digest = published.get(asset, "")
        if not HEX_64.fullmatch(zip_digest):
            raise DeriveError(f"{release} publishes no digest for {asset}")
        attestation_names = [n for n in published
                             if n.startswith(f"{stem}.provenance-attestation.sha256-")]
        manifest_names = [n for n in published if n.startswith(f"{stem}.legal-manifest.sha256-")]
        toolchain_names = [n for n in published if n.startswith(f"{stem}.emsdk-toolchain.sha256-")]
        expected_toolchains = 1 if key in TOOLCHAIN_PLATFORMS else 0
        if len(attestation_names) != 1 or len(manifest_names) != 1 \
                or len(toolchain_names) != expected_toolchains:
            raise DeriveError(f"{asset}: expected one attestation and one legal manifest, found "
                              f"{len(attestation_names)} and {len(manifest_names)} plus "
                              f"{len(toolchain_names)} emsdk toolchain manifests")
        attestation_name = attestation_names[0]
        manifest_name = manifest_names[0]
        attestation = fetcher.get(repository, release, attestation_name)
        attestation_digest = sha256_hex(attestation)
        if f".sha256-{attestation_digest}." not in attestation_name or \
                published.get(attestation_name) != attestation_digest:
            raise DeriveError(f"{attestation_name}: bytes do not match the published digest")
        statement = statement_of(attestation)
        subjects = {s["name"]: s["digest"]["sha256"] for s in statement["subject"]}
        build = statement["predicate"]["buildDefinition"]
        workflow = build["externalParameters"]["workflow"]
        if workflow.get("repository") != repository or workflow.get("ref") != "refs/heads/main" \
                or workflow.get("path") != BUILD_WORKFLOW:
            raise DeriveError(f"{attestation_name}: not built by {BUILD_WORKFLOW} on main of "
                              f"{repository}: {workflow}")
        commits = {d["digest"]["gitCommit"] for d in build["resolvedDependencies"]
                   if d["uri"].startswith(f"git+{repository}@")}
        if len(commits) != 1 or not HEX_40.fullmatch(next(iter(commits))):
            raise DeriveError(f"{attestation_name}: no single builder commit: {commits}")
        builder_commits |= commits
        attestations[key] = attestation_digest
        manifest_digest = manifest_name.rsplit(".sha256-", 1)[1].removesuffix(".json")
        toolchain_name = toolchain_names[0] if toolchain_names else None
        toolchain_digest = (toolchain_name.rsplit(".sha256-", 1)[1].removesuffix(".json")
                            if toolchain_name else None)
        if subjects.get(asset) != zip_digest \
                or subjects.get(manifest_name) != manifest_digest \
                or published.get(manifest_name) != manifest_digest \
                or (toolchain_name and (subjects.get(toolchain_name) != toolchain_digest
                                         or published.get(toolchain_name) != toolchain_digest)):
            raise DeriveError(f"{asset}: the build statement, the release and the legal "
                              "manifest name disagree about the digests")
        manifest_bytes = fetcher.get(repository, release, manifest_name)
        if sha256_hex(manifest_bytes) != manifest_digest:
            raise DeriveError(f"{manifest_name}: bytes do not match its digest")
        toolchain_record = None
        if toolchain_name:
            toolchain_bytes = fetcher.get(repository, release, toolchain_name)
            if sha256_hex(toolchain_bytes) != toolchain_digest:
                raise DeriveError(f"{toolchain_name}: bytes do not match its digest")
            try:
                toolchain = json.loads(toolchain_bytes)
                toolchain_name_value = toolchain["toolchain"]
                if not isinstance(toolchain_name_value, str) or not toolchain_name_value.startswith("emsdk-"):
                    raise ValueError
                emscripten_version = toolchain_name_value.removeprefix("emsdk-")
                if not EMSDK_VERSION.fullmatch(emscripten_version):
                    raise ValueError
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                raise DeriveError(f"{toolchain_name}: missing emsdk toolchain version") from error
            toolchain_record = {"name": toolchain_name, "sha256": toolchain_digest,
                                "emscripten_version": emscripten_version}
        manifest = json.loads(manifest_bytes)
        if manifest.get("archive", {}).get("name") != asset or \
                manifest["archive"].get("sha256") != zip_digest:
            raise DeriveError(f"{manifest_name}: does not describe {asset}")
        configuration = manifest["cell"]["configuration"]
        members = [m for m in manifest["zip_members"] if m.get("kind") == "static-archive"]
        if key == "ios-simulator-arm64":
            # The simulator ZIP contains separate libraries for each architecture.
            arm64_root = "build/ios-gpu/lib/Release/simulator-arm64"
            members = [m for m in members if m["name"].rsplit("/", 1)[0] == arm64_root]
        roots = {m["name"].rsplit("/", 1)[0] for m in members}
        if key.startswith("ios-"):
            from ios_renderer_evidence import IosTarget, verify_and_select, verifier
            try:
                selected_root, members = verify_and_select(
                    IosTarget(key), repository, release, asset,
                    fetcher.get(repository, release, asset), manifest_name,
                    manifest_bytes, attestation, statement, next(iter(commits)), source_expectations)
            except verifier.VerificationError as error:
                raise DeriveError(f"{manifest_name}: {error}") from error
            roots = {selected_root}
        if not members or len(roots) != 1:
            raise DeriveError(f"{manifest_name}: static libraries are not in one directory: {roots}")
        platforms[key] = {
            "asset": asset, "sha256": zip_digest,
            "legal_manifest": {"name": manifest_name, "sha256": manifest_digest},
            **({"toolchain_manifest": toolchain_record} if toolchain_record else {}),
            "configuration": configuration, "archive_root": next(iter(roots)),
            "archives": {m["name"].rsplit("/", 1)[1]: m["sha256"] for m in
                         sorted(members, key=lambda m: m["name"])},
        }
    if len(builder_commits) != 1:
        raise DeriveError(f"the release's statements name different builder commits: {builder_commits}")
    common = {digest for key, digest in attestations.items() if key not in SEPARATE_ATTESTATION_PLATFORMS}
    if len(common) > 1 or (not common and any(key not in SEPARATE_ATTESTATION_PLATFORMS
                                               for key in attestations)):
        raise DeriveError("the release must have one shared attestation for its non-iOS platforms")
    attestation_digest = next(iter(common), None)  # None: only iOS platforms were selected
    for key, digest in attestations.items():
        if key in SEPARATE_ATTESTATION_PLATFORMS or digest != attestation_digest:
            platforms[key]["attestation"] = {"sha256": digest}
    return {"schema": SCHEMA, "release": release,
            "builder": {"repository": repository, "commit": next(iter(builder_commits))},
            **({"attestation": {"sha256": attestation_digest}} if attestation_digest else {}),
            "platforms": platforms}


GhRunner = Callable[[list[str]], subprocess.CompletedProcess]
TRUSTED_VERIFIER = ROOT / "tools/provenance/verify_renderer_dependency.py"


def trusted_verifier():
    """The module that owns the builder pins and the Sigstore check."""
    spec = importlib.util.spec_from_file_location("verify_renderer_dependency", TRUSTED_VERIFIER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify_signed_subjects(repository: str, release: str, derived: dict, fetcher: Fetcher,
                           runner: GhRunner | None = None,
                           selected: set[str] | None = None) -> list[str]:
    """Sigstore-verify selected platform bundles against their ZIP and legal manifest.

    iOS has per-platform bundles. Android, Linux, Windows and WASM use the
    release's shared bundle. WASM also verifies its emsdk receipt. With no
    platform selection, verify iOS and WASM.
    """
    trusted = trusted_verifier()
    runner = runner or trusted.run_gh
    published = fetcher.assets(repository, release)
    commit = derived["builder"]["commit"]
    verified: list[str] = []
    if selected is None:
        keys = SEPARATE_ATTESTATION_PLATFORMS | WASM_PLATFORMS
    else:
        keys = set(selected) & (SEPARATE_ATTESTATION_PLATFORMS | SHARED_ATTESTATION_PLATFORMS)
    for key in sorted(keys & set(derived["platforms"])):
        record = derived["platforms"][key]
        stem = record["asset"].removesuffix(".zip")
        if key in SEPARATE_ATTESTATION_PLATFORMS:
            digest = record["attestation"]["sha256"]
        else:
            digest = (derived.get("attestation") or {}).get("sha256")
            if not isinstance(digest, str):
                raise DeriveError(f"{key}: the release has no shared attestation bundle")
        suffix = f".provenance-attestation.sha256-{digest}.sigstore.json"
        # WASM accepts the shared bundle under whichever asset name it was published.
        bundle_name = next((n for n in published
                            if n == stem + suffix or (key in WASM_PLATFORMS and n.endswith(suffix))), None)
        if bundle_name is None:
            raise DeriveError(f"{key}: the release publishes no attestation bundle {digest}")
        subjects = [("archive", record["asset"], record["sha256"]),
                    ("legal manifest", record["legal_manifest"]["name"],
                     record["legal_manifest"]["sha256"])]
        if key in WASM_PLATFORMS:
            subjects.append(("emsdk toolchain manifest", record["toolchain_manifest"]["name"],
                             record["toolchain_manifest"]["sha256"]))
        bundle = fetcher.get(repository, release, bundle_name)
        if sha256_hex(bundle) != digest:
            raise DeriveError(f"{bundle_name}: bytes do not match the digest in its name")
        statement = statement_of(bundle)
        invocation = statement["predicate"]["runDetails"]["metadata"]["invocationId"]
        with tempfile.TemporaryDirectory(prefix="renderer-platform-") as scratch:
            scratch_path = Path(scratch)
            bundle_json = scratch_path / "build-provenance.sigstore.json"
            bundle_json.write_bytes(bundle)
            for label, name, want in subjects:
                subject = scratch_path / name
                subject.write_bytes(fetcher.get(repository, release, name))
                if sha256_hex(subject.read_bytes()) != want:
                    raise DeriveError(f"{name}: bytes do not match the evidence digest {want}")
                try:
                    trusted.verify_subject_with_sigstore(f"{key} {label}", subject, bundle_json,
                                                         statement, commit, invocation, runner)
                except trusted.VerificationError as error:
                    raise DeriveError(f"{key}: {error}") from error
                verified.append(name)
    return verified


def render(evidence: dict) -> str:
    return json.dumps(evidence, indent=2, sort_keys=False) + "\n"


def main(argv: list[str] | None = None, fetcher: Fetcher | None = None,
         runner: GhRunner | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("derive", "verify"):
        p = sub.add_parser(name)
        p.add_argument("--release", required=True)
        p.add_argument("--repository", default="https://github.com/danielraffel/skia-builder")
        p.add_argument("--root", type=Path, default=ROOT)
        p.add_argument("--platform", action="append", choices=sorted(PLATFORM_ASSETS),
                       help="explicit platform selection; iOS evidence remains inactive")
    sub.choices["derive"].add_argument("--out", type=Path, required=True)
    sub.choices["verify"].add_argument("--evidence", type=Path)
    sub.choices["verify"].add_argument("--expected-digest",
                                       help="require the selected platform archive digest")
    args = parser.parse_args(argv)
    fetcher = fetcher or HttpFetcher()
    try:
        keys = {key: PLATFORM_ASSETS[key] for key in args.platform} if args.platform else None
        lock_path = args.root / "gpu-runtime/renderer-lock.json"
        sources = json.loads(lock_path.read_text())["sources"] if lock_path.exists() else None
        evidence = derive(args.repository, args.release, fetcher, keys, sources)
    except (DeriveError, OSError, ValueError, KeyError) as error:
        print(f"renderer platform evidence: {error}", file=sys.stderr)
        return 2
    if args.command == "derive":
        args.out.write_text(render(evidence), encoding="utf-8")
        print(f"wrote {args.out}")
        return 0
    if args.expected_digest is not None:
        if not is_digest(args.expected_digest):
            print("renderer platform evidence: --expected-digest is not a SHA-256 digest",
                  file=sys.stderr)
            return 2
        if len(args.platform or []) != 1:
            print("renderer platform evidence: --expected-digest requires one --platform",
                  file=sys.stderr)
            return 2
        platform = args.platform[0]
        actual = evidence["platforms"].get(platform, {}).get("sha256")
        if actual != args.expected_digest:
            print(f"renderer platform evidence: {platform} archive digest {actual} does not "
                  f"match the expected lock digest {args.expected_digest}", file=sys.stderr)
            return 1
    path = args.evidence or args.root / EVIDENCE
    pinned_text = path.read_text(encoding="utf-8")
    try:
        pinned = json.loads(pinned_text)
    except (TypeError, ValueError) as error:
        print(f"renderer platform evidence: {path} is not valid JSON: {error}", file=sys.stderr)
        return 1
    if args.platform:
        selected = {key: pinned.get("platforms", {}).get(key)
                    for key in args.platform}
        expected = {key: evidence["platforms"].get(key) for key in args.platform}
        metadata = ("schema", "release", "builder")
        if (any(pinned.get(key) != evidence.get(key) for key in metadata)
                or selected != expected):
            print(f"renderer platform evidence: {path} differs from what {args.release} publishes",
                  file=sys.stderr)
            return 1
    elif pinned_text != render(evidence):
        print(f"renderer platform evidence: {path} differs from what {args.release} publishes",
              file=sys.stderr)
        return 1
    try:
        verified = verify_signed_subjects(args.repository, args.release, evidence, fetcher, runner,
                                          set(args.platform) if args.platform else None)
    except (DeriveError, OSError, ValueError, KeyError) as error:
        print(f"renderer platform evidence: {error}", file=sys.stderr)
        return 2
    if args.platform and not verified:
        print("renderer platform evidence: no requested subjects were verified", file=sys.stderr)
        return 1
    print(f"renderer platform evidence: {path} matches {args.release}; Sigstore verified "
          f"{len(verified)} subjects")
    return 0


if __name__ == "__main__":
    sys.exit(main())
