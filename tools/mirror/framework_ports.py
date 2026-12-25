#!/usr/bin/env python3
"""The framework/ ports ledger: which files joined or left framework/ after the transfer.

The transfer record lists the files Pulp's export carried into framework/.
`provenance/framework/ports.json` is the append-only list of every later
change to that file set. Each row names one framework/ path, whether it was
added or removed, where it came from (the Pulp path and commits, or `native`
for a file Vellum wrote), and the mirrored target that compiles it when it is
a compilable source. A row that adds a file of Pulp origin also records the
blob the file has when it joins: Pulp's file at the last named commit, put
through the transfer's rename. A port that differs from that is a native row. The file set framework/ must hold is the transfer
record's paths, minus the removed rows, plus the added rows.

This module reads the ledger and replays it; it runs no git. Two tools share
it so they hold the same set: tools/provenance/verify_extraction.py, which
also proves the rows append-only and the Pulp commits real, and
tools/mirror/mirror_package.py, which compiles the added sources.

A missing ledger is an empty one.

Row files. One ledger file conflicts whenever two pull requests append to it,
so a row may instead live alone in `provenance/framework/ports.d/`, one file
per row, named `<basename>~<8 hex of sha256(framework_path)>~<n>.json`, where
n counts that path's row files from 1. The name is short so the Windows
checkout stays under its path limit, and it is checked against the row, so a
file cannot claim another path. The rows replay as the ledger's rows followed
by the row files in (framework_path, n) order. Replay judges each path on its
own (nothing in replay_scoped relates two paths), so only the order within
one path matters, and n fixes it. New rows belong in ports.d/; the ledger
still accepts appended rows while pull requests that append to it are open.

A row's target is usually a mirrored target a closure describes. A port may
also need a target no closure builds (the closures describe only what Pulp
exported). Such a target is declared in `provenance/framework/units.json`:
its name, whether it is a static library (in a new unit, which gets its own
package library) or an executable, its sources, include directories, compile
definitions and link targets. Each declared source must also have the ledger
row that adds it to that target, so nothing is built that a row does not
account for. A missing manifest declares nothing.

Platform scope (schema v2). The closures name what each platform compiles;
a ledger-added source is compiled only on the platforms its scope lists. A
compiled row may carry `platforms`, a list of platform keys; a row without it
is scoped to the reference platform, macos-arm64, which is what every v1 row
was proven on. A `scoped` row re-states the platform set of a source the
ledger already adds, to the same target, so the scope can widen or narrow
without editing a landed row. A declared target in the unit manifest carries
the same optional list, and each of its sources' scopes must cover it. A v1
document may hold neither `platforms` nor `scoped` rows.

Platform targets. The closures may compile one source in different targets on
different platforms. A `scoped` row may carry `platform_targets`, a map from
platforms in its own scope to the target that compiles the source there; every
other platform uses the row's target.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

LEDGER = "provenance/framework/ports.json"
ROW_DIR = "provenance/framework/ports.d"
ROW_FILE = re.compile(r"(?P<base>[A-Za-z0-9_.+@-]+)~(?P<digest>[0-9a-f]{8})~(?P<n>[1-9][0-9]*)\.json\Z")
# A row file's repository path stays within this many characters, leaving the
# rest of Windows' 260 for the checkout root.
ROW_PATH_LIMIT = 120
SCHEMA_V1 = "vellum.framework-ports.v1"
SCHEMA = "vellum.framework-ports.v2"
SCHEMAS = (SCHEMA_V1, SCHEMA)
FRAMEWORK_PREFIX = "framework/"
# Pulp moved its unported Linux, Windows and web window hosts into
# integrations/legacy-platform-hosts after the transfer; framework/ keeps them
# where the transfer put them. A closure exported after the move names the new
# Pulp path, which maps back here. Each prefix is one directory move in Pulp,
# applied as a whole, so a path maps only if that whole move did. The mirror
# build (mirror_package.mirrored) and the ports-ledger proof
# (verify_extraction.framework_ports_pulp_errors) both read this table.
PULP_RELOCATIONS = (
    ("integrations/legacy-platform-hosts/linux/include", "core/view/include"),
    ("integrations/legacy-platform-hosts/win/include", "core/view/include"),
    ("integrations/legacy-platform-hosts/web/include", "core/view/include"),
    ("integrations/legacy-platform-hosts/linux/src", "core/view/platform/linux"),
    ("integrations/legacy-platform-hosts/win/src", "core/view/platform/win"),
)


def relocated(relative: str) -> str:
    """The transfer-time spelling of a Pulp path Pulp has since moved."""
    for moved, original in PULP_RELOCATIONS:
        if relative == moved or relative.startswith(moved + "/"):
            return original + relative[len(moved):]
    return relative


# Third-party source is pinned by blob and changes only through
# provenance/framework/external-updates.json, never through this ledger.
EXTERNAL_PREFIX = "framework/external/"
ROW_KEYS = {"framework_path", "change", "target", "origin", "pulp_path", "pulp_commits", "framework_blob",
            "reason"}
CHANGES = ("added", "removed", "scoped")
# Every platform the mirror build can be selected for. A key here builds only
# when the platform also has a verified closure and a renderer lock entry.
PLATFORMS = ("macos-arm64", "linux-x64", "linux-arm64", "windows-x64", "windows-arm64", "ios-device-arm64",
             "ios-simulator-arm64", "android-arm64-v8a", "android-x86_64", "wasm32")
# The platform the landed closures describe; v1 rows were proven on it, and
# it is the scope of a row that names none.
RECEIPT_PLATFORM = "macos-arm64"
DEFAULT_PLATFORMS = (RECEIPT_PLATFORM,)
ORIGINS = ("pulp", "native")
SOURCE_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".m", ".mm"}
SAFE_PATH = re.compile(r"(?:[A-Za-z0-9_.+@-]+/)*[A-Za-z0-9_.+@-]+\Z")
TARGET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*\Z")
COMMIT = re.compile(r"(?:[0-9a-f]{64}|[0-9a-f]{40})\Z")


def safe_relative(path: Any) -> bool:
    return (isinstance(path, str) and bool(SAFE_PATH.match(path))
            and not any(part in ("", ".", "..") for part in path.split("/")))


def compiled(path: str) -> bool:
    """Whether the mirror build compiles a file at this path."""
    return Path(path).suffix in SOURCE_SUFFIXES


def platform_list_errors(value: Any, where: str) -> list[str]:
    """What is wrong with a `platforms` value: a non-empty list of distinct known platform keys."""
    if not string_list(value) or not value:
        return [f"{where}: platforms must be a non-empty list of distinct platform keys"]
    unknown = [item for item in value if item not in PLATFORMS]
    return [f"{where}: platforms names unknown platform {item!r}; known: {list(PLATFORMS)}" for item in unknown]


def platforms_of(entry: dict[str, Any]) -> frozenset[str]:
    """The platforms a well-formed row or declared target is scoped to."""
    return frozenset(entry.get("platforms") or DEFAULT_PLATFORMS)


def row_errors(row: Any, where: str) -> list[str]:
    """What is wrong with one row's shape; empty when it is well formed."""
    if not isinstance(row, dict) or set(row) - {"platforms", "platform_targets"} != ROW_KEYS:
        return [f"{where}: must have exactly {sorted(ROW_KEYS)}, and optionally platforms and platform_targets"]
    errors: list[str] = []
    path, change, origin = row["framework_path"], row["change"], row["origin"]
    if not safe_relative(path) or not path.startswith(FRAMEWORK_PREFIX):
        return [f"{where}: framework_path {path!r} is not a safe path inside {FRAMEWORK_PREFIX}"]
    if path.startswith(EXTERNAL_PREFIX):
        errors.append(f"{where}: {path} is third-party source; {EXTERNAL_PREFIX} changes only through "
                      "provenance/framework/external-updates.json")
    if change not in CHANGES:
        errors.append(f"{where}: change must be one of {list(CHANGES)}")
    if not isinstance(row["reason"], str) or not row["reason"].strip():
        errors.append(f"{where}: reason must be a non-empty string")
    commits, pulp_path = row["pulp_commits"], row["pulp_path"]
    if origin == "pulp":
        if not safe_relative(pulp_path):
            errors.append(f"{where}: pulp_path {pulp_path!r} is not a safe relative path")
        if (not isinstance(commits, list) or not commits
                or not all(isinstance(c, str) and COMMIT.match(c) for c in commits)
                or len(set(commits)) != len(commits)):
            errors.append(f"{where}: a pulp row names one or more distinct full Pulp commit ids in pulp_commits")
    elif origin == "native":
        if pulp_path is not None or commits != []:
            errors.append(f"{where}: a native row has pulp_path null and no pulp_commits")
    else:
        errors.append(f"{where}: origin must be one of {list(ORIGINS)}")
    blob = row["framework_blob"]
    scoped = change == "scoped"
    if scoped or (change == "added" and compiled(path)):
        if scoped and "platforms" not in row:
            errors.append(f"{where}: a scoped row names the platforms it scopes the source to")
        if "platforms" in row:
            errors.extend(platform_list_errors(row["platforms"], where))
    elif "platforms" in row:
        errors.append(f"{where}: platforms scope only a compilable source a row adds or scopes")
    if "platform_targets" in row:
        overrides = row["platform_targets"]
        if not scoped:
            errors.append(f"{where}: only a scoped row names platform_targets")
        elif not isinstance(overrides, dict) or not overrides:
            errors.append(f"{where}: platform_targets must be a non-empty map from platform to target")
        else:
            scope = row.get("platforms")
            scope = scope if isinstance(scope, list) else []
            for platform, name in sorted(overrides.items()):
                if platform not in scope:
                    errors.append(f"{where}: platform_targets names {platform}, which is not in the row's platforms")
                if not isinstance(name, str) or not TARGET_NAME.match(name):
                    errors.append(f"{where}: platform_targets[{platform}] must name a mirrored target")
                elif name == row["target"]:
                    errors.append(f"{where}: platform_targets[{platform}] repeats the row's target")
    if scoped and not compiled(path):
        errors.append(f"{where}: only a compilable source can be scoped")
    if change == "added" and origin == "pulp":
        if not isinstance(blob, str) or not COMMIT.match(blob):
            errors.append(f"{where}: a row adding a Pulp file records the file's git blob id in framework_blob")
    elif blob is not None:
        errors.append(f"{where}: framework_blob is null unless the row adds a file of Pulp origin")
    target = row["target"]
    if (change == "added" or scoped) and compiled(path):
        if not isinstance(target, str) or not TARGET_NAME.match(target):
            errors.append(f"{where}: {path} is a compilable source, so target must name the mirrored "
                          "target that compiles it")
    elif target is not None:
        errors.append(f"{where}: target is null unless the row adds a compilable source")
    return errors


