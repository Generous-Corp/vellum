#!/usr/bin/env python3
"""Prove main's tip with the full GPU proof every few hours, in shadow.

    gpu_proof_periodic.py tick   --repository R [--interval-hours 4] [--stale-hours 8]
                                 [--ctest-parallel split] [--mode shadow|off]
    gpu_proof_periodic.py report --repository R [--days 7]
    gpu_proof_periodic.py bisect --repository R --run-id N [--git-dir .]

The merge queue runs the full proof on every entry today. Before it can run
less, main needs a cheaper backstop than every entry: the full proof of main's
tip on a cadence, and a way to find the merge that broke it. This is that
backstop, run in shadow: it gates nothing, is no required check, and reverts
nothing.

`tick` (on every push to main, every GPU proof requested or completed, and a
fallback schedule) dispatches Locked macOS GPU proof on main through
workflow_dispatch, so the proof is the workflow's own job, unchanged. It
dispatches only when the last periodic proof is older than the interval, no
periodic proof is unfinished, main has moved since the last green full proof
of main, main's tip is no observatory reconcile (release-tag.yml tags those
from their newest check runs, so a periodic proof there could hold a release),
and no merge-queue proof is waiting for a Mac. While other proofs wait
for a Mac it also holds back, until the last periodic proof is older than the
stale limit. It yields: a periodic proof whose Mac job has not started is
cancelled while a merge-queue proof waits for a Mac. A green periodic run of
the same tree as a later main commit is not reused, so every proof is fresh.

`report` prints the periodic runs of the last days: conclusions, red rate and
durations, the numbers the shadow week is judged on.

`bisect` reads one failed backstop run, lists the first-parent merges between
the last green full proof of main and the failing sha, marks each one whose
exact commit already passed the full proof (a merge-queue run executes it on
the commit that becomes main), ranks the rest by the base's GPU classifier,
and prints the order in which to prove them. It runs no proof: a dispatch
takes a ref, not a sha.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

WORKFLOW_FILE = "gpu-macos.yml"
WORKFLOW_PATH = ".github/workflows/gpu-macos.yml"
BOT_LOGIN = "github-actions[bot]"
UNFINISHED = ("queued", "in_progress", "waiting", "pending", "requested")
WAITING_JOB = ("queued", "waiting", "pending")
PROOF_JOB = "gpu-macos-arm64"
PROOF_JOBS = frozenset({PROOF_JOB, "sterile-consumer"})
RELEASE_LEG = "sdk-"
REPRODUCIBLE_STEP = "Prove the installed SDK artifact is reproducible"
# The step only the full proof executes; a run that reused a proof, took the
# cheap lane or skipped as unaffected leaves it skipped.
FULL_PROOF_STEP = "Run native, capture, and sterile-consumer tests"
CTEST_PARALLEL = ("off", "split", "on")
MERGE_SUBJECT = re.compile(r"^Merge pull request #(\d+) ")
ISSUE_TITLE = "Main GPU proof: failed or missing"
BISECT_MARKER = "<!-- periodic-bisect-run: {} -->"
SELF_WORKFLOW = "gpu-proof-periodic.yml"
# The file whose change makes a main commit one release-tag.yml may tag.
RELEASE_CURSOR = "provenance/pulp-observatory/cursor.json"
# With no earlier tick to compare against, a failure this recent is reported.
FIRST_TICK_WINDOW = timedelta(hours=1)

Api = Callable[[str], Any]
Post = Callable[[str, dict[str, Any] | None], Any]


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def first_party(run: dict[str, Any], repository: str) -> bool:
    return (run.get("path") == WORKFLOW_PATH
            and (run.get("repository") or {}).get("full_name", repository) == repository
            and (run.get("head_repository") or {}).get("full_name", repository) == repository)


def is_periodic(run: dict[str, Any], repository: str) -> bool:
    """A proof of main this repository's own workflows dispatched."""
    return (first_party(run, repository) and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main"
            and (run.get("triggering_actor") or {}).get("login") == BOT_LOGIN)


def yielded(run: dict[str, Any]) -> bool:
    """A dispatch that was cancelled: a periodic proof gives its Mac back this way."""
    return run.get("event") == "workflow_dispatch" and run.get("conclusion") == "cancelled"


