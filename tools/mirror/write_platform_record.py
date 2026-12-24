#!/usr/bin/env python3
"""Write one platform's closure record from Pulp's closure export artifact.

    write_platform_record.py --platform linux-x64 --pulp-sha SHA --run-id ID \\
        --export-zip vellum-closure-linux-x64.zip --exporter-blob BLOB [--root .]

The ZIP is the vellum-closure-<platform> artifact of Pulp's
vellum-platform-closure.yml run ID, and is read only as data. BLOB is
`git rev-parse SHA:tools/scripts/vellum_closure.py` in a Pulp clone. The export
must be of SHA and use the renderer archive gpu-runtime/renderer-lock.json locks.

The new record is checked by platform_closures.py in a scratch directory before
any file of the checkout changes. This tool does not contact GitHub: the
provenance lane checks the committed record against the Actions run.

Exit codes: 0 = written, 1 = refused with the checkout unchanged.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import platform_closures as records  # noqa: E402

RecordError = records.RecordError


def build(root: Path, staged: Path, platform: str, sha: str, run_id: str, blob: str, archive: bytes) -> list[str]:
    """Write the index, record and manifests under staged, check them, and return their paths."""
    directory = f"{records.ROOT}/{platform}"
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        members = {name: bundle.read(name) for name in bundle.namelist()}
    export = json.loads(members.pop("export.json"))
    names = sorted(name.removesuffix(".json") for name in members)
    if any(not records.UNIT_NAME.match(name) for name in names) or "canvas" not in names:
        raise RecordError(f"unexpected export members {sorted(members)}")
    if export["platform"] != platform:
        raise RecordError(f"the export is for {export['platform']}, not {platform}")
    if export["pulp_sha"] != sha:
        raise RecordError(f"the export is of Pulp {export['pulp_sha']}, not {sha}")
    lock = json.loads((root / "gpu-runtime/renderer-lock.json").read_text(encoding="utf-8"))["platforms"][platform]
    renderer = (export["renderer_asset_name"], (export.get("candidate_toolchain") or {}).get("renderer_asset_sha256"))
    if renderer != (lock["asset"], lock["sha256"]):
        raise RecordError(f"the export used renderer {renderer}, not the locked {lock['asset']} {lock['sha256']}")
    listed = records.index(root)
    old = root / directory / "record.json"
    if old.is_file():
        had = {unit["name"] for unit in json.loads(old.read_text(encoding="utf-8"))["units"]}
        if had != set(names):
            raise RecordError(f"the export has units {names}, the current record {sorted(had)}")

    configure = json.loads(members["canvas.json"])["configure"]
    units = [{"name": name, "closure_manifest": f"{directory}/{name}.json",
              "closure_sha256": hashlib.sha256(members[f"{name}.json"]).hexdigest()} for name in names]
    digest = hashlib.sha256(archive).hexdigest()
    record = {
        "schema": records.RECORD_SCHEMA, "platform": platform,
        "pulp_repository": records.PULP_REPOSITORY, "pulp_sha": sha,
        "tool": {"path": records.EXPORTER, "pulp_blob": blob},
        "configure": {"identity": configure["identity"],
                      "options_sha256": records.options_sha256(configure["options"])},
        "runner_image": export["runner_image"],
        "renderer_asset": {"name": lock["asset"], "sha256": lock["sha256"]}, "units": units,
        "export": {"run_url": f"https://github.com/{records.PULP_REPOSITORY}/actions/runs/{run_id}",
                   "artifact_sha256": digest, "manifest_sha256": records.manifest_binding_sha256(digest, units)},
    }
    (staged / directory).mkdir(parents=True)
    written = []
    if platform not in listed:
        listed[platform] = f"{directory}/record.json"
        written.append(records.INDEX)
    (staged / records.INDEX).write_text(json.dumps(
        {"schema": records.INDEX_SCHEMA, "platforms": listed}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for name, data in members.items():
        (staged / directory / name).write_bytes(data)
    (staged / directory / "record.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    checked, _ = records.load_record(staged, platform)
    records.verify_export_artifact(staged, platform, checked, archive)
    return [*(f"{directory}/{name}" for name in sorted([*members, "record.json"])), *written]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--platform", required=True, choices=sorted(records.IDENTITIES))
    parser.add_argument("--pulp-sha", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--exporter-blob", required=True)
    parser.add_argument("--export-zip", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        with tempfile.TemporaryDirectory() as scratch:
            staged = Path(scratch)
            paths = build(args.root, staged, args.platform, args.pulp_sha, args.run_id, args.exporter_blob,
                          args.export_zip.read_bytes())
            for relative in paths:
                (args.root / relative).parent.mkdir(parents=True, exist_ok=True)
                (args.root / relative).write_bytes((staged / relative).read_bytes())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as error:
        print(f"write_platform_record: refused: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(f"{args.platform}: wrote {records.ROOT}/{args.platform}/record.json at Pulp {args.pulp_sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
