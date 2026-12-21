"""Verify complete iOS producer archives before selecting a supported root."""
from __future__ import annotations

from enum import Enum
import io
import json
import re
from pathlib import Path
import struct
import sys
import tempfile
import zipfile

sys.path.append(str(Path(__file__).resolve().parents[1] / "tools/provenance"))
import verify_renderer_dependency as verifier
from macho_reader import load_commands

# Skia and Dawn are upstream SHA-1 repositories, so their revisions stay 40 hex.
IOS_COMMIT = re.compile(r"[0-9a-f]{40}")


class IosTarget(Enum):
    DEVICE = "ios-device-arm64"
    SIMULATOR = "ios-simulator-arm64"

    @property
    def target(self) -> str:
        return "device" if self is IosTarget.DEVICE else "simulator"

    @property
    def architectures(self) -> list[str]:
        return ["arm64"] if self is IosTarget.DEVICE else ["arm64", "x86_64"]

    @property
    def root(self) -> str:
        return f"build/ios-gpu/lib/Release/{self.target}-arm64"

    @property
    def asset(self) -> str:
        arches = "-".join(self.architectures)
        return f"skia-build-ios-{self.target}-{arches}-gpu-release.zip"


def verify_and_select(target: IosTarget, repository: str, release: str,
                      asset: str, archive_bytes: bytes, manifest_name: str,
                      manifest_bytes: bytes, bundle_bytes: bytes,
                      statement: dict, commit: str,
                      source_expectations: dict[str, str] | None = None) -> tuple[str, list[dict]]:
    """Authenticate and inventory both simulator architectures before selection."""
    require = verifier.require
    require(isinstance(target, IosTarget), "unsupported iOS platform or architecture")
    require(isinstance(commit, str) and IOS_COMMIT.fullmatch(commit)
            and commit != "0" * 40, "invalid iOS builder source revision")
    require(asset == target.asset, "iOS asset is swapped or unsupported")
    manifest = json.loads(manifest_bytes)
    revisions = manifest.get("source_revisions")
    require(isinstance(revisions, dict), "iOS source revisions are missing")
    identities = {}
    for name in ("skia", "dawn"):
        row = revisions.get(name)
        require(isinstance(row, dict), f"iOS source revision is missing: {name}")
        for field in ("commit", "expected"):
            value = row.get(field)
            require(isinstance(value, str) and IOS_COMMIT.fullmatch(value)
                    and value != "0" * 40, f"invalid iOS source revision: {name}.{field}")
        identities[name] = {"commit": (source_expectations or {}).get(name, row["expected"])}
    digest = verifier.sha256_bytes(archive_bytes)
    require(manifest["archive"]["sha256"] == digest, "iOS archive digest differs")
    invocation = statement["predicate"]["runDetails"]["metadata"]["invocationId"]
    manifest_digest = verifier.sha256_bytes(manifest_bytes)
    subjects = {"archive": (asset, digest), "legal manifest": (manifest_name, manifest_digest)}
    verifier.verify_statement(statement, subjects, commit, invocation)
    record = {
        "artifact": {"name": asset, "sha256": digest, "repository": repository,
                     "release_tag": release},
        "source_identities": identities,
        "legal_inventory": {"manifest_sha256": manifest_digest, "manifest": {
            "name": manifest_name, "sha256": manifest_digest,
            "url": f"{repository}/releases/download/{release}/{manifest_name}"}},
    }
    with tempfile.TemporaryDirectory(prefix="vellum-ios-evidence-") as temporary:
        directory = Path(temporary)
        archive_path, manifest_path, bundle_path = (directory / name for name in
                                                   (asset, manifest_name, "bundle.json"))
        archive_path.write_bytes(archive_bytes)
        manifest_path.write_bytes(manifest_bytes)
        bundle_path.write_bytes(bundle_bytes)
        for label, path in (("archive", archive_path), ("legal manifest", manifest_path)):
            verifier.verify_subject_with_sigstore(label, path, bundle_path, statement,
                                                 commit, invocation, verifier.run_gh)
        verifier.verify_legal_manifest_file(record, manifest_path, archive_path)
        with zipfile.ZipFile(archive_path) as handle:
            for name in manifest["static_archives"]:
                require(verifier.is_static_archive(handle.read(name)),
                        f"iOS library is not a static archive: {name}")
    # No manifest filtering may precede the complete signature and inventory checks.
    require(manifest["cell"] == {
        "platform": "ios", "target": target.target, "architectures": target.architectures,
        "configuration": "Release", "variant": "gpu",
    }, "unsupported iOS platform, architecture or configuration")
    members = [row for row in manifest["zip_members"] if row["kind"] == "static-archive"]
    roots = {row["name"].rsplit("/", 1)[0] for row in members}
    expected = {f"build/ios-gpu/lib/Release/{target.target}-{arch}"
                for arch in target.architectures}
    require(roots == expected, f"unknown, missing or swapped iOS archive roots: {roots}")
    # Each published root must be complete, including the unselected x86_64 root.
    from check_renderer_lock import REQUIRED_LIBRARIES
    required = {f"lib{name}.a" for name in REQUIRED_LIBRARIES}
    for root in expected:
        names = {row["name"].rsplit("/", 1)[1] for row in members
                 if row["name"].rsplit("/", 1)[0] == root}
        require(required <= names, f"missing iOS libraries in {root}: {required - names}")
        arch = root.rsplit("-", 1)[1]
        allowed = {"arm64", "arm64e"} if arch == "arm64" else {"x86_64"}
        for name, inventory in manifest["static_archives"].items():
            if name.rsplit("/", 1)[0] == root:
                slices = set(inventory["slices"])
                require(arch in slices and slices <= allowed,
                        f"unsupported iOS archive architecture: {name}: {slices}")
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as handle:
        for name, inventory in manifest["static_archives"].items():
            arch = name.rsplit("/", 2)[1].rsplit("-", 1)[1]
            def inspect(slice_arch, member, body):
                actual = verify_object(body, target, arch)
                declared = next(iter(inventory["slices"])) if slice_arch == "thin" else slice_arch
                require(actual == declared,
                        f"iOS object CPU differs from archive slice: {name}: {member}")
            verifier.static_archive_contents(handle.read(name), inspect)
    return target.root, [row for row in members
                         if row["name"].rsplit("/", 1)[0] == target.root]


