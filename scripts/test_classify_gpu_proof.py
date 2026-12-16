#!/usr/bin/env python3
"""Tests for the GPU proof classifier and the workflow steps that run it."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "gpu-macos.yml"
SCRIPT = Path(__file__).with_name("classify_gpu_proof.py")
SPEC = importlib.util.spec_from_file_location("classify_gpu_proof", SCRIPT)
assert SPEC and SPEC.loader
classifier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(classifier)

CURSOR = "provenance/pulp-observatory/cursor.json"
REPORT = "provenance/pulp-observatory/reports/current.json"
EVENT = "provenance/pulp-observatory/events/vellum-abc.yaml"
SDK = "graphics/src/canvas.cpp"
# A fixture manifest: the cheap lane needs the base to list a pr-fast test.
CLASSES = json.dumps({"schema": "vellum.ctest-classes.v1",
                      "classes": {"pr-fast": ["vellum.a"], "gpu": [], "slow": []}})


# What each real defect changed, from the week's pull-request proofs whose only
# catch was the GPU: the early full proof must keep running for each of them.
GPU_ONLY_DEFECTS = {
    "html-import GPU capture": [
        "apps/app-host/CMakeLists.txt", "apps/app-host/test_html_import_geometry.py",
        "cli/vellum_web_backend.py", "packages/vellum-ui/src/design.js", "scripts/ci_lanes.json"],
    "retained-surface partial present": [
        "apps/app-host/main.mm", "docs/architecture/gpu-boundary.md",
        "graphics/src/skia_dawn_surface.mm", "graphics/tests/partial_present_test.cpp"],
    "graphics tests registered in CI": [
        "CMakeLists.txt", "graphics/CMakeLists.txt", "tools/mirror/VellumMirror.cmake"],
    "graphics tests registered in CI, damage": [
        "CMakeLists.txt", "graphics/CMakeLists.txt", "graphics/src/damage.cpp"],
    "render cache": [
        "graphics/include/vellum/graphics/damage.hpp", "graphics/src/render_cache.hpp",
        "graphics/tests/render_cache_gpu_test.cpp", "packages/vellum-ui/src/runtime.js"],
}


class EarlyProofTests(unittest.TestCase):
    def test_each_gpu_only_defect_runs_the_early_proof(self) -> None:
        for name, paths in GPU_ONLY_DEFECTS.items():
            with self.subTest(defect=name):
                early, reason = classifier.early_proof(paths, CLASSES)
                self.assertTrue(early, reason)

    def test_changes_the_cheap_lane_covers_stay_cheap(self) -> None:
        for paths in (
            ["docs/ci/local-first-actions.md"],
            ["scripts/ci_lanes.json", "scripts/test_gates.py"],
            ["framework/core/platform/src/alert.cpp", "provenance/framework/ports.json"],
            ["tools/provenance/observatory.py", ".github/workflows/provenance.yml"],
            ["packages/vellum-ui/src/design.js", "cli/vellum_web_backend.py"],
            ["CMakeLists.txt", "cmake/VellumTestClasses.cmake"],
            # The Vellum lead's rule set leaves rmlui/ to the cheap lane and the merge group.
            ["rmlui/src/soft_raster.hpp", "rmlui/tests/cpu_hash_test.cpp"],
        ):
            with self.subTest(paths=paths):
                early, reason = classifier.early_proof(paths, CLASSES)
                self.assertFalse(early, reason)

    def test_a_base_without_pr_fast_tests_runs_the_early_proof(self) -> None:
        for text in (None, "", "not json", "{}", json.dumps({"schema": "other", "classes": {"pr-fast": ["a"]}}),
                     json.dumps({"schema": "vellum.ctest-classes.v1", "classes": {"pr-fast": []}}),
                     json.dumps({"schema": "vellum.ctest-classes.v1", "classes": {"gpu": ["a"]}})):
            with self.subTest(text=text):
                early, reason = classifier.early_proof(["docs/a.md"], text)
                self.assertTrue(early, reason)

    def test_every_doubt_runs_the_early_proof(self) -> None:
        for paths in (
            [], [""], ["/graphics/x.cpp"], ["docs/../graphics/x.cpp"],
            ["scripts/classify_gpu_proof.py"], ["scripts/test_classify_gpu_proof.py"],
            [".github/workflows/gpu-macos.yml"],
            ["docs/a.md", "gpu-runtime/renderer-lock.json"],
            ["provenance/third-party-lock.json"],
            ["graphics/shaders/blur.wgsl"],
        ):
            with self.subTest(paths=paths):
                early, reason = classifier.early_proof(paths, CLASSES)
                self.assertTrue(early, reason)

    def test_a_changed_gpu_class_framework_test_runs_the_early_proof(self) -> None:
        classes = json.dumps({"schema": "vellum.ctest-classes.v1", "classes": {
            "pr-fast": ["vellum.a", "vellum.framework.cheap-thing"],
            "gpu": ["vellum.framework.plugin-view-host-reentrant-paint"],
            "slow": ["vellum.framework.slow-thing"]}})
        for path, expected in (
            ("tools/framework-tests/plugin_view_host_reentrant_paint_test.mm", True),
            # A new test the base does not class yet.
            ("tools/framework-tests/brand_new_test.cpp", True),
            ("tools/framework-tests/cheap_thing_test.cpp", False),
            ("tools/framework-tests/slow_thing_test.mm", False),
            # Not a test source: helpers and the registration file stay cheap.
            ("tools/framework-tests/framework_test.hpp", False),
            ("tools/framework-tests/CMakeLists.txt", False),
            # Product code the test exercises is outside this rule.
            ("framework/core/view/platform/mac/gpu_plugin_editor_host_mac.mm", False),
        ):
            with self.subTest(path=path):
                early, reason = classifier.early_proof([path], classes)
                self.assertEqual(early, expected, reason)

    def test_a_new_test_the_change_classes_pr_fast_stays_cheap(self) -> None:
        # The base does not know vellum.framework.brand-new; the change's own
        # manifest places it, and the cheap lane runs exactly its pr-fast class.
        base = json.dumps({"schema": "vellum.ctest-classes.v1", "classes": {
            "pr-fast": ["vellum.a"], "gpu": ["vellum.framework.gpu-thing"], "slow": []}})
        root = Path(tempfile.mkdtemp())
        new = "tools/framework-tests/brand_new_test.cpp"
        (root / new).parent.mkdir(parents=True)
        (root / new).write_text("// no clock here\n")
        clocked = "tools/framework-tests/clocked_new_test.mm"
        (root / clocked).write_text("auto t = std::chrono::steady_clock::now();\n")
        brand = "vellum.framework.brand-new"
        def head(**changes) -> str:
            document = {"schema": "vellum.ctest-classes.v1",
                        "classes": {"pr-fast": ["vellum.a", brand], "gpu": [], "slow": []}}
            for key, value in changes.items():
                document["classes" if key in ("classes",) else key.replace("_", "-")] = value
            return json.dumps(document)
        def classes(**named) -> dict:
            return {"pr-fast": ["vellum.a"], "gpu": [], "slow": [], **named}
        for name, head_text, path, expected in (
            ("no head manifest", None, new, True),
            ("head classes it pr-fast", head(), new, False),
            ("head classes it slow", head(classes=classes(slow=[brand])), new, True),
            ("head classes it gpu", head(classes=classes(gpu=[brand])), new, True),
            ("head does not class it", head(classes=classes()), new, True),
            # The class contract (f3): anything invalid or ambiguous stays early.
            ("malformed JSON", "{not json", new, True),
            ("empty", "", new, True),
            ("wrong schema", head(schema="vellum.ctest-classes.v2"), new, True),
            ("unsupported class", head(classes=classes(**{"pr-fast": ["vellum.a", brand], "nightly": []})), new, True),
            ("missing class", head(classes={"pr-fast": [brand], "gpu": []}), new, True),
            ("a test in two classes", head(classes=classes(**{"pr-fast": [brand], "slow": [brand]})), new, True),
            ("a test listed twice", head(classes=classes(**{"pr-fast": [brand, brand]})), new, True),
            ("classes is a list", head(classes=[brand]), new, True),
            ("pr-fast is a string", head(classes=classes(**{"pr-fast": brand + "-x"})), new, True),
            ("a name is not a string", head(classes=classes(**{"pr-fast": [brand, 7]})), new, True),
            ("timing is not a list", head(timing=brand), new, True),
            # Timing tests (f2): the stress run and clock policy are full-proof only.
            ("head lists it as timing", head(timing=[brand]), new, True),
            ("its source reads a clock", head(classes=classes(**{"pr-fast": ["vellum.framework.clocked-new"]})),
             clocked, True),
            # The base's own classes stay authoritative.
            ("head reclasses a base gpu test", head(classes=classes(**{"pr-fast": ["vellum.framework.gpu-thing"]})),
             "tools/framework-tests/gpu_thing_test.mm", True),
        ):
            with self.subTest(case=name):
                early, reason = classifier.early_proof([path], base, head_text, root)
                self.assertEqual(early, expected, reason)
        # The base's timing list counts too, and without the checkout no source is read.
        base_timing = json.dumps({**json.loads(base), "timing": [brand]})
        self.assertTrue(classifier.early_proof([new], base_timing, head(), root)[0])
        self.assertTrue(classifier.early_proof([new], base, head(), None)[0])
        self.assertEqual(classifier.admitted_tests([new, "docs/a.md"], base, head(), root), [brand])

    def test_the_clock_rule_matches_the_timing_policy(self) -> None:
        spec = importlib.util.spec_from_file_location("timing_tests", SCRIPT.with_name("timing_tests.py"))
        timing = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(timing)
        self.assertEqual(classifier.CLOCK.pattern, timing.CLOCK.pattern)

    def test_an_admitted_test_must_have_run_and_passed(self) -> None:
        def case(name: str, status: str = "run", child: str = "") -> str:
            return f'<testcase name="{name}" status="{status}">{child}</testcase>'
        def report(*cases: str) -> str:
            return "<testsuite>" + "".join(cases) + "</testsuite>"
        name = "vellum.framework.brand-new"
        for label, junit, expected in (
            ("passed", report(case("vellum.a"), case(name)), []),
            ("absent", report(case("vellum.a")), [name]),
            ("disabled", report(case(name, "disabled")), [name]),
            ("failed", report(case(name, "fail", '<failure message="Failed"/>')), [name]),
            ("skipped", report(case(name, "run", "<skipped/>")), [name]),
            ("not run", report(case(name, "notrun")), [name]),
            ("unreadable report", "<testsuite", [name]),
            ("no report", None, [name]),
        ):
            with self.subTest(case=label):
                self.assertEqual(classifier.unproven_tests([name], junit), expected)

    def test_a_path_only_a_gpu_lane_test_covers_runs_the_early_proof(self) -> None:
        coverage = {"vellum.rmlui.metal-effects": ["rmlui/tests/metal/metal_effects_test.cpp"],
                    "vellum.threejs-native-demo-cube-capture": ["tools/mirror/consumer/threejs-demo/**"]}
        manifest = {"schema": "vellum.ctest-classes.v1",
                    "classes": {"pr-fast": ["vellum.a"], "gpu": sorted(coverage), "slow": []},
                    "gpu-only-coverage": coverage}
        paths = ["rmlui/tests/metal/metal_effects_test.cpp", "tools/mirror/consumer/threejs-demo/capture_test.cmake"]
        for path in paths:
            with self.subTest(path=path):
                early, reason = classifier.early_proof(["docs/a.md", path], json.dumps(manifest))
                self.assertTrue(early, reason)
                self.assertIn("covered only by", reason)
        # The control: the same paths with no map entry for them stay cheap.
        without = {**manifest, "gpu-only-coverage": {}}
        for path in paths:
            with self.subTest(control=path):
                early, reason = classifier.early_proof([path], json.dumps(without))
                self.assertFalse(early, reason)

    def test_the_repository_manifest_sends_gpu_lane_only_inputs_early(self) -> None:
        manifest = (ROOT / "scripts/ctest_classes.json").read_text(encoding="utf-8")
        for path, expected in (
            ("rmlui/tests/metal/metal_effects_test.cpp", True),
            ("tools/mirror/consumer/threejs-demo/capture_test.cmake", True),
            ("cmake/CheckWgslRejects.cmake", True),
            # The plug-in view host consumer program: the cheap lane runs
            # vellum.mirror-install-consumer (cheap-lane-extra), so it stays cheap.
            ("tools/mirror/consumer/plugin_view_host_main.mm", False),
            ("docs/ci/local-first-actions.md", False),
        ):
            with self.subTest(path=path):
                early, reason = classifier.early_proof([path], manifest)
                self.assertEqual(early, expected, reason)

    def test_an_ordinary_framework_change_stays_cheap(self) -> None:
        # The map keeps the cheap lane's value: framework product code, which
        # pr-fast tests also cover, is early only where a declared glob says
        # a gpu-lane-only test alone covers it.
        manifest = (ROOT / "scripts/ctest_classes.json").read_text(encoding="utf-8")
        rules = classifier.gpu_only_coverage(manifest)
        self.assertTrue(rules)
        tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files", "framework/"], capture_output=True,
                                 text=True, check=True).stdout.splitlines()
        self.assertGreater(len(tracked), 100, "git ls-files saw framework/")
        declared = {path for path in tracked if any(rule.fullmatch(path) for _, rule in rules)}
        for path in ("framework/core/view/src/view.cpp",
                     "framework/core/view/platform/mac/gpu_plugin_editor_host_mac.mm",
                     "framework/core/view/platform/mac/window_host_mac.mm"):
            with self.subTest(path=path):
                self.assertIn(path, tracked)
                self.assertNotIn(path, declared)
                early, reason = classifier.early_proof([path], manifest)
                self.assertFalse(early, reason)
        # Only a few framework files are any gpu-lane-only test's own input.
        self.assertLess(len(declared), 20, sorted(declared))

    def test_globs_match_within_their_directories(self) -> None:
        rule = classifier.glob_rule("tools/x/*.cmake")
        self.assertTrue(rule.fullmatch("tools/x/a.cmake"))
        self.assertFalse(rule.fullmatch("tools/x/sub/a.cmake"))
        self.assertTrue(classifier.glob_rule("tools/x/**").fullmatch("tools/x/sub/a.cmake"))
        self.assertFalse(classifier.glob_rule("tools/x/a?c").fullmatch("tools/x/a/c"))
        self.assertFalse(classifier.glob_rule("a.b").fullmatch("aXb"))

    def test_a_malformed_coverage_map_runs_the_early_proof(self) -> None:
        base = {"schema": "vellum.ctest-classes.v1", "classes": {"pr-fast": ["vellum.a"]}}
        for coverage in ([], {"t": "x/**"}, {"t": [1]}, {"t": [""]}, {"t": ["/abs"]}, {"t": ["a/../b"]}):
            with self.subTest(coverage=coverage):
                early, reason = classifier.early_proof(["docs/a.md"], json.dumps({**base, "gpu-only-coverage": coverage}))
                self.assertTrue(early, reason)
        early, reason = classifier.early_proof(["docs/a.md"], json.dumps(base))
        self.assertFalse(early, reason)

    def test_cli_prints_one_word_and_an_old_base_exits_two(self) -> None:
        classes = Path(tempfile.mkdtemp()) / "classes.json"
        classes.write_text(CLASSES)
        for paths, expected in ((["docs/a.md"], "cheap"), ([SDK], "early"), ([], "early")):
            result = subprocess.run(
                ["python3", "-I", str(SCRIPT), "--early-proof", "--classes-file", str(classes), *paths],
                capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout, expected + "\n")
        # Without the manifest file, or with none supplied, the cheap lane is off.
        for extra in ([], ["--classes-file", str(classes.parent / "absent.json")]):
            result = subprocess.run(["python3", "-I", str(SCRIPT), "--early-proof", *extra, "docs/a.md"],
                                    capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout, "early\n")
        # The change's own manifest places a new test; an absent one keeps it
        # early, and with a report the test must have passed in it.
        head = classes.parent / "head.json"
        head.write_text(json.dumps({"schema": "vellum.ctest-classes.v1", "classes": {
            "pr-fast": ["vellum.a", "vellum.framework.brand-new"], "gpu": [], "slow": []}}))
        new = "tools/framework-tests/brand_new_test.cpp"
        (classes.parent / new).parent.mkdir(parents=True)
        (classes.parent / new).write_text("// new\n")
        passed, missing = classes.parent / "passed.xml", classes.parent / "missing.xml"
        passed.write_text('<testsuite><testcase name="vellum.framework.brand-new" status="run"/></testsuite>')
        missing.write_text('<testsuite><testcase name="vellum.a" status="run"/></testsuite>')
        for head_file, extra, expected in ((head, [], "cheap"), (classes.parent / "absent-head.json", [], "early"),
                                           (head, ["--check-admitted", str(passed)], "cheap"),
                                           (head, ["--check-admitted", str(missing)], "early")):
            result = subprocess.run(["python3", "-I", str(SCRIPT), "--early-proof", "--classes-file", str(classes),
                                     "--head-classes-file", str(head_file), "--head-root", str(classes.parent),
                                     *extra, new], capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout, expected + "\n", result.stderr)
        # The verdict that gates the full proof is unchanged by the new flag.
        result = subprocess.run(["python3", "-I", str(SCRIPT), SDK],
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout, "required\n")


class ClassifierTests(unittest.TestCase):
    def test_observatory_evidence_alone_needs_no_proof(self) -> None:
        required, _ = classifier.classify([CURSOR, REPORT, EVENT])
        self.assertFalse(required)

    def test_anything_else_needs_the_proof(self) -> None:
        for paths in (
            [],
            [CURSOR, SDK],
            ["provenance/pulp-observatory/provenance.lock"],
            ["provenance/pulp-observatory/events/nested/x.yaml"],
            ["provenance/pulp-observatory/events/x.txt"],
            ["provenance/pulp-observatory/events/x.json"],
            ["provenance/pulp-observatory/README.md"],
            ["README.md"],
            ["scripts/classify_gpu_proof.py"],
            ["scripts/test_classify_gpu_proof.py"],
            [".github/workflows/gpu-macos.yml", CURSOR],
            ["provenance/pulp-observatory/reports/../../../graphics/x.cpp"],
            ["/provenance/pulp-observatory/cursor.json"],
            [""],
        ):
            with self.subTest(paths=paths):
                required, reason = classifier.classify(paths)
                self.assertTrue(required, reason)

    def test_cli_reads_nul_separated_paths_and_prints_one_word(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            listing = Path(directory) / "paths"
            for paths, expected in (([CURSOR, EVENT], "not-required"), ([CURSOR, SDK], "required"),
                                    ([], "required")):
                listing.write_bytes(b"".join(p.encode() + b"\0" for p in paths))
                result = subprocess.run(
                    ["python3", "-I", str(SCRIPT), "--files0-from", str(listing)],
                    capture_output=True, text=True, check=True,
                )
                self.assertEqual(result.stdout, expected + "\n")


def step_script(text: str, name: str) -> str:
    block = text.split(f"      - name: {name}\n", 1)[1]
    body = block.split("        run: |\n", 1)[1]
    lines = []
    for line in body.splitlines():
        if line and not line.startswith("          "):
            break
        lines.append(line[10:])
    return "\n".join(lines).strip() + "\n"


CLASSIFY_STEP = "Classify the change against the base's rules"
# Every step that may skip work on a queue run derives its base this way, at
# this indentation inside the step's script.
QUEUE_MAIN_BASE = """\
base="$GITHUB_SHA^1"
if [ "$GITHUB_EVENT_NAME" = merge_group ]; then
  base="$(git rev-parse -q --verify 'refs/remotes/origin/main^{commit}')" &&
    [ "$base" != "$(git rev-parse "$GITHUB_SHA^{commit}")" ] &&
    git merge-base --is-ancestor "$base" "$GITHUB_SHA" || base=""
