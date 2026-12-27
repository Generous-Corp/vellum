#!/usr/bin/env python3
"""Run the sterile-consumer journey in the GPU proof VM, behind a quarantine.

sterile-consumer normally boots its own VM, so the journey sees no checkout,
no build tree, no build caches and none of the proof job's environment. This
tool gives a journey run at the end of the proof job the same view:

  record   lists what is in a directory (the installed browser), to prove
           later that nothing was added to it.
  seal     moves the checkout, every build output in RUNNER_TEMP and every
           file the job added elsewhere (the home, the caches, /tmp, the tool
           cache) into a quarantine directory outside every root the journey
           searches, leaves an empty workspace (what a fresh job has) and
           makes the quarantine unreadable. It refuses when the job left a
           process running or one it cannot look into, changed a file that
           was there before, or left another name of a moved file outside,
           and when it cannot tell whether a reachable file is the job's. Before moving anything it
           runs the isolation check against the live state and refuses unless
           that check finds each path it is about to move, the checkout, a
           proof-job variable and the changed PATH: the negative control.
  exec     runs one command in the environment a fresh job starts with (the
           environment recorded before checkout, plus the variables the
           separate job sets, a fresh HOME and a fresh TMPDIR), after the
           isolation check passes on that environment.
  restore  puts everything back, so later steps and post-job actions find
           the tree where they left it.
  unchanged  says whether two commits have the same seal, journey and
           validation inputs, and whether the proof packaged those inputs
           and not a file a build step rewrote. Run from the base's copy of
           this file.

The isolation check fails when an original path is reachable, the quarantine
can be listed, a file from before the seal that the job added is anywhere in
the recorded places, a file there changed, a Vellum checkout sits in a searched root, a process the
job started is alive, or the journey environment carries a proof-job variable,
a quarantined path, the original HOME or TMPDIR, or a PATH other than the one
the job started with.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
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
# The negative control must find at least these against the unsealed tree, and
# one build-output-reachable finding for each path it is about to move.
NEGATIVE_CONTROL_RULES = frozenset({
    "build-output-reachable", "checkout-present", "path-differs", "proof-variable",
})
# macOS starts its own services as the runner user at any time. A new process
# run from here is not the build's unless it uses a build tree.
SYSTEM_EXECUTABLES = ("/System/", "/usr/libexec/", "/usr/sbin/")
# In the home's Library, the user's cache and temporary directories, /tmp and
# /Users/Shared, macOS's services write as the runner user too, and neither the
# owner nor the time says whose a file is. One there is refused unless it is
# named here: JOB_FILES are the build's and move away, SYSTEM_FILES are
# macOS's and stay. Whole paths below the home (`~/`) or the directory.
JOB_FILES: tuple[str, ...] = ()
SYSTEM_FILES: tuple[str, ...] = ()
# How long processes the job started may take to end by themselves.
SETTLE_SECONDS = 15
# What decides the journey's result, besides the bundle's own inputs.
JOURNEY_FILES = (
    ".github/workflows/gpu-macos.yml",
    "scripts/build_sterile_acceptance_bundle.py",
    "scripts/create_browser_provenance.py",
    "scripts/sterile_proof_vm.py",
)
JOURNEY_BUNDLE = "vellum-sterile-acceptance.tar.gz"
PS_START = "%a %b %d %H:%M:%S %Y"
# pid, ppid, uid, start time as `ps -o lstart` prints it, command
Row = tuple[int, int, int, str, str]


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
    # Cocoa takes the home from the password database, not from HOME.
    environment["CFFIXED_USER_HOME"] = str(home)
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


def snapshot(roots: Iterable[Path], spare: Iterable[Path] = (), *, content: bool = False) -> dict[str, object]:
    """Every path below `roots`, except below `spare`, with what tells a changed file from the same one.

    The step before checkout writes the same record without this file, which
    is not there yet. `hidden` names each directory whose mode refuses a
    listing but perhaps not a file whose name is known. Without search
    permission nothing in it can be reached.
    """
    entries: dict[str, list[object]] = {}
    unreadable: list[str] = []
    hidden: list[str] = []
    spared = {str(path) for path in spare}
    stack = [str(root) for root in roots]
    while stack:
        path = stack.pop()
        if path in entries or path in spared:
            continue
        try:
            status = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISDIR(status.st_mode):
            entries[path] = ["d"]
            try:
                stack.extend(os.path.join(path, name) for name in os.listdir(path))
            except OSError:
                unreadable.append(path)
                if os.access(path, os.X_OK):
                    hidden.append(path)
        elif content and stat.S_ISREG(status.st_mode):
            entries[path] = [status.st_mode, hashlib.sha256(Path(path).read_bytes()).hexdigest()]
        elif content:
            entries[path] = [status.st_mode, os.readlink(path) if stat.S_ISLNK(status.st_mode) else ""]
        else:
            entries[path] = [status.st_mode, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns]
    return {"entries": entries, "unreadable": sorted(unreadable), "hidden": sorted(hidden)}


def born(path: str) -> float:
    status = os.lstat(path)
    return getattr(status, "st_birthtime", status.st_ctime)


def browser_directory(executable: Path) -> Path:
    """The installed browser: its application bundle, else its directory."""
    return next((parent for parent in executable.parents if parent.suffix == ".app"), executable.parent)


class Outside:
    """What the job added or changed outside the workspace and RUNNER_TEMP."""

    def __init__(self, recorded: dict[str, object], baseline: dict[str, str], spare: Iterable[Path]) -> None:
        self.roots = [Path(str(root)) for root in recorded["roots"]]  # type: ignore[attr-defined]
        self.before = recorded["entries"]
        self.spare = [*(Path(str(path)) for path in recorded["spare"]), *spare]  # type: ignore[attr-defined]
        self.home = Path(baseline["HOME"]).resolve()
        # Only the job writes here, but for the home's Library.
        self.owned = [self.home, Path("/opt/homebrew"), Path(baseline["RUNNER_TOOL_CACHE"]).resolve(),
                      Path(baseline["RUNNER_TEMP"]).resolve().parent]
        if not self.roots or not self.before:
            raise SterileError("what lay outside the build before checkout was not recorded")

    def shared(self, path: str, status: os.stat_result) -> bool:
        """Whether macOS's services write here too, so that the file may not be the job's."""
        return status.st_uid != os.getuid() or within(Path(path), self.home / "Library") or \
            not any(within(Path(path), root) for root in self.owned) or any(part.startswith("com.apple.") for part in Path(path).parts)

    def listed(self, path: str, patterns: tuple[str, ...]) -> bool:
        """Whether `path` is one of `patterns` or below one."""
        for root in [self.home, *self.roots]:
            if within(Path(path), root):
                name = ("~/" if root == self.home else "") + str(Path(path).relative_to(root))
                return any(re.fullmatch(pattern + "(/.*)?", name) for pattern in patterns)
        return False

    def scan(self, cutoff: float) -> dict[str, list[str]]:
        """The topmost new paths made before `cutoff`, and the files changed in place.

        `new` is the job's. `ambiguous` may be, and `system` is macOS's own.
        """
        taken = snapshot(self.roots, self.spare)
        now = taken["entries"]
        assert isinstance(now, dict) and isinstance(self.before, dict)
        found: dict[str, list[str]] = {"new": [], "changed": [], "ambiguous": [], "system": [],
                                       "hidden": [path for path in taken["hidden"]  # type: ignore[attr-defined]
                                                  if not self.listed(path, SYSTEM_FILES)]}
        inside: dict[str, str] = {}  # what lies in a new directory, with that directory's kind
        for path in sorted(now, key=lambda path: path.split(os.sep)):
            kind = inside.get(os.path.dirname(path))
            try:
                if kind is not None:
                    inside[path] = kind
                    if kind == "new":  # it would move with the directory, so it must be the job's too
                        status = os.lstat(path)
                        if self.shared(path, status) and (
                                status.st_uid != os.getuid() or not self.listed(path, JOB_FILES)):
                            found["ambiguous"].append(path)
                    continue
                if path not in self.before:
                    if any(within(spared, Path(path)) for spared in self.spare):
                        continue  # it holds a spared path; what lies beside that is judged by itself
                    inside[path] = ""
                    if born(path) >= cutoff:
                        continue
                    kind = "new"
                elif now[path] != self.before[path]:
                    kind = "changed"
                else:
                    continue
                status = os.lstat(path)
                if self.shared(path, status):
                    if not stat.S_ISLNK(status.st_mode) and not os.access(path, os.R_OK) and \
                            not (stat.S_ISDIR(status.st_mode) and os.access(path, os.X_OK)):
                        continue  # another user's, closed to the journey
                    if self.listed(path, SYSTEM_FILES):
                        kind = "system"
                    elif status.st_uid != os.getuid() or not self.listed(path, JOB_FILES):
                        kind = "ambiguous"
                found[kind].append(path)
                if path in inside:
                    inside[path] = kind
            except FileNotFoundError:
                continue
        # What lies in a directory that cannot be listed may be another's, so nothing around it moves.
        found["ambiguous"] += [path for path in taken["unreadable"]  # type: ignore[attr-defined]
                               if inside.get(path) == "new" and path not in found["ambiguous"]]
        return found


def outside_links(root: Path) -> dict[str, object]:
    """Files below `root` that another path outside it also names, or may."""
    seen: dict[tuple[int, int], list[object]] = {}
    closed: list[str] = []
    for directory, _directories, files in os.walk(root, onerror=lambda error: closed.append(str(error.filename))):
        for name in files:
            path = os.path.join(directory, name)
            try:
                status = os.lstat(path)
            except OSError:
                continue
            if status.st_nlink > 1:
                entry = seen.setdefault((status.st_dev, status.st_ino), [0, status.st_nlink, path])
                entry[0] += 1  # type: ignore[operator]
    linked = sorted(os.path.relpath(str(path), root)
                    for count, links, path in seen.values() if count < links)  # type: ignore[operator]
    linked += sorted(os.path.relpath(path, root) for path in closed)
    return {"files": len(linked), "sample": linked[:20]}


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


def process_table() -> list[Row]:
    output = subprocess.run(
        ["ps", "-axww", "-o", "pid=,ppid=,uid=,lstart=,command="],
        text=True, capture_output=True, check=True, env={**os.environ, "LC_ALL": "C"},
    ).stdout
    rows = []
    for line in output.splitlines():
        parts = line.split(None, 8)
        if len(parts) == 9 and all(part.isdigit() for part in parts[:3]):
            rows.append((int(parts[0]), int(parts[1]), int(parts[2]), " ".join(parts[3:8]), parts[8]))
    return rows


def open_paths() -> dict[int, set[str]]:
    """What each process of this user has open. One whose working directory is
    not shown could not be looked into, and is left out."""
    completed = subprocess.run(
        ["lsof", "-n", "-P", "-w", "-u", str(os.getuid()), "-F", "pfn"],
        text=True, capture_output=True, check=False, errors="surrogateescape",
    )
    paths: dict[int, set[str]] = {}
    seen: set[int] = set()
    pid, descriptor = 0, ""
    for line in completed.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("f"):
            descriptor = line[1:]
        elif line.startswith("n/"):
            paths.setdefault(pid, set()).add(line[1:])
            if descriptor == "cwd":
                seen.add(pid)
    paths = {pid: names for pid, names in paths.items() if pid in seen}
    if completed.returncode or not paths.get(os.getpid()):
        raise SterileError(f"lsof gave no complete answer (exit {completed.returncode})")
    return paths


def read_processes(path: Path) -> tuple[tuple[int, str], set[tuple[int, str]]]:
    """The runner that starts the job's steps, and every process before
    checkout: lines of `ps -o pid=,lstart=`, the runner's first."""
    known = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) != 6 or not parts[0].isdigit():
            raise SterileError(f"malformed process record in {path}")
        known.append((int(parts[0]), " ".join(parts[1:])))
    if len(known) < 2 or known[0] not in known[1:]:
        raise SterileError(f"{path} does not name the runner")
    return known[0], set(known)


