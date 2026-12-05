#!/usr/bin/env python3
"""Quarantine for a failure signature the merge-group gate keeps excusing as a flake.

scripts/flake_exoneration.py records every verdict it reaches on a failed
merge-group run as a `vellum-flake-verdict` artifact. A signature excused by
corroboration on 3 or more runs in 7 days is a known flake, and this tool lets
the gate excuse it for a bounded time without waiting for fresh corroboration:

- `sweep` (the scheduled flake-quarantine.yml workflow) counts verdict records
  from trusted runs (this repository's gpu-macos.yml, merge_group event), one
  per distinct set of group pull requests. A signature at the threshold gets a new owner issue labelled `ci:flake` and
  `flake-quarantine`, whose body carries a `vellum-flake-quarantine/v1` marker
  with the exact signature, its start and an expiry at most 14 days later. A
  quarantine whose expiry has passed loses the `flake-quarantine` label and
  gets a comment; the issue stays open for its owner. Only excusals after a
  signature's latest quarantine started count toward the next one.
- `active` (the merge-group gate, before ctest) writes the active
  quarantines for scripts/flake_exoneration.py. The quarantined test still
  runs in the gate; only a failure with exactly the quarantined signature is
  reported as advisory, and any other failure still blocks.

An issue quarantines its signature only while it is open, carries both
labels, was opened by the workflow's bot, has at least one assignee (the
owner), its body was never edited, its marker's start is within 10 minutes
of the issue's creation, the expiry has not passed and is at most 14 days
after creation, and the runs its marker cites are trusted merge-group
verdicts that excused exactly this signature by corroboration, from at least
3 distinct groups in the 7 days before it began. Closing the issue or removing the label ends it at
once. A quarantine never covers a run whose change touches the test (see
flake_exoneration.py). Any read failure yields an empty list.

Unless scripts/flake_policy.py reads `enforce`, `active` writes an empty list
and `sweep` only reports what it would do.

    flake_quarantine.py active --repo O/R --policy F --out F
    flake_quarantine.py sweep  --repo O/R [--dry-run]
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flake_exoneration as fx  # noqa: E402
import flake_policy  # noqa: E402

MARKER_SCHEMA = "vellum-flake-quarantine/v1"
MARKER_RE = re.compile(r"<!--\s*" + re.escape(MARKER_SCHEMA) + r"\s+(\{.*?\})\s*-->", re.S)
FLAKE_LABEL = "ci:flake"
QUARANTINE_LABEL = "flake-quarantine"
BOT_LOGIN = "github-actions[bot]"
ARTIFACT_NAME = fx.VERDICT_ARTIFACT
RECORD_FILE = fx.VERDICT_FILE
THRESHOLD = 3
WINDOW_DAYS = 7
QUARANTINE_DAYS = flake_policy.QUARANTINE_DAYS
START_SLACK = dt.timedelta(minutes=10)
MAX_RECORD_BYTES = fx.MAX_RECORD_BYTES


@dataclass(frozen=True)
class Quarantine:
    number: int
    signature: fx.Signature
    state: str
    labels: frozenset[str]
    author: str
    assignees: int
    edited: bool | None   # None when unknown
    created_at: dt.datetime
    quarantined_at: dt.datetime
    expires_at: dt.datetime

    def active(self, now: dt.datetime, bot: str = BOT_LOGIN) -> bool:
        return (self.state == "open" and {FLAKE_LABEL, QUARANTINE_LABEL} <= self.labels
                and self.author == bot and self.assignees > 0 and self.edited is False
                and abs(self.quarantined_at - self.created_at) <= START_SLACK
                and self.expires_at <= self.created_at + dt.timedelta(days=QUARANTINE_DAYS)
                and self.quarantined_at <= now < self.expires_at)


def marker(sig: fx.Signature, start: dt.datetime, runs: Iterable[str] = ()) -> str:
    payload = {"signature": sig.as_dict(), "quarantined_at": fx.iso(start),
               "expires_at": fx.iso(start + dt.timedelta(days=QUARANTINE_DAYS)),
               "excusal_runs": sorted(runs)}
    return f"<!-- {MARKER_SCHEMA} {json.dumps(payload, sort_keys=True)} -->"


def parse_issue(issue: dict, edited: bool | None = None) -> Quarantine | None:
    """The quarantine an issue records, or None when it carries no single valid marker."""
    if not isinstance(issue, dict) or "pull_request" in issue:
        return None
    found = MARKER_RE.findall(issue.get("body") or "")
    if len(found) != 1:
        return None
    try:
        data = json.loads(found[0])
    except ValueError:
        return None
    sig = fx.Signature.from_dict(data.get("signature") if isinstance(data, dict) else None)
    start, end = fx.parse_time(data.get("quarantined_at")), fx.parse_time(data.get("expires_at"))
    created = fx.parse_time(issue.get("created_at"))
    if sig is None or start is None or end is None or created is None or end <= start:
        return None
    if end - start > dt.timedelta(days=QUARANTINE_DAYS):
        return None
    number = issue.get("number")
    if not isinstance(number, int):
        return None
    return Quarantine(number=number, signature=sig, state=issue.get("state") or "",
                      labels=frozenset(l.get("name", "") for l in issue.get("labels") or []
                                       if isinstance(l, dict)),
                      author=((issue.get("user") or {}).get("login") or ""),
                      assignees=len(issue.get("assignees") or []), edited=edited,
                      created_at=created, quarantined_at=start, expires_at=end)


def active_quarantines(issues: Iterable[dict], edited: Callable[[int], bool | None], now: dt.datetime,
                       bot: str = BOT_LOGIN, evidence: Callable[[Quarantine], bool] = lambda q: False
                       ) -> list[Quarantine]:
    """The quarantines in force: active by the issue's own state, and backed by their evidence."""
    out = []
    for issue in issues:
        q = parse_issue(issue)
        if q is None:
            continue
        q = Quarantine(**{**q.__dict__, "edited": edited(q.number)})
        if q.active(now, bot) and evidence(q):
            out.append(q)
    return out


