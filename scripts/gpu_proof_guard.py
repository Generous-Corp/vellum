#!/usr/bin/env python3
"""Keep the cheap pull-request lane honest: one retry for infrastructure and queue alarms.

    gpu_proof_guard.py retry  --repository R --run-id N
    gpu_proof_guard.py alarms --repository R [--hours 24] [--issue]
    gpu_proof_guard.py main-proof --repository R [--max-gap-hours 30] [--issue]

A pull request proves the cheap lane and the merge group proves the full GPU
proof, so two things need watching. First, an infrastructure failure (a lost
runner, a 5xx from a download) must not eject a queue entry or redden a pull
request: `retry` re-runs the failed jobs of a Locked macOS GPU proof run once,
only when every failed job failed for an infrastructure reason, and never
again (it declines any run past its first attempt). Second, a defect that only
the GPU can catch now reaches the queue, so `alarms` reports when, over the
last day, more than one queue entry was ejected, any queue or main run failed
at a GPU-only step, or more than one in ten completed queue runs failed. With
`--issue` it opens or updates one tracking issue and closes it when the alarms
clear. Rolling back (VELLUM_PR_GPU_PROOF=full) is documented in
docs/ci/local-first-actions.md.

Third, the full proof of main's tip that runs on a schedule (the nightly, and
any periodic proof dispatched by this repository's own workflows) is the
backstop for everything the queue does not prove. `main-proof` reports when its
latest run failed, was cancelled or timed out, or when none started within the
expected window, and with `--issue` keeps one tracking issue (its own title)
open with the run links and the range from the last green sha to the first bad
one, closing it when a later run passes.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

WORKFLOW_FILE = "gpu-macos.yml"
WORKFLOW_PATH = ".github/workflows/gpu-macos.yml"
ISSUE_TITLE = "Cheap pull-request lane: alarm"

# Evidence that the job died for a reason no change to the code could cause.
INFRA_SIGNATURES = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"The runner has received a shutdown signal",
    r"lost communication with the server",
    r"returned error: 50[0-9]\b",
    r"\bHTTP(?: Error)? 50[0-9]\b",
    r"\bHTTPError 50[0-9]\b",
    r"\b50[0-4] (?:Server Error|Bad Gateway|Service Unavailable|Gateway Timeout)\b",
    r"cannot download [^\n]*<urlopen error",
    r"downloading '[^']+' failed[\s\S]{0,2000}returned error: (?:403|429|50[0-9])",
    r"Could not resolve host",
    r"TLS handshake timeout",
    r"Connection (?:reset by peer|timed out)",
))
# A real defect named in the same log keeps the failure a real one.
DEFECT_SIGNATURES = tuple(re.compile(pattern, re.MULTILINE) for pattern in (
    r"^(?:FAIL|ERROR): test\w* ",
    r"\*\*\*(?:Failed|Exception)",
    r"\b[1-9][0-9]* tests? failed out of",
    r"\.(?:c|cc|cpp|mm|h|hpp):\d+:\d+: (?:fatal )?error:",
    r"\bduplicate symbols?\b",
    r"Undefined symbols for architecture",
    r"AssertionError",
))
TAIL_LINES = 120

# Steps that only a GPU (or the sterile-consumer journey) can fail: the pull
# request's cheap lane never runs them, so a queue or main run failing at one
# is a defect the cheap lane could not see.
GPU_ONLY_STEPS = frozenset({
    "Run native, capture, and sterile-consumer tests",
    "Execute every declared parity proof",
    "Prove the installed SDK artifact is reproducible",
    "Smoke every public template through the installed SDK",
    "Prove installed HTML import through DesignIR and GPU capture",
    "Stress parallel text shaping in Release",
    "Stress parallel text shaping with AddressSanitizer",
    "Build the source-matched browser payload",
    "Run the complete installed journey without a framework checkout",
})
GPU_ONLY_JOBS = frozenset({"sterile-consumer"})
# The required proof jobs; the only jobs whose failure the retry judges.
PROOF_JOBS = frozenset({"gpu-macos-arm64", "sterile-consumer"})
# The step that stops the proof of a merge group the queue has destroyed. A
# queue run that failed there and nowhere else was not an entry the queue
# could land, so it is neither a decided run nor an ejection. It is counted on
# its own: more stops in a day than STOPPED_LIMIT suggests the step is
# stopping live groups, and alarms.
DESTROYED_GROUP_STEP = "Stop a proof whose merge group no longer exists"
STOPPED_LIMIT = 3

Api = Callable[[str], Any]
Post = Callable[[str, dict[str, Any] | None], Any]
Text = Callable[[str], str]


def failure_tail(log: str) -> str:
    """The lines leading up to the first error annotation of a job log."""
    lines = log.splitlines()
    for index, line in enumerate(lines):
        if "##[error]" in line:
            return "\n".join(lines[max(0, index - TAIL_LINES):index + 1])
    return "\n".join(lines[-TAIL_LINES:])


def is_infrastructure_failure(job: dict[str, Any], log: str) -> bool:
    """Whether a failed job died for an infrastructure reason.

    A job that failed with no step marked failed lost its runner. Otherwise
    the tail of the log must carry an infrastructure signature and no
    signature of a defect.
    """
    steps = job.get("steps") or []
    if not any(step.get("conclusion") == "failure" for step in steps):
        return True
    tail = failure_tail(log)
    if any(rule.search(tail) for rule in DEFECT_SIGNATURES):
        return False
    return any(rule.search(tail) for rule in INFRA_SIGNATURES)


def reported_no_mac(jobs: list[dict[str, Any]]) -> bool:
    return any(job.get("name") == "gpu-macos-arm64"
               and any(step.get("name") == "Report deferred Mac proof" and step.get("conclusion") == "success"
                       for step in job.get("steps") or [])
               for job in jobs)


def retry(*, repository: str, run_id: int, api: Api, text: Text, post: Post) -> str:
    """Re-run the failed jobs of one run, once, if all of them failed on infrastructure."""
    run = api(f"repos/{repository}/actions/runs/{run_id}")
    if run.get("path") != WORKFLOW_PATH:
        return "declined: not the GPU proof workflow"
    if (run.get("repository") or {}).get("full_name") != repository or \
            (run.get("head_repository") or {}).get("full_name") != repository:
        return "declined: not a first-party run"
    if run.get("event") not in ("pull_request", "merge_group"):
        return f"declined: a {run.get('event')} run is never retried"
    if run.get("conclusion") != "failure":
        return f"declined: the run concluded {run.get('conclusion')}"
    if run.get("run_attempt") != 1:
        return "declined: a retry was already used"
    jobs = api(f"repos/{repository}/actions/runs/{run_id}/jobs?per_page=100").get("jobs", [])
    deferred = run.get("event") == "pull_request" and reported_no_mac(jobs)
    # Only the proof jobs: a failed helper (decide is continue-on-error and
    # changes nothing a proof concludes) must not decline the one retry.
    failed = [job for job in jobs if job.get("conclusion") == "failure" and job.get("name") in PROOF_JOBS]
    if not failed:
        return "declined: no failed job"
    for job in failed:
        try:
            log = text(f"repos/{repository}/actions/jobs/{job['id']}/logs")
        except Exception as error:  # an unreadable log is never evidence of infrastructure
            return f"declined: the log of {job.get('name')} is unreadable ({error})"
        if not is_infrastructure_failure(job, log):
            if deferred:
                return "declined: the pull request deferred Mac proof to the queue"
            return f"declined: {job.get('name')} failed on the change, not on infrastructure"
    post(f"repos/{repository}/actions/runs/{run_id}/rerun-failed-jobs", None)
    return f"retried: {len(failed)} failed job(s) failed on infrastructure"


def gpu_only_failures(jobs: list[dict[str, Any]]) -> list[str]:
    """The failed jobs and steps of one run that only a GPU can fail."""
    found: list[str] = []
    for job in jobs:
        if job.get("conclusion") != "failure":
            continue
        if job.get("name") in GPU_ONLY_JOBS:
            found.append(str(job.get("name")))
        found += [f"{job.get('name')} / {step.get('name')}" for step in job.get("steps") or []
                  if step.get("conclusion") == "failure" and step.get("name") in GPU_ONLY_STEPS]
    return found


def stopped_destroyed_group(jobs: list[dict[str, Any]]) -> bool:
    """Whether a run failed only because its merge group no longer existed."""
    failed = [job for job in jobs if job.get("conclusion") == "failure"]
    return bool(failed) and all(
        job.get("name") == "gpu-macos-arm64"
        and [step.get("name") for step in job.get("steps") or [] if step.get("conclusion") == "failure"]
        == [DESTROYED_GROUP_STEP]
        for job in failed)


def deferred_pr_for_group(api: Api, repository: str, queue_run: dict[str, Any]) -> bool:
    queue_started = queue_run.get("run_started_at")
    if not isinstance(queue_started, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", queue_started):
        return False
    try:
        queue_time = datetime.strptime(queue_started, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    group_sha = queue_run.get("head_sha")
    if not isinstance(group_sha, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", group_sha):
        return False
    parents = api(f"repos/{repository}/git/commits/{group_sha}").get("parents", [])
    if len(parents) != 2:
        return False
    head = parents[1].get("sha")
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", head):
        return False
    runs = api(f"repos/{repository}/actions/workflows/{WORKFLOW_FILE}/runs"
               f"?event=pull_request&head_sha={head}&per_page=100").get("workflow_runs", [])
    if not isinstance(runs, list) or not all(isinstance(run, dict) for run in runs):
        return False
    candidates: list[tuple[datetime, int, int]] = []
    for run in runs:
        if (run.get("event") != "pull_request" or run.get("head_sha") != head
                or run.get("path") != WORKFLOW_PATH
                or (run.get("head_repository") or {}).get("full_name") != repository):
            continue
        started = run.get("run_started_at")
        if not isinstance(started, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", started):
            continue
        try:
            parsed = datetime.strptime(started, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        run_id, attempt = run.get("id"), run.get("run_attempt")
        if type(run_id) is not int or run_id < 1 or type(attempt) is not int or attempt < 1:
            continue
        if parsed <= queue_time:
            candidates.append((parsed, run_id, attempt))
        # GitHub's workflow-run listing exposes only the latest attempt. When
        # that attempt started after the queue, inspect the immutable attempt
        # records so an earlier deferred attempt is not lost under the same ID.
        if parsed > queue_time or attempt > 1:
            try:
                listed = api(f"repos/{repository}/actions/runs/{run_id}/attempts?per_page=100")
            except Exception:
                listed = []
            attempts = listed if isinstance(listed, list) else listed.get("workflow_runs", [])
            if isinstance(attempts, list):
                for record in attempts:
                    if not isinstance(record, dict) or record.get("id") != run_id:
                        continue
                    number = record.get("run_attempt")
                    started_value = record.get("run_started_at")
                    if type(number) is not int or number < 1 or not isinstance(started_value, str):
                        continue
                    try:
                        started_at = datetime.strptime(started_value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                    except ValueError:
                        continue
                    if started_at <= queue_time:
                        candidates.append((started_at, run_id, number))
    if not candidates:
        return False
    latest: dict[int, tuple[datetime, int, int]] = {}
    for candidate in candidates:
        _, run_id, _ = candidate
        if run_id not in latest or candidate > latest[run_id]:
            latest[run_id] = candidate
    _, run_id, attempt = max(latest.values())
    try:
        jobs = api(f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100").get("jobs", [])
    except Exception:
        return False
    return reported_no_mac(jobs)


def completed_runs(api: Api, repository: str, event: str, since: datetime) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for page in range(1, 11):
        batch = api(
            f"repos/{repository}/actions/workflows/{WORKFLOW_FILE}/runs"
            f"?event={event}&status=completed&created=%3E%3D{since:%Y-%m-%dT%H:%M:%SZ}"
            f"&per_page=100&page={page}").get("workflow_runs", [])
        found += [run for run in batch if run.get("path") == WORKFLOW_PATH]
        if len(batch) < 100:
            break
    return found


def evaluate(queue_runs: list[dict[str, Any]], main_runs: list[dict[str, Any]],
             jobs_of: Callable[[int], list[dict[str, Any]]],
             deferred: Callable[[dict[str, Any]], bool] = lambda _: False) -> dict[str, Any]:
    """The alarms over completed queue runs and completed pushes to main."""
    cache: dict[int, list[dict[str, Any]]] = {}

    def jobs(run_id: int) -> list[dict[str, Any]]:
        if run_id not in cache:
            cache[run_id] = jobs_of(run_id)
        return cache[run_id]

    stopped = [run for run in queue_runs
               if run.get("conclusion") == "failure" and stopped_destroyed_group(jobs(run["id"]))]
    decided = [run for run in queue_runs if run.get("conclusion") == "success"
               or (run.get("conclusion") == "failure" and run not in stopped)]
    ejected = [run for run in decided if run["conclusion"] == "failure"]
    escapes: list[str] = []
    main_breaks: set[str] = set()
    for run in main_runs:
        if run.get("conclusion") != "failure":
            continue
        for failure in gpu_only_failures(jobs(run["id"])):
            if failure not in main_breaks:
                escapes.append(f"run {run['id']}: {failure}")
                main_breaks.add(failure)
    # A queue entry that fails exactly what main already reported fails for
    # a cause the entry did not introduce, so it adds no second alert.
    for run in ejected:
        for failure in gpu_only_failures(jobs(run["id"])):
            if failure not in main_breaks:
                escapes.append(f"run {run['id']}: {failure}")
    alarms = [f"queue run {run['id']} failed after Mac proof was deferred"
              for run in ejected if deferred(run)]
    if len(ejected) > 1:
        alarms.append(f"{len(ejected)} queue entries were ejected in the window (limit 1)")
    if escapes:
        alarms.append("a GPU-only failure reached the queue or main: " + "; ".join(escapes))
    if len(decided) >= 5 and len(ejected) * 10 > len(decided):
        alarms.append(f"{len(ejected)} of {len(decided)} queue runs failed (limit 1 in 10)")
    if len(stopped) > STOPPED_LIMIT:
        alarms.append(f"{len(stopped)} queue proofs stopped as destroyed merge groups "
                      f"(limit {STOPPED_LIMIT}); the stop may be reading live groups as destroyed")
    return {"queue_runs": len(decided), "ejected": len(ejected), "stopped": len(stopped),
            "gpu_only_escapes": escapes, "alarms": alarms}


def alarms(*, repository: str, hours: int, api: Api, now: datetime | None = None) -> dict[str, Any]:
    since = (now or datetime.now(timezone.utc)) - timedelta(hours=hours)
    queue = completed_runs(api, repository, "merge_group", since)
    main = [run for run in completed_runs(api, repository, "push", since)
            if run.get("head_branch") == "main"]
    return evaluate(queue, main,
                    lambda run_id: api(f"repos/{repository}/actions/runs/{run_id}/jobs?per_page=100").get("jobs", []),
                    lambda run: deferred_pr_for_group(api, repository, run))


def sync_issue(repository: str, report: dict[str, Any], api: Api, post: Post) -> str:
    """Open or update the one tracking issue when alarms fire; close it when they clear."""
    issues = [issue for issue in api(f"repos/{repository}/issues?state=open&per_page=100")
              if not issue.get("pull_request") and issue.get("title") == ISSUE_TITLE]
    body = ("The cheap pull-request lane's alarms fired:\n\n"
            + "\n".join(f"- {line}" for line in report["alarms"])
            + "\n\nRollback: unset VELLUM_PR_MAC_SKIP if set and set VELLUM_PR_GPU_PROOF to `full` "
              "(docs/ci/local-first-actions.md).\n\n```json\n"
            + json.dumps(report, indent=2, sort_keys=True) + "\n```\n")
    if report["alarms"]:
        if issues:
            post(f"repos/{repository}/issues/{issues[0]['number']}/comments", {"body": body})
            return f"updated issue {issues[0]['number']}"
        post(f"repos/{repository}/issues", {"title": ISSUE_TITLE, "body": body})
        return "opened an issue"
    for issue in issues:
        post(f"repos/{repository}/issues/{issue['number']}",
             {"state": "closed", "state_reason": "completed"})
    return "no alarms" + (f"; closed issue {issues[0]['number']}" if issues else "")


MAIN_PROOF_ISSUE_TITLE = "Main GPU proof: failed or missing"
# A scheduled run of the workflow, or a dispatch this repository's own
# workflows made (a person's dispatch may carry measurement inputs, so it is
# not the backstop).
BOT_LOGIN = "github-actions[bot]"
BAD_CONCLUSIONS = frozenset({"failure", "cancelled", "timed_out", "startup_failure", "stale"})
RUN_MARKER = re.compile(r"<!-- main-proof-run: (\d+) -->")
STREAK_LINKS = 10


def is_main_proof(run: dict[str, Any], repository: str) -> bool:
    """Whether a run is a backstop proof of main's tip."""
    if run.get("path") != WORKFLOW_PATH or run.get("head_branch") != "main":
        return False
    if (run.get("head_repository") or {}).get("full_name", repository) != repository:
        return False
    if run.get("event") == "schedule":
        return True
    return run.get("event") == "workflow_dispatch" and \
        (run.get("triggering_actor") or {}).get("login") == BOT_LOGIN