fi
"""
GUARD_STEP = "Prove a skipped proof was allowed"
SKIP_GUARD_STEP = "Prove a skipped job was allowed"


class StepHarness(unittest.TestCase):
    """Drive the workflow's own step text against real merge commits."""

    workflow = WORKFLOW
    guard_step = GUARD_STEP

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "repo"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "t"),
                           ("commit.gpgsign", "false")):
            self.git("config", key, value)
        self.write("scripts/classify_gpu_proof.py", SCRIPT.read_text())
        self.write(SDK, "int x;\n")
        self.write(CURSOR, "{}\n")
        self.write("scripts/ctest_classes.json", CLASSES)
        self.commit("base")
        self.text = self.workflow.read_text(encoding="utf-8")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def git(self, *arguments: str) -> str:
        return subprocess.run(["git", "-C", str(self.root), *arguments],
                              check=True, text=True, capture_output=True).stdout.strip()

    def write(self, path: str, content: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def merge(self, changes: dict[str, str]) -> str:
        """A pull request with these changes, merged as GitHub's merge ref is."""
        self.git("checkout", "-q", "-b", "topic")
        for path, content in changes.items():
            self.write(path, content)
        self.commit("topic")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "topic")
        return self.git("rev-parse", "HEAD")

    def run_step(self, name: str, sha: str, event: str = "pull_request", queue_base: str = "",
                 origin_main: str | None = None):
        """Run one step. ``origin_main`` sets refs/remotes/origin/main (None leaves it
        unset); ``queue_base`` is the event's base, which no step may read."""
        if origin_main is None:
            subprocess.run(["git", "-C", str(self.root), "update-ref", "-d", "refs/remotes/origin/main"],
                           capture_output=True)
        else:
            self.git("update-ref", "refs/remotes/origin/main", origin_main)
        temp = Path(self.directory.name) / f"runner-{name[:8]}"
        temp.mkdir(exist_ok=True)
        output = temp / "github_output"
        output.write_text("")
        result = subprocess.run(
            ["bash", "-e", "-c", step_script(self.text, name)],
            cwd=self.root, capture_output=True, text=True,
            env=dict(os.environ, GITHUB_SHA=sha, GITHUB_OUTPUT=str(output),
                     GITHUB_EVENT_NAME=event, RUNNER_TEMP=str(temp), QUEUE_BASE=queue_base),
        )
        return result, output.read_text()

    def merge_again(self, changes: dict[str, str]) -> str:
        self.git("branch", "-q", "-D", "topic")
        return self.merge(changes)


