#!/usr/bin/env python3
"""Tally GPU proof reuse decisions from recent merge-group telemetry artifacts."""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import zipfile
from collections import Counter
from typing import Any, Callable


ARTIFACT_PREFIX = "vellum-gpu-proof-reuse-"
TELEMETRY_FILE = "gpu-proof-reuse.json"
TELEMETRY_SCHEMA = "vellum.gpu-proof-reuse-telemetry.v1"
Api = Callable[[str], Any]
Download = Callable[[str], bytes]


def gh_api(path: str) -> Any:
    return json.loads(subprocess.run(
        ["gh", "api", path], check=True, text=True, capture_output=True,
    ).stdout)


def gh_download(path: str) -> bytes:
    return subprocess.run(["gh", "api", path], check=True, capture_output=True).stdout


def read_artifact(archive: bytes) -> dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        if bundle.namelist() != [TELEMETRY_FILE]:
            raise ValueError(f"unexpected telemetry archive contents: {bundle.namelist()!r}")
        value = json.loads(bundle.read(TELEMETRY_FILE).decode("utf-8"))
    if value.get("schema") != TELEMETRY_SCHEMA or not isinstance(value.get("records"), list):
        raise ValueError("telemetry artifact has an unexpected schema")
    return value


def report(*, repository: str, runs: int, api: Api, download: Download) -> dict[str, Any]:
    if runs < 1:
        raise ValueError("--runs must be positive")
    workflow_runs = api(
        f"repos/{repository}/actions/workflows/gpu-macos.yml/runs"
        f"?event=merge_group&per_page={runs}"
    ).get("workflow_runs", [])[:runs]
    counts: Counter[str] = Counter()
    decisions: Counter[str] = Counter()
    artifacts_read = 0
    run_ids: list[int] = []
    seen_records: set[tuple[int, Any, Any, Any]] = set()
    for run in workflow_runs:
        run_id = run.get("id")
        if not isinstance(run_id, int) or isinstance(run_id, bool):
            continue
        run_ids.append(run_id)
        artifacts = api(
            f"repos/{repository}/actions/runs/{run_id}/artifacts?per_page=100"
        ).get("artifacts", [])
        for artifact in artifacts:
            if not isinstance(artifact.get("name"), str) or not artifact["name"].startswith(ARTIFACT_PREFIX):
                continue
            artifact_id = artifact.get("id")
            if not isinstance(artifact_id, int) or isinstance(artifact_id, bool) or artifact.get("expired"):
                continue
            telemetry = read_artifact(download(
                f"repos/{repository}/actions/artifacts/{artifact_id}/zip"
            ))
            artifacts_read += 1
            for record in telemetry["records"]:
                identity = (run_id, record.get("candidate"), record.get("decision"), record.get("reason_code"))
                if identity in seen_records:
                    continue
                seen_records.add(identity)
                code = record.get("reason_code")
                decision = record.get("decision")
                if isinstance(code, str):
                    counts[code] += 1
                if isinstance(decision, str):
                    decisions[decision] += 1
    return {
        "repository": repository,
        "runs_requested": runs,
        "runs_read": len(workflow_runs),
        "run_ids": run_ids,
        "artifacts_read": artifacts_read,
        "decisions": dict(sorted(decisions.items())),
        "reason_codes": dict(sorted(counts.items())),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--runs", type=int, default=20)
    args = parser.parse_args(argv)
    try:
        value = report(repository=args.repository, runs=args.runs, api=gh_api, download=gh_download)
    except Exception as error:  # noqa: BLE001 - CLI reports API and artifact failures.
        print(f"gpu-proof-reuse report failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps(value, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