def own_step(rows: list[Row], runner: tuple[int, str], pid: int) -> set[int]:
    """This command's ancestry and everything the running step started. The
    step's shell is the child of the recorded runner."""
    parent = {row[0]: row[1] for row in rows}
    start = {row[0]: row[3] for row in rows}
    own = {pid}
    step = 0
    while parent.get(pid, 0) > 1 and parent[pid] not in own:
        if (parent[pid], start.get(parent[pid])) == runner:
            step = pid
        pid = parent[pid]
        own.add(pid)
    if not step:
        raise SterileError("this step was not started by the recorded runner")
    below = {step}
    while True:
        more = {row[0] for row in rows if row[1] in below} - below
        if not more:
            return own | below
        below |= more


def leftover_processes(trees: list[str], recorded: tuple[tuple[int, str], set[tuple[int, str]]],
                       before: float | None = None, *, rows: list[Row] | None = None,
                       opened: dict[int, set[str]] | None = None,
                       self_pid: int | None = None) -> list[str]:
    """Processes of this user, outside the running step, the journey may not have beside it.

    Any that uses a build tree, however old it is: named in the command, or
    with a file or the working directory in it. And any that started after the
    recording (and not after the second of `before`), except macOS's own services.
    And any whose open files cannot be read, once it had the time to end.
    """
    if rows is None and opened is None:
        for _attempt in range(SETTLE_SECONDS):
            rows, opened = process_table(), open_paths()
            if all(row[2] != os.getuid() or row[0] in opened or row[4] == "<defunct>" for row in rows):
                break
            time.sleep(1)
    runner, known = recorded
    rows = process_table() if rows is None else rows
    opened = open_paths() if opened is None else opened
    own = own_step(rows, runner, os.getpid() if self_pid is None else self_pid)
    found = []
    for pid, _parent, owner, start, command in rows:
        if owner != os.getuid() or pid in own:
            continue
        uses = any(tree in command for tree in trees) or any(
            path == tree or path.startswith(tree + os.sep)
            for path in opened.get(pid, ()) for tree in trees)
        late = before is not None and time.mktime(time.strptime(start, PS_START)) > int(before)
        started = (pid, start) not in known and not command.startswith(SYSTEM_EXECUTABLES) and not late
        if command != "<defunct>" and pid not in opened:
            found.append(f"pid {pid} (its open files cannot be read)")
        elif uses or started:
            found.append(f"pid {pid} {Path(command.split()[0]).name if command.split() else ''}")
    return found


