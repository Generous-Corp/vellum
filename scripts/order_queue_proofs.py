#!/usr/bin/env python3
"""Queue a merge group's Mac proof behind the proof of the entry ahead.

GitHub hands queued self-hosted jobs to runners roughly in the order they were
queued. A merge-queue entry's gpu-macos-arm64 job is queued the moment its
`decide` job finishes, and in a wave of new groups that order is effectively
random, so the head of the queue can get a Mac last, reach the group's
timeout and take every finished proof behind it out of the queue.

Run as the last step of `decide` in a merge_group run, this waits until the
entry ahead has queued its own proof, so proofs are queued in queue order.
The entry ahead is found from the base chain: the <base> in
gh-readonly-queue/main/pr-<n>-<base> is the head commit of the group ahead,
or a commit main already contains when this entry is the head.

It only ever delays the proof, bounded by --max-wait, and proceeds at once on
a base main contains (the head), on anything it cannot read or does not
expect, and always exits 0.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from typing import Any, Callable

WORKFLOW_PATH = ".github/workflows/gpu-macos.yml"
QUEUE_REF = re.compile(r"^refs/heads/gh-readonly-queue/main/pr-[1-9][0-9]*-([0-9a-f]{40})$")
QUEUE_BRANCH = re.compile(r"^gh-readonly-queue/main/pr-[1-9][0-9]*-[0-9a-f]{40}$")
PROOF_JOB = "gpu-macos-arm64"
DECIDE_JOB = "decide"

Api = Callable[[str], Any]


class Ambiguous(Exception):
    """An answer this script does not expect; the proof proceeds at once."""


def queue_base(ref: str) -> str | None:
    """The base commit named by a merge-queue ref, None for any other ref."""
    match = QUEUE_REF.fullmatch(ref)
    return match.group(1) if match else None


def predecessor_run(api: Api, *, repository: str, base: str) -> dict[str, Any] | None:
    """The merge_group run of this workflow whose head is `base`, None when
    there is none yet. More than one is unexpected and raises Ambiguous."""
    answer = api(f"repos/{repository}/actions/workflows/gpu-macos.yml/runs"
                 f"?event=merge_group&head_sha={base}&per_page=20")
    runs = answer.get("workflow_runs") if isinstance(answer, dict) else None
    if not isinstance(runs, list):
        raise Ambiguous("the run list has an unexpected form")
    found = {run["id"]: run for run in runs
             if isinstance(run, dict) and type(run.get("id")) is int
             and run.get("head_sha") == base
             and run.get("event") == "merge_group"
             and run.get("path") == WORKFLOW_PATH
             and (run.get("repository") or {}).get("full_name") == repository
             and isinstance(run.get("head_branch"), str)
             and QUEUE_BRANCH.fullmatch(run["head_branch"])}
    if len(found) > 1:
        raise Ambiguous(f"{len(found)} merge-group runs name {base}")
    return next(iter(found.values()), None)


def predecessor_queued(api: Api, *, repository: str, run: dict[str, Any]) -> bool:
    """True once the run ahead has queued its proof, or can no longer queue it."""
    if run.get("status") == "completed":
        return True
    answer = api(f"repos/{repository}/actions/runs/{run['id']}/jobs?filter=latest&per_page=100")
    jobs = answer.get("jobs") if isinstance(answer, dict) else None
    if not isinstance(jobs, list):
        raise Ambiguous("the job list has an unexpected form")
    for job in jobs:
        if not isinstance(job, dict):
            raise Ambiguous("a job has an unexpected form")
        # The proof job is created when decide completes; either one present
        # and settled means the proof ahead is already in the runner queue.
        if job.get("name") == PROOF_JOB:
            return True
        if job.get("name") == DECIDE_JOB and job.get("status") == "completed":
            return True
    return False


def wait_for_predecessor(api: Api, *, repository: str, ref: str, event_base: str,
                         landed: Callable[[str], bool], max_wait: float, interval: float,
                         clock: Callable[[], float] = time.monotonic,
                         sleep: Callable[[float], None] = time.sleep) -> str:
    """Wait, bounded, for the entry ahead to queue its proof. Returns why it
    stopped waiting: not-queue-ref, ambiguous, head, ready, timeout or error."""
    base = queue_base(ref)
    if base is None:
        print(f"{ref} is not a merge-queue entry; the proof queues now")
        return "not-queue-ref"
    if event_base and event_base != base:
        print(f"::warning::the event names base {event_base}, the ref {base}; the proof queues now")
        return "ambiguous"
    try:
        if landed(base):
            print(f"base {base} is in main: this entry is the head; the proof queues now")
            return "head"
        deadline = clock() + max_wait
        run = None
        while True:
            if run is None:
                run = predecessor_run(api, repository=repository, base=base)
            if run is not None and predecessor_queued(api, repository=repository, run=run):
                print(f"the entry ahead (run {run['id']}) has queued its proof; this proof queues now")
                return "ready"
            if clock() + interval > deadline:
                ahead = f"run {run['id']}" if run else f"a run for {base}"
                print(f"::notice::waited {max_wait:.0f}s for {ahead} to queue its proof; this proof queues now")
                return "timeout"
            sleep(interval)
    except Ambiguous as error:
        print(f"::warning::{error}; the proof queues now")
        return "ambiguous"
    except Exception as error:  # noqa: BLE001 - never hold or fail the proof over ordering.
        print(f"::warning::could not read the entry ahead ({type(error).__name__}: {error}); "
              "the proof queues now")
        return "error"


def github_api(path: str) -> Any:
    request = urllib.request.Request(
        f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/{path}",
        headers={"Accept": "application/vnd.github+json",
                 "Authorization": f"Bearer {os.environ['GH_TOKEN']}"})
    with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - fixed https host.
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        return json.loads(response.read().decode("utf-8"), strict=False)


def in_main(base: str) -> bool:
    code = subprocess.run(
        ["git", "merge-base", "--is-ancestor", base, "refs/remotes/origin/main"],
        capture_output=True, check=False).returncode
    if code not in (0, 1):  # 1 is "not an ancestor"; anything else is an error.
        raise RuntimeError(f"git merge-base exited {code}")
    return code == 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--event-base", default="")
    parser.add_argument("--max-wait", type=float, default=600.0)
    parser.add_argument("--interval", type=float, default=15.0)
    args = parser.parse_args(argv)
    wait_for_predecessor(github_api, repository=args.repository, ref=args.ref,
                         event_base=args.event_base, landed=in_main,
                         max_wait=args.max_wait, interval=args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
