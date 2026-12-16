#!/usr/bin/env python3
"""Find the merge-queue run of one Linux check that already passed on this main commit.

The merge queue fast-forwards main to the commit its ``merge_group`` run
checked, so the ``push`` run that follows carries the very same commit. For a
check whose push run does the same work as its queue run, this selector lets
the push run report the queue run instead of repeating it. The GPU proof has
its own selector (select_reusable_merge_group_proof.py); this one is for the
plain Linux checks.

It prints one workflow run ID, and exits 0, only when every one of these holds:

* HEAD is the pushed commit.
* The pushed tree has no parity completion record. With one, release
  readiness binds the check to a push run on main
  (tools/provenance/verify_authority_expansion.py), so the push run does the
  work itself.
* A completed, successful ``merge_group`` run of the same workflow file, on
  this exact commit, from this repository, on a ``gh-readonly-queue/main/``
  ref, started no more than MAX_AGE ago.
* In that run's latest attempt the named job concluded ``success`` on this
  commit, and every required step concluded ``success``: the queue job did the
  work, rather than skipping it on a classifier verdict.

Anything else, including any API or parsing error, prints a reason on stderr
and exits 3: the caller then runs the full job. The selector can only decline
to reuse; it never fails a run. Tag pushes and dispatches never call it.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable


SHA40 = re.compile(r"^[0-9a-f]{40}$")
WORKFLOW_FILE = re.compile(r"^[a-z0-9][a-z0-9-]*\.yml$")
QUEUE_REF_PREFIX = "gh-readonly-queue/main/"
PUSH_ONLY_TRIGGERS = (
    "provenance/authority/expansions/full-design-import-render-v1/parity-completion-1.json",
)
NO_REUSE = 3
MAX_AGE = timedelta(hours=12)


class Decline(Exception):
    """The run must not be reused; the message says why."""


Api = Callable[[str], Any]
Clock = Callable[[], datetime]


def positive_int(value: Any) -> bool:
    return type(value) is int and value > 0


def started_at(value: Any) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value):
        raise Decline(f"run start time {value!r} is not a UTC timestamp")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def head_commit(root: Path, sha: str) -> None:
    if not SHA40.fullmatch(sha):
        raise Decline("pushed SHA is not a full lowercase SHA")
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                          check=True, text=True, capture_output=True).stdout.strip()
    if head != sha:
        raise Decline(f"HEAD {head} is not the pushed commit {sha}")


def require_no_push_only_trigger(root: Path, sha: str) -> None:
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-tree", "--name-only", "-z", sha, "--", *PUSH_ONLY_TRIGGERS],
        check=True, capture_output=True,
    ).stdout
    if listing:
        names = sorted(name for name in listing.decode("utf-8").split("\0") if name)
        raise Decline("the pushed tree has " + ", ".join(names) + ", so its push run must do the work")


def check_run(run: dict[str, Any], *, repository: str, sha: str, workflow: str, job: str,
              steps: tuple[str, ...], api: Api, now: Clock) -> int:
    run_id = run.get("id")
    attempt = run.get("run_attempt")
    if not positive_int(run_id):
        raise Decline("run has an invalid ID")
    if not positive_int(attempt):
        raise Decline(f"run {run_id} has an invalid attempt")
    age = now() - started_at(run.get("run_started_at"))
    if not timedelta(0) <= age <= MAX_AGE:
        raise Decline(f"run {run_id} started {age} ago, outside {MAX_AGE}")
    if run.get("event") != "merge_group":
        raise Decline(f"run {run_id} is a {run.get('event')} run")
    if run.get("path") != f".github/workflows/{workflow}":
        raise Decline(f"run {run_id} ran {run.get('path')}, not .github/workflows/{workflow}")
    if run.get("head_sha") != sha:
        raise Decline(f"run {run_id} ran commit {run.get('head_sha')}")
    branch = run.get("head_branch")
    if not isinstance(branch, str) or not branch.startswith(QUEUE_REF_PREFIX):
        raise Decline(f"run {run_id} ran ref {branch!r}, not a main queue ref")
    for field in ("repository", "head_repository"):
        if (run.get(field) or {}).get("full_name") != repository:
            raise Decline(f"run {run_id} {field} is outside {repository}")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise Decline(f"run {run_id} is {run.get('status')}/{run.get('conclusion')}")

    pages: list[dict[str, Any]] = []
    for page in range(1, 11):
        jobs = api(f"repos/{repository}/actions/runs/{run_id}/jobs?filter=latest&per_page=100&page={page}")
        if not isinstance(jobs, dict) or not isinstance(jobs.get("jobs"), list):
            raise Decline(f"run {run_id} returned malformed jobs page")
        pages.append(jobs)
        if len(jobs["jobs"]) < 100:
            break
    else:
        raise Decline(f"run {run_id} has more than 1000 jobs")
    rows = [row for page in pages for row in page["jobs"]]
    if any(not isinstance(row, dict) for row in rows):
        raise Decline(f"run {run_id} returned a malformed job entry")
    matches = [row for row in rows if row.get("name") == job]
    if len(matches) != 1:
        raise Decline(f"run {run_id} has {len(matches)} {job} jobs")
    row = matches[0]
    if (row.get("status") != "completed" or row.get("conclusion") != "success"
            or not positive_int(row.get("run_attempt"))
            or row["run_attempt"] != attempt or row.get("head_sha") != sha):
        raise Decline(f"run {run_id} {job} is {row.get('status')}/{row.get('conclusion')} "
                      f"in attempt {row.get('run_attempt')} on {row.get('head_sha')}")
    entries = row.get("steps")
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise Decline(f"run {run_id} {job} returned malformed steps")
    for step in steps:
        matches = [entry for entry in entries if entry.get("name") == step]
        if len(matches) != 1:
            conclusions = [entry.get("conclusion") for entry in matches]
            raise Decline(f"run {run_id} {job} step {step!r} matched {len(matches)} entries "
                          f"and concluded {conclusions}")
        entry = matches[0]
        if entry.get("status") != "completed" or entry.get("conclusion") != "success":
            raise Decline(f"run {run_id} {job} step {step!r} is "
                          f"{entry.get('status')}/{entry.get('conclusion')}")
    return run_id


def merge_group_runs(api: Api, repository: str, sha: str, workflow: str) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    for page in range(1, 11):
        batch = api(f"repos/{repository}/actions/workflows/{workflow}/runs"
                    f"?event=merge_group&head_sha={sha}"
                    f"&per_page=100&page={page}").get("workflow_runs", [])
        runs.extend(batch)
        if len(batch) < 100:
            return runs
    raise Decline(f"more than 1000 runs on {sha}")


def select(*, repository: str, sha: str, workflow: str, job: str, steps: tuple[str, ...], api: Api,
           now: Clock = lambda: datetime.now(timezone.utc)) -> int:
    if not WORKFLOW_FILE.fullmatch(workflow):
        raise Decline(f"workflow {workflow!r} is not a bare workflow file name")
    runs = merge_group_runs(api, repository, sha, workflow)
    if not runs:
        raise Decline(f"no merge_group run on {sha}")
    # Only the newest exact-commit queue result is authoritative. Falling back
    # to an older success could hide a later failure or incomplete attempt.
    run = max(runs, key=lambda value: value.get("id") if positive_int(value.get("id")) else 0)
    return check_run(run, repository=repository, sha=sha, workflow=workflow, job=job,
                     steps=steps, api=api, now=now)


def gh_api(path: str) -> Any:
    return json.loads(subprocess.run(["gh", "api", path], check=True, text=True,
                                     capture_output=True).stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--workflow", required=True, help="workflow file name, e.g. provenance.yml")
    parser.add_argument("--job", required=True, help="the job's reported name")
    parser.add_argument("--step", action="append", required=True,
                        help="a step the queue job must have run; repeat for every skipped step")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--summary", type=Path, help="append the reused run here")
    args = parser.parse_args(argv)
    try:
        head_commit(args.root, args.sha)
        require_no_push_only_trigger(args.root, args.sha)
        run_id = select(repository=args.repository, sha=args.sha, workflow=args.workflow,
                        job=args.job, steps=tuple(args.step), api=gh_api)
    except Decline as reason:
        print(f"no reusable merge-queue run: {reason}", file=sys.stderr)
        return NO_REUSE
    except Exception as error:  # noqa: BLE001 - any doubt means the full job.
        print(f"no reusable merge-queue run: {type(error).__name__}: {error}", file=sys.stderr)
        return NO_REUSE
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as handle:
            handle.write(f"{args.job} on {args.sha} reports merge-queue run "
                         f"https://github.com/{args.repository}/actions/runs/{run_id}, "
                         "which ran this job on this exact commit.\n")
    print(run_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
