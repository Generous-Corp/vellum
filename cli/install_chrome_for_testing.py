#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Install the pinned Chrome for Testing and matching headless shell."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import stat
import tempfile
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

from vellum_browser import sha256


VERSION = "151.0.7922.47"
BASE_URL = "https://storage.googleapis.com/chrome-for-testing-public"
PLATFORMS = {
    ("Darwin", "arm64"): "mac-arm64",
    ("Darwin", "x86_64"): "mac-x64",
    ("Linux", "x86_64"): "linux64",
    ("Windows", "AMD64"): "win64",
}
CHROME = {
    "mac-arm64": (
        "chrome-mac-arm64.zip",
        "9529990b6afd9867a862c7a5bff2a4a8eef84614d910acac22e4c5fa5c24daee",
        "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    ),
    "mac-x64": (
        "chrome-mac-x64.zip",
        "90f49258b8929867640ca59cf138191d25b4b34759e1509687e59a66be9ac99b",
        "chrome-mac-x64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    ),
    "linux64": (
        "chrome-linux64.zip",
        "14ac03a67e154e3f8bbc57e03ef03315fda8fedff8e045eee8b31500283a33f4",
        "chrome-linux64/chrome",
    ),
    "win64": (
        "chrome-win64.zip",
        "fc77bb98b550b7da23b14edfa282b59a022e7fdb075ac7625d2a5152ceb22396",
        "chrome-win64/chrome.exe",
    ),
}
SHELL = {
    "mac-arm64": (
        "chrome-headless-shell-mac-arm64.zip",
        "0bf92463e337d207792b6ba460a06db1d40ab048e72f80cf608942cd7885552f",
        "chrome-headless-shell-mac-arm64/chrome-headless-shell",
    ),
    "mac-x64": (
        "chrome-headless-shell-mac-x64.zip",
        "c59bae764cfd38c6f26b076f19bee73dea6f8aa416781ce7467bf363db9e3996",
        "chrome-headless-shell-mac-x64/chrome-headless-shell",
    ),
    "linux64": (
        "chrome-headless-shell-linux64.zip",
        "e60f546a64ecc6b5b5ddbde7b47f1304fc8fdba9ea65fd63c16bbc994787b3d5",
        "chrome-headless-shell-linux64/chrome-headless-shell",
    ),
    "win64": (
        "chrome-headless-shell-win64.zip",
        "26f826217d9b6b626c000daa12a939d53b92aadd810dcec5d4fcf8ef5dc7498f",
        "chrome-headless-shell-win64/chrome-headless-shell.exe",
    ),
}


def managed_root() -> Path:
    home = Path(os.environ.get("VELLUM_HOME") or Path.home() / ".vellum")
    return home / "tools" / "chrome-for-testing"


def download(url: str, destination: Path) -> None:
    with urlopen(url, timeout=60) as response, destination.open("xb") as output:
        shutil.copyfileobj(response, output)


def contained(path: Path, root: Path) -> bool:
    return path.resolve(strict=True).is_relative_to(root.resolve(strict=True))


def extract_archive(archive: Path, destination: Path, archive_root: str) -> None:
    links = []
    seen = set()
    with ZipFile(archive) as bundle:
        members = bundle.infolist()
        if not members or len(members) > 100_000:
            raise ValueError("unexpected Chrome archive entry count")
        for member in members:
            raw = member.filename.removesuffix("/")
            parts = raw.split("/")
            if (parts[0] != archive_root or any(part in ("", ".", "..") for part in parts)
                    or any(char in raw for char in ("\\", ":", "\x00"))
                    or member.orig_filename != member.filename
                    or raw in seen):
                raise ValueError(f"unsafe Chrome archive path: {raw!r}")
            seen.add(raw)
            output = destination.joinpath(*parts)
            mode = member.external_attr >> 16
            if member.is_dir():
                output.mkdir(parents=True, exist_ok=True)
            elif stat.S_ISLNK(mode):
                if member.file_size > 4096:
                    raise ValueError(f"oversized Chrome archive link: {raw!r}")
                target = bundle.read(member).decode()
                if (not target or PurePosixPath(target).is_absolute()
                        or any(char in target for char in ("\\", ":", "\x00"))):
                    raise ValueError(f"unsafe Chrome archive link: {raw!r}")
                links.append((output, target))
            elif stat.S_IFMT(mode) in (0, stat.S_IFREG):
                output.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(member) as source, output.open("xb") as handle:
                    shutil.copyfileobj(source, handle)
                output.chmod(0o755 if mode & 0o111 else 0o644)
            else:
                raise ValueError(f"unsupported Chrome archive entry: {raw!r}")

    # macOS framework links refer to files within the verified bundle.
    for output, _ in links:
        output.parent.mkdir(parents=True, exist_ok=True)
    for output, target in links:
        output.symlink_to(target)
    for output, _ in links:
        if not contained(output, destination / archive_root):
            raise ValueError(f"Chrome archive link leaves its bundle: {output.name}")


def verify_executable(bundle: Path, relative: str) -> Path:
    executable = bundle / relative
    if (executable.is_symlink() or not executable.is_file()
            or not contained(executable, bundle) or not os.access(executable, os.X_OK)):
        raise ValueError(f"missing Chrome archive executable: {relative}")
    return executable


def install(root: Path, host: str, fetch=download) -> Path:
    chrome, shell = CHROME[host], SHELL[host]
    release = root / VERSION
    destination = release / host
    record = json.dumps({"schema": 1, "version": VERSION, "platform": host,
                         "executable": chrome[2], "headless_shell": shell[2]}, separators=(",", ":")) + "\n"
    release.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink() or release.is_symlink():
        raise ValueError("managed Chrome path is a symbolic link")

    if not destination.exists():
        with tempfile.TemporaryDirectory(prefix=".chrome-", dir=release) as work:
            scratch = Path(work)
            incoming = scratch / host
            incoming.mkdir()
            for name, digest, relative in (chrome, shell):
                archive = scratch / name
                fetch(f"{BASE_URL}/{VERSION}/{host}/{name}", archive)
                if sha256(archive) != digest:
                    raise ValueError(f"SHA-256 mismatch for {name}")
                extract_archive(archive, incoming, relative.split("/", 1)[0])
                verify_executable(incoming, relative)
            (incoming / "current.json").write_bytes(record.encode())
            # The populated directory and its receipt become visible together.
            # A concurrent install can win the rename with the same pin.
            try:
                incoming.rename(destination)
            except OSError:
                if not destination.is_dir():
                    raise

    receipt = destination / "current.json"
    if destination.is_symlink() or receipt.is_symlink() or not receipt.is_file():
        raise ValueError("managed Chrome release directory has no install receipt")
    if receipt.read_bytes() != record.encode():
        raise ValueError("managed Chrome install receipt differs from the pin")
    verify_executable(destination, shell[2])
    return verify_executable(destination, chrome[2])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=managed_root())
    args = parser.parse_args()
    host = PLATFORMS.get((platform.system(), platform.machine()))
    if host is None:
        parser.error("Chrome for Testing has no verified archive for this host")
    try:
        print(install(args.root, host))
    except (OSError, BadZipFile, ValueError, RuntimeError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
