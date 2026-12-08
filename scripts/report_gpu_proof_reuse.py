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
PAGE_SIZE = 100
# The one job that uploads telemetry, and the event it records for.
TELEMETRY_JOB = "gpu-macos-arm64"
TELEMETRY_EVENT = "merge_group"
DECISIONS = {"accept", "decline"}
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
    if (
        not isinstance(value, dict)
        or value.get("schema") != TELEMETRY_SCHEMA
        or not isinstance(value.get("records"), list)
    ):
        raise ValueError("telemetry artifact has an unexpected schema")
    return value


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_record(record: Any) -> tuple[str, str]:
    """Return (decision, reason_code) or raise ValueError naming the defect."""
    if not isinstance(record, dict):
        raise ValueError(f"record is {type(record).__name__}, not an object")
    decision, code = record.get("decision"), record.get("reason_code")
    if not isinstance(decision, str) or not isinstance(code, str):
        raise ValueError("record has no string decision and reason_code")
    candidate = record.get("candidate")
    if candidate is not None and not is_int(candidate):
        raise ValueError("record candidate is neither null nor an integer")
    if decision not in DECISIONS:
        raise ValueError(f"record decision {decision!r} is not one of {sorted(DECISIONS)}")
    return decision, code


def list_runs(repository: str, runs: int, api: Api) -> list[dict[str, Any]]:
    """Read merge-group runs, newest first, page by page until `runs` are held."""
    found: list[dict[str, Any]] = []
    page = 1
    while len(found) < runs:
        batch = api(
            f"repos/{repository}/actions/workflows/gpu-macos.yml/runs"
            f"?event=merge_group&per_page={PAGE_SIZE}&page={page}"
        ).get("workflow_runs")
        if not isinstance(batch, list):
            raise ValueError("workflow runs response has no workflow_runs list")
        found.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
        page += 1
    return found[:runs]


def report(*, repository: str, runs: int, api: Api, download: Download) -> dict[str, Any]:
    if runs < 1:
        raise ValueError("--runs must be positive")
    workflow_runs = list_runs(repository, runs, api)
    counts: Counter[str] = Counter()
    decisions: Counter[str] = Counter()
    artifacts_read = 0
    run_ids: list[int] = []
    problems: list[dict[str, Any]] = []
    stale = 0
    missing: list[int] = []
    for run in workflow_runs:
        run_id = run.get("id")
        if not is_int(run_id):
            continue
        run_ids.append(run_id)
        attempt = run.get("run_attempt")
        if not is_int(attempt) or attempt < 1:
            problems.append({"run_id": run_id, "error": "run has no positive integer run_attempt"})
            continue
        # Ask for the exact current-attempt artifact, so a run with many
        # artifacts cannot push the telemetry off the first page.
        name = f"{ARTIFACT_PREFIX}{TELEMETRY_JOB}-attempt-{attempt}"
        listing = api(
            f"repos/{repository}/actions/runs/{run_id}/artifacts?name={name}&per_page={PAGE_SIZE}"
        ).get("artifacts")
        if not isinstance(listing, list):
            raise ValueError(f"run {run_id} artifacts response has no artifacts list")
        current = [
            artifact for artifact in listing
            if isinstance(artifact, dict)
            and artifact.get("name") == name
            and is_int(artifact.get("id"))
            and not artifact.get("expired")
            and (artifact.get("workflow_run") or {}).get("id") == run_id
        ]
        if not current:
            missing.append(run_id)
            continue
        if len(current) > 1:
            problems.append({"run_id": run_id, "error": f"{len(current)} artifacts named {name}"})
            continue
        artifact_id = current[0]["id"]
        where = {"run_id": run_id, "artifact_id": artifact_id}
        try:
            telemetry = read_artifact(download(
                f"repos/{repository}/actions/artifacts/{artifact_id}/zip"
            ))
        except Exception as error:  # noqa: BLE001 - one bad artifact must not hide the rest.
            problems.append({**where, "error": f"{type(error).__name__}: {error}"})
            continue
        artifacts_read += 1
        # The payload must name this repository, run, head, attempt, event and
        # job; an earlier attempt's or another job's decision is not current.
        if (
            telemetry.get("repository") != repository
            or not is_int(telemetry.get("run_id")) or telemetry["run_id"] != run_id
            or telemetry.get("merge_group_sha") != run.get("head_sha")
            or not is_int(telemetry.get("run_attempt")) or telemetry["run_attempt"] != attempt
            or telemetry.get("event") != TELEMETRY_EVENT
            or telemetry.get("job") != TELEMETRY_JOB
        ):
            stale += 1
            continue
        for index, record in enumerate(telemetry["records"]):
            try:
                decision, code = check_record(record)
            except ValueError as error:
                problems.append({**where, "record": index, "error": str(error)})
                continue
            counts[code] += 1
            decisions[decision] += 1
    return {
        "repository": repository,
        "runs_requested": runs,
        "runs_read": len(workflow_runs),
        "run_ids": run_ids,
        "artifacts_read": artifacts_read,
        "artifacts_not_current": stale,
        "runs_without_telemetry": missing,
        "problems": problems,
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
