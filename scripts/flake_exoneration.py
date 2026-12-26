#!/usr/bin/env python3
"""Merge-group flake exoneration: decide whether a failed full-suite ctest run is a known flake.

The merge-group `gpu-macos-arm64` job runs the full ctest suite. A failed test
ejects the queue entry, and GitHub rebuilds every group behind it, so a test
that fails on unrelated changes can hold the queue for hours. This tool judges
such a failure. It excuses the run only when every failing test qualifies and
the run is clean otherwise.

A failing test qualifies when it has one exact failure signature and either:

- corroboration: the same signature failed in the full-suite step of the
  pull_request runs of at least 2 OTHER pull requests in the 24 hours before
  the judgement, counted by pull request number. A corroborating run must be
  this repository's gpu-macos.yml, target main, belong to a pull request that
  is not in the group, not carry the head of any pull request in the group,
  make none of the group's changes (no shared non-trivial changed line, so a
  copy of a group entry never counts), and its own change must not touch the
  test. Merge-group runs never count:
  a group carries every entry ahead of it, so one broken entry fails each
  group it joins. The test must also have passed in the merge-group run that
  proved main's tip, so a test that is new or already broken never qualifies;
- quarantine: an active `ci:flake` owner issue names exactly this signature
  (scripts/flake_quarantine.py), and the group does not change the test's
  source directory or name the test.

A signature is the test name, the single `CHECK(...)` assertion that failed,
its repository-relative file and line, and the single failed case. ctest must
report the test as `Failed` (never a timeout, crash or not-run), and its output
must hold exactly one failed CHECK and one failed case. Any other failure in
that test, or in any other test, blocks.

Nothing is retried: as in Pulp, the excusal rests on corroboration and the
main-tip pass alone, never on running a failed test again.

The run is clean otherwise when the step's status file records a completed
suite whose ctest exits are all 0 or 8, every output file parses into exactly
one ctest run whose summary agrees with the results it printed, and the
change scope (`compare/<main>...<merge sha>`) was read in full. Anything
unreadable, ambiguous or malformed means not excused.

This implementation produces observation-only records. The policy cannot enable
enforcement until an isolated trusted suite-evidence producer exists. Shadow
runs after the failed gate and changes nothing. Only the separate main workflow
publishes observations; PR job artifacts never qualify as trusted verdicts.
GitHub's numbered suite log file scopes corroboration and confirmation, but
PR-controlled stdout remains untrusted even when published by main.

    flake_exoneration.py judge --repo O/R --event E --merge-sha SHA --main-sha SHA \\
        --workspace DIR --status-file F --output F [--output F] \\
        [--quarantines F] --policy F --record-out F
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import io
import json
import os
import posixpath
import re
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flake_policy  # noqa: E402

RECORD_SCHEMA = "vellum.flake-verdict.v1"
OBSERVATION_SCHEMA = "vellum.flake-observation.v1"
VERDICT_ARTIFACT = "vellum-flake-verdict"
VERDICT_FILE = "flake-verdict.json"
MAX_RECORD_BYTES = 1 << 20
QUARANTINE_SCHEMA = "vellum.flake-quarantines.v1"
WORKFLOW_PATH = ".github/workflows/gpu-macos.yml"
SHADOW_JUDGE_PATH = ".github/workflows/flake-shadow-judge.yml"
JOB_NAME = "gpu-macos-arm64"
FULL_SUITE_STEP = "Run native, capture, and sterile-consumer tests"
CHEAP_STEP = "Run the pr-fast tests"
# The workflow prints this line once, after the run-first ctest and before the
# rest of the suite. Only the ctest runs after it are the full suite.
FULL_SUITE_MARKER = "vellum-flake: the full suite begins"
QUEUE_BRANCH = "main"
MIN_OTHER_PRS = 2
WINDOW_HOURS = 24
CTEST_TESTS_FAILED = 8
# GitHub's compare endpoint lists at most 300 files; a diff at the cap may
# have changed a file it did not list.
COMPARE_FILE_CAP = 300
# Upper bounds on what one judgement reads, so a busy day cannot hold the job.
MAX_PAGES = 3
MAX_LOGS = 40
DEADLINE_SECONDS = 240


TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ")
RESULT = re.compile(
    r"^\s*\d+/\d+ Test\s+#\d+: (?P<name>\S+) (?:\.+ *|\s*)(?P<stars>\*\*\*)?(?P<status>\S.*?)\s+[\d.]+ sec\s*$")
START = re.compile(r"^\s*Start\s+\d+: \S+\s*$")
SUMMARY = re.compile(r"^\s*\d+% tests passed, (?P<failed>\d+) tests? failed out of (?P<total>\d+)\s*$")
FAILED_HEADER = re.compile(r"^\s*The following tests FAILED:\s*$")
ERRORS_LINE = re.compile(r"^\s*Errors while running CTest\s*$")
FAILED_ITEM = re.compile(r"^\s*\d+ - (?P<name>\S+) \((?P<status>[^)]*)\)")
CHECK_LINE = re.compile(r"^\s*(?P<path>\S+):(?P<line>\d+): CHECK\((?P<expr>.*)\) failed\s*$")
FAIL_CASE = re.compile(r"^FAIL (?P<case>\S+)\s*$")
CASE_SUMMARY = re.compile(r"^(?P<ran>\d+) cases, (?P<failed>\d+) failed, (?P<skipped>\d+) skipped\s*$")
EXCEPTION = re.compile(r"unexpected (?:non-standard )?exception")
WORKDIR = re.compile(r"^Working directory is '(?P<path>/[^']+)'\s*$")
MERGE_SUBJECT = re.compile(r"^Merge pull request #(\d+)\b")
PASSED = "Passed"
SKIPPED = "Skipped"
FAILED = "Failed"


# --------------------------------------------------------------------------
# Signatures and ctest output.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Signature:
    """One exact failure: test, assertion, repository-relative file and line, failed case."""

    test: str
    file: str
    line: int
    assertion: str
    case: str

    def as_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "Signature | None":
        if not isinstance(data, dict) or set(data) != {"test", "file", "line", "assertion", "case"}:
            return None
        test, path, line = data["test"], data["file"], data["line"]
        assertion, case = data["assertion"], data["case"]
        if not all(isinstance(v, str) and v and v == v.strip() for v in (test, path, assertion, case)):
            return None
        if not isinstance(line, int) or isinstance(line, bool) or line <= 0:
            return None
        if path.startswith("/") or ".." in path.split("/") or not assertion.startswith("CHECK("):
            return None
        return cls(test, path, line, assertion, case)


@dataclass
class TestResult:
    name: str
    status: str
    lines: list[str] = field(default_factory=list)


@dataclass
class CtestRun:
    results: list[TestResult] = field(default_factory=list)
    summary: tuple[int, int] | None = None  # failed, total
    failed_list: dict[str, str] = field(default_factory=dict)
    duplicate_failed_list: set[str] = field(default_factory=set)

    def failures(self) -> list[TestResult]:
        return [r for r in self.results if r.status not in (PASSED, SKIPPED)]


def strip_timestamps(text: str) -> str:
    """A GitHub job log with each line's timestamp prefix removed."""
    return "\n".join(TIMESTAMP.sub("", line, count=1) for line in text.splitlines())


