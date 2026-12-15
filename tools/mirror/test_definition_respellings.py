#!/usr/bin/env python3
"""Every VELLUM_* macro a framework/ conditional tests has a definition somewhere in the build.

A framework file ported from Pulp with its build switches respelled tests a
VELLUM_* name. When nothing defines that name the code under it is
preprocessed away without an error, so the file still compiles and the feature
is silently gone. This test reads the tracked tree and refuses any VELLUM_*
name tested by `#if`, `#ifdef`, `#ifndef` or `#elif` under framework/ that is
not defined by one of:

- a `#define` in a tracked C, C++ or Objective-C file;
- a compile definition in a tracked CMake file;
- mirror_package.DEFINITION_RESPELLINGS, for a Pulp name a landed closure
  manifest defines (the mirror build defines both spellings from that entry).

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
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))

import mirror_package as mp  # noqa: E402

C_FAMILY = {".c", ".cc", ".cpp", ".cxx", ".m", ".mm", ".h", ".hh", ".hpp", ".hxx", ".inl", ".ipp"}
VELLUM_NAME = re.compile(r"\bVELLUM_[A-Z0-9_]+\b")
CONDITIONAL = re.compile(r"^\s*#\s*(?:if|ifdef|ifndef|elif|elifdef|elifndef)\b(.*)$")
DEFINE = re.compile(r"^\s*#\s*define\s+(VELLUM_[A-Z0-9_]+)\b")
CMAKE_DEFINITION_CALL = re.compile(r"\b(?:target_compile_definitions|add_compile_definitions|add_definitions)\s*\(",
                                   re.IGNORECASE)
CLOSURE_ROOTS = ("provenance/mirror/closures", "provenance/framework/platforms")


def tracked(repo: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [path for path in out.decode().split("\0") if path]


def logical_lines(text: str) -> list[str]:
    """Source lines with backslash continuations joined."""
    return text.replace("\\\r\n", " ").replace("\\\n", " ").splitlines()


def tested_names(repo: Path, files: list[str]) -> dict[str, set[str]]:
    """VELLUM_* name -> the framework/ files whose conditionals test it."""
    tested: dict[str, set[str]] = {}
    for path in files:
        if not path.startswith("framework/") or Path(path).suffix.lower() not in C_FAMILY:
            continue
        text = (repo / path).read_text(encoding="utf-8", errors="replace")
        for line in logical_lines(text):
            match = CONDITIONAL.match(line)
            if match:
                for name in VELLUM_NAME.findall(match.group(1).split("//", 1)[0]):
                    tested.setdefault(name, set()).add(path)
    return tested


def cmake_definition_args(text: str) -> list[str]:
    """The argument text of every compile-definition call in a CMake file."""
    args = []
    for match in CMAKE_DEFINITION_CALL.finditer(text):
        depth, index = 1, match.end()
        while index < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[index], 0)
            index += 1
        args.append(text[match.end():index - 1])
    return args


def closure_definition_names(repo: Path) -> set[str]:
    names: set[str] = set()
    for root in CLOSURE_ROOTS:
        for manifest in sorted((repo / root).rglob("*.json")):
            try:
                closure = json.loads(manifest.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(closure, dict):
                continue
            entries = list(closure.get("compile_definitions") or [])
            for target in closure.get("targets") or []:
                if isinstance(target, dict):
                    entries += list(target.get("compile_definitions") or [])
            names.update(str(entry).partition("=")[0] for entry in entries)
    return names


def defined_names(repo: Path, files: list[str], respellings: dict[str, str]) -> set[str]:
    defined: set[str] = set()
    for path in files:
        suffix = Path(path).suffix.lower()
        name = Path(path).name
        if suffix in C_FAMILY:
            text = (repo / path).read_text(encoding="utf-8", errors="replace")
            defined.update(m.group(1) for line in logical_lines(text) if (m := DEFINE.match(line)))
        elif suffix == ".cmake" or name == "CMakeLists.txt":
            text = (repo / path).read_text(encoding="utf-8", errors="replace")
            for args in cmake_definition_args(text):
                defined.update(re.findall(r"(?:-D)?\b(VELLUM_[A-Z0-9_]+)\b", args))
    closure_names = closure_definition_names(repo)
    defined.update(vellum for pulp, vellum in respellings.items() if pulp in closure_names)
    return defined


def undefined_tested(repo: Path, respellings: dict[str, str],
                     never_defined: dict[str, str] | None = None) -> dict[str, set[str]]:
    files = tracked(repo)
    tested = tested_names(repo, files)
    defined = defined_names(repo, files, respellings)
    accepted = set(never_defined or {})
    return {name: paths for name, paths in tested.items() if name not in defined and name not in accepted}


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
        for root in CLOSURE_ROOTS:
            for manifest in sorted((repo / root).rglob("*.json")):
                try:
                    closure = json.loads(manifest.read_text())
                except (OSError, ValueError):
                    continue
                if not isinstance(closure, dict):
                    continue
                where = manifest.relative_to(repo)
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

    def test_the_record_scan_sees_the_option(self) -> None:
        # Control: the records really carry PULP_BENCHMARK as an option, so the
        # empty result above is the option being OFF, not an option never read.
        options = json.loads((REPO / "provenance/framework/platforms/linux-x64/view-core.json")
                             .read_text())["configure"]["options"]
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

    SOURCE = "#ifdef VELLUM_HAS_SKIA\nint a;\n#endif\n#if defined(VELLUM_FEATURE) && \\\n  VELLUM_OTHER\n#endif\n"

    def test_an_undefined_tested_macro_is_reported(self) -> None:
        repo = self.plant({"framework/core/a.cpp": self.SOURCE})
        self.assertEqual(sorted(undefined_tested(repo, {})), ["VELLUM_FEATURE", "VELLUM_HAS_SKIA", "VELLUM_OTHER"])

    def test_each_kind_of_definition_counts(self) -> None:
        closure = {"compile_definitions": [], "targets": [{"compile_definitions": ["PULP_HAS_SKIA=1"]}]}
        repo = self.plant({
            "framework/core/a.cpp": self.SOURCE,
            "framework/core/b.hpp": "#define VELLUM_FEATURE 1\n",
            "CMakeLists.txt": "target_compile_definitions(t PUBLIC\n    VELLUM_OTHER=1)\n",
            "provenance/framework/platforms/linux-x64/canvas.json": json.dumps(closure),
        })
        self.assertEqual(undefined_tested(repo, {"PULP_HAS_SKIA": "VELLUM_HAS_SKIA"}), {})
        # Without the respelling the closure's Pulp definition defines nothing Vellum tests.
        self.assertEqual(sorted(undefined_tested(repo, {})), ["VELLUM_HAS_SKIA"])

    def test_a_name_outside_a_definition_call_does_not_count(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": "#ifdef VELLUM_FEATURE\n#endif\n",
            "CMakeLists.txt": "set(VELLUM_FEATURE ON)\nmessage(VELLUM_FEATURE)\n",
            "framework/core/c.cpp": "// #define VELLUM_FEATURE 1 is not a definition\nint VELLUM_FEATURE_x;\n",
        })
        self.assertEqual(sorted(undefined_tested(repo, {})), ["VELLUM_FEATURE"])

    NEVER = {"VELLUM_BENCH": "test switch"}

    def record(self, options: dict[str, str], definitions: list[str] | None = None) -> str:
        return json.dumps({"configure": {"options": options}, "compile_definitions": definitions or [],
                           "targets": []})

    def test_a_listed_switch_is_accepted_but_an_unlisted_one_is_not(self) -> None:
        repo = self.plant({
            "framework/core/a.cpp": "#ifdef VELLUM_BENCH\n#endif\n#ifdef VELLUM_STRAY\n#endif\n",
            "provenance/framework/platforms/linux-x64/a.json": self.record({"PULP_BENCH": "OFF"}),
        })
        self.assertEqual(sorted(undefined_tested(repo, {}, self.NEVER)), ["VELLUM_STRAY"])
        self.assertEqual(never_defined_violations(repo, self.NEVER, {}), [])

    def test_a_record_that_turns_a_listed_switch_on_fails(self) -> None:
        repo = self.plant({
            "provenance/framework/platforms/linux-x64/a.json": self.record({"PULP_BENCH": "OFF"}),
            "provenance/framework/platforms/windows-x64/a.json": self.record({"PULP_BENCH": "ON"}),
            "provenance/mirror/closures/x/a.json": self.record({}, ["VELLUM_BENCH=1"]),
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
