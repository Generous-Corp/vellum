#!/usr/bin/env python3
"""Name, place and recognise a release dry run.

A dry run sends a signed throwaway tag through the whole release path (the
tag's provenance run, gpu-macos with its sterile consumer, and sdk-release's
finalizer) and stops before publication; the finalizer builds a real draft,
and sdk-release's cleanup job deletes the draft and the tag. Its tag lives in a
namespace no release can use:

    dry-run/v<MAJOR.MINOR.PATCH>/<run id>-<run attempt>

The version is main's project version, so every name, archive and attestation
is the one the next release of that version would carry. The release identity
`v<version>` is what readiness and attestation checks are judged against; the
`dry-run/` tag is what git and the GitHub API are asked about.

  plan      the commit to tag (the newest observatory-reconciled commit on
            main's first-parent history, which a tag's provenance run can pass)
            and the dry-run tag's name. A commit whose observatory ledger fails
            a health budget at its committer time, as the tag's provenance run
            judges it, is refused: the release key never signs a dry run of a
            commit no release could be cut from.
  identity  for a tag name: `mode=` release or dry-run, `version=`, `identity=`.
            Any other name is refused.
  gate      whether this run of release-tag.yml starts a dry run: always on
            the weekly schedule and by hand; on a push to main only when it is
            an observatory reconcile whose newly reconciled range changes a
            release-path file (RELEASE_PATHS), so the dry run tags a commit
            that contains the change; and never while a release tag's GPU
            proof or provenance run, or any SDK finalizer run, is waiting,
            queued or in progress. A push whose commit release-tag.yml would
            tag starts one, because require_green holds that tag for it, unless
            a dry run of equivalent source is already green.

  failures  a Markdown list of a run's failed jobs: the step, the first error
            lines and the job's URL. release-watchdog.yml puts it in its issue.

pretag_checks.py calls require_green before release-tag.yml may sign a release
tag: a dry run of equivalent source must have passed every job required_jobs names,
in the tag's own runs and in the SDK finalizer run it started.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import release_request as rr  # noqa: E402
import version_at_land as val  # noqa: E402

VERSION = r"(?P<version>(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))"
RELEASE_TAG = re.compile(rf"v{VERSION}")
DRY_RUN_TAG = re.compile(rf"dry-run/v{VERSION}/[1-9][0-9]*-[1-9][0-9]*")
# How far back on main's first-parent history a reconciled commit is looked for.
SEARCH_LIMIT = 200
# A push to main that changes one of these starts a dry run by itself.
RELEASE_PATHS = (
    ".github/workflows/gpu-macos.yml",
    ".github/workflows/provenance.yml",
    ".github/workflows/release-tag.yml",
    ".github/workflows/sdk-desktop-release.yml",
    ".github/workflows/sdk-release.yml",
    "scripts/check_release_policy.py",
    "scripts/collect_release_tag_rulesets.py",
    "scripts/desktop_sdk_producer.py",
    "scripts/install_linux_sdk_deps.sh",
    "scripts/pretag_checks.py",
    "scripts/release_dry_run.py",
    "scripts/release_request.py",
    "scripts/sdk_release_matrix.py",
    "scripts/render_release_notes.py",
    "scripts/select_exact_provenance_run.py",
    "scripts/select_release.py",
    "scripts/verify_exact_provenance_artifact.py",
    "scripts/verify_immutable_release_preflight.py",
    "scripts/verify_release_assets.py",
    "scripts/verify_release_tag.py",
    "scripts/verify_release_tag_ruleset.py",
    "scripts/version_at_land.py",
    # What the release legs build with: the renderer pins and the SDK packaging.
    "gpu-runtime/renderer-lock.json",
    "provenance/third-party-lock.json",
    "scripts/assemble_universal_sdk.py",
    "scripts/build-sdk-artifact.sh",
    "scripts/build_sdk_artifact.py",
    "scripts/build_sterile_acceptance_bundle.py",
    "scripts/compare_sdk_archives.py",
    "scripts/extract_workflow_step.py",
    "scripts/renderer_platform_evidence.py",
    "scripts/scan_sdk_builder_paths.py",
    "scripts/sdk_native_binaries.py",
    "scripts/sdk_target_profile.py",
    "scripts/verify_sdk_artifact.py",
    "scripts/verify_sdk_renderer_platform.sh",
    "tools/mirror/fetch_view_audio_archive.py",
)
# The jobs a dry-run tag's own runs must pass before the release tag is made: a
# pushed release tag is frozen, so one of these failing on it retires the
# version. required_jobs adds the Linux and Windows legs the commit enables.
GPU_PATH = ".github/workflows/gpu-macos.yml"
REQUIRED_JOBS = {
    GPU_PATH: (
        "gpu-macos-arm64", "sterile-consumer", "sdk-intel-release"),
    ".github/workflows/provenance.yml": ("forbidden-deps", "observatory-verify", "provenance-verify"),
}
# The jobs of the SDK finalizer run that the dry run's GPU run starts. They
# install each built SDK, join the universal one and build the draft release.
# clean-dry-run is not here: it only deletes the draft and the tag.
FINALIZER_PATH = ".github/workflows/sdk-release.yml"
VALIDATE_JOB = "validate-sdk-artifacts ("
FINALIZER_JOBS = (f"{VALIDATE_JOB}darwin-arm64)", f"{VALIDATE_JOB}darwin-x64)", "validate-universal-sdk",
                  "finalize-sdk-release")
# The finalizer job and step whose name carries the id of the GPU run that
# started it. A step reports no check run, so its name can hold an expression.
SOURCE_JOB = "release-platforms"
SOURCE_STEP = "Check out the release matrix controls for source run {}"
SIGN_JOB = "sign-dry-run-tag"
REPRODUCIBLE_STEP = "Prove the installed SDK artifact is reproducible"
# A line that says what went wrong, not the exit code that ended the step.
ERROR_LINE = re.compile(r"SDK archives differ|\b(?:fatal )?error:|CMake Error|\bfatal:|^FAIL\b|\brefused\b"
                        r"|^Traceback|^##\[error\](?!Process completed)")
# GitHub ends a hosted job at six hours; the content checks before the wait take minutes.
WAIT_SECONDS = 5 * 3600
POLL_SECONDS = 300
# Run states GitHub reports before a run completes; dry-run-gate reads each.
ACTIVE = ("queued", "in_progress", "waiting", "pending", "requested")
# Runs of these, on a release tag (or any finalizer run, whose branch is main),
# mean a real release may be in flight; a dry run then waits for next time.
RELEASE_PIPELINE = ("Locked macOS GPU proof", "Provenance and forbidden dependencies")
FINALIZER = "Finalize immutable SDK release"
ZERO = "0" * 40
# The files the observatory health report is built from.
OBSERVATORY_INPUTS = (
    "product/budgets.yaml",
    "provenance/authority/trust-policy.v1.json",
    "provenance/pulp-observatory",
)
OBSERVATORY_REPORT = "provenance/pulp-observatory/reports/current.json"


class DryRunError(RuntimeError):
    pass


def identity(tag: str) -> tuple[str, str]:
    """(mode, version) for a release tag or a dry-run tag; any other name raises."""
    if (match := RELEASE_TAG.fullmatch(tag)):
        return "release", match["version"]
    if (match := DRY_RUN_TAG.fullmatch(tag)):
        return "dry-run", match["version"]
    raise DryRunError(f"{tag!r} is neither a release tag nor a release dry-run tag")


def tag_name(version: str, run_id: str, attempt: str) -> str:
    name = f"dry-run/v{version}/{run_id}-{attempt}"
    if not DRY_RUN_TAG.fullmatch(name):
        raise DryRunError(f"{name!r} is not a well-formed dry-run tag")
    return name


def reconciled_target(root: Path, head: str) -> str:
    """The newest commit on `head`'s first-parent history whose observatory tail is evidence only."""
    chain = rr.git(root, "rev-list", "--first-parent", f"--max-count={SEARCH_LIMIT}", head).split()
    for commit in chain:
        try:
            cursor = rr.observatory_cursor(root, commit)
            rr.require_evidence_tail(root, cursor, commit)
        except rr.ReleaseRequestError:
            continue
        return commit
    raise DryRunError(f"no observatory-reconciled commit in the last {SEARCH_LIMIT} first-parent commits of {head}")