def parse(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """(rows, errors) for the ledger's text. Rows are returned only when every one is well formed."""
    try:
        document = json.loads(text)
    except ValueError as exc:
        return [], [f"{LEDGER}: unreadable: {exc}"]
    if not isinstance(document, dict) or set(document) != {"schema", "rows"} \
            or document["schema"] not in SCHEMAS or not isinstance(document["rows"], list):
        return [], [f"{LEDGER}: must be an object with schema {SCHEMA} (or {SCHEMA_V1}) and a rows list"]
    errors = [error for index, row in enumerate(document["rows"])
              for error in row_errors(row, f"{LEDGER} rows[{index}]")]
    if document["schema"] == SCHEMA_V1:
        errors.extend(f"{LEDGER} rows[{index}]: platform scope needs schema {SCHEMA}"
                      for index, row in enumerate(document["rows"])
                      if isinstance(row, dict) and ("platforms" in row or row.get("change") == "scoped"))
    return ([] if errors else document["rows"]), errors


def row_file_name(framework_path: str, n: int) -> str:
    """The ports.d/ file name for the nth row file of framework_path."""
    digest = hashlib.sha256(framework_path.encode("utf-8")).hexdigest()[:8]
    return f"{framework_path.rsplit('/', 1)[-1]}~{digest}~{n}.json"


def parse_row_files(files: dict[str, bytes]) -> tuple[list[tuple[str, dict[str, Any]]], list[str]]:
    """(entries, errors) for ports.d/ given as {file name: bytes}; entries are (id, row) in replay order.

    Rows are returned only when every file is well formed and correctly named.
    """
    errors: list[str] = []
    found: list[tuple[str, int, str, dict[str, Any]]] = []
    for name in sorted(files):
        where = f"{ROW_DIR}/{name}"
        match = ROW_FILE.match(name)
        if not match:
            errors.append(f"{where}: a row file is named <basename>~<8 hex of sha256(framework_path)>~<n>.json")
            continue
        if len(where) > ROW_PATH_LIMIT:
            errors.append(f"{where}: longer than {ROW_PATH_LIMIT} characters, which the Windows checkout cannot hold")
        try:
            row = json.loads(files[name].decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            errors.append(f"{where}: unreadable: {exc}")
            continue
        shape = row_errors(row, where)
        if shape:
            errors.extend(shape)
            continue
        n = int(match["n"])
        if name != row_file_name(row["framework_path"], n):
            errors.append(f"{where}: names another path; the row file for {row['framework_path']} is "
                          f"{row_file_name(row['framework_path'], n)}")
            continue
        found.append((row["framework_path"], n, f"{ROW_DIR}/{name}", row))
    found.sort(key=lambda item: (item[0], item[1]))
    counts: dict[str, list[int]] = {}
    for path, n, _, _ in found:
        counts.setdefault(path, []).append(n)
    for path, numbers in sorted(counts.items()):
        if numbers != list(range(1, len(numbers) + 1)):
            errors.append(f"{ROW_DIR}: the row files for {path} are numbered {numbers}; they count from 1 "
                          "with no gap")
    return ([] if errors else [(ident, row) for _, _, ident, row in found]), errors


def path_present(repo: Path, relative: str) -> bool:
    """Whether the path is in the checkout at all: a dangling link counts, which Path.exists() does not."""
    return os.path.lexists(repo / relative)


def read_row_files(repo: Path) -> tuple[dict[str, bytes], list[str]]:
    """{file name: bytes} for the checkout's ports.d/; a missing directory holds none."""
    directory = repo / ROW_DIR
    if directory.is_symlink():
        return {}, [f"{ROW_DIR}: is a symlink"]
    if not path_present(repo, ROW_DIR):
        return {}, []
    if not directory.is_dir():
        return {}, [f"{ROW_DIR}: is not a directory"]
    files: dict[str, bytes] = {}
    errors: list[str] = []
    for entry in sorted(directory.iterdir()):
        if entry.is_symlink() or not entry.is_file():
            errors.append(f"{ROW_DIR}/{entry.name}: a row file is a regular file, not a link or directory")
            continue
        try:
            files[entry.name] = entry.read_bytes()
        except OSError as exc:
            errors.append(f"{ROW_DIR}/{entry.name}: unreadable: {exc}")
    return files, errors


def load_ledger(repo: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """(rows, errors) for ports.json alone; a missing ledger has no rows."""
    path = repo / LEDGER
    if path.is_symlink():
        return [], [f"{LEDGER}: is a symlink"]
    if not path.exists():
        return [], []
    try:
        return parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        return [], [f"{LEDGER}: unreadable: {exc}"]


def entries_of(ledger_rows: list[dict[str, Any]], row_files: list[tuple[str, dict[str, Any]]]
               ) -> list[tuple[str, dict[str, Any]]]:
    """Every row with its id, in replay order: the ledger's rows, then the row files."""
    return [(f"{LEDGER} rows[{index}]", row) for index, row in enumerate(ledger_rows)] + row_files


def load_entries(repo: Path) -> tuple[list[tuple[str, dict[str, Any]]], list[str]]:
    """(entries, errors): every row of the checkout with its id, in replay order."""
    rows, errors = load_ledger(repo)
    files, file_errors = read_row_files(repo)
    row_files, parse_errors = parse_row_files(files)
    errors = errors + file_errors + parse_errors
    return ([] if errors else entries_of(rows, row_files)), errors


def load(repo: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """(rows, errors) for the checkout's ledger and row files; a missing ledger has no rows."""
    entries, errors = load_entries(repo)
    return [row for _, row in entries], errors


def next_row_file(repo: Path, framework_path: str) -> str:
    """The ports.d/ path a new row for framework_path is written to."""
    files, _ = read_row_files(repo)
    n = 1
    while row_file_name(framework_path, n) in files:
        n += 1
    return f"{ROW_DIR}/{row_file_name(framework_path, n)}"


def replay(rows: list[dict[str, Any]], transferred: set[str]) -> tuple[dict[str, dict[str, Any]], set[str], list[str]]:
    """Apply well-formed rows in order to the transferred set: (added, removed, errors)."""
    added, removed, _, errors = replay_scoped(rows, transferred)
    return added, removed, errors


def replay_scoped(rows: list[dict[str, Any]], transferred: set[str], labels: list[str] | None = None
                  ) -> tuple[dict[str, dict[str, Any]], set[str], dict[str, frozenset[str]], list[str]]:
    """Apply well-formed rows in order to the transferred set: (added, removed, scopes, errors).

    `added` maps each path the ledger currently adds to its row; `removed` is
    the transferred and once-added paths the ledger currently removes. A path
    the transfer record lists may only be removed, once: its content is the
    transfer's, so it cannot come back as a port. A path may be added only
    while it is absent, and removed only while it is present.

    `scopes` maps each compilable source the ledger adds to the platforms it
    is compiled on: its adding row's scope, replaced by any later scoped row.
    `added` keeps the adding row itself, so checks keyed on that row (the
    joining blob) are never bypassed by a scope change. A scoped row must
    name a source the ledger currently adds, with the target, origin, Pulp
    path and Pulp commits it was added with, so it makes no provenance claim
    the adding row did not. A scope change may not take a source out of the macOS build
    while macOS compiles it: the macOS closure is the only one landed, and
    leaving it would leave the source compiled nowhere a lane checks. The
    same holds across a removal: a path once compiled on macOS comes back
    only with macOS in its scope. A new source may be scoped off macOS; its
    target is still checked by the build plan.
    """
    added: dict[str, dict[str, Any]] = {}
    removed: set[str] = set()
    scopes: dict[str, frozenset[str]] = {}
    on_macos: set[str] = set()  # paths the ledger has compiled on macOS at some point
    errors: list[str] = []
    for index, row in enumerate(rows):
        where = labels[index] if labels else f"{LEDGER} rows[{index}]"
        path = row["framework_path"]
        if row["change"] == "scoped":
            if path not in added:
                errors.append(f"{where}: {path} is not a source the ledger adds, so it cannot be scoped")
            elif row["target"] != added[path]["target"]:
                errors.append(f"{where}: {path} was added to {added[path]['target']}, so a scope change "
                              f"cannot move it to {row['target']}")
            elif ((row["origin"], row["pulp_path"], row["pulp_commits"])
                  != (added[path]["origin"], added[path]["pulp_path"], added[path]["pulp_commits"])):
                errors.append(f"{where}: {path} was added with origin {added[path]['origin']}, Pulp path "
                              f"{added[path]['pulp_path']} and its Pulp commits; a scope change names the same")
            elif RECEIPT_PLATFORM in scopes[path] and RECEIPT_PLATFORM not in platforms_of(row):
                errors.append(f"{where}: {path} is compiled on {RECEIPT_PLATFORM}; a scope change cannot "
                              f"take it out of the {RECEIPT_PLATFORM} build")
            else:
                scopes[path] = platforms_of(row)
                if RECEIPT_PLATFORM in scopes[path]:
                    on_macos.add(path)
            continue
        scopes.pop(path, None)
        if row["change"] == "added":
            if path in transferred:
                errors.append(f"{where}: {path} is in the transfer record; a ledger row may only remove it")
            elif path in added:
                errors.append(f"{where}: {path} is already added")
            elif compiled(path) and path in on_macos and RECEIPT_PLATFORM not in platforms_of(row):
                errors.append(f"{where}: {path} was compiled on {RECEIPT_PLATFORM}; it comes back only "
                              f"with {RECEIPT_PLATFORM} in its scope")
            else:
                added[path] = row
                removed.discard(path)
                if compiled(path):
                    scopes[path] = platforms_of(row)
                    if RECEIPT_PLATFORM in scopes[path]:
                        on_macos.add(path)
        elif path in added:
            del added[path]
            removed.add(path)
        elif path in transferred and path not in removed:
            removed.add(path)
        else:
            errors.append(f"{where}: {path} is not a file framework/ holds, so it cannot be removed")
    return added, removed, scopes, errors


UNITS = "provenance/framework/units.json"
UNITS_SCHEMA = "vellum.framework-units.v2"
UNIT_TARGET_KEYS = {"name", "type", "unit", "sources", "include_dirs", "compile_definitions", "link_targets",
                    "reason"}
UNITS_SCHEMA_V1 = "vellum.framework-units.v1"
TARGET_TYPES = ("STATIC_LIBRARY", "EXECUTABLE")
DEFINITION = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:=[A-Za-z0-9_.+-]*)?\Z")
# Owned configuration: VELLUM_MIRROR_BUILD turns off the GPU-surface guard and
# GPU_RUNTIME_* definitions are the in-tree ABI. Unowned manifest data sets neither.
RESERVED_DEFINITION = re.compile(r"(?:VELLUM_MIRROR_BUILD|GPU_RUNTIME_[A-Za-z0-9_]*)(?:=|\Z)")


def string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value) and len(set(value)) == len(value)


def unit_target_errors(target: Any, where: str) -> list[str]:
    """What is wrong with one declared target's shape; empty when it is well formed.

    A declared target is a mirrored target no closure describes: a static
    library in a new unit, or an executable. Everything the build does with it
    is written here; nothing is inferred from the sources.
    """
    if not isinstance(target, dict) or set(target) - {"platforms"} != UNIT_TARGET_KEYS:
        return [f"{where}: must have exactly {sorted(UNIT_TARGET_KEYS)}, and optionally platforms"]
    errors: list[str] = []
    if "platforms" in target:
        errors.extend(platform_list_errors(target["platforms"], where))
    name, kind, unit = target["name"], target["type"], target["unit"]
    if not isinstance(name, str) or not TARGET_NAME.match(name):
        return [f"{where}: name {name!r} is not a target name"]
    # New targets carry Vellum's spelling: the name debt may only fall.
    if "pulp" in name.lower():
        errors.append(f"{where}: {name} is a new target, so it may not carry a Pulp name")
    if kind not in TARGET_TYPES:
        errors.append(f"{where}: type must be one of {list(TARGET_TYPES)}")
    if kind == "STATIC_LIBRARY":
        if not isinstance(unit, str) or not TARGET_NAME.match(unit):
            errors.append(f"{where}: a static library names the new unit whose library carries it")
        elif "pulp" in unit.lower():
            errors.append(f"{where}: unit {unit} is new, so it may not carry a Pulp name")
    elif kind == "EXECUTABLE" and unit is not None:
        errors.append(f"{where}: an executable belongs to no unit; unit is null")
    sources = target["sources"]
    if not string_list(sources) or not sources:
        errors.append(f"{where}: sources must list one or more distinct framework/ paths")
    else:
        for source in sources:
            if not safe_relative(source) or not source.startswith(FRAMEWORK_PREFIX) or not compiled(source):
                errors.append(f"{where}: source {source!r} is not a compilable path inside {FRAMEWORK_PREFIX}")
    includes = target["include_dirs"]
    if not string_list(includes):
        errors.append(f"{where}: include_dirs must be a list of distinct paths relative to {FRAMEWORK_PREFIX}")
    else:
        for include in includes:
            if not safe_relative(include):
                errors.append(f"{where}: include directory {include!r} is not a safe path relative to "
                              f"{FRAMEWORK_PREFIX}")
    definitions = target["compile_definitions"]
    if not string_list(definitions) or not all(DEFINITION.match(item) for item in definitions):
        errors.append(f"{where}: compile_definitions must be distinct NAME or NAME=value definitions")
    else:
        for item in definitions:
            if RESERVED_DEFINITION.match(item):
                errors.append(f"{where}: compile definition {item} is reserved for the mirror's own configuration")
    links = target["link_targets"]
    if not string_list(links) or not all(TARGET_NAME.match(link) for link in links):
        errors.append(f"{where}: link_targets must be a list of distinct target names")
    elif name in links:
        errors.append(f"{where}: {name} links itself")
    if not isinstance(target["reason"], str) or not target["reason"].strip():
        errors.append(f"{where}: reason must be a non-empty string")
    return errors


def parse_units(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """(targets, errors) for the unit manifest's text. Targets are returned only when every one is well formed."""
    try:
        document = json.loads(text)
    except ValueError as exc:
        return [], [f"{UNITS}: unreadable: {exc}"]
    if not isinstance(document, dict) or set(document) != {"schema", "targets"} \
            or document["schema"] not in (UNITS_SCHEMA_V1, UNITS_SCHEMA) or not isinstance(document["targets"], list):
        return [], [f"{UNITS}: must be an object with schema {UNITS_SCHEMA} (or {UNITS_SCHEMA_V1}) and a targets list"]
    errors = [error for index, target in enumerate(document["targets"])
              for error in unit_target_errors(target, f"{UNITS} targets[{index}]")]
    if document["schema"] == UNITS_SCHEMA_V1:
        errors.extend(f"{UNITS} targets[{index}]: platform scope needs schema {UNITS_SCHEMA}"
                      for index, target in enumerate(document["targets"])
                      if isinstance(target, dict) and "platforms" in target)
    return ([] if errors else document["targets"]), errors


def load_units(repo: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """(targets, errors) for the checkout's unit manifest; a missing manifest declares nothing."""
    path = repo / UNITS
    if path.is_symlink():
        return [], [f"{UNITS}: is a symlink"]
    if not path.exists():
        return [], []
    try:
        return parse_units(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        return [], [f"{UNITS}: unreadable: {exc}"]


def units_errors(repo: Path, targets: list[dict[str, Any]], added: dict[str, dict[str, Any]],
                 scopes: dict[str, frozenset[str]] | None = None) -> list[str]:
    """What is wrong with well-formed declared targets against the ledger and the checkout.

    Each source is declared twice and the two must agree: the target lists it,
    and its ledger row adds it with that target. A row naming a declared
    target whose list leaves it out, and a listed source no row adds to the
    target, are both refused. A declared link to another declared target must
    name a static library declared earlier, so the units build in order and
    form no cycle. Links to closure and recipe targets are judged by the build
    plan, which reads the closures (tools/mirror/mirror_package.py). A
    declared target is built only on its platforms, so each source's scope
    must cover them; `scopes` defaults to each adding row's own scope.
    """
    if scopes is None:
        scopes = {path: platforms_of(row) for path, row in added.items() if compiled(path)}
    errors: list[str] = []
    seen: dict[str, str] = {}
    for index, target in enumerate(targets):
        where, name = f"{UNITS} targets[{index}]", target["name"]
        if name in seen:
            errors.append(f"{where}: {name} is declared twice")
        for link in target["link_targets"]:
            if seen.get(link) == "EXECUTABLE":
                errors.append(f"{where}: {name} links the executable {link}")
            elif link in seen:
                linked = next(other for other in targets[:index] if other["name"] == link)
                missing = sorted(platforms_of(target) - platforms_of(linked))
                if missing:
                    errors.append(f"{where}: {name} is built on {missing}, where the target it links, "
                                  f"{link}, is not")
        later = {other["name"] for other in targets[index + 1:]}
        for link in sorted(set(target["link_targets"]) & later - set(seen)):
            errors.append(f"{where}: {name} links {link}, which is declared after it")
        seen.setdefault(name, target["type"])
        for source in target["sources"]:
            row = added.get(source)
            if row is None:
                errors.append(f"{where}: source {source} has no ports ledger row adding it")
            elif row["target"] != name:
                errors.append(f"{where}: source {source} is added by its ledger row to {row['target']}, not {name}")
            else:
                missing = sorted(platforms_of(target) - scopes.get(source, frozenset()))
                if missing:
                    errors.append(f"{where}: {name} is built on {missing}, where its source {source} "
                                  "is not scoped")
        for include in target["include_dirs"]:
            directory = repo / FRAMEWORK_PREFIX / include
            if directory.is_symlink() or not directory.is_dir():
                errors.append(f"{where}: include directory {FRAMEWORK_PREFIX}{include} is not a directory "
                              "framework/ holds")
    declared = {target["name"]: set(target["sources"]) for target in targets}
    for path, row in sorted(added.items()):
        if row["target"] in declared and path not in declared[row["target"]]:
            errors.append(f"{LEDGER}: {path} is added to the declared target {row['target']}, "
                          f"which does not list it in {UNITS}")
    return errors


def declared_units(repo: Path, added: dict[str, dict[str, Any]],
                   scopes: dict[str, frozenset[str]] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """(targets, errors) for the unit manifest, judged against the ledger's added rows.

    With errors no target is returned, so a broken manifest never widens what is built.
    """
    targets, errors = load_units(repo)
    if not errors:
        errors = units_errors(repo, targets, added, scopes)
    return ([] if errors else targets), errors


def file_set(repo: Path, transferred: set[str]) -> tuple[set[str], dict[str, dict[str, Any]], set[str], list[str]]:
    """The set framework/ must hold: (expected, added, removed, errors).

    With errors the expected set is the transfer record's alone, so a broken
    ledger never widens what is accepted.
    """
    expected, added, removed, _, errors = file_set_scoped(repo, transferred)
    return expected, added, removed, errors


def file_set_scoped(repo: Path, transferred: set[str]
                    ) -> tuple[set[str], dict[str, dict[str, Any]], set[str], dict[str, frozenset[str]], list[str]]:
    """file_set, plus the platforms each ledger-added source is compiled on.

    With errors no source is added or scoped.
    """
    entries, errors = load_entries(repo)
    added, removed, scoped, replay_errors = replay_scoped([row for _, row in entries], transferred,
                                                          [ident for ident, _ in entries])
    errors = errors + replay_errors
    if errors:
        return set(transferred), {}, set(), {}, errors
    return (set(transferred) - removed) | set(added), added, removed, scoped, errors


def scopes(repo: Path, transferred: set[str]) -> tuple[dict[str, frozenset[str]], list[str]]:
    """(scopes, errors): the platforms each ledger-added source is compiled on.

    With errors no source is scoped, so a broken ledger never widens what is built.
    """
    _, _, _, scoped, errors = file_set_scoped(repo, transferred)
    return scoped, errors


def lost_platforms(rows: list[dict[str, Any]], scoped: dict[str, frozenset[str]]) -> dict[str, list[str]]:
    """{path: platforms} an adding or scoped row once gave a source that its scope in force leaves out.

    A scoped row replaces the scope, so a row written from an older list would
    silently stop the source compiling on the platforms added since. Removing
    the path and adding it again does not reset this. `scoped` is replay's.
    """
    given: dict[str, set[str]] = {}
    for row in rows:
        if row["change"] in ("added", "scoped") and row["framework_path"] in scoped:
            given.setdefault(row["framework_path"], set()).update(platforms_of(row))
    return {path: sorted(seen - scoped[path]) for path, seen in sorted(given.items()) if seen - scoped[path]}


def platform_targets(rows: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """The per-platform targets in force, by path, for rows that replayed without errors.

    The newest scoped row decides, as it does for the platform scope; adding or
    removing a path clears what earlier rows named.
    """
    found: dict[str, dict[str, str]] = {}
    for row in rows:
        found.pop(row["framework_path"], None)
        if row["change"] == "scoped" and "platform_targets" in row:
            found[row["framework_path"]] = dict(row["platform_targets"])
    return found


def target_on(overrides: dict[str, dict[str, str]], path: str, row: dict[str, Any], platform: str) -> str | None:
    """The target that compiles the ledger-added source at path on platform."""
    return overrides.get(path, {}).get(platform, row["target"])


def compiled_on(scope: dict[str, frozenset[str]], path: str, platform: str) -> bool:
    """Whether the ledger-added source at path is compiled on platform."""
    return platform in scope.get(path, frozenset())


def write_row_manifest(repo: Path) -> None:
    """Regenerate the row inventory only after validating every ledger row."""
    _, errors = load_entries(repo)
    if errors:
        raise ValueError("; ".join(errors))
    paths = sorted((repo / ROW_DIR).iterdir())
    if any(path.is_symlink() or not path.is_file() for path in paths):
        raise ValueError("ports.d must contain only regular row files")
    # One object member per file, so that a new row only adds a member: Shipyard
    # accepts that change to an index and refuses any other.
    document = {
        "schema": "vellum.framework-ports-d-manifest.v2",
        "rows": {path.relative_to(repo).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in paths},
    }
    (repo / "provenance/framework/ports.d-manifest.json").write_text(
        json.dumps(document, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    if argv == ["manifest"]:
        try:
            write_row_manifest(Path(__file__).resolve().parents[2])
        except (OSError, ValueError) as error:
            print(error, file=sys.stderr)
            return 1
        return 0
    if len(argv) != 2 or argv[0] != "name" or not argv[1].startswith(FRAMEWORK_PREFIX):
        print("usage: framework_ports.py manifest | name framework/<path>",
              file=sys.stderr)
        return 2
    print(next_row_file(Path(__file__).resolve().parents[2], argv[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