def quarantine_list(qs: Iterable[Quarantine]) -> dict[str, Any]:
    return {"schema": fx.QUARANTINE_SCHEMA, "quarantines": [
        {"issue": q.number, "signature": q.signature.as_dict(), "quarantined_at": fx.iso(q.quarantined_at),
         "expires_at": fx.iso(q.expires_at)} for q in sorted(qs, key=lambda q: q.number)]}


def group_key(rec: dict) -> frozenset[int] | None:
    prs = rec.get("group_prs")
    if not isinstance(prs, list) or not prs or not all(isinstance(p, int) for p in prs):
        return None
    return frozenset(prs)


def count_excusals(records: Iterable[dict], now: dt.datetime, since: dict[fx.Signature, dt.datetime],
                   window_days: int = WINDOW_DAYS) -> dict[fx.Signature, set[str]]:
    """signature -> runs whose verdict excused it by corroboration inside the window, one per
    distinct set of group pull requests, so requeueing one entry counts once."""
    floor = now - dt.timedelta(days=window_days)
    out: dict[fx.Signature, set[str]] = {}
    groups: dict[fx.Signature, set[frozenset[int]]] = {}
    for rec in sorted((r for r in records if isinstance(r, dict)), key=lambda r: str(r.get("decided_at"))):
        key = group_key(rec)
        if key is None:
            continue
        if not isinstance(rec, dict) or rec.get("schema") != fx.RECORD_SCHEMA or not rec.get("excused"):
            continue
        at = fx.parse_time(rec.get("decided_at"))
        if at is None or at < floor or at > now:
            continue
        for t in rec.get("tests") or []:
            if not isinstance(t, dict) or t.get("excused_by") != "corroboration":
                continue
            sig = fx.Signature.from_dict(t.get("signature"))
            if sig is None or (sig in since and at <= since[sig]) or key in groups.get(sig, set()):
                continue
            groups.setdefault(sig, set()).add(key)
            out.setdefault(sig, set()).add(str(rec.get("run_id")))
    return out