def _parse_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def evaluate_main_proof(runs: list[dict[str, Any]], *, repository: str, now: datetime,
                        max_gap_hours: float) -> dict[str, Any]:
    """The state of main's backstop proof: the latest verdict, any failing streak, and the gap."""
    # A periodic dispatch cancels itself to give its Mac to a waiting queue
    # proof; that is a yield, neither a verdict nor a proof that started, so
    # it counts for nothing and the gap still runs.
    mine = sorted((run for run in runs if is_main_proof(run, repository)
                   and not (run.get("event") == "workflow_dispatch" and run.get("conclusion") == "cancelled")),
                  key=lambda run: (run.get("created_at") or "", run.get("id") or 0), reverse=True)
    completed = [run for run in mine if run.get("status") == "completed"
                 and run.get("conclusion") not in ("neutral", "skipped", None)]
    streak: list[dict[str, Any]] = []
    last_green: dict[str, Any] | None = None
    for run in completed:
        if run.get("conclusion") == "success":
            last_green = run
            break
        if run.get("conclusion") in BAD_CONCLUSIONS:
            streak.append(run)
    alarms: list[str] = []
    if streak:
        latest = streak[0]
        alarms.append(f"the latest full proof of main concluded {latest.get('conclusion')}: "
                      f"{latest.get('html_url')} at {latest.get('head_sha')}")
    newest = _parse_time(mine[0]["created_at"]) if mine else None
    if newest is None or now - newest > timedelta(hours=max_gap_hours):
        since = f"since {newest:%Y-%m-%d %H:%M} UTC" if newest else "in the runs read"
        alarms.append(f"no full proof of main started {since} (expected one every {max_gap_hours:g} hours)")
    first_bad = streak[-1] if streak else None
    compare = None
    if first_bad and last_green and last_green.get("head_sha") != first_bad.get("head_sha"):
        compare = (f"https://github.com/{repository}/compare/"
                   f"{last_green.get('head_sha')}...{first_bad.get('head_sha')}")
    return {
        "alarms": alarms,
        "latest_run": (streak[0] if streak else (completed[0] if completed else {})).get("id"),
        "failing_runs": [{"id": run.get("id"), "conclusion": run.get("conclusion"),
                          "event": run.get("event"), "sha": run.get("head_sha"),
                          "url": run.get("html_url")} for run in streak[:STREAK_LINKS]],
        "last_green": ({"id": last_green.get("id"), "sha": last_green.get("head_sha"),
                        "url": last_green.get("html_url")} if last_green else None),
        "first_bad_sha": first_bad.get("head_sha") if first_bad else None,
        "bad_range": compare,
        "newest_started": f"{newest:%Y-%m-%dT%H:%M:%SZ}" if newest else None,
    }


