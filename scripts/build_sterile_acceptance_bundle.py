#!/usr/bin/env python3
"""Build the source-free input bundle for Vellum's sterile consumer job.

The GPU proof builds the bundle and the SDK finalizer rebuilds it from its
trusted checkout, on a different runner. The tar stream is deterministic
(sorted entries, mtime 0, uid and gid 0, no owner names), so the two hold the
same bytes once decompressed. The gzip wrapper is written here byte for byte
(level 9, no name, mtime 0, fixed XFL and OS bytes) rather than by the
gzip module, whose header bytes vary across Python versions. The deflate
payload can still differ between zlib builds, so the bundles are compared by
their decompressed tar streams (`--compare`), not by their gzip bytes.
"""

from __future__ import annotations

import argparse
import ast
import gzip
import hashlib
import io
import json
import os
import struct
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zlib


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_FILES = (
    "collect_release_tag_rulesets.py",
    "install.sh",
    "install_core.py",
    "ios_installed_consumer.py",
    "select_release.py",
    "sdk_android_binaries.py",
    "sdk_installed_consumer.py",
    "sdk_native_binaries.py",
    "sdk_release_matrix.py",
    "sdk_target_profile.py",
    "validate_installed_sdk.py",
    "verify_release_assets.py",
    "verify_release_tag_ruleset.py",
    "verify_sdk_artifact.py",
)
SUPPORT_FILES = (
    "scripts/android_installed_consumer.py",
    "cli/vellum_browser.py",
    "apps/minimal-scene/CMakeLists.txt",
    "apps/minimal-scene/main.cpp",
    "fixtures/design-ir/revision-a.source.json",
    "fixtures/design-ir/revision-b.source.json",
    "fixtures/design-ir/pulp-emitter-generic.pulp.zip",
    "fixtures/emitter-conformance/keyed-list-18.ir.json",
    "fixtures/emitter-conformance/fidelity-scene-no-display.pulp.json",
    "fixtures/authoring-phase3/scenarios/phase3.json",
    "fixtures/authoring-phase3/src/App.tsx",
    "fixtures/authoring-phase3/src/imported-design.json",
    "fixtures/authoring-phase3/vendor/pure-esm-leaf/index.js",
    "fixtures/authoring-phase3/vendor/pure-esm-leaf/package.json",
    "fixtures/authoring-phase3/vendor/pure-esm-root/index.js",
    "fixtures/authoring-phase3/vendor/pure-esm-root/package.json",
    "web/consumer/index.html",
    "web/consumer/style.css",
    "web/consumer/text_semantics.js",
    "web/consumer/vellum_host.js",
    "web/tests/run_text_semantics_browser.py",
    "tools/rmlui/sterile-consumer/CMakeLists.txt",
    "tools/rmlui/sterile-consumer/main.cpp",
    "tools/mirror/consumer/CMakeLists.txt",
    "tools/mirror/consumer/main.cpp",
    "tools/mirror/consumer/cross_image_main.cpp",
    "tools/mirror/consumer/android-installed/AndroidManifest.xml",
    "tools/mirror/consumer/android-installed/CMakeLists.txt",
    "tools/mirror/consumer/android-installed/app.cpp",
    "tools/mirror/consumer/android-installed/java/com/vellum/VellumFileProvider.java",
    "tools/mirror/consumer/android-installed/java/com/vellum/VellumPermissions.java",
    "tools/mirror/consumer/android-installed/java/com/vellum/render/VellumGpuSurface.java",
    "tools/mirror/consumer/android-installed/java/org/example/vellumtest/HostActivity.java",
    "tools/mirror/consumer/android-installed/java/org/example/vellumtest/MainActivity.java",
    "tools/mirror/consumer/android-installed/window_host.cpp",
    "tools/mirror/consumer/android-installed/window_host.hpp",
    "tools/mirror/consumer/ios-auv3/run_ios_sim.sh",
    "tools/mirror/consumer/ios-installed/CMakeLists.txt",
    "tools/mirror/consumer/ios-installed/ExtensionInfo.plist.in",
    "tools/mirror/consumer/ios-installed/extension_main.mm",
    "tools/mirror/consumer/ios-installed/other_skia.cpp",
    "tools/mirror/consumer/ios-installed/other_skia.hpp",
    "tools/mirror/consumer/ios-installed/second_skia_main.mm",
    "tools/framework-tests/draco_decoder_test.cpp",
    "tools/framework-tests/framework_test.hpp",
    "tools/framework-tests/ios_au_editor_controller_test.mm",
    "tools/framework-tests/ios_installed_app_test.mm",
    "tools/mirror/draco-consumer/CMakeLists.txt",
    "tools/mirror/provider-conflict/CMakeLists.txt",
    "graphics/tests/test_dawn_provider_topology.py",
    "tools/mirror/verify_mirror_inertness.py",
    "tools/mirror/nm_symbols.py",
    "tools/mirror/pe_symbols.py",
    "tools/mirror/rtti_ownership.py",
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bundle_input_paths() -> tuple[str, ...]:
    return tuple(f"scripts/{path}" for path in SCRIPT_FILES) + SUPPORT_FILES


def bundle_input_paths_from_source(source: str) -> tuple[str, ...]:
    values: dict[str, tuple[str, ...]] = {}
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name) and target.id in {"SCRIPT_FILES", "SUPPORT_FILES"}:
            value = ast.literal_eval(node.value)
            if not isinstance(value, tuple) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"{target.id} is not a tuple of paths")
            values[target.id] = value
    if set(values) != {"SCRIPT_FILES", "SUPPORT_FILES"}:
        raise ValueError("bundle input declarations are incomplete")
    return tuple(f"scripts/{path}" for path in values["SCRIPT_FILES"]) + values["SUPPORT_FILES"]


