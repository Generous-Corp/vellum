#!/usr/bin/env python3
"""Stage a closure record from an original Pulp Actions ZIP without editing the checkout.

The provenance verifier authenticates the successful run and downloads its original
artifact. The supplied ZIP must match those bytes before the staging tree is published.

Usage: python3 -I tools/mirror/write_platform_record.py --pulp-root PULP_ROOT
    --platform macos-arm64 --run-url RUN_URL --export-zip EXPORT_ZIP --output NEW_DIRECTORY

Copy the staged platform directory and index into the checkout after review.
The historical receipt and the separate view-audio archive descriptor stay unchanged.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import platform_closures as records

UNITS = sorted("foundation gpu-device-api canvas render-2d state-core dataplane view-core design-import view-script".split())


def load_verifier():
    path = Path(__file__).resolve().parents[1] / "provenance/verify_extraction.py"
    spec = importlib.util.spec_from_file_location("verify_extraction", path)
    assert spec and spec.loader
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    return verifier


def authenticate(root: Path, key: str, record: dict) -> None:
    verifier = load_verifier()
    comparison = verifier.gh_api(
        f"repos/{records.PULP_REPOSITORY}/compare/{record['pulp_sha']}...main")
    if not isinstance(comparison, dict) or comparison.get("status") not in ("ahead", "identical"):
        raise records.RecordError("export commit is not on authenticated Generous-Corp/pulp main")
    verifier.verify_platform_export_artifact(root, records, key, record)


def stage(root: Path, pulp: Path, key: str, run: str, archive: bytes, output: Path) -> Path:
    """Validate locally and against Actions, then publish a new staging directory."""
    if output.exists() or output.is_symlink():
        raise records.RecordError("output must not exist")
    if not records.EXPORT_RUN.fullmatch(run):
        raise records.RecordError("invalid workflow run URL")
    index = {"schema": records.INDEX_SCHEMA, "platforms": records.index(root)}
    directory = f"{records.ROOT}/{key}"
    relative = f"{directory}/record.json"
    index["platforms"][key] = relative
    records.parse_index(index)
    lock = json.loads((root / "gpu-runtime/renderer-lock.json").read_text())
    row = lock["platforms"][key]
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        expected = ["export.json", *(f"{name}.json" for name in UNITS)]
        if sorted(bundle.namelist()) != sorted(expected):
            raise records.RecordError("unexpected ZIP members")
        metadata = json.loads(bundle.read("export.json"))
        candidate = metadata.get("candidate_toolchain", {})
        if (metadata.get("platform"), metadata.get("renderer_asset_name"),
            candidate.get("release_tag"), candidate.get("renderer_asset_sha256"),
            candidate.get("skia_commit"), candidate.get("built_dawn")) != (
                key, row["asset"], row["release"], row["sha256"],
                lock["sources"]["skia"], lock["sources"]["dawn"]):
            raise records.RecordError("export renderer or platform does not match the lock")
        contents = {name: bundle.read(f"{name}.json") for name in UNITS}
    sha = metadata.get("pulp_sha")
    if not isinstance(sha, str) or not records.SHA40.fullmatch(sha):
        raise records.RecordError("invalid Pulp commit")
    blob = subprocess.check_output(
        ["git", "-C", str(pulp), "rev-parse", f"{sha}:{records.EXPORTER}"], text=True).strip()
    entries = [{"name": name, "closure_manifest": f"{directory}/{name}.json",
                "closure_sha256": hashlib.sha256(contents[name]).hexdigest()} for name in UNITS]
    configure = json.loads(contents["canvas"])["configure"]
    digest = hashlib.sha256(archive).hexdigest()
    record = {
        "schema": records.RECORD_SCHEMA, "platform": key,
        "pulp_repository": records.PULP_REPOSITORY, "pulp_sha": sha,
        "tool": {"path": records.EXPORTER, "pulp_blob": blob},
        "configure": {"identity": configure["identity"],
                      "options_sha256": records.options_sha256(configure["options"])},
        "runner_image": metadata["runner_image"],
        "renderer_asset": {"name": row["asset"], "sha256": row["sha256"]}, "units": entries,
        "export": {"run_url": run, "artifact_sha256": digest,
                   "manifest_sha256": records.manifest_binding_sha256(digest, entries)},
    }
    with tempfile.TemporaryDirectory(prefix=".closure-", dir=output.parent) as temporary:
        staged = Path(temporary) / "candidate"
        (staged / directory).mkdir(parents=True)
        (staged / records.INDEX).write_text(json.dumps(index, indent=2, sort_keys=True) + "\n")
        for name, data in contents.items():
            (staged / directory / f"{name}.json").write_bytes(data)
        (staged / relative).write_text(json.dumps(record, indent=2) + "\n")
        validated, _ = records.load_record(staged, key)
        records.verify_export_artifact(staged, key, validated, archive)
        authenticate(staged, key, validated)
        staged.rename(output)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--pulp-root", type=Path, required=True)
    parser.add_argument("--platform", required=True)
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--export-zip", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(stage(args.root, args.pulp_root, args.platform, args.run_url,
                    args.export_zip.read_bytes(), args.output))
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        parser.exit(1, f"closure import refused: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