def main_proof(*, repository: str, max_gap_hours: float, api: Api,
               now: datetime | None = None) -> dict[str, Any]:
    runs: list[dict[str, Any]] = []
    for event in ("schedule", "workflow_dispatch"):
        runs += api(f"repos/{repository}/actions/workflows/{WORKFLOW_FILE}/runs"
                    f"?event={event}&branch=main&per_page=50").get("workflow_runs", [])
    return evaluate_main_proof(runs, repository=repository, now=now or datetime.now(timezone.utc),
                               max_gap_hours=max_gap_hours)


def main_proof_body(report: dict[str, Any]) -> str:
    lines = ["_Kept current by `.github/workflows/gpu-proof-guard.yml` (main-proof-watch)._", "",
             "The full GPU proof of `main` is the backstop for what the merge queue does not prove:", ""]
    lines += [f"- {alarm}" for alarm in report["alarms"]]
    if report["failing_runs"]:
        lines += ["", "Failing runs since the last green one (newest first):", ""]
        lines += [f"- {run['url']} `{run['conclusion']}` at `{run['sha']}`" for run in report["failing_runs"]]
    green = report.get("last_green")
    lines += ["", f"Last green: {green['url']} at `{green['sha']}`" if green else "Last green: none in the runs read"]
    if report.get("bad_range"):
        lines += [f"First bad commit range: {report['bad_range']}"]
    lines += ["", "Re-run the failed run once before bisecting: about 4-5% of full proofs fail on timing flakes.",
              "_This issue closes when a later full proof of main passes._", "",
              f"<!-- main-proof-run: {report.get('latest_run') or 0} -->"]
    return "\n".join(lines) + "\n"