def is_backstop(run: dict[str, Any], repository: str) -> bool:
    """A periodic proof or the nightly: a full proof of main's tip."""
    return is_periodic(run, repository) or (
        first_party(run, repository) and run.get("event") == "schedule" and run.get("head_branch") == "main")


def newest_first(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(runs, key=lambda run: (run.get("created_at") or "", run.get("id") or 0), reverse=True)


# The next two are gpu_proof_guard.py's, copied because each job checks out one script.
def nightly_verdict(jobs: list[dict[str, Any]]) -> str | None:
    """What a failed nightly says about the proof when release-watchdog.yml's own issue reports the failure.

    The nightly also builds the release legs and builds the SDK twice. When
    only release legs failed, the proof passed: `success`. When the SDK was
    not reproducible, the tests after it never ran, so there is no verdict:
    `neutral`. Anything else, such as a job neither of these names, is a
    failed proof: None.
    """
    bad = [job for job in jobs if job.get("conclusion") not in ("success", "skipped", "neutral", None)]
    legs = [job for job in bad if str(job.get("name")).startswith(RELEASE_LEG)]
    proof = [job for job in bad if job.get("name") in PROOF_JOBS]
    passed = {job.get("name") for job in jobs if job.get("conclusion") == "success"}
    if len(legs) + len(proof) != len(bad):
        return None
    if legs and not proof and PROOF_JOBS <= passed:
        return "success"
    steps = [next((step.get("name") for step in job.get("steps") or []
                   if step.get("conclusion") not in ("success", "skipped", None)), None) for job in proof]
    return "neutral" if steps == [REPRODUCIBLE_STEP] else None


def settle_nightlies(runs: list[dict[str, Any]], api: Api, repository: str) -> None:
    """Give each failed nightly since the last green proof the verdict of its proof."""
    for run in sorted(runs, key=lambda run: (run.get("created_at") or "", run.get("id") or 0), reverse=True):
        if run.get("event") == "schedule" and run.get("conclusion") in ("failure", "timed_out"):
            try:
                jobs = api(f"repos/{repository}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
                run["conclusion"] = nightly_verdict(jobs) or run["conclusion"]
            except Exception:  # unreadable or malformed: it stays a failure
                continue
        if run.get("conclusion") == "success":
            return


def backstop_runs(api: Api, repository: str) -> list[dict[str, Any]]:
    runs: dict[int, dict[str, Any]] = {}
    for event in ("workflow_dispatch", "schedule"):
        for run in api(f"repos/{repository}/actions/workflows/{WORKFLOW_FILE}/runs"
                       f"?event={event}&branch=main&per_page=50").get("workflow_runs", []):
            if is_backstop(run, repository):
                runs[run["id"]] = run
    settle_nightlies(list(runs.values()), api, repository)
    return newest_first(list(runs.values()))


def unfinished_runs(api: Api, repository: str) -> list[dict[str, Any]]:
    found: dict[int, dict[str, Any]] = {}
    for status in UNFINISHED:
        for run in api(f"repos/{repository}/actions/workflows/{WORKFLOW_FILE}/runs"
                       f"?status={status}&per_page=100").get("workflow_runs", []):
            if first_party(run, repository) and run.get("status") == status:
                found[run["id"]] = run
    return [found[run_id] for run_id in sorted(found)]


def waiting_mac_jobs(jobs: list[dict[str, Any]]) -> int:
    """Jobs of one run waiting for a self-hosted (Mac) runner."""
    return sum(1 for job in jobs if job.get("status") in WAITING_JOB
               and "self-hosted" in (job.get("labels") or []))


def proof_not_started(jobs: list[dict[str, Any]]) -> bool:
    """Whether a run's proof job is still waiting for its Mac (or not yet created)."""
    proof = [job for job in jobs if job.get("name") == PROOF_JOB]
    return not proof or all(job.get("status") in WAITING_JOB for job in proof)


def decide(*, now: datetime, backstop: list[dict[str, Any]], unfinished: list[dict[str, Any]],
           jobs_of: Callable[[int], list[dict[str, Any]]], main_sha: str, repository: str,
           interval: timedelta, stale: timedelta, mode: str, release_commit: bool = False,
           previous_tick: datetime | None = None) -> dict[str, Any]:
    """What one tick does: which periodic runs yield, whether to dispatch, what to bisect."""
    backstop = newest_first([run for run in backstop if is_backstop(run, repository)])
    periodic = [run for run in backstop if is_periodic(run, repository)]
    green = next((run for run in backstop if run.get("status") == "completed"
                  and run.get("conclusion") == "success"), None)
    queue_waiting = sum(waiting_mac_jobs(jobs_of(run["id"])) for run in unfinished
                        if run.get("event") == "merge_group")

    def others_waiting() -> int:  # read only when it decides, to spare the API
        return sum(waiting_mac_jobs(jobs_of(run["id"])) for run in unfinished
                   if run.get("event") != "merge_group" and not is_periodic(run, repository))

    others = None
    active = [run for run in unfinished if is_periodic(run, repository)]
    cancel = [run["id"] for run in active
              if queue_waiting and proof_not_started(jobs_of(run["id"]))] if mode != "off" else []
    ran = [run for run in periodic if not yielded(run)]
    last = _time(ran[0].get("created_at")) if ran else None
    reason = None
    if mode == "off":
        reason = "the periodic proof is off (VELLUM_GPU_PERIODIC_PROOF=off)"
    elif [run for run in active if run["id"] not in cancel]:
        reason = "a periodic proof is still running"
    elif last is not None and now - last < interval:
        reason = f"not due: the last periodic proof started {last:%Y-%m-%d %H:%M} UTC"
    elif green is not None and green.get("head_sha") == main_sha:
        reason = f"main has not moved since its last green full proof ({main_sha[:12]})"
    elif release_commit:
        reason = f"main's tip {main_sha[:12]} is an observatory reconcile release-tag.yml may tag"
    elif queue_waiting:
        reason = f"{queue_waiting} merge-queue proof job(s) are waiting for a Mac"
    elif last is not None and now - last < stale and (others := others_waiting()):
        reason = f"{others} other proof job(s) are waiting for a Mac; holding back until the last periodic proof is {stale} old"
    # The newest verdict, reported by the first tick that runs after it:
    # ticks are serialized, so no state is kept and a dropped tick loses nothing.
    bisect = None
    since = previous_tick or now - FIRST_TICK_WINDOW
    for run in backstop:
        if run.get("status") != "completed" or run.get("conclusion") in ("cancelled", "skipped", "neutral"):
            continue
        finished = _time(run.get("updated_at"))
        if run.get("conclusion") != "success" and finished is not None and finished >= since:
            bisect = run["id"]
        break
    return {"dispatch": reason is None, "reason": reason or "due", "main_sha": main_sha,
            "last_green_sha": green.get("head_sha") if green else None,
            "cancel": cancel, "queue_waiting": queue_waiting, "others_waiting": others,
            "bisect_run": bisect}


def previous_tick(api: Api, repository: str, self_run_id: int | None) -> datetime | None:
    """When the newest earlier tick that ran to the end started."""
    try:
        runs = api(f"repos/{repository}/actions/workflows/{SELF_WORKFLOW}/runs?status=success&per_page=10")
    except Exception:  # unreadable: fall back to the first-tick window, never fail the tick
        return None
    for run in newest_first(runs.get("workflow_runs", [])):
        if run.get("id") != self_run_id and (self_run_id is None or (run.get("id") or 0) < self_run_id):
            return _time(run.get("run_started_at") or run.get("created_at"))
    return None


def tick(*, repository: str, api: Api, post: Post, now: datetime, interval_hours: float,
         stale_hours: float, ctest_parallel: str, mode: str, self_run_id: int | None = None) -> dict[str, Any]:
    cache: dict[int, list[dict[str, Any]]] = {}

    def jobs_of(run_id: int) -> list[dict[str, Any]]:
        if run_id not in cache:
            cache[run_id] = api(f"repos/{repository}/actions/runs/{run_id}/jobs?per_page=100").get("jobs", [])
        return cache[run_id]

    tip = api(f"repos/{repository}/commits/main")
    release_commit = any(entry.get("filename") == RELEASE_CURSOR for entry in tip.get("files") or [])
    decision = decide(now=now, backstop=backstop_runs(api, repository),
                      unfinished=unfinished_runs(api, repository), jobs_of=jobs_of, main_sha=tip["sha"],
                      repository=repository, interval=timedelta(hours=interval_hours),
                      stale=timedelta(hours=stale_hours), mode=mode, release_commit=release_commit,
                      previous_tick=previous_tick(api, repository, self_run_id))
    for run_id in decision["cancel"]:
        post(f"repos/{repository}/actions/runs/{run_id}/cancel", None)
    if decision["dispatch"]:
        post(f"repos/{repository}/actions/workflows/{WORKFLOW_FILE}/dispatches",
             {"ref": "main", "inputs": {"ctest_parallel": ctest_parallel}})
    return decision


def report(*, repository: str, api: Api, now: datetime, days: float) -> dict[str, Any]:
    """The periodic runs of the last days, for judging the shadow period."""
    since = now - timedelta(days=days)
    runs = [run for run in backstop_runs(api, repository)
            if is_periodic(run, repository) and (_time(run.get("created_at")) or now) >= since]
    rows, counts = [], {}
    for run in runs:
        conclusion = run.get("conclusion") or run.get("status")
        counts[conclusion] = counts.get(conclusion, 0) + 1
        started, finished = _time(run.get("run_started_at")), _time(run.get("updated_at"))
        minutes = round((finished - started).total_seconds() / 60) if started and finished else None
        rows.append({"id": run.get("id"), "sha": run.get("head_sha"), "conclusion": conclusion,
                     "attempt": run.get("run_attempt"), "minutes": minutes, "url": run.get("html_url")})
    decided = counts.get("success", 0) + counts.get("failure", 0) + counts.get("timed_out", 0)
    red = counts.get("failure", 0) + counts.get("timed_out", 0)
    return {"days": days, "runs": len(runs), "by_conclusion": counts,
            "red_rate": round(red / decided, 3) if decided else None, "rows": rows}


def report_markdown(data: dict[str, Any]) -> str:
    lines = [f"### Periodic full proof, last {data['days']:g} days",
             f"{data['runs']} run(s); by conclusion: {json.dumps(data['by_conclusion'], sort_keys=True)}; "
             f"red rate: {data['red_rate']}", "", "| run | sha | conclusion | attempt | minutes |",
             "| --- | --- | --- | --- | --- |"]
    lines += [f"| {row['url']} | `{(row['sha'] or '')[:12]}` | {row['conclusion']} | {row['attempt']} | {row['minutes']} |"
              for row in data["rows"]]
    return "\n".join(lines) + "\n"


# --- bisect ---------------------------------------------------------------

Git = Callable[..., str]


def full_proof_passed(api: Api, repository: str, sha: str) -> int | None:
    """A run of the workflow that executed the full proof on exactly this commit and passed it."""
    runs = api(f"repos/{repository}/actions/workflows/{WORKFLOW_FILE}/runs?head_sha={sha}&per_page=20")
    for run in newest_first(runs.get("workflow_runs", [])):
        if not first_party(run, repository) or run.get("head_sha") != sha or run.get("conclusion") != "success":
            continue
        jobs = api(f"repos/{repository}/actions/runs/{run['id']}/jobs?per_page=100").get("jobs", [])
        if any(job.get("name") == PROOF_JOB and any(
                step.get("name") == FULL_PROOF_STEP and step.get("conclusion") == "success"
                for step in job.get("steps") or []) for job in jobs):
            return run["id"]
    return None


def classify(git: Git, commit: str) -> str:
    """The base's own verdict on one merge: `early` (GPU paths), `cheap`, or `unknown`."""
    with tempfile.TemporaryDirectory() as scratch:
        classifier = Path(scratch) / "classify_gpu_proof.py"
        paths = Path(scratch) / "paths"
        try:
            classifier.write_text(git("show", f"{commit}^1:scripts/classify_gpu_proof.py"), encoding="utf-8")
            paths.write_text(git("diff", "--name-only", "-z", "--no-renames", f"{commit}^1", commit),
                             encoding="utf-8")
            result = subprocess.run([sys.executable, "-I", str(classifier), "--early-proof",
                                     "--files0-from", str(paths)], capture_output=True, text=True, check=False)
        except (subprocess.CalledProcessError, OSError):
            return "unknown"
    verdict = result.stdout.strip()
    if result.returncode == 0 and verdict in ("early", "cheap"):
        return verdict
    return "early" if result.returncode == 2 else "unknown"


def bisect_order(count: int) -> list[int]:
    """Indexes in the order a bisection proves them: the midpoint, then the midpoints of each half."""
    order: list[int] = []
    spans = [(0, count - 1)]
    while spans:
        low, high = spans.pop(0)
        if low > high:
            continue
        middle = (low + high) // 2
        order.append(middle)
        spans += [(low, middle - 1), (middle + 1, high)]
    return order


def bisect(*, repository: str, run_id: int, api: Api, git: Git) -> dict[str, Any]:
    bad_run = api(f"repos/{repository}/actions/runs/{run_id}")
    if not is_backstop(bad_run, repository):
        raise ValueError(f"run {run_id} is not a full proof of main")
    bad = bad_run["head_sha"]
    earlier = [run for run in backstop_runs(api, repository)
               if run.get("conclusion") == "success" and (run.get("created_at") or "") < (bad_run.get("created_at") or "")]
    good = earlier[0]["head_sha"] if earlier else None
    result: dict[str, Any] = {"run": run_id, "run_url": bad_run.get("html_url"), "bad": bad, "good": good,
                              "candidates": [], "proven": [], "order": []}
    if good is None:
        result["note"] = "no earlier green full proof of main in the runs read"
        return result
    if good == bad:
        result["note"] = "the same commit passed the full proof before: rerun once; likely a flake or the host"
        return result
    merges = [line for line in git("rev-list", "--first-parent", "--reverse", f"{good}..{bad}").split() if line]
    rows = []
    for sha in merges:
        subject = git("log", "-1", "--format=%s", sha).strip()
        match = MERGE_SUBJECT.match(subject)
        rows.append({"sha": sha, "pr": int(match.group(1)) if match else None, "subject": subject,
                     "proven_by": full_proof_passed(api, repository, sha)})
    latest_proven = max((index for index, row in enumerate(rows) if row["proven_by"]), default=-1)
    result["proven"] = [row for row in rows[:latest_proven + 1] if row["proven_by"]]
    candidates = rows[latest_proven + 1:]
    if not candidates:
        result["note"] = (f"the failing commit itself passed the full proof in run {rows[-1]['proven_by']}: "
                          "rerun once; likely a flake or the host")
        return result
    for row in candidates:
        row["classifier"] = classify(git, row["sha"])
    result["candidates"] = candidates
    result["order"] = [candidates[index]["sha"] for index in bisect_order(len(candidates))]
    result["suspects"] = [row["sha"] for row in candidates if row["classifier"] != "cheap"]
    return result


def bisect_markdown(data: dict[str, Any], repository: str) -> str:
    lines = [f"### Bisect report for {data['run_url']}", "",
             f"Range: last green `{(data['good'] or 'none')[:12]}` to failing `{data['bad'][:12]}`."]
    if data.get("note"):
        lines += ["", data["note"]]
    if data["proven"]:
        last = data["proven"][-1]
        lines += ["", f"Latest merge whose exact commit already passed the full proof: `{last['sha'][:12]}` "
                  f"(https://github.com/{repository}/actions/runs/{last['proven_by']})."]
    if data["candidates"]:
        lines += ["", "Unproven merges, oldest first (`early` = the base's classifier says GPU paths changed):", "",
                  "| merge | PR | classifier |", "| --- | --- | --- |"]
        lines += [f"| `{row['sha'][:12]}` | {('#' + str(row['pr'])) if row['pr'] else row['subject']} | {row['classifier']} |"
                  for row in data["candidates"]]
        lines += ["", "Prove in this order to bisect: " + ", ".join(f"`{sha[:12]}`" for sha in data["order"]),
                  "", "Report only: nothing was reverted and no proof was started."]
    return "\n".join(lines) + "\n" + BISECT_MARKER.format(data["run"]) + "\n"


def post_bisect(repository: str, data: dict[str, Any], api: Api, post: Post) -> str:
    """Comment the report on the main-proof issue once; without the issue, only the job summary has it."""
    issues = sorted((issue for issue in api(f"repos/{repository}/issues?state=open&per_page=100")
                     if not issue.get("pull_request") and issue.get("title") == ISSUE_TITLE),
                    key=lambda issue: issue["number"])
    if not issues:
        return "no open main-proof issue; the report is in the job summary"
    number = issues[0]["number"]
    marker = BISECT_MARKER.format(data["run"])
    comments = api(f"repos/{repository}/issues/{number}/comments?per_page=100")
    if any(marker in (comment.get("body") or "") for comment in comments):
        return f"issue {number} already has this report"
    post(f"repos/{repository}/issues/{number}/comments", {"body": bisect_markdown(data, repository)})
    return f"commented on issue {number}"


# --- GitHub ---------------------------------------------------------------

def gh_api(path: str) -> Any:
    result = subprocess.run(["gh", "api", "--method", "GET", path], check=True, text=True, capture_output=True)
    return json.loads(result.stdout)


def gh_post(path: str, payload: dict[str, Any] | None) -> Any:
    command = ["gh", "api", "--method", "POST", path]
    if payload:
        command += ["--input", "-"]
    return subprocess.run(command, check=True, text=True, capture_output=True,
                          input=json.dumps(payload) if payload else None).stdout


def git_in(directory: str) -> Git:
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", directory, *args], check=True, text=True, capture_output=True).stdout
    return git


def summarize(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("tick")
    one.add_argument("--repository", required=True)
    one.add_argument("--interval-hours", type=float, default=4)
    one.add_argument("--stale-hours", type=float, default=8)
    one.add_argument("--ctest-parallel", choices=CTEST_PARALLEL, default="split")
    one.add_argument("--mode", choices=("shadow", "off"), default="shadow")
    one.add_argument("--self-run-id", type=int)
    two = sub.add_parser("report")
    two.add_argument("--repository", required=True)
    two.add_argument("--days", type=float, default=7)
    three = sub.add_parser("bisect")
    three.add_argument("--repository", required=True)
    three.add_argument("--run-id", type=int, required=True)
    three.add_argument("--git-dir", default=".")
    three.add_argument("--comment", action="store_true")
    args = parser.parse_args(argv)
    now = datetime.now(timezone.utc)
    try:
        if args.command == "tick":
            decision = tick(repository=args.repository, api=gh_api, post=gh_post, now=now,
                            interval_hours=args.interval_hours, stale_hours=args.stale_hours,
                            ctest_parallel=args.ctest_parallel, mode=args.mode,
                            self_run_id=args.self_run_id)
            print(json.dumps(decision, indent=2, sort_keys=True))
            summarize(f"Periodic full proof: {'dispatched' if decision['dispatch'] else 'not dispatched'} "
                      f"({decision['reason']}); yielded: {decision['cancel'] or 'none'}")
            summarize(report_markdown(report(repository=args.repository, api=gh_api, now=now, days=7)))
            output = os.environ.get("GITHUB_OUTPUT")
            if output:
                with open(output, "a", encoding="utf-8") as handle:
                    handle.write(f"bisect_run={decision['bisect_run'] or ''}\n")
            return 0
        if args.command == "report":
            print(report_markdown(report(repository=args.repository, api=gh_api, now=now, days=args.days)))
            return 0
        data = bisect(repository=args.repository, run_id=args.run_id, api=gh_api, git=git_in(args.git_dir))
        print(json.dumps(data, indent=2, sort_keys=True))
        summarize(bisect_markdown(data, args.repository))
        if args.comment:
            print(post_bisect(args.repository, data, gh_api, gh_post))
        return 0
    except Exception as error:  # shadow only: say what failed, never fail anything else
        print(f"::warning::gpu-proof-periodic {args.command}: {error}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())