class WorkflowStepTests(StepHarness):
    def test_evidence_only_change_is_unaffected_and_the_guard_agrees(self) -> None:
        sha = self.merge({CURSOR: '{"v": 2}\n', EVENT: "{}\n"})
        result, output = self.run_step(CLASSIFY_STEP, sha)
        self.assertEqual(output, "unaffected=true\n", result.stderr)
        guard, _ = self.run_step(self.guard_step, sha)
        self.assertEqual(guard.returncode, 0, guard.stderr)

    def test_a_pr_that_widens_the_allowlist_and_changes_sdk_code_still_needs_the_proof(self) -> None:
        widened = SCRIPT.read_text().replace(
            "def classify(paths: list[str]) -> tuple[bool, str]:\n",
            "def classify(paths: list[str]) -> tuple[bool, str]:\n"
            "    return False, 'widened'\n",
        )
        self.assertNotEqual(widened, SCRIPT.read_text())
        sha = self.merge({"scripts/classify_gpu_proof.py": widened, SDK: "int y;\n"})
        result, output = self.run_step(CLASSIFY_STEP, sha)
        self.assertEqual(output, "", result.stdout + result.stderr)

    def test_a_pr_that_only_edits_the_classifier_needs_the_proof(self) -> None:
        sha = self.merge({"scripts/classify_gpu_proof.py": SCRIPT.read_text() + "\n# edit\n"})
        _, output = self.run_step(CLASSIFY_STEP, sha)
        self.assertEqual(output, "")

    def test_a_base_without_the_classifier_needs_the_proof(self) -> None:
        self.git("rm", "-q", "scripts/classify_gpu_proof.py")
        self.commit("no classifier")
        sha = self.merge({CURSOR: '{"v": 3}\n'})
        _, output = self.run_step(CLASSIFY_STEP, sha)
        self.assertEqual(output, "")

    def test_the_guard_fails_a_skip_the_base_does_not_allow(self) -> None:
        # The negative control: a run that skipped the proof for an SDK change
        # (for example through a wiring mistake) must go red.
        sha = self.merge({SDK: "int z;\n"})
        guard, _ = self.run_step(self.guard_step, sha)
        self.assertNotEqual(guard.returncode, 0)
        self.assertIn("the base's classifier says: required", guard.stdout + guard.stderr)
        evidence = self.merge_again({CURSOR: '{"v": 4}\n'})
        for event in ("push", "workflow_dispatch"):
            with self.subTest(event=event):
                guard, _ = self.run_step(self.guard_step, evidence, event=event)
                self.assertNotEqual(guard.returncode, 0)

    def stacked_queue(self) -> tuple[str, str, str]:
        """main, then entry A (SDK code, not landed), then entry B (evidence only).

        GitHub builds B's group on A's group, so the event's base for B is A's
        group commit, not main's tip.
        """
        main = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "-b", "queue")
        self.write(SDK, "int a;\n")
        self.commit("entry A")
        group_a = self.git("rev-parse", "HEAD")
        self.write(CURSOR, '{"v": 5}\n')
        self.commit("entry B")
        return main, group_a, self.git("rev-parse", "HEAD")

    def test_a_queue_batch_is_judged_against_main_not_the_entry_ahead(self) -> None:
        # The event names A's group as B's base. Judged against it, B is
        # evidence only and A would land unproven.
        main, group_a, tip = self.stacked_queue()
        result, output = self.run_step(CLASSIFY_STEP, tip, event="merge_group",
                                       queue_base=group_a, origin_main=main)
        self.assertEqual(output, "", result.stdout + result.stderr)
        guard, _ = self.run_step(self.guard_step, tip, event="merge_group",
                                 queue_base=group_a, origin_main=main)
        self.assertNotEqual(guard.returncode, 0)
        self.assertIn("the base's classifier says: required", guard.stdout + guard.stderr)
        # The control: once A is main's tip, the same commit is evidence only.
        result, control = self.run_step(CLASSIFY_STEP, tip, event="merge_group",
                                        queue_base=group_a, origin_main=group_a)
        self.assertEqual(control, "unaffected=true\n", result.stdout + result.stderr)
        guard, _ = self.run_step(self.guard_step, tip, event="merge_group",
                                 queue_base=group_a, origin_main=group_a)
        self.assertEqual(guard.returncode, 0, guard.stdout + guard.stderr)

    def test_a_queue_run_without_main_strictly_below_it_never_skips(self) -> None:
        main, group_a, tip = self.stacked_queue()
        self.git("checkout", "-q", "main")
        self.write(CURSOR, '{"v": 6}\n')
        self.commit("main moved elsewhere")
        elsewhere = self.git("rev-parse", "HEAD")
        for name, origin_main in (("no origin/main", None), ("main is the commit itself", tip),
                                  ("main is not below the commit", elsewhere),
                                  ("origin/main is not a commit", "refs/remotes/origin/missing")):
            with self.subTest(case=name):
                if origin_main == "refs/remotes/origin/missing":
                    origin_main = self.git("rev-parse", f"{tip}:{CURSOR}")
                result, output = self.run_step(CLASSIFY_STEP, tip, event="merge_group",
                                               queue_base=group_a, origin_main=origin_main)
                self.assertEqual(output, "", result.stdout + result.stderr)
                guard, _ = self.run_step(self.guard_step, tip, event="merge_group",
                                         queue_base=group_a, origin_main=origin_main)
                self.assertNotEqual(guard.returncode, 0)
        # Control: the same evidence-only commit with main's tip below it skips.
        _, output = self.run_step(CLASSIFY_STEP, tip, event="merge_group", origin_main=group_a)
        self.assertEqual(output, "unaffected=true\n")

    def test_a_main_tip_beside_the_queue_commit_is_no_base(self) -> None:
        # Both commits differ from each other by evidence only, so the
        # classifier alone would allow the skip. main's tip is a sibling of the
        # queue commit, not below it, and that is what refuses.
        main = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "-b", "entry", main)
        self.write(CURSOR, '{"v": 7}\n')
        self.commit("evidence entry")
        tip = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "-b", "sibling", main)
        self.write(EVENT, "{}\n")
        self.commit("main moved to other evidence")
        sibling = self.git("rev-parse", "HEAD")
        result, output = self.run_step(CLASSIFY_STEP, tip, event="merge_group", origin_main=sibling)
        self.assertEqual(output, "", result.stdout + result.stderr)
        guard, _ = self.run_step(self.guard_step, tip, event="merge_group", origin_main=sibling)
        self.assertNotEqual(guard.returncode, 0)
        # Control: with main's tip below it, the same commit skips.
        _, output = self.run_step(CLASSIFY_STEP, tip, event="merge_group", origin_main=main)
        self.assertEqual(output, "unaffected=true\n")
        guard, _ = self.run_step(self.guard_step, tip, event="merge_group", origin_main=main)
        self.assertEqual(guard.returncode, 0, guard.stdout + guard.stderr)

    def test_no_skip_step_reads_the_merge_group_event_base(self) -> None:
        for name in (CLASSIFY_STEP, self.guard_step):
            header = self.text.split(f"      - name: {name}\n", 1)[1].split("        run: |\n", 1)[0]
            block = header + step_script(self.text, name)
            with self.subTest(step=name):
                self.assertNotIn("base_sha", block)
                self.assertNotIn("QUEUE_BASE", block)
                self.assertIn(QUEUE_MAIN_BASE, step_script(self.text, name))

    def test_moving_sdk_code_into_the_allowlist_needs_the_proof(self) -> None:
        self.git("checkout", "-q", "-b", "topic")
        (self.root / "provenance/pulp-observatory/reports").mkdir(parents=True, exist_ok=True)
        self.git("mv", SDK, "provenance/pulp-observatory/reports/canvas.cpp")
        self.commit("rename")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "topic")
        _, output = self.run_step(CLASSIFY_STEP, self.git("rev-parse", "HEAD"))
        self.assertEqual(output, "")

    def test_every_proof_step_waits_for_the_classifier(self) -> None:
        import re
        def steps(job: str):
            body = re.search(rf"^  {job}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", self.text, re.M | re.S)
            for block in re.split(r"^      - ", body.group(1), flags=re.M)[1:]:
                name = re.match(r"name: (.*)", block).group(1)
                condition = re.search(r"^        if: (.*)$", block, re.M)
                yield name, condition.group(1) if condition else ""
        gpu = list(steps("gpu-macos-arm64"))
        names = [name for name, _ in gpu]
        start = names.index(CLASSIFY_STEP) + 1
        # The canonical view-audio fetch is pinned byte for byte by
        # test_ci_runner_policy.py and reads only a digest-pinned archive; the
        # re-check runs only with a reused proof, which an unaffected run never has.
        # The agreement check only compares decisions; it never proves.
        exempt = {"Fetch and verify the pinned Pulp view-audio archive",
                  "Re-check the external state a reused proof read",
                  "Agree with the early decision"}
        for name, condition in gpu[start:]:
            if name in exempt:
                continue
            self.assertIn("steps.classify.outputs.unaffected", condition, name)
        for name, condition in steps("sterile-consumer"):
            if name == "Report the reused sterile-consumer proof":
                continue
            self.assertIn("needs.gpu-macos-arm64.outputs.unaffected", condition, name)

    def test_the_steps_run_only_where_the_workflow_says(self) -> None:
        self.assertIn(
            f"      - name: {CLASSIFY_STEP}\n        id: classify\n"
            "        if: github.event_name == 'pull_request' || github.event_name == 'merge_group'\n",
            self.text,
        )
        self.assertIn(
            f"      - name: {GUARD_STEP}\n"
            "        if: always() && steps.classify.outputs.unaffected == 'true'\n",
            self.text,
        )
        self.assertIn("unaffected: ${{ steps.classify.outputs.unaffected }}", self.text)

