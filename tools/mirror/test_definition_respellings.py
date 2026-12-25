#!/usr/bin/env python3
"""Every VELLUM_* macro a framework/ conditional tests has a definition somewhere in the build.

A framework file ported from Pulp with its build switches respelled tests a
VELLUM_* name. When nothing defines that name the code under it is
preprocessed away without an error, so the file still compiles and the feature
is silently gone. This test reads the tracked tree and refuses any VELLUM_*
name tested by `#if`, `#ifdef`, `#ifndef` or `#elif` under framework/ that is
not defined by one of:

- a `#define` in the same file, or in a tracked header the file reaches by
  `#include` (a `#define` in another translation unit, or in a header nothing
  includes, is not visible to it);
- a macro a tracked CMake compile-definition call defines by name (`NAME`,
  `-DNAME` or `NAME=value`; a name that only appears in a value does not);
- mirror_package.DEFINITION_RESPELLINGS, for a Pulp name the closure gives the
  mirrored target that compiles the file, on each platform the file is scoped
  to and that the build records. Only the target's own definitions count: the
  build applies a unit's definitions to the unit library's consumers, not to
  its static targets. A file with no ledger row names no target.

The closures read are the ones the build selects: the newest receipt's units
for the reference platform and each platform record's units for the rest. The
recorded platform set comes from them, not from whichever manifests parse, and
a selected manifest that is missing or unreadable fails the scan
(ClosureInputError). A manifest no receipt or record names is never read.

Not modelled: which in-tree CMake target a native compile definition reaches.
That needs the CMake target graph, which this scan, by design, does not read.

The one exception is mirror_package.NEVER_DEFINED_SWITCHES: options no build
defines, so code under them is compiled out in Pulp too. Each listed switch
must stay OFF or absent in every closure record and undefined in the tree, and
the test fails the moment one is turned on.

It reads no build directory, so it holds on every platform at once rather than
the one a build happened to configure.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))

import framework_ports as fp  # noqa: E402
import mirror_package as mp  # noqa: E402

C_FAMILY = {".c", ".cc", ".cpp", ".cxx", ".m", ".mm", ".h", ".hh", ".hpp", ".hxx", ".inl", ".ipp"}
VELLUM_NAME = re.compile(r"\bVELLUM_[A-Z0-9_]+\b")
CONDITIONAL = re.compile(r"^\s*#\s*(?:if|ifdef|ifndef|elif|elifdef|elifndef)\b(.*)$")
DEFINE = re.compile(r"^\s*#\s*define\s+(VELLUM_[A-Z0-9_]+)\b")
CMAKE_DEFINITION_CALL = re.compile(r"\b(?:target_compile_definitions|add_compile_definitions|add_definitions)\s*\(",
                                   re.IGNORECASE)


def tracked(repo: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [path for path in out.decode().split("\0") if path]


def logical_lines(text: str) -> list[str]:
    """Source lines after the C preprocessor removes backslash-newline."""
    # A splice removes both characters. Inserting a space here can hide a
    # macro whose name is split over physical lines (``VELLUM_\\\nHAS_X``).
    return text.replace("\\\r\n", "").replace("\\\n", "").splitlines()


def tested_names(repo: Path, files: list[str]) -> dict[str, set[str]]:
    """VELLUM_* name -> the framework/ files whose conditionals test it."""
    tested: dict[str, set[str]] = {}
    for path in files:
        if not path.startswith("framework/") or Path(path).suffix.lower() not in C_FAMILY:
            continue
        text = read_confined(repo, path, "tracked file")
        for line in logical_lines(text):
            match = CONDITIONAL.match(line)
            if match:
                for name in VELLUM_NAME.findall(match.group(1).split("//", 1)[0]):
                    tested.setdefault(name, set()).add(path)
    return tested


def cmake_source(text: str) -> str:
    """Remove CMake comments without changing quoted arguments."""
    lines = []
    for line in logical_lines(text):
        quoted = False
        escaped = False
        out = []
        for char in line:
            if char == '"' and not escaped:
                quoted = not quoted
            if char == '#' and not quoted:
                break
            out.append(char)
            escaped = char == '\\' and not escaped
            if char != '\\':
                escaped = False
        lines.append(''.join(out))
    return '\n'.join(lines)


def cmake_call_matches(pattern: re.Pattern[str], source: str) -> list[re.Match[str]]:
    """Find command calls outside quoted CMake strings."""
    quoted = [False] * len(source)
    in_quote = False
    escaped = False
    for index, char in enumerate(source):
        quoted[index] = in_quote
        if char == '"' and not escaped:
            in_quote = not in_quote
        escaped = char == '\\' and not escaped
        if char != '\\':
            escaped = False
    return [match for match in pattern.finditer(source) if not quoted[match.start()]]


def cmake_definition_args(text: str) -> list[str]:
    """The argument text of every compile-definition call in a CMake file."""
    args = []
    source = cmake_source(text)
    for match in cmake_call_matches(CMAKE_DEFINITION_CALL, source):
        depth, index = 1, match.end()
        while index < len(source) and depth:
            depth += {"(": 1, ")": -1}.get(source[index], 0)
            index += 1
        args.append(source[match.end():index - 1])
    return args


HEADER_SUFFIXES = {".h", ".hh", ".hpp", ".hxx", ".inl", ".ipp"}
REFERENCE_PLATFORM = "macos-arm64"
INCLUDE = re.compile(r'^\s*#\s*include\s*([<"])([^>"]+)[>"]')
RECEIPT_INDEX = "provenance/mirror/receipts/index.json"
PLATFORM_INDEX = "provenance/framework/platforms/index.json"


class ClosureInputError(Exception):
    """A closure input the build selects is missing or unreadable; the scan must not guess."""


def confined(repo: Path, relative: str, what: str) -> Path:
    """repo/relative, refused unless it is a relative path that stays inside repo once resolved."""
    if Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise ClosureInputError(f"{what} {relative} is not a relative path inside the repository")
    root = repo.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ClosureInputError(f"{what} {relative} resolves outside the repository")
    return path


def read_confined(repo: Path, relative: str, what: str) -> str:
    """Text of a checkout input, read only after confined() proves it stays inside repo."""
    path = confined(repo, relative, what)
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise ClosureInputError(f"{what} {relative} is missing or unreadable: {error}") from error


def read_json(repo: Path, relative: str, what: str):
    path = confined(repo, relative, what)
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise ClosureInputError(f"{what} {relative} is missing or unreadable: {error}") from error


def selected_closures(repo: Path) -> dict[str, list[str]]:
    """platform -> the closure manifests the build loads for it.

    The reference platform's come from the newest landed receipt, the others'
    from the platform index and each platform record, exactly as the build
    selects them. A manifest no receipt or record names is never read, so a stale
    one under the same directory cannot be credited.
    """
    selected: dict[str, list[str]] = {}
    if (repo / RECEIPT_INDEX).exists():
        index = read_json(repo, RECEIPT_INDEX, "receipt index")
        receipts = index.get("receipts") if isinstance(index, dict) else None
        if not isinstance(receipts, list) or not receipts or not isinstance(receipts[-1], str):
            raise ClosureInputError(f"{RECEIPT_INDEX} names no receipt")
        receipt = read_json(repo, receipts[-1], "receipt")
        selected[REFERENCE_PLATFORM] = unit_manifests(receipt, receipts[-1])
    if (repo / PLATFORM_INDEX).exists():
        index = read_json(repo, PLATFORM_INDEX, "platform index")
        platforms = index.get("platforms") if isinstance(index, dict) else None
        if not isinstance(platforms, dict):
            raise ClosureInputError(f"{PLATFORM_INDEX} names no platforms")
        for platform, record_path in sorted(platforms.items()):
            if not isinstance(record_path, str):
                raise ClosureInputError(f"{PLATFORM_INDEX}: {platform} names no record")
            selected[platform] = unit_manifests(read_json(repo, record_path, "platform record"), record_path)
    return selected


def unit_manifests(document: object, where: str) -> list[str]:
    units = document.get("units") if isinstance(document, dict) else None
    if not isinstance(units, list):
        raise ClosureInputError(f"{where} lists no units")
    manifests = []
    for unit in units:
        manifest = unit.get("closure_manifest") if isinstance(unit, dict) else None
        if not isinstance(manifest, str):
            raise ClosureInputError(f"{where} has a unit with no closure_manifest")
        manifests.append(manifest)
    return manifests


def loaded_closures(repo: Path) -> list[tuple[str, dict]]:
    """(platform, closure) for every selected manifest; a missing or unreadable one is an error."""
    loaded = []
    for platform, manifests in selected_closures(repo).items():
        for manifest in manifests:
            closure = read_json(repo, manifest, "closure manifest")
            if not isinstance(closure, dict):
                raise ClosureInputError(f"closure manifest {manifest} is not an object")
            loaded.append((platform, closure))
    return loaded


def closure_definitions(repo: Path) -> dict[tuple[str, str], set[str]]:
    """(platform, mirrored target) -> the compile-definition names that target itself compiles with.

    Only a target's own definitions count. The build applies a unit's
    definitions to the unit library's consumers (VellumMirror.cmake), not to
    the static targets the unit holds, so a name present only at unit level
    never reaches the file being compiled.
    """
    result: dict[tuple[str, str], set[str]] = {}
    for platform, closure in loaded_closures(repo):
        for target in closure.get("targets") or []:
            if isinstance(target, dict) and isinstance(target.get("name"), str):
                own = {str(entry).partition("=")[0] for entry in target.get("compile_definitions") or []}
                result.setdefault((platform, target["name"]), set()).update(own)
    return result


def recorded_platforms(repo: Path) -> set[str]:
    """The platforms the build records, from the receipt and platform index, never from what parses."""
    return set(selected_closures(repo))


def closure_definition_names(repo: Path) -> set[str]:
    """Every name any selected closure defines for any target or unit, the unscoped view the never-defined check needs."""
    names: set[str] = set()
    for _, closure in loaded_closures(repo):
        names.update(str(entry).partition("=")[0] for entry in closure.get("compile_definitions") or [])
        for target in closure.get("targets") or []:
            if isinstance(target, dict):
                names.update(str(entry).partition("=")[0] for entry in target.get("compile_definitions") or [])
    return names


def ledger_targets(repo: Path) -> dict[str, set[str]]:
    """framework path -> the mirrored targets its ledger rows name."""
    confined(repo, fp.LEDGER, "ports ledger")
    rows, errors = fp.load(repo)  # the ledger's rows, then every ports.d/ row file, in replay order
    if errors:
        return {}
    files, _ = fp.read_row_files(repo)
    entries, _ = fp.parse_row_files(files)
    rows = list(rows) + [row for _, row in entries]
    targets: dict[str, set[str]] = {}
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("framework_path"), str) and isinstance(row.get("target"), str):
            targets.setdefault(row["framework_path"], set()).add(row["target"])
    return targets


def source_targets(repo: Path, files: list[str]) -> dict[str, set[str]]:
    """Map framework sources to the targets that compile them.

    Closure manifests provide the mirrored target/source relation. Native
    additions such as the containment seam are recovered from target_sources,
    and the ports ledger covers framework-owned files.
    """
    targets = ledger_targets(repo)
    for _, closure in loaded_closures(repo):
        for target in closure.get("targets") or []:
            if not isinstance(target, dict) or not isinstance(target.get("name"), str):
                continue
            for source in list(target.get("sources") or []) + list(target.get("public_headers") or []):
                path = source if str(source).startswith("framework/") else "framework/" + str(source)
                targets.setdefault(path, set()).add(target["name"])
                # Public framework headers are respelled from pulp/ to
                # vellum/; closure manifests retain the Pulp spelling.
                if "/include/pulp/" in path:
                    targets.setdefault(path.replace("/include/pulp/", "/include/vellum/"), set()).add(target["name"])

    call = re.compile(r"\btarget_sources\s*\(", re.IGNORECASE)
    for path in files:
        if not (path.endswith(".cmake") or Path(path).name == "CMakeLists.txt"):
            continue
        text = cmake_source(read_confined(repo, path, "tracked file"))
        for match in call.finditer(text):
            depth, index = 1, match.end()
            while index < len(text) and depth:
                depth += {"(": 1, ")": -1}.get(text[index], 0)
                index += 1
            tokens = cmake_tokens(text[match.end():index - 1])
            if not tokens:
                continue
            target = tokens[0]
            if target.startswith("${"):
                continue
            for token in tokens[1:]:
                if token.upper() in {"PRIVATE", "PUBLIC", "INTERFACE"}:
                    continue
                token = token.removeprefix("${PROJECT_SOURCE_DIR}/")
                if token in files:
                    targets.setdefault(token, set()).add(target)
    return targets


def cmake_defined_names(args: str) -> set[str]:
    """The macro names a compile-definition call's arguments define: each token's name, never a value it references."""
    names = set()
    for token in re.split(r"[\s;]+", args):
        token = token.strip('"')
        token = token[2:] if token.startswith("-D") else token
        if re.fullmatch(r"VELLUM_[A-Z0-9_]+(?:=.*)?", token):
            names.add(token.partition("=")[0])
    return names


def cmake_tokens(args: str) -> list[str]:
    """Whitespace/semicolon separated CMake arguments, retaining quoted paths."""
    return [token.strip('"') for token in re.split(r"[\s;]+", args) if token.strip('"')]


def cmake_target_definitions(text: str) -> dict[str, set[str]]:
    """Definitions by target; ``*`` is global and ``__mirror__`` is a generated mirror target.

    A target-scoped definition is only credited to sources belonging to that
    target. Dynamic mirror targets are represented by ``__mirror__`` because
    the mirror loop deliberately applies those calls to every generated
    target. The one target-guarded host-owned definition is narrowed to its
    guarded target.
    """
    source = cmake_source(text)
    result: dict[str, set[str]] = {}
    for match in cmake_call_matches(CMAKE_DEFINITION_CALL, source):
        depth, index = 1, match.end()
        while index < len(source) and depth:
            depth += {"(": 1, ")": -1}.get(source[index], 0)
            index += 1
        args = source[match.end():index - 1]
        tokens = cmake_tokens(args)
        if not tokens:
            continue
        name = match.group(0).split("(", 1)[0].strip().lower()
        if name in {"add_compile_definitions", "add_definitions"}:
            target = "*"
            values = tokens
        else:
            target = tokens[0]
            values = tokens[1:]
            # The mirror loop's target is dynamic. Its guarded Dawn setting is
            # emitted only for pulp-gpu-device; preserve that visibility here.
            if "VELLUM_DAWN_PROCS_HOST_OWNED" in cmake_defined_names(" ".join(values)):
                target = "pulp-gpu-device"
            elif target.startswith("${"):
                target = "__mirror__"
        names = cmake_defined_names(" ".join(values))
        if names:
            result.setdefault(target, set()).update(names)
    # The tracing interface is linked into the generated mirror targets. Its
    # definitions therefore reach those targets even though the definition is
    # declared on the interface library itself.
    if result.get("vellum-tracing") and re.search(r"target_link_libraries\s*\([^)]*vellum-tracing", source,
                                                   re.IGNORECASE | re.DOTALL):
        result.setdefault("__mirror__", set()).update(result["vellum-tracing"])
    return result


def native_definitions(repo: Path, files: list[str]) -> tuple[dict[str, set[str]], dict[str, set[tuple[str, str]]], dict[str, set[str]]]:
    """Native definitions and includes, plus CMake definitions scoped by target."""
    in_file: dict[str, set[str]] = {}
    includes: dict[str, set[tuple[str, str]]] = {}
    cmake: dict[str, set[str]] = {}
    for path in files:
        suffix = Path(path).suffix.lower()
        if suffix in C_FAMILY:
            text = read_confined(repo, path, "tracked file")
            lines = logical_lines(text)
            in_file[path] = {m.group(1) for line in lines if (m := DEFINE.match(line))}
            includes[path] = {(m.group(1), m.group(2)) for line in lines if (m := INCLUDE.match(line))}
        elif suffix == ".cmake" or Path(path).name == "CMakeLists.txt":
            text = read_confined(repo, path, "tracked file")
            for target, names in cmake_target_definitions(text).items():
                cmake.setdefault(target, set()).update(names)
    # VellumTracing.cmake declares the interface; VellumMirror.cmake links it
    # into the generated mirror targets in a separate file.
    if cmake.get("vellum-tracing"):
        cmake.setdefault("__mirror__", set()).update(cmake["vellum-tracing"])
    return in_file, includes, cmake


def visible_defines(path: str, in_file: dict[str, set[str]],
                    includes: dict[str, set[tuple[str, str]]]) -> set[str]:
    """The #define names a source sees: its own and those of every tracked header it reaches by #include.

    Quoted includes resolve relative to the including file first. A suffix
    fallback is accepted only when it is unique; ambiguous headers are not
    credited. A header nothing includes is not visible to the source.
    """
    headers = [p for p in in_file if Path(p).suffix.lower() in HEADER_SUFFIXES]
    seen, queue, names = {path}, [path], set()
    while queue:
        current = queue.pop()
        names |= in_file.get(current, set())
        for delimiter, include in includes.get(current, set()):
            candidates = []
            if delimiter == '"':
                relative = str(Path(current).parent / include)
                if relative in headers:
                    candidates = [relative]
            if not candidates and include in headers:
                candidates = [include]
            if not candidates:
                suffix = [header for header in headers if header.endswith("/" + include)]
                if len(suffix) == 1:
                    candidates = suffix
            for header in candidates:
                if header not in seen:
                    seen.add(header)
                    queue.append(header)
    return names


def defined_names(repo: Path, files: list[str], respellings: dict[str, str]) -> set[str]:
    """Every name defined anywhere, with no regard to which file sees it (the never-defined check)."""
    in_file, _, cmake = native_definitions(repo, files)
    defined = set().union(*cmake.values()) if cmake else set()
    for names in in_file.values():
        defined |= names
    defined.update(vellum for pulp, vellum in respellings.items() if pulp in closure_definition_names(repo))
    return defined


def undefined_tested(repo: Path, respellings: dict[str, str],
                     never_defined: dict[str, str] | None = None) -> dict[str, set[str]]:
    """VELLUM_* name -> the framework/ files that test it where nothing defines it for them."""
    files = tracked(repo)
    tested = tested_names(repo, files)
    in_file, includes, cmake = native_definitions(repo, files)
    targets_for_path = source_targets(repo, files)
    scopes, _ = fp.scopes(repo, set())
    targets = ledger_targets(repo)
    closures = closure_definitions(repo)
    recorded = recorded_platforms(repo)
    vellum_to_pulp = {vellum: pulp for pulp, vellum in respellings.items()}
    accepted = set(never_defined or {})

    def defined_for(name: str, path: str) -> bool:
        visible_cmake = set(cmake.get("*", ()))
        visible_cmake.update(name for target in targets_for_path.get(path, ())
                             for name in cmake.get(target, ()))
        if targets_for_path.get(path):
            visible_cmake.update(cmake.get("__mirror__", ()))
        if name in visible_cmake or name in visible_defines(path, in_file, includes):
            return True
        pulp = vellum_to_pulp.get(name)
        if pulp is None or not targets.get(path):
            return False
        judged = (scopes.get(path) or frozenset({REFERENCE_PLATFORM})) & recorded
        # A platform with no landed record is not judged: nothing says what it defines yet.
        return all(any(pulp in closures.get((platform, target), ()) for target in targets[path])
                   for platform in judged)

    missing: dict[str, set[str]] = {}
    for name, paths in tested.items():
        if name in accepted:
            continue
        bad = {path for path in paths if not defined_for(name, path)}
        if bad:
            missing[name] = bad
    return missing


CMAKE_FALSE = {"", "0", "OFF", "NO", "N", "FALSE", "IGNORE", "NOTFOUND"}


def cmake_false(value: object) -> bool:
    text = str(value).strip().upper()
    return text in CMAKE_FALSE or text.endswith("-NOTFOUND")


def never_defined_violations(repo: Path, never_defined: dict[str, str],
                             respellings: dict[str, str]) -> list[str]:
    """Each way a switch listed as never defined is in fact defined or turned on."""
    problems = []
    files = tracked(repo)
    defined = defined_names(repo, files, respellings)
    for vellum in sorted(never_defined):
        pulp = "PULP_" + vellum.removeprefix("VELLUM_")
        if vellum in defined:
            problems.append(f"{vellum} is listed as never defined but the tree defines it")
        for platform, manifests in selected_closures(repo).items():
            for manifest in manifests:
                closure = read_json(repo, manifest, "closure manifest")
                if not isinstance(closure, dict):
                    raise ClosureInputError(f"closure manifest {manifest} is not an object")
                where = manifest
                options = (closure.get("configure") or {}).get("options") or {}
                for name in (pulp, vellum):
                    if isinstance(options, dict) and name in options and not cmake_false(options[name]):
                        problems.append(f"{where}: option {name}={options[name]} turns on a never-defined switch")
                entries = list(closure.get("compile_definitions") or [])
                for target in closure.get("targets") or []:
                    if isinstance(target, dict):
                        entries += list(target.get("compile_definitions") or [])
                for entry in entries:
                    if str(entry).partition("=")[0] in (pulp, vellum):
                        problems.append(f"{where}: compile definition {entry} defines a never-defined switch")
    return problems


class RespelledDefinitionsTest(unittest.TestCase):
    def test_each_respelling_is_added_with_the_same_value(self) -> None:
        self.assertEqual(mp.with_respelled_definitions(["PULP_HAS_SKIA=1", "OTHER=2", "PULP_HAS_DAWN"]),
                         ["OTHER=2", "PULP_HAS_DAWN", "PULP_HAS_SKIA=1", "VELLUM_HAS_DAWN", "VELLUM_HAS_SKIA=1"])
        self.assertEqual(mp.with_respelled_definitions(["PULP_HAS_SKIA_EXTRA=1"]), ["PULP_HAS_SKIA_EXTRA=1"])
        self.assertEqual(mp.with_respelled_definitions([]), [])

    def test_dawn_host_ownership_is_preserved(self) -> None:
        self.assertIn("VELLUM_DAWN_PROCS_HOST_OWNED=1",
                      mp.with_respelled_definitions(["PULP_DAWN_PROCS_HOST_OWNED=1"]))

    def test_a_release_definition_wins_over_the_recorded_value(self) -> None:
        for recorded in ("PULP_BRIDGE_EXEC_ENABLED=1", "PULP_BRIDGE_EXEC_ENABLED=0", "PULP_BRIDGE_EXEC_ENABLED"):
            self.assertEqual(mp.with_respelled_definitions([recorded, "OTHER=2"]),
                             ["OTHER=2", "PULP_BRIDGE_EXEC_ENABLED=0"])

    def test_every_platform_compiles_with_the_release_definitions(self) -> None:
        recorded: dict[str, set[str]] = {}
        for platform, closure in loaded_closures(REPO):
            for row in (closure, *closure["targets"]):
                definitions = row.get("compile_definitions", [])
                compiled = mp.with_respelled_definitions(definitions)
                for name, value in mp.RELEASE_DEFINITIONS.items():
                    given = {entry for entry in definitions if entry.partition("=")[0] == name}
                    self.assertEqual({entry for entry in compiled if entry.partition("=")[0] == name},
                                     {f"{name}={value}"} if given else set(), platform)
                    if given:
                        recorded.setdefault(platform, set()).update(given)
        self.assertEqual(set(recorded), recorded_platforms(REPO))
        # The records themselves say 1, so the equality above proves the override.
        self.assertIn("PULP_BRIDGE_EXEC_ENABLED=1", recorded["macos-arm64"])

    def test_every_respelling_maps_a_pulp_name_to_its_vellum_name(self) -> None:
        for pulp, vellum in mp.DEFINITION_RESPELLINGS.items():
            self.assertTrue(pulp.startswith("PULP_"), pulp)
            self.assertEqual(vellum, "VELLUM_" + pulp.removeprefix("PULP_"))


class TestedMacrosAreDefinedTest(unittest.TestCase):
    def test_every_tested_vellum_macro_in_framework_is_defined(self) -> None:
        missing = undefined_tested(REPO, mp.DEFINITION_RESPELLINGS, mp.NEVER_DEFINED_SWITCHES)
        self.assertEqual({name: sorted(paths) for name, paths in missing.items()}, {},
                         "framework/ tests VELLUM_* macros nothing defines; the code under them is compiled out")

    def test_the_scan_sees_the_tree(self) -> None:
        # Control on the same instrument: the tree really holds tested names
        # (log.hpp tests VELLUM_RUNTIME_LOG_SHARED_STATE), so an empty result
        # above is not an empty scan.
        tested = tested_names(REPO, tracked(REPO))
        self.assertIn("VELLUM_RUNTIME_LOG_SHARED_STATE", tested)

    def test_every_never_defined_switch_is_off_in_every_record(self) -> None:
        self.assertEqual(never_defined_violations(REPO, mp.NEVER_DEFINED_SWITCHES, mp.DEFINITION_RESPELLINGS), [])

    def test_the_selected_closures_cover_the_recorded_platforms(self) -> None:
        # Control: the real build records the reference platform and the landed platforms,
        # and every manifest it names is read.
        selected = selected_closures(REPO)
        self.assertEqual(set(selected), {REFERENCE_PLATFORM, "linux-arm64", "linux-x64", "windows-arm64", "windows-x64",
                                         "ios-device-arm64", "ios-simulator-arm64", "android-arm64-v8a",
                                         "android-x86_64"})
        self.assertTrue(all(selected.values()))
        self.assertTrue(closure_definitions(REPO))

    def test_the_record_scan_sees_the_option(self) -> None:
        # Control: the records really carry PULP_BENCHMARK as an option, so the
        # empty result above is the option being OFF, not an option never read.
        options = json.loads(read_confined(REPO, "provenance/framework/platforms/linux-x64/view-core.json",
                                           "view-core closure"))["configure"]["options"]
        self.assertIn("PULP_BENCHMARK", options)

    def test_each_never_defined_switch_has_a_reason(self) -> None:
        for name, reason in mp.NEVER_DEFINED_SWITCHES.items():
            self.assertTrue(name.startswith("VELLUM_"), name)
            self.assertTrue(reason.strip() and "\n" not in reason, name)


class PlantedTreeTest(unittest.TestCase):
    """The check on a small planted repository, so each source of a definition is proved to count."""

    def plant(self, files: dict[str, str]) -> Path:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        directory = Path(scratch.name)
        for path, text in files.items():
            (directory / path).parent.mkdir(parents=True, exist_ok=True)
            (directory / path).write_text(text)
        subprocess.run(["git", "init", "-q", str(directory)], check=True)
        subprocess.run(["git", "-C", str(directory), "add", "-A"], check=True)
        return directory

    SOURCE = "#include \"b.hpp\"\n#ifdef VELLUM_HAS_SKIA\nint a;\n#endif\n#if defined(VELLUM_FEATURE) && \\\n  VELLUM_OTHER\n#endif\n"

    def test_an_undefined_tested_macro_is_reported(self) -> None:
        repo = self.plant({"framework/core/a.cpp": self.SOURCE})
        self.assertEqual(sorted(undefined_tested(repo, {})), ["VELLUM_FEATURE", "VELLUM_HAS_SKIA", "VELLUM_OTHER"])

    COMMIT = "a" * 40

    def ledger(self, path: str, target: str, platforms: list[str] | None = None) -> str:
        entry = {"framework_path": path, "change": "added", "target": target, "origin": "pulp",
                 "pulp_path": path.removeprefix("framework/"), "pulp_commits": [self.COMMIT],
                 "framework_blob": "b" * 40, "reason": "port"}
        if platforms:
            entry["platforms"] = platforms
        return json.dumps({"schema": fp.SCHEMA, "rows": [entry]})

    @staticmethod
    def closure(name: str, *definitions: str, unit: tuple[str, ...] = ()) -> str:
        return json.dumps({"compile_definitions": list(unit),
                           "targets": [{"name": name, "compile_definitions": list(definitions)}]})

    @staticmethod
    def records(by_platform: dict[str, dict[str, str]]) -> dict[str, str]:
        """Files for the receipt (macos-arm64) and the platform records the build selects, each manifest named by its record."""
        files: dict[str, str] = {}
        platforms: dict[str, str] = {}
        for platform, manifests in by_platform.items():
            units = []
            for name, text in manifests.items():
                directory = "provenance/mirror/closures/x" if platform == "macos-arm64" else f"provenance/framework/platforms/{platform}"
                files[f"{directory}/{name}"] = text
                units.append({"name": name, "closure_manifest": f"{directory}/{name}"})
            if platform == "macos-arm64":
                files["provenance/mirror/receipts/r.json"] = json.dumps({"units": units})
                files[RECEIPT_INDEX] = json.dumps({"receipts": ["provenance/mirror/receipts/r.json"]})
            else:
                record = f"provenance/framework/platforms/{platform}/record.json"
                files[record] = json.dumps({"units": units})
                platforms[platform] = record
        if platforms:
            files[PLATFORM_INDEX] = json.dumps({"platforms": platforms})
        return files

    SKIA = {"PULP_HAS_SKIA": "VELLUM_HAS_SKIA"}
    SKIA_ONLY = "#ifdef VELLUM_HAS_SKIA\nint a;\n#endif\n"
    A_ROW = ("framework/core/a.cpp", "pulp-a")

    def test_each_kind_of_definition_counts(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": self.SOURCE,
            "framework/core/b.hpp": "#define VELLUM_FEATURE 1\n",
            "framework/core/c.hpp": "",
            "CMakeLists.txt": "target_sources(t PRIVATE framework/core/a.cpp)\n"
            "target_compile_definitions(t PUBLIC\n    VELLUM_OTHER=1)\n",
            fp.LEDGER: self.ledger(*self.A_ROW),
            **self.records({"macos-arm64": {"a.json": self.closure("pulp-a", "PULP_HAS_SKIA=1")}}),
        })
        self.assertEqual(undefined_tested(repo, self.SKIA), {})
        # Without the respelling the closure's Pulp definition defines nothing Vellum tests.
        self.assertEqual(sorted(undefined_tested(repo, {})), ["VELLUM_HAS_SKIA"])

    def test_a_row_that_lives_only_in_ports_d_still_names_its_target(self) -> None:
        # ports_ledger_merge.py --merge moves a branch's rows out of ports.json into ports.d/.
        path, target = self.A_ROW
        row = json.loads(self.ledger(*self.A_ROW))["rows"][0]
        repo = self.plant({
            "framework/core/a.cpp": self.SKIA_ONLY,
            fp.LEDGER: json.dumps({"schema": fp.SCHEMA, "rows": []}),
            f"{fp.ROW_DIR}/{fp.row_file_name(path, 1)}": json.dumps(row),
            **self.records({"macos-arm64": {"a.json": self.closure(target, "PULP_HAS_SKIA=1")}}),
        })
        self.assertEqual(ledger_targets(repo), {path: {target}})
        self.assertEqual(undefined_tested(repo, self.SKIA), {})
        # Control on the same instrument: without the row file nothing maps the path to the target.
        (repo / fp.ROW_DIR / fp.row_file_name(path, 1)).unlink()
        self.assertEqual(ledger_targets(repo), {})

    def test_a_unit_definition_does_not_reach_the_static_targets(self) -> None:
        # The build applies a unit's definitions to the unit library's consumers
        # (VellumMirror.cmake), not to the static targets the unit holds.
        repo = self.plant({
            "framework/core/a.cpp": self.SKIA_ONLY, fp.LEDGER: self.ledger(*self.A_ROW),
            **self.records({"macos-arm64": {"a.json": self.closure("pulp-a", unit=("PULP_HAS_SKIA=1",))}}),
        })
        self.assertEqual(undefined_tested(repo, self.SKIA), {"VELLUM_HAS_SKIA": {"framework/core/a.cpp"}})
        # Control on the same tree: the same definition on the target itself counts.
        repo = self.plant({
            "framework/core/a.cpp": self.SKIA_ONLY, fp.LEDGER: self.ledger(*self.A_ROW),
            **self.records({"macos-arm64": {"a.json": self.closure("pulp-a", "PULP_HAS_SKIA=1")}}),
        })
        self.assertEqual(undefined_tested(repo, self.SKIA), {})

    def test_a_definition_for_another_target_does_not_count(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": self.SKIA_ONLY, fp.LEDGER: self.ledger(*self.A_ROW),
            **self.records({"macos-arm64": {"a.json": self.closure("pulp-other", "PULP_HAS_SKIA=1")}}),
        })
        self.assertEqual(undefined_tested(repo, self.SKIA), {"VELLUM_HAS_SKIA": {"framework/core/a.cpp"}})

    def test_a_definition_on_another_platform_does_not_count(self) -> None:
        # The file is also compiled on Linux, whose record never defines the name.
        repo = self.plant({
            "framework/core/a.cpp": self.SKIA_ONLY,
            fp.LEDGER: self.ledger(*self.A_ROW, ["macos-arm64", "linux-x64"]),
            **self.records({"macos-arm64": {"a.json": self.closure("pulp-a", "PULP_HAS_SKIA=1")},
                           "linux-x64": {"a.json": self.closure("pulp-a", "OTHER=1")}}),
        })
        self.assertEqual(undefined_tested(repo, self.SKIA), {"VELLUM_HAS_SKIA": {"framework/core/a.cpp"}})
        # Control on the same tree: with Linux defining it too, the file passes.
        (repo / "provenance/framework/platforms/linux-x64/a.json").write_text(
            self.closure("pulp-a", "PULP_HAS_SKIA=1"))
        self.assertEqual(undefined_tested(repo, self.SKIA), {})

    def test_a_file_with_no_ledger_row_takes_no_closure_definition(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": self.SKIA_ONLY,
            **self.records({"macos-arm64": {"a.json": self.closure("pulp-a", "PULP_HAS_SKIA=1")}}),
        })
        self.assertEqual(undefined_tested(repo, self.SKIA), {"VELLUM_HAS_SKIA": {"framework/core/a.cpp"}})

    def test_a_define_in_another_source_file_does_not_count(self) -> None:
        repo = self.plant({"framework/core/a.cpp": "#ifdef VELLUM_FEATURE\n#endif\n",
                           "framework/core/other.cpp": "#define VELLUM_FEATURE 1\n"})
        self.assertEqual(undefined_tested(repo, {}), {"VELLUM_FEATURE": {"framework/core/a.cpp"}})
        # Controls: the same define counts in the file itself and in a header.
        (repo / "framework/core/a.cpp").write_text("#define VELLUM_FEATURE 1\n#ifdef VELLUM_FEATURE\n#endif\n")
        self.assertEqual(undefined_tested(repo, {}), {})
        (repo / "framework/core/other.cpp").rename(repo / "framework/core/other.hpp")
        (repo / "framework/core/a.cpp").write_text('#include "other.hpp"\n#ifdef VELLUM_FEATURE\n#endif\n')
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        self.assertEqual(undefined_tested(repo, {}), {})

    def test_a_name_outside_a_definition_call_does_not_count(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": "#ifdef VELLUM_FEATURE\n#endif\n",
            "CMakeLists.txt": "set(VELLUM_FEATURE ON)\nmessage(VELLUM_FEATURE)\n",
            "framework/core/c.cpp": "// #define VELLUM_FEATURE 1 is not a definition\nint VELLUM_FEATURE_x;\n",
        })
        self.assertEqual(sorted(undefined_tested(repo, {})), ["VELLUM_FEATURE"])

    def test_a_header_nothing_includes_does_not_count(self) -> None:
        repo = self.plant({"framework/core/a.cpp": "#ifdef VELLUM_FEATURE\n#endif\n",
                           "framework/core/unused.hpp": "#define VELLUM_FEATURE 1\n"})
        self.assertEqual(undefined_tested(repo, {}), {"VELLUM_FEATURE": {"framework/core/a.cpp"}})
        # Control on the same tree: once the source includes it, the define counts, also through a second header.
        (repo / "framework/core/a.cpp").write_text('#include "mid.hpp"\n#ifdef VELLUM_FEATURE\n#endif\n')
        (repo / "framework/core/mid.hpp").write_text('#include <core/unused.hpp>\n')
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        self.assertEqual(undefined_tested(repo, {}), {})

    def test_a_cmake_value_reference_does_not_define_a_macro(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": "#ifdef VELLUM_RUNTIME_IDENTITY_TAG\n#endif\n",
            "CMakeLists.txt": "target_sources(t PRIVATE framework/core/a.cpp)\n"
            "target_compile_definitions(t PRIVATE\n    Observer=Observer_${VELLUM_RUNTIME_IDENTITY_TAG})\n",
        })
        self.assertEqual(sorted(undefined_tested(repo, {})), ["VELLUM_RUNTIME_IDENTITY_TAG"])
        # Controls: the same name as a definition, bare or with -D and a value, counts.
        (repo / "CMakeLists.txt").write_text(
            "target_sources(t PRIVATE framework/core/a.cpp)\n"
            "target_compile_definitions(t PRIVATE -DVELLUM_RUNTIME_IDENTITY_TAG=1)\n")
        self.assertEqual(undefined_tested(repo, {}), {})

    def test_a_cmake_definition_for_another_target_does_not_count(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": "#ifdef VELLUM_FEATURE\n#endif\n",
            "CMakeLists.txt": "target_sources(t PRIVATE framework/core/a.cpp)\n"
            "target_compile_definitions(other PRIVATE VELLUM_FEATURE=1)\n",
        })
        self.assertEqual(undefined_tested(repo, {}), {"VELLUM_FEATURE": {"framework/core/a.cpp"}})
        (repo / "CMakeLists.txt").write_text(
            "target_sources(t PRIVATE framework/core/a.cpp)\n"
            "target_compile_definitions(t PRIVATE VELLUM_FEATURE=1)\n")
        self.assertEqual(undefined_tested(repo, {}), {})

    def test_a_commented_cmake_definition_does_not_count(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": "#ifdef VELLUM_FEATURE\n#endif\n",
            "CMakeLists.txt": "target_sources(t PRIVATE framework/core/a.cpp)\n"
            "# target_compile_definitions(t PRIVATE VELLUM_FEATURE=1)\n",
        })
        self.assertEqual(undefined_tested(repo, {}), {"VELLUM_FEATURE": {"framework/core/a.cpp"}})

    def test_a_quoted_cmake_command_does_not_count(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": "#ifdef VELLUM_FEATURE\n#endif\n",
            "CMakeLists.txt": "target_sources(t PRIVATE framework/core/a.cpp)\n"
            'message("target_compile_definitions(t PRIVATE VELLUM_FEATURE=1)")\n',
        })
        self.assertEqual(undefined_tested(repo, {}), {"VELLUM_FEATURE": {"framework/core/a.cpp"}})

    def test_a_same_suffix_header_is_not_credited_when_ambiguous(self) -> None:
        repo = self.plant({
            "framework/a.cpp": '#include "shared.hpp"\n#ifdef VELLUM_FEATURE\n#endif\n',
            "framework/core/shared.hpp": "#define VELLUM_FEATURE 1\n",
            "framework/other/shared.hpp": "#define VELLUM_FEATURE 1\n",
        })
        self.assertEqual(undefined_tested(repo, {}), {"VELLUM_FEATURE": {"framework/a.cpp"}})
        (repo / "framework/a.cpp").write_text(
            '#include "core/shared.hpp"\n#ifdef VELLUM_FEATURE\n#endif\n')
        self.assertEqual(undefined_tested(repo, {}), {})

    def test_a_split_conditional_macro_is_scanned_after_splicing(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": "#if defined(VELLUM_\\\nFEATURE)\n#endif\n",
        })
        self.assertEqual(tested_names(repo, tracked(repo)),
                         {"VELLUM_FEATURE": {"framework/core/a.cpp"}})
        self.assertEqual(undefined_tested(repo, {}), {"VELLUM_FEATURE": {"framework/core/a.cpp"}})

    def test_a_missing_selected_manifest_fails(self) -> None:
        files = {"framework/core/a.cpp": self.SKIA_ONLY, fp.LEDGER: self.ledger(*self.A_ROW),
                 **self.records({"macos-arm64": {"a.json": self.closure("pulp-a", "PULP_HAS_SKIA=1")},
                                 "linux-x64": {"a.json": self.closure("pulp-a", "PULP_HAS_SKIA=1")}})}
        repo = self.plant(files)
        self.assertEqual(undefined_tested(repo, self.SKIA), {})
        (repo / "provenance/framework/platforms/linux-x64/a.json").unlink()
        with self.assertRaises(ClosureInputError):
            undefined_tested(repo, self.SKIA)
        # A malformed manifest fails the same way.
        (repo / "provenance/framework/platforms/linux-x64/a.json").write_text("{not json")
        with self.assertRaises(ClosureInputError):
            undefined_tested(repo, self.SKIA)
        with self.assertRaises(ClosureInputError):
            never_defined_violations(repo, self.NEVER, {})

    def test_a_manifest_the_build_does_not_load_is_not_credited(self) -> None:
        files = {"framework/core/a.cpp": self.SKIA_ONLY, fp.LEDGER: self.ledger(*self.A_ROW),
                 **self.records({"macos-arm64": {"a.json": self.closure("pulp-a", "OTHER=1")}}),
                 "provenance/mirror/closures/x/stale.json": self.closure("pulp-a", "PULP_HAS_SKIA=1")}
        repo = self.plant(files)
        self.assertEqual(undefined_tested(repo, self.SKIA), {"VELLUM_HAS_SKIA": {"framework/core/a.cpp"}})

    def test_a_recorded_platform_is_judged_even_when_its_manifest_is_gone(self) -> None:
        # The recorded set comes from the platform index, not from manifests that parse.
        repo = self.plant({"framework/core/a.cpp": self.SKIA_ONLY,
                           fp.LEDGER: self.ledger(*self.A_ROW, ["linux-x64"]),
                           **self.records({"linux-x64": {"a.json": self.closure("pulp-a", "PULP_HAS_SKIA=1")}})})
        self.assertEqual(recorded_platforms(repo), {"linux-x64"})
        (repo / "provenance/framework/platforms/linux-x64/a.json").unlink()
        with self.assertRaises(ClosureInputError):
            undefined_tested(repo, self.SKIA)

    def test_an_indexed_path_outside_the_repository_is_refused(self) -> None:
        files = {"framework/core/a.cpp": self.SKIA_ONLY, fp.LEDGER: self.ledger(*self.A_ROW, ["linux-x64"]),
                 **self.records({"linux-x64": {"a.json": self.closure("pulp-a", "PULP_HAS_SKIA=1")}})}
        repo = self.plant(files)
        # Control: a good relative path is read and credited.
        self.assertEqual(undefined_tested(repo, self.SKIA), {})
        scratch = tempfile.TemporaryDirectory(dir=repo.parent)
        self.addCleanup(scratch.cleanup)
        outside = Path(scratch.name)
        (outside / "a.json").write_text(self.closure("pulp-a", "PULP_HAS_SKIA=1"))
        (outside / "record.json").write_text(json.dumps({"units": [
            {"name": "a.json", "closure_manifest": "provenance/framework/platforms/linux-x64/a.json"}]}))
        platform_dir = "provenance/framework/platforms/linux-x64"
        record = repo / platform_dir / "record.json"
        (repo / platform_dir / "link.json").symlink_to(outside / "a.json")
        for manifest in (str(outside / "a.json"), f"../{outside.name}/a.json",
                         f"{platform_dir}/../../../../../{outside.name}/a.json", f"{platform_dir}/link.json"):
            record.write_text(json.dumps({"units": [{"name": "a.json", "closure_manifest": manifest}]}))
            with self.subTest(manifest=manifest), self.assertRaises(ClosureInputError):
                undefined_tested(repo, self.SKIA)
        # The platform record and receipt paths an index names are confined the same way.
        index = repo / PLATFORM_INDEX
        for record_path in (str(outside / "record.json"), f"../{outside.name}/record.json"):
            index.write_text(json.dumps({"platforms": {"linux-x64": record_path}}))
            with self.subTest(record=record_path), self.assertRaises(ClosureInputError):
                undefined_tested(repo, self.SKIA)
        index.write_text(json.dumps({"platforms": {}}))
        receipts = repo / RECEIPT_INDEX
        receipts.parent.mkdir(parents=True, exist_ok=True)
        receipts.write_text(json.dumps({"receipts": [str(outside / "record.json")]}))
        with self.assertRaises(ClosureInputError):
            undefined_tested(repo, self.SKIA)

    def test_a_checkout_input_that_is_a_symlink_outside_the_repository_is_refused(self) -> None:
        # Every checkout read goes through confined(): a tracked path that is a symlink
        # leaving the repository must raise, whichever scanner reads it.
        row = ("framework/core/a.cpp", "pulp-a")
        base = {"framework/core/a.cpp": self.SKIA_ONLY, fp.LEDGER: self.ledger(*row),
                "framework/core/CMakeLists.txt": "target_compile_definitions(pulp-a PRIVATE VELLUM_HAS_SKIA)\n",
                **self.records({"macos-arm64": {"a.json": self.closure("pulp-a", "PULP_HAS_SKIA=1")}})}
        for victim in ("framework/core/a.cpp", "framework/core/CMakeLists.txt", fp.LEDGER):
            with self.subTest(victim=victim):
                repo = self.plant(base)
                # Positive control: the normal file is read and the scan completes.
                undefined_tested(repo, self.SKIA)
                outside = Path(tempfile.mkdtemp(dir=repo.parent))
                self.addCleanup(shutil.rmtree, outside, True)
                (outside / "target").write_text((repo / victim).read_text())
                (repo / victim).unlink()
                (repo / victim).symlink_to(outside / "target")
                subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
                with self.assertRaises(ClosureInputError):
                    undefined_tested(repo, self.SKIA)

    def test_read_confined_reads_a_normal_file_and_refuses_a_symlink_out(self) -> None:
        repo = self.plant({"a.txt": "hello"})
        self.assertEqual(read_confined(repo, "a.txt", "input"), "hello")
        outside = Path(tempfile.mkdtemp(dir=repo.parent))
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "t").write_text("x")
        (repo / "link").symlink_to(outside / "t")
        with self.assertRaises(ClosureInputError):
            read_confined(repo, "link", "input")

    NEVER = {"VELLUM_BENCH": "test switch"}

    def record(self, options: dict[str, str], definitions: list[str] | None = None) -> str:
        return json.dumps({"configure": {"options": options}, "compile_definitions": definitions or [],
                           "targets": []})

    def test_a_listed_switch_is_accepted_but_an_unlisted_one_is_not(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": "#ifdef VELLUM_BENCH\n#endif\n#ifdef VELLUM_STRAY\n#endif\n",
            **self.records({"linux-x64": {"a.json": self.record({"PULP_BENCH": "OFF"})}}),
        })
        self.assertEqual(sorted(undefined_tested(repo, {}, self.NEVER)), ["VELLUM_STRAY"])
        self.assertEqual(never_defined_violations(repo, self.NEVER, {}), [])

    def test_a_record_that_turns_a_listed_switch_on_fails(self) -> None:
        repo = self.plant({
            **self.records({"linux-x64": {"a.json": self.record({"PULP_BENCH": "OFF"})},
                           "windows-x64": {"a.json": self.record({"PULP_BENCH": "ON"})},
                           "macos-arm64": {"a.json": self.record({}, ["VELLUM_BENCH=1"])}}),
        })
        problems = never_defined_violations(repo, self.NEVER, {})
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("windows-x64/a.json: option PULP_BENCH=ON", problems[0] + problems[1])
        self.assertIn("compile definition VELLUM_BENCH=1", problems[0] + problems[1])

    def test_a_listed_switch_the_tree_defines_fails(self) -> None:
        repo = self.plant({"framework/core/b.hpp": "#define VELLUM_BENCH 1\n"})
        self.assertEqual(never_defined_violations(repo, self.NEVER, {}),
                         ["VELLUM_BENCH is listed as never defined but the tree defines it"])


if __name__ == "__main__":
    unittest.main()