def observatory_problems(root: Path, commit: str) -> list[str]:
    """The observatory health budgets `commit` fails at its committer time.

    The tag's provenance run judges a tag's ledger at the tagged commit's
    committer time with every budget enforced ledger-wide. This rebuilds that
    report with this checkout's observatory code from the commit's own events,
    cursor and budgets. Coverage needs the Pulp history, so its gaps come from
    the committed report the receiver wrote at the reconcile; the evidence-only
    tail after a reconcile changes no mapped path on either side.
    """
    sys.path.append(str(ROOT / "tools/provenance"))
    import observatory  # noqa: PLC0415

    try:
        committed = json.loads(rr.git(root, "show", f"{commit}:{OBSERVATORY_REPORT}"))
        at = datetime.fromtimestamp(int(rr.git(root, "show", "-s", "--format=%ct", commit)), timezone.utc)
        archive = subprocess.run(["git", "-C", str(root), "archive", "--format=tar", commit, "--",
                                  *OBSERVATORY_INPUTS], check=True, capture_output=True).stdout
        with tempfile.TemporaryDirectory(prefix="dry-run-observatory-") as temporary:
            tree = Path(temporary)
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                tar.extractall(tree, filter="data")
            lock, _, cursor, budgets = observatory.validate_lock_map_cursor(tree)
            gaps = committed.get("coverage_gaps") if isinstance(committed, dict) else None
            if not isinstance(gaps, list):
                return [f"{OBSERVATORY_REPORT} at {commit} has no coverage_gaps list"]
            report = observatory.build_report(root=tree, lock=lock, cursor=cursor,
                                              events=observatory.load_events(tree), budgets=budgets,
                                              now=at, coverage_gaps=gaps)
    except (subprocess.CalledProcessError, ValueError, OSError, tarfile.TarError,
            observatory.ObservatoryError) as error:
        detail = getattr(error, "stderr", None) or error
        return [f"the observatory ledger at {commit} cannot be judged: {str(detail).strip()[:300]}"]
    return [f"{violation} at {observatory.utc_text(at)} ({report['pending']} pending, "
            f"{report['overdue']} overdue)" for violation in report["budget_violations"]]