def parse_ctest(text: str) -> list[CtestRun]:
    """Every ctest invocation in `text`, each closed by its summary line."""
    runs: list[CtestRun] = []
    current = CtestRun()
    block: TestResult | None = None
    in_failed_list = False
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if in_failed_list:
            item = FAILED_ITEM.match(line)
            if item:
                if item.group("name") in runs[-1].failed_list:
                    runs[-1].duplicate_failed_list.add(item.group("name"))
                runs[-1].failed_list[item.group("name")] = item.group("status").strip()
                continue
            if ERRORS_LINE.match(line):
                continue  # ctest's stderr line can land inside the stdout list
            in_failed_list = False
        result = RESULT.match(line)
        if result:
            block = TestResult(result.group("name"), result.group("status").strip())
            current.results.append(block)
            continue
        summary = SUMMARY.match(line)
        if summary:
            current.summary = (int(summary.group("failed")), int(summary.group("total")))
            runs.append(current)
            current, block = CtestRun(), None
            continue
        if FAILED_HEADER.match(line) and runs and not runs[-1].failed_list:
            in_failed_list = True
            continue
        if START.match(line):
            block = None
            continue
        if block is not None:
            block.lines.append(line)
    if current.results:
        runs.append(current)  # a run with no summary; consistency() refuses it
    return runs


def consistency(run: CtestRun) -> str | None:
    """Why a parsed ctest run cannot be trusted, or None when its summary agrees with its results."""
    if run.summary is None:
        return "ctest printed no summary"
    failed, total = run.summary
    if total != len(run.results):
        return f"ctest summary counts {total} tests but printed {len(run.results)} results"
    names = [r.name for r in run.results]
    if len(set(names)) != len(names):
        return "ctest printed a test more than once"
    failures = {r.name: r.status for r in run.failures()}
    if failed != len(failures):
        return f"ctest summary counts {failed} failures but printed {len(failures)}"
    if run.duplicate_failed_list:
        return "ctest printed a failed test more than once"
    if failures and set(run.failed_list) != set(failures):
        return "ctest's failed-test list disagrees with the results it printed"
    if any(run.failed_list.get(result.name) != result.status for result in run.failures()):
        return "ctest's failed-test statuses disagree with the results it printed"
    return None


def signature_of(result: TestResult, workspace: str) -> tuple[Signature | None, str]:
    """The exact failure signature of one failed test, or None and why there is none."""
    if result.status != FAILED:
        return None, f"ctest reports {result.status!r}, which is never a flake"
    if any(EXCEPTION.search(line) for line in result.lines):
        return None, "the test threw an exception"
    checks = [m for m in (CHECK_LINE.match(line) for line in result.lines) if m]
    cases = [m.group("case") for m in (FAIL_CASE.match(line) for line in result.lines) if m]
    summaries = [m for m in (CASE_SUMMARY.match(line) for line in result.lines) if m]
    if len(checks) != 1:
        return None, f"the output holds {len(checks)} failed CHECK lines, not exactly 1"
    if len(cases) != 1:
        return None, f"the output holds {len(cases)} failed cases, not exactly 1"
    if len(summaries) != 1 or int(summaries[0].group("failed")) != 1:
        return None, "the case summary does not report exactly 1 failed case"
    root = workspace.rstrip("/") + "/"
    path = checks[0].group("path")
    if not workspace or not path.startswith(root):
        return None, "the failed CHECK names a file outside the workspace"
    sig = Signature.from_dict({"test": result.name, "file": path[len(root):],
                               "line": int(checks[0].group("line")),
                               "assertion": f"CHECK({checks[0].group('expr')})", "case": cases[0]})
    if sig is None:
        return None, "the failed CHECK does not form a valid signature"
    return sig, ""


@dataclass
class JobLog:
    """What one job log shows: its workspace and the signatures its failed tests left."""

    workspace: str | None
    signatures: set[Signature]
    passed: set[str]
    not_passed: set[str]