def isolation_findings(receipt: dict[str, object], environment: dict[str, str],
                       baseline: dict[str, str], *, sealed: bool) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    workspace = Path(str(receipt["workspace"]))
    runner_temp = Path(str(receipt["runner_temp"]))
    runner_workspace = Path(str(receipt["runner_workspace"]))
    quarantine = Path(str(receipt["quarantine"]))
    moves = receipt["moves"]
    assert isinstance(moves, list)
    temp_moved = [str(move["source"]) for move in moves if move["kind"] != "workspace"]

    for move in moves:
        source = Path(str(move["source"]))
        if move["kind"] == "workspace":
            if source.is_dir() and any(source.iterdir()):
                findings.append({"rule": "build-output-reachable", "detail": str(source)})
        elif move["kind"] == "outside" and sealed:
            continue  # macOS may make its own again; Outside.scan judges these
        elif os.path.lexists(source):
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
            findings.append({"rule": "proof-variable", "detail": key})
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
        findings.append({"rule": "path-differs", "detail": "PATH is not the job's starting PATH"})
    return findings


def write_json(path: Path, value: object) -> None:
    temporary = path.with_name(path.name + ".partial")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def unsealable(found: dict[str, list[str]]) -> list[str]:
    """Why the journey could read something of the job that no move takes away."""
    reasons = {"changed": "files that were there before the job changed",
               "ambiguous": "files that may be the job's or macOS's own",
               "hidden": "directories that cannot be listed but can be read from"}
    return [f"{reason}: {found[kind][:20]}" for kind, reason in reasons.items() if found[kind]]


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
    processes = read_processes(args.processes)
    browser = browser_directory(args.browser.resolve())
    if snapshot([browser], content=True)["entries"] != json.loads(args.browser_record.read_text())["entries"]:
        raise SterileError("the installed browser changed since it was recorded")
    outside = Outside(json.loads(args.outside.read_text()), baseline, [quarantine, browser])

    # Nothing is signalled: this tool cannot prove whose a process is. The job
    # normally leaves none, so one that stays sends the journey to its own VM.
    moves = plan_moves(workspace, runner_temp, quarantine, args.keep)
    trees = [str(move["source"]) for move in moves]
    deadline = time.monotonic() + SETTLE_SECONDS
    while leftovers := leftover_processes(trees, processes):
        if time.monotonic() >= deadline:
            raise SterileError(f"the job left processes running: {', '.join(leftovers)}")
        time.sleep(1)
    # From here on nothing of the job runs, so what is made later is not its.
    sealed_at = time.time()
    found = outside.scan(sealed_at)
    for path in found["new"]:
        if os.lstat(path).st_dev != runner_temp.stat().st_dev:
            raise SterileError(f"{path} is not on the quarantine's volume")
        moves.append({"source": path, "kind": "outside", "done": False,
                      "destination": str(quarantine / "outside" / str(len(moves)))})
    receipt: dict[str, object] = {
        "schema": RECEIPT_SCHEMA,
        "state": "planned",
        "workspace": str(workspace),
        "runner_temp": str(runner_temp),
        "runner_workspace": str(runner_workspace),
        "quarantine": str(quarantine),
        "browser": str(browser),
        "sealed_at": sealed_at,
        "kept": sorted(entry.name for entry in runner_temp.iterdir()
                       if entry.name in args.keep or RUNNER_OWNED.match(entry.name)),
        "moves": moves,
        **{kind: found[kind] for kind in ("changed", "ambiguous", "system", "hidden")},
    }
    # Negative control: the same check, against the tree and environment the
    # proof job has now, must find every path it is about to move, the
    # checkout and the leaked environment, or it proves nothing afterwards.
    control = isolation_findings(receipt, dict(os.environ), baseline, sealed=False)
    rules = {finding["rule"] for finding in control}
    reachable = {finding["detail"] for finding in control if finding["rule"] == "build-output-reachable"}
    missing = sorted(NEGATIVE_CONTROL_RULES - rules)
    missing += [str(move["source"]) for move in moves if move["source"] not in reachable]
    receipt["negative_control"] = control
    # The receipt names every move before the first one: restore reads from
    # the disk which of them happened.
    write_json(receipt_path, receipt)
    if missing:
        raise SterileError(f"negative control did not fail closed; it found no {missing}")
    if refused := unsealable(found):
        raise SterileError("; ".join(refused))

    (quarantine / "temp").mkdir(parents=True)
    (quarantine / "outside").mkdir()
    for move in list(moves):
        try:
            os.rename(str(move["source"]), str(move["destination"]))
        except FileNotFoundError:
            if move["kind"] != "outside":
                raise
            moves.remove(move)  # a temporary file its owner removed meanwhile
            continue
        move["done"] = True
    remaining = outside.scan(sealed_at)
    if remaining["new"]:
        raise SterileError(f"files the job left outside the build remain: {remaining['new']}")
    if refused := unsealable(remaining):
        raise SterileError("; ".join(refused))
    receipt["linked_outside"] = linked = outside_links(quarantine)
    if linked["files"]:
        raise SterileError(f"moved files are, or may be, reachable by another name: {linked['sample']}")
    if leftovers := leftover_processes([*trees, str(quarantine)], processes, sealed_at):
        raise SterileError(f"the job left processes running: {', '.join(leftovers)}")
    # A fresh job has an empty workspace directory, and steps need a cwd.
    workspace.mkdir()
    quarantine.chmod(0)
    # `ps` names start times by the second: the journey starts in a later one.
    time.sleep(max(0.0, int(sealed_at) + 1 - time.time()))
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
    sealed_at = float(str(receipt["sealed_at"]))
    outside = Outside(json.loads(args.outside.read_text()), baseline,
                      [Path(str(receipt["quarantine"])), Path(str(receipt["browser"]))])
    found = outside.scan(sealed_at)
    findings.extend({"rule": "build-output-reachable", "detail": path} for path in found["new"])
    findings.extend({"rule": "outside-changed", "detail": reason} for reason in unsealable(found))
    trees = [str(move["source"]) for move in receipt["moves"] if move["kind"] != "outside"]  # type: ignore[attr-defined]
    findings.extend({"rule": "build-process-alive", "detail": process} for process in leftover_processes(
        [*trees, str(receipt["quarantine"])], read_processes(args.processes), sealed_at))
    report = {"schema": CHECK_SCHEMA, "ok": not findings, "findings": findings,
              "step": args.step, "command": Path(args.command[0]).name}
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
    unresolved = []
    for move in reversed(receipt["moves"]):  # type: ignore[arg-type]
        # The disk says whether a move happened: the seal may have been
        # stopped between a rename and writing it down.
        source, destination = Path(move["source"]), Path(move["destination"])
        if not os.path.lexists(destination):
            if not os.path.lexists(source):
                unresolved.append(f"{source} is in neither place")
            continue
        if move["kind"] == "workspace" and source.is_dir():
            try:
                source.rmdir()
            except OSError:
                aside = quarantine / "workspace-after-journey"
                os.rename(source, aside)
                unresolved.append(f"the journey wrote into the empty workspace; kept at {aside}")
        if os.path.lexists(source):
            unresolved.append(f"{source} exists again; the old one stays at {destination}")
            continue
        os.rename(destination, source)
    for leftover in (quarantine / "temp", quarantine / "outside", quarantine):
        try:
            leftover.rmdir()
        except OSError:
            pass
    receipt["unresolved"] = unresolved
    receipt["state"] = "restore-incomplete" if unresolved else "restored"
    write_json(args.receipt, receipt)
    for problem in unresolved:
        print(f"sterile-proof-vm: {problem}", file=sys.stderr)
    return 1 if unresolved else 0