def busy(runs: object) -> list[str]:
    """Queued or running runs that may belong to a real release, from `gh api --paginate --slurp` pages."""
    rows = [row for page in runs if isinstance(page, dict) for row in page.get("workflow_runs", [])
            if isinstance(row, dict)] if isinstance(runs, list) else None
    if rows is None:
        raise DryRunError("the runs listing must be an array of pages")
    found = []
    for row in rows:
        # Anything not completed may still become part of a release.
        if row.get("status") == "completed":
            continue
        name, branch = row.get("name"), str(row.get("head_branch") or "")
        if (name in RELEASE_PIPELINE and RELEASE_TAG.fullmatch(branch)) or name == FINALIZER:
            found.append(f"{name} on {branch} (run {row.get('id')})")
    return found


def waiting_release(root: Path, commit: str) -> str | None:
    """The tag release-tag.yml's select step would give `commit`, or None."""
    version = val.project_version(rr.git(root, "show", f"{commit}:{rr.CMAKELISTS}"))
    tags = val.remote_release_tags(root, "origin")
    return rr.select(root, commit, f"v{version}" in tags, list(tags), tags).tag


def gate(root: Path, event: str, before: str, after: str, runs: object,
         release_tag: str | None = None, green: str | None = None) -> tuple[bool, str]:
    """Whether this release-tag.yml run starts a dry run, and why.

    `release_tag` is the tag this push's commit would get. require_green waits
    for this run's dry run before that tag is made, so one starts unless
    `green` names a dry run that lets the tag be made at once.
    """
    if release_tag and green:
        return False, f"{green} already passed on source equivalent to {after}, so {release_tag} needs no other"
    if release_tag:
        return True, f"{release_tag} is waiting for a green dry run of {after}"
    in_flight = busy(runs)
    if in_flight:
        return False, "a release run may be in flight: " + "; ".join(in_flight)
    if event in ("schedule", "workflow_dispatch"):
        return True, f"{event} runs a dry run"
    if event != "push":
        return False, f"{event} never runs a dry run"
    if not rr.SHA.fullmatch(after):
        raise DryRunError("the pushed commit must be a full SHA")
    previous = before if rr.SHA.fullmatch(before) and before != ZERO else f"{after}^1"
    # A force push can leave `before` out of the clone: no dry run, said plainly.
    if subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{previous}^{{commit}}"],
                      capture_output=True).returncode != 0:
        return False, f"the push's previous commit {previous[:12]} cannot be read; no dry run"
    try:
        old, new = rr.observatory_cursor(root, previous), rr.observatory_cursor(root, after)
    except rr.ReleaseRequestError as error:
        return False, f"the push is not an observatory reconcile with a readable cursor ({error})"
    except subprocess.CalledProcessError as error:
        return False, f"the cursor cannot be read ({(error.stderr or '').strip()[:200]}); no dry run"
    if old == new:
        return False, "the push reconciles no new Vellum commit"
    # The two trees are compared: a release file changed and then changed back
    # inside the range does not count, which is accepted.
    try:
        changed = rr.git(root, "diff", "--name-only", "--no-renames", old, new).split()
    except subprocess.CalledProcessError as error:
        return False, f"the reconciled range {old[:12]}..{new[:12]} cannot be read ({error.stderr.strip()[:200]})"
    touched = sorted(set(changed) & set(RELEASE_PATHS))
    if not touched:
        return False, f"the reconciled range {old[:12]}..{new[:12]} changes no release-path file"
    return True, f"the reconciled range {old[:12]}..{new[:12]} changes " + ", ".join(touched)


