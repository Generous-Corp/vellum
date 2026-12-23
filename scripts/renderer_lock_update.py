#!/usr/bin/env python3
"""Generate the renderer lock from a Skia builder release and its V8 pair."""

import sys

if __name__ == "__main__" and not sys.flags.isolated:
    sys.exit("run with python3 -I")

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import quote
from urllib.request import urlopen
import zipfile
ROOT = Path(__file__).resolve().parents[1]
sys.path.extend((str(ROOT / "scripts"), str(ROOT / "tools/provenance")))
import check_renderer_lock as lock
from collect_release_tag_rulesets import strict_object
from renderer_platform_evidence import ATTESTED, PLATFORM_ASSETS
import verify_renderer_dependency as proof

SKIA = proof.BUILDER_REPOSITORY
V8 = "danielraffel/v8-builder"
V8_TAG = re.compile(r"v8-(m[0-9]+)-(\d+\.\d+\.\d+\.\d+)-([0-9a-f]{12})")
M158_V8 = "v8-m158-15.8.62.6-38351a002e2c"
# This recorded V8 release predates the builder's Sigstore bundles.
M158_V8_DIGESTS = (
    "5393fe41d2b16e39bed2e5e526dab8e08bc1d4b865eb13ea5b3056c05b67e6b1",
    "828ec374aad252afd284da044743c2099ce3c9401d5e914df79aec4713517eff",
)
# M158 predates the builder's Sigstore bundles, so keep its historical tag
# target pinned alongside the two recorded release-asset digests.
M158_V8_PIN = {
    "builder_commit": "bf4751122bf0c2c916336c73e7806e1d714536d6",
    "metadata_sha256": M158_V8_DIGESTS[0],
    "archive_sha256": M158_V8_DIGESTS[1],
}
PLATFORMS = {
    "macos-arm64": ("mac", ["arm64", "x86_64"], ""),
    "linux-x64": ("linux", ["x64"], "/x64"),
    "linux-arm64": ("linux", ["arm64"], "/arm64"),
    "windows-x64": ("win", ["x64"], "/x64"),
    "windows-arm64": ("win", ["arm64"], "/arm64"),
    "android-arm64-v8a": ("android", ["arm64-v8a"], ""),
    "android-x86_64": ("android", ["x86_64"], ""),
    "ios-device-arm64": ("ios", ["arm64"], "/device-arm64"),
    "ios-simulator-arm64": ("ios", ["arm64", "x86_64"], "/simulator-arm64"),
    "wasm32": ("wasm", ["wasm32"], ""),
    "wasm32-simd": ("wasm", ["wasm32"], ""),
}
require = proof.require


def decode(data: bytes | str):
    return json.loads(data, object_pairs_hook=strict_object)


def api(repo: str, route: str) -> dict:
    client = shutil.which("ghapp") or "gh"
    result = subprocess.run([client, "api", f"repos/{repo}/{route}"],
                            capture_output=True, check=True, timeout=60)
    return decode(result.stdout)


def tag_commit(repo: str, tag: str) -> str:
    target = api(repo, f"git/ref/tags/{quote(tag, safe='/')}")["object"]
    require(target["type"] == "commit" and proof.HEX_40.fullmatch(target["sha"]),
            f"{repo} {tag} must name a commit directly")
    return target["sha"]


class Release:
    def __init__(self, repo: str, tag: str, scratch: Path):
        self.repo, self.tag, self.scratch = repo, tag, scratch
        release = api(repo, f"releases/tags/{quote(tag, safe='')}")
        require(release["tag_name"] == tag and release["draft"] is False
                and release["prerelease"] is False, f"{repo} {tag} is not a published release")
        self.assets = strict_object([(row["name"], row) for row in release["assets"]])

    def record(self, stem: str, kind: str, suffix: str) -> str:
        pattern = re.compile(rf"{re.escape(stem)}\.{kind}\.sha256-([0-9a-f]{{64}})\.{suffix}")
        names = [name for name in self.assets if name.startswith(f"{stem}.{kind}.")]
        require(len(names) == 1, f"{stem}: expected one published {kind}")
        match = pattern.fullmatch(names[0])
        require(match and self.assets[names[0]]["digest"] == f"sha256:{match[1]}",
                f"{names[0]}: name and published digest disagree")
        return names[0]

    def download(self, name: str) -> tuple[Path, str]:
        require(re.fullmatch(r"[A-Za-z0-9_.-]+", name) and name not in {".", ".."},
                f"invalid asset name {name!r}")
        row = self.assets[name]
        url = f"https://github.com/{self.repo}/releases/download/{self.tag}/{name}"
        require(row["browser_download_url"] == url and row["state"] == "uploaded"
                and re.fullmatch(r"sha256:[0-9a-f]{64}", row["digest"]),
                f"{name}: invalid release asset metadata")
        path = self.scratch / name
        with urlopen(url, timeout=600) as response, path.open("xb") as output:
            shutil.copyfileobj(response, output)
        digest = proof.sha256_file(path)
        require(row["digest"] == f"sha256:{digest}" and row["size"] == path.stat().st_size,
                f"{name}: downloaded bytes differ from the release")
        return path, digest