def verify_object(data: bytes, target: IosTarget, root_arch: str) -> str:
    """Read each producer object, including arm64e and objects with an unset SDK."""
    require = verifier.require
    require(len(data) >= 32 and data[:4] == b"\xcf\xfa\xed\xfe",
            "iOS member is not a little-endian 64-bit Mach-O object")
    cpu, subtype, kind = struct.unpack_from("<3I", data, 4)
    arch = verifier.fat_slice_name(cpu, subtype)
    allowed = {"arm64", "arm64e"} if root_arch == "arm64" else {"x86_64"}
    require(kind == 1 and arch in allowed, "unsupported iOS object CPU or file type")
    try:
        commands = load_commands(data)
    except ValueError as error:
        raise verifier.VerificationError(f"invalid iOS object: {error}") from error
    platforms = []
    for command, offset, length in commands:
        if command == 0x32:
            require(length >= 24, "truncated iOS build version")
            platform, minimum, sdk, tools = struct.unpack_from("<4I", data, offset + 8)
            require(length == 24 + tools * 8, "invalid iOS build version tools")
            platforms.append(platform)
        # Legacy version commands cannot establish the producer's explicit platform.
        require(command not in {0x24, 0x25, 0x2f, 0x30}, "unknown iOS platform evidence")
    require(platforms == [2 if target is IosTarget.DEVICE else 7],
            "missing, conflicting or unsupported iOS object platform")
    return arch