def read_job_log(text: str) -> JobLog:
    text = strip_timestamps(text)
    dirs = {m.group("path") for m in (WORKDIR.match(line) for line in text.splitlines()) if m}
    workspace = next(iter(dirs)) if len(dirs) == 1 else None
    signatures: set[Signature] = set()
    passed: set[str] = set()
    not_passed: set[str] = set()
    for run in parse_ctest(text):
        for result in run.results:
            if result.status == PASSED:
                passed.add(result.name)
            elif result.status != SKIPPED:
                not_passed.add(result.name)
                if workspace:
                    sig, _ = signature_of(result, workspace)
                    if sig is not None:
                        signatures.add(sig)
    return JobLog(workspace, signatures, passed, not_passed)


# --------------------------------------------------------------------------
# Change scope: which pull requests a run carries and what they touch.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ChangedFile:
    filename: str
    previous_filename: str | None
    changed_lines: str | None  # the patch's +/- lines; None when GitHub gave no patch


@dataclass(frozen=True)
class Scope:
    prs: frozenset[int] = frozenset()
    heads: frozenset[str] = frozenset()
    files: tuple[ChangedFile, ...] = ()
    reason: str = ""

    @property
    def read(self) -> bool:
        return not self.reason


def changed_files(entries: Any) -> tuple[ChangedFile, ...] | None:
    if not isinstance(entries, list):
        return None
    out = []
    for f in entries:
        if not isinstance(f, dict) or not isinstance(f.get("filename"), str):
            return None
        patch = f.get("patch")
        lines = None if not isinstance(patch, str) else "\n".join(
            line for line in patch.splitlines() if line[:1] in "+-")
        if "changed_lines" in f:
            lines = f["changed_lines"] if isinstance(f["changed_lines"], str) else None
        prev = f.get("previous_filename")
        out.append(ChangedFile(f["filename"], prev if isinstance(prev, str) else None, lines))
    return tuple(out)


def scope_from_compare(payload: Any) -> Scope:
    """The pull requests, their heads and the changed files a compare payload reports."""
    if not isinstance(payload, dict):
        return Scope(reason="compare unreadable")
    commits = payload.get("commits")
    if not isinstance(commits, list):
        return Scope(reason="compare listed no commits")
    try:
        total = int(payload.get("total_commits"))
    except (TypeError, ValueError):
        return Scope(reason="compare gave no commit count")
    if total != len(commits):
        return Scope(reason="compare truncated its commit list")
    files = changed_files(payload.get("files"))
    if files is None:
        return Scope(reason="compare listed no files")
    if len(files) >= COMPARE_FILE_CAP:
        return Scope(reason=f"compare listed {len(files)} files (the cap)")
    prs: set[int] = set()
    heads: set[str] = set()
    for c in commits:
        message = ((c.get("commit") or {}).get("message") if isinstance(c.get("commit"), dict)
                   else c.get("message")) or ""
        m = MERGE_SUBJECT.match(message)
        if not m:
            continue
        parents = c.get("parents") or []
        second = parents[1] if len(parents) > 1 else None
        head = second.get("sha") if isinstance(second, dict) else second
        if not isinstance(head, str) or not head:
            return Scope(reason=f"group pull request #{m.group(1)} has no recorded head")
        prs.add(int(m.group(1)))
        heads.add(head)
    if not prs:
        return Scope(reason="compare names no merged pull request")
    return Scope(frozenset(prs), frozenset(heads), files)


def touches(sig: Signature, files: Iterable[ChangedFile] | None, *, same_directory: bool = False) -> str | None:
    """Why a change touches the signature's test, or None. Unread files touch everything."""
    if files is None:
        return "its changed files are unreadable"
    tokens = {sig.test, sig.test.rsplit(".", 1)[-1], posixpath.basename(sig.file), sig.file}
    directory = posixpath.dirname(sig.file)
    for f in files:
        names = [n for n in (f.filename, f.previous_filename) if n]
        if sig.file in names:
            return f"it changes the test source {sig.file}"
        if same_directory and any(posixpath.dirname(n) == directory for n in names):
            return f"it changes {names[0]} beside the test source"
        if f.changed_lines is None:
            return f"GitHub gave no patch for {names[0]}"
        if any(token in f.changed_lines for token in tokens):
            return f"{names[0]} names the test in a changed line"
    return None


# --------------------------------------------------------------------------
# Corroboration from other pull requests' full-suite head runs.
# --------------------------------------------------------------------------


@dataclass
class Candidate:
    """One other pull request's pull_request run whose full suite failed."""

    run_id: str
    pr: int
    head_sha: str
    finished_at: dt.datetime
    signatures: set[Signature]
    carries_group: bool | None   # True or None: dependent on the group
    files: tuple[ChangedFile, ...] | None


# A changed line this short ("+  ],") says nothing about where it came from.
MIN_SHARED_LINE = 12


def file_names(f: ChangedFile) -> set[str]:
    return {n for n in (f.filename, f.previous_filename) if n}


def meaningful_lines(f: ChangedFile) -> set[str]:
    return {line[1:].strip() for line in (f.changed_lines or "").splitlines()
            if len(line[1:].strip()) >= MIN_SHARED_LINE}


