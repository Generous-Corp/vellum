#!/usr/bin/env python3
"""Cancel the unfinished GPU proofs of pull-request heads that cannot land.

A proof queued on such a head keeps its place in the Mac queue and builds for
up to an hour, yet its result can never matter. A run is cancelled when:

- its head carries a HOLD: a HOLD naming a head makes it un-approvable, and
  only a new push, which gets its own proof, can land;
- its head is no longer its pull request's head. gpu-macos.yml's concurrency
  group usually cancels the older proof, but not always;
- its pull request is closed;
- its pull request carries `owner-decision`, `superseded` or a `PARKED/*`
  label, which the merge pipeline skips.

A run's pull request comes from the run's `pull_requests` entry, or, when that
is empty, the pull requests whose head is the run's branch. A run with no
single such pull request is kept. Its head, state and labels are read from the
pull request itself, after the runs are listed, so a run started by a newer
push is never mistaken for a stale one. Mergeability (DIRTY) is not read: it
is computed lazily and is often unknown, and a merge push that repairs a
DIRTY pull request makes the old head stale anyway.

It reads every unfinished pull_request run of gpu-macos.yml in this
repository (never a fork's), and the `review-verdict` commit status of each
run's head. A head is held only when that status's latest state is `failure`
and its description begins "a HOLD naming head <first 12 of that head>",
the wording of the pinned Shipyard rule that review-verdict.yml runs.

In `shadow` mode, the default, it only prints what it would cancel. In
`enforce` mode it cancels. It decides the whole list before cancelling
anything, and any error cancels nothing more and exits 0 with a warning:
this is not a required check and nothing depends on it.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.parse
from typing import Any, Callable

WORKFLOW_PATH = ".github/workflows/gpu-macos.yml"
SHA = re.compile(r"^[0-9a-f]{40}$")
UNFINISHED = ("queued", "in_progress", "waiting", "pending", "requested")
CONTEXT = "review-verdict"
SKIP_LABELS = ("owner-decision", "superseded")
SKIP_LABEL_PREFIX = "PARKED/"

Api = Callable[[str], Any]
Cancel = Callable[[int], None]


def unfinished_pr_runs(api: Api, *, repository: str) -> list[dict[str, Any]]:
    found: dict[int, dict[str, Any]] = {}
    for status in UNFINISHED:
        for page in range(1, 11):
            batch = api(
                f"repos/{repository}/actions/workflows/gpu-macos.yml/runs"
                f"?event=pull_request&status={status}&per_page=100&page={page}"
            ).get("workflow_runs", [])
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


def read_pull(api: Api, *, repository: str, number: int) -> dict[str, Any]:
    """The pull request's state, head and labels; a malformed answer raises."""
    pull = api(f"repos/{repository}/pulls/{number}")
    state = pull.get("state")
    sha = (pull.get("head") or {}).get("sha")
    labels = pull.get("labels")
    if (state not in ("open", "closed") or not isinstance(sha, str) or not SHA.fullmatch(sha)
            or not isinstance(labels, list)
            or not all(isinstance(label, dict) and isinstance(label.get("name"), str)
                       for label in labels)):
        raise ValueError(f"pull request {number} answered without a state, head or labels")
    return {"number": number, "state": state, "head_sha": sha,
            "labels": [label["name"] for label in labels]}


def pull_numbers(api: Api, *, repository: str, item: dict[str, Any]) -> list[int]:
    numbers = [entry.get("number") for entry in item.get("pull_requests") or []]
    if numbers:
        return [n for n in numbers if type(n) is int and n > 0]
    branch = item.get("head_branch")
    if not isinstance(branch, str) or not branch:
        return []
    owner = repository.split("/", 1)[0]
    head = urllib.parse.quote(f"{owner}:{branch}", safe="")
    found = api(f"repos/{repository}/pulls?state=all&head={head}&per_page=100")
    if not isinstance(found, list):
        raise ValueError(f"pull request lookup for {branch} did not answer a list")
    return [p["number"] for p in found
            if isinstance(p, dict) and type(p.get("number")) is int and p["number"] > 0]


def pull_reason(pull: dict[str, Any], sha: str) -> str | None:
    if pull["state"] != "open":
        return "closed pull request"
    if pull["head_sha"] != sha:
        return f"stale head (pull request head is {pull['head_sha'][:12]})"
    for name in pull["labels"]:
        if name in SKIP_LABELS or name.startswith(SKIP_LABEL_PREFIX):
            return f"label {name}"
    return None


def doomed_runs(api: Api, *, repository: str) -> list[tuple[dict[str, Any], str]]:
    """Every run to cancel, with the reason, decided before anything is cancelled."""
    verdicts: dict[str, bool] = {}
    pulls: dict[int, dict[str, Any]] = {}
    doomed = []
    for item in unfinished_pr_runs(api, repository=repository):
        sha = item["head_sha"]
        if sha not in verdicts:
            verdicts[sha] = is_held(api, repository=repository, sha=sha)
        if verdicts[sha]:
            doomed.append((item, f"held head {sha[:12]}"))
            continue
        numbers = pull_numbers(api, repository=repository, item=item)
        if len(numbers) != 1:
            continue  # no single pull request to judge by: keep the run
        number = numbers[0]
        if number not in pulls:
            pulls[number] = read_pull(api, repository=repository, number=number)
        reason = pull_reason(pulls[number], sha)
        if reason:
            doomed.append((item, f"head {sha[:12]} of #{number}: {reason}"))
    return doomed


def run(*, repository: str, mode: str, api: Api, cancel: Cancel) -> list[int]:
    doomed = doomed_runs(api, repository=repository)
    done = []
    for item, reason in doomed:
        line = f"run {item['id']} ({item['status']}) on {reason}"
        if mode == "enforce":
            cancel(item["id"])
            print(f"cancelled {line}")
            done.append(item["id"])
        else:
            print(f"::notice title=gpu-hold-cancel::would cancel {line}")
    if not doomed:
        print("no unfinished GPU proof is on a head that cannot land")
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
        subprocess.run(
            ["gh", "api", "--method", "POST",
             f"repos/{args.repository}/actions/runs/{run_id}/cancel"],
            check=True, text=True, capture_output=True,
        )

    try:
        run(repository=args.repository, mode=mode, api=gh_api, cancel=gh_cancel)
    except Exception as error:  # noqa: BLE001 - cleanup never fails a run.
        print(f"::warning::could not check GPU proofs, cancelled nothing more: {type(error).__name__}: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
