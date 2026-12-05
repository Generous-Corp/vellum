#!/usr/bin/env python3
"""The flake-exoneration mode and the evidence that must exist before it may enforce.

scripts/flake_policy.json is the one switch for scripts/flake_exoneration.py and
scripts/flake_quarantine.py. `shadow` (the default) computes and records every
verdict but changes no job outcome and writes no issue. `enforce` lets an
excused merge-group run continue and lets the sweep open and expire quarantine
issues, and it takes effect only when the file also records the graduation
evidence:

- shadow_since: when shadow verdicts started being recorded; at least 5 days
  before now;
- confirmed: at least 8 distinct would-excuse decisions, each confirmed by a
  later merge-group run of the same pull request head that passed the test,
  all decided after shadow_since and after the latest false excusal;
- false_excusals: a would-excuse decision later shown to be a real failure.
  Each one resets the count: only confirmations decided after it count.

Anything malformed, missing or contradictory reads as shadow, and `check`
exits 1, so a pull request that flips the mode early fails its checks.
`verify` re-reads every confirmed pair through the GitHub API.

    flake_policy.py check [--policy F]
    flake_policy.py verify --repo O/R [--policy F]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

SCHEMA = "vellum.flake-policy.v1"
SHADOW = "shadow"
ENFORCE = "enforce"
MIN_SHADOW_DAYS = 5
MIN_CONFIRMED = 8
QUARANTINE_DAYS = 14
DEFAULT_PATH = Path(__file__).resolve().parent / "flake_policy.json"


def _time(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else None


def load(path: str | Path | None) -> Any:
    """The parsed policy file, or None when it cannot be read."""
    try:
        return json.loads(Path(path or DEFAULT_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def problems(policy: Any) -> list[str]:
    """Why the policy file is malformed; empty when its shape is valid."""
    if not isinstance(policy, dict):
        return ["the policy file is unreadable"]
    out = []
    if policy.get("schema") != SCHEMA:
        out.append(f"schema is not {SCHEMA}")
    if set(policy) - {"schema", "note", "mode", "shadow_since", "confirmed", "false_excusals"}:
        out.append("unknown keys")
    if policy.get("mode") not in (SHADOW, ENFORCE):
        out.append("mode must be shadow or enforce")
    if policy.get("shadow_since") is not None and _time(policy.get("shadow_since")) is None:
        out.append("shadow_since must be an ISO time with a zone, or null")
    confirmed = policy.get("confirmed")
    if not isinstance(confirmed, list):
        out.append("confirmed must be a list")
    else:
        for i, c in enumerate(confirmed):
            if (not isinstance(c, dict) or set(c) != {"run_id", "confirming_run_id", "pr", "head_sha",
                                                       "test", "decided_at", "confirmed_at"}
                    or not _positive_int(c.get("run_id")) or not _positive_int(c.get("confirming_run_id"))
                    or not _positive_int(c.get("pr")) or not isinstance(c.get("test"), str)
                    or not isinstance(c.get("head_sha"), str) or len(c.get("head_sha", "")) != 40
                    or _time(c.get("decided_at")) is None or _time(c.get("confirmed_at")) is None
                    or _time(c["confirmed_at"]) <= _time(c["decided_at"])
                    or c["run_id"] == c["confirming_run_id"]):
                out.append(f"confirmed[{i}] is malformed")
    falses = policy.get("false_excusals")
    if not isinstance(falses, list):
        out.append("false_excusals must be a list")
    else:
        for i, f in enumerate(falses):
            if (not isinstance(f, dict) or set(f) != {"run_id", "found_at", "why"}
                    or not _positive_int(f.get("run_id")) or _time(f.get("found_at")) is None
                    or not isinstance(f.get("why"), str) or not f["why"].strip()):
                out.append(f"false_excusals[{i}] is malformed")
    return out


def graduation(policy: dict, now: dt.datetime) -> list[str]:
    """Why the evidence does not yet allow enforcing; empty when it does."""
    out = []
    since = _time(policy.get("shadow_since"))
    if since is None:
        out.append("shadow_since is not set")
    elif now - since < dt.timedelta(days=MIN_SHADOW_DAYS):
        out.append(f"shadow began {since.isoformat()}, under {MIN_SHADOW_DAYS} days ago")
    reset = max((_time(f["found_at"]) for f in policy["false_excusals"]), default=None)
    floor = max((t for t in (since, reset) if t is not None), default=None)
    counted = {c["run_id"] for c in policy["confirmed"]
               if floor is not None and _time(c["decided_at"]) > floor and _time(c["confirmed_at"]) <= now}
    if len(counted) < MIN_CONFIRMED:
        out.append(f"{len(counted)} confirmed would-excuse decisions count, needs {MIN_CONFIRMED}"
                   + (" (a false excusal reset the count)" if reset else ""))
    return out


def effective_mode(policy: Any, now: dt.datetime) -> tuple[str, list[str]]:
    """`enforce` only when the file asks for it, is well formed and the evidence allows it."""
    bad = problems(policy)
    if bad:
        return SHADOW, bad
    if policy["mode"] != ENFORCE:
        return SHADOW, []
    refused = graduation(policy, now)
    return (SHADOW, refused) if refused else (ENFORCE, [])


def check(policy: Any, now: dt.datetime) -> tuple[int, str]:
    mode, reasons = effective_mode(policy, now)
    asked = policy.get("mode") if isinstance(policy, dict) else None
    if reasons and (asked == ENFORCE or problems(policy)):
        return 1, "flake policy refused: " + "; ".join(reasons)
    return 0, f"flake policy: {mode}"


# --------------------------------------------------------------------------
# verify: re-read every confirmed pair.
# --------------------------------------------------------------------------


def verify_pair(api: Any, entry: dict, repo: str) -> str | None:
    """Why a confirmed pair does not hold, or None when the API shows it."""
    import flake_exoneration as fx  # imported here so `check` needs no sibling module

    decided = api.json(f"repos/{repo}/actions/runs/{entry['run_id']}")
    confirming = api.json(f"repos/{repo}/actions/runs/{entry['confirming_run_id']}")
    for name, run in (("decision", decided), ("confirming", confirming)):
        if not fx.trusted_run(run, repo, "merge_group"):
            return f"the {name} run is not this repository's merge-group gpu-macos run"
    if decided.get("conclusion") != "failure" or confirming.get("conclusion") != "success":
        return "the decision run did not fail or the confirming run did not pass"
    if (fx.parse_time(confirming.get("created_at")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc)) <= (
            fx.parse_time(decided.get("created_at")) or dt.datetime.max.replace(tzinfo=dt.timezone.utc)):
        return "the confirming run did not start after the decision run"
    for run in (decided, confirming):
        scope = fx.read_scope(api, run["head_branch"].rsplit("-", 1)[-1], run["head_sha"])
        if not scope.read or entry["pr"] not in scope.prs or entry["head_sha"] not in scope.heads:
            return f"run {run['id']} does not carry pull request #{entry['pr']} at {entry['head_sha']}"
    job = fx.proof_job(api, entry["confirming_run_id"])
    log = api.job_log(job.get("id")) if job else None
    seen = fx.read_job_log(log) if log else None
    if seen is None or entry["test"] not in seen.passed or entry["test"] in seen.not_passed:
        return "the confirming run's log does not show the test passing"
    return None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--policy", default=str(DEFAULT_PATH))
    v = sub.add_parser("verify")
    v.add_argument("--repo", required=True)
    v.add_argument("--policy", default=str(DEFAULT_PATH))
    a = ap.parse_args(argv[1:])
    policy = load(a.policy)
    now = dt.datetime.now(dt.timezone.utc)
    if a.cmd == "check":
        code, message = check(policy, now)
        print(message, file=sys.stderr if code else sys.stdout)
        return code
    bad = problems(policy)
    if bad:
        print("flake policy malformed: " + "; ".join(bad), file=sys.stderr)
        return 1
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import flake_exoneration as fx
    api = fx.Api(a.repo)
    failures = 0
    for entry in policy["confirmed"]:
        why = verify_pair(api, entry, a.repo)
        print(f"run {entry['run_id']} -> {entry['confirming_run_id']}: {why or 'confirmed'}")
        failures += 1 if why else 0
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