def shares_change(a: Iterable[ChangedFile], b: Iterable[ChangedFile]) -> str | None:
    """Why two changes look like copies of each other, or None.

    They share a change when a file both change has no patch on either side,
    or both patches add or remove the same non-trivial line. Two pull requests
    that each add their own entry to a shared manifest do not.
    """
    by_name: dict[str, list[ChangedFile]] = {}
    for f in b:
        for n in file_names(f):
            by_name.setdefault(n, []).append(f)
    for f in a:
        for other in {id(o): o for n in file_names(f) for o in by_name.get(n, [])}.values():
            if f.changed_lines is None or other.changed_lines is None:
                return f"both change {f.filename}, one without a patch"
            if meaningful_lines(f) & meaningful_lines(other):
                return f"both make the same change to {f.filename}"
    return None


def corroborating_prs(sig: Signature, candidates: Iterable[Candidate], group_prs: Iterable[int],
                      now: dt.datetime, hours: int = WINDOW_HOURS,
                      group_files: Iterable[ChangedFile] | None = ()) -> dict[int, str]:
    """pull request -> run id, for each other pull request whose head run corroborates `sig`.

    A corroborating pull request makes no change the group makes (see
    shares_change), so a cherry-picked, rebased or superseded copy of a group
    entry never counts.
    """
    floor = now - dt.timedelta(hours=hours)
    excluded = set(group_prs)
    if group_files is None:
        return {}
    group_files = tuple(group_files)
    out: dict[int, str] = {}
    for c in candidates:
        if c.pr in excluded or c.pr in out or not (floor <= c.finished_at <= now):
            continue
        if sig not in c.signatures or c.carries_group is not False:
            continue
        if c.files is None or touches(sig, c.files) is not None or shares_change(c.files, group_files):
            continue
        out[c.pr] = c.run_id
    return out


# --------------------------------------------------------------------------
# The verdict. Pure.
# --------------------------------------------------------------------------


def read_status(text: str | None) -> tuple[dict[str, int] | None, str]:
    """The ctest exits the test step recorded, or None and why they cannot be trusted."""
    if text is None:
        return None, "the test step recorded no status"
    statuses: dict[str, int] = {}
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or lines[-1] != "complete" or lines.count("complete") != 1:
        return None, "the test step did not end with exactly one complete marker"
    statuses: dict[str, int] = {}
    for line in lines[:-1]:
        parts = line.split()
        if len(parts) != 2 or parts[0] in statuses or not parts[1].isdigit():
            return None, f"malformed status line {line!r}"
        statuses[parts[0]] = int(parts[1])
    if set(statuses) not in ({"serial"}, {"gpu", "other"}):
        return None, "the test step recorded neither one serial nor both split ctest exits"
    return statuses, ""


@dataclass
class Evidence:
    event: str
    statuses: dict[str, int] | None
    status_reason: str
    outputs: dict[str, str | None]       # part -> ctest output text
    workspace: str
    scope: Scope
    main_passed: dict[str, bool | None]  # test -> passed on main's tip
    corroboration: dict[Signature, dict[int, str]]
    quarantined: set[Signature]


def failing_results(ev: Evidence) -> tuple[list[TestResult], list[str]]:
    """Every failed test across the outputs, and why the outputs cannot be trusted."""
    reasons: list[str] = []
    failed: list[TestResult] = []
    if ev.statuses is None:
        return [], [ev.status_reason]
    for part, code in sorted(ev.statuses.items()):
        if code not in (0, CTEST_TESTS_FAILED):
            reasons.append(f"ctest ({part}) exited {code}, not 0 or {CTEST_TESTS_FAILED}")
        text = ev.outputs.get(part)
        if text is None:
            reasons.append(f"ctest ({part}) output is missing")
            continue
        runs = parse_ctest(text)
        if len(runs) != 1:
            reasons.append(f"ctest ({part}) output holds {len(runs)} runs, not exactly 1")
            continue
        why = consistency(runs[0])
        if why:
            reasons.append(f"ctest ({part}): {why}")
            continue
        failures = runs[0].failures()
        if bool(failures) != (code == CTEST_TESTS_FAILED):
            reasons.append(f"ctest ({part}) exited {code} but printed {len(failures)} failures")
        failed.extend(failures)
    if not any(code == CTEST_TESTS_FAILED for code in ev.statuses.values()):
        reasons.append("no ctest run failed tests")
    return failed, reasons


def verdict(ev: Evidence, min_other_prs: int = MIN_OTHER_PRS) -> dict[str, Any]:
    run_reasons: list[str] = []
    if ev.event != "merge_group":
        run_reasons.append(f"only merge-group runs are judged, not {ev.event!r}")
    failed, reasons = failing_results(ev)
    run_reasons.extend(reasons)
    if not ev.scope.read:
        run_reasons.append(f"change scope unread: {ev.scope.reason}")
    tests: list[dict[str, Any]] = []
    for result in failed:
        sig, why = signature_of(result, ev.workspace)
        entry: dict[str, Any] = {"test": result.name, "signature": sig.as_dict() if sig else None,
                                 "excused_by": None, "other_prs": [], "reason": why}
        tests.append(entry)
        if sig is None:
            continue
        touched = touches(sig, ev.scope.files if ev.scope.read else None)
        if touched:
            entry["reason"] = f"the group touches the test: {touched}"
            continue
        if sig in ev.quarantined:
            near = touches(sig, ev.scope.files, same_directory=True)
            if near:
                entry["reason"] = f"quarantined, but the group touches the test: {near}"
                continue
            entry.update(excused_by="quarantine", reason="matches an active ci:flake quarantine")
            continue
        prs = ev.corroboration.get(sig, {})
        entry["other_prs"] = sorted(prs)
        passed = ev.main_passed.get(result.name)
        if passed is not True:
            entry["reason"] = ("main's tip proof was unreadable" if passed is None
                               else "the test did not pass in the run that proved main's tip")
        elif len(prs) < min_other_prs:
            entry["reason"] = f"failed on {len(prs)} other pull request head(s), needs {min_other_prs}"
        else:
            entry.update(excused_by="corroboration", reason="occurs on other pull requests")
    if not failed and not run_reasons:
        run_reasons.append("no failing test was found")
    excused = not run_reasons and bool(tests) and all(t["excused_by"] for t in tests)
    return {"excused": excused, "run_reasons": run_reasons, "tests": tests,
            "group_prs": sorted(ev.scope.prs), "group_heads": sorted(ev.scope.heads)}


