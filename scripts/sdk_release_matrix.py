#!/usr/bin/env python3
"""Assemble the publication assets for the validated SDK release matrix."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tarfile


ARCHIVES = ("vellum-sdk", "vellum-gpu-runtime", "vellum-rmlui-sdk")
INSTALLERS = ("install.sh", "install_core.py")
LEGACY_PLATFORM = "darwin-arm64"


def reject_duplicates(pairs: list[tuple[str, object]]) -> dict:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate key in the release matrix")
    return dict(pairs)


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
                or not re.fullmatch(r"[a-z0-9]+-[a-z0-9_]+", platform)
                or not re.fullmatch(r"vellum-gpu-[a-z0-9_-]+-evidence", artifact)):
            raise ValueError("invalid release matrix entry")
        result.append((platform, artifact))
    if any(len(set(column)) != len(result) for column in zip(*result)):
        raise ValueError("duplicate release platform or source artifact")
    return result


def trusted_leg(root: Path, platform: str) -> Path:
    return root / "trusted" / f"vellum-trusted-sdk-validation-{platform}"


def archives(version: str, platform: str) -> tuple[str, ...]:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("invalid release version")
    return tuple(f"{kind}-{version}-{platform}.tar.gz" for kind in ARCHIVES)


def asset_rows(root: Path, version: str, platforms: list[str]) -> dict[str, Path]:
    trusted = root / "trusted"
    rows = {name: trusted / name for name in (*INSTALLERS, "SHA256SUMS")}
    for name in ("release-trust.json", "immutable-release-preflight.json", "release-tag-protection.json"):
        rows[name] = root / name
    for platform in platforms:
        rows.update({name: root / "gpu" / platform / name for name in archives(version, platform)})
        suffix = "" if platform == LEGACY_PLATFORM else f"-{platform}"
        for name in ("sdk-verification", "sdk-installed-validation", "gpu-runtime-verification",
                     "rmlui-sdk-verification", "web-payload"):
            local = name if name == "web-payload" else f"trusted-{name}"
            rows[f"{name}{suffix}.json"] = trusted_leg(root, platform) / f"{local}.json"
        for name in ("vellum-gpu-runtime", "vellum-rmlui-sdk"):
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
    for platform in platforms:
        sdk, _, _ = archives(version, platform)
        lines.append(checksum_line(root / "gpu" / platform / sdk))
    (root / "trusted/SHA256SUMS").write_bytes("".join(sorted(lines)).encode("ascii"))


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def verify_sdk(root: Path, version: str, platform: str, commit: str) -> None:
    gpu = root / "gpu" / platform
    trusted = trusted_leg(root, platform)
    archive = gpu / archives(version, platform)[0]
    archive_line = checksum_line(archive)
    digest = archive_line.split()[0]
    for name, key in (("trusted-sdk-verification.json", "sha256"),
                      ("trusted-sdk-installed-validation.json", "artifact_sha256")):
        record = read_json(trusted / name)
        if (record[key], record["target"], record["artifact"], record["source_commit"]) != (
            digest, platform, archive.name, commit
        ):
            raise ValueError(f"{platform} archive differs from {name}")
    lines = [archive_line]
    for name in INSTALLERS:
        line = checksum_line(root / "trusted" / name)
        if checksum_line(gpu / name) != line:
            raise ValueError(f"{platform} source installer differs: {name}")
        lines.append(line)
    if (gpu / "SHA256SUMS").read_bytes() != "".join(sorted(lines)).encode("ascii"):
        raise ValueError(f"{platform} source checksums differ")

    evidence = read_json(gpu / "web-payload.json")
    if set(evidence) != {"schema", "source_commit", "compiler", "backend", "files", "output"}:
        raise ValueError("web payload evidence fields differ")
    if evidence["source_commit"] != commit or not isinstance(evidence["output"], str):
        raise ValueError("web payload evidence source differs")
    with tarfile.open(archive, "r:gz") as handle:
        matches = [member for member in handle.getmembers() if member.name == "web/manifest.json"]
        if len(matches) != 1 or not matches[0].isfile():
            raise ValueError("SDK archive web manifest coverage differs")
        with handle.extractfile(matches[0]) as stream:
            manifest = json.load(stream)
    if {key: evidence[key] for key in evidence if key != "output"} != manifest:
        raise ValueError("published web payload evidence differs from SDK archive")
    (trusted / "web-payload.json").write_text(
        json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")


TRUST_SCHEMA = "vellum.release-trust.v1"
TRUST_BINDINGS = (("repository", "GITHUB_REPOSITORY"), ("tag", "RELEASE_TAG"),
                  ("source_commit", "SOURCE_COMMIT"), ("tag_object_sha", "VALIDATED_TAG_OBJECT_SHA"))


def check_trust(trust: object, source: str) -> None:
    """Accept only a verifier record bound to this release's repository, tag, commit and tag object."""
    if not isinstance(trust, dict) or trust.get("schema") != TRUST_SCHEMA:
        raise ValueError(f"{source} is not a {TRUST_SCHEMA} record")
    for field, variable in TRUST_BINDINGS:
        if trust.get(field) != os.environ[variable]:
            raise ValueError(f"{source} {field} differs from the validated release {variable}")
    if trust.get("peeled_commit") != trust["source_commit"] or trust.get("tag_object_type") != "tag":
        raise ValueError(f"{source} does not bind the annotated tag to the source commit")


def bind_trust(root: Path, platforms: list[str]) -> None:
    path = root / "release-trust.json"
    trust = read_json(path)
    check_trust(trust, "release trust")
    for platform in platforms:
        leg_trust = read_json(trusted_leg(root, platform) / "validation-release-trust.json")
        if leg_trust != trust:
            raise ValueError(f"{platform} trust differs from the verified release tag")
    trust["platforms"] = platforms
    path.write_text(json.dumps(trust, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("legs", "assets", "checksums", "verify-sdk", "bind-trust"))
    parser.add_argument("--platform")
    args = parser.parse_args()
    try:
        matrix = legs(os.environ["RELEASE_MATRIX"])
        platforms = [platform for platform, _ in matrix]
        if args.command == "legs":
            for platform, artifact in matrix:
                print(platform, artifact)
            return 0
        root = Path(os.environ["RUNNER_TEMP"])
        if args.command == "bind-trust":
            bind_trust(root, platforms)
            return 0
        version = os.environ["RELEASE_VERSION"]
        if args.command == "assets":
            for name, path in asset_rows(root, version, platforms).items():
                print(f"{name}={path}")
        elif args.command == "checksums":
            write_checksums(root, version, platforms)
        else:
            if args.platform not in platforms:
                raise ValueError("SDK verification platform is outside the release matrix")
            verify_sdk(root, version, args.platform, os.environ["SOURCE_COMMIT"])
    except (KeyError, OSError, TypeError, ValueError, tarfile.TarError) as error:
        print(f"sdk-release-matrix: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
