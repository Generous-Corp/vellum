#!/usr/bin/env python3
"""TRIAL ONLY, never merged: SDK archives that each need one thing of the machine that built them.

Each archive passes verification: its manifest and checksums are rewritten.
The installed CLI then stops with `TRIAL-FAULT <name>` unless the thing is there.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_sdk_artifact as build

ANCHOR = "from __future__ import annotations\n"


def main() -> int:
    archive, output, workspace, node, tmp_marker, cache_marker = map(Path, sys.argv[1:])
    faults = {
        "build-tree": f"os.path.isfile({str(workspace / 'CMakeLists.txt')!r})",
        # The validator's launcher check has no HOME and no job variable, sealed or not.
        "build-variable": "'HOME' not in os.environ or os.path.isfile(os.environ.get('VELLUM_SKIA_ARCHIVE', ''))",
        "tool-cache-node": f"os.path.isfile({str(node)!r})",
        "tmp-file": f"os.path.isfile({str(tmp_marker)!r})",
        "darwin-cache-file": f"os.path.isfile({str(cache_marker)!r})",
    }
    sums = (archive.parent / "SHA256SUMS").read_text().splitlines()
    for name, present in faults.items():
        payload, target = output / f"{name}.payload", output / name
        payload.mkdir(parents=True)
        with tarfile.open(archive) as source:
            source.extractall(payload, filter="data")
        cli = payload / "vellum_cli.py"
        text = cli.read_text()
        assert text.count(ANCHOR) == 1
        cli.write_text(text.replace(ANCHOR, ANCHOR + f"\nimport os\nif not ({present}):\n"
                                    f"    raise SystemExit('TRIAL-FAULT {name}')\n"))
        metadata = json.loads((payload / "metadata.json").read_text())
        (row,) = [row for row in metadata["files"] if row["path"] == "vellum_cli.py"]
        row.update(sha256=build.sha256(cli), size=cli.stat().st_size)
        (payload / "metadata.json").write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n")
        build.write_archive(payload, target / archive.name)
        digest = hashlib.sha256((target / archive.name).read_bytes()).hexdigest()
        (target / "SHA256SUMS").write_text("".join(
            (f"{digest}  {archive.name}" if line.endswith(f"  {archive.name}") else line) + "\n" for line in sums))
        # Control: on the machine that built it, before the seal, it works.
        control = subprocess.run([sys.executable, str(cli), "--version"], text=True, capture_output=True)
        assert control.returncode == 0, (name, control.stderr)
        verified = subprocess.run([sys.executable, str(Path(__file__).with_name("verify_sdk_artifact.py")), "--archive",
                                   str(target / archive.name), "--checksums", str(target / "SHA256SUMS")],
                                  text=True, capture_output=True)
        assert verified.returncode == 0, (name, verified.stderr)
        shutil.rmtree(payload)
        print(f"TRIAL {name}: verifies, and its CLI runs on this machine: {control.stdout.strip()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
