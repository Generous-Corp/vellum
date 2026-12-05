#!/usr/bin/env python3
"""Digest of the untracked files git does not ignore, for the runtime identity.

Prints the SHA-256 of every such file's path and content, or nothing when there
are none. Paths are read NUL-delimited and handled as bytes, so a name holding
';', a newline or non-UTF-8 bytes is hashed exactly. VellumRuntimeSource.cmake
runs it with `python3 -I`; CMake strings cannot carry the NUL-delimited list.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys


def untracked_digest(source_dir: str) -> str:
    listing = subprocess.run(
        ["git", "-C", source_dir, "ls-files", "-z", "--others", "--exclude-standard"],
        check=True, stdout=subprocess.PIPE).stdout
    names = sorted(name for name in listing.split(b"\0") if name)
    if not names:
        return ""
    root = os.fsencode(source_dir)
    digest = hashlib.sha256()
    for name in names:
        path = os.path.join(root, name)
        if os.path.islink(path):
            content = b"link:" + os.readlink(path)
        elif os.path.isfile(path):
            with open(path, "rb") as handle:
                content = b"file:" + hashlib.sha256(handle.read()).hexdigest().encode()
        else:
            content = b"unreadable"
        # Length-prefixed, so no path or content can run into the next entry.
        for part in (name, content):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return digest.hexdigest()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: runtime_source_untracked.py <source-dir>", file=sys.stderr)
        return 2
    try:
        print(untracked_digest(argv[1]))
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"runtime_source_untracked: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
