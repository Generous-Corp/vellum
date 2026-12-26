#!/usr/bin/env python3
"""Compare the files of a Linux or Windows SDK with those of the macOS SDK.

Every file the macOS SDK has must also be in the other SDK, or
sdk_platform_differences.json must list it with the reason. An entry that
matches no missing file is refused too, so the list stays true. Files that only
the other SDK has are not judged.

    sdk_platform_differences.py --list sdk_platform_differences.json \\
        --reference vellum-sdk-X-darwin-universal.tar.gz \\
        --archive linux-x64=vellum-sdk-X-linux-x64.tar.gz
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tarfile
from fnmatch import fnmatchcase
from pathlib import Path

SCHEMA = "vellum.sdk-platform-differences.v1"
FAMILIES = ("linux", "windows")
IDENTITY = re.compile(r"-[0-9a-f]{12}(?=\.)")
# Folders that hold unrelated parts of the SDK: a pattern has to say more.
SHARED_FOLDERS = ("", "sdk/", "sdk/bin/", "sdk/lib/", "sdk/include/", "sdk/include/vellum/", "sdk/share/",
                  "sdk/mirror/", "sdk/mirror/lib/", "sdk/mirror/include/", "sdk/mirror/include/vellum/")


def portable_name(name: str) -> str:
    """One name for a file whose spelling depends on the platform.

    libx.dylib, libx.so and bin/x.dll become lib/x.SHARED, libx.a and x.lib
    become x.ARCHIVE, a program loses .exe or .cmd, and a build identity in a library's
    name becomes IDENTITY.
    """
    folder, _, base = name.rpartition("/")
    shared = re.fullmatch(r"(?:lib)?(.+?)\.(?:dylib|dll|so(?:\.[0-9.]+)?)", base)
    archive = re.fullmatch(r"lib(.+)\.a|(.+)\.lib", base)
    if shared:
        base = shared[1] + ".SHARED"
        if folder.endswith("bin"):
            folder = folder[:-len("bin")] + "lib"
    elif archive:
        base = (archive[1] or archive[2]) + ".ARCHIVE"
    else:
        base = re.sub(r"\.(?:exe|cmd)$", "", base)
    base = IDENTITY.sub("-IDENTITY", base)
    return f"{folder}/{base}" if folder else base


def archive_files(path: Path) -> set[str]:
    with tarfile.open(path, "r:gz") as archive:
        names = {member.name.removeprefix("./") for member in archive if not member.isdir()}
    if not names:
        raise ValueError(f"{path.name} holds no files")
    return {portable_name(name) for name in names}


def allowed_patterns(document: object, family: str) -> list[str]:
    if not isinstance(document, dict) or set(document) != {"schema", "missing"} or document["schema"] != SCHEMA:
        raise ValueError(f"the list of SDK differences must be a {SCHEMA} document")
    patterns: list[str] = []
    for entry in document["missing"]:
        if (not isinstance(entry, dict) or set(entry) != {"platforms", "files", "reason"}
                or not isinstance(entry["reason"], str) or not entry["reason"].strip()
                or not entry["files"] or not all(isinstance(item, str) and item for item in entry["files"])
                or not entry["platforms"] or not set(entry["platforms"]) <= set(FAMILIES)):
            raise ValueError(f"each difference needs platforms, files and a reason: {entry!r}")
        for item in entry["files"]:
            if re.search(r"[*?[]", item) and re.split(r"[*?[]", item)[0] in SHARED_FOLDERS:
                raise ValueError(f"too broad a pattern in the list of SDK differences: {item}")
        if family in entry["platforms"]:
            patterns.extend(entry["files"])
    return patterns


def problems(reference: set[str], files: set[str], patterns: list[str]) -> list[str]:
    missing = reference - files
    found = [f"missing, and not listed: {name}" for name in sorted(missing)
             if not any(fnmatchcase(name, pattern) for pattern in patterns)]
    return found + [f"listed as missing, but nothing matches: {pattern}" for pattern in patterns
                    if not any(fnmatchcase(name, pattern) for name in missing)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--archive", action="append", required=True, metavar="PLATFORM=PATH")
    args = parser.parse_args()
    try:
        document = json.loads(args.list.read_text(encoding="utf-8"))
        reference = archive_files(args.reference)
        failed = False
        for item in args.archive:
            platform, separator, path = item.partition("=")
            family = platform.partition("-")[0]
            if not separator or family not in FAMILIES:
                raise ValueError(f"expected linux-*=PATH or windows-*=PATH, got {item!r}")
            found = problems(reference, archive_files(Path(path)), allowed_patterns(document, family))
            for line in found:
                print(f"::error::{platform} SDK: {line}", file=sys.stderr)
            failed = failed or bool(found)
            if not found:
                print(f"{platform} SDK: every file of the macOS SDK is there or listed as a known difference")
        return int(failed)
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError) as error:
        print(f"::error::SDK comparison failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