def record(args: argparse.Namespace) -> int:
    write_json(args.output, snapshot([browser_directory(args.browser.resolve())], content=True))
    return 0


def as_committed(used: Path, inputs: dict[str, str], provenance_tool: str) -> bool:
    """Whether the files the proof made for the journey hold exactly the committed inputs."""
    top = "vellum-sterile-acceptance/"
    expected = {(name.removeprefix("scripts/") if name.startswith("scripts/") else f"sterile-support/{name}"): value
                for name, value in inputs.items()}
    held = {}
    with tarfile.open(used / JOURNEY_BUNDLE) as bundle:
        for member in bundle:
            if member.isfile() and member.name.startswith(top) and member.name not in held:
                stream = bundle.extractfile(member)
                assert stream is not None
                held[member.name] = hashlib.sha256(stream.read()).hexdigest()
            elif not member.isdir():
                return False
    held.pop(top + "manifest.json", None)  # names and digests of the others; the journey reads none of it
    return held == {top + name: value for name, value in expected.items()} and \
        sha256(used / "create_browser_provenance.py") == provenance_tool and \
        sha256(used / "vellum_browser.py") == inputs["cli/vellum_browser.py"]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def unchanged(args: argparse.Namespace) -> int:
    """Whether `head` runs the seal and the journey `base` has, on the same
    validation inputs, and `used` holds those inputs. `sums` then gets their
    digests, for the journey to check what it downloads."""
    def git(*arguments: str) -> str:
        return subprocess.run(["git", "-C", str(args.repo), *arguments],
                              check=True, capture_output=True, text=True).stdout

    builder = "scripts/build_sterile_acceptance_bundle.py"
    bundle: dict[str, object] = {"__name__": "bundle", "__file__": str(args.repo.resolve() / builder)}
    exec(compile(git("show", f"{args.base}:{builder}"), builder, "exec"), bundle)
    inputs = bundle["git_bundle_input_hashes"]
    same = not git("diff", "--name-only", args.base, args.head, "--", *JOURNEY_FILES) and \
        inputs(args.base, args.repo) == inputs(args.head, args.repo)  # type: ignore[operator]
    if same:
        provenance_tool = subprocess.run(
            ["git", "-C", str(args.repo), "show", f"{args.head}:scripts/create_browser_provenance.py"],
            check=True, capture_output=True).stdout
        same = as_committed(args.used, inputs(args.head, args.repo),  # type: ignore[operator]
                            hashlib.sha256(provenance_tool).hexdigest())
    if same:
        args.sums.write_text("".join(f"{sha256(args.used / name)}  {name}\n" for name in (
            JOURNEY_BUNDLE, "create_browser_provenance.py", "vellum_browser.py", args.archive)))
    print("true" if same else "false")
    return 0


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
    sealer.add_argument("--processes", type=Path, required=True)
    sealer.add_argument("--outside", type=Path, required=True)
    sealer.add_argument("--browser", type=Path, required=True)
    sealer.add_argument("--browser-record", type=Path, required=True)
    sealer.add_argument("--receipt", type=Path, required=True)
    runner = commands.add_parser("exec")
    runner.add_argument("--baseline", type=Path, required=True)
    runner.add_argument("--processes", type=Path, required=True)
    runner.add_argument("--outside", type=Path, required=True)
    runner.add_argument("--step", required=True)
    runner.add_argument("--receipt", type=Path, required=True)
    runner.add_argument("--home", type=Path, required=True)
    runner.add_argument("--tmpdir", type=Path, required=True)
    runner.add_argument("--set", action="append", default=[])
    runner.add_argument("--report", type=Path)
    runner.add_argument("command", nargs=argparse.REMAINDER)
    restorer = commands.add_parser("restore")
    restorer.add_argument("--receipt", type=Path, required=True)
    recorder = commands.add_parser("record")
    recorder.add_argument("--browser", type=Path, required=True)
    recorder.add_argument("--output", type=Path, required=True)
    comparer = commands.add_parser("unchanged")
    comparer.add_argument("--repo", type=Path, required=True)
    comparer.add_argument("--base", required=True)
    comparer.add_argument("--head", required=True)
    comparer.add_argument("--used", type=Path, required=True)
    comparer.add_argument("--archive", required=True)
    comparer.add_argument("--sums", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "exec" and args.command[:1] == ["--"]:
        args.command = args.command[1:]
    try:
        return {"seal": seal, "exec": execute, "restore": restore, "record": record,
                "unchanged": unchanged}[args.action](args)
    except (OSError, SterileError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"sterile-proof-vm: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
