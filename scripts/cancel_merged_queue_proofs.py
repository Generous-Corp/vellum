#!/usr/bin/env python3
"""Cancel the GPU proofs of merge-queue entries that have already merged.

When a merge group passes, GitHub merges every entry ahead of it as well and
leaves those entries' own groups running. Their commits are now ancestors of
main, so what those proofs decide can no longer change anything, yet each one
keeps a Mac queued or building.

Run from the push-to-main run of gpu-macos.yml, this cancels every unfinished
merge_group run of the same workflow, in this repository, on a
gh-readonly-queue/main ref, whose commit is a strict ancestor of the pushed
commit. A run on the pushed commit itself is left alone: the push run may be
reusing its result. So is a group that has not merged (its commit is not an
ancestor), a pull_request or push run, and any run from another repository.
The helper can only cancel, and any error cancels nothing more and exits 0
with a warning: this job is not a required check, and the proof jobs never
depend on it.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from typing import Any, Callable

WORKFLOW_PATH = ".github/workflows/gpu-macos.yml"
QUEUE_BRANCH = re.compile(r"^gh-readonly-queue/main/pr-[1-9][0-9]*-(?:[0-9a-f]{64}|[0-9a-f]{40})$")
SHA = re.compile(r"^([0-9a-f]{64}|[0-9a-f]{40})$")
# Every state of a run that has not finished.
UNFINISHED = ("queued", "in_progress", "waiting", "pending", "requested")

Api = Callable[[str], Any]
Cancel = Callable[[int], None]


def unfinished_queue_runs(api: Api, *, repository: str) -> list[dict[str, Any]]:
    """Unfinished merge_group runs of this workflow, in this repository, on queue refs."""
    found: dict[int, dict[str, Any]] = {}
    for status in UNFINISHED:
        for page in range(1, 11):
            batch = api(
                f"repos/{repository}/actions/workflows/gpu-macos.yml/runs"
                f"?event=merge_group&status={status}&per_page=100&page={page}"
            ).get("workflow_runs", [])
            for item in batch:
                run_id = item.get("id")
                if (type(run_id) is int and run_id > 0
                        and item.get("event") == "merge_group"
                        and item.get("path") == WORKFLOW_PATH
                        and item.get("status") == status
                        and (item.get("repository") or {}).get("full_name") == repository
                        and (item.get("head_repository") or {}).get("full_name") == repository
                        and isinstance(item.get("head_branch"), str)
                        and QUEUE_BRANCH.fullmatch(item["head_branch"])
                        and isinstance(item.get("head_sha"), str)
                        and SHA.fullmatch(item["head_sha"])):
                    found[run_id] = item
            if len(batch) < 100:
                break
    return [found[run_id] for run_id in sorted(found)]


def is_strict_ancestor(api: Api, *, repository: str, ancestor: str, tip: str) -> bool:
    """True only when GitHub reports tip strictly ahead of ancestor."""
    if ancestor == tip:
        return False
    comparison = api(f"repos/{repository}/compare/{ancestor}...{tip}?per_page=1")
    return comparison.get("status") == "ahead"


def merged_runs(api: Api, *, repository: str, tip: str) -> list[int]:
    found = []
    for item in unfinished_queue_runs(api, repository=repository):
        if is_strict_ancestor(api, repository=repository, ancestor=item["head_sha"], tip=tip):
            found.append(item["id"])
    return found


def run(*, repository: str, tip: str, api: Api, cancel: Cancel) -> list[int]:
    if not SHA.fullmatch(tip):
        print(f"{tip!r} is not a commit; nothing to cancel")
        return []
    # Decide the whole list before cancelling anything, so an error part way
    # through the reads cancels nothing.
    merged = merged_runs(api, repository=repository, tip=tip)
    for other in merged:
        cancel(other)
        print(f"cancelled run {other}: its merge group is already in main")
    if not merged:
        print("no unfinished merge group is already in main")
    return merged


def gh_api(path: str) -> Any:
    return json.loads(subprocess.run(
        ["gh", "api", path], check=True, text=True, capture_output=True,
    ).stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--sha", required=True, help="the commit the push to main created")
    args = parser.parse_args(argv)

    def gh_cancel(other: int) -> None:
        subprocess.run(
            ["gh", "api", "--method", "POST",
             f"repos/{args.repository}/actions/runs/{other}/cancel"],
            check=True, text=True, capture_output=True,
        )

    try:
        run(repository=args.repository, tip=args.sha, api=gh_api, cancel=gh_cancel)
    except Exception as error:  # noqa: BLE001 - never fail main's run over cleanup.
        print(f"::warning::could not cancel merged queue proofs: {type(error).__name__}: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
