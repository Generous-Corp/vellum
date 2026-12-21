#!/usr/bin/env python3
"""Every registered test carries exactly one class: pr-fast, gpu or slow.

scripts/ctest_classes.json lists the tests of each class and
cmake/VellumTestClasses.cmake turns it into ctest labels at configure time,
failing the configure for a test it does not list. This checks the file and the
test registrations without a build: every literal add_test name and every
framework test helper call must appear under exactly one class. Names a CMake
loop builds are caught by the configure step. With VELLUM_CTEST_BUILD_DIR set
it also reads a configured build tree and checks the labels ctest reports.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import sys
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "scripts" / "ctest_classes.json"
SELECTION = ROOT / "scripts" / "ctest_selection.py"
SPLIT_SAFE = ROOT / "scripts" / "ctest_split_safe.py"
CLASSES = ("pr-fast", "gpu", "slow")

ADD_TEST = re.compile(r"add_test\(\s*NAME\s+([^\s)]+)")
# Sterile consumer projects configure on their own, outside the root ctest.
STANDALONE = re.compile(r"consumer|minimal-scene|link_boundary_control|provider-conflict")
FRAMEWORK_TEST = re.compile(r"^\s*vellum_add_framework_test\(\s*([^\s)]+)", re.MULTILINE)


def load_manifest(path: Path = MANIFEST) -> dict[str, list[str]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("schema") != "vellum.ctest-classes.v1":
        raise AssertionError(f"{path}: unexpected schema {document.get('schema')!r}")
    classes = document["classes"]
    if set(classes) != set(CLASSES):
        raise AssertionError(f"{path}: classes must be exactly {CLASSES}, found {sorted(classes)}")
    return classes


def tracked_files() -> list[str]:
    return subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True,
                          check=True).stdout.splitlines()


def coverage_problems(document: dict, tracked: list[str]) -> list[str]:
    """What is wrong with a manifest's gpu-only-coverage map: an entry for each
    gpu or slow test the cheap lane does not run and for no other test, sorted,
    each with at least one sorted, unique glob that matches a tracked file."""
    spec = importlib.util.spec_from_file_location("classify_gpu_proof", ROOT / "scripts" / "classify_gpu_proof.py")
    classifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(classifier)
    classes = document["classes"]
    gpu_only = (set(classes["gpu"]) | set(classes["slow"])) - set(document.get("cheap-lane-extra", []))
    coverage = document.get("gpu-only-coverage")
    if not isinstance(coverage, dict):
        return ["the manifest has no gpu-only-coverage map"]
    problems = []
    if set(coverage) - gpu_only:
        problems.append(f"entries for tests the cheap lane runs or that do not exist: {sorted(set(coverage) - gpu_only)}")
    if gpu_only - set(coverage):
        problems.append(f"gpu-lane-only tests without an entry: {sorted(gpu_only - set(coverage))}")
    if list(coverage) != sorted(coverage):
        problems.append("entries are not sorted")
    for test, globs in coverage.items():
        if not isinstance(globs, list) or not globs:
            problems.append(f"{test}: name at least the test's own source")
            continue
        if globs != sorted(set(globs)):
            problems.append(f"{test}: globs are not sorted and unique")
        for glob in globs:
            if not isinstance(glob, str) or glob.startswith(("/", "**")) or ".." in glob.split("/"):
                problems.append(f"{test}: {glob!r} is not a repository glob")
                continue
            rule = classifier.glob_rule(glob)
            if not any(rule.fullmatch(path) for path in tracked):
                problems.append(f"{test}: {glob} matches no tracked file")
    return problems


SOURCE_SUFFIXES = (".cpp", ".cc", ".mm", ".m", ".c", ".py", ".cmake", ".sh", ".js", ".mjs")
TEST_OWNED = re.compile(r"(^|/)(tests?|framework-tests)/|(^|/)(test_[^/]*|[^/]*_test\.[a-z]+)$")
LOCAL_INCLUDE = re.compile(r'^\s*#\s*include\s+"([^"]+)"', re.MULTILINE)


def cmake_commands(text: str) -> list[tuple[str, list[str]]]:
    """(command, arguments) for each top-level call in a CMake file, comments
    removed. Quoted arguments lose their quotes; parentheses nest."""
    text = re.sub(r"(?m)^\s*#.*$", "", text)
    calls = []
    for match in re.finditer(r"(?m)^\s*([A-Za-z_]+)\s*\(", text):
        depth, index = 1, match.end()
        while index < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[index], 0)
            index += 1
        body = text[match.end():index - 1]
        calls.append((match.group(1).lower(), [a.strip('"') for a in re.findall(r'"[^"]*"|[^\s"]+', body)]))
    return calls


def own_sources(root: Path, tracked: set[str]) -> dict[str, set[str]]:
    """Registered tests that own at least one test-source file; see
    registration_sources."""
    return {name: owned for name, paths in registration_sources(root, tracked).items()
            if (owned := {p for p in paths if TEST_OWNED.search(p)})}


def registration_sources(root: Path, tracked: set[str]) -> dict[str, set[str]]:
    """Each literally registered test's own source files, repository-relative:
    the sources of the executable its registration runs (add_executable,
    target_sources, or the SOURCES of vellum_add_framework_test), a script it
    runs, and the quoted local headers those sources include (directly or
    through another local header), keeping only
    files that live in a test directory or are named as a test. A
    `<name>-required-failure` twin that a CMake loop registers takes the
    sources of `<name>`. A test whose sources a variable names yields none."""
    found: dict[str, set[str]] = {}

    def resolve(directory: str, token: str) -> str | None:
        token = re.sub(r"^\$\{(?:CMAKE_CURRENT_SOURCE_DIR|PROJECT_SOURCE_DIR)\}/?", "", token)
        if "$" in token or not token.endswith(SOURCE_SUFFIXES):
            return None
        for candidate in (f"{directory}/{token}" if directory else token, token):
            candidate = os.path.normpath(candidate).replace(os.sep, "/")
            if candidate in tracked:
                return candidate
        return None

    for relative in sorted(p for p in tracked if p.endswith(("CMakeLists.txt", ".cmake"))):
        if STANDALONE.search(relative):
            continue
        directory = os.path.dirname(relative)
        commands = cmake_commands((root / relative).read_text(encoding="utf-8", errors="replace"))
        targets: dict[str, set[str]] = {}
        for command, args in commands:
            if command in ("add_executable", "target_sources") and args:
                targets.setdefault(args[0], set()).update(
                    r for r in (resolve(directory, a) for a in args[1:]) if r)
        loop: tuple[str, list[str]] | None = None
        for command, args in commands:
            if command == "vellum_rmlui_add_test" and args:
                targets.setdefault(args[0], set()).update(
                    r for r in (resolve(directory, a) for a in args[1:2]) if r)
        for command, args in commands:
            if command == "foreach":
                loop = (args[0], args[args.index("ITEMS") + 1:]) if "IN" in args and "ITEMS" in args else None
                continue
            if command == "endforeach":
                loop = None
                continue
            if command == "vellum_add_framework_test" and args and "SOURCES" in args:
                sources = args[args.index("SOURCES") + 1:]
                stop = next((i for i, a in enumerate(sources) if a in ("UNITS", "ARGS")), len(sources))
                paths = {r for r in (resolve(directory, a) for a in sources[:stop]) if r}
                found.setdefault(f"vellum.framework.{args[0]}", set()).update(paths)
            elif command == "add_test" and "NAME" in args and "COMMAND" in args:
                name = args[args.index("NAME") + 1]
                run = args[args.index("COMMAND") + 1:]
                paths: set[str] = set()
                for token in run[:6]:
                    token = re.sub(r"^\$<TARGET_FILE:([^>]+)>$", r"\1", token)
                    paths |= targets.get(token, set())
                    resolved = resolve(directory, token)
                    if resolved:
                        paths.add(resolved)
                if paths and "$" not in name:
                    found.setdefault(name, set()).update(paths)
                elif paths and loop and "${" + loop[0] + "}" in name:
                    for item in loop[1]:
                        found.setdefault(name.replace("${" + loop[0] + "}", item), set()).update(paths)
    for name in found:
        found[name] = set(found[name]) | included_headers(root, tracked, set(found[name]))
    return found


def included_headers(root: Path, tracked: set[str], sources: set[str]) -> set[str]:
    """The tracked local headers the C, C++ and Objective-C files among
    `sources` include, directly or through another included header."""
    found: set[str] = set()
    pending = sorted(p for p in sources if p.endswith((".cpp", ".cc", ".mm", ".m", ".c")))
    seen = set(pending)
    while pending:
        path = pending.pop()
        text = (root / path).read_text(encoding="utf-8", errors="replace")
        for include in LOCAL_INCLUDE.findall(text):
            header = os.path.normpath(os.path.join(os.path.dirname(path), include)).replace(os.sep, "/")
            if header in tracked and header not in seen:
                seen.add(header)
                found.add(header)
                pending.append(header)
    return found


def own_source_problems(document: dict, tracked: list[str], root: Path = ROOT) -> list[str]:
    """A gpu-lane-only test whose own source files its gpu-only-coverage entry
    does not cover: editing the test would not trigger the early proof, so its
    first run anywhere would be the merge group."""
    spec = importlib.util.spec_from_file_location("classify_gpu_proof", ROOT / "scripts" / "classify_gpu_proof.py")
    classifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(classifier)
    classes = document["classes"]
    gpu_only = (set(classes["gpu"]) | set(classes["slow"])) - set(document.get("cheap-lane-extra", []))
    coverage = document.get("gpu-only-coverage", {})
    tracked_set = set(tracked)
    sources = own_sources(root, tracked_set)
    derived = registration_sources(root, tracked_set)
    problems = []
    acknowledged = document.get("own-source-unresolved", {})
    if not (isinstance(acknowledged, dict) and list(acknowledged) == sorted(acknowledged)
            and all(isinstance(r, str) and r.strip() for r in acknowledged.values())):
        problems.append("own-source-unresolved is not a sorted map of test name to a reason")
        acknowledged = {}
    if set(acknowledged) - gpu_only:
        problems.append(f"own-source-unresolved names tests that are not gpu-lane-only: "
                        f"{sorted(set(acknowledged) - gpu_only)}")
    acknowledged = set(acknowledged)
    for test in sorted(gpu_only & set(coverage)):
        twin = test[: -len("-required-failure")] if test.endswith("-required-failure") else None
        own = sources.get(test) or (sources.get(twin) if twin else None) or set()
        if test not in derived and twin not in derived:
            if test not in acknowledged:
                problems.append(f"{test}: its own sources cannot be derived from a literal registration; "
                                "register it with literal sources, or list it under own-source-unresolved "
                                "and name its sources in gpu-only-coverage by hand")
                continue
            # A source named by hand brings the local headers it includes.
            rules = [classifier.glob_rule(glob) for glob in coverage[test] if isinstance(glob, str)]
            named = {glob for glob in coverage[test] if isinstance(glob, str) and glob in tracked_set}
            missing = sorted(path for path in included_headers(root, tracked_set, named)
                             if not any(rule.fullmatch(path) for rule in rules))
            if missing:
                problems.append(f"{test}: gpu-only-coverage names its sources by hand but not the "
                                f"headers they include {missing}")
            continue
        if test in acknowledged:
            problems.append(f"{test}: own-source-unresolved lists a test whose sources are now derived; remove it")
        rules = [classifier.glob_rule(glob) for glob in coverage[test] if isinstance(glob, str)]
        missing = sorted(path for path in own if not any(rule.fullmatch(path) for rule in rules))
        if missing:
            problems.append(f"{test}: gpu-only-coverage does not cover its own source {missing}")
    return problems


def classes_by_test(classes: dict[str, list[str]]) -> dict[str, list[str]]:
    owners: dict[str, list[str]] = {}
    for name, names in classes.items():
        for test in names:
            owners.setdefault(test, []).append(name)
    return owners


def unclassified(registered: set[str], classes: dict[str, list[str]],
                 policy: str | None = None) -> list[str]:
    """Registered tests that are not under exactly one class.

    With policy "gpu" (VELLUM_UNLISTED_TEST_POLICY, set for merge groups and
    main) an unlisted test is not an error: it runs as gpu, and is reported on
    stderr. A test listed under two classes is always an error.
    """
    policy = policy if policy is not None else os.environ.get("VELLUM_UNLISTED_TEST_POLICY", "fail")
    owners = classes_by_test(classes)
    bad = []
    for test in sorted(registered):
        count = len(owners.get(test, []))
        if count == 1:
            continue
        if count == 0 and policy == "gpu":
            print(f"UNLISTED TEST {test}: running as gpu; add it to {MANIFEST.name}",
                  file=sys.stderr)
            continue
        bad.append(test)
    return bad


def registered_tests(root: Path = ROOT) -> set[str]:
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--", "*CMakeLists.txt", "*.cmake"],
        check=True, capture_output=True, text=True).stdout
    names: set[str] = set()
    for relative in filter(None, listing.split("\0")):
        if STANDALONE.search(relative):
            continue
        text = (root / relative).read_text(encoding="utf-8", errors="replace")
        text = re.sub(r"(?m)^\s*#.*$", "", text)
        names.update(ADD_TEST.findall(text))
        names.update(f"vellum.framework.{name}" for name in FRAMEWORK_TEST.findall(text))
    return {name for name in names if "$" not in name}


def fixture_classes(registered: set[str]) -> dict[str, list[str]]:
    """A manifest over the registered tests, for the mechanism tests, so they
    hold whether or not the repository carries the real manifest."""
    names = sorted(registered)
    return {"pr-fast": names[0::3], "gpu": names[1::3], "slow": names[2::3]}


HAS_MANIFEST = unittest.skipUnless(
    MANIFEST.is_file(), "scripts/ctest_classes.json is not in this tree")


class CtestClassesTest(unittest.TestCase):
    def test_design_tool_verbatim_move_is_registered(self) -> None:
        cmake = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertRegex(
            cmake,
            r'add_test\(NAME\s+vellum\.design-tool-verbatim-move\s+'
            r'COMMAND\s+"\$\{Python3_EXECUTABLE\}"\s+'
            r'apps/design-tool/test_verify_verbatim_move\.py\s+'
            r'WORKING_DIRECTORY\s+"\$\{CMAKE_CURRENT_SOURCE_DIR\}"\)',
        )

    @HAS_MANIFEST
    def test_manifest_lists_each_test_once(self) -> None:
        classes = load_manifest()
        for name in CLASSES:
            self.assertEqual(classes[name], sorted(set(classes[name])), f"{name} is sorted, unique")
        repeated = {test: owners for test, owners in classes_by_test(classes).items()
                    if len(owners) != 1}
        self.assertEqual(repeated, {})

    @HAS_MANIFEST
    def test_every_gpu_lane_only_test_declares_the_paths_only_it_covers(self) -> None:
        # scripts/classify_gpu_proof.py runs the early full proof for a pull
        # request that changes one of these paths, so a new test the cheap lane
        # does not run cannot land without saying what it alone can catch.
        document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        tracked = tracked_files()
        self.assertGreater(len(tracked), 100, "git ls-files saw the repository")
        self.assertEqual(coverage_problems(document, tracked), [])

    @HAS_MANIFEST
    def test_every_gpu_lane_only_test_covers_its_own_sources(self) -> None:
        # Editing a gpu-lane-only test must trigger the early PR-head proof;
        # otherwise its first run anywhere is the merge group.
        document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        tracked = tracked_files()
        sources = own_sources(ROOT, set(tracked))
        self.assertIn("tools/framework-tests/plugin_view_host_first_mouse_test.mm",
                      sources["vellum.framework.plugin-view-host-first-mouse"])
        self.assertEqual(own_source_problems(document, tracked), [])

    @HAS_MANIFEST
    def test_an_entry_missing_its_own_source_fails_the_own_source_rule(self) -> None:
        document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        tracked = tracked_files()
        victim = "vellum.framework.plugin-view-host-first-mouse"
        source = "tools/framework-tests/plugin_view_host_first_mouse_test.mm"
        coverage = document["gpu-only-coverage"]
        self.assertIn(source, coverage[victim])
        dropped = {**document, "gpu-only-coverage": {
            **coverage, victim: [g for g in coverage[victim] if g != source] or ["CMakeLists.txt"]}}
        problems = own_source_problems(dropped, tracked)
        self.assertEqual([p for p in problems if p.startswith(victim + ":")],
                         [f"{victim}: gpu-only-coverage does not cover its own source ['{source}']"])
        # The twin that shares the executable is held to the same source.
        twin = {**document, "gpu-only-coverage": {
            **coverage, victim + "-required-failure": ["CMakeLists.txt"]}}
        self.assertTrue(any(p.startswith(victim + "-required-failure:")
                            for p in own_source_problems(twin, tracked)))

    def own_source_fixture(self, files: dict[str, str]) -> tuple[Path, list[str]]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for relative, text in files.items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text, encoding="utf-8")
        return root, sorted(files)

    def test_a_named_test_file_outside_a_test_directory_is_own_source(self) -> None:
        self.assertTrue(TEST_OWNED.search("apps/foo_test.cpp"))
        self.assertTrue(TEST_OWNED.search("foo_test.mm"))
        self.assertFalse(TEST_OWNED.search("apps/foo.cpp"))
        root, tracked = self.own_source_fixture({
            "apps/CMakeLists.txt": "add_executable(foo foo_test.cpp)\nadd_test(NAME vellum.foo COMMAND foo)\n",
            "apps/foo_test.cpp": "int main() {}\n",
        })
        self.assertEqual(own_sources(root, set(tracked)), {"vellum.foo": {"apps/foo_test.cpp"}})
        document = {"classes": {"gpu": ["vellum.foo"], "slow": [], "pr-fast": []},
                    "gpu-only-coverage": {"vellum.foo": ["apps/CMakeLists.txt"]}}
        self.assertEqual(own_source_problems(document, tracked, root),
                         ["vellum.foo: gpu-only-coverage does not cover its own source ['apps/foo_test.cpp']"])
        document["gpu-only-coverage"]["vellum.foo"] = ["apps/foo_test.cpp"]
        self.assertEqual(own_source_problems(document, tracked, root), [])

    def test_own_sources_follow_headers_through_other_headers(self) -> None:
        root, tracked = self.own_source_fixture({
            "tests/CMakeLists.txt": "add_executable(qux qux_test.cpp)\nadd_test(NAME vellum.qux COMMAND qux)\n",
            "tests/qux_test.cpp": "#include \"support.hpp\"\nint main() {}\n",
            "tests/support.hpp": "#include \"required.hpp\"\n",
            "tests/required.hpp": "\n",
        })
        self.assertEqual(own_sources(root, set(tracked)),
                         {"vellum.qux": {"tests/qux_test.cpp", "tests/support.hpp", "tests/required.hpp"}})
        document = {"classes": {"gpu": ["vellum.qux"], "slow": [], "pr-fast": []},
                    "gpu-only-coverage": {"vellum.qux": ["tests/qux_test.cpp", "tests/support.hpp"]}}
        self.assertEqual(own_source_problems(document, tracked, root),
                         ["vellum.qux: gpu-only-coverage does not cover its own source ['tests/required.hpp']"])

    def test_loop_registrations_and_target_file_commands_resolve_their_sources(self) -> None:
        root, tracked = self.own_source_fixture({
            "CMakeLists.txt": "add_executable(baz tests/baz_test.cpp)\n"
                              "foreach(_f IN ITEMS one two)\n"
                              "    add_test(NAME \"vellum.baz.${_f}\" COMMAND baz \"${_f}\")\n"
                              "endforeach()\n"
                              "add_test(NAME vellum.baz-file COMMAND $<TARGET_FILE:baz> --self-test)\n",
            "tests/baz_test.cpp": "int main() {}\n",
        })
        self.assertEqual(sorted(own_sources(root, set(tracked))),
                         ["vellum.baz-file", "vellum.baz.one", "vellum.baz.two"])

    def test_unresolved_own_sources_fail_unless_acknowledged(self) -> None:
        root, tracked = self.own_source_fixture({
            "CMakeLists.txt": "set(src main.cpp)\nadd_executable(bar ${src})\n"
                              "add_test(NAME vellum.bar COMMAND bar)\n",
            "main.cpp": "int main() {}\n",
        })
        self.assertEqual(own_sources(root, set(tracked)), {})
        document = {"classes": {"gpu": ["vellum.bar"], "slow": [], "pr-fast": []},
                    "gpu-only-coverage": {"vellum.bar": ["main.cpp"]}}
        problems = own_source_problems(document, tracked, root)
        self.assertEqual(len(problems), 1, problems)
        self.assertTrue(problems[0].startswith("vellum.bar: its own sources cannot be derived"))
        document["own-source-unresolved"] = {"vellum.bar": ""}
        self.assertEqual(own_source_problems(document, tracked, root),
                         ["own-source-unresolved is not a sorted map of test name to a reason"]
                         + [p for p in own_source_problems(document, tracked, root)[1:]])
        document["own-source-unresolved"] = {"vellum.bar": "the sources come from a variable"}
        self.assertEqual(own_source_problems(document, tracked, root), [])
        # A source named by hand must bring the headers it includes, directly
        # or through another header.
        with_headers, headers_tracked = self.own_source_fixture({
            "CMakeLists.txt": "set(src main.cpp)\nadd_executable(bar ${src})\n"
                              "add_test(NAME vellum.bar COMMAND bar)\n",
            "main.cpp": "#include \"gpu.hpp\"\nint main() {}\n",
            "gpu.hpp": "#include \"harness.hpp\"\n",
            "harness.hpp": "\n",
        })
        self.assertEqual(own_source_problems(document, headers_tracked, with_headers),
                         ["vellum.bar: gpu-only-coverage names its sources by hand but not the "
                          "headers they include ['gpu.hpp', 'harness.hpp']"])
        document["gpu-only-coverage"]["vellum.bar"] = ["gpu.hpp", "harness.hpp", "main.cpp"]
        self.assertEqual(own_source_problems(document, headers_tracked, with_headers), [])
        document["gpu-only-coverage"]["vellum.bar"] = ["main.cpp"]
        # An acknowledgment for a test that is not gpu-lane-only, or that is
        # now derivable, is itself an error.
        document["own-source-unresolved"] = {"vellum.bar": "variable", "vellum.other": "variable"}
        self.assertEqual(len(own_source_problems(document, tracked, root)), 1)
        derivable, derivable_tracked = self.own_source_fixture({
            "CMakeLists.txt": "add_executable(bar bar_test.cpp)\nadd_test(NAME vellum.bar COMMAND bar)\n",
            "bar_test.cpp": "int main() {}\n",
        })
        document = {"classes": {"gpu": ["vellum.bar"], "slow": [], "pr-fast": []},
                    "gpu-only-coverage": {"vellum.bar": ["bar_test.cpp"]},
                    "own-source-unresolved": {"vellum.bar": "variable"}}
        stale = own_source_problems(document, derivable_tracked, derivable)
        self.assertEqual(len(stale), 1)
        self.assertIn("now derived", stale[0])

    @HAS_MANIFEST
    def test_a_test_leaving_the_cheap_lane_needs_a_coverage_entry(self) -> None:
        # vellum.mirror-install-consumer has no entry because the cheap lane
        # runs it (cheap-lane-extra). Should it ever leave that list, the paths
        # it covers would lose their early proof unless it gains an entry.
        document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertIn("vellum.mirror-install-consumer", document["cheap-lane-extra"])
        self.assertNotIn("vellum.mirror-install-consumer", document["gpu-only-coverage"])
        moved = {**document, "cheap-lane-extra": [name for name in document["cheap-lane-extra"]
                                                  if name != "vellum.mirror-install-consumer"]}
        tracked = tracked_files()
        # Judged against the unmodified manifest, so another test's missing
        # entry cannot mask or fake this one.
        before = coverage_problems(document, tracked)
        after = coverage_problems(moved, tracked)
        missing = re.compile(r"gpu-lane-only tests without an entry: (\[.*\])$")
        def missing_tests(problems: list[str]) -> set[str]:
            return {name for problem in problems if (m := missing.match(problem))
                    for name in json.loads(m.group(1).replace("'", '"'))}
        self.assertEqual(missing_tests(after) - missing_tests(before), {"vellum.mirror-install-consumer"})
        self.assertEqual([p for p in after if not missing.match(p)], [p for p in before if not missing.match(p)])

    @HAS_MANIFEST
    def test_every_registered_test_has_one_class(self) -> None:
        registered = registered_tests()
        self.assertGreater(len(registered), 40, "the scan found the registrations")
        # Reads VELLUM_UNLISTED_TEST_POLICY like the configure step: strict in
        # pull requests and locally, tolerant in merge groups and on main.
        self.assertEqual(unclassified(registered, load_manifest()), [])

    def test_a_missing_label_is_reported(self) -> None:
        registered = registered_tests()
        classes = fixture_classes(registered)
        victim = classes["pr-fast"][0]
        self.assertIn(victim, registered)
        removed = {**classes, "pr-fast": [t for t in classes["pr-fast"] if t != victim]}
        self.assertEqual(unclassified(registered, removed, "fail"), [victim])
        doubled = {**classes, "gpu": sorted({*classes["gpu"], victim})}
        self.assertEqual(unclassified(registered, doubled, "fail"), [victim])

    def test_unlisted_policy(self) -> None:
        registered = registered_tests()
        classes = fixture_classes(registered)
        victim = classes["pr-fast"][0]
        removed = {**classes, "pr-fast": [t for t in classes["pr-fast"] if t != victim]}
        self.assertEqual(unclassified(registered, removed, "fail"), [victim])
        self.assertEqual(unclassified(registered, removed, "gpu"), [])
        # A listed test keeps its class, and a doubly listed one still fails.
        self.assertEqual(unclassified(registered, classes, "gpu"), [])
        doubled = {**classes, "gpu": sorted({*classes["gpu"], victim})}
        self.assertEqual(unclassified(registered, doubled, "gpu"), [victim])

    def test_unset_or_unknown_policy_fails_closed(self) -> None:
        registered = registered_tests()
        classes = fixture_classes(registered)
        victim = classes["pr-fast"][0]
        removed = {**classes, "pr-fast": [t for t in classes["pr-fast"] if t != victim]}
        # patch.dict restores the environment, including an unset variable,
        # so the strict check in another test never inherits "gpu" from here.
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("VELLUM_UNLISTED_TEST_POLICY", None)
        self.assertEqual(unclassified(registered, removed), [victim], "unset fails")
        for value in ("", "GPU", "pr-fast", "warn", "gpu "):
            os.environ["VELLUM_UNLISTED_TEST_POLICY"] = value
            self.assertEqual(unclassified(registered, removed), [victim], f"{value!r} fails")
        os.environ["VELLUM_UNLISTED_TEST_POLICY"] = "gpu"
        self.assertEqual(unclassified(registered, removed), [])

    @unittest.skipUnless(os.environ.get("VELLUM_CTEST_BUILD_DIR"),
                         "set VELLUM_CTEST_BUILD_DIR to a configured build tree")
    def test_configured_tree_carries_one_class_label(self) -> None:
        build = os.environ["VELLUM_CTEST_BUILD_DIR"]
        document = json.loads(subprocess.run(
            ["ctest", "--test-dir", build, "--show-only=json-v1"],
            check=True, capture_output=True, text=True).stdout)
        self.assertTrue(document["tests"], "ctest listed tests")
        wrong = {}
        for test in document["tests"]:
            labels = next((p["value"] for p in test["properties"] if p["name"] == "LABELS"), [])
            present = [label for label in labels if label in CLASSES]
            if len(present) != 1:
                wrong[test["name"]] = labels
        self.assertEqual(wrong, {})


class PullRequestHeadCoverageTest(unittest.TestCase):
    """The cheap product check runs after the PR head is merged with main."""

    def test_pr_head_step_merges_current_main_and_preserves_queue_checkout(self) -> None:
        workflow = PRODUCT_WORKFLOW.read_text(encoding="utf-8")
        checkout = workflow.split("      - name: Check out full preserved history\n", 1)[1].split(
            "\n      - name: ", 1
        )[0]
        self.assertIn("fetch-depth: 0", checkout)
        self.assertNotIn("ref:", checkout)
        step = workflow.split(PR_HEAD_STEP, 1)[1].split("\n      - name: ", 1)[0]
        self.assertIn("if: github.event_name == 'pull_request'", step)
        self.assertIn("git fetch --no-tags origin main", step)
        self.assertIn("git -c user.name=vellum-ci -c user.email=vellum-ci@users.noreply.github.com merge --no-commit --no-ff origin/main", step)

    def test_merge_main_step_runs_on_a_runner_with_no_git_identity(self) -> None:
        # A real (non-fast-forward) merge needs a committer identity even with --no-commit; a runner has none, so
        # the step died with exit 128 "empty ident name" on a PR whose base was not main.
        step = PRODUCT_WORKFLOW.read_text(encoding="utf-8").split(PR_HEAD_STEP, 1)[1].split("\n      - name: ", 1)[0]
        command = step.split("run: |\n", 1)[1]
        command = "\n".join(line.strip() for line in command.splitlines())
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            clean = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_AUTHOR", "GIT_COMMITTER", "EMAIL"))}
            clean.update(HOME=str(home), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

            def git(cwd: Path, *args: str, ident: bool = False) -> None:
                prefix = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"] if ident else []
                subprocess.run(["git", *prefix, *args], cwd=cwd, env=clean, check=True, capture_output=True)

            origin = Path(tmp) / "origin"
            git(Path(tmp), "init", "-q", "-b", "main", str(origin))
            git(origin, "commit", "-q", "--allow-empty", "-m", "base", ident=True)
            clone = Path(tmp) / "clone"
            git(Path(tmp), "clone", "-q", str(origin), str(clone))
            git(clone, "checkout", "-q", "-b", "feature")
            (clone / "f.txt").write_text("f\n", encoding="utf-8")
            git(clone, "add", "f.txt")
            git(clone, "commit", "-q", "-m", "f", ident=True)
            (origin / "m.txt").write_text("m\n", encoding="utf-8")
            git(origin, "add", "m.txt")
            git(origin, "commit", "-q", "-m", "m", ident=True)
            done = subprocess.run(["bash", "-ec", command], cwd=clone, env=clean, capture_output=True, text=True,
                                  encoding="utf-8", check=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue((clone / "m.txt").exists())

    def test_fixture_pr_head_requires_coverage_and_revert_restores_failure(self) -> None:
        document = {
            "schema": "vellum.ctest-classes.v1",
            "classes": {"pr-fast": [], "gpu": ["vellum.fixture.gpu"], "slow": []},
            "cheap-lane-extra": [],
            "gpu-only-coverage": {},
        }
        tracked = ["fixture/gpu_test.cpp"]
        missing = ["gpu-lane-only tests without an entry: ['vellum.fixture.gpu']"]
        self.assertEqual(coverage_problems(document, tracked), missing)

        document["gpu-only-coverage"]["vellum.fixture.gpu"] = ["fixture/gpu_test.cpp"]
        self.assertEqual(coverage_problems(document, tracked), [])

        del document["gpu-only-coverage"]["vellum.fixture.gpu"]
        self.assertEqual(coverage_problems(document, tracked), missing)


CMAKE = shutil.which("cmake")
MODULE = ROOT / "cmake" / "VellumTestClasses.cmake"


@unittest.skipUnless(CMAKE, "cmake is required")
class ClassifierConfigureTest(unittest.TestCase):
    """Configures tiny projects that include the real classifier module."""

    def configure(self, *, parent_test: bool, vellum_tests: str = "ON",
                  cmake_version: str = "", listed: bool = True,
                  policy: str = "fail", manifest: str = "present") -> subprocess.CompletedProcess:
        tmp = Path(tempfile.mkdtemp(prefix="vellum-classes-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        vellum = tmp / "vellum"
        (vellum / "cmake").mkdir(parents=True)
        (vellum / "scripts").mkdir()
        shutil.copy(MODULE, vellum / "cmake" / "VellumTestClasses.cmake")
        if manifest != "absent":
            # A manifest must list something to be live; an unlisted `vellum.own`
            # is then an unclassified test, not an inert manifest.
            names = [] if manifest == "empty" else (
                ["vellum.own"] if listed else ["vellum.other"])
            (vellum / "scripts" / "ctest_classes.json").write_text(json.dumps(
                {"schema": "vellum.ctest-classes.v1",
                 "classes": {"pr-fast": names, "gpu": [], "slow": []}}))
        own = "add_test(NAME vellum.own COMMAND ${CMAKE_COMMAND} -E true)\n" 
        (vellum / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.24)\nproject(vellum NONE)\n"
            f"set(VELLUM_BUILD_TESTS {vellum_tests})\n"
            + ("enable_testing()\n" + own if vellum_tests == "ON" else "")
            + "include(cmake/VellumTestClasses.cmake)\n"
            'vellum_apply_test_classes("${CMAKE_CURRENT_SOURCE_DIR}/scripts/ctest_classes.json")\n')
        parent = tmp / "parent"
        parent.mkdir()
        (parent / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.24)\nproject(parent NONE)\nenable_testing()\n"
            + ("add_test(NAME parent.unrelated COMMAND ${CMAKE_COMMAND} -E true)\n" if parent_test else "")
            + f"add_subdirectory({vellum.as_posix()} vellum-build)\n")
        self.build = tmp / "b"
        args = [CMAKE, "-S", str(parent), "-B", str(self.build)]
        if cmake_version:
            args.append(f"-DVELLUM_TEST_CLASSES_CMAKE_VERSION={cmake_version}")
        environment = {**os.environ, "VELLUM_UNLISTED_TEST_POLICY": policy}
        return subprocess.run(args, capture_output=True, text=True, env=environment)

    def labelled(self, label: str) -> str:
        return subprocess.run(["ctest", "--test-dir", str(self.build), "-N", "-L", label],
                              capture_output=True, text=True).stdout

    def offscreen_environment(self, cmake_version: str) -> str:
        """Configure a project whose test prints VELLUM_TEST_OFFSCREEN; returns what ctest ran."""
        tmp = Path(tempfile.mkdtemp(prefix="vellum-offscreen-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "cmake").mkdir()
        shutil.copy(MODULE, tmp / "cmake" / "VellumTestClasses.cmake")
        (tmp / "sub").mkdir()
        (tmp / "sub" / "CMakeLists.txt").write_text(
            "add_test(NAME sub.env COMMAND ${CMAKE_COMMAND} -E environment)\n"
            "set_tests_properties(sub.env PROPERTIES PASS_REGULAR_EXPRESSION "
            "\"VELLUM_TEST_OFFSCREEN=1\")\n")
        (tmp / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.24)\nproject(offscreen NONE)\nenable_testing()\n"
            "add_subdirectory(sub)\n"
            "include(cmake/VellumTestClasses.cmake)\nvellum_apply_test_offscreen()\n")
        build = tmp / "b"
        environment = {k: v for k, v in os.environ.items() if k != "VELLUM_TEST_OFFSCREEN"}
        args = [CMAKE, "-S", str(tmp), "-B", str(build)]
        if cmake_version:
            args.append(f"-DVELLUM_TEST_OFFSCREEN_CMAKE_VERSION={cmake_version}")
        configured = subprocess.run(args, capture_output=True, text=True, env=environment)
        self.assertEqual(configured.returncode, 0, configured.stderr)
        ran = subprocess.run(["ctest", "--test-dir", str(build), "--output-on-failure"],
                             capture_output=True, text=True, env=environment)
        return ran.stdout + ran.stderr

    def test_offscreen_is_set_for_a_subdirectory_test_on_new_cmake(self) -> None:
        self.assertIn("100% tests passed", self.offscreen_environment("3.28"))

    def test_offscreen_has_a_working_fallback_below_cmake_3_28(self) -> None:
        self.assertIn("100% tests passed", self.offscreen_environment("3.27"))

    def test_the_directory_form_of_set_property_is_guarded_by_the_cmake_version(self) -> None:
        text = MODULE.read_text(encoding="utf-8")
        start = text.index("function(vellum_apply_test_offscreen)")
        body = text[start:text.index("endfunction()", start)]
        guard = body.index("VERSION_GREATER_EQUAL 3.28")
        self.assertLess(guard, body.index("set_property(TEST"))
        self.assertIn("TEST_INCLUDE_FILES", body)

    def test_without_a_manifest_configure_succeeds_and_labels_nothing(self) -> None:
        # The rule ships before its data: no manifest means no enforcement,
        # even for a test no manifest lists, under the strict policy.
        result = self.configure(parent_test=False, manifest="absent")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped", result.stdout)
        self.assertIn("Total Tests: 0", self.labelled("pr-fast"))

    def test_an_empty_manifest_labels_nothing_and_enforces_nothing(self) -> None:
        result = self.configure(parent_test=False, manifest="empty")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("lists no test", result.stdout)
        self.assertIn("Total Tests: 0", self.labelled("pr-fast"))

    def test_a_manifest_applies_its_classes(self) -> None:
        result = self.configure(parent_test=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("vellum.own", self.labelled("pr-fast"))
        self.assertIn("Total Tests: 0", self.labelled("gpu"))

    def test_embedding_ignores_unrelated_parent_tests(self) -> None:
        result = self.configure(parent_test=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_tests_disabled_configures_without_labelling(self) -> None:
        result = self.configure(parent_test=True, vellum_tests="OFF")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_supported_minimum_cmake_skips_labels(self) -> None:
        result = self.configure(parent_test=False, cmake_version="3.24.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped", result.stdout)

    def test_own_unclassified_test_still_fails(self) -> None:
        # Guard: scoping must not hide Vellum's own unlisted tests.
        result = self.configure(parent_test=False, listed=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("vellum.own", result.stderr)

    def test_unlisted_test_runs_as_gpu_under_the_merge_group_policy(self) -> None:
        result = self.configure(parent_test=False, listed=False, policy="gpu")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("UNLISTED TEST vellum.own", result.stderr)


WORKFLOW = ROOT / ".github/workflows/gpu-macos.yml"
FULL_STEP = "      - name: Run native, capture, and sterile-consumer tests\n"
CHEAP_STEP = "      - name: Run the pr-fast tests\n"
PRODUCT_WORKFLOW = ROOT / ".github/workflows/product-quality.yml"
PR_HEAD_STEP = "      - name: Merge current main into the pull request head\n"


def workflow_step(name: str) -> str:
    text = WORKFLOW.read_text(encoding="utf-8")
    return text.split(name, 1)[1].split("\n      - name: ", 1)[0]


def split_labels() -> tuple[str, str]:
    """The two ctest -L expressions the parallel full proof splits the tests by."""
    step = workflow_step(FULL_STEP)
    gpu = re.search(r"gpu_label='([^']+)'", step)
    other = re.search(r"other_label='([^']+)'", step)
    assert gpu and other, "the workflow no longer declares gpu_label and other_label"
    return gpu.group(1), other.group(1)


class ParallelSplitTest(unittest.TestCase):
    """The parallel ctest split drops no test and runs none twice."""

    @HAS_MANIFEST
    def test_the_two_label_sets_are_disjoint_and_cover_every_class(self) -> None:
        gpu, other = split_labels()
        classes = load_manifest()
        by_gpu = [name for name in CLASSES if re.search(gpu, name)]
        by_other = [name for name in CLASSES if re.search(other, name)]
        self.assertEqual(by_gpu, ["gpu"])
        self.assertEqual(sorted(by_other), ["pr-fast", "slow"])
        self.assertEqual(set(by_gpu) & set(by_other), set())
        self.assertEqual(set(by_gpu) | set(by_other), set(CLASSES))
        # So the union of the two runs is exactly the manifest's test set.
        union = {test for name in by_gpu + by_other for test in classes[name]}
        self.assertEqual(union, set(classes_by_test(classes)))
        self.assertEqual(sum(len(classes[name]) for name in CLASSES), len(union))

    @HAS_MANIFEST
    def test_fixture_setups_share_the_class_of_the_tests_that_require_them(self) -> None:
        # CTest adds a required fixture's setup test to any -L selection, so a
        # setup in another class lands in both halves of the split.
        owners = {test: name for test, names in classes_by_test(load_manifest()).items() for name in names}
        setups: dict[str, set[str]] = {}
        required: dict[str, set[str]] = {}
        listing = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--", "*CMakeLists.txt", "*.cmake"],
                                 check=True, capture_output=True, text=True).stdout
        for relative in filter(None, listing.split("\0")):
            text = re.sub(r"(?m)^\s*#.*$", "", (ROOT / relative).read_text(encoding="utf-8", errors="replace"))
            for test, body in re.findall(r"set_tests_properties\(\s*(\S+)\s+PROPERTIES([^)]*)\)", text):
                for kind, table in (("FIXTURES_SETUP", setups), ("FIXTURES_REQUIRED", required)):
                    for value in re.findall(kind + r"\s+([^\s)]+)", body):
                        for fixture in value.split(";"):
                            table.setdefault(fixture, set()).add(test)
        self.assertIn("vellum-swift-host-sdk", setups)  # control: the scan sees fixtures
        crossing = {}
        for fixture, users in required.items():
            classes = {owners.get(t) for t in users | setups.get(fixture, set()) if t in owners}
            if len(classes) > 1:
                crossing[fixture] = sorted(classes)
        self.assertEqual(crossing, {})

    def test_a_label_expression_that_misses_or_doubles_a_class_is_caught(self) -> None:
        # Negative control: the same property check, on a split that leaves
        # slow out, and on one that counts pr-fast twice.
        for gpu, other, problem in (("^gpu$", "^pr-fast$", "dropped"), ("^gpu$|^pr-fast$", "^(pr-fast|slow)$", "doubled")):
            with self.subTest(problem=problem):
                a = {name for name in CLASSES if re.search(gpu, name)}
                b = {name for name in CLASSES if re.search(other, name)}
                self.assertTrue(a & b or (a | b) != set(CLASSES))

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_workflow_runs_every_test_once_and_falls_back_when_labels_gap(self) -> None:
        gpu, other = split_labels()
        step = workflow_step(FULL_STEP)
        body = step.split("        run: |\n", 1)[1]
        script = "\n".join(line[10:] for line in body.splitlines())
        script = script.split("./build-gpu/apps/gpu-native", 1)[0]
        tmp = Path(tempfile.mkdtemp(prefix="vellum-split-"))
        self.addCleanup(shutil.rmtree, tmp, True)

        counter = iter(range(1000))

        def run(setting: str, classes: dict[str, list[str]], tests: list[str],
                failing: str = "", fixture: tuple[str, str] | None = None,
                run_first: list[str] | None = None) -> tuple[int, str, str]:
            source = tmp / f"src-{next(counter)}"
            (source / "scripts").mkdir(parents=True)
            (source / "cmake").mkdir()
            shutil.copy(MODULE, source / "cmake" / "VellumTestClasses.cmake")
            (source / "scripts" / "ctest_classes.json").write_text(json.dumps(
                {"schema": "vellum.ctest-classes.v1", "classes": classes}))
            (source / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.24)\nproject(vellum NONE)\nenable_testing()\n"
                + "".join(
                    f"add_test(NAME {t} COMMAND ${{CMAKE_COMMAND}} -E "
                    + ("false" if t == failing else f"echo ran-{t}") + ")\n"
                    for t in tests)
                + (f"set_tests_properties({fixture[0]} PROPERTIES FIXTURES_SETUP fx)\n"
                   f"set_tests_properties({fixture[1]} PROPERTIES FIXTURES_REQUIRED fx)\n" if fixture else "")
                + "include(cmake/VellumTestClasses.cmake)\n"
                'vellum_apply_test_classes("${CMAKE_CURRENT_SOURCE_DIR}/scripts/ctest_classes.json")\n')
            work = tmp / f"work-{source.name}"
            (work / "scripts").mkdir(parents=True)
            shutil.copy(SELECTION, work / "scripts" / "ctest_selection.py")
            shutil.copy(SPLIT_SAFE, work / "scripts" / "ctest_split_safe.py")
            (work / "scripts" / "ctest_classes.json").write_text(json.dumps(
                {"schema": "vellum.ctest-classes.v1", "classes": classes,
                 **({"run-first": run_first} if run_first is not None else {})}))
            subprocess.run([CMAKE, "-S", str(source), "-B", str(work / "build-gpu")], check=True,
                           capture_output=True, env={**os.environ, "VELLUM_UNLISTED_TEST_POLICY": "fail"})
            result = subprocess.run(
                ["bash", "-e", "-c", script], cwd=work, capture_output=True, text=True,
                env={**os.environ, "CTEST_PARALLEL_SETTING": setting, "RUNNER_TEMP": str(work)})
            return result.returncode, result.stdout, result.stderr

        classes = {"pr-fast": ["t.a", "t.b"], "gpu": ["t.c", "t.d"], "slow": ["t.e"]}
        tests = ["t.a", "t.b", "t.c", "t.d", "t.e"]
        self.assertEqual((gpu, other), ("^gpu$", "^(pr-fast|slow)$"))
        passed = lambda out: re.search(r"100% tests passed.* out of 5", out)  # noqa: E731
        for setting in ("split", "on"):
            code, out, err = run(setting, classes, tests)
            self.assertEqual(code, 0, out + err)
            self.assertNotIn("running them serially", out + err)
            self.assertIn("ctest gpu tests", out)  # control: the split path ran
            # Every test ran exactly once, across the two processes.
            for name in tests:
                self.assertEqual(len(re.findall(rf"\b{re.escape(name)}\b \.+\s+Passed", out)), 1, name)
        for setting in ("off", "", "bogus"):
            code, out, err = run(setting, classes, tests)
            self.assertEqual(code, 0, out + err)
            self.assertTrue(passed(out), out)
            self.assertNotIn("ctest gpu tests", out)
        # A test the labels do not reach (no `gpu` class left) falls back to the serial run.
        gap = {"pr-fast": tests, "gpu": [], "slow": []}
        code, out, err = run("split", gap, tests)
        self.assertEqual(code, 0, out + err)
        self.assertIn("running them serially", out + err)
        self.assertTrue(passed(out), out)
        # A setup fixture in another class than its user lands in both halves: serial fallback.
        crossing = {"pr-fast": ["t.a", "t.b", "t.e"], "gpu": ["t.c", "t.d"], "slow": []}
        code, out, err = run("split", crossing, tests, fixture=("t.a", "t.c"))
        self.assertEqual(code, 0, out + err)
        self.assertIn("running them serially", out + err)
        # Closed classes keep the split live with the same fixture shape.
        closed = {"pr-fast": ["t.b", "t.e"], "gpu": ["t.a", "t.c", "t.d"], "slow": []}
        code, out, err = run("split", closed, tests, fixture=("t.a", "t.c"))
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("running them serially", out + err)
        self.assertIn("ctest gpu tests", out)
        # A failing test in either process fails the step.
        for victim in ("t.c", "t.e"):
            code, out, err = run("split", classes, tests, failing=victim)
            self.assertNotEqual(code, 0, out + err)
            self.assertIn("ctest exited", out + err)
        # run-first: the listed tests lead, and none runs twice.
        rf_classes = {"pr-fast": ["t.a", "t.b"], "gpu": ["t.c", "t.d"], "slow": ["t.e"]}
        rf_tests = ["t.a", "t.b", "t.c", "t.d", "t.e"]
        for setting in ("off", "split"):
            with self.subTest(setting=setting):
                code, out, err = run(setting, rf_classes, rf_tests, run_first=["t.e", "t.c"])
                self.assertEqual(code, 0, out + err)
                self.assertNotIn("running them serially", out + err)
                for name in rf_tests:
                    self.assertEqual(len(re.findall(rf"\b{re.escape(name)}\b \.+\s+Passed", out)), 1, name)
                ran = lambda t: re.search(rf"\b{re.escape(t)}\b \.+\s+Passed", out).start()  # noqa: E731
                order = [ran(t) for t in ("t.c", "t.e")]
                for later in ("t.a", "t.b", "t.d"):
                    self.assertLess(max(order), ran(later), later)
        # A failing run-first test ends the step before any other test runs.
        code, out, err = run("off", rf_classes, rf_tests, run_first=["t.e"], failing="t.e")
        self.assertNotEqual(code, 0, out + err)
        for other in ("t.a", "t.b", "t.c", "t.d"):
            self.assertNotRegex(out, rf"\b{re.escape(other)}\b \.+")
        # A listed test the build does not have fails rather than running less.
        code, out, err = run("off", rf_classes, rf_tests, run_first=["t.missing"])
        self.assertNotEqual(code, 0, out + err)
        self.assertIn("run-first", out + err)


@unittest.skipUnless(CMAKE and shutil.which("ctest"), "cmake and ctest are required")
class PartitionListingTest(unittest.TestCase):
    """A failed, partial or inconsistent name listing runs the serial pass."""

    TESTS = ["t.a", "t.b", "t.c", "t.d", "t.e"]
    CLASSES = {"pr-fast": ["t.a", "t.b"], "gpu": ["t.c", "t.d"], "slow": ["t.e"]}

    def run_step(self, mode: str, extra: str = "", run_first: list[str] | None = None,
                 tests: list[str] | None = None, classes: dict[str, list[str]] | None = None,
                 expect_success: bool = True) -> str:
        tests = self.TESTS if tests is None else tests
        classes = self.CLASSES if classes is None else classes
        step = workflow_step(FULL_STEP)
        body = step.split("        run: |\n", 1)[1]
        script = "\n".join(line[10:] for line in body.splitlines()).split("./build-gpu/apps/gpu-native", 1)[0]
        tmp = Path(tempfile.mkdtemp(prefix="vellum-partition-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        source = tmp / "src"
        (source / "cmake").mkdir(parents=True)
        shutil.copy(MODULE, source / "cmake" / "VellumTestClasses.cmake")
        manifest = json.dumps({"schema": "vellum.ctest-classes.v1", "classes": classes})
        (source / "ctest_classes.json").write_text(manifest)
        (source / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.24)\nproject(vellum NONE)\nenable_testing()\n"
            + "".join(f"add_test(NAME {t} COMMAND ${{CMAKE_COMMAND}} -E echo ran-{t})\n" for t in tests)
            + extra
            + "include(cmake/VellumTestClasses.cmake)\n"
            'vellum_apply_test_classes("${CMAKE_CURRENT_SOURCE_DIR}/ctest_classes.json")\n')
        work = tmp / "work"
        (work / "scripts").mkdir(parents=True)
        shutil.copy(SELECTION, work / "scripts" / "ctest_selection.py")
        shutil.copy(SPLIT_SAFE, work / "scripts" / "ctest_split_safe.py")
        (work / "scripts" / "ctest_classes.json").write_text(json.dumps(
            {"schema": "vellum.ctest-classes.v1", "classes": classes,
             **({"run-first": run_first} if run_first else {})}))
        subprocess.run([CMAKE, "-S", str(source), "-B", str(work / "build-gpu")], check=True,
                       capture_output=True, env={**os.environ, "VELLUM_UNLISTED_TEST_POLICY": "fail"})
        # A ctest that passes through, except that its listing of the gpu
        # label fails, drops a name, or swaps one gpu name for a pr-fast one.
        real = shutil.which("ctest")
        wrapper = tmp / "bin" / "ctest"
        wrapper.parent.mkdir()
        wrapper.write_text(
            "#!/bin/bash\n"
            f"real={shlex_quote(real)}\n"
            'listing=false; gpu=false\n'
            'for a in "$@"; do [ "$a" = -N ] && listing=true; [ "$a" = "^gpu$" ] && gpu=true; done\n'
            'for a in "$@"; do [ "$a" = --show-only=json-v1 ] && [ "$PARTITION_MODE" = showonly ] && exit 1; done\n'
            'if [ "$listing" = true ] && [ "$gpu" = true ]; then\n'
            '  case "$PARTITION_MODE" in\n'
            '    fail) "$real" "$@" >/dev/null; exit 1 ;;\n'
            '    drop) "$real" "$@" | grep -v "t\\.d$"; exit "${PIPESTATUS[0]}" ;;\n'
            '    swap) "$real" "$@" | sed "s/: t\\.d$/: t.a/"; exit "${PIPESTATUS[0]}" ;;\n'
            # gap: drops a name and its count, so only the union check sees it.
            '    gap) "$real" "$@" | grep -v "t\\.d$" | sed "s/^Total Tests: 2$/Total Tests: 1/"; exit "${PIPESTATUS[0]}" ;;\n'
            # total: a wrong total over the right names, so only the count check sees it.
            '    total) "$real" "$@" | sed "s/^Total Tests: 2$/Total Tests: 3/"; exit "${PIPESTATUS[0]}" ;;\n'
            '  esac\n'
            'fi\n'
            'exec "$real" "$@"\n')
        wrapper.chmod(0o755)
        result = subprocess.run(
            ["bash", "-e", "-c", script], cwd=work, capture_output=True, text=True,
            env={**os.environ, "PATH": f"{wrapper.parent}{os.pathsep}{os.environ['PATH']}",
                 "PARTITION_MODE": mode, "CTEST_PARALLEL_SETTING": "split", "RUNNER_TEMP": str(work)})
        out = result.stdout + result.stderr
        if not expect_success:
            self.assertNotEqual(result.returncode, 0, out)
            return out
        self.assertEqual(result.returncode, 0, out)
        for name in tests:
            self.assertEqual(len(re.findall(rf"\b{re.escape(name)}\b \.+\s+Passed", out)), 1, (mode, name, out))
        return out

    def test_scheduling_constraints_across_the_split_run_serially(self) -> None:
        # Each constraint two ctest processes cannot enforce between them
        # sends the pass to the serial run, which still runs every test once.
        for label, extra in (
            ("run-serial", "set_tests_properties(t.c PROPERTIES RUN_SERIAL TRUE)\n"),
            ("resource-lock", "set_tests_properties(t.a t.c PROPERTIES RESOURCE_LOCK dev)\n"),
            ("depends", "set_tests_properties(t.a PROPERTIES DEPENDS t.c)\n"),
            ("multi-value", 'set_tests_properties(t.a PROPERTIES DEPENDS "t.b;t.c")\n'),
        ):
            with self.subTest(constraint=label):
                out = self.run_step("pass", extra=extra)
                self.assertIn("scheduling constraints cross the split", out)
                self.assertNotIn("ctest gpu tests", out)

    def test_constraints_within_one_side_keep_the_split(self) -> None:
        out = self.run_step("pass", extra="set_tests_properties(t.a t.b PROPERTIES RESOURCE_LOCK dev)\n"
                                          "set_tests_properties(t.d PROPERTIES DEPENDS t.c)\n")
        self.assertNotIn("scheduling constraints cross", out)
        self.assertIn("ctest gpu tests", out)

    def test_an_unreadable_constraint_listing_runs_serially(self) -> None:
        out = self.run_step("showonly")
        self.assertIn("scheduling constraints cross the split (or cannot be read)", out)

    def test_an_empty_serial_remainder_is_an_error_unless_run_first_took_everything(self) -> None:
        # No tests at all: the serial pass must fail, not report `complete`.
        out = self.run_step("pass", tests=[], classes={"pr-fast": [], "gpu": [], "slow": []}, expect_success=False)
        self.assertNotIn("run-first covered every test", out)
        # Every test in run-first: nothing is left, and that is a pass.
        out = self.run_step("pass", run_first=self.TESTS)
        self.assertIn("run-first covered every test", out)

    def test_a_correct_listing_splits(self) -> None:
        # Control: the wrapper itself leaves a correct listing alone.
        out = self.run_step("pass")
        self.assertNotIn("running them serially", out)
        self.assertIn("ctest gpu tests", out)

    def test_a_failed_partial_or_inconsistent_listing_runs_serially(self) -> None:
        for mode in ("fail", "drop", "swap", "gap", "total"):
            with self.subTest(mode=mode):
                out = self.run_step(mode)
                self.assertIn("running them serially", out)
                self.assertNotIn("ctest gpu tests", out)


def running_ctest_lines(step: str) -> list[str]:
    """Every ctest invocation in a step that runs tests (not -N listings)."""
    # Join `\` continuations, so a flag on a later line belongs to its command.
    joined = re.sub(r"\\\n\s*", " ", step)
    lines = [line.strip() for line in joined.splitlines() if re.search(r"\bctest --test-dir build-gpu\b", line)]
    return [line for line in lines if " -N " not in f" {line} "]


class GpuTestsNeverOverlapTest(unittest.TestCase):
    """No two gpu-labelled tests run at once, at any parallel level."""

    def test_every_running_ctest_that_can_run_a_gpu_test_is_pinned_to_one_job(self) -> None:
        lines = running_ctest_lines(workflow_step(FULL_STEP))
        self.assertGreaterEqual(len(lines), 4, lines)  # control: run-first, serial, gpu, other
        other_runs = [line for line in lines if '"$other_label"' in line]
        self.assertEqual(len(other_runs), 1, lines)
        for line in lines:
            if line in other_runs:
                # The pr-fast and slow process, which no gpu test reaches.
                self.assertIn(' -j"$other_jobs" ', f" {line} ", line)
                self.assertNotRegex(line, r"(?:^|\s)(?:-j(?!\"\$other_jobs\")\S*|--parallel)", line)
                continue
            self.assertIn(" -j1 ", f" {line} ", line)
            self.assertNotRegex(line, r"(?:^|\s)(?:-j(?!1\b)\S*|--parallel)", line)
        gpu_runs = [line for line in lines if '"$gpu_label"' in line]
        self.assertEqual(len(gpu_runs), 1, lines)

    def other_jobs(self, setting: str | None, build_jobs: str | None) -> str:
        step = workflow_step(FULL_STEP)
        body = step.split("        run: |\n", 1)[1]
        script = "\n".join(line[10:] for line in body.splitlines())
        block = script[script.index('case "${CTEST_OTHER_JOBS_SETTING:-}" in'):]
        block = block[:block.index("\nesac\n") + len("\nesac\n")]
        env = {k: v for k, v in os.environ.items() if k not in ("CTEST_OTHER_JOBS_SETTING", "VELLUM_BUILD_JOBS")}
        if setting is not None:
            env["CTEST_OTHER_JOBS_SETTING"] = setting
        if build_jobs is not None:
            env["VELLUM_BUILD_JOBS"] = build_jobs
        return subprocess.run(["bash", "-c", "set -uo pipefail\n" + block + 'echo "$other_jobs"'],
                              env=env, check=True, capture_output=True, text=True).stdout.strip()

    def test_the_other_process_runs_at_most_two_tests_at_once(self) -> None:
        self.assertIn("CTEST_OTHER_JOBS_SETTING: ${{ vars.VELLUM_CTEST_OTHER_JOBS }}", workflow_step(FULL_STEP))
        # Unset: two on a runner with at least 6 build jobs, one otherwise.
        for build_jobs, expected in (("7", "2"), ("6", "2"), ("5", "1"), ("3", "1"), ("", "1"),
                                     (None, "1"), ("x", "1"), ("16", "2")):
            with self.subTest(build_jobs=build_jobs):
                self.assertEqual(self.other_jobs(None, build_jobs), expected)
        # The variable pins 1 or 2; anything else falls back to the default.
        for setting, build_jobs, expected in (("1", "7", "1"), ("2", "3", "2"), ("4", "7", "2"),
                                              ("4", "3", "1"), ("0", "7", "2"), ("", "7", "2")):
            with self.subTest(setting=setting, build_jobs=build_jobs):
                self.assertEqual(self.other_jobs(setting, build_jobs), expected)

    def test_a_step_without_the_pin_is_caught(self) -> None:
        # Negative control: the same check on the step with -j1 removed.
        step = workflow_step(FULL_STEP).replace(" -j1 ", " ")
        self.assertTrue([line for line in running_ctest_lines(step) if " -j1 " not in f" {line} "])
        # And on one whose gpu process takes the other process's job count.
        step = workflow_step(FULL_STEP).replace('-j1 ${excl[@]+"${excl[@]}"} -L "$gpu_label"',
                                                '-j"$other_jobs" ${excl[@]+"${excl[@]}"} -L "$gpu_label"')
        self.assertNotEqual(step, workflow_step(FULL_STEP))
        gpu_runs = [line for line in running_ctest_lines(step) if '"$gpu_label"' in line]
        self.assertTrue([line for line in gpu_runs if " -j1 " not in f" {line} "])

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_gpu_tests_run_one_at_a_time_beside_the_other_process(self) -> None:
        step = workflow_step(FULL_STEP)
        body = step.split("        run: |\n", 1)[1]
        script = "\n".join(line[10:] for line in body.splitlines()).split("./build-gpu/apps/gpu-native", 1)[0]
        tmp = Path(tempfile.mkdtemp(prefix="vellum-overlap-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        log = tmp / "times.log"
        gpu = ["g.a", "g.b", "g.c", "g.d"]
        other = ["o.a", "o.b", "o.c", "o.d"]

        def run(classes: dict[str, list[str]], both: str = "", run_first: list[str] | None = None,
                build_jobs: str = "1") -> tuple[int, str, dict[str, tuple[float, float]]]:
            source = tmp / f"src{len(list(tmp.iterdir()))}"
            (source / "cmake").mkdir(parents=True)
            shutil.copy(MODULE, source / "cmake" / "VellumTestClasses.cmake")
            (source / "ctest_classes.json").write_text(json.dumps(
                {"schema": "vellum.ctest-classes.v1", "classes": classes}))
            stamp = "python3 -c \"import sys,time;open(sys.argv[1],'a').write(sys.argv[2]+' '+str(time.monotonic())+chr(10))\""
            (source / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.24)\nproject(vellum NONE)\nenable_testing()\n"
                + "".join(f'add_test(NAME {t} COMMAND sh -c "{stamp.replace(chr(34), chr(92) + chr(34))} {log} start-{t}; '
                          f'sleep 0.4; {stamp.replace(chr(34), chr(92) + chr(34))} {log} end-{t}")\n'
                          for t in gpu + other)
                + (f"set_tests_properties({both} PROPERTIES LABELS gpu)\n" if both else "")
                + "include(cmake/VellumTestClasses.cmake)\n"
                'vellum_apply_test_classes("${CMAKE_CURRENT_SOURCE_DIR}/ctest_classes.json")\n')
            work = tmp / f"work-{source.name}"
            (work / "scripts").mkdir(parents=True)
            shutil.copy(SELECTION, work / "scripts" / "ctest_selection.py")
            shutil.copy(SPLIT_SAFE, work / "scripts" / "ctest_split_safe.py")
            (work / "scripts" / "ctest_classes.json").write_text(json.dumps(
                {"schema": "vellum.ctest-classes.v1", "classes": classes,
                 **({"run-first": run_first} if run_first else {})}))
            subprocess.run([CMAKE, "-S", str(source), "-B", str(work / "build-gpu")], check=True,
                           capture_output=True, env={**os.environ, "VELLUM_UNLISTED_TEST_POLICY": "fail"})
            if log.exists():
                log.unlink()
            result = subprocess.run(
                ["bash", "-e", "-c", script], cwd=work, capture_output=True, text=True,
                env={**{k: v for k, v in os.environ.items() if k != "CTEST_OTHER_JOBS_SETTING"},
                     "CTEST_PARALLEL_SETTING": "split", "RUNNER_TEMP": str(work),
                     "CTEST_PARALLEL_LEVEL": "4", "GITHUB_EVENT_NAME": "push", "VELLUM_BUILD_JOBS": build_jobs})
            spans: dict[str, list[float]] = {}
            for line in log.read_text().splitlines() if log.exists() else []:
                mark, when = line.split()
                kind, name = mark.split("-", 1)
                spans.setdefault(name, [0.0, 0.0])[0 if kind == "start" else 1] = float(when)
            return result.returncode, result.stdout + result.stderr, {k: (v[0], v[1]) for k, v in spans.items()}

        def overlaps(a: tuple[float, float], b: tuple[float, float]) -> bool:
            return a[0] < b[1] and b[0] < a[1]

        classes = {"pr-fast": other[:2], "gpu": gpu, "slow": other[2:]}
        code, out, spans = run(classes)
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(spans), sorted(gpu + other), out)
        self.assertIn("ctest gpu tests", out)  # control: the split path ran
        for i, a in enumerate(gpu):
            for b in gpu[i + 1:]:
                self.assertFalse(overlaps(spans[a], spans[b]), (a, b, spans))
        # Control: the two processes really ran at the same time, so the
        # check above would see an overlap if the gpu process ran in parallel.
        self.assertTrue(any(overlaps(spans[g], spans[o]) for g in gpu for o in other), spans)

        # On a runner with 6 or more build jobs the pr-fast and slow tests
        # run two at a time, and the gpu tests still one at a time.
        code, out, spans = run(classes, build_jobs="8")
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(spans), sorted(gpu + other), out)
        self.assertIn("pr-fast and slow tests 2 at a time", out)
        for i, a in enumerate(gpu):
            for b in gpu[i + 1:]:
                self.assertFalse(overlaps(spans[a], spans[b]), ("j2", a, b, spans))
        # Control: two of the other tests really overlapped.
        self.assertTrue(any(overlaps(spans[a], spans[b]) for i, a in enumerate(other) for b in other[i + 1:]),
                        spans)

        # The run-first pass runs its gpu tests one at a time too.
        code, out, spans = run(classes, run_first=["g.a", "g.b"])
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(spans), sorted(gpu + other), out)
        for i, a in enumerate(gpu):
            for b in gpu[i + 1:]:
                self.assertFalse(overlaps(spans[a], spans[b]), ("run-first", a, b, spans))

        # A test that also carries the gpu label never reaches the other
        # process: the overlap check sends the whole pass to the serial run.
        code, out, spans = run(classes, both="o.a")
        self.assertEqual(code, 0, out)
        self.assertIn("running them serially", out)
        names = sorted(spans)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                self.assertFalse(overlaps(spans[a], spans[b]), (a, b, spans))


class SplitSafeTest(unittest.TestCase):
    """scripts/ctest_split_safe.py reads ctest's JSON registry."""

    def verdict(self, tests: list[dict], a: list[str], b: list[str]) -> int:
        tmp = Path(tempfile.mkdtemp(prefix="vellum-safe-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "t.json").write_text(json.dumps({"tests": tests}))
        (tmp / "a").write_text("\n".join(a))
        (tmp / "b").write_text("\n".join(b))
        return subprocess.run([sys.executable, "-I", str(SPLIT_SAFE), str(tmp / "t.json"), str(tmp / "a"), str(tmp / "b")],
                              capture_output=True, text=True).returncode

    def test_verdicts(self) -> None:
        def test(name, **props):
            return {"name": name, "properties": [{"name": k, "value": v} for k, v in props.items()]}
        self.assertEqual(self.verdict([test("x"), test("y")], ["x"], ["y"]), 0)
        self.assertEqual(self.verdict([test("x", RUN_SERIAL=True), test("y")], ["x"], ["y"]), 1)
        self.assertEqual(self.verdict([test("x", RUN_SERIAL=False), test("y")], ["x"], ["y"]), 0)
        self.assertEqual(self.verdict([test("x", RESOURCE_LOCK=["l"]), test("y", RESOURCE_LOCK=["l"])], ["x"], ["y"]), 1)
        self.assertEqual(self.verdict([test("x", RESOURCE_LOCK=["l"]), test("y", RESOURCE_LOCK=["l"])], ["x", "y"], []), 0)
        self.assertEqual(self.verdict([test("x", FIXTURES_SETUP=["f"]), test("y", FIXTURES_REQUIRED=["f"])], ["x"], ["y"]), 1)
        self.assertEqual(self.verdict([test("x", DEPENDS=["y"]), test("y")], ["x"], ["y"]), 1)
        self.assertEqual(self.verdict([test("x", DEPENDS=["y"]), test("y")], ["x", "y"], []), 0)
        # Multi-value properties: as arrays (what ctest prints) or as `;` strings.
        self.assertEqual(self.verdict([test("x", DEPENDS=["z", "y"]), test("y")], ["x"], ["y"]), 1)
        self.assertEqual(self.verdict([test("x", DEPENDS="z;y"), test("y")], ["x"], ["y"]), 1)
        self.assertEqual(self.verdict([test("x", RESOURCE_LOCK="a;l"), test("y", RESOURCE_LOCK="l;b")], ["x"], ["y"]), 1)
        self.assertEqual(self.verdict("not-a-list", ["x"], ["y"]), 2)  # type: ignore[arg-type]


class CtestSelectionTest(unittest.TestCase):
    """scripts/ctest_selection.py reads the manifest's optional test lists."""

    def select(self, document, key="cheap-lane-extra", *flags):
        tmp = Path(tempfile.mkdtemp(prefix="vellum-select-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        manifest = tmp / "classes.json"
        manifest.write_text(document if isinstance(document, str) else json.dumps(document))
        result = subprocess.run([sys.executable, "-I", str(SELECTION), key, str(manifest), *flags],
                                capture_output=True, text=True)
        return result.returncode, result.stdout.split(), result.stderr

    def test_lists_and_regex(self) -> None:
        doc = {"schema": "vellum.ctest-classes.v1", "classes": {},
               "cheap-lane-extra": ["vellum.a-b", "vellum.c+d"]}
        self.assertEqual(self.select(doc)[:2], (0, ["vellum.a-b", "vellum.c+d"]))
        self.assertEqual(self.select(doc, "cheap-lane-extra", "--regex")[:2],
                         (0, [r"^(vellum\.a-b|vellum\.c\+d)$"]))

    def test_absent_unreadable_or_foreign_manifests_select_nothing(self) -> None:
        for document in ({"schema": "vellum.ctest-classes.v1", "classes": {}}, "", "{not json",
                         {"schema": "other", "cheap-lane-extra": ["vellum.a"]}, []):
            with self.subTest(document=document):
                code, names, err = self.select(document)
                self.assertEqual((code, names), (0, []), err)

    def test_a_malformed_list_is_an_error_not_a_partial_selection(self) -> None:
        for bad in ("vellum.a", ["vellum.a", 3], ["vellum.a", "vellum.a"], ["x y"], ["a|b"], [""]):
            with self.subTest(bad=bad):
                doc = {"schema": "vellum.ctest-classes.v1", "classes": {}, "cheap-lane-extra": bad}
                self.assertEqual(self.select(doc)[0], 2)
        self.assertEqual(self.select({"schema": "vellum.ctest-classes.v1"}, "no-such-list")[0], 2)

    @HAS_MANIFEST
    def test_the_manifest_lists_registered_slow_tests_and_a_known_failer(self) -> None:
        document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        extra, first = document.get("cheap-lane-extra", []), document.get("run-first", [])
        registered = registered_tests()
        for name in extra + first:
            self.assertIn(name, registered, name)
        self.assertFalse(set(extra) - set(document["classes"]["slow"]), "extras are slow-class tests")
        self.assertTrue({"vellum.mirror-install-consumer", "vellum.design-emitter-conformance"} <= set(extra))
        self.assertTrue(set(extra) <= set(first), "the cheap lane's extras also lead the full proof")
        self.assertEqual(self.select(document, "run-first")[1], first)


class CheapLaneConsumersTest(unittest.TestCase):
    """The cheap lane runs the base's cheap-lane-extra tests after pr-fast."""

    def run_step(self, base_manifest, *, built=None, failing=(), base_has_script=True):
        step = workflow_step(CHEAP_STEP)
        lines: list[str] = []
        for line in step.split("        run: |\n", 1)[1].splitlines():
            if line.strip() and not line.startswith(" " * 10):
                break
            lines.append(line[10:])
        tmp = Path(tempfile.mkdtemp(prefix="vellum-cheap-extra-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        (tmp / "base.json").write_text(base_manifest if isinstance(base_manifest, str) else json.dumps(base_manifest))
        calls = tmp / "calls"
        # git: only `show <base>:<path>` is read, from the base's files.
        git = bin_dir / "git"
        git.write_text(
            "#!/bin/sh\n"
            f'printf \'%s\\n\' "$2" >> {shlex_quote(str(tmp / "git-refs"))}\n'
            'case "$2" in\n'
            f'  *:scripts/ctest_selection.py) {"cat " + shlex_quote(str(SELECTION)) if base_has_script else "exit 1"} ;;\n'
            f'  *:scripts/ctest_classes.json) cat {shlex_quote(str(tmp / "base.json"))} ;;\n'
            "  *) exit 1 ;;\nesac\n")
        # ctest: -N reports how many of the listed tests the build has.
        ctest = bin_dir / "ctest"
        have = len(built) if built is not None else 2
        fail = "|".join(failing)
        ctest.write_text(
            "#!/bin/sh\n"
            f'printf \'%s\\n\' "$*" >> {shlex_quote(str(calls))}\n'
            f'case " $* " in *" -N "*) echo "Total Tests: {have}"; exit 0 ;; esac\n'
            f'case "$*" in *{"-L pr-fast" if "pr-fast" in fail else "NEVER-MATCHES"}*) exit 1 ;; esac\n'
            f'case "$*" in *{"-R" if "extra" in fail else "NEVER-MATCHES"}*) exit 1 ;; esac\n'
            "exit 0\n")
        for tool in (git, ctest):
            tool.chmod(0o755)
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "RUNNER_TEMP": str(tmp),
               "GITHUB_SHA": "deadbeef", "CTEST_PARALLEL_SETTING": "off"}
        result = subprocess.run(["bash", "-e", "-c", "\n".join(lines)], cwd=tmp, capture_output=True,
                                text=True, env=env)
        refs = tmp / "git-refs"
        self.git_refs = refs.read_text(encoding="utf-8").split() if refs.exists() else []
        recorded = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
        return result.returncode, recorded, result.stdout + result.stderr

    EXTRA = {"schema": "vellum.ctest-classes.v1", "classes": {},
             "cheap-lane-extra": ["vellum.mirror-install-consumer", "vellum.design-emitter-conformance"]}

    def test_the_base_list_runs_after_pr_fast(self) -> None:
        code, calls, out = self.run_step(self.EXTRA)
        self.assertEqual(code, 0, out)
        runs = [c for c in calls if " -N " not in f" {c} "]
        self.assertEqual(len(runs), 2, calls)
        self.assertIn("-L pr-fast", runs[0])
        self.assertIn(r"-R ^(vellum\.mirror-install-consumer|vellum\.design-emitter-conformance)$", runs[1])
        self.assertIn("--no-tests=error", runs[1])
        # Both files are read from the base (first parent), never the pull request.
        self.assertEqual(sorted(set(self.git_refs)),
                         ["deadbeef^1:scripts/ctest_classes.json", "deadbeef^1:scripts/ctest_selection.py"])

    def test_a_base_without_the_list_or_the_script_runs_pr_fast_alone(self) -> None:
        for kwargs in ({"base_manifest": {"schema": "vellum.ctest-classes.v1", "classes": {}}},
                       {"base_manifest": self.EXTRA, "base_has_script": False}):
            with self.subTest(kwargs=kwargs):
                code, calls, out = self.run_step(**kwargs)
                self.assertEqual(code, 0, out)
                self.assertEqual(len(calls), 1, calls)
                self.assertIn("-L pr-fast", calls[0])

    def test_a_failure_in_either_selection_fails_the_step(self) -> None:
        for failing in (("pr-fast",), ("extra",)):
            with self.subTest(failing=failing):
                code, calls, out = self.run_step(self.EXTRA, failing=failing)
                self.assertNotEqual(code, 0, out)
        # pr-fast failing does not stop the consumers from running.
        _, calls, _ = self.run_step(self.EXTRA, failing=("pr-fast",))
        self.assertTrue(any("-R" in c and "-N" not in c.split() for c in calls), calls)

    def test_a_listed_test_the_build_lacks_fails_the_step(self) -> None:
        code, calls, out = self.run_step(self.EXTRA, built=["only-one"])
        self.assertNotEqual(code, 0)
        self.assertIn("1 of the 2 tests", out)
        self.assertFalse([c for c in calls if "-R" in c and "-N" not in c.split()], calls)

    def test_a_malformed_base_list_fails_the_step(self) -> None:
        code, _, out = self.run_step({**self.EXTRA, "cheap-lane-extra": "vellum.a"})
        self.assertNotEqual(code, 0)
        self.assertIn("malformed", out)


def shlex_quote(text: str) -> str:
    import shlex
    return shlex.quote(text)


def setting_for(event: str, variable: str = "", dispatch_input: str = "off") -> str:
    """Evaluate the full proof's CTEST_PARALLEL_SETTING expression.

    GitHub's `&&` and `||` return an operand, and an empty string is false,
    exactly like Python's `and` and `or`, so the expression is translated
    token by token rather than restated."""
    step = workflow_step(FULL_STEP)
    found = re.search(r"CTEST_PARALLEL_SETTING: \$\{\{ (.+) \}\}\n", step)
    assert found, "the full proof no longer sets CTEST_PARALLEL_SETTING"
    expression = found.group(1)
    names = {"github.event_name": "event", "inputs.ctest_parallel": "dispatch_input",
             "vars.VELLUM_CTEST_PARALLEL": "variable"}
    tokens = re.findall(r"'[^']*'|&&|\|\||==|[()]|[A-Za-z_][A-Za-z0-9_.]*", expression)
    assert "".join(tokens) == expression.replace(" ", ""), expression
    translated = " ".join({"&&": "and", "||": "or"}.get(t, names.get(t, t)) for t in tokens)
    assert not set(re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", translated)) - {
        "and", "or", "event", "dispatch_input", "variable"} - {t.strip("'") for t in tokens if t.startswith("'")}, translated
    return eval(translated, {"__builtins__": {}},  # noqa: S307 - a fixed, checked token set
                {"event": event, "dispatch_input": dispatch_input, "variable": variable})


class ParallelDefaultTest(unittest.TestCase):
    """The full proof splits on pull requests and queue runs unless told otherwise."""

    def test_pull_requests_and_queue_runs_split_by_default(self) -> None:
        for event in ("pull_request", "merge_group"):
            self.assertEqual(setting_for(event), "split", event)

    def test_trusted_runs_stay_serial_by_default(self) -> None:
        for event in ("push", "schedule"):
            self.assertEqual(setting_for(event), "off", event)
        # A dispatch takes its own input, whose default is off.
        self.assertEqual(setting_for("workflow_dispatch"), "off")
        self.assertEqual(setting_for("workflow_dispatch", dispatch_input="split"), "split")
        # The dispatch input outranks a conflicting repository variable.
        self.assertEqual(setting_for("workflow_dispatch", dispatch_input="off", variable="split"), "off")
        self.assertEqual(setting_for("workflow_dispatch", dispatch_input="split", variable="off"), "split")

    def test_the_variable_overrides_every_event(self) -> None:
        for event in ("pull_request", "merge_group", "push", "schedule"):
            for value in ("off", "split", "on"):
                self.assertEqual(setting_for(event, variable=value), value, (event, value))

    def test_the_evaluator_sees_a_changed_default(self) -> None:
        # Negative control: the same evaluation of an expression that never
        # splits by default reads `off` for a pull request.
        step = workflow_step(FULL_STEP)
        with mock.patch(f"{__name__}.workflow_step", return_value=step.replace("&& 'split')", "&& 'off')")):
            self.assertEqual(setting_for("pull_request"), "off")


class CheapLaneParallelTest(unittest.TestCase):
    """The pr-fast step runs ctest in parallel only for the level `on`."""

    def run_step(self, setting: str, exit_status: int = 0, mutate=None) -> tuple[int, list[str]]:
        step = workflow_step(CHEAP_STEP)
        if mutate is not None:
            step = mutate(step)
        lines: list[str] = []
        for line in step.split("        run: |\n", 1)[1].splitlines():
            if line.strip() and not line.startswith(" " * 10):
                break  # a comment or key at step indentation ends the block
            lines.append(line[10:])
        script = "\n".join(lines)
        tmp = Path(tempfile.mkdtemp(prefix="vellum-cheap-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        record = tmp / "ctest-args"
        stub = tmp / "bin" / "ctest"
        stub.parent.mkdir()
        stub.write_text(f'#!/bin/sh\nprintf \'%s\\n\' "$@" > "{record}"\nexit {exit_status}\n')
        stub.chmod(0o755)
        env = {**os.environ, "CTEST_PARALLEL_SETTING": setting, "PATH": f"{stub.parent}{os.pathsep}{os.environ['PATH']}"}
        result = subprocess.run(["bash", "-e", "-c", script], cwd=tmp, capture_output=True, text=True, env=env)
        return result.returncode, record.read_text(encoding="utf-8").split() if record.exists() else []

    def test_only_the_level_on_runs_four_jobs(self) -> None:
        code, args = self.run_step("on")
        self.assertEqual(code, 0)
        # Control: the step really invoked the stub, and with the lane's own selection.
        self.assertEqual(args[:5], ["--test-dir", "build-cheap", "-L", "pr-fast", "--no-tests=error"])
        self.assertIn("--output-on-failure", args)
        self.assertIn("-j4", args)
        self.assertEqual(args.count("-j4"), 1)

    def test_every_other_setting_stays_serial(self) -> None:
        for setting in ("split", "off", "", "bogus", "ON", "yes"):
            with self.subTest(setting=setting):
                code, args = self.run_step(setting)
                self.assertEqual(code, 0)
                self.assertIn("pr-fast", args)  # control: ctest ran
                self.assertFalse([a for a in args if a.startswith("-j")], args)

    def test_a_failing_ctest_fails_the_step_for_every_setting(self) -> None:
        for setting in ("on", "off", "split", ""):
            with self.subTest(setting=setting):
                code, args = self.run_step(setting, exit_status=3)
                self.assertNotEqual(code, 0)
                self.assertIn("pr-fast", args)

    def test_a_step_that_always_or_never_parallelizes_is_caught(self) -> None:
        # Negative controls: the same runs against a step with -j4 for every
        # setting, and against one that never passes it.
        always = lambda step: step.replace("${parallel:+-j4}", "-j4")  # noqa: E731
        never = lambda step: step.replace("${parallel:+-j4}", "")  # noqa: E731
        self.assertNotEqual(workflow_step(CHEAP_STEP), always(workflow_step(CHEAP_STEP)))
        _, off_args = self.run_step("off", mutate=always)
        self.assertIn("-j4", off_args)
        _, on_args = self.run_step("on", mutate=never)
        self.assertNotIn("-j4", on_args)


if __name__ == "__main__":
    unittest.main()