def equivalent(root: Path, older: str, newer: str) -> bool:
    """Whether two commits hold the same release source: the same tree but for observatory evidence.

    Evidence is exactly what the receiver's reconcile commit may change
    (release_request.require_evidence_tail). Every other file counts,
    including the policy files beside the evidence.
    """
    fields = rr.git(root, "diff-tree", "-r", "-z", "--no-renames", "--name-status", older, newer).split("\0")
    for status, path in zip(fields[0::2], fields[1::2]):
        event = path[len(rr.EVENTS_PREFIX):] if path.startswith(rr.EVENTS_PREFIX) else ""
        if not ((status == "M" and path in rr.EVIDENCE_MODIFIED)
                or (status == "A" and event.endswith(".yaml") and "/" not in event)):
            return False
    return True


def equivalent_commits(root: Path, commit: str) -> list[str]:
    """`commit` and the first-parent commits before it that hold the same release source."""
    found = []
    for candidate in rr.git(root, "rev-list", "--first-parent", f"--max-count={SEARCH_LIMIT}", commit).split():
        if not equivalent(root, candidate, commit):
            break
        found.append(candidate)
    return found


def gh_rows(path: str, key: str) -> list[dict]:
    """Every `key` row of a paginated GitHub API listing."""
    done = subprocess.run(["gh", "api", "--method", "GET", "--paginate", "--slurp",
                           f"repos/{rr.REPOSITORY}/actions/{path}"],
                          check=True, capture_output=True, text=True, timeout=120)
    return [row for page in json.loads(done.stdout) for row in page[key]]