def verified_manifest(release: Release, asset: str, archive: Path, digest: str,
                      commit: str) -> dict:
    stem = asset.removesuffix(".zip")
    legal, legal_sha = release.download(release.record(stem, "legal-manifest", "json"))
    bundle, _ = release.download(release.record(stem, "provenance-attestation", r"sigstore\.json"))
    statement = proof.bundle_statement(bundle.read_bytes())
    invocation = statement["predicate"]["runDetails"]["metadata"]["invocationId"]
    require(proof.RUN_INVOCATION.fullmatch(invocation), f"{asset}: invalid builder run")
    subjects = {"archive": (asset, digest), "legal manifest": (legal.name, legal_sha)}
    toolchain_path = None
    if asset.startswith("skia-build-wasm-"):
        toolchain_path, toolchain_sha = release.download(
            release.record(stem, "emsdk-toolchain", "json"))
        subjects["emsdk toolchain manifest"] = (toolchain_path.name, toolchain_sha)
    proof.verify_statement(statement, subjects, commit, invocation)
    paths = [("archive", archive), ("legal manifest", legal)]
    if toolchain_path is not None:
        paths.append(("emsdk toolchain manifest", toolchain_path))
    for label, path in paths:
        proof.verify_subject_with_sigstore(label, path, bundle, statement, commit, invocation,
                                             proof.run_gh)
    manifest = decode(legal.read_bytes())
    require(manifest["archive"] == {"name": asset, "sha256": digest, "size": archive.stat().st_size},
            f"{asset}: legal manifest names another archive")
    return manifest


def archive_digests(key: str, archive: Path, manifest: dict) -> tuple[str, dict]:
    platform, architectures, suffix = PLATFORMS[key]
    cell = {"platform": platform, "architectures": architectures, "configuration": "Release",
            "variant": "gpu"}
    if key == "wasm32-simd":
        cell["variant"] = "gpu-simd"
    if key.startswith("wasm32"):
        archive_dir = "wasm-gpu" + ("-simd" if key == "wasm32-simd" else "")
    else:
        archive_dir = f"{platform}-gpu" + ("-x86_64" if key == "android-x86_64" else "")
    if platform == "ios":
        cell["target"] = suffix.split("-")[0][1:]
    require(manifest["cell"] == cell, f"{key}: unexpected build cell")
    root = f"build/{archive_dir}/lib/Release{suffix}"
    apple = platform in {"mac", "ios"}
    libraries = lock.REQUIRED_LIBRARIES
    if platform == "wasm":
        libraries = tuple(name for name in libraries if name != "dawn_combined")
    if apple:
        libraries = sorted((*libraries, "jsonreader", "skottie", "sksg"))
    paths = [f"{root}/{name}.lib" if platform == "win" else f"{root}/lib{name}.a"
             for name in libraries]
    inventory = strict_object([(row["name"], row["sha256"]) for row in manifest["zip_members"]
                               if row["kind"] == "static-archive"])
    digests = {}
    with zipfile.ZipFile(archive) as zipped:
        members = strict_object([(info.filename, info) for info in zipped.infolist()])
        for path in paths:
            with zipped.open(members[path]) as library:
                digest = hashlib.file_digest(library, "sha256").hexdigest()
            require(digest == inventory[path], f"{key}: {path} differs from the legal manifest")
            digests[path.rsplit("/", 1)[1]] = digest
    return root, digests


