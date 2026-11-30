#!/usr/bin/env python3
"""Run the sterile-consumer journey in the GPU proof VM, behind a quarantine.

sterile-consumer normally boots its own VM, so the journey sees no checkout,
no build tree, no build caches and none of the proof job's environment. This
tool gives a journey run at the end of the proof job the same view:

  seal     moves the checkout and every build output in RUNNER_TEMP into a
           quarantine directory outside every root the journey searches,
           leaves an empty workspace (what a fresh job has), makes the
           quarantine unreadable, and stops any process still running from
           the moved paths. Before moving anything it runs the isolation
           check against the live state and refuses to continue unless that
           check finds the checkout, the build outputs and the leaked
           environment: the negative control.
  exec     runs one command in the environment a fresh job starts with (the
           environment recorded before checkout, plus the variables the
           separate job sets, a fresh HOME and a fresh TMPDIR), after the
           isolation check passes on that environment.
  restore  puts everything back, so later steps and post-job actions find
           the tree where they left it.

The isolation check fails when an original path is reachable, the quarantine
can be listed, a Vellum checkout sits in a searched root, a process from the
build is alive, or the journey environment carries a proof-job variable,
a quarantined path, the original HOME or TMPDIR, or a PATH other than the one
the job started with.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from typing import Iterable

RECEIPT_SCHEMA = "vellum.sterile-proof-vm-receipt.v1"
CHECK_SCHEMA = "vellum.sterile-proof-vm-check.v1"
# The variables the separate sterile-consumer job's journey step sees beyond
# the runner's own: its job env and what its steps write to GITHUB_ENV.
JOURNEY_VARIABLES = frozenset({
    "VELLUM_RELEASE_ARCHIVE",
    "VELLUM_CHROME_PATH",
    "VELLUM_CHROME_PROVENANCE",
    "VELLUM_REQUIRE_CHROME_PROVENANCE",
    "VELLUM_STERILE_ROOT",
})
# Runner variables that name per-step files; the recorded values belong to
# the step that recorded them, so the current step's values replace them.
STEP_SCOPED = frozenset({
    "GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH", "GITHUB_STATE",
    "GITHUB_STEP_SUMMARY",
})
STEP_SCOPED_PREFIX = "GITHUB_ACTION"
# Entries of RUNNER_TEMP the runner owns: its file-command and workflow
# directories (leading underscore) and the step scripts it writes (a GUID).
RUNNER_OWNED = re.compile(
    r"\A(?:_.*|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.sh)\Z"
)
CHECKOUT_MARKERS = (
    Path(".git"),
    Path("provenance/pulp-extraction.json"),
    Path("scripts/build_sdk_artifact.py"),
)
# The negative control must find at least these against the unsealed tree.
NEGATIVE_CONTROL_RULES = frozenset({"build-output-reachable", "checkout-present", "env-leak"})


class SterileError(RuntimeError):
    pass


def read_env_file(path: Path) -> dict[str, str]:
    """Parse NUL-separated KEY=VALUE records (`env -0`)."""
    environment: dict[str, str] = {}
    for record in path.read_bytes().split(b"\0"):
        if not record:
            continue
        key, separator, value = record.decode("utf-8", "surrogateescape").partition("=")
        if not separator or not key:
            raise SterileError(f"malformed environment record in {path}")
        environment[key] = value
    return environment


def journey_environment(baseline: dict[str, str], current: dict[str, str],
                        sets: dict[str, str], home: Path, tmpdir: Path) -> dict[str, str]:
    """The environment of a fresh job's journey step on this runner."""
    unknown = sorted(set(sets) - JOURNEY_VARIABLES)
    if unknown:
        raise SterileError(f"not a variable the separate journey sets: {unknown}")
    environment = {
        key: value for key, value in baseline.items()
        if key not in STEP_SCOPED and not key.startswith(STEP_SCOPED_PREFIX)
    }
    for key, value in current.items():
        if key in STEP_SCOPED or key.startswith(STEP_SCOPED_PREFIX):
            environment[key] = value
    environment.update(sets)
    environment["HOME"] = str(home)
    environment["TMPDIR"] = str(tmpdir)
    return environment


