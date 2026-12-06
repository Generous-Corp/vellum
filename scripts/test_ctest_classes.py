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


def running_ctest_lines(step: str) -> list[str]:
    """Every ctest invocation in a step that runs tests (not -N listings)."""
    # Join `\` continuations, so a flag on a later line belongs to its command.
    joined = re.sub(r"\\\n\s*", " ", step)
    lines = [line.strip() for line in joined.splitlines() if re.search(r"\bctest --test-dir build-gpu\b", line)]
    return [line for line in lines if " -N " not in f" {line} "]


class GpuTestsNeverOverlapTest(unittest.TestCase):
    """No two gpu-labelled tests run at once, at any parallel level."""

    def test_every_running_ctest_in_the_full_proof_is_pinned_to_one_job(self) -> None:
        lines = running_ctest_lines(workflow_step(FULL_STEP))
        self.assertGreaterEqual(len(lines), 4, lines)  # control: run-first, serial, gpu, other
        for line in lines:
            self.assertIn(" -j1 ", f" {line} ", line)
            self.assertNotRegex(line, r"(?:^|\s)(?:-j(?!1\b)\S*|--parallel)", line)
        gpu_runs = [line for line in lines if '"$gpu_label"' in line]
        self.assertEqual(len(gpu_runs), 1, lines)

    def test_a_step_without_the_pin_is_caught(self) -> None:
        # Negative control: the same check on the step with -j1 removed.
        step = workflow_step(FULL_STEP).replace(" -j1 ", " ")
        self.assertTrue([line for line in running_ctest_lines(step) if " -j1 " not in f" {line} "])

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

        def run(classes: dict[str, list[str]], both: str = "",
                run_first: list[str] | None = None) -> tuple[int, str, dict[str, tuple[float, float]]]:
            source = tmp / f"src{len(list(tmp.iterdir()))}"
            (source / "cmake").mkdir(parents=True)
            shutil.copy(MODULE, source / "cmake" / "VellumTestClasses.cmake")
            (source / "ctest_classes.json").write_text(json.dumps(
                {"schema": "vellum.ctest-classes.v1", "classes": classes}))
            stamp = "python3 -c \"import sys,time;open(sys.argv[1],'a').write(sys.argv[2]+' '+str(time.time())+chr(10))\""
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
            (work / "scripts" / "ctest_classes.json").write_text(json.dumps(
                {"schema": "vellum.ctest-classes.v1", "classes": classes,
                 **({"run-first": run_first} if run_first else {})}))
            subprocess.run([CMAKE, "-S", str(source), "-B", str(work / "build-gpu")], check=True,
                           capture_output=True, env={**os.environ, "VELLUM_UNLISTED_TEST_POLICY": "fail"})
            if log.exists():
                log.unlink()
            result = subprocess.run(
                ["bash", "-e", "-c", script], cwd=work, capture_output=True, text=True,
                env={**os.environ, "CTEST_PARALLEL_SETTING": "split", "RUNNER_TEMP": str(work),
                     "CTEST_PARALLEL_LEVEL": "4", "GITHUB_EVENT_NAME": "push"})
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


LANES = ROOT / "scripts" / "run_ci_lane.py"
CLAIM = {"events": ["pull_request", "merge_group"],
         "workflow": ".github/workflows/provenance.yml", "job": "provenance-verify"}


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


def cmake_test_commands(root: Path = ROOT) -> dict[str, list[str]]:
    """The literal arguments of each add_test(NAME ... COMMAND ...), by name."""
    listing = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", "*CMakeLists.txt", "*.cmake"],
                             check=True, capture_output=True, text=True).stdout
    commands: dict[str, list[str]] = {}
    for relative in filter(None, listing.split("\0")):
        text = re.sub(r"(?m)^\s*#.*$", "", (root / relative).read_text(encoding="utf-8", errors="replace"))
        commands.update(parse_add_tests(text))
    return commands