def verify_v8(release: Release, milestone: str, sources: dict) -> dict:
    match = V8_TAG.fullmatch(release.tag)
    require(match and f"chrome/{match[1]}" == milestone, "V8 tag names another milestone")
    asset = f"v8-mac-arm64-{release.tag.removeprefix('v8-')}.zip"
    metadata, metadata_sha = release.download("release-metadata.json")
    archive, archive_sha = release.download(asset)
    if release.tag == M158_V8:
        # The historical release has no attestation.  Keep its recorded asset
        # digests and builder identity together; the live tag is only a
        # consistency check and never becomes the identity we return.
        live_commit = tag_commit(V8, release.tag)
        commit = M158_V8_PIN["builder_commit"]
        require(live_commit == commit,
                "recorded M158 V8 builder commit differs")
        require((metadata_sha, archive_sha) == (M158_V8_PIN["metadata_sha256"],
                                                M158_V8_PIN["archive_sha256"]),
                "recorded M158 V8 bytes differ")
    else:
        commit = tag_commit(V8, release.tag)
        stem = asset.removesuffix(".zip")
        bundle, _ = release.download(release.record(stem, "provenance-attestation", r"sigstore\.json"))
        statement = proof.bundle_statement(bundle.read_bytes())
        subjects = [(row["name"], row["digest"]["sha256"]) for row in statement["subject"]]
        for path, digest in ((metadata, metadata_sha), (archive, archive_sha)):
            require([item for item in subjects if item[0] == path.name] == [(path.name, digest)],
                    f"V8 attestation does not name {path.name} and its digest")
            result = proof.run_gh(["gh", "attestation", "verify", str(path), "--bundle", str(bundle),
                                   "--repo", V8, "--signer-workflow",
                                   f"{V8}/.github/workflows/build-v8.yml@refs/heads/main",
                                   "--source-ref", "refs/heads/main", "--source-digest", commit,
                                   "--cert-oidc-issuer", proof.OIDC_ISSUER, "--predicate-type",
                                   proof.PREDICATE_TYPE, "--deny-self-hosted-runners", "--format", "json"])
            require(result.returncode == 0, f"V8 {path.name}: {result.stderr.strip()}")
            [verified] = decode(result.stdout)
            require(verified["verificationResult"]["statement"] == statement,
                    f"V8 {path.name}: verified statement differs")
    record = decode(metadata.read_bytes())
    pair = record["pair"]
    require(record["schema"] == 1 and record["assets"].count(asset) == 1
            and pair["this_artifact"] == "v8" and pair["milestone"] == int(match[1][1:])
            and pair["built_revision"].startswith(match[3])
            and pair["skia_release_tag"] == milestone and pair["validated_skia_release"] == milestone
            and {name: pair[f"built_{name}"] for name in sources} == sources,
            "V8 metadata does not pair with the Skia/Dawn source tuple")
    return {"tag": release.tag, "asset": asset, "archive_sha256": archive_sha,
            "metadata_sha256": metadata_sha, "built_revision": pair["built_revision"],
            "v8_version": match[2], "skia_release_tag": pair["skia_release_tag"],
            "source": f"https://github.com/{V8}", "builder_ref": commit,
            "skia": sources["skia"], "dawn": sources["dawn"]}


def check_consumed_v8(v8: dict, sources: dict, lock_path: Path = ROOT /
                      "provenance/third-party-lock.json") -> None:
    """Bind the signed replay to the V8 pin consumed by the checked-in build."""
    data = decode(lock_path.read_bytes())
    rows = [row for row in data["dependencies"] if row.get("name") == "V8"]
    require(len(rows) == 1, "the dependency lock has no single V8 row")
    row = rows[0]
    expected_url = f"https://github.com/{V8}/releases/download/{v8['tag']}/{v8['asset']}"
    require(row.get("version") == v8["tag"] and row.get("url") == expected_url
            and row.get("sha256") == v8["archive_sha256"],
            "the consumed V8 archive pin differs from the verified release")
    metadata_url = f"https://github.com/{V8}/releases/download/{v8['tag']}/release-metadata.json"
    require(row.get("release_metadata_url") == metadata_url
            and row.get("release_metadata_sha256") == v8["metadata_sha256"],
            "the consumed V8 metadata pin differs from the verified release")
    require(row.get("built_revision") == v8["built_revision"]
            and row.get("v8_version") == v8["v8_version"]
            and row.get("skia_release_tag") == v8["skia_release_tag"]
            and row.get("paired_skia") == sources["skia"]
            and row.get("paired_dawn") == sources["dawn"],
            "the consumed V8 source identities differ from the verified release")
    require(row.get("source") == v8["source"] and row.get("builder_ref") == v8["builder_ref"],
            "the consumed V8 builder identity differs from the verified release")