def required_jobs(root: Path, commit: str) -> dict[str, tuple[str, ...]]:
    """The jobs a dry run of `commit` must pass, by workflow.

    REQUIRED_JOBS and FINALIZER_JOBS, and for each desktop leg it enables the
    job that builds it and the finalizer job that installs it.

    The legs come from the table in that commit, which the release itself
    reads, so enabling a leg makes it required without a second edit here.
    """
    import sdk_release_matrix as sdk  # noqa: PLC0415

    try:
        platforms = [platform for platform, _ in sdk.desktop_legs(commit, root)]
    except (subprocess.CalledProcessError, ValueError) as error:
        raise DryRunError(f"the desktop release legs of {commit} cannot be read: {error}") from error
    desktop = {sdk.DESKTOP_WORKFLOW: tuple(sdk.desktop_job(platform) for platform in platforms)} if platforms else {}
    return {**REQUIRED_JOBS, **desktop,
            FINALIZER_PATH: (*FINALIZER_JOBS, *(f"{VALIDATE_JOB}{platform})" for platform in platforms))}


def newest_dry_run(commits: list[str], version: str, required: dict[str, tuple[str, ...]],
                   read: Callable[[str, str], list[dict]]) -> tuple[str, list[dict]]:
    """The newest dry-run tag of `version` on any of `commits`, and its workflow runs."""
    found: dict[tuple[int, int], tuple[str, list[dict]]] = {}
    for commit in commits:
        for run in read(f"runs?head_sha={commit}&event=push&per_page=100", "workflow_runs"):
            tag = str(run["head_branch"])
            match = DRY_RUN_TAG.fullmatch(tag)
            if (match and match["version"] == version and run["head_sha"] == commit
                    and run["path"] in required):
                number, attempt = tag.rsplit("/", 1)[1].split("-")
                found.setdefault((int(number), int(attempt)), (tag, []))[1].append(run)
    return found[max(found)] if found else ("", [])


def finalizer_run(gpu: dict, read: Callable[[str, str], list[dict]]) -> tuple[dict, list[dict]] | None:
    """The newest SDK finalizer run that GPU run `gpu` started, and its jobs."""
    name = SOURCE_STEP.format(gpu["id"])
    rows = read(f"workflows/{Path(FINALIZER_PATH).name}/runs?event=workflow_run"
                f"&created=%3E%3D{gpu['created_at']}&per_page=100", "workflow_runs")
    for run in sorted(rows, key=lambda row: row["id"], reverse=True):
        if run["conclusion"] != "skipped":
            jobs = read(f"runs/{run['id']}/jobs?per_page=100", "jobs")
            if any(step["name"] == name for job in jobs if job["name"] == SOURCE_JOB
                   for step in job.get("steps") or []):
                return run, jobs
    return None


def unfinished(run: dict, rows: list[dict], required: tuple[str, ...]) -> tuple[list[str], list[str]]:
    """The `required` jobs of `run` that are still to finish, and those that did not succeed."""
    waiting, failed, jobs = [], [], {row["name"]: row for row in rows}
    for name in required:
        job = jobs.get(name, {"status": "missing", "conclusion": "missing"})
        if job["status"] == "completed" and job["conclusion"] == "success":
            continue
        if job["status"] == "completed" or run["status"] == "completed":
            step = next((f" at step {row['name']!r}" for row in job.get("steps") or []
                         if row.get("conclusion") not in ("success", "skipped", None)), "")
            failed.append(f"{name} concluded {job['conclusion']}{step}: {run['html_url']}")
        else:
            waiting.append(name)
    return waiting, failed


def judge(tag: str, runs: list[dict], required: dict[str, tuple[str, ...]],
          read: Callable[[str, str], list[dict]]) -> tuple[str, str]:
    """`passed`, `failed` or `pending` for one dry run, and the jobs that decided it."""
    waiting, failed = [], []
    for path, names in required.items():
        if path == FINALIZER_PATH:
            continue  # Judged with the GPU run that starts it.
        run = max((row for row in runs if row["path"] == path), key=lambda row: row["id"], default=None)
        if run is None:
            waiting.append(path)
            continue
        found = unfinished(run, read(f"runs/{run['id']}/jobs?per_page=100", "jobs"), names)
        if path == GPU_PATH and not any(found):
            # Its finalizer starts when the whole GPU run succeeds, and only then.
            finalizer = finalizer_run(run, read) if run["conclusion"] == "success" else None
            if finalizer:
                legs = {row["name"] for row in finalizer[1] if row["name"].startswith(VALIDATE_JOB)}
                found = unfinished(*finalizer, tuple(dict.fromkeys((*required[FINALIZER_PATH], *sorted(legs)))))
            elif run["status"] == "completed" and run["conclusion"] != "success":
                found = [], [f"the GPU run concluded {run['conclusion']}, so no SDK finalizer starts: "
                             f"{run['html_url']}"]
            else:
                found = [f"the SDK finalizer (no run of it names GPU run {run['id']})"], []
        waiting += found[0]
        failed += found[1]
    if failed:
        return "failed", f"{tag}: " + "; ".join(failed)
    return ("pending", f"{tag} has not finished " + ", ".join(waiting)) if waiting else ("passed", tag)


