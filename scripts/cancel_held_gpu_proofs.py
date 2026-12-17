#!/usr/bin/env python3
"""Cancel the unfinished GPU proofs of pull-request heads that carry a HOLD.

A HOLD naming a head makes it un-approvable: only a new push can land, and
that push gets its own proof. Yet a proof queued on the held head keeps its
place in the Mac queue and builds for up to an hour. A newer push already
cancels the older proof through gpu-macos.yml's concurrency group, so this
only handles the HOLD.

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
from typing import Any, Callable

WORKFLOW_PATH = ".github/workflows/gpu-macos.yml"
SHA = re.compile(r"^[0-9a-f]{40}$")
UNFINISHED = ("queued", "in_progress", "waiting", "pending", "requested")
CONTEXT = "review-verdict"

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


def run(*, repository: str, mode: str, api: Api, cancel: Cancel) -> list[int]:
    held = held_runs(api, repository=repository)
    done = []
    for item in held:
        line = f"run {item['id']} ({item['status']}) on held head {item['head_sha'][:12]}"
        if mode == "enforce":
            cancel(item["id"])
            print(f"cancelled {line}")
            done.append(item["id"])
        else:
            print(f"::notice title=gpu-hold-cancel::would cancel {line}")
    if not held:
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
        subprocess.run(
            ["gh", "api", "--method", "POST",
             f"repos/{args.repository}/actions/runs/{run_id}/cancel"],
            check=True, text=True, capture_output=True,
        )

    try:
        run(repository=args.repository, mode=mode, api=gh_api, cancel=gh_cancel)
    except Exception as error:  # noqa: BLE001 - cleanup never fails a run.
        print(f"::warning::could not check held GPU proofs: {type(error).__name__}: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