def parse_add_tests(text: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for name, body in re.findall(r"add_test\(\s*NAME\s+(\S+)\s+(.*?)\)", text, re.DOTALL):
        found[name] = re.findall(r'"[^"]*"|\S+', body)
    return found


def mentions(name: str, root: Path = ROOT) -> int:
    """How often a test name appears as a token in the tracked CMake files."""
    listing = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", "*CMakeLists.txt", "*.cmake"],
                             check=True, capture_output=True, text=True).stdout
    pattern = re.compile(rf"(?<![A-Za-z0-9_.+-]){re.escape(name)}(?![A-Za-z0-9_.+-])")
    total = 0
    for relative in filter(None, listing.split("\0")):
        text = re.sub(r"(?m)^\s*#.*$", "", (root / relative).read_text(encoding="utf-8", errors="replace"))
        total += len(pattern.findall(text))
    return total


def runs_exactly(arguments: list[str], script: str) -> bool:
    """True when a test's add_test arguments run `python <script>` and nothing else."""
    return arguments == ["COMMAND", '"${Python3_EXECUTABLE}"', script,
                         "WORKING_DIRECTORY", '"${CMAKE_CURRENT_SOURCE_DIR}"']


class LinuxCoveredManifestTest(unittest.TestCase):
    """Every linux-covered test runs exactly the claimed script, and the claim holds."""

    @HAS_MANIFEST
    def test_each_covered_test_runs_only_its_claimed_script(self) -> None:
        document = json.loads(MANIFEST.read_text(encoding="utf-8"))
        covered = document.get("linux-covered", {})
        self.assertIn("vellum.provenance-unit", covered)  # control: the list is read
        commands = cmake_test_commands()
        claimed = subprocess.run(
            [sys.executable, "-I", str(SELECTION), "linux-covered", str(MANIFEST), "--base", str(MANIFEST),
             "--lanes", str(ROOT / "scripts" / "ci_lanes.json"), "--event", "merge_group"],
            check=True, capture_output=True, text=True).stdout.split()
        for name, script in covered.items():
            with self.subTest(test=name):
                self.assertIn(name, commands)
                self.assertTrue(runs_exactly(commands[name], script), commands[name])
                self.assertTrue((ROOT / script).is_file(), script)
                # The claim names a required Linux check (scripts/test_ci_lanes.py
                # proves that check really runs the script on both events).
                self.assertIn(name, claimed)
                self.assertIn(name, load_manifest()["slow"] + load_manifest()["pr-fast"],
                              "a covered test must not be a gpu test")

    @HAS_MANIFEST
    def test_each_covered_test_is_defined_once_and_named_nowhere_else(self) -> None:
        # A fixture, dependency or property naming a covered test would change
        # what the Mac runs once the test is left out; so would a second definition.
        covered = json.loads(MANIFEST.read_text(encoding="utf-8")).get("linux-covered", {})
        self.assertTrue(covered)  # control: the list is read
        self.assertGreater(mentions("vellum.rmlui.lua"), 1,
                         "control: the scan sees a name a property also uses")
        for name in covered:
            with self.subTest(test=name):
                self.assertEqual(mentions(name), 1, f"{name} must appear only in its add_test")

    def test_a_test_with_another_command_or_arguments_is_not_exact(self) -> None:
        # Negative controls for the command check.
        text = ('add_test(NAME a COMMAND "${Python3_EXECUTABLE}"\n    tools/t.py\n'
                '    WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")\n'
                'add_test(NAME b COMMAND "${Python3_EXECUTABLE}" tools/t.py --extra\n'
                '    WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")\n'
                'add_test(NAME c COMMAND "${Python3_EXECUTABLE}" tools/other.py\n'
                '    WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")\n'
                'add_test(NAME d COMMAND "${Python3_EXECUTABLE}" tools/t.py\n'
                '    WORKING_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}")\n')
        parsed = parse_add_tests(text)
        self.assertEqual({n: runs_exactly(a, "tools/t.py") for n, a in parsed.items()},
                         {"a": True, "b": False, "c": False, "d": False})


RECEIPT_STEP = "      - name: Record the tree this pull-request proof covered\n"


