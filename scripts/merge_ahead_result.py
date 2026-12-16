#!/usr/bin/env python3
"""Read one pull request's merge-ahead result from a workflow run, or refuse.

This is the rule a reader of merge-ahead.yml (the Shipyard steward) applies.
A run counts only when all of these hold:

- it is a `push` or `workflow_dispatch` run of .github/workflows/merge-ahead.yml
  in this repository;
- its head_sha is main's current tip. The head_branch name is not enough: a
  tag named `main` reports head_branch "main", and it can carry an edited copy
  of the workflow;
- exactly one of its jobs is named `merge-ahead <pr> <head>` for the pull
  request's current head.

A job that succeeded is "pass" and one that failed is "fail". Anything else,
including a cancelled or skipped job, is no result (None).
"""
from __future__ import annotations

import re

WORKFLOW_PATH = ".github/workflows/merge-ahead.yml"
TRUSTED_EVENTS = frozenset({"push", "workflow_dispatch"})
SHA_RE = re.compile(r"[0-9a-f]{40}")


def result(run: dict, jobs: list[dict], *, repository: str, main_tip: str,
           pr: int, pr_head: str) -> str | None:
    if not SHA_RE.fullmatch(main_tip) or not SHA_RE.fullmatch(pr_head):
        return None
    if isinstance(pr, bool) or not isinstance(pr, int) or pr < 1:
        return None
    if run.get("event") not in TRUSTED_EVENTS:
        return None
    if run.get("path") != WORKFLOW_PATH:
        return None
    head_repo = run.get("head_repository")
    if not isinstance(head_repo, dict) or head_repo.get("full_name") != repository:
        return None
    if run.get("head_sha") != main_tip:
        return None
    name = f"merge-ahead {pr} {pr_head}"
    matching = [job for job in jobs if isinstance(job, dict) and job.get("name") == name]
    if len(matching) != 1:
        return None
    job = matching[0]
    if job.get("status") != "completed":
        return None
    return {"success": "pass", "failure": "fail"}.get(job.get("conclusion"))