def plan_moves(workspace: Path, runner_temp: Path, quarantine: Path,
               keep: Iterable[str]) -> list[dict[str, object]]:
    keep = set(keep)
    moves: list[dict[str, object]] = [{
        "source": str(workspace),
        "destination": str(quarantine / "workspace"),
        "kind": "workspace",
        "done": False,
    }]
    for entry in sorted(runner_temp.iterdir()):
        if entry.name in keep or RUNNER_OWNED.match(entry.name):
            continue
        moves.append({
            "source": str(entry),
            "destination": str(quarantine / "temp" / entry.name),
            "kind": "runner-temp",
            "done": False,
        })
    return moves


def within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def checkout_findings(roots: Iterable[Path]) -> list[dict[str, str]]:
    """The validator's checkout test, over each root and its child directories.

    An unreadable directory in a searched root is a finding too: the journey's
    own scan would die on it, and nothing in a fresh VM is unreadable there.
    """
    findings: list[dict[str, str]] = []
    for root in roots:
        if not root.exists():
            continue
        candidates = [root]
        try:
            candidates.extend(
                path for path in root.iterdir() if path.is_dir() and not path.is_symlink()
            )
        except PermissionError:
            findings.append({"rule": "unreadable-search-root", "detail": str(root)})
            continue
        for candidate in candidates:
            try:
                present = {str(marker) for marker in CHECKOUT_MARKERS if (candidate / marker).exists()}
            except PermissionError:
                findings.append({"rule": "unreadable-search-root", "detail": str(candidate)})
                continue
            if ".git" in present and len(present) > 1:
                findings.append({"rule": "checkout-present", "detail": str(candidate)})
    return findings


def process_table() -> list[tuple[int, int, int, str]]:
    output = subprocess.run(
        ["ps", "-axww", "-o", "pid=,ppid=,uid=,command="],
        text=True, capture_output=True, check=True,
    ).stdout
    rows = []
    for line in output.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and all(part.isdigit() for part in parts[:3]):
            rows.append((int(parts[0]), int(parts[1]), int(parts[2]), parts[3]))
    return rows


def ancestors(rows: list[tuple[int, int, int, str]], pid: int) -> set[int]:
    parent = {row[0]: row[1] for row in rows}
    seen = {pid}
    while pid in parent and parent[pid] not in seen and parent[pid] > 1:
        pid = parent[pid]
        seen.add(pid)
    return seen


def build_processes(paths: list[str], rows: list[tuple[int, int, int, str]] | None = None,
                    self_pid: int | None = None) -> list[tuple[int, str]]:
    """Processes of this user, outside this command's ancestry, run from a moved path."""
    rows = process_table() if rows is None else rows
    own = ancestors(rows, os.getpid() if self_pid is None else self_pid)
    uid = os.getuid()
    found = []
    for pid, _ppid, owner, command in rows:
        if owner != uid or pid in own:
            continue
        if any(path in command for path in paths):
            found.append((pid, command))
    return found


def isolation_findings(receipt: dict[str, object], environment: dict[str, str],
                       baseline: dict[str, str], *, sealed: bool,
                       rows: list[tuple[int, int, int, str]] | None = None,
                       self_pid: int | None = None) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    workspace = Path(str(receipt["workspace"]))
    runner_temp = Path(str(receipt["runner_temp"]))
    runner_workspace = Path(str(receipt["runner_workspace"]))
    quarantine = Path(str(receipt["quarantine"]))
    moves = receipt["moves"]
    assert isinstance(moves, list)
    moved = [str(move["source"]) for move in moves]
    temp_moved = [str(move["source"]) for move in moves if move["kind"] != "workspace"]

    for move in moves:
        source = Path(str(move["source"]))
        if move["kind"] == "workspace":
            if source.is_dir() and any(source.iterdir()):
                findings.append({"rule": "build-output-reachable", "detail": str(source)})
        elif source.exists() or source.is_symlink():
            findings.append({"rule": "build-output-reachable", "detail": str(source)})

    if sealed:
        try:
            os.listdir(quarantine)
        except PermissionError:
            pass
        else:
            findings.append({"rule": "quarantine-readable", "detail": str(quarantine)})

    findings.extend(checkout_findings([runner_workspace, workspace, runner_temp]))

    for key, value in sorted(environment.items()):
        if key.startswith("VELLUM_") and key not in JOURNEY_VARIABLES and key not in baseline:
            findings.append({"rule": "env-leak", "detail": f"{key} is a proof-job variable"})
        if key in ("HOME", "TMPDIR"):
            continue
        # The empty workspace itself is fine (a fresh job's GITHUB_WORKSPACE
        # names it); anything below it, or below a moved path, is not.
        for path in [str(workspace) + os.sep, *temp_moved, str(quarantine)]:
            if path in value:
                findings.append({"rule": "env-leak", "detail": f"{key} names {path}"})
                break
    for key in ("HOME", "TMPDIR"):
        original = baseline.get(key, "")
        value = environment.get(key, "")
        if not value or (original and value.rstrip("/") == original.rstrip("/")):
            findings.append({"rule": "env-leak", "detail": f"{key} is not a fresh directory"})
    if environment.get("PATH") != baseline.get("PATH"):
        findings.append({"rule": "env-leak", "detail": "PATH differs from the job's starting PATH"})

    for pid, command in build_processes(moved, rows, self_pid):
        findings.append({
            "rule": "build-process-alive",
            "detail": f"pid {pid} {Path(command.split()[0]).name if command.split() else ''}",
        })
    return findings