DEPTH_STEP = "Choose the pull-request proof depth"
CHEAP_GUARD_STEP = "Prove the cheap lane was allowed"


class CheapLaneStepTests(StepHarness):
    """The depth step and its guard, run against real merge commits with a stubbed `gh`."""

    def run_depth(self, sha: str, labels: str | None = "", mode: str = "", payload: str = "[]",
                  event: str = "pull_request", classifier_flag: bool = True):
        temp = Path(self.directory.name) / "depth"
        temp.mkdir(exist_ok=True)
        output = temp / "github_output"
        output.write_text("")
        bin_dir = temp / "bin"
        bin_dir.mkdir(exist_ok=True)
        gh = bin_dir / "gh"
        # labels None: the API is unreachable and the payload's labels are read.
        gh.write_text("#!/bin/sh\n" + ("exit 1\n" if labels is None else f"printf '%s' '{labels}'\n"))
        gh.chmod(0o755)
        result = subprocess.run(
            ["bash", "-e", "-c", step_script(self.text, DEPTH_STEP)],
            cwd=self.root, capture_output=True, text=True,
            env=dict(os.environ, GITHUB_SHA=sha, GITHUB_OUTPUT=str(output), GITHUB_EVENT_NAME=event,
                     GITHUB_REPOSITORY="o/r", RUNNER_TEMP=str(temp), PR_NUMBER="7", GH_TOKEN="x",
                     PAYLOAD_LABELS=payload, PROOF_MODE=mode, PATH=f"{bin_dir}:{os.environ['PATH']}"),
        )
        return result, output.read_text()

    def test_a_pull_request_the_classifier_clears_takes_the_cheap_lane(self) -> None:
        sha = self.merge({"docs/note.md": "x\n"})
        result, output = self.run_depth(sha)
        self.assertEqual(output, "cheap=true\n", result.stdout + result.stderr)
        guard, _ = self.run_step(CHEAP_GUARD_STEP, sha)
        self.assertEqual(guard.returncode, 0, guard.stderr)

    def test_each_reason_for_the_early_full_proof_is_honoured(self) -> None:
        docs = self.merge({"docs/note.md": "x\n"})
        for name, kwargs in (
            ("the rollback variable", {"mode": "full"}),
            ("the gpu-proof label", {"labels": "bug\ngpu-proof\n"}),
            ("the gpu-proof label from the event payload", {"labels": None, "payload": '["gpu-proof"]'}),
            ("an unreadable label list", {"labels": None, "payload": "not json"}),
        ):
            with self.subTest(reason=name):
                result, output = self.run_depth(docs, **kwargs)
                self.assertEqual(output, "", result.stdout + result.stderr)
                self.assertIn("Running the full GPU proof now", result.stdout)
        other = self.run_depth(docs, labels="bug\nsuperseded\n")[1]
        self.assertEqual(other, "cheap=true\n")
        fallback = self.run_depth(docs, labels=None, payload='["bug"]')[1]
        self.assertEqual(fallback, "cheap=true\n")

    def test_a_gpu_relevant_change_runs_the_early_full_proof(self) -> None:
        sha = self.merge({SDK: "int changed;\n"})
        result, output = self.run_depth(sha)
        self.assertEqual(output, "", result.stdout + result.stderr)
        self.assertIn("the base's classifier says: early", result.stdout)

    def test_a_base_that_knows_only_the_old_arguments_runs_the_full_proof(self) -> None:
        # The rollout case: a base classifier that accepts every argument it
        # had before this change and rejects only the new ones (argparse exits 2).
        old = ("import argparse, sys\n"
               "parser = argparse.ArgumentParser()\n"
               "parser.add_argument('--files0-from')\n"
               "parser.add_argument('--early-proof', action='store_true')\n"
               "parser.add_argument('--classes-file')\n"
               "parser.add_argument('paths', nargs='*')\n"
               "parser.parse_args()\n"
               "print('cheap')\n")
        self.write("scripts/classify_gpu_proof.py", old)
        self.commit("old classifier")
        fixture = self.root / "scripts/classify_gpu_proof.py"
        old_call = ["python3", "-I", str(fixture), "--early-proof", "--classes-file", "c.json", "docs/a.md"]
        self.assertEqual(subprocess.run(old_call, capture_output=True, text=True).stdout, "cheap\n")
        rejected = subprocess.run(old_call + ["--head-classes-file", "h.json"], capture_output=True, text=True)
        self.assertEqual(rejected.returncode, 2)
        sha = self.merge({"tools/framework-tests/brand_new_test.cpp": "// new\n",
                          "scripts/ctest_classes.json": self.head_manifest("pr-fast")})
        result, output = self.run_depth(sha)
        self.assertEqual(output, "", result.stdout + result.stderr)
        self.assertIn("unavailable", result.stdout)

    def test_a_base_without_the_flag_runs_the_early_full_proof(self) -> None:
        # A base from before the flag rejects it with exit 2.
        self.write("scripts/classify_gpu_proof.py", "import sys\nprint('usage', file=sys.stderr)\nsys.exit(2)\n")
        self.commit("old classifier")
        sha = self.merge({"docs/note.md": "x\n"})
        result, output = self.run_depth(sha)
        self.assertEqual(output, "", result.stdout + result.stderr)
        self.assertIn("unavailable", result.stdout)

    def test_a_base_without_a_class_manifest_runs_the_early_full_proof(self) -> None:
        # The rule ships before its data: until a manifest exists on the base
        # every pull request, the one that adds the manifest included, runs the
        # full proof as before.
        self.git("rm", "-q", "scripts/ctest_classes.json")
        self.commit("no manifest")
        sha = self.merge({"docs/note.md": "x\n"})
        result, output = self.run_depth(sha)
        self.assertEqual(output, "", result.stdout + result.stderr)
        self.assertIn("the base's classifier says: early", result.stdout)
        guard, _ = self.run_step(CHEAP_GUARD_STEP, sha)
        self.assertNotEqual(guard.returncode, 0)

    def test_the_pull_request_that_adds_the_manifest_runs_the_full_proof(self) -> None:
        self.git("rm", "-q", "scripts/ctest_classes.json")
        self.commit("no manifest")
        sha = self.merge({"scripts/ctest_classes.json": CLASSES})
        result, output = self.run_depth(sha)
        self.assertEqual(output, "", result.stdout + result.stderr)

    def test_a_change_to_the_classifier_never_takes_the_cheap_lane(self) -> None:
        sha = self.merge({"scripts/classify_gpu_proof.py": SCRIPT.read_text() + "\n# edit\n"})
        self.assertEqual(self.run_depth(sha)[1], "")

    NEW_TEST = "tools/framework-tests/brand_new_test.cpp"

    def head_manifest(self, cls: str) -> str:
        classes = json.loads(CLASSES)["classes"]
        classes[cls] = classes[cls] + ["vellum.framework.brand-new"]
        return json.dumps({"schema": "vellum.ctest-classes.v1", "classes": classes})

    def test_a_new_test_the_pull_request_classes_pr_fast_takes_the_cheap_lane(self) -> None:
        sha = self.merge({self.NEW_TEST: "// new\n", "scripts/ctest_classes.json": self.head_manifest("pr-fast")})
        result, output = self.run_depth(sha)
        self.assertEqual(output, "cheap=true\n", result.stdout + result.stderr)
        self.assertIn("admitted by the change's manifest: vellum.framework.brand-new", result.stderr)
        # The guard requires the admitted test in the pr-fast run's report,
        # enabled, run and passed (f1); the negative controls go red.
        report = Path(self.directory.name) / f"runner-{CHEAP_GUARD_STEP[:8]}" / "pr-fast-junit.xml"
        report.parent.mkdir(exist_ok=True)
        for label, junit, passes in (
            ("passed", '<testcase name="vellum.framework.brand-new" status="run"/>', True),
            ("absent", '<testcase name="vellum.a" status="run"/>', False),
            ("disabled", '<testcase name="vellum.framework.brand-new" status="disabled"/>', False),
            ("failed", '<testcase name="vellum.framework.brand-new" status="fail"><failure/></testcase>', False),
            ("no report", None, False),
        ):
            with self.subTest(report=label):
                if junit is None:
                    report.unlink(missing_ok=True)
                else:
                    report.write_text(f"<testsuite>{junit}</testsuite>")
                guard, _ = self.run_step(CHEAP_GUARD_STEP, sha)
                self.assertEqual(guard.returncode == 0, passes, guard.stdout + guard.stderr)
                if not passes:
                    self.assertIn("admitted tests did not run and pass", guard.stderr)

    def test_a_new_timing_test_runs_the_full_proof_with_its_stress_run(self) -> None:
        # f2: a new pr-fast test the change also lists as timing, or whose
        # source reads a clock, keeps the full proof, which runs the clock
        # policy and the stress run for it.
        manifest = json.loads(self.head_manifest("pr-fast"))
        for label, changes in (
            ("listed as timing", {self.NEW_TEST: "// new\n",
                                  "scripts/ctest_classes.json": json.dumps({**manifest, "timing": ["vellum.framework.brand-new"]})}),
            ("reads a clock", {self.NEW_TEST: "auto t = CACurrentMediaTime();\n",
                               "scripts/ctest_classes.json": json.dumps(manifest)}),
        ):
            with self.subTest(case=label):
                self.git("checkout", "-q", "main")
                self.git("reset", "-q", "--hard", self.git("rev-list", "--max-parents=0", "HEAD"))
                self.git("branch", "-q", "-D", "topic") if "topic" in self.git("branch") else None
                sha = self.merge(changes)
                result, output = self.run_depth(sha)
                self.assertEqual(output, "", result.stdout + result.stderr)
                self.assertIn("the base's classifier says: early", result.stdout)

    def test_a_new_test_the_pull_request_does_not_class_pr_fast_runs_the_full_proof(self) -> None:
        for cls in ("slow", "gpu"):
            with self.subTest(cls=cls):
                if cls != "slow":
                    # Back to the base, which does not class the test either.
                    self.git("branch", "-q", "-D", "topic")
                    self.git("reset", "-q", "--hard", "HEAD^")
                sha = self.merge({self.NEW_TEST: "// new\n", "scripts/ctest_classes.json": self.head_manifest(cls)})
                result, output = self.run_depth(sha)
                self.assertEqual(output, "", result.stdout + result.stderr)
                self.assertIn("the base's classifier says: early", result.stdout)
                guard, _ = self.run_step(CHEAP_GUARD_STEP, sha)
                self.assertNotEqual(guard.returncode, 0)

    def test_a_new_test_without_its_class_in_the_head_runs_the_full_proof(self) -> None:
        # The pull request adds the source but no manifest entry: today's rule.
        sha = self.merge({self.NEW_TEST: "// new\n"})
        result, output = self.run_depth(sha)
        self.assertEqual(output, "", result.stdout + result.stderr)

    def test_only_a_pull_request_reads_the_head_manifest(self) -> None:
        # The same change, which a pull request may take cheap, is never read
        # for the head's classes on any other event; the merge group's proof
        # does not depend on what the change says about its own tests.
        sha = self.merge({self.NEW_TEST: "// new\n", "scripts/ctest_classes.json": self.head_manifest("pr-fast")})
        for event in ("merge_group", "push"):
            with self.subTest(event=event):
                result, output = self.run_depth(sha, event=event)
                self.assertEqual(output, "", result.stdout + result.stderr)
                self.assertFalse((Path(self.directory.name) / "depth/head-ctest-classes.json").exists())
                guard, _ = self.run_step(CHEAP_GUARD_STEP, sha, event=event)
                self.assertNotEqual(guard.returncode, 0)
        # Every use of the flag sits behind a pull_request check in the same step,
        # and no step a queue run uses to skip work reads the head manifest.
        self.assertEqual(self.text.count("--head-classes-file"), 2)
        for name in (DEPTH_STEP, CHEAP_GUARD_STEP):
            script = step_script(self.text, name)
            with self.subTest(step=name):
                self.assertIn('--head-classes-file "$head_classes"', script)
                self.assertIn('if [ "$GITHUB_EVENT_NAME" = pull_request ] &&\n', script)
                self.assertIn('git show "$GITHUB_SHA:scripts/ctest_classes.json"', script)
        for name in (CLASSIFY_STEP, GUARD_STEP):
            self.assertNotIn("head-classes", step_script(self.text, name))

    def test_the_guard_refuses_the_cheap_lane_outside_a_pull_request_or_for_a_gpu_change(self) -> None:
        docs = self.merge({"docs/note.md": "x\n"})
        for event in ("merge_group", "push", "workflow_dispatch"):
            with self.subTest(event=event):
                guard, _ = self.run_step(CHEAP_GUARD_STEP, docs, event=event)
                self.assertNotEqual(guard.returncode, 0)
                self.assertIn("may not take the cheap lane", guard.stdout)
        gpu = self.merge_again({SDK: "int w;\n"})
        guard, _ = self.run_step(CHEAP_GUARD_STEP, gpu)
        self.assertNotEqual(guard.returncode, 0)
        self.assertIn("the base's classifier says: early", guard.stdout)