def already_green(root: Path, commit: str, version: str,
                  read: Callable[[str, str], list[dict]] = gh_rows) -> str | None:
    """The dry run that already lets `version` be tagged on `commit`, or None when there is none or it is unknown."""
    try:
        required = required_jobs(root, commit)
        tag, runs = newest_dry_run(equivalent_commits(root, commit), version, required, read)
        return tag if runs and judge(tag, runs, required, read)[0] == "passed" else None
    except (DryRunError, OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError) as error:
        print(f"the newest dry run could not be read ({type(error).__name__}), so another starts", file=sys.stderr)
        return None


def require_green(root: Path, commit: str, version: str, run_id: str,
                  read: Callable[[str, str], list[dict]] = gh_rows, clock: Callable[[], float] = time.monotonic,
                  sleep: Callable[[float], None] = time.sleep) -> str:
    """The green dry run that lets `version` be tagged on `commit`; raises DryRunError without one.

    The newest dry run of equivalent source decides. Until one is green, this
    waits for the one workflow run `run_id` starts beside this job
    (dry-run-gate, SIGN_JOB), so that run then signs the commit it rehearsed
    and no later reconcile is needed. An answer that cannot be read is asked
    for again until the deadline and never counts as green.
    """
    commits, required, deadline = equivalent_commits(root, commit), required_jobs(root, commit), clock() + WAIT_SECONDS
    while True:
        try:
            tag, runs = newest_dry_run(commits, version, required, read)
            state, reason = (judge(tag, runs, required, read) if runs
                             else ("missing", "no dry run of equivalent source exists"))
            if state == "passed":
                return tag
            sign = next((row for row in read(f"runs/{run_id}/jobs?per_page=100", "jobs") if row["name"] == SIGN_JOB),
                        {"status": "missing"})
            if sign["status"] == "completed" and sign["conclusion"] != "success" and state != "pending":
                raise DryRunError(f"{reason}; this run started no dry run ({SIGN_JOB}: {sign['conclusion']}): "
                                  f"https://github.com/{rr.REPOSITORY}/actions/runs/{run_id}")
            # A dry run older than this run's own signing job is one this run is replacing.
            if (state == "failed" and sign["status"] == "completed"
                    and max(row["created_at"] for row in runs) >= sign["started_at"]):
                raise DryRunError(reason)
        except (subprocess.SubprocessError, KeyError, TypeError, ValueError) as error:
            reason = f"the result is unknown: GitHub's answer could not be read ({type(error).__name__})"
        if clock() >= deadline:
            raise DryRunError(f"no green dry run in {WAIT_SECONDS // 3600} hours; last seen: {reason}")
        print(f"waiting for a green dry run of v{version}: {rr.one_line(reason)}", flush=True)
        sleep(POLL_SECONDS)


def error_lines(log: str) -> list[str]:
    """Up to three lines from the failed step's first error in a job log, else its last line."""
    lines = [line.partition(" ")[2] for line in log.splitlines()]
    end = next((number for number, line in enumerate(lines) if line.startswith("##[error]")), len(lines))
    start = max((number for number in range(end) if lines[number].startswith("##[endgroup]")), default=-1) + 1
    step = [line for line in lines[start:end + 1]
            if line.strip() and not line.startswith("##[error]Process completed")]
    first = next((number for number, line in enumerate(step) if ERROR_LINE.search(line)), max(len(step) - 1, 0))
    # A log is untrusted text: printable, short, and indented so Markdown reads it as code.
    return [rr.one_line(line)[:300] for line in step[first:first + 3]]