def excusals_hold(api: Any, q: Quarantine) -> bool:
    """Whether the marker's excusal runs are trusted merge-group verdicts that excused exactly this
    signature by corroboration, from at least THRESHOLD distinct groups, in the window before it began.

    Every workflow's GITHUB_TOKEN writes issues as the same bot, so an issue
    alone does not prove the sweep wrote it; the records it cites must.
    """
    issue = api.json(f"repos/{api.repo}/issues/{q.number}")
    data = MARKER_RE.findall((issue or {}).get("body") or "")
    try:
        runs = json.loads(data[0]).get("excusal_runs") if len(data) == 1 else None
    except ValueError:
        return False
    if not isinstance(runs, list) or len(set(map(str, runs))) < THRESHOLD:
        return False
    floor = q.quarantined_at - dt.timedelta(days=WINDOW_DAYS)
    records = []
    for run in sorted(set(map(str, runs))):
        rec = fx.read_verdict_record(api, run)
        at = fx.parse_time((rec or {}).get("decided_at"))
        if rec is None or at is None or not (floor <= at <= q.quarantined_at):
            return False
        if not fx.excused_by_corroboration(rec, q.signature):
            return False
        records.append(rec)
    return len(count_excusals(records, q.quarantined_at, {}).get(q.signature, set())) >= THRESHOLD


@dataclass(frozen=True)
class Action:
    kind: str                 # "quarantine" | "expire"
    signature: fx.Signature
    issue: int | None = None  # the issue to expire
    runs: tuple[str, ...] = ()


def plan_sweep(records: list[dict], issues: list[dict], now: dt.datetime, threshold: int = THRESHOLD,
               bot: str = BOT_LOGIN) -> list[Action]:
    qs = [q for q in (parse_issue(i) for i in issues) if q and q.author == bot]
    latest: dict[fx.Signature, Quarantine] = {}
    for q in qs:
        if q.signature not in latest or q.quarantined_at > latest[q.signature].quarantined_at:
            latest[q.signature] = q
    actions = [Action("expire", q.signature, q.number) for q in qs
               if q.state == "open" and QUARANTINE_LABEL in q.labels and now >= q.expires_at]
    since = {s: q.quarantined_at for s, q in latest.items()}
    for sig, runs in sorted(count_excusals(records, now, since).items(), key=lambda kv: kv[0].as_dict()["test"]):
        if len(runs) < threshold:
            continue
        cur = latest.get(sig)
        if cur is not None and cur.state == "open" and QUARANTINE_LABEL in cur.labels and now < cur.expires_at:
            continue
        actions.append(Action("quarantine", sig, None, tuple(sorted(runs))))
    return actions


# --------------------------------------------------------------------------
# GitHub reads and writes.
# --------------------------------------------------------------------------


def list_issues(api: fx.Api, state: str, bot: str = BOT_LOGIN) -> list[dict] | None:
    out: list[dict] = []
    for page in range(1, 6):
        batch = api.json(f"repos/{api.repo}/issues?labels={quote(FLAKE_LABEL)}&state={state}"
                         f"&creator={quote(bot)}&per_page=100&page={page}")
        if not isinstance(batch, list):
            return None
        out.extend(batch)
        if len(batch) < 100:
            return out
    return None  # more than 500: refuse rather than read part of the list


