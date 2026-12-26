#!/usr/bin/env python3
"""Assemble macOS universal release archives from verified architecture legs."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
from zipfile import ZipFile, ZipInfo
import stat
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sdk_release_matrix import reject_duplicates
from sdk_target_profile import universal_leg_profile


ARCHIVES = ("vellum-sdk", "vellum-gpu-runtime", "vellum-rmlui-sdk")
MACHO_MAGICS = {
    b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
    b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",
}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_attested_digest(archive: Path, record: Path | None) -> None:
    if record is None:
        return
    value = json.loads(record.read_text(encoding="utf-8"))
    expected = value.get("sha256", value.get("artifact_sha256"))
    if not isinstance(expected, str) or expected != digest(archive):
        raise ValueError(f"attested digest mismatch for {archive.name}")


def macho(data: bytes) -> bool:
    return data[:4] in MACHO_MAGICS


def read_archive(path: Path) -> tuple[dict[str, tuple[bytes, int]], set[str]]:
    files: dict[str, tuple[bytes, int]] = {}
    directories: set[str] = set()
    with tarfile.open(path, "r:gz") as archive:
        for member in archive.getmembers():
            if member.name.startswith("/") or "\\" in member.name or ".." in member.name.split("/"):
                raise ValueError(f"unsafe archive member: {member.name}")
            if member.isdir():
                directories.add(member.name)
            elif member.isfile():
                stream = archive.extractfile(member)
                if stream is None:
                    raise ValueError(f"unreadable archive member: {member.name}")
                files[member.name] = (stream.read(), member.mode)
            else:
                raise ValueError(f"unsupported archive member: {member.name}")
    return files, directories


def canonical_archive(path: Path, files: dict[str, tuple[bytes, int]], directories: set[str]) -> None:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name in sorted((*directories, *files)):
            info = tarfile.TarInfo(name)
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = 0
            if name in directories:
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                archive.addfile(info)
            else:
                data, mode = files[name]
                info.mode = mode
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    with path.open("wb") as output, gzip.GzipFile(fileobj=output, mode="wb", filename="", mtime=0) as zipped:
        zipped.write(raw.getvalue())


def payload_record(name: str, data: bytes, mode: int) -> dict[str, object]:
    return {"path": name, "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data), "executable": bool(mode & 0o100)}


def sdk_metadata(files: dict[str, tuple[bytes, int]], target: str) -> dict:
    value = json.loads(files["metadata.json"][0], object_pairs_hook=reject_duplicates)
    expected = [payload_record(name, *files[name]) for name in sorted(files) if name != "metadata.json"]
    if value.get("files") != expected or value.get("target") != target:
        raise ValueError(f"SDK payload manifest differs for {target}")
    from install_core import validate_node_runtime
    validate_node_runtime({name: data for name, (data, _) in files.items()},
                          {row["path"]: row for row in expected}, target)
    profile = universal_leg_profile(target)
    commands = value.get("capabilities", {}).get("targets", {}).get("macos", {}).get("commands", {})
    if set(commands) != {"build", "run", "test", "capture", "package"} or any(
            enabled is not profile.application for enabled in commands.values()):
        raise ValueError("universal assembly requires matching native-application profiles")
    return value


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def merge_node_provenance(arm: bytes, intel: bytes, combined: dict) -> bytes:
    from install_core import validate_node_runtime

    sources = {}
    for target, data in (("darwin-arm64", arm), ("darwin-x64", intel)):
        value = json.loads(data, object_pairs_hook=reject_duplicates)
        sources[target] = value
    if sources["darwin-arm64"]["version"] != sources["darwin-x64"]["version"]:
        raise ValueError("Node versions differ between universal legs")
    result = {"schema": "vellum.node-universal-provenance.v1", "sources": sources,
              "binary_sha256": hashlib.sha256(combined["node/bin/node"][0]).hexdigest()}
    contents = {name: data for name, (data, _) in combined.items() if name.startswith("node/")}
    contents["node/provenance.json"] = json_bytes(result)
    records = {name: payload_record(name, data, 0o755) for name, data in contents.items()}
    validate_node_runtime(contents, records, "darwin-universal")
    return contents["node/provenance.json"]


# npm packages that carry one architecture's executable. The files each may
# hold are listed for esbuild; TypeScript's many declaration files must match
# between the two packages instead.
NPM_BINARIES = (
    ("esbuild", "@esbuild/darwin-", "bin/esbuild", {"package.json", "README.md", "bin/esbuild"}),
    ("typescript", "@typescript/typescript-darwin-", "lib/tsc", None),
)


def reconcile_npm_binaries(arm: dict, intel: dict, arm_dirs: set, intel_dirs: set) -> None:
    """Retain both npm package identities, with a universal executable at each path."""
    lock_path = "ui/node_modules/.package-lock.json"
    locks = [json.loads(files[lock_path][0], object_pairs_hook=reject_duplicates) for files in (arm, intel)]
    combined = {}
    for label, stem, binary, expected in NPM_BINARIES:
        roots = [f"ui/node_modules/{stem}{cpu}/" for cpu in ("arm64", "x64")]
        paths = [{name[len(root):] for name in files if name.startswith(root)}
                 for files, root in zip((arm, intel), roots)]
        if paths[0] != paths[1] or not paths[0] >= {"package.json", "README.md", binary} or (
                expected and paths[0] != expected):
            raise ValueError(f"universal application leg has incomplete {label} package")
        packages = []
        for files, root, cpu in zip((arm, intel), roots, ("arm64", "x64")):
            package = json.loads(files[root + "package.json"][0], object_pairs_hook=reject_duplicates)
            if package.get("name") != stem + cpu or package.get("cpu") != [cpu] or package.get("os") != ["darwin"]:
                raise ValueError(f"{label} package architecture differs")
            packages.append(package)
        varying = {"name", "cpu"}
        if label == "esbuild":
            varying.add("description")
            for package, system in zip(packages, ("macOS ARM 64-bit", "macOS 64-bit")):
                if package.get("description") != f"The {system} binary for esbuild, a JavaScript bundler.":
                    raise ValueError("esbuild package description differs")
        if {k: v for k, v in packages[0].items() if k not in varying} != {
                k: v for k, v in packages[1].items() if k not in varying}:
            raise ValueError(f"{label} package versions or metadata differ")
        for relative in sorted(paths[0]):
            left, right = arm[roots[0] + relative], intel[roots[1] + relative]
            if relative == binary:
                arm[roots[1] + relative] = left
                intel[roots[0] + relative] = right
                continue
            if relative not in ("package.json", "README.md") and left != right:
                raise ValueError(f"{label} package file differs between architectures: {relative}")
            arm[roots[1] + relative] = right
            intel[roots[0] + relative] = left
        for root in roots:
            for relative in paths[0]:
                for directory in Path(root + relative).parents:
                    if str(directory).startswith(root.rstrip("/")):
                        arm_dirs.add(str(directory))
                        intel_dirs.add(str(directory))
        for lock, package, cpu in zip(locks, packages, ("arm64", "x64")):
            entry = lock["packages"].pop(f"node_modules/{stem}{cpu}")
            if entry.get("version") != package["version"] or entry.get("cpu") != package["cpu"] or entry.get("os") != ["darwin"]:
                raise ValueError(f"npm {label} lock differs from package")
            combined[f"node_modules/{stem}{cpu}"] = entry
    if locks[0] != locks[1] or arm[lock_path][1] != intel[lock_path][1]:
        raise ValueError("npm installed lock differs outside the architecture packages")
    locks[0]["packages"].update(combined)
    arm[lock_path] = intel[lock_path] = (json_bytes(locks[0]), arm[lock_path][1])


def reconcile_package_config(arm: dict, intel: dict) -> None:
    """Let the CMake package accept either architecture, or both, which the joined libraries now carry."""
    name = "sdk/lib/cmake/Vellum/VellumConfig.cmake"
    line = 'set(_vellum_package_architectures "{}")\n'
    for files, architecture in ((arm, "arm64"), (intel, "x86_64")):
        data, mode = files[name]
        own = line.format(architecture).encode()
        if data.count(own) != 1:
            raise ValueError(f"CMake package config does not declare exactly {architecture}")
        files[name] = (data.replace(own, line.format("arm64;x86_64").encode()), mode)


def combine_sidecar(arm: Path, intel: Path, output: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="vellum-universal-symbols-") as temporary:
        root = Path(temporary)
        inputs = []
        for index, path in enumerate((arm, intel)):
            files = {}
            with ZipFile(path) as bundle:
                prefix = path.name.removesuffix(".zip") + "/"
                for entry in bundle.infolist():
                    if not entry.filename.startswith(prefix) or ".." in entry.filename.split("/"):
                        raise ValueError("unsafe provider dSYM path")
                    if not entry.is_dir():
                        name = entry.filename[len(prefix):]
                        if name in files or stat.S_IFMT(entry.external_attr >> 16) != stat.S_IFREG:
                            raise ValueError("invalid provider dSYM file")
                        files[name] = (bundle.read(entry), 0o644)
            if len(files) != 2 or "Contents/Info.plist" not in files or len([
                    name for name in files if name.startswith("Contents/Resources/DWARF/")]) != 1:
                raise ValueError(f"incomplete provider dSYM: {sorted(files)}")
            # dsymutil derives the bundle identifier from the bundle's own name.
            own, joined = (name.removesuffix(".dSYM.zip").encode() for name in (path.name, output.name))
            plist, mode = files["Contents/Info.plist"]
            if plist.count(own) != 1:
                raise ValueError("provider dSYM identifier does not name its own bundle")
            files["Contents/Info.plist"] = (plist.replace(own, joined), mode)
            archive = root / f"{index}.tar.gz"
            canonical_archive(archive, files, set())
            inputs.append(archive)
        merged = root / "merged.tar.gz"
        combine_archive(*inputs, merged)
        files, _ = read_archive(merged)
        with ZipFile(output, "w") as bundle:
            for name, (data, mode) in sorted(files.items()):
                info = ZipInfo(output.name.removesuffix(".zip") + "/" + name)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | mode) << 16
                bundle.writestr(info, data)


CMAKE_POLICY_RANGE = re.compile(rb"^cmake_policy\(VERSION (\d+(?:\.\d+)+)\.\.\.(\d+)\.(\d+)\)$", re.M)


def reconcile_cmake_exports(arm: dict, intel: dict) -> None:
    """Give both legs' exported targets files the older leg's policy ceiling.

    CMake writes its own version there. Both legs are built with the pinned
    CMake now, but legs of an older source may differ. The ceiling only limits
    which newer policies a consumer's CMake turns on. A file that differs in
    anything else is left for the caller to refuse.
    """
    for name in sorted(set(arm) & set(intel)):
        if not (name.startswith("sdk/") and name.endswith("Targets.cmake")):
            continue
        ranges = [CMAKE_POLICY_RANGE.findall(files[name][0]) for files in (arm, intel)]
        if any(len(found) != 1 for found in ranges):
            continue
        (floor, *ceiling), (intel_floor, *intel_ceiling) = (found[0] for found in ranges)
        if floor != intel_floor:
            continue
        older = b".".join(min(ceiling, intel_ceiling, key=lambda version: [int(part) for part in version]))
        line = b"cmake_policy(VERSION " + floor + b"..." + older + b")"
        for files in (arm, intel):
            data, mode = files[name]
            files[name] = (CMAKE_POLICY_RANGE.sub(line, data), mode)


def combine_archive(arm: Path, intel: Path, output: Path) -> dict[str, object]:
    arm_files, arm_dirs = read_archive(arm)
    intel_files, intel_dirs = read_archive(intel)
    metadata = None
    special = set()
    if "metadata.json" in arm_files and "metadata.json" in intel_files:
        arm_metadata = sdk_metadata(arm_files, "darwin-arm64")
        intel_metadata = sdk_metadata(intel_files, "darwin-x64")
        metadata = {key: value for key, value in arm_metadata.items() if key not in ("files", "target")}
        if metadata != {key: value for key, value in intel_metadata.items() if key not in ("files", "target")}:
            raise ValueError("SDK profile or source metadata differs between universal legs")
        special = {"metadata.json", "node/provenance.json"}
        reconcile_npm_binaries(arm_files, intel_files, arm_dirs, intel_dirs)
        reconcile_package_config(arm_files, intel_files)
    if set(arm_files) != set(intel_files) or arm_dirs != intel_dirs:
        missing_arm = sorted(set(intel_files) - set(arm_files))
        missing_intel = sorted(set(arm_files) - set(intel_files))
        raise ValueError(f"slice file set differs: missing arm64={missing_arm}, missing x86_64={missing_intel}")
    reconcile_cmake_exports(arm_files, intel_files)
    combined: dict[str, tuple[bytes, int]] = {}
    with tempfile.TemporaryDirectory(prefix="vellum-universal-") as temporary:
        root = Path(temporary)
        for name in sorted(arm_files):
            arm_data, arm_mode = arm_files[name]
            intel_data, intel_mode = intel_files[name]
            if name in special:
                if arm_mode != intel_mode:
                    raise ValueError(f"file mode differs between slices: {name}")
                continue
            if macho(arm_data) != macho(intel_data):
                raise ValueError(f"Mach-O slice mismatch for {name}")
            if macho(arm_data) or (arm_data.startswith(b"!<arch>\n") and intel_data.startswith(b"!<arch>\n")):
                arm_path, intel_path, merged = root / "arm", root / "intel", root / "merged"
                arm_path.write_bytes(arm_data)
                intel_path.write_bytes(intel_data)
                try:
                    subprocess.run(["lipo", "-create", str(arm_path), str(intel_path), "-output", str(merged)],
                                   check=True, capture_output=True, text=True)
                except (OSError, subprocess.CalledProcessError) as error:
                    detail = getattr(error, "stderr", "") or str(error)
                    raise ValueError(f"lipo failed for {name}: {detail.strip()}") from error
                data = merged.read_bytes()
            elif arm_data != intel_data:
                raise ValueError(f"non-Mach-O file differs between slices: {name}")
            else:
                data = arm_data
            if arm_mode != intel_mode:
                raise ValueError(f"file mode differs between slices: {name}")
            combined[name] = (data, arm_mode)
    if metadata is not None:
        node = "node/provenance.json"
        combined[node] = (merge_node_provenance(arm_files[node][0], intel_files[node][0], combined), arm_files[node][1])
        metadata["target"] = "darwin-universal"
        metadata["files"] = [payload_record(name, *combined[name]) for name in sorted(combined)]
        combined["metadata.json"] = (json_bytes(metadata), arm_files["metadata.json"][1])
    canonical_archive(output, combined, arm_dirs)
    return {"archive": output.name, "arm64_sha256": digest(arm), "x86_64_sha256": digest(intel),
            "sha256": digest(output), "files": len(combined)}


def assemble(arm_dir: Path, intel_dir: Path, output_dir: Path, version: str,
             arm_verification: Path | None = None, intel_verification: Path | None = None) -> dict[str, object]:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("invalid release version")
    output_dir.mkdir(parents=True, exist_ok=True)
    records = []
    # Intel publishes only the main SDK archive; companions have no Intel leg.
    for kind in ARCHIVES[:1]:
        arm = arm_dir / f"{kind}-{version}-darwin-arm64.tar.gz"
        intel = intel_dir / f"{kind}-{version}-darwin-x64.tar.gz"
        if not arm.is_file() or not intel.is_file():
            raise ValueError(f"universal assembly requires both verified {kind} archives")
        verify_attested_digest(arm, arm_verification)
        verify_attested_digest(intel, intel_verification)
        output = output_dir / f"{kind}-{version}-darwin-universal.tar.gz"
        records.append(combine_archive(arm, intel, output))
    receipt = {"schema": "vellum.sdk-universal-assembly.v1", "target": "darwin-universal",
               "version": version, "source_archives": records,
               "archives": {record["archive"]: {"sha256": record["sha256"], "files": record["files"]}
                           for record in records},
               "source_digests": {"darwin-arm64": {r["archive"]: r["arm64_sha256"] for r in records},
                                  "darwin-x64": {r["archive"]: r["x86_64_sha256"] for r in records}}}
    (output_dir / "universal-assembly-verification.json").write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return receipt


def stage_view_audio(root: Path) -> None:
    """Reuse the authenticated arm64 input after checking its bytes against the release pin."""
    from fetch_view_audio_archive import check_descriptor, fetch_receipt
    from sdk_release_matrix import PULP_REPOSITORY

    descriptor, descriptor_digest = check_descriptor(root / "release-source-pin", PULP_REPOSITORY)
    source = root / "gpu/darwin-arm64/pulp-view-audio/libpulp-view-audio.a"
    if digest(source) != descriptor["archive"]["sha256"]:
        raise ValueError("universal validation view-audio bytes differ from the release pin")
    destination = root / "pulp-view-audio"
    destination.mkdir()
    shutil.copy2(source, destination / source.name)
    (root / "pulp-view-audio-archive.json").write_bytes(
        json_bytes(fetch_receipt(descriptor, descriptor_digest, destination)))


def validate_release(root: Path, version: str, commit: str) -> None:
    """Run the same archive, installed-consumer and debug gates as the thin SDKs."""
    from sdk_release_matrix import (INSTALLERS, RECEIPTS, assess_sdk, checksum_line,
                                    sdk_assets, trusted_leg, validate_provider_sidecar, verify_sdk)
    from verify_sdk_artifact import verify

    stage_view_audio(root)
    scripts = Path(__file__).resolve().parent
    platform = "darwin-universal"
    gpu = root / "gpu" / platform
    trusted = trusted_leg(root, platform)
    trusted.mkdir(parents=True)
    assets = sdk_assets(version, platform)
    archive = gpu / assets[0]
    for name in INSTALLERS:
        shutil.copy2(root / "trusted" / name, gpu / name)
    shutil.copy2(root / "pulp-view-audio-archive.json", gpu / "pulp-view-audio-archive.json")
    shutil.copy2(root / "pulp-view-audio-archive.json", trusted / "pulp-view-audio-archive.json")
    (gpu / "SHA256SUMS").write_text("".join(sorted(
        checksum_line(gpu / name) for name in (*assets, *INSTALLERS))))
    record = verify(archive, gpu / "SHA256SUMS")
    assess_sdk(record, RECEIPTS[0][1], record["sha256"], version, platform, commit)
    (trusted / RECEIPTS[0][0]).write_bytes(json_bytes(record))
    debug = validate_provider_sidecar(archive, gpu / assets[1])
    (trusted / "trusted-provider-debug.json").write_bytes(json_bytes(debug))
    bundle = root / "universal-sterile.tar.gz"
    subprocess.run([sys.executable, str(scripts / "build_sterile_acceptance_bundle.py"),
                    "--output", str(bundle)], check=True)
    sterile = root / "universal-sterile"
    sterile.mkdir()
    with tarfile.open(bundle, "r:gz") as handle:
        handle.extractall(sterile, filter="data")
    validator = sterile / "vellum-sterile-acceptance/validate_installed_sdk.py"
    subprocess.run([sys.executable, str(validator), "--archive", str(archive),
                    "--checksums", str(gpu / "SHA256SUMS"),
                    "--forbid-path", str(scripts.parent), "--runner-search-root", str(sterile),
                    "--view-audio-archive", str(root / "pulp-view-audio/libpulp-view-audio.a"),
                    "--require-gpu-claims", "--output", str(trusted / RECEIPTS[1][0])], check=True)
    verify_sdk(root, version, platform, commit)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm64-dir", type=Path, required=True)
    parser.add_argument("--x64-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--release-root", type=Path)
    parser.add_argument("--source-commit")
    parser.add_argument("--arm64-verification", type=Path)
    parser.add_argument("--x64-verification", type=Path)
    args = parser.parse_args()
    try:
        if args.release_root:
            if not args.source_commit:
                raise ValueError("release validation requires a source commit")
            for directory, target in ((args.arm64_dir, "darwin-arm64"), (args.x64_dir, "darwin-x64")):
                files, _ = read_archive(directory / f"vellum-sdk-{args.version}-{target}.tar.gz")
                sdk_metadata(files, target)
        result = assemble(args.arm64_dir, args.x64_dir, args.output_dir, args.version,
                          args.arm64_verification, args.x64_verification)
        if args.release_root:
            sidecar = f"vellum-sdk-{args.version}-{{}}-provider.dSYM.zip"
            combine_sidecar(args.arm64_dir / sidecar.format("darwin-arm64"),
                            args.x64_dir / sidecar.format("darwin-x64"),
                            args.output_dir / sidecar.format("darwin-universal"))
            validate_release(args.release_root, args.version, args.source_commit)
    except (OSError, ValueError, tarfile.TarError) as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