def sync_main_proof_issue(repository: str, report: dict[str, Any], api: Api, post: Post,
                          patch: Post) -> str:
    """One issue for main's backstop proof: opened, kept current, commented on a new bad run, closed on green."""
    issues = sorted((issue for issue in api(f"repos/{repository}/issues?state=open&per_page=100")
                     if not issue.get("pull_request") and issue.get("title") == MAIN_PROOF_ISSUE_TITLE),
                    key=lambda issue: issue["number"])
    for duplicate in issues[1:]:
        patch(f"repos/{repository}/issues/{duplicate['number']}",
              {"state": "closed", "state_reason": "not_planned"})
    issue = issues[0] if issues else None
    if not report["alarms"]:
        if issue is None:
            return "main proof healthy"
        green = report.get("last_green") or {}
        post(f"repos/{repository}/issues/{issue['number']}/comments",
             {"body": f"The full proof of main passed again: {green.get('url')} at `{green.get('sha')}`. Closing."})
        patch(f"repos/{repository}/issues/{issue['number']}", {"state": "closed", "state_reason": "completed"})
        return f"main proof healthy; closed issue {issue['number']}"
    body = main_proof_body(report)
    if issue is None:
        post(f"repos/{repository}/issues", {"title": MAIN_PROOF_ISSUE_TITLE, "body": body})
        return "opened an issue"
    previous = RUN_MARKER.search(issue.get("body") or "")
    patch(f"repos/{repository}/issues/{issue['number']}", {"body": body})
    if previous is None or int(previous.group(1)) != (report.get("latest_run") or 0):
        post(f"repos/{repository}/issues/{issue['number']}/comments",
             {"body": "\n".join(f"- {alarm}" for alarm in report["alarms"])})
        return f"updated issue {issue['number']} and commented"
    return f"updated issue {issue['number']}"