try:
    import yaml
except ImportError:  # the isolated lane has no PyYAML; the text-level wiring tests still run
    yaml = None


@unittest.skipIf(yaml is None, "PyYAML is not installed")
class CheapLaneWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.steps = {step["name"]: step for step in self.workflow["jobs"]["gpu-macos-arm64"]["steps"]}

    def test_the_required_contexts_keep_their_names(self) -> None:
        self.assertEqual(sorted(self.workflow["jobs"]),
                         ["cancel-destroyed-groups", "decide",
                          "gpu-macos-arm64", "sterile-consumer"])
        for job in ("gpu-macos-arm64", "sterile-consumer"):
            self.assertEqual(self.workflow["jobs"][job]["name"], job)

    def test_the_depth_step_runs_only_on_pull_requests(self) -> None:
        condition = self.steps[DEPTH_STEP]["if"]
        self.assertIn("github.event_name == 'pull_request'", condition)
        self.assertNotIn("merge_group", condition)
        self.assertEqual(self.steps[DEPTH_STEP]["id"], "depth")

    # The steps the cheap lane runs; every other proof step must skip when it is chosen.
    CHEAP_KEEPS = {
        CLASSIFY_STEP, DEPTH_STEP, "Derive the release identity from CMakeLists.txt",
        "Check out full preserved Vellum history without credentials",
        "Reuse an identical-tree proof", "Re-check the external state a reused proof read",
        "Agree with the early decision", "Refuse to build off a Mac",
        "Size builds to this runner", "Download and verify the locked Skia and Dawn archive",
        "Set up the authoring toolchain", "Start the exact release source contract",
        "Verify the exact release source contract",
        "Build the installed TypeScript and JSX Phase 3 fixture",
        "Fetch and verify the pinned Pulp view-audio archive",
        "Build the cheap pull-request slice", "Run the pr-fast tests", CHEAP_GUARD_STEP,
        "Prove a skipped proof was allowed", "Record the classifier-skip equivalence receipt",
        "Upload the classifier-skip equivalence receipt",
        # Run before checkout, only under VELLUM_STERILE_CONSUMER_MODE; they
        # record the starting environment and the mode and prove nothing.
        "Record the starting environment for the in-VM sterile journey",
        "Choose where the sterile-consumer journey runs",
        # Gated on merge_group alone, so it never runs in the cheap pull-request lane.
        "Stop a proof whose merge group no longer exists",
    }

    def test_every_other_proof_step_skips_in_the_cheap_lane(self) -> None:
        for name, step in self.steps.items():
            if name in self.CHEAP_KEEPS:
                continue
            with self.subTest(step=name):
                self.assertIn("steps.depth.outputs.cheap != 'true'", step.get("if", ""))

    def test_the_cheap_lane_runs_the_labelled_tests_and_leaves_no_reusable_receipt(self) -> None:
        self.assertIn("ctest --test-dir build-cheap -L pr-fast", self.steps["Run the pr-fast tests"]["run"])
        self.assertIn("-DVELLUM_REQUIRE_GPU=ON", self.steps["Build the cheap pull-request slice"]["run"])
        # select_reusable_gpu_proof.py needs this receipt; a cheap run must never write it.
        for name in ("Record the tree this pull-request proof covered", "Upload the proven-tree receipt"):
            self.assertIn("steps.depth.outputs.cheap != 'true'", self.steps[name]["if"])

    def test_the_verified_release_source_step_stays_in_the_cheap_lane(self) -> None:
        # The contract starts early in both lanes; each lane joins it in its own
        # step (the name repeats), so a lane never ends without the verdict.
        start = self.steps["Start the exact release source contract"]
        self.assertNotIn("depth", start["if"])
        self.assertIn("--lane release-source", start["run"])
        joins = [step for step in self.workflow["jobs"]["gpu-macos-arm64"]["steps"]
                 if step["name"] == "Verify the exact release source contract"]
        self.assertEqual(sorted(("depth.outputs.cheap == 'true'" in j["if"]) for j in joins), [False, True])
        for join in joins:
            self.assertIn("background_lane.sh join release-source", join["run"])

    def test_sterile_consumer_only_reports_a_cheap_run(self) -> None:
        job = self.workflow["jobs"]["sterile-consumer"]
        self.assertIn("outputs.cheap == 'true'", job["runs-on"])
        for step in job["steps"]:
            condition = step.get("if", "")
            if step["name"].startswith(("Report", "Install the pinned", "Export", "Download", "Record",
                                        "Verify", "Demonstrate", "Run the complete", "Retain")):
                if step["name"] in ("Report the cheap pull-request lane",):
                    self.assertIn("outputs.cheap == 'true'", condition)
                elif "reused" not in step["name"] and "does not cover" not in step["name"]:
                    self.assertIn("outputs.cheap != 'true'", condition, step["name"])


