#!/usr/bin/env python3
"""The steps sdk-desktop-release.yml runs to build one Linux or Windows release SDK.

The workflow runs on three operating systems, so the parts that would need a
different shell command on each are here: selecting the legs, downloading the
locked renderer, staging the release files, checking the machine type and
recording which job built the archive. The release decision is not made here;
sdk_release_matrix.py judges what this produces, from main's checkout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from typing import Mapping

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(ROOT / "tools/mirror"))
import sdk_release_matrix as release  # noqa: E402
from retrying_download import DownloadError, download_with_retry  # noqa: E402
from sdk_native_binaries import check_elf_image, check_pe_image  # noqa: E402
from sdk_target_profile import ArtifactError, DESKTOP_RELEASE_LEGS  # noqa: E402

LOCK = ROOT / "gpu-runtime/renderer-lock.json"
RENDERER_REPOSITORY = "https://github.com/danielraffel/skia-builder"
RENDERER_ASSETS = {
    "linux-x64": "skia-build-linux-x64-gpu-release.zip",
    "linux-arm64": "skia-build-linux-arm64-gpu-release.zip",
    "windows-x64": "skia-build-win-x64-gpu-release.zip",
}
# What the installed validation reads from a Visual Studio developer shell.
MSVC_VARIABLES = ("INCLUDE", "LIB", "LIBPATH", "VCINSTALLDIR", "VCToolsInstallDir", "VCToolsVersion",
                  "VSINSTALLDIR", "WindowsSdkDir", "WindowsSDKVersion", "VSCMD_ARG_TGT_ARCH")


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def select(event: str, requested: str) -> list[str]:
    """The legs to build: a tag push builds the enabled ones, a manual run the one it names."""
    if event == "push":
        return [platform for platform, row in DESKTOP_RELEASE_LEGS.items() if row["enabled"]]
    if event != "workflow_dispatch" or requested not in DESKTOP_RELEASE_LEGS:
        raise ValueError(f"no desktop SDK leg for event {event!r} and platform {requested!r}")
    return [requested]


def renderer_coordinates(lock: dict, platform: str) -> tuple[str, str]:
    """The URL and SHA-256 of a platform's locked renderer archive."""
    row = lock["platforms"][platform]
    milestone = lock["milestone"]
    tag, asset, digest = row.get("release", milestone), row["asset"], row["sha256"]
    if (lock["builder"]["repository"] != RENDERER_REPOSITORY or asset != RENDERER_ASSETS[platform]
            or not re.fullmatch(r"chrome/m[0-9]+", milestone)
            or not re.fullmatch(re.escape(milestone) + r"(-attested\.[0-9]+)?", tag)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise ValueError(f"the renderer lock names an unexpected {platform} archive")
    return f"{RENDERER_REPOSITORY}/releases/download/{tag}/{asset}", digest


def fetch_renderer(platform: str, directory: Path) -> Path:
    url, digest = renderer_coordinates(release.read_json(LOCK), platform)
    directory.mkdir(parents=True)
    archive = directory / RENDERER_ASSETS[platform]
    download_with_retry(url, archive)
    if file_sha256(archive) != digest:
        raise ValueError(f"the {platform} renderer archive does not match its lock row")
    return archive


def sdk_archive(platform: str, directory: Path) -> Path:
    archives = list(directory.glob(f"vellum-sdk-*-{platform}.tar.gz"))
    if len(archives) != 1:
        raise ValueError(f"expected one {platform} SDK archive in {directory}, found {len(archives)}")
    return archives[0]


def check_architecture(platform: str, archive: Path) -> int:
    """Require every native image in the archive to be built for the platform's machine."""
    magic, check = ((b"MZ", check_pe_image) if platform.startswith("windows-") else (b"\x7fELF", check_elf_image))
    count = 0
    with tarfile.open(archive, "r:gz") as package:
        for member in package:
            if not member.isfile():
                continue
            with package.extractfile(member) as stream:
                if stream.read(len(magic)) != magic:
                    continue
                stream.seek(0)
                check(stream.read(), Path(member.name), platform)
            count += 1
    if not count:
        raise ValueError(f"the {platform} SDK archive holds no native images")
    return count


def stage(platform: str, directory: Path, view_audio_receipt: Path, scripts: Path = SCRIPT_DIR) -> None:
    """Put the installers, the release checksums and the view-audio receipt beside the archive."""
    archive = sdk_archive(platform, directory)
    pins = (scripts / "INSTALLER_SHA256SUMS").read_text(encoding="ascii")
    installers = [scripts / name for name in release.INSTALLERS]
    if sorted(pins.splitlines(True)) != sorted(release.checksum_line(path) for path in installers):
        raise ValueError("the installers do not match INSTALLER_SHA256SUMS")
    for path in installers:
        shutil.copyfile(path, directory / path.name)
    shutil.copyfile(view_audio_receipt, directory / "pulp-view-audio-archive.json")
    lines = sorted(release.checksum_line(directory / name) for name in (archive.name, *release.INSTALLERS))
    (directory / "SHA256SUMS").write_bytes("".join(lines).encode("ascii"))


def bind(platform: str, directory: Path, renderer: Path, env: Mapping[str, str]) -> None:
    """Record the renderer archive, the lock and the job this SDK was built by."""
    run_id, attempt = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"])
    source, name = env["GITHUB_SHA"], release.desktop_job(platform)
    pages = release.gh_json("--paginate", "--slurp",
                            f"repos/{env['GITHUB_REPOSITORY']}/actions/runs/{run_id}/attempts/{attempt}"
                            "/jobs?per_page=100")
    jobs = [job for page in pages for job in page["jobs"] if job.get("name") == name]
    if len(jobs) != 1 or not release.positive_count(jobs[0].get("id")) or jobs[0].get("head_sha") != source:
        raise ValueError(f"expected exactly one {name} job for {source}")
    digest = file_sha256(renderer)
    if digest != renderer_coordinates(release.read_json(LOCK), platform)[1]:
        raise ValueError(f"the {platform} renderer archive does not match its lock row")
    value = {"schema": "vellum.renderer-leg-binding.v1", "platform": platform, "source_job": name,
             "source_job_id": jobs[0]["id"], "source_run_id": run_id, "source_run_attempt": attempt,
             "source_commit": source, "renderer_archive_sha256": digest, "renderer_lock_sha256": file_sha256(LOCK)}
    (directory / "renderer-binding.json").write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def developer_environment(before: Mapping[str, str], listing: str) -> tuple[dict[str, str], list[str]]:
    """The variables and new PATH entries a `set` listing from a developer shell adds."""
    after = dict(line.split("=", 1) for line in listing.splitlines() if "=" in line[1:])
    folded = {name.upper(): value for name, value in after.items()}
    variables = {name: folded[name.upper()] for name in MSVC_VARIABLES if name.upper() in folded}
    if any(name not in variables for name in ("INCLUDE", "LIB", "VCToolsInstallDir")):
        raise ValueError("the Visual Studio developer shell set no compiler environment")
    known = {entry.casefold() for name, value in before.items() if name.upper() == "PATH" for entry in value.split(";")}
    return variables, [entry for entry in folded.get("PATH", "").split(";") if entry and entry.casefold() not in known]


def export_msvc(env: Mapping[str, str]) -> None:
    """Give the job's later steps the x64 compiler, linker and dumpbin."""
    installer = Path(env.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft Visual Studio/Installer"
    found = subprocess.run([str(installer / "vswhere.exe"), "-latest", "-products", "*", "-requires",
                            "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
                           check=True, capture_output=True, text=True).stdout.strip()
    script = Path(found) / "VC/Auxiliary/Build/vcvars64.bat"
    if not found or not script.is_file():
        raise ValueError("no Visual Studio installation with the x64 tools")
    listing = subprocess.run(f'cmd /d /s /c ""{script}" >nul && set"', check=True, capture_output=True, text=True).stdout
    variables, entries = developer_environment(env, listing)
    with open(env["GITHUB_ENV"], "a", encoding="utf-8", newline="\n") as output:
        output.writelines(f"{name}={value}\n" for name, value in variables.items())
    with open(env["GITHUB_PATH"], "a", encoding="utf-8", newline="\n") as output:
        # The runner puts a later line ahead of an earlier one.
        output.writelines(f"{entry}\n" for entry in reversed(entries))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("select").add_argument("--platform", default="")
    for name in ("fetch-renderer", "check-architecture", "stage", "bind"):
        commands.add_parser(name).add_argument("--platform", required=True, choices=sorted(DESKTOP_RELEASE_LEGS))
    for name in ("fetch-renderer", "check-architecture", "stage", "bind"):
        commands.choices[name].add_argument("--directory", type=Path, required=True)
    commands.choices["stage"].add_argument("--view-audio-receipt", type=Path, required=True)
    commands.choices["bind"].add_argument("--renderer", type=Path, required=True)
    commands.add_parser("export-msvc")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(newline="\n")  # bash reads these lines on Windows too
    try:
        if args.command == "select":
            print(json.dumps(select(os.environ["GITHUB_EVENT_NAME"], args.platform)))
        elif args.command == "fetch-renderer":
            print(fetch_renderer(args.platform, args.directory).as_posix())
        elif args.command == "check-architecture":
            count = check_architecture(args.platform, sdk_archive(args.platform, args.directory))
            print(f"{count} native images are built for {args.platform}")
        elif args.command == "stage":
            stage(args.platform, args.directory, args.view_audio_receipt)
        elif args.command == "bind":
            bind(args.platform, args.directory, args.renderer, os.environ)
        else:
            export_msvc(os.environ)
    except (ArtifactError, DownloadError, KeyError, OSError, TypeError, ValueError, tarfile.TarError,
            subprocess.SubprocessError) as error:
        print(f"desktop SDK producer: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