def gh_api(path: str) -> Any:
    result = subprocess.run(["gh", "api", "--method", "GET", path], check=True, text=True,
                            capture_output=True)
    return json.loads(result.stdout)


def gh_text(path: str) -> str:
    return subprocess.run(["gh", "api", "--method", "GET", path], check=True, text=True,
                          capture_output=True).stdout


def gh_post(path: str, payload: dict[str, Any] | None, method: str | None = None) -> Any:
    command = ["gh", "api", "--method", method or ("PATCH" if payload and "state" in payload else "POST"), path]
    if payload:
        command += ["--input", "-"]
    result = subprocess.run(command, check=True, text=True, capture_output=True,
                            input=json.dumps(payload) if payload else None)
    return result.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("retry")
    one.add_argument("--repository", required=True)
    one.add_argument("--run-id", type=int, required=True)
    two = sub.add_parser("alarms")
    two.add_argument("--repository", required=True)
    two.add_argument("--hours", type=int, default=24)
    two.add_argument("--issue", action="store_true")
    three = sub.add_parser("main-proof")
    three.add_argument("--repository", required=True)
    three.add_argument("--max-gap-hours", type=float, default=30)
    three.add_argument("--issue", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "retry":
            print(retry(repository=args.repository, run_id=args.run_id, api=gh_api,
                        text=gh_text, post=gh_post))
            return 0
        if args.command == "main-proof":
            report = main_proof(repository=args.repository, max_gap_hours=args.max_gap_hours, api=gh_api)
            print(json.dumps(report, indent=2, sort_keys=True))
            if args.issue:
                print(sync_main_proof_issue(args.repository, report, gh_api, gh_post,
                                            lambda path, payload: gh_post(path, payload, "PATCH")))
            return 1 if report["alarms"] else 0
        report = alarms(repository=args.repository, hours=args.hours, api=gh_api)
        print(json.dumps(report, indent=2, sort_keys=True))
        if args.issue:
            print(sync_issue(args.repository, report, gh_api, gh_post))
        return 1 if report["alarms"] else 0
    except Exception as error:  # a monitor that cannot read must say so, never pass quietly
        print(f"gpu-proof-guard: {error}", file=sys.stderr)
        return 0 if args.command == "retry" else 2


if __name__ == "__main__":
    sys.exit(main())
