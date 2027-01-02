#!/usr/bin/env python3
"""Stage an HTTPS release input beside its destination and verify before replacing."""
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


def download(url, destination, expected, *, budget=180, timeout=120, node_sums=False):
    deadline = time.monotonic() + budget
    delay = 2
    with tempfile.TemporaryDirectory(dir=destination.parent) as work:
        part = Path(work) / "download"
        while True:
            limit = min(timeout, deadline - time.monotonic())
            if limit <= 0:
                raise TimeoutError(f"download budget exhausted for {url}")
            args = ["curl", "-q", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                    "--connect-timeout", "20", "--max-time", str(limit), "--write-out", "%{http_code}",
                    *([] if node_sums else ["--continue-at", "-"]), "--output", str(part), "--url", url]
            try:
                result = subprocess.run(args, stdout=subprocess.PIPE, text=True, timeout=limit)
                code, status = result.returncode, int(result.stdout or "0")
            except subprocess.TimeoutExpired:
                code, status = 28, 0
            if code == 0 and (status == 200 or (status == 206 and not node_sums)):
                break
            if 400 <= status < 500 and status not in (408, 429):
                raise ValueError(f"HTTP {status} for {url}")
            if code == 33:  # The server cannot resume this transfer.
                part.unlink(missing_ok=True)
            elif code not in (5, 6, 7, 16, 18, 28, 35, 52, 55, 56, 92) and status not in (408, 429) and status < 500:
                raise ValueError(f"curl {code}, HTTP {status} for {url}")
            if time.monotonic() + delay >= deadline:
                raise TimeoutError(f"download budget exhausted for {url} (curl {code}, HTTP {status})")
            time.sleep(delay)
            delay = min(delay * 2, 30)
        if node_sums:
            hashes = re.findall(r"(?m)^(\S+)[ \t]+" + re.escape(expected) + r"[ \t]*$", part.read_text())
            if len(hashes) != 1 or not re.fullmatch("[0-9a-f]{64}", hashes[0]):
                raise ValueError(f"invalid checksum entry for {expected}")
        else:
            digest = hashlib.sha256()
            with part.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                raise ValueError(f"SHA-256 mismatch for {url}")
        part.replace(destination)

if __name__ == "__main__":
    manifest = sys.argv[1] == "--node-sums"
    url, path, expected = sys.argv[2:] if manifest else sys.argv[1:]
    download(url, Path(path), expected, node_sums=manifest)