def generate(tag: str, v8_tag: str, upstream_commit: str, scratch: Path,
             *, include_v8: bool = False) -> bytes | tuple[bytes, dict]:
    require(ATTESTED.fullmatch(tag), "Skia release must be chrome/mNNN-attested.N")
    require(proof.HEX_40.fullmatch(upstream_commit) and upstream_commit != "0" * 40,
            "upstream binding must name a full Pulp commit")
    milestone = tag.split("-")[0]
    require(V8_TAG.fullmatch(v8_tag), "invalid V8 release tag")
    release = Release(SKIA, tag, scratch)
    commit = tag_commit(SKIA, tag)
    builder = {"repository": proof.BUILDER_REPOSITORY_URL, "commit": tag_commit(SKIA, milestone)}
    sources = {}
    rows, seen, seen_assets, problems = {}, {}, {}, []
    for key in PLATFORMS:
        asset = ("skia-build-mac-universal-gpu-release.zip" if key == lock.PLATFORM
                 else PLATFORM_ASSETS[key])
        archive, digest = release.download(asset)
        manifest = verified_manifest(release, asset, archive, digest, commit)
        for name in ("skia", "dawn"):
            require(name in manifest.get("source_revisions", {}),
                    f"{key}: legal manifest has no {name} source revision")
            revision = manifest["source_revisions"][name]
            built = revision["commit"]
            require(proof.HEX_40.fullmatch(built) and built != "0" * 40
                    and built == revision["expected"] == sources.setdefault(name, built),
                    f"{key}: inconsistent {name} source commit")
        root, archives = archive_digests(key, archive, manifest)
        row = {"asset": asset, "sha256": digest, "configuration": "Release", "archive_root": root}
        if key == lock.PLATFORM:
            row["archives"] = archives
        row.update(release=tag, builder_commit=commit)
        row["archives"] = archives
        lock.check_platform_row(key, row, milestone, seen, seen_assets, problems)
        rows[key] = row
    require(not problems, "\n".join(problems))
    v8 = verify_v8(Release(V8, v8_tag, scratch), milestone, sources)
    result = {"schema": lock.SCHEMA, "milestone": milestone, "builder": builder, "sources": sources,
              "upstream_binding": {"upstream_commit": upstream_commit}, "platforms": rows}
    encoded = (json.dumps(result, indent=2) + "\n").encode("utf-8")
    return (encoded, v8) if include_v8 else encoded


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True)
    parser.add_argument("--v8-release", required=True)
    parser.add_argument("--upstream-commit", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="compare with the checked-in lock")
    mode.add_argument("--out", type=Path, help="write the verified candidate to this path")
    args = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory(prefix="renderer-lock-") as directory:
            generated = generate(args.release, args.v8_release, args.upstream_commit,
                                 Path(directory), include_v8=args.check)
            if args.check:
                candidate, v8 = generated
            else:
                candidate = generated
        if args.check:
            check_consumed_v8(v8, json.loads(candidate)["sources"])
            require(candidate == (ROOT / lock.LOCK).read_bytes(), "generated bytes differ from the lock")
            print(f"{lock.LOCK} matches {args.release} byte for byte")
        else:
            with tempfile.TemporaryDirectory(dir=args.out.parent, prefix=".renderer-lock-") as directory:
                staged = Path(directory) / args.out.name
                staged.write_bytes(candidate)
                staged.replace(args.out)
            print(f"wrote {args.out}")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        sys.exit(f"renderer lock: GitHub API request failed: {error}")
    except (proof.VerificationError, OSError, ValueError, KeyError, TypeError, AttributeError,
            zipfile.BadZipFile) as error:
        sys.exit(f"renderer lock: {error}")


if __name__ == "__main__":
    main()