def write_json(path: Path, value: object) -> None:
    temporary = path.with_name(path.name + ".partial")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def terminate(processes: list[tuple[int, str]]) -> None:
    for pid, _command in processes:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        alive = []
        for pid, _command in processes:
            try:
                os.kill(pid, 0)
                alive.append(pid)
            except ProcessLookupError:
                pass
        if not alive:
            return
        time.sleep(0.2)
    for pid, _command in processes:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def seal(args: argparse.Namespace) -> int:
    workspace = args.workspace.resolve()
    runner_temp = args.runner_temp.resolve()
    runner_workspace = args.runner_workspace.resolve()
    quarantine = args.quarantine.resolve()
    receipt_path = args.receipt.resolve()
    for root in (workspace, runner_temp, runner_workspace):
        if within(quarantine, root) or within(root, quarantine):
            raise SterileError(f"quarantine {quarantine} overlaps searched root {root}")
    if quarantine.exists():
        raise SterileError(f"quarantine {quarantine} already exists")
    if not within(receipt_path, runner_temp) or receipt_path.parent.name not in args.keep:
        raise SterileError("the receipt must live in a kept directory of RUNNER_TEMP")
    if quarantine.parent.stat().st_dev != runner_temp.stat().st_dev or \
            workspace.stat().st_dev != runner_temp.stat().st_dev:
        raise SterileError("the quarantine must be on the same volume as the build")
    baseline = read_env_file(args.baseline)

    receipt: dict[str, object] = {
        "schema": RECEIPT_SCHEMA,
        "state": "planned",
        "workspace": str(workspace),
        "runner_temp": str(runner_temp),
        "runner_workspace": str(runner_workspace),
        "quarantine": str(quarantine),
        "kept": sorted(entry.name for entry in runner_temp.iterdir()
                       if entry.name in args.keep or RUNNER_OWNED.match(entry.name)),
        "moves": plan_moves(workspace, runner_temp, quarantine, args.keep),
    }
    # Negative control: the same check, against the tree and environment the
    # proof job has now, must find the checkout, the build outputs and the
    # leaked environment, or it proves nothing once they are gone.
    control = isolation_findings(receipt, dict(os.environ), baseline, sealed=False)
    found = {finding["rule"] for finding in control}
    missing = sorted(NEGATIVE_CONTROL_RULES - found)
    receipt["negative_control"] = sorted(found)
    if missing:
        write_json(receipt_path, receipt)
        raise SterileError(f"negative control did not fail closed; it found no {missing}")
    write_json(receipt_path, receipt)

    moved = [str(move["source"]) for move in receipt["moves"]]  # type: ignore[index]
    leftovers = build_processes(moved)
    terminate(leftovers)
    receipt["terminated"] = [pid for pid, _command in leftovers]

    (quarantine / "temp").mkdir(parents=True)
    for move in receipt["moves"]:  # type: ignore[union-attr]
        os.rename(move["source"], move["destination"])
        move["done"] = True
        write_json(receipt_path, receipt)
    # A fresh job has an empty workspace directory, and steps need a cwd.
    workspace.mkdir()
    quarantine.chmod(0)
    receipt["state"] = "sealed"
    write_json(receipt_path, receipt)
    print(f"sealed {len(receipt['moves'])} paths into {quarantine}")  # type: ignore[arg-type]
    return 0


