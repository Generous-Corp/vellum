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


def combine_archive(arm: Path, intel: Path, output: Path) -> dict[str, object]:
    arm_files, arm_dirs = read_archive(arm)
    intel_files, intel_dirs = read_archive(intel)
    if set(arm_files) != set(intel_files) or arm_dirs != intel_dirs:
        missing_arm = sorted(set(intel_files) - set(arm_files))
        missing_intel = sorted(set(arm_files) - set(intel_files))
        raise ValueError(f"slice file set differs: missing arm64={missing_arm}, missing x86_64={missing_intel}")
    combined: dict[str, tuple[bytes, int]] = {}
    with tempfile.TemporaryDirectory(prefix="vellum-universal-") as temporary:
        root = Path(temporary)
        for name in sorted(arm_files):
            arm_data, arm_mode = arm_files[name]
            intel_data, intel_mode = intel_files[name]
            if macho(arm_data) != macho(intel_data):
                raise ValueError(f"Mach-O slice mismatch for {name}")
            if macho(arm_data):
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
    canonical_archive(output, combined, arm_dirs)
    return {"archive": output.name, "arm64_sha256": digest(arm), "x86_64_sha256": digest(intel),
            "sha256": digest(output), "files": len(combined)}


def assemble(arm_dir: Path, intel_dir: Path, output_dir: Path, version: str,
             arm_verification: Path | None = None, intel_verification: Path | None = None) -> dict[str, object]:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("invalid release version")
    output_dir.mkdir(parents=True, exist_ok=True)
    records = []
    for kind in ARCHIVES:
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
               "source_digests": {"darwin-arm64": {r["archive"]: r["arm64_sha256"] for r in records},
                                  "darwin-x64": {r["archive"]: r["x86_64_sha256"] for r in records}}}
    (output_dir / "universal-assembly-verification.json").write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for kind in ("vellum-gpu-runtime", "vellum-rmlui-sdk"):
        archive_path = output_dir / f"{kind}-{version}-darwin-universal.tar.gz"
        (output_dir / f"{kind}.sha256").write_text(
            f"{digest(archive_path)}  {archive_path.name}\n", encoding="ascii")
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm64-dir", type=Path, required=True)
    parser.add_argument("--x64-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--arm64-verification", type=Path)
    parser.add_argument("--x64-verification", type=Path)
    args = parser.parse_args()
    try:
        result = assemble(args.arm64_dir, args.x64_dir, args.output_dir, args.version,
                          args.arm64_verification, args.x64_verification)
    except (OSError, ValueError, tarfile.TarError) as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
