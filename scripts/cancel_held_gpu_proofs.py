#!/usr/bin/env python3
"""Cancel the unfinished GPU proofs of pull-request heads that hold a HOLD verdict.

A proof queued on a held head keeps its place in the Mac queue and builds for
up to an hour, yet its result can never matter: a HOLD naming a head makes it
un-approvable, and only a new push, which gets its own proof, can land. A run
is cancelled only when its exact head carries a HOLD.

Nothing else cancels. A closed, labelled, stale or merged pull request is not
read: those states are reversible or already handled by gpu-macos.yml's
concurrency group, which cancels the proof of a head that moved.

The `pull_requests` of every run is still validated before anything is
selected: a malformed value (not a list, or an entry without a valid number)
aborts the whole pass with no cancel. A missing `workflow_runs` list in a
run-list answer, or a status answer that is not a list, aborts it too.

It reads every unfinished pull_request run of gpu-macos.yml in this
repository (never a fork's), and the `review-verdict` commit status of each
run's head. A head is held only when that status's latest state is `failure`
and its description begins "a HOLD naming head <first 12 of that head>",
the wording of the pinned Shipyard rule that review-verdict.yml runs.

In `shadow` mode, the default, it only prints what it would cancel. In
`enforce` mode it cancels. It decides the whole list before cancelling
anything; an error while deciding cancels nothing and exits 0 with a warning.
A cancel that fails is reported and the rest of the batch still runs, and a run
that already finished is skipped. This is not a required check and nothing
depends on it.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from typing import Any, Callable

WORKFLOW_PATH = ".github/workflows/gpu-macos.yml"
SHA = re.compile(r"^[0-9a-f]{40}$")
UNFINISHED = ("queued", "in_progress", "waiting", "pending", "requested")
CONTEXT = "review-verdict"


Api = Callable[[str], Any]
Cancel = Callable[[int], None]


class AlreadyFinished(Exception):
    """The run to cancel had already finished: nothing to do."""


def unfinished_pr_runs(api: Api, *, repository: str) -> list[dict[str, Any]]:
    found: dict[int, dict[str, Any]] = {}
    for status in UNFINISHED:
        for page in range(1, 11):
            answer = api(
                f"repos/{repository}/actions/workflows/gpu-macos.yml/runs"
                f"?event=pull_request&status={status}&per_page=100&page={page}"
            )
            batch = answer.get("workflow_runs") if isinstance(answer, dict) else None
            if not isinstance(batch, list):
                raise ValueError(f"run list for status {status} page {page} had no workflow_runs list")
            for item in batch:
                run_id = item.get("id")
                if (type(run_id) is int and run_id > 0
                        and item.get("event") == "pull_request"
                        and item.get("path") == WORKFLOW_PATH
                        and item.get("status") == status
                        and (item.get("repository") or {}).get("full_name") == repository
                        and (item.get("head_repository") or {}).get("full_name") == repository
                        and isinstance(item.get("head_sha"), str)
                        and SHA.fullmatch(item["head_sha"])):
                    found[run_id] = item
            if len(batch) < 100:
                break
    return [found[run_id] for run_id in sorted(found)]


def is_held(api: Api, *, repository: str, sha: str) -> bool:
    """True only when the head's newest review-verdict status is a HOLD on it."""
    statuses = api(f"repos/{repository}/commits/{sha}/statuses?per_page=100")
    if not isinstance(statuses, list):
        raise ValueError(f"statuses of {sha[:12]} did not answer a list")
    for status in statuses:  # newest first
        if status.get("context") != CONTEXT:
            continue
        description = status.get("description") or ""
        return (status.get("state") == "failure"
                and description.startswith(f"a HOLD naming head {sha[:12]}"))
    return False


def held_runs(api: Api, *, repository: str) -> list[dict[str, Any]]:
    verdicts: dict[str, bool] = {}
    held = []
    for item in unfinished_pr_runs(api, repository=repository):
        sha = item["head_sha"]
        if sha not in verdicts:
            verdicts[sha] = is_held(api, repository=repository, sha=sha)
        if verdicts[sha]:
            held.append(item)
    return held


def run_pull_numbers(items: list[dict[str, Any]]) -> dict[int, list[int]]:
    """The pull requests each run names, validated for every run before any selection.

    An omitted `pull_requests` and an explicit `[]` both name none (the run is
    kept). Anything else that is not a list of entries with a valid number
    raises, which aborts the whole pass.
    """
    named: dict[int, list[int]] = {}
    for item in items:
        entries = item.get("pull_requests", [])
        if not isinstance(entries, list):
            raise ValueError(f"run {item['id']} has a malformed pull_requests value")
        numbers = []
        for entry in entries:
            number = entry.get("number") if isinstance(entry, dict) else None
            if type(number) is not int or number <= 0:
                raise ValueError(f"run {item['id']} pull_requests has an entry without a valid number")
            numbers.append(number)
        named[item["id"]] = numbers
    return named


def doomed_runs(api: Api, *, repository: str) -> list[tuple[dict[str, Any], str]]:
    """Every run to cancel, with the reason, decided before anything is cancelled."""
    verdicts: dict[str, bool] = {}
    items = unfinished_pr_runs(api, repository=repository)
    run_pull_numbers(items)  # before any selection: a malformed list aborts the pass
    doomed = []
    for item in items:
        sha = item["head_sha"]
        if sha not in verdicts:
            verdicts[sha] = is_held(api, repository=repository, sha=sha)
        if verdicts[sha]:
            doomed.append((item, f"held head {sha[:12]}"))
    return doomed


def run(*, repository: str, mode: str, api: Api, cancel: Cancel) -> list[int]:
    doomed = doomed_runs(api, repository=repository)
    done = []
    for item, reason in doomed:
        line = f"run {item['id']} ({item['status']}) on {reason}"
        if mode == "enforce":
            try:
                cancel(item["id"])
            except AlreadyFinished:
                print(f"already finished, nothing to cancel: {line}")
                continue
            except Exception as error:  # noqa: BLE001 - keep going through the batch.
                print(f"::warning::could not cancel {line}: {type(error).__name__}: {error}")
                continue
            print(f"cancelled {line}")
            done.append(item["id"])
        else:
            print(f"::notice title=gpu-hold-cancel::would cancel {line}")
    if not doomed:
        print("no unfinished GPU proof is on a held head")
    return done


def gh_api(path: str) -> Any:
    return json.loads(subprocess.run(
        ["gh", "api", path], check=True, text=True, capture_output=True,
    ).stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--mode", default="shadow",
                        help="`enforce` cancels; anything else only reports")
    args = parser.parse_args(argv)
    mode = "enforce" if args.mode == "enforce" else "shadow"

    def gh_cancel(run_id: int) -> None:
        try:
            subprocess.run(
                ["gh", "api", "--method", "POST",
                 f"repos/{args.repository}/actions/runs/{run_id}/cancel"],
                check=True, text=True, capture_output=True,
            )
        except subprocess.CalledProcessError as error:
            # GitHub answers 409 for a run that is no longer cancellable.
            if "HTTP 409" in f"{error.stderr}{error.stdout}":
                raise AlreadyFinished(str(run_id)) from error
            raise

    try:
        run(repository=args.repository, mode=mode, api=gh_api, cancel=gh_cancel)
    except Exception as error:  # noqa: BLE001 - cleanup never fails a run.
        print(f"::warning::could not check GPU proofs, cancelled nothing more: {type(error).__name__}: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