def load_receipt(path: Path) -> dict[str, object]:
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if receipt.get("schema") != RECEIPT_SCHEMA:
        raise SterileError(f"{path} is not a sterile proof-VM receipt")
    return receipt


def parse_sets(values: list[str]) -> dict[str, str]:
    sets = {}
    for value in values:
        key, separator, rest = value.partition("=")
        if not separator:
            raise SterileError(f"--set needs KEY=VALUE, got {value!r}")
        sets[key] = rest
    return sets


def execute(args: argparse.Namespace) -> int:
    receipt = load_receipt(args.receipt)
    if receipt.get("state") != "sealed":
        raise SterileError("the build tree is not sealed")
    if not args.command:
        raise SterileError("no command given")
    baseline = read_env_file(args.baseline)
    environment = journey_environment(
        baseline, dict(os.environ), parse_sets(args.set), args.home.resolve(), args.tmpdir.resolve()
    )
    findings = isolation_findings(receipt, environment, baseline, sealed=True)
    report = {"schema": CHECK_SCHEMA, "ok": not findings, "findings": findings,
              "command": Path(args.command[0]).name}
    if args.report:
        reports = []
        if args.report.exists():
            reports = json.loads(args.report.read_text(encoding="utf-8"))
        reports.append(report)
        write_json(args.report, reports)
    if findings:
        for finding in findings:
            print(f"sterile-proof-vm: {finding['rule']}: {finding['detail']}", file=sys.stderr)
        return 3
    os.execvpe(args.command[0], args.command, environment)
    return 127  # unreachable


def restore(args: argparse.Namespace) -> int:
    receipt = load_receipt(args.receipt)
    quarantine = Path(str(receipt["quarantine"]))
    if quarantine.exists():
        quarantine.chmod(0o700)
    problems = []
    for move in reversed(receipt["moves"]):  # type: ignore[arg-type]
        if not move.get("done"):
            continue
        source, destination = Path(move["source"]), Path(move["destination"])
        if not destination.exists():
            continue
        if move["kind"] == "workspace" and source.is_dir():
            try:
                source.rmdir()
            except OSError:
                aside = quarantine / "workspace-after-journey"
                os.rename(source, aside)
                problems.append(f"the journey wrote into the empty workspace; kept at {aside}")
        if source.exists():
            problems.append(f"{source} exists again; left the quarantined copy in place")
            continue
        os.rename(destination, source)
    for leftover in (quarantine / "temp", quarantine):
        try:
            leftover.rmdir()
        except OSError:
            pass
    receipt["state"] = "restored"
    write_json(args.receipt, receipt)
    for problem in problems:
        print(f"sterile-proof-vm: {problem}", file=sys.stderr)
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="action", required=True)
    sealer = commands.add_parser("seal")
    sealer.add_argument("--workspace", type=Path, required=True)
    sealer.add_argument("--runner-temp", type=Path, required=True)
    sealer.add_argument("--runner-workspace", type=Path, required=True)
    sealer.add_argument("--quarantine", type=Path, required=True)
    sealer.add_argument("--keep", action="append", default=[])
    sealer.add_argument("--baseline", type=Path, required=True)
    sealer.add_argument("--receipt", type=Path, required=True)
    runner = commands.add_parser("exec")
    runner.add_argument("--baseline", type=Path, required=True)
    runner.add_argument("--receipt", type=Path, required=True)
    runner.add_argument("--home", type=Path, required=True)
    runner.add_argument("--tmpdir", type=Path, required=True)
    runner.add_argument("--set", action="append", default=[])
    runner.add_argument("--report", type=Path)
    runner.add_argument("command", nargs=argparse.REMAINDER)
    restorer = commands.add_parser("restore")
    restorer.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "exec" and args.command[:1] == ["--"]:
        args.command = args.command[1:]
    try:
        return {"seal": seal, "exec": execute, "restore": restore}[args.action](args)
    except (OSError, SterileError, json.JSONDecodeError, KeyError) as error:
        print(f"sterile-proof-vm: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