def bundle_input_hashes(root: Path) -> dict[str, str]:
    return {
        relative: hashlib.sha256((root / relative).read_bytes()).hexdigest()
        for relative in bundle_input_paths()
    }


def git_bundle_input_hashes(commit: str, repo: Path | None = None) -> dict[str, str]:
    if repo is None:
        repo = ROOT
    declaration = subprocess.run(
        ["git", "show", f"{commit}:scripts/build_sterile_acceptance_bundle.py"],
        cwd=repo,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if declaration.returncode != 0:
        raise BundleInputMismatch(f"could not read bundle input declarations at {commit}")
    paths = bundle_input_paths_from_source(declaration.stdout.decode("utf-8"))
    hashes: dict[str, str] = {}
    for relative in paths:
        result = subprocess.run(
            ["git", "show", f"{commit}:{relative}"],
            cwd=repo,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        hashes[relative] = (
            hashlib.sha256(result.stdout).hexdigest() if result.returncode == 0 else "<missing>"
        )
    return hashes


def changed_bundle_inputs(current: dict[str, str], source: dict[str, str]) -> list[str]:
    return sorted(relative for relative in set(current) | set(source)
                  if current.get(relative) != source.get(relative))


class BundleInputMismatch(ValueError):
    pass


def ensure_bundle_inputs_match(current: dict[str, str], source: dict[str, str], source_label: str) -> None:
    changed = changed_bundle_inputs(current, source)
    if changed:
        files = ", ".join(changed)
        raise BundleInputMismatch(
            f"Bundle inputs changed after {source_label}: {files}. "
            "Cut the next version before retrying this release."
        )


# RFC 1952 header: magic, CM=deflate, no flags, MTIME=0, XFL=2 (level 9),
# OS=255 (unknown). Fixed, so it never depends on the Python that writes it.
GZIP_HEADER = b"\x1f\x8b\x08\x00" + struct.pack("<I", 0) + b"\x02\xff"


def write_gzip(data: bytes, output: Path) -> None:
    """Write data as one gzip member with the fixed header at level 9."""
    compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    body = compressor.compress(data) + compressor.flush()
    trailer = struct.pack("<II", zlib.crc32(data) & 0xFFFFFFFF, len(data) & 0xFFFFFFFF)
    output.write_bytes(GZIP_HEADER + body + trailer)


def tar_stream(path: Path) -> bytes:
    """The decompressed tar stream of a bundle."""
    return gzip.decompress(path.read_bytes())


def compare(first: Path, second: Path) -> list[str]:
    """Why two bundles do not hold the same tar stream; empty when they do."""
    a, b = tar_stream(first), tar_stream(second)
    if a == b:
        return []
    at = next((index for index, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return [f"{first.name} and {second.name} hold different tar streams (first difference at byte {at}, "
            f"sizes {len(a)} and {len(b)})"]


def build(output: Path) -> dict[str, object]:
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vellum-sterile-bundle-") as temporary:
        staging = Path(temporary) / "vellum-sterile-acceptance"
        staging.mkdir()
        for relative in SCRIPT_FILES:
            source = ROOT / "scripts" / relative
            destination = staging / relative
            shutil.copy2(source, destination)
        for relative in SUPPORT_FILES:
            source = ROOT / relative
            destination = staging / "sterile-support" / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        files = sorted(
            path for path in staging.rglob("*")
            if path.is_file()
        )
        manifest = {
            "schema": "vellum.sterile-acceptance-bundle.v1",
            "files": [
                {
                    "path": path.relative_to(staging).as_posix(),
                    "sha256": digest(path),
                }
                for path in files
            ],
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for path in sorted([staging, *staging.rglob("*")]):
                info = archive.gettarinfo(
                    str(path),
                    arcname=path.relative_to(staging.parent).as_posix(),
                )
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.mtime = 0
                if path.is_file():
                    with path.open("rb") as file_stream:
                        archive.addfile(info, file_stream)
                else:
                    archive.addfile(info)
        write_gzip(stream.getvalue(), output)
    return {
        "schema": "vellum.sterile-acceptance-bundle-build.v1",
        "archive": output.name,
        "sha256": digest(output),
        "fileCount": len(manifest["files"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--compare", nargs=2, type=Path, metavar=("FIRST", "SECOND"),
        help="exit 0 only when two bundles hold the same tar stream",
    )
    args = parser.parse_args()
    if args.compare:
        problems = compare(*args.compare)
        for problem in problems:
            print(f"sterile-acceptance-bundle: {problem}", file=sys.stderr)
        return 1 if problems else 0
    if args.output is None:
        parser.error("--output is required unless --compare is given")
    source_commit = os.environ.get("SOURCE_COMMIT")
    if source_commit:
        try:
            ensure_bundle_inputs_match(
                bundle_input_hashes(ROOT),
                git_bundle_input_hashes(source_commit),
                os.environ.get("RELEASE_TAG", source_commit),
            )
        except (BundleInputMismatch, ValueError) as error:
            print(f"::error::{error}", file=sys.stderr)
            return 1
    result = build(args.output)
    if args.json:
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    else:
        print(f"Built {result['archive']} ({result['fileCount']} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