def failures(run_id: str, nightly: bool, read: Callable[[str, str], list[dict]],
             log: Callable[[int], str]) -> str:
    """The run's failed jobs as Markdown. `nightly` keeps the release legs and the reproducibility step."""
    found = []
    for job in read(f"runs/{run_id}/jobs?per_page=100", "jobs"):
        if job["conclusion"] in ("success", "skipped", None):
            continue
        step = next((row["name"] for row in job.get("steps") or []
                     if row.get("conclusion") not in ("success", "skipped", None)), "no step")
        if nightly and not job["name"].startswith("sdk-") and step != REPRODUCIBLE_STEP:
            continue
        try:
            lines = error_lines(log(job["id"]))
        except subprocess.SubprocessError as error:
            lines = [f"the job's log could not be read ({type(error).__name__})"]
        found.append(f"- **{job['name']}** concluded `{job['conclusion']}` at step \"{step}\": {job['html_url']}\n\n"
                     + "".join(f"      {line}\n" for line in lines))
    return "\n".join(found)


def job_log(job_id: int) -> str:
    """A job's log. Newer gh refuses its color codes without this flag, which older gh does not know."""
    command = ["gh", "api", f"repos/{rr.REPOSITORY}/actions/jobs/{job_id}/logs"]
    options = {"capture_output": True, "text": True, "errors": "replace", "timeout": 120}
    done = subprocess.run([*command, "--allow-escape-sequences"], check=False, **options)
    return done.stdout if done.returncode == 0 else subprocess.run(command, check=True, **options).stdout


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("plan")
    one.add_argument("--head", required=True)
    one.add_argument("--run-id", required=True)
    one.add_argument("--attempt", required=True)
    two = sub.add_parser("identity")
    two.add_argument("--tag", required=True)
    three = sub.add_parser("gate")
    three.add_argument("--event", required=True)
    three.add_argument("--before", default="")
    three.add_argument("--after", required=True)
    three.add_argument("--runs", type=Path, required=True, help="queued and in-progress runs, gh api --slurp pages")
    four = sub.add_parser("failures")
    four.add_argument("--run-id", required=True)
    four.add_argument("--nightly", action="store_true", help="only the release legs and the reproducibility step")
    args = parser.parse_args(argv)
    try:
        if args.command == "gate":
            waiting = waiting_release(ROOT, args.after) if args.event == "push" else None
            run, reason = gate(ROOT, args.event, args.before, args.after,
                               json.loads(args.runs.read_text(encoding="utf-8")), waiting,
                               already_green(ROOT, args.after, waiting[1:]) if waiting else None)
            print(f"run={'true' if run else 'false'}")
            print(reason, file=sys.stderr)
            return 0
        if args.command == "failures":
            print(failures(args.run_id, args.nightly, gh_rows, job_log), end="")
            return 0
        if args.command == "identity":
            mode, version = identity(args.tag)
            print(f"mode={mode}\nversion={version}\nidentity=v{version}")
            return 0
        if not rr.SHA.fullmatch(args.head):
            raise DryRunError("the head must be a full SHA")
        target = reconciled_target(ROOT, args.head)
        problems = observatory_problems(ROOT, target)
        if problems:
            raise DryRunError(f"the observatory ledger at {target} is unhealthy, so its tag's provenance run "
                              "would fail: " + "; ".join(problems))
        version = val.project_version(rr.git(ROOT, "show", f"{target}:{rr.CMAKELISTS}"))
        name = tag_name(version, args.run_id, args.attempt)
        print(f"commit={target}\ntag={name}\nidentity=v{version}")
    except (DryRunError, rr.ReleaseRequestError, val.VersionError, OSError, ValueError) as error:
        print(f"release dry run refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
