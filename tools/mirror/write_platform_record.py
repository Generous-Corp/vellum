#!/usr/bin/env python3
"""Stage a closure record from the ZIP a Pulp Actions run uploaded.

The record is written from the supplied ZIP, then checked against GitHub by the
provenance lane's own verifier: the run must be Pulp's successful closure
workflow at the exported commit, and the ZIP must be the artifact it uploaded.
Only then is the output directory created. The checkout is not changed.

    python3 -I tools/mirror/write_platform_record.py --platform linux-x64 \\
        --run-url RUN_URL --export-zip EXPORT_ZIP --output NEW_DIRECTORY

Copy the staged platform directory and index into the checkout after review.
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
import platform_closures as records  # noqa: E402

UNITS = sorted("foundation gpu-device-api canvas render-2d state-core dataplane view-core design-import view-script".split())


def load_verifier():
    path = Path(__file__).resolve().parents[1] / "provenance/verify_extraction.py"
    spec = importlib.util.spec_from_file_location("verify_extraction", path)
    assert spec and spec.loader
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    return verifier


def exporter_blob(verifier, sha: str) -> str:
    """The exporter's blob at `sha`, which must be on Pulp's main."""
    comparison = verifier.gh_api(f"repos/{records.PULP_REPOSITORY}/compare/{sha}...main")
    if not isinstance(comparison, dict) or comparison.get("status") not in ("ahead", "identical"):
        raise records.RecordError(f"export commit {sha} is not on {records.PULP_REPOSITORY} main")
    document = verifier.gh_api(f"repos/{records.PULP_REPOSITORY}/contents/{records.EXPORTER}?ref={sha}")
    if not isinstance(document, dict) or document.get("type") != "file" \
            or document.get("path") != records.EXPORTER \
            or not isinstance(document.get("sha"), str) or not records.SHA40.fullmatch(document["sha"]):
        raise records.RecordError(f"Pulp does not have {records.EXPORTER} at {sha}")
    return document["sha"]


def read_export(archive: bytes) -> tuple[dict, dict[str, bytes]]:
    """export.json and the closure manifest of every unit, within the size limits."""
    if len(archive) > records.MAX_ARCHIVE_BYTES:
        raise records.RecordError("the ZIP exceeds the size limit")
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        if sorted(bundle.namelist()) != sorted(f"{name}.json" for name in ("export", *UNITS)):
            raise records.RecordError("unexpected ZIP members")
        metadata = json.loads(records._read_member(bundle, "export.json"))
        if not isinstance(metadata, dict) or not isinstance(metadata.get("candidate_toolchain"), dict):
            raise records.RecordError("export.json names no toolchain")
        return metadata, {name: records._read_member(bundle, f"{name}.json") for name in UNITS}


def stage(root: Path, key: str, run: str, archive: bytes, output: Path) -> Path:
    if output.exists() or output.is_symlink():
        raise records.RecordError("output must not exist")
    directory = f"{records.ROOT}/{key}"
    index = {"schema": records.INDEX_SCHEMA,
             "platforms": {**records.index(root), key: f"{directory}/record.json"}}
    records.parse_index(index)
    metadata, contents = read_export(archive)
    lock = json.loads((root / "gpu-runtime/renderer-lock.json").read_text(encoding="utf-8"))
    row, candidate = lock["platforms"][key], metadata["candidate_toolchain"]
    if (metadata.get("platform"), metadata.get("renderer_asset_name"), candidate.get("release_tag"),
            candidate.get("renderer_asset_sha256"), candidate.get("skia_commit"), candidate.get("built_dawn")) != (
            key, row["asset"], row["release"], row["sha256"], lock["sources"]["skia"], lock["sources"]["dawn"]):
        raise records.RecordError("export renderer or platform does not match the lock")
    sha = metadata.get("pulp_sha")
    if not isinstance(sha, str) or not records.SHA40.fullmatch(sha):
        raise records.RecordError("invalid Pulp commit")
    verifier = load_verifier()
    entries = [{"name": name, "closure_manifest": f"{directory}/{name}.json",
                "closure_sha256": hashlib.sha256(data).hexdigest()} for name, data in contents.items()]
    configure = json.loads(contents["canvas"])["configure"]
    digest = hashlib.sha256(archive).hexdigest()
    record = {
        "schema": records.RECORD_SCHEMA, "platform": key,
        "pulp_repository": records.PULP_REPOSITORY, "pulp_sha": sha,
        "tool": {"path": records.EXPORTER, "pulp_blob": exporter_blob(verifier, sha)},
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
        (staged / records.INDEX).write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        for name, data in contents.items():
            (staged / directory / f"{name}.json").write_bytes(data)
        (staged / directory / "record.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        validated, _ = records.load_record(staged, key)
        verifier.verify_platform_export_artifact(staged, records, key, validated)
        staged.rename(output)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Vellum checkout")
    parser.add_argument("--platform", required=True)
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--export-zip", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        with args.export_zip.open("rb") as stream:
            archive = stream.read(records.MAX_ARCHIVE_BYTES + 1)
        print(stage(args.root, args.platform, args.run_url, archive, args.output))
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        parser.exit(1, f"closure import refused: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
