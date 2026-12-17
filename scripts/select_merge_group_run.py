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
* With ``--before``, the push changed nothing under any ``--live-path`` since
  the tip it replaced. A job whose full run must prove such a change live
  (forbidden-deps re-downloads Pulp's platform closure artifact for a new or
  changed platform record, and that artifact can expire) runs in full.
* The newest ``merge_group`` run of the same workflow file on this exact
  commit, whatever its outcome, is completed and successful, from this
  repository, on a ``gh-readonly-queue/main/`` ref, and started no more than
  MAX_AGE ago. An older run never stands in for a newer one that failed, is
  still running, or cannot be read.
* In that run's latest attempt, read in full, the named job is completed with
  ``success`` on this commit, and every ``--step`` (each step the push would
  skip) appears exactly once, completed with ``success``: the queue job did
  all the work, rather than skipping it on a classifier verdict.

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
MAX_PAGES = 10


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


def require_live_paths_unchanged(root: Path, sha: str, before: str, paths: list[str]) -> None:
    """Decline when the push changed a path whose check must be proved live on the push."""
    if not paths:
        return
    if not SHA40.fullmatch(before) or before == "0" * 40:
        raise Decline(f"push base {before!r} is not a commit, so a live check cannot be ruled out")
    for path in paths:
        if not path or path.startswith(("/", "-")) or ".." in Path(path).parts:
            raise Decline(f"live path {path!r} is not a repository path")
    resolved = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "--quiet",
                               f"{before}^{{commit}}"], text=True, capture_output=True)
    if resolved.returncode != 0 or resolved.stdout.strip() != before:
        raise Decline(f"push base {before} is not in this clone")
    changed = subprocess.run(["git", "-C", str(root), "diff", "--no-renames", "--name-only", "-z",
                              before, sha, "--", *paths], capture_output=True)
    if changed.returncode != 0:
        raise Decline(f"cannot compare {before} with {sha}")
    if changed.stdout:
        names = sorted(name for name in changed.stdout.decode("utf-8", "replace").split("\0") if name)
        raise Decline("the push changed " + ", ".join(names) + ", which the push run must prove live")


def paged(api: Api, path: str, key: str) -> list[Any]:
    """Every row of a paginated list, or Decline: a partial or malformed listing is no evidence."""
    rows: list[Any] = []
    total = None
    for page in range(1, MAX_PAGES + 1):
        body = api(f"{path}&per_page=100&page={page}")
        if not isinstance(body, dict) or not isinstance(body.get(key), list):
            raise Decline(f"{path} returned a malformed {key} listing")
        count = body.get("total_count")
        if type(count) is not int or count < 0 or (total is not None and count != total):
            raise Decline(f"{path} returned no consistent total_count")
        total = count
        rows.extend(body[key])
        if len(rows) >= total or not body[key]:
            break
    else:
        raise Decline(f"{path} lists more than {MAX_PAGES * 100} {key}")
    if len(rows) != total:
        raise Decline(f"{path} listed {len(rows)} of {total} {key}")
    if not all(isinstance(row, dict) for row in rows):
        raise Decline(f"{path} listed a malformed {key} entry")
    return rows


def check_run(run: dict[str, Any], *, repository: str, sha: str, workflow: str, job: str,
              steps: list[str], api: Api, now: Clock) -> int:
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

    jobs = paged(api, f"repos/{repository}/actions/runs/{run_id}/jobs?filter=latest", "jobs")
    matches = [row for row in jobs if row.get("name") == job]
    if len(matches) != 1:
        raise Decline(f"run {run_id} has {len(matches)} {job} jobs")
    row = matches[0]
    if (row.get("status") != "completed" or row.get("conclusion") != "success"
            or not positive_int(row.get("run_attempt"))
            or row["run_attempt"] != attempt or row.get("head_sha") != sha):
        raise Decline(f"run {run_id} {job} is {row.get('status')}/{row.get('conclusion')} "
                      f"in attempt {row.get('run_attempt')} on {row.get('head_sha')}")
    entries = row.get("steps")
    if not isinstance(entries, list) or not entries:
        raise Decline(f"run {run_id} {job} lists no steps")
    for entry in entries:
        if not (isinstance(entry, dict)
                and all(isinstance(entry.get(field), str) for field in ("name", "status"))
                and (entry.get("conclusion") is None or isinstance(entry.get("conclusion"), str))):
            raise Decline(f"run {run_id} {job} lists a malformed step {entry!r}")
    if not steps:
        raise Decline("no step names what the queue job must have run")
    for step in steps:
        found = [(entry["status"], entry.get("conclusion")) for entry in entries if entry["name"] == step]
        if found != [("completed", "success")]:
            raise Decline(f"run {run_id} {job} step {step!r} was {found}, not one completed success")
    return run_id


def queue_runs(api: Api, repository: str, sha: str, workflow: str) -> list[dict[str, Any]]:
    """Every merge_group run of the workflow on the commit, whatever its status or outcome."""
    return paged(api, f"repos/{repository}/actions/workflows/{workflow}/runs"
                      f"?event=merge_group&head_sha={sha}", "workflow_runs")


def select(*, repository: str, sha: str, workflow: str, job: str, steps: list[str], api: Api,
           now: Clock = lambda: datetime.now(timezone.utc)) -> int:
    if not WORKFLOW_FILE.fullmatch(workflow):
        raise Decline(f"workflow {workflow!r} is not a bare workflow file name")
    runs = queue_runs(api, repository, sha, workflow)
    if not runs:
        raise Decline(f"no merge_group run on {sha}")
    ids = [run.get("id") for run in runs]
    if not all(positive_int(run_id) for run_id in ids):
        raise Decline(f"a merge_group run on {sha} has an invalid ID")
    if len(set(ids)) != len(ids):
        raise Decline(f"the merge_group runs on {sha} repeat an ID")
    # The newest run on the commit is the one that stands. Whatever it says,
    # failure, still running, or unreadable, no older run speaks for it.
    newest = max(runs, key=lambda run: run["id"])
    return check_run(newest, repository=repository, sha=sha, workflow=workflow, job=job,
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
    parser.add_argument("--step", required=True, action="append", dest="steps",
                        help="a step the queue job must have run; repeat for every step the push skips")
    parser.add_argument("--before", help="the tip this push replaced (required with --live-path)")
    parser.add_argument("--live-path", action="append", default=[], dest="live_paths",
                        help="a path whose change the push run must prove live; repeatable")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--summary", type=Path, help="append the reused run here")
    args = parser.parse_args(argv)
    try:
        head_commit(args.root, args.sha)
        require_no_push_only_trigger(args.root, args.sha)
        require_live_paths_unchanged(args.root, args.sha, args.before or "", args.live_paths)
        run_id = select(repository=args.repository, sha=args.sha, workflow=args.workflow,
                        job=args.job, steps=args.steps, api=gh_api)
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
