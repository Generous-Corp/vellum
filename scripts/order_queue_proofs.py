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
ORDER_STEP = "Queue behind the entry ahead"
# How far past entries that only report (they need no Mac) a wait looks.
MAX_HOPS = 4

Api = Callable[[str], Any]


class Ambiguous(Exception):
    """An answer this script does not expect; the proof proceeds at once."""


class OutOfTime(Exception):
    """The wait's budget ran out before the next read."""


def queue_base(ref: str) -> str | None:
    """The base commit named by a merge-queue ref, None for any other ref."""
    match = QUEUE_REF.fullmatch(ref)
    return match.group(1) if match else None


def predecessor_run(api: Api, *, repository: str, base: str) -> dict[str, Any] | None:
    """The merge_group run of this workflow whose head is `base`, None when
    there is none yet. A malformed record or more than one match raises
    Ambiguous."""
    answer = api(f"repos/{repository}/actions/workflows/gpu-macos.yml/runs"
                 f"?event=merge_group&head_sha={base}&per_page=20")
    runs = answer.get("workflow_runs") if isinstance(answer, dict) else None
    if not isinstance(runs, list):
        raise Ambiguous("the run list has an unexpected form")
    found = {}
    for run in runs:
        if not (isinstance(run, dict) and type(run.get("id")) is int
                and all(isinstance(run.get(key), str)
                        for key in ("head_sha", "head_branch", "event", "path", "status"))
                and isinstance(run.get("repository"), dict)):
            raise Ambiguous("a run record has an unexpected form")
        if (run["head_sha"] == base and run["event"] == "merge_group"
                and run["path"] == WORKFLOW_PATH
                and run["repository"].get("full_name") == repository
                and QUEUE_BRANCH.fullmatch(run["head_branch"])):
            found[run["id"]] = run
    if len(found) > 1:
        raise Ambiguous(f"{len(found)} merge-group runs name {base}")
    return next(iter(found.values()), None)


def run_jobs(api: Api, *, repository: str, run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    answer = api(f"repos/{repository}/actions/runs/{run['id']}/jobs?filter=latest&per_page=100")
    jobs = answer.get("jobs") if isinstance(answer, dict) else None
    if not isinstance(jobs, list) or not all(
            isinstance(job, dict) and isinstance(job.get("name"), str) for job in jobs):
        raise Ambiguous("the job list has an unexpected form")
    return {job["name"]: job for job in jobs}


def only_reports(decide: dict[str, Any]) -> bool:
    """True when the run ahead's decide succeeded with its wait skipped: that
    entry reports a reused or unaffected proof and needs no Mac."""
    steps = decide.get("steps")
    if decide.get("conclusion") != "success" or not isinstance(steps, list):
        return False
    return any(isinstance(step, dict) and step.get("name") == ORDER_STEP
               and step.get("conclusion") == "skipped" for step in steps)


def ahead_queued(api: Api, *, repository: str, base: str, landed: Callable[[str], bool],
                 known: dict[str, dict[str, Any]]) -> tuple[bool, str]:
    """Whether the nearest entry ahead that needs a Mac has queued its proof.
    An entry that only reports is passed over for the one ahead of it."""
    for _hop in range(MAX_HOPS + 1):
        # A run once found is not looked up again; its jobs are read each time.
        run = known.get(base) or predecessor_run(api, repository=repository, base=base)
        if run is None:
            return False, f"a run for {base}"
        known[base] = run
        jobs = run_jobs(api, repository=repository, run=run)
        decide = jobs.get(DECIDE_JOB)
        if decide is None or decide.get("status") != "completed":
            # The proof job is created when decide completes; either one
            # settled means the proof ahead is already in the runner queue.
            return PROOF_JOB in jobs or run["status"] == "completed", f"run {run['id']}"
        if not only_reports(decide):
            return True, f"run {run['id']}"
        base = queue_base(f"refs/heads/{run['head_branch']}") or ""
        if landed(base):
            return True, f"run {run['id']}"
    return True, f"run {run['id']}"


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
    ahead = f"a run for {base}"
    try:
        if landed(base):
            print(f"base {base} is in main: this entry is the head; the proof queues now")
            return "head"
        deadline = clock() + max_wait

        def budgeted(path: str) -> Any:
            # Every read first checks the budget, which reads themselves spend.
            if clock() >= deadline:
                raise OutOfTime
            return api(path)

        known: dict[str, dict[str, Any]] = {}
        while True:
            ready, ahead = ahead_queued(budgeted, repository=repository, base=base,
                                        landed=landed, known=known)
            if ready:
                print(f"the entry ahead ({ahead}) has queued its proof; this proof queues now")
                return "ready"
            if clock() + interval > deadline:
                raise OutOfTime
            sleep(interval)
    except OutOfTime:
        print(f"::notice::waited {max_wait:.0f}s for {ahead} to queue its proof; this proof queues now")
        return "timeout"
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