class ProofTreeReceiptTest(unittest.TestCase):
    """The proof-tree receipt carries what the ctest step left out."""

    def record(self, left_out: str | None, base: str | None) -> dict:
        step = workflow_step(RECEIPT_STEP)
        script = "\n".join(line[10:] for line in step.split("        run: |\n", 1)[1].splitlines())
        tmp = Path(tempfile.mkdtemp(prefix="vellum-receipt-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        run = lambda *a: subprocess.run(["git", "-C", str(tmp), *a], check=True,  # noqa: E731
                                        capture_output=True, text=True).stdout.strip()
        run("init", "-q")
        run("-c", "user.email=t@example.invalid", "-c", "user.name=t", "-c", "commit.gpgsign=false",
            "commit", "-q", "--allow-empty", "-m", "x")
        temp = tmp / "temp"
        temp.mkdir()
        if left_out is not None:
            (temp / "ctest-left-out").write_text(left_out)
        if base is not None:
            (temp / "ctest-left-out-base").write_text(base)
        result = subprocess.run(["bash", "-e", "-c", script], cwd=tmp, capture_output=True, text=True, env={
            **os.environ, "RUNNER_TEMP": str(temp), "GITHUB_SHA": run("rev-parse", "HEAD"),
            "GITHUB_EVENT_NAME": "pull_request", "GITHUB_REPOSITORY": "o/r",
            "GITHUB_RUN_ID": "5", "GITHUB_RUN_ATTEMPT": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads((temp / "gpu-proof-tree" / "gpu-proof-tree.json").read_text(encoding="utf-8"))

    def test_the_receipt_records_the_left_out_tests_and_their_base(self) -> None:
        receipt = self.record("vellum.provenance-unit\n", "d" * 40 + "\n")
        self.assertEqual(receipt["left_out"], ["vellum.provenance-unit"])
        self.assertEqual(receipt["left_out_base"], "d" * 40)
        receipt = self.record("", "")
        self.assertEqual((receipt["left_out"], receipt["left_out_base"]), ([], None))

    def test_a_missing_record_fails_the_step(self) -> None:
        with self.assertRaises(AssertionError):
            self.record(None, None)


class LinuxCoveredSelectionTest(unittest.TestCase):
    """ctest_selection.py linux-covered agrees with the base and the lane claims."""

    def select(self, head, base, lanes, event="pull_request"):
        tmp = Path(tempfile.mkdtemp(prefix="vellum-covered-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        files = {}
        for key, value in (("head", head), ("base", base), ("lanes", lanes)):
            files[key] = tmp / f"{key}.json"
            files[key].write_text(value if isinstance(value, str) else json.dumps(value))
        result = subprocess.run(
            [sys.executable, "-I", str(SELECTION), "linux-covered", str(files["head"]), "--base", str(files["base"]),
             "--lanes", str(files["lanes"]), "--event", event], capture_output=True, text=True)
        return result.returncode, result.stdout.split(), result.stderr

    @staticmethod
    def manifest(covered):
        return {"schema": "vellum.ctest-classes.v1", "classes": {}, "linux-covered": covered}

    @staticmethod
    def lanes(entry_extra=None, claim=CLAIM):
        entry = {"script": "tools/t.py", "isolated": True, "linux_covered": claim, **(entry_extra or {})}
        return {"schema": "vellum.ci-lanes.v1", "lanes": {"release-source": [entry]}, "elsewhere": {}}

    def test_a_test_both_sides_map_to_a_claimed_script_is_selected(self) -> None:
        doc = self.manifest({"vellum.t": "tools/t.py"})
        for event in ("pull_request", "merge_group"):
            self.assertEqual(self.select(doc, doc, self.lanes(), event)[:2], (0, ["vellum.t"]))

    def test_anything_short_of_full_agreement_selects_nothing(self) -> None:
        doc = self.manifest({"vellum.t": "tools/t.py"})
        cases = {
            "push": (doc, doc, self.lanes(), "push"),
            "dispatch": (doc, doc, self.lanes(), "workflow_dispatch"),
            "base lacks the list": (doc, {"schema": "vellum.ctest-classes.v1", "classes": {}}, self.lanes(), "pull_request"),
            "base unreadable": (doc, "", self.lanes(), "pull_request"),
            "base maps another script": (doc, self.manifest({"vellum.t": "tools/u.py"}), self.lanes(), "pull_request"),
            "claim misses the event": (doc, doc, self.lanes(claim={**CLAIM, "events": ["merge_group"]}), "pull_request"),
            "claim misses the queue": (doc, doc, self.lanes(claim={**CLAIM, "events": ["pull_request"]}), "pull_request"),
            "entry passes arguments": (doc, doc, self.lanes({"args": ["--x"]}), "pull_request"),
            "no claim": (doc, doc, {"schema": "vellum.ci-lanes.v1", "lanes": {"x": [{"script": "tools/t.py"}]},
                                    "elsewhere": {}}, "pull_request"),
        }
        for label, (head, base, lanes, event) in cases.items():
            with self.subTest(case=label):
                self.assertEqual(self.select(head, base, lanes, event)[:2], (0, []))

    def test_malformed_input_is_an_error(self) -> None:
        doc = self.manifest({"vellum.t": "tools/t.py"})
        for label, (head, lanes) in {
                "list, not object": (self.manifest(["vellum.t"]), self.lanes()),
                "absolute script": (self.manifest({"vellum.t": "/tmp/t.py"}), self.lanes()),
                "parent script": (self.manifest({"vellum.t": "../t.py"}), self.lanes()),
                "bad test name": (self.manifest({"a|b": "tools/t.py"}), self.lanes()),
                "claim on a push": (doc, self.lanes(claim={**CLAIM, "events": ["push"]})),
        }.items():
            with self.subTest(case=label):
                self.assertEqual(self.select(head, doc, lanes)[0], 2)


@unittest.skipUnless(CMAKE, "cmake is required")
class LinuxCoveredStepTest(unittest.TestCase):
    """The full proof leaves a covered test out only on pull requests and queue runs."""

    TESTS = ["t.a", "t.b", "t.c", "t.d", "t.e"]
    CLASSES = {"pr-fast": ["t.a", "t.b"], "gpu": ["t.c", "t.d"], "slow": ["t.e"]}

    def run_step(self, *, event: str, setting: str = "split", head_covered=None, base_covered=None,
                 run_first=None, origin_main: str | None = "base", claim=CLAIM) -> tuple[int, str]:
        step = workflow_step(FULL_STEP)
        body = step.split("        run: |\n", 1)[1]
        script = "\n".join(line[10:] for line in body.splitlines()).split("./build-gpu/apps/gpu-native", 1)[0]
        tmp = Path(tempfile.mkdtemp(prefix="vellum-covered-step-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        source = tmp / "src"
        (source / "scripts").mkdir(parents=True)
        (source / "cmake").mkdir()
        shutil.copy(MODULE, source / "cmake" / "VellumTestClasses.cmake")
        (source / "scripts" / "ctest_classes.json").write_text(json.dumps(
            {"schema": "vellum.ctest-classes.v1", "classes": self.CLASSES}))
        (source / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.24)\nproject(vellum NONE)\nenable_testing()\n"
            + "".join(f"add_test(NAME {t} COMMAND ${{CMAKE_COMMAND}} -E echo ran-{t})\n" for t in self.TESTS)
            + "include(cmake/VellumTestClasses.cmake)\n"
            'vellum_apply_test_classes("${CMAKE_CURRENT_SOURCE_DIR}/scripts/ctest_classes.json")\n')
        work = tmp / "work"
        (work / "scripts").mkdir(parents=True)
        shutil.copy(SELECTION, work / "scripts" / "ctest_selection.py")
        shutil.copy(LANES, work / "scripts" / "run_ci_lane.py")
        (work / "scripts" / "ci_lanes.json").write_text(json.dumps(
            {"schema": "vellum.ci-lanes.v1", "elsewhere": {},
             "lanes": {"release-source": [{"script": "tools/t.py", "isolated": True, "linux_covered": claim}]}}))

        def manifest(covered):
            return json.dumps({"schema": "vellum.ctest-classes.v1", "classes": self.CLASSES,
                               **({"run-first": run_first} if run_first is not None else {}),
                               **({"linux-covered": covered} if covered is not None else {})})

        git = lambda *args: subprocess.run(["git", "-C", str(work), *args], check=True,  # noqa: E731
                                           capture_output=True, text=True).stdout.strip()
        git("init", "-q")
        git("config", "user.email", "t@example.invalid")
        git("config", "user.name", "t")
        git("config", "commit.gpgsign", "false")
        (work / "scripts" / "ctest_classes.json").write_text(manifest(base_covered))
        git("add", "scripts")
        git("commit", "-q", "-m", "base")
        base = git("rev-parse", "HEAD")
        (work / "scripts" / "ctest_classes.json").write_text(manifest(head_covered))
        git("add", "scripts")
        git("commit", "-q", "--allow-empty", "-m", "head")
        head = git("rev-parse", "HEAD")
        if origin_main is not None:
            git("update-ref", "refs/remotes/origin/main", base if origin_main == "base" else head)
        subprocess.run([CMAKE, "-S", str(source), "-B", str(work / "build-gpu")], check=True,
                       capture_output=True, env={**os.environ, "VELLUM_UNLISTED_TEST_POLICY": "fail"})
        result = subprocess.run(
            ["bash", "-e", "-c", script], cwd=work, capture_output=True, text=True,
            env={**os.environ, "CTEST_PARALLEL_SETTING": setting, "RUNNER_TEMP": str(work),
                 "GITHUB_EVENT_NAME": event, "GITHUB_SHA": head})
        self.work, self.base = work, base
        return result.returncode, result.stdout + result.stderr

    def left_out(self) -> tuple[str, str]:
        return ((self.work / "ctest-left-out").read_text(encoding="utf-8"),
                (self.work / "ctest-left-out-base").read_text(encoding="utf-8"))

    def ran(self, out: str, name: str) -> int:
        return len(re.findall(rf"\b{re.escape(name)}\b \.+\s+Passed", out))

    COVERED = {"t.e": "tools/t.py"}

    def test_a_pull_request_or_queue_run_leaves_the_covered_test_out(self) -> None:
        for event in ("pull_request", "merge_group"):
            for setting in ("split", "off"):
                with self.subTest(event=event, setting=setting):
                    code, out = self.run_step(event=event, setting=setting,
                                              head_covered=self.COVERED, base_covered=self.COVERED)
                    self.assertEqual(code, 0, out)
                    self.assertEqual(self.ran(out, "t.e"), 0, out)
                    self.assertIn("Left to the required Linux check", out)
                    # The receipt inputs name the test and the base that chose it.
                    self.assertEqual(self.left_out(), ("t.e\n", self.base + "\n"))
                    for name in ("t.a", "t.b", "t.c", "t.d"):
                        self.assertEqual(self.ran(out, name), 1, name)
                    self.assertNotIn("running them serially", out)

    def test_every_other_case_runs_the_covered_test(self) -> None:
        cases = {
            "push": dict(event="push"),
            "schedule": dict(event="schedule"),
            "base lacks the entry": dict(event="pull_request", base_covered=None),
            "base maps another script": dict(event="pull_request", base_covered={"t.e": "tools/u.py"}),
            "queue run without main's tip": dict(event="merge_group", origin_main=None),
            "queue run on main's tip itself": dict(event="merge_group", origin_main="head"),
            "claim misses the event": dict(event="pull_request", claim={**CLAIM, "events": ["merge_group"]}),
        }
        for label, kwargs in cases.items():
            with self.subTest(case=label):
                kwargs = {"head_covered": self.COVERED, "base_covered": self.COVERED, **kwargs}
                code, out = self.run_step(**kwargs)
                self.assertEqual(code, 0, out)
                for name in self.TESTS:
                    self.assertEqual(self.ran(out, name), 1, (label, name, out))
                self.assertEqual(self.left_out(), ("", ""), label)

    def test_run_first_and_covered_tests_combine(self) -> None:
        code, out = self.run_step(event="pull_request", head_covered=self.COVERED, base_covered=self.COVERED,
                                  run_first=["t.c"])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.ran(out, "t.e"), 0, out)
        for name in ("t.a", "t.b", "t.c", "t.d"):
            self.assertEqual(self.ran(out, name), 1, name)

    def test_a_malformed_list_fails_the_step(self) -> None:
        code, out = self.run_step(event="pull_request", head_covered=["t.e"], base_covered=self.COVERED)
        self.assertNotEqual(code, 0, out)
        self.assertIn("linux-covered", out)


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