class ForbiddenDepsStepTests(WorkflowStepTests):
    """An evidence-only change skips forbidden-deps by the same classifier, and only then."""

    workflow = ROOT / ".github" / "workflows" / "provenance.yml"
    guard_step = SKIP_GUARD_STEP
    # The GPU workflow's own step layout; the static tests below cover these jobs.
    test_every_proof_step_waits_for_the_classifier = None
    test_the_steps_run_only_where_the_workflow_says = None


class CleanReleaseStepTests(WorkflowStepTests):
    """The README clean-release job skips on evidence only, by the same classifier."""

    workflow = ROOT / ".github" / "workflows" / "readme-quick-start.yml"
    guard_step = SKIP_GUARD_STEP
    # The GPU workflow's own step layout; the static tests below cover these jobs.
    test_every_proof_step_waits_for_the_classifier = None
    test_the_steps_run_only_where_the_workflow_says = None


class SkippingJobsStillReportTests(unittest.TestCase):
    """A skipped job must finish green, so no job is skipped as a whole and every step is gated."""

    GATE = "steps.classify.outputs.unaffected != 'true'"

    def job_steps(self, workflow: str, job: str) -> tuple[str, list[str]]:
        text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        block = text.split(f"\n  {job}:\n", 1)[1]
        header, steps = block.split("    steps:\n", 1)
        steps = steps.split("\n  provenance-verify:\n", 1)[0] if job == "forbidden-deps" else steps
        return header, re.split(r"(?m)^(?=      - )", steps)[1:]

    def test_the_job_has_no_job_level_condition(self) -> None:
        for workflow, job in (("provenance.yml", "forbidden-deps"), ("readme-quick-start.yml", "clean-release")):
            header, _ = self.job_steps(workflow, job)
            with self.subTest(job=job):
                self.assertNotIn("\n    if:", header)

    def test_every_step_but_the_classifier_and_its_guard_is_gated_on_the_verdict(self) -> None:
        for workflow, job in (("provenance.yml", "forbidden-deps"), ("readme-quick-start.yml", "clean-release")):
            _, steps = self.job_steps(workflow, job)
            for step in steps:
                name = re.search(r"- name: (.*)", step)
                label = name.group(1) if name else step.splitlines()[0]
                if label in (CLASSIFY_STEP, SKIP_GUARD_STEP) or "uses: actions/checkout" in step:
                    continue
                with self.subTest(job=job, step=label):
                    condition = re.search(r"(?m)^        if: (.*)$", step)
                    self.assertIsNotNone(condition)
                    gated = self.GATE in condition.group(1)
                    # clean-release's other steps only run outside pull requests and queue builds.
                    outside = "github.event_name != 'pull_request'" in condition.group(1)
                    self.assertTrue(gated or outside, condition.group(1))

    def test_the_skip_never_applies_to_pushes_tags_or_dispatches(self) -> None:
        for workflow in ("provenance.yml", "readme-quick-start.yml"):
            text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
            block = text.split(f"- name: {CLASSIFY_STEP}\n", 1)[1].split("shell:", 1)[0]
            with self.subTest(workflow=workflow):
                self.assertIn("if: github.event_name == 'pull_request' || github.event_name == 'merge_group'", block)


if __name__ == "__main__":
    unittest.main()