# --------------------------------------------------------------------------
# GitHub reads. Each returns None when anything is unreadable.
# --------------------------------------------------------------------------


class Deadline(RuntimeError):
    pass


class Api:
    """Read-only `gh api` calls with a per-call timeout and an overall deadline."""

    def __init__(self, repo: str, deadline_seconds: float = DEADLINE_SECONDS,
                 runner: Callable[..., Any] = subprocess.run):
        self.repo = repo
        self.deadline = time.monotonic() + deadline_seconds
        self.runner = runner
        self.logs_read = 0

    def raw(self, path: str) -> str | None:
        if time.monotonic() > self.deadline:
            raise Deadline("the judgement ran out of time")
        try:
            proc = self.runner(["gh", "api", "-H", "Accept: application/vnd.github+json", path],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=90)
        except (OSError, subprocess.SubprocessError):
            return None
        return proc.stdout if proc.returncode == 0 else None

    def json(self, path: str) -> Any:
        raw = self.raw(path)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None

    def raw_bytes(self, path: str) -> bytes | None:
        if time.monotonic() > self.deadline:
            raise Deadline("the judgement ran out of time")
        try:
            proc = self.runner(["gh", "api", path], capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            return None
        return proc.stdout if proc.returncode == 0 else None

    def suite_log(self, job: dict, conclusion: str) -> str | None:
        """Read only the suite's file in GitHub's run-attempt log archive.

        Step numbers and conclusions come from the Jobs API, never log text.
        This scopes observations; test stdout still is not authenticated proof.
        """
        steps = [s for s in job.get("steps") or [] if s.get("name") == FULL_SUITE_STEP]
        if len(steps) != 1 or steps[0].get("conclusion") != conclusion:
            return None
        number = steps[0].get("number")
        run_id, attempt = job.get("run_id"), job.get("run_attempt")
        if any(not isinstance(v, int) or isinstance(v, bool) or v < 1
               for v in (number, run_id, attempt)):
            return None
        self.logs_read += 1
        if self.logs_read > MAX_LOGS:
            raise Deadline(f"read {MAX_LOGS} suite logs without a decision")
        blob = self.raw_bytes(f"repos/{self.repo}/actions/runs/{run_id}/attempts/{attempt}/logs")
        try:
            with zipfile.ZipFile(io.BytesIO(blob or b"")) as archive:
                name = f"{JOB_NAME}/{number}_{FULL_SUITE_STEP}.txt"
                entries = [entry for entry in archive.infolist() if entry.filename == name]
                if len(entries) != 1 or entries[0].file_size > 16 * MAX_RECORD_BYTES:
                    return None
                text = archive.read(entries[0]).decode("utf-8")
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            return None
        lines = strip_timestamps(text).splitlines()
        marks = [i for i, line in enumerate(lines) if line.strip() == FULL_SUITE_MARKER]
        if len(marks) != 1:
            # No marker: the step ended in (or before) the run-first ctest, so
            # it never reached the full suite and proves nothing about it.
            return None
        # Keep the workspace line(s) from before the marker, drop the run-first run.
        header = [line for line in lines[:marks[0]] if WORKDIR.match(line)]
        suite = "\n".join(header + lines[marks[0] + 1:]) + "\n"
        runs = parse_ctest(suite)
        if not runs or any(consistency(run) is not None for run in runs):
            return None
        failed = any(run.failures() for run in runs)
        if failed != (conclusion == "failure"):
            return None
        return suite

    def job_log(self, job_id: Any) -> str | None:
        if self.logs_read >= MAX_LOGS:
            raise Deadline(f"read {MAX_LOGS} job logs without a decision")
        self.logs_read += 1
        return self.raw(f"repos/{self.repo}/actions/jobs/{job_id}/logs")


def parse_time(value: Any) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else None


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def trusted_run(run: Any, repo: str, event: str) -> bool:
    return (isinstance(run, dict) and run.get("path") == WORKFLOW_PATH and run.get("event") == event
            and (run.get("repository") or {}).get("full_name") == repo
            and (run.get("head_repository") or {}).get("full_name") == repo)


def verdict_artifact(run_id: Any) -> str:
    return f"{VERDICT_ARTIFACT}-{run_id}"


def trusted_producer(api: Api, artifact: dict, run_id: Any) -> bool:
    """Only main's separate judge may publish verdict records.

    The judged job runs PR code, so its artifact credentials cannot authenticate
    a verdict, even when the artifact names the same run.
    """
    producer = (artifact.get("workflow_run") or {}).get("id")
    if not producer or str(producer) == str(run_id):
        return False
    run = api.json(f"repos/{api.repo}/actions/runs/{producer}")
    return (isinstance(run, dict) and str(run.get("id")) == str(producer)
            and run.get("status") == "completed" and run.get("conclusion") == "success"
            and run.get("path") == SHADOW_JUDGE_PATH
            and run.get("event") == "workflow_run" and run.get("head_branch") == QUEUE_BRANCH
            and (run.get("repository") or {}).get("full_name") == api.repo
            and (run.get("head_repository") or {}).get("full_name") == api.repo)


def read_verdict_record(api: Api, run_id: Any) -> dict | None:
    """The verdict record judged for a trusted merge-group run of gpu-macos.yml; None on any doubt."""
    run = api.json(f"repos/{api.repo}/actions/runs/{run_id}")
    if not trusted_run(run, api.repo, "merge_group") or str(run.get("id")) != str(run_id):
        return None
    name = verdict_artifact(run_id)
    payload = api.json(f"repos/{api.repo}/actions/artifacts?name={name}&per_page=10")
    arts = [x for x in (payload or {}).get("artifacts") or []
            if x.get("name") == name and not x.get("expired")]
    if len(arts) != 1 or not trusted_producer(api, arts[0], run_id):
        return None
    blob = api.raw_bytes(f"repos/{api.repo}/actions/artifacts/{arts[0].get('id')}/zip")
    try:
        with zipfile.ZipFile(io.BytesIO(blob or b"")) as z:
            rec = json.loads(z.read(VERDICT_FILE)[:MAX_RECORD_BYTES])
    except (zipfile.BadZipFile, KeyError, ValueError):
        return None
    if (not isinstance(rec, dict) or rec.get("schema") != RECORD_SCHEMA
            or rec.get("evidence_authority") != "authenticated-suite"
            or str(rec.get("run_id")) != str(run_id)
            or rec.get("repository") != api.repo):
        return None
    return rec


def excused_by_corroboration(rec: dict, sig: Signature) -> bool:
    """Whether a verdict record excused (or would have excused) `sig` by corroboration."""
    if not rec.get("excused"):
        return False
    return any(isinstance(t, dict) and t.get("excused_by") == "corroboration"
               and Signature.from_dict(t.get("signature")) == sig for t in rec.get("tests") or [])


def proof_job(api: Api, run_id: Any) -> dict | None:
    """The run's one gpu-macos-arm64 job, or None."""
    payload = api.json(f"repos/{api.repo}/actions/runs/{run_id}/jobs?per_page=100")
    jobs = [j for j in (payload or {}).get("jobs") or [] if j.get("name") == JOB_NAME]
    return jobs[0] if len(jobs) == 1 else None


def step_conclusion(job: dict, name: str) -> str | None:
    steps = [s for s in job.get("steps") or [] if s.get("name") == name]
    return steps[0].get("conclusion") if len(steps) == 1 else None


def single_main_pr(pulls: Any) -> int | None:
    """The one pull request into main a run or commit belongs to; None when absent or ambiguous."""
    if not isinstance(pulls, list) or len(pulls) != 1:
        return None
    pr = pulls[0]
    if not isinstance(pr, dict) or ((pr.get("base") or {}).get("ref")) != QUEUE_BRANCH:
        return None
    number = pr.get("number")
    return number if isinstance(number, int) and not isinstance(number, bool) else None


def read_scope(api: Api, base: str, head: str) -> Scope:
    return scope_from_compare(api.json(f"repos/{api.repo}/compare/{base}...{head}"))


def carries_any(api: Api, head: str, group_heads: Iterable[str]) -> bool | None:
    """Whether `head` already contains a group pull request's head; None when unreadable."""
    heads = sorted(group_heads)
    if not heads:
        return None
    for h in heads:
        payload = api.json(f"repos/{api.repo}/compare/{h}...{head}")
        status = (payload or {}).get("status")
        if status in ("ahead", "identical"):
            return True
        if status not in ("behind", "diverged"):
            return None
    return False


def pr_change_files(api: Api, pr: int, head: str, base: str) -> tuple[ChangedFile, ...] | None:
    """Every file the tested head changed against its recorded PR base.

    The current pull request file list is mutable after a run. Scope therefore
    comes only from a compare anchored at the base recorded by that run.
    """
    if not (SHA.match(head) and SHA.match(base)):
        return None
    payload = api.json(f"repos/{api.repo}/compare/{base}...{head}")
    status = (payload or {}).get("status")
    if status in ("ahead", "diverged"):
        return scope_from_compare_files(payload)
    if status == "identical":
        return ()
    # "behind": the recorded base already contains the tested head, so its own
    # change cannot be read from this compare. Anything else is unreadable.
    return None


def scope_from_compare_files(payload: Any) -> tuple[ChangedFile, ...] | None:
    if not isinstance(payload, dict):
        return None
    commits = payload.get("commits")
    try:
        total = int(payload.get("total_commits"))
    except (TypeError, ValueError):
        return None
    if not isinstance(commits, list) or total != len(commits):
        return None
    files = changed_files(payload.get("files"))
    if files is None or len(files) >= COMPARE_FILE_CAP:
        return None
    return files


def run_pull_request(api: Api, run: dict, head: str) -> tuple[int, str] | None:
    """The PR number and immutable base SHA recorded for a tested head run."""
    pulls = run.get("pull_requests")
    if (not isinstance(pulls, list) or len(pulls) != 1
            or not isinstance(pulls[0], dict)
            or not isinstance((pulls[0].get("base") or {}).get("sha"), str)):
        pulls = api.json(f"repos/{api.repo}/commits/{head}/pulls")
    if not isinstance(pulls, list) or len(pulls) != 1:
        return None
    pr = pulls[0]
    if not isinstance(pr, dict) or ((pr.get("base") or {}).get("ref")) != QUEUE_BRANCH:
        return None
    number = pr.get("number")
    base = (pr.get("base") or {}).get("sha")
    if (not isinstance(number, int) or isinstance(number, bool)
            or not isinstance(base, str) or not SHA.match(base)):
        return None
    return number, base


def collect_candidates(api: Api, wanted: set[Signature], scope: Scope, now: dt.datetime,
                       hours: int = WINDOW_HOURS, min_other_prs: int = MIN_OTHER_PRS) -> list[Candidate]:
    """Other pull requests' failed full-suite head runs inside the window, read until each wanted
    signature has enough corroboration."""
    floor = now - dt.timedelta(hours=hours)
    out: list[Candidate] = []
    found: dict[Signature, set[int]] = {s: set() for s in wanted}
    for page in range(1, MAX_PAGES + 1):
        payload = api.json(f"repos/{api.repo}/actions/workflows/gpu-macos.yml/runs?event=pull_request"
                           f"&status=failure&per_page=100&page={page}")
        runs = (payload or {}).get("workflow_runs")
        if not isinstance(runs, list) or not runs:
            break
        older = False
        for run in runs:
            if all(len(v) >= min_other_prs for v in found.values()):
                return out
            created = parse_time(run.get("created_at"))
            finished = parse_time(run.get("updated_at"))
            if created is None or created < floor:
                older = True
                continue
            if finished is None or finished > now or not trusted_run(run, api.repo, "pull_request"):
                continue
            head = str(run.get("head_sha") or "")
            pulled = run_pull_request(api, run, head)
            if pulled is None:
                continue
            pr, base = pulled
            if pr in scope.prs:
                continue
            job = proof_job(api, run.get("id"))
            if (job is None or step_conclusion(job, FULL_SUITE_STEP) != "failure"
                    or step_conclusion(job, CHEAP_STEP) not in ("skipped", None)
                    or step_conclusion(job, "Report deferred Mac proof") == "success"):
                continue
            log = api.suite_log(job, "failure")
            if log is None:
                continue
            sigs = read_job_log(log).signatures & wanted
            if not sigs:
                continue
            cand = Candidate(str(run.get("id")), pr, head, finished, sigs,
                             carries_any(api, head, scope.heads), pr_change_files(api, pr, head, base))
            out.append(cand)
            for s in sigs:
                if corroborating_prs(s, [cand], scope.prs, now, hours, scope.files):
                    found[s].add(pr)
        if older:
            break
    return out


def main_tip_passed(api: Api, main_sha: str, tests: Iterable[str]) -> dict[str, bool | None]:
    """Per test, whether the merge-group run that proved main's tip ran and passed it."""
    tests = sorted(set(tests))
    unread: dict[str, bool | None] = {t: None for t in tests}
    payload = api.json(f"repos/{api.repo}/actions/workflows/gpu-macos.yml/runs?head_sha={main_sha}"
                       f"&event=merge_group&status=success&per_page=20")
    runs = [r for r in (payload or {}).get("workflow_runs") or []
            if trusted_run(r, api.repo, "merge_group") and r.get("head_sha") == main_sha]
    for run in runs:
        job = proof_job(api, run.get("id"))
        if job is None or step_conclusion(job, FULL_SUITE_STEP) != "success":
            continue
        log = api.suite_log(job, "success")
        if log is None:
            continue
        seen = read_job_log(log)
        return {t: (t in seen.passed and t not in seen.not_passed) for t in tests}
    return unread


def load_quarantines(path: str | None, now: dt.datetime) -> tuple[set[Signature], str]:
    """Active quarantine signatures `flake_quarantine.py active` wrote; empty on any doubt."""
    if not path:
        return set(), "no quarantine list"
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set(), "quarantine list unreadable"
    if not isinstance(data, dict) or data.get("schema") != QUARANTINE_SCHEMA:
        return set(), "quarantine list has another schema"
    out: set[Signature] = set()
    for q in data.get("quarantines") or []:
        sig = Signature.from_dict((q or {}).get("signature"))
        start, end = parse_time((q or {}).get("quarantined_at")), parse_time((q or {}).get("expires_at"))
        if sig is None or start is None or end is None:
            return set(), "quarantine list holds a malformed entry"
        if not (start <= now < end) or end - start > dt.timedelta(days=flake_policy.QUARANTINE_DAYS):
            continue
        out.add(sig)
    return out, ""


# --------------------------------------------------------------------------
# The judge command.
# --------------------------------------------------------------------------


def read_text(path: str | None) -> str | None:
    if not path:
        return None
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def summary_markdown(result: dict[str, Any], mode: str) -> str:
    head = ("Excused as known flakes" if result["acted"] else
            "Would excuse (shadow mode; the job fails as before)" if result["excused"] else
            "Not excused")
    lines = [f"### Merge-group flake exoneration: {head}", "",
             "| test | verdict | other PRs | reason |", "|---|---|---|---|"]
    for t in result["tests"]:
        prs = " ".join(f"#{p}" for p in t["other_prs"]) or "none"
        lines.append(f"| `{t['test']}` | {t['excused_by'] or 'blocks'} | {prs} | "
                     f"{t['reason'].replace('|', '/')} |")
    lines += [f"\n- run: {r}" for r in result["run_reasons"]]
    lines.append(f"\nmode: {mode}")
    return "\n".join(lines) + "\n"


SHA = re.compile(r"^[0-9a-f]{40}$")


def judge(a: argparse.Namespace, *, api: Api | None = None, now: dt.datetime | None = None) -> dict[str, Any]:
    now = now or parse_time(getattr(a, "now", None)) or dt.datetime.now(dt.timezone.utc)
    mode, mode_reasons = flake_policy.effective_mode(flake_policy.load(a.policy), now)
    statuses, status_reason = read_status(read_text(a.status_file))
    outputs: dict[str, str | None] = {}
    for spec in a.output:
        part, _, path = spec.partition("=")
        outputs[part] = read_text(path)
    api = api or Api(a.repo)
    if not (SHA.match(a.main_sha or "") and SHA.match(a.merge_sha or "")):
        scope = Scope(reason="the main or merge commit is not a full SHA")
    elif a.event != "merge_group":
        scope = Scope(reason="not a merge group")
    else:
        scope = read_scope(api, a.main_sha, a.merge_sha)
    quarantined, _ = load_quarantines(a.quarantines, now)
    ev = Evidence(a.event, statuses, status_reason, outputs, a.workspace, scope, {}, {}, quarantined)
    first = verdict(ev)
    sigs = {Signature.from_dict(t["signature"]) for t in first["tests"]
            if t["signature"] and t["excused_by"] is None and not t["reason"].startswith("the group touches")}
    sigs.discard(None)
    if not first["run_reasons"] and sigs:
        ev.main_passed = main_tip_passed(api, a.main_sha, {s.test for s in sigs})
        if any(ev.main_passed.get(s.test) for s in sigs):
            candidates = collect_candidates(api, {s for s in sigs if ev.main_passed.get(s.test)}, scope, now)
            ev.corroboration = {s: corroborating_prs(s, candidates, scope.prs, now, group_files=scope.files)
                                for s in sigs}
    result = verdict(ev)
    # These inputs were produced by PR-controlled processes. Publishing from
    # main authenticates the observer, not the suite it observed.
    result.update(schema=OBSERVATION_SCHEMA, repository=a.repo, run_id=str(a.run_id),
                  run_attempt=str(a.run_attempt), merge_sha=a.merge_sha, main_sha=a.main_sha,
                  decided_at=iso(now), mode=mode, mode_reasons=mode_reasons,
                  acted=False, evidence_authority="observation-only")
    return result


def shadow_args(a: argparse.Namespace) -> argparse.Namespace:
    """The judge's arguments for a suite the gate uploaded (the `vellum-flake-input` artifact).

    The artifact keeps the gate's layout under its RUNNER_TEMP: flake/meta.json
    (main's tip and the workspace, written before the tests ran),
    flake/ctest/status and serial.out, and ctest-gpu.out and ctest-other.out.
    """
    root = Path(a.input)
    meta = json.loads((root / "flake/meta.json").read_text(encoding="utf-8"))
    workspace = meta.get("workspace")
    if not isinstance(workspace, str) or not workspace.startswith("/"):
        raise ValueError("the input names no absolute workspace")
    outputs = {"serial": root / "flake/ctest/serial.out", "gpu": root / "ctest-gpu.out",
               "other": root / "ctest-other.out"}
    return argparse.Namespace(
        repo=a.repo, event="merge_group", merge_sha=a.merge_sha, main_sha=str(meta.get("main_sha") or ""),
        workspace=workspace, status_file=str(root / "flake/ctest/status"),
        output=[f"{part}={path}" for part, path in outputs.items()], quarantines=None, policy=a.policy,
        record_out=a.record_out, run_id=a.run_id, run_attempt=a.run_attempt, now=a.now)


def shadow(a: argparse.Namespace, *, api: Api | None = None) -> dict[str, Any]:
    """Judge an uploaded suite after its run has finished. Shadow only: the record never acts."""
    result = judge(shadow_args(a), api=api)
    result.update(mode=flake_policy.SHADOW, acted=False)
    return result


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    j = sub.add_parser("judge", help="judge a failed full-suite ctest run")
    j.add_argument("--repo", required=True)
    j.add_argument("--event", required=True)
    j.add_argument("--merge-sha", required=True)
    j.add_argument("--main-sha", required=True)
    j.add_argument("--workspace", required=True)
    j.add_argument("--status-file", required=True)
    j.add_argument("--output", action="append", default=[], help="PART=FILE, one per ctest run")
    j.add_argument("--quarantines", default=None)
    j.add_argument("--policy", required=True)
    j.add_argument("--record-out", required=True)
    j.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
    j.add_argument("--run-attempt", default=os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    j.add_argument("--now", default=None,
                   help="judge as of this ISO time (the shadow judge passes the failed run's end)")
    sh = sub.add_parser("shadow", help="judge a suite a failed merge-group run uploaded, after the run")
    sh.add_argument("--repo", required=True)
    sh.add_argument("--input", required=True, help="the downloaded vellum-flake-input artifact")
    sh.add_argument("--merge-sha", required=True)
    sh.add_argument("--run-id", required=True)
    sh.add_argument("--run-attempt", default="1")
    sh.add_argument("--now", required=True, help="when the judged run finished (ISO)")
    sh.add_argument("--policy", default=str(flake_policy.DEFAULT_PATH))
    sh.add_argument("--record-out", required=True)
    return ap


def write_summary(text: str) -> None:
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(text)
    else:
        print(text)


def main(argv: list[str]) -> int:
    a = build_parser().parse_args(argv[1:])
    try:
        result = shadow(a) if a.cmd == "shadow" else judge(a)
    except Exception as exc:  # noqa: BLE001 - any error means not excused
        print(f"::notice title=flake-exoneration::no verdict ({exc!r}); the failure stands")
        return 0 if a.cmd == "shadow" else 1
    Path(a.record_out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.record_out).write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    level = "warning" if result["excused"] else "notice"
    print(f"::{level} title=flake-exoneration::{json.dumps(result, sort_keys=True)}")
    write_summary(summary_markdown(result, result["mode"]))
    if a.cmd == "shadow":
        return 0
    return 0 if result["acted"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
