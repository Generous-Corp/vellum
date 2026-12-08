#!/usr/bin/env python3
"""Suggest related local branches before a push and record the advice locally."""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from release_dry_run import RELEASE_PATHS  # noqa: E402

BASE = "refs/remotes/origin/main"
BRANCH_PREFIX = "refs/heads/"
RECENT_DAYS = 14
MAX_CANDIDATES = 12
MAX_REPORT = 5


@dataclass
class Partner:
    branch: str
    commits: int
    contained: bool
    shared_work: bool
    overlap: list[str]


def git(*args: str) -> str:
    result = subprocess.run(
        ["git", *args], capture_output=True, text=True, errors="surrogateescape",
    )
    return result.stdout if result.returncode == 0 else ""


def recent_branches() -> list[str]:
    cutoff = time.time() - RECENT_DAYS * 86400
    refs = git("for-each-ref", "--sort=-committerdate",
               "--format=%(refname)%09%(committerdate:unix)", BRANCH_PREFIX)
    branches = []
    for line in refs.splitlines():
        ref, _, timestamp = line.partition("\t")
        if timestamp.isdigit() and int(timestamp) >= cutoff and ref != BRANCH_PREFIX + "main":
            branches.append(ref)
    return branches


def commits_ahead(ref: str) -> int:
    count = git("rev-list", "--count", f"{BASE}..{ref}").strip()
    return int(count) if count.isdigit() else 0


def observatory_families() -> dict[str, tuple[str, ...]]:
    path_map = SCRIPTS.parent / "provenance/pulp-observatory/legacy-path-map.yaml"
    mappings = json.loads(path_map.read_text(encoding="utf-8"))["mappings"]
    return {mapping["id"]: tuple(mapping["vellum_paths"]) for mapping in mappings}


def areas(ref: str, families: dict[str, tuple[str, ...]]) -> set[str]:
    changed = git("diff", "--name-only", "--no-renames", "-z", f"{BASE}...{ref}", "--")
    result = set()
    for path in changed.split("\0"):
        if path in RELEASE_PATHS or path.startswith((
            "scripts/release_", "scripts/test_release_", ".github/workflows/release-",
        )):
            result.add("release")
        elif path.startswith(("cmake/", "framework/tools/cmake/", "graphics/tests/",
                              "scripts/", "tools/mirror/")) and "provider" in Path(path).name.lower():
            result.add("provider")
        elif path.startswith(("scripts/ci", "scripts/test_ci_", "scripts/run_ci_lane.py",
                              "scripts/gates.sh", "scripts/test_gates.py", "tools/ci/",
                              ".githooks/", ".github/workflows/", ".github/actions/")):
            result.add("scripts/ci")
        elif path.startswith("tools/framework-tests/"):
            result.add("tools/framework-tests")
        elif path.startswith(("framework/", "gpu-runtime/")):
            result.add(path.split("/", 1)[0])
        else:
            result.update(name for name, prefixes in families.items() if path.startswith(prefixes))
    return result


def record_advice(branch: str, partners: list[Partner], area: str) -> None:
    git_dir = git("rev-parse", "--absolute-git-dir").rstrip("\n")
    if not git_dir:
        return
    entry = {
        "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "branch": branch,
        "suggested_partners": [partner.branch for partner in partners],
        "area": area,
    }
    try:
        with (Path(git_dir) / "pr-batch-advice.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def advise(current: str, head: str, recent: list[str],
           families: dict[str, tuple[str, ...]]) -> None:
    if current == BRANCH_PREFIX + "main" or commits_ahead(head) == 0:
        return
    here = areas(head, families)
    related = []
    for candidate in [ref for ref in recent if ref != current][:MAX_CANDIDATES]:
        count = commits_ahead(candidate)
        if count == 0:
            continue
        common = git("merge-base", head, candidate).strip()
        shared_work = bool(common and commits_ahead(common))
        contained = shared_work and common == git("rev-parse", candidate).strip()
        overlap = sorted(here & areas(candidate, families))
        if shared_work or overlap:
            related.append(Partner(candidate.removeprefix(BRANCH_PREFIX), count,
                                   contained, shared_work, overlap))
    if not related:
        return

    related.sort(key=lambda partner: (not partner.shared_work, -partner.commits))
    shown = related[:MAX_REPORT]
    branch = current.removeprefix(BRANCH_PREFIX)
    print(f"[pre-push] pr-batching for {branch}: consider combining with", file=sys.stderr)
    for partner in shown:
        if partner.contained:
            why = "already contained in this branch"
        elif partner.shared_work:
            why = "shares unmerged work"
        else:
            why = "same area (" + ", ".join(partner.overlap) + ")"
        print(f"[pre-push]   {partner.branch} ({partner.commits} ahead, {why})", file=sys.stderr)
    print("[pre-push] A combined PR can save a merge-group GPU proof. Keep urgent, "
          "unfinished, or independently revertible changes separate.", file=sys.stderr)
    print("[pre-push] Silence this advice with VELLUM_SKIP_PR_BATCH_ADVICE=1.", file=sys.stderr)

    # Use the first recommendation's shared area or the pushed branch's area.
    area = (shown[0].overlap or sorted(here) or ["unclassified"])[0]
    record_advice(branch, shown, area)


def branch_updates() -> dict[str, str]:
    branches = {}
    for line in sys.stdin:
        local_ref, head, remote_ref, _ = line.split()
        if local_ref == "(delete)" or not remote_ref.startswith(BRANCH_PREFIX):
            continue
        if remote_ref == BRANCH_PREFIX + "main":
            continue
        if local_ref == "HEAD":
            local_ref = git("symbolic-ref", "--quiet", "HEAD").strip()
        branch = local_ref if local_ref.startswith(BRANCH_PREFIX) else remote_ref
        branches[branch] = head
    return branches


def main() -> int:
    if os.environ.get("VELLUM_SKIP_PR_BATCH_ADVICE") == "1":
        return 0

    if sys.argv[1:] == ["--pre-push"]:
        branches = branch_updates()
    else:
        current = git("symbolic-ref", "--quiet", "HEAD").strip()
        branches = {current: "HEAD"} if current.startswith(BRANCH_PREFIX) else {}

    if branches:
        recent = recent_branches()
        families = observatory_families()
        for branch, head in branches.items():
            advise(branch, head, recent, families)
    return 0


if __name__ == "__main__":
    sys.exit(main())