def body_edited(api: fx.Api, number: int) -> bool | None:
    """Whether the issue body was ever edited (GraphQL lastEditedAt); None when unreadable."""
    owner, name = api.repo.split("/", 1)
    query = ("query($o:String!,$n:String!,$i:Int!){repository(owner:$o,name:$n)"
             "{issue(number:$i){lastEditedAt}}}")
    try:
        proc = api.runner(["gh", "api", "graphql", "-f", f"query={query}", "-F", f"o={owner}",
                           "-F", f"n={name}", "-F", f"i={number}"],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
        data = json.loads(proc.stdout) if proc.returncode == 0 else None
        issue = data["data"]["repository"]["issue"]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        return None
    if not isinstance(issue, dict) or "lastEditedAt" not in issue:
        return None
    return issue["lastEditedAt"] is not None


def trust_refusal(repo: str, artifact: dict, run: Any) -> str | None:
    if not fx.trusted_run(run, repo, "merge_group"):
        return "not this repository's merge-group gpu-macos run"
    if run.get("id") != (artifact.get("workflow_run") or {}).get("id"):
        return "the run differs from the artifact's run"
    return None


def load_records(api: fx.Api, now: dt.datetime, window_days: int = WINDOW_DAYS) -> tuple[list[dict], list[str]]:
    floor = now - dt.timedelta(days=window_days)
    payload = api.json(f"repos/{api.repo}/actions/artifacts?name={ARTIFACT_NAME}&per_page=100")
    if not isinstance(payload, dict) or not isinstance(payload.get("artifacts"), list):
        raise RuntimeError("verdict artifacts could not be listed")
    records, refusals = [], []
    for art in payload["artifacts"]:
        created = fx.parse_time(art.get("created_at"))
        if art.get("expired") or created is None or created < floor:
            continue
        run_id = (art.get("workflow_run") or {}).get("id")
        why = trust_refusal(api.repo, art, api.json(f"repos/{api.repo}/actions/runs/{run_id}"))
        if why:
            refusals.append(f"artifact {art.get('id')}: {why}")
            continue
        blob = api.raw_bytes(f"repos/{api.repo}/actions/artifacts/{art['id']}/zip")
        try:
            with zipfile.ZipFile(io.BytesIO(blob or b"")) as z:
                rec = json.loads(z.read(RECORD_FILE)[:MAX_RECORD_BYTES])
        except (zipfile.BadZipFile, KeyError, ValueError):
            refusals.append(f"artifact {art.get('id')}: record unreadable")
            continue
        if str(rec.get("run_id")) != str(run_id) or rec.get("repository") != api.repo:
            refusals.append(f"artifact {art.get('id')}: record names another run")
            continue
        records.append(rec)
    return records, refusals


def issue_body(sig: fx.Signature, start: dt.datetime, runs: Iterable[str], repo: str) -> str:
    runs = sorted(runs)
    links = "\n".join(f"- https://github.com/{repo}/actions/runs/{r}" for r in runs)
    end = start + dt.timedelta(days=QUARANTINE_DAYS)
    return (f"The merge-group gate excused this failure of `{sig.test}` as a known flake on "
            f"{len(runs)} runs in {WINDOW_DAYS} days:\n\n"
            f"- assertion: `{sig.assertion}`\n- at: `{sig.file}:{sig.line}`\n- case: `{sig.case}`\n\n"
            f"Excusals:\n{links}\n\n"
            f"Assign an owner to start the quarantine. While it is active the test still runs in the "
            f"gate and only this exact failure is reported as advisory; any other failure blocks. "
            f"It ends on {fx.iso(end)}, or at once when this issue is closed or loses the "
            f"`{QUARANTINE_LABEL}` label. Editing this description ends it too.\n\n"
            f"Written by `scripts/flake_quarantine.py` (decisions/0017).\n\n"
            f"{marker(sig, start, runs)}\n")


def gh_write(method: str, path: str, payload: dict) -> bool:
    proc = subprocess.run(["gh", "api", "-X", method, path, "--input", "-"], input=json.dumps(payload),
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    if proc.returncode != 0:
        print(f"flake-quarantine: {method} {path} failed: {proc.stderr.strip()[:300]}", file=sys.stderr)
    return proc.returncode == 0


def apply(repo: str, actions: list[Action], now: dt.datetime, write: Callable[[str, str, dict], bool] = gh_write) -> int:
    failures = 0
    for act in actions:
        if act.kind == "expire":
            ok = write("POST", f"repos/{repo}/issues/{act.issue}/comments", {
                "body": f"Quarantine expired on {fx.iso(now)}: this failure of `{act.signature.test}` blocks "
                        f"the merge-group gate again. Close this issue once the flake is fixed."})
            ok = write("DELETE", f"repos/{repo}/issues/{act.issue}/labels/{QUARANTINE_LABEL}", {}) and ok
        else:
            ok = write("POST", f"repos/{repo}/issues", {
                "title": f"Flaky test: {act.signature.test} ({act.signature.file}:{act.signature.line})"[:250],
                "body": issue_body(act.signature, now, act.runs, repo),
                "labels": [FLAKE_LABEL, QUARANTINE_LABEL]})
        failures += 0 if ok else 1
    return failures


# --------------------------------------------------------------------------
# Commands.
# --------------------------------------------------------------------------


Api = fx.Api


def cmd_active(a: argparse.Namespace, *, api: Any = None, now: dt.datetime | None = None) -> int:
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(quarantine_list([])) + "\n", encoding="utf-8")
    now = now or dt.datetime.now(dt.timezone.utc)
    mode, _ = flake_policy.effective_mode(flake_policy.load(a.policy), now)
    if mode != flake_policy.ENFORCE:
        print("flake-quarantine: shadow mode; no quarantine applies")
        return 0
    api = api or Api(a.repo)
    issues = list_issues(api, "open")
    if issues is None:
        print("::notice title=flake-quarantine::quarantine issues unreadable; none applies")
        return 0
    qs = active_quarantines(issues, lambda n: body_edited(api, n), now, evidence=lambda q: excusals_hold(api, q))
    out.write_text(json.dumps(quarantine_list(qs)) + "\n", encoding="utf-8")
    print(f"flake-quarantine: {len(qs)} active quarantine(s): " + ", ".join(f"#{q.number}" for q in qs))
    return 0


def cmd_sweep(a: argparse.Namespace, *, api: Any = None, now: dt.datetime | None = None,
              write: Callable[[str, str, dict], bool] = gh_write) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    mode, reasons = flake_policy.effective_mode(flake_policy.load(a.policy), now)
    dry = a.dry_run or mode != flake_policy.ENFORCE
    api = api or Api(a.repo)
    issues = list_issues(api, "all")
    if issues is None:
        print("flake-quarantine: issues unreadable; nothing changed", file=sys.stderr)
        return 1
    records, refusals = load_records(api, now)
    for r in refusals:
        print(f"flake-quarantine: refused {r}")
    actions = plan_sweep(records, issues, now)
    print(f"flake-quarantine: {len(records)} verdict record(s) in {WINDOW_DAYS} days; {len(actions)} action(s)"
          + (f" (dry run, mode {mode}{': ' + '; '.join(reasons) if reasons else ''})" if dry else ""))
    for act in actions:
        print(f"  {act.kind}: {act.signature.test} {act.signature.file}:{act.signature.line} "
              f"issue={act.issue or 'new'} runs={len(act.runs)}")
    if dry or not actions:
        return 0
    return 1 if apply(a.repo, actions, now, write) else 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    act = sub.add_parser("active")
    act.add_argument("--repo", required=True)
    act.add_argument("--out", required=True)
    sw = sub.add_parser("sweep")
    sw.add_argument("--repo", required=True)
    sw.add_argument("--dry-run", action="store_true")
    for p in (act, sw):
        p.add_argument("--policy", default=str(flake_policy.DEFAULT_PATH))
    a = ap.parse_args(argv[1:])
    if a.cmd == "active":
        try:
            return cmd_active(a)
        except Exception as exc:  # noqa: BLE001 - a failed read applies no quarantine
            Path(a.out).write_text(json.dumps(quarantine_list([])) + "\n", encoding="utf-8")
            print(f"::notice title=flake-quarantine::no quarantine applied ({exc!r})")
            return 0
    return cmd_sweep(a)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
