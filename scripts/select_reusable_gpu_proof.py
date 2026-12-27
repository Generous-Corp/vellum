#!/usr/bin/env python3
"""Find a pull-request GPU proof that already ran on this merge-queue tree.

A merge-queue entry's synthetic commit usually carries exactly the tree its
pull request's own merge ref did: when no other change landed on main between
the pull request's proof and the queue's, GitHub builds the same merge twice.
The GPU proof is a pure function of that tree (every external input is pinned
by digest inside it), so this selector lets the queue run report the earlier
result instead of rebuilding the same tree.

It prints one workflow run ID, and exits 0, only when every one of these holds:

* HEAD is the queue commit and has exactly two parents; the second is the
  pull request's head.
* A completed, successful ``pull_request`` run of this same workflow file, on
  that head, from this repository (never a fork), exists.
* No newer run of this repository's own on that head failed, was cancelled,
  is still going, or left its Mac proof to the queue.
* In that run's latest attempt both proof jobs concluded ``success`` (not
  ``skipped``).
* That attempt uploaded the tree receipt, and the receipt names this exact
  tree, this run, and this attempt.
* That attempt started no more than MAX_AGE before now. The heavy steps are
  a pure function of the tree, but a few proof steps read external state
  (Pulp's history, the attested view-audio archive); the queue run re-checks
  those itself, and the age bound keeps the reused result from describing a
  world much older than the queue that consumes it.

Anything else, including any API or parsing error, prints a reason on stderr
and exits 3: the caller then runs the full proof. The selector can only ever
decline to reuse; it never fails a run and never widens what may be reused.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable


SHA40 = re.compile(r"^([0-9a-f]{64}|[0-9a-f]{40})$")
WORKFLOW_PATH = ".github/workflows/gpu-macos.yml"
RECEIPT_ARTIFACT = "vellum-gpu-proof-tree"
RECEIPT_FILE = "gpu-proof-tree.json"
RECEIPT_SCHEMA = "vellum.gpu-proof-tree.v1"
PROOF_JOBS = ("gpu-macos-arm64", "sterile-consumer")
NO_REUSE = 3
TELEMETRY_SCHEMA = "vellum.gpu-proof-reuse-telemetry.v1"
# A pull request is normally approved and queued within hours of its proof;
# anything older is rebuilt rather than trusted across that much drift.
MAX_AGE = timedelta(hours=6)


class Decline(Exception):
    """The run must not be reused, with a stable code and human detail."""

    def __init__(self, code: str, detail: str, *, candidate: int | None = None,
                 operation: str | None = None) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.candidate = candidate
        self.operation = operation

    def __str__(self) -> str:
        return self.detail


def decline(code: str, detail: str, *, candidate: int | None = None,
            operation: str | None = None) -> Decline:
    return Decline(code, detail, candidate=candidate, operation=operation)


class OperationFailed(Exception):
    """An API call, download or receipt decode failed while checking a candidate.

    Not a Decline: like any unexpected error it ends the whole selection (the
    caller runs the full proof), exactly as before. It only carries the
    candidate, the failing operation and a code, so the telemetry can say which
    candidate was lost and whether GitHub or the receipt was at fault.
    """

    def __init__(self, code: str, operation: str, candidate: int | None, error: BaseException) -> None:
        super().__init__(f"{operation} failed for run {candidate}: {type(error).__name__}: {error}")
        self.code = code
        self.operation = operation
        self.candidate = candidate
        self.recorded = False


def guarded(operation: str, candidate: int | None, call: Callable[[], Any], *, code: str = "api_error") -> Any:
    try:
        return call()
    except Decline:
        raise
    except Exception as error:  # noqa: BLE001 - any doubt means a full proof.
        raise OperationFailed(code, operation, candidate, error) from error


Api = Callable[[str], Any]
Clock = Callable[[], datetime]
Download = Callable[[str], bytes]


def git(root: Path, *arguments: str) -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *arguments],
            check=True, text=True, capture_output=True,
        ).stdout.strip()
    except (subprocess.CalledProcessError, OSError) as error:
        raise decline("git_error", f"git {' '.join(arguments)} failed: {error}", operation="git") from error


def queue_commit(root: Path, merge_group_sha: str) -> tuple[str, str]:
    """Return (tree, pull request head) for the checked-out queue commit."""
    if not SHA40.fullmatch(merge_group_sha):
        raise decline("invalid_merge_group_sha", "merge-group SHA is not a full lowercase SHA")
    head = git(root, "rev-parse", "HEAD")
    if head != merge_group_sha:
        raise decline("head_mismatch", f"HEAD {head} is not the merge-group commit {merge_group_sha}")
    parents = git(root, "rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
    if len(parents) != 2:
        raise decline("wrong_parent_count", f"queue commit has {len(parents)} parents, not 2")
    tree = git(root, "rev-parse", "HEAD^{tree}")
    if not SHA40.fullmatch(tree) or not all(SHA40.fullmatch(p) for p in parents):
        raise decline("malformed_object_id", "git returned a malformed object ID")
    return tree, parents[1]


def read_receipt(archive: bytes) -> dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        names = bundle.namelist()
        if names != [RECEIPT_FILE]:
            raise decline("receipt_shape", f"receipt artifact holds {names}, not [{RECEIPT_FILE!r}]")
        value = json.loads(bundle.read(RECEIPT_FILE).decode("utf-8"))
    if not isinstance(value, dict):
        raise decline("receipt_shape", "receipt is not a JSON object")
    return value


def positive_int(value: Any) -> bool:
    return type(value) is int and value > 0


def started_at(value: Any) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value
    ):
        raise decline("invalid_start_time", f"run start time {value!r} is not a UTC timestamp")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def check_run(
    run: dict[str, Any], *, repository: str, head_sha: str, tree: str,
    api: Api, download: Download, age: timedelta,
) -> int:
    run_id = run.get("id")
    attempt = run.get("run_attempt")
    if not positive_int(run_id):
        raise decline("invalid_run_id", "run has an invalid ID", candidate=run_id if type(run_id) is int else None)
    if not positive_int(attempt):
        raise decline("invalid_attempt", f"run {run_id} has an invalid attempt", candidate=run_id)
    if not timedelta(0) <= age <= MAX_AGE:
        raise decline("age_out_of_range", f"run {run_id} started {age} ago, outside {MAX_AGE}", candidate=run_id)
    if run.get("event") != "pull_request":
        raise decline("wrong_event", f"run {run_id} is a {run.get('event')} run", candidate=run_id)
    if run.get("path") != WORKFLOW_PATH:
        raise decline("wrong_workflow", f"run {run_id} ran {run.get('path')}, not {WORKFLOW_PATH}", candidate=run_id)
    if run.get("head_sha") != head_sha:
        raise decline("wrong_head", f"run {run_id} ran head {run.get('head_sha')}", candidate=run_id)
    if (run.get("head_repository") or {}).get("full_name") != repository:
        raise decline("foreign_head_repository", f"run {run_id} ran a head outside {repository}", candidate=run_id)
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise decline("run_not_successful", f"run {run_id} is {run.get('status')}/{run.get('conclusion')}", candidate=run_id)

    jobs = guarded("list_jobs", run_id, lambda: api(
        f"repos/{repository}/actions/runs/{run_id}/jobs?filter=latest&per_page=100"))

    def parse_jobs() -> dict[str, list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for job in jobs.get("jobs", []):
            grouped.setdefault(job.get("name"), []).append(job)
        return grouped

    by_name = guarded("list_jobs", run_id, parse_jobs, code="api_shape")
    for name in PROOF_JOBS:
        matches = by_name.get(name, [])
        if len(matches) != 1:
            raise decline("proof_job_count", f"run {run_id} has {len(matches)} {name} jobs", candidate=run_id)
        job = matches[0]
        if job.get("conclusion") != "success" or not (
            positive_int(job.get("run_attempt")) and job["run_attempt"] == attempt
        ):
            raise decline(
                "proof_job_not_successful",
                f"run {run_id} {name} is {job.get('conclusion')} "
                f"in attempt {job.get('run_attempt')}", candidate=run_id,
            )

        if any(step.get("name") == "Report deferred Mac proof" and step.get("conclusion") == "success"
               for step in job.get("steps") or []):
            raise decline("pr_mac_deferred", f"run {run_id} deferred Mac proof to the queue", candidate=run_id)

    listing = guarded("list_artifacts", run_id, lambda: api(
        f"repos/{repository}/actions/runs/{run_id}/artifacts"
        f"?name={RECEIPT_ARTIFACT}&per_page=100"
    ))

    def list_artifacts() -> list[dict[str, Any]]:
        return [
            artifact for artifact in listing.get("artifacts", [])
            if artifact.get("name") == RECEIPT_ARTIFACT
            and artifact.get("expired") is False
            and positive_int(artifact.get("id"))
            and (artifact.get("workflow_run") or {}).get("id") == run_id
        ]

    artifacts = guarded("list_artifacts", run_id, list_artifacts, code="api_shape")
    for artifact in artifacts:
        archive = guarded("download_receipt", run_id, lambda: download(
            f"repos/{repository}/actions/artifacts/{artifact['id']}/zip"
        ))
        try:
            receipt = guarded(
                "decode_receipt", run_id, lambda: read_receipt(archive),
                code="receipt_undecodable",
            )
        except Decline as reason:
            raise decline(reason.code, reason.detail, candidate=run_id) from reason
        if not (positive_int(receipt.get("run_attempt")) and receipt["run_attempt"] == attempt):
            continue
        expected = {
            "schema": RECEIPT_SCHEMA,
            "event": "pull_request",
            "repository": repository,
            "run_id": run_id,
            "tree": tree,
        }
        for key, value in expected.items():
            # type() as well as value: JSON true must not stand in for 1.
            if type(receipt.get(key)) is not type(value) or receipt.get(key) != value:
                raise decline(
                    f"receipt_{key}_mismatch",
                    f"run {run_id} receipt {key} is {receipt.get(key)!r}, not {value!r}",
                    candidate=run_id,
                )
        return run_id
    raise decline("receipt_missing", f"run {run_id} attempt {attempt} uploaded no tree receipt", candidate=run_id)


def head_runs(api: Api, repository: str, head_sha: str) -> list[dict[str, Any]]:
    # Runs of every outcome, because a newer failure must stop reuse of an older
    # success. Every page is read, so a fork's runs cannot hide the real one.
    runs: list[dict[str, Any]] = []
    for page in range(1, 11):
        response = guarded("list_runs", None, lambda: api(
            f"repos/{repository}/actions/workflows/gpu-macos.yml/runs"
            f"?event=pull_request&head_sha={head_sha}"
            f"&per_page=100&page={page}"
        ))

        def read_page() -> list[dict[str, Any]]:
            found = response["workflow_runs"]
            if not all(isinstance(run, dict) for run in found):
                raise TypeError("workflow run entry is not an object")
            return found

        batch = guarded("list_runs", None, read_page, code="api_shape")
        runs.extend(batch)
        if len(batch) < 100:
            # A run that moved between pages must not go missing unnoticed.
            if len({run.get("id") for run in runs}) != response.get("total_count"):
                raise decline("incomplete_listing", f"GitHub did not list every run on {head_sha}")
            return runs
    raise decline("too_many_candidates", f"more than 1000 runs on {head_sha}")


def decline_record(candidate: int | None, code: str, operation: str | None = None) -> dict[str, Any]:
    value: dict[str, Any] = {"candidate": candidate, "decision": "decline", "reason_code": code}
    if operation:
        value["operation"] = operation
    return value


def select(
    *, repository: str, tree: str, head_sha: str, api: Api, download: Download,
    now: Clock = lambda: datetime.now(timezone.utc),
    on_reason: Callable[[dict[str, Any]], None] | None = None,
) -> int:
    try:
        runs = head_runs(api, repository, head_sha)
    except OperationFailed as failure:
        if on_reason:
            on_reason(decline_record(failure.candidate, failure.code, failure.operation))
        failure.recorded = True
        raise
    except Decline as reason:
        if on_reason:
            on_reason(decline_record(None, reason.code))
        raise
    reasons = []
    if not runs:
        reason = decline("no_candidate", f"no pull_request run on {head_sha}")
        if on_reason:
            on_reason(decline_record(None, reason.code))
        raise reason
    # A rerun keeps its ID. Compare the start of each run's latest attempt.
    dated_runs = []
    for run in runs:
        try:
            started = started_at(run.get("run_started_at"))
        except (Decline, ValueError) as error:
            candidate = run.get("id")
            if not positive_int(candidate):
                candidate = None
            if on_reason:
                on_reason(decline_record(candidate, "invalid_start_time"))
            raise decline("invalid_start_time", str(error), candidate=candidate) from error
        dated_runs.append((started, run))

    checked_at = now()
    accepted: tuple[datetime, int] | None = None
    for started, run in sorted(dated_runs, key=lambda item: item[0], reverse=True):
        # GitHub reports seconds. A deferred attempt in the same second
        # must also block reuse.
        if accepted is not None and started < accepted[0]:
            break
        try:
            run_id = check_run(
                run, repository=repository, head_sha=head_sha, tree=tree,
                api=api, download=download, age=checked_at - started,
            )
            if accepted is None:
                accepted = started, run_id
        except Decline as reason:
            reasons.append(str(reason))
            if on_reason:
                on_reason(decline_record(reason.candidate, reason.code, reason.operation))
            if (run.get("head_repository") or {}).get("full_name") in (repository, None, ""):
                # Our newest run (one that names no repository may be ours) is
                # never passed over for an older success.
                accepted = None
                break
        except OperationFailed as failure:
            # Same outcome as any other unexpected error (the whole selection
            # ends and the caller runs the full proof); the record only keeps
            # which candidate and which operation were lost.
            if on_reason:
                on_reason(decline_record(failure.candidate, failure.code, failure.operation))
            failure.recorded = True
            raise
    if accepted is not None:
        run_id = accepted[1]
        if on_reason:
            on_reason({"candidate": run_id, "decision": "accept", "reason_code": "reused"})
        return run_id
    raise decline("no_reusable_proof", "; ".join(reasons) or f"no pull_request run on {head_sha}")


def gh_api(path: str) -> Any:
    return json.loads(subprocess.run(
        ["gh", "api", path], check=True, text=True, capture_output=True,
    ).stdout)


def gh_download(path: str) -> bytes:
    return subprocess.run(["gh", "api", path], check=True, capture_output=True).stdout


def write_telemetry(path: Path, payload: dict[str, Any]) -> None:
    """Best effort: a telemetry failure must never change the decision."""
    try:
        path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    except Exception as error:  # noqa: BLE001 - telemetry cannot affect reuse.
        print(f"gpu-proof-reuse telemetry not written: {type(error).__name__}: {error}", file=sys.stderr)


def decide(args: argparse.Namespace, record: Callable[[dict[str, Any]], None], records: list[dict[str, Any]]) -> int | None:
    """Return the run to reuse, or None (a reason has been recorded)."""
    try:
        tree, head_sha = queue_commit(args.root, args.merge_group_sha)
        return select(
            repository=args.repository, tree=tree, head_sha=head_sha,
            api=gh_api, download=gh_download, on_reason=record,
        )
    except Decline as reason:
        if not records:
            record(decline_record(reason.candidate, reason.code, reason.operation))
        print(f"no reusable proof: {reason}", file=sys.stderr)
    except OperationFailed as failure:
        if not failure.recorded:
            record(decline_record(failure.candidate, failure.code, failure.operation))
        print(f"no reusable proof: {failure}", file=sys.stderr)
    except Exception as error:  # noqa: BLE001 - any doubt means a full proof.
        record(decline_record(None, "api_error"))
        print(f"no reusable proof: {type(error).__name__}: {error}", file=sys.stderr)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--merge-group-sha", required=True)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--telemetry-file", type=Path)
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--run-attempt", type=int)
    parser.add_argument("--job")
    args = parser.parse_args(argv)
    records: list[dict[str, Any]] = []

    def record(value: dict[str, Any]) -> None:
        records.append(value)
        candidate = value.get("candidate")
        suffix = f" candidate={candidate}" if candidate is not None else ""
        print(f"::notice title=gpu-proof-reuse::{value['reason_code']}{suffix}", file=sys.stderr)

    run_id = decide(args, record, records)
    if args.telemetry_file:
        write_telemetry(args.telemetry_file, {
            "schema": TELEMETRY_SCHEMA,
            "event": "merge_group",
            "repository": args.repository,
            "merge_group_sha": args.merge_group_sha,
            "run_id": args.run_id,
            "run_attempt": args.run_attempt,
            "job": args.job,
            "records": records,
        })
    if run_id is None:
        return NO_REUSE
    print(run_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
