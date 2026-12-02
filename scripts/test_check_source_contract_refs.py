#!/usr/bin/env python3
"""Self-tests for the source-contract reference checks: parser files and symbols,
dispatch labels, fixtures and evidence, test references, journeys, landed
pending items and label coverage."""

from __future__ import annotations

import copy
import datetime as dt
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

CHECKER_PATH = Path(__file__).with_name("check_source_contracts.py")
SPEC = importlib.util.spec_from_file_location("check_source_contracts_refs", CHECKER_PATH)
checker = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = checker
SPEC.loader.exec_module(checker)

ROOT = checker.REPO_ROOT
REGISTRY = json.loads(checker.DEFAULT_REGISTRY.read_text(encoding="utf-8"))
TODAY = dt.date(2026, 8, 12)


def contract(registry: dict, source: str) -> dict:
    return next(entry for entry in registry["contracts"] if entry["source"] == source)


def codes(registry: dict) -> set[str]:
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "source-contracts.json"
        path.write_text(json.dumps(registry), encoding="utf-8")
        findings = checker.compute_findings(root=ROOT, registry_path=path, today=TODAY)
    return {finding.code for finding in findings if finding.code != "stale-source-contract"}


class SourceContractReferenceTests(unittest.TestCase):
    def mutate(self, source: str) -> tuple[dict, dict]:
        registry = copy.deepcopy(REGISTRY)
        return registry, contract(registry, source)

    def assert_code(self, registry: dict, code: str) -> None:
        self.assertIn(code, codes(registry))

    def test_real_registry_references_resolve(self) -> None:
        found = codes(REGISTRY)
        self.assertEqual(found - {"source-contract-recheck-due"}, set())

    def test_parser_files_symbols_and_labels_must_resolve(self) -> None:
        registry, entry = self.mutate("stitch")
        entry["parser"]["file"] = "framework/core/view/src/missing.cpp"
        self.assert_code(registry, "missing-parser-file")
        registry, entry = self.mutate("stitch")
        entry["parser"]["static"] = "parse_stitch_html_missing"
        self.assert_code(registry, "missing-parser-symbol")
        registry, entry = self.mutate("stitch")
        entry["dispatch"]["label"] = "stitch-missing"
        self.assert_code(registry, "missing-design-source-label")
        registry, entry = self.mutate("rn")
        entry["dispatch"]["parser"] = "parse_react_native_missing"
        self.assert_code(registry, "missing-explicit-runtime-parser")

    def test_fixtures_expected_files_and_evidence_must_exist(self) -> None:
        registry, entry = self.mutate("claude")
        entry["validation"]["fixtures"].append("fixtures/source-detection/missing.html")
        self.assert_code(registry, "missing-fixture")
        registry, entry = self.mutate("stitch")
        entry["format_versions"][0]["expected_paths"] = ["fixtures/source-detection/none.json"]
        self.assert_code(registry, "missing-expected-file")
        registry, entry = self.mutate("claude")
        entry["upstream"][0]["url"] = "fixtures/source-detection/claude/missing.html"
        self.assert_code(registry, "missing-evidence")
        registry, entry = self.mutate("claude")
        entry["validation"]["render_reference"] = {"status": "present", "path": "fixtures/none.png"}
        self.assert_code(registry, "missing-reference-screenshot")

    def test_test_references_must_resolve_by_kind(self) -> None:
        for reference in ("ctest:vellum.no-such-test", "lane:cli/tests/test_missing.py",
                          "lane:scripts/check_source_contracts.py",
                          "package:packages/vellum-design-ir/test/missing.test.js",
                          "catch2:[view][import]"):
            with self.subTest(reference=reference):
                registry, entry = self.mutate("claude")
                entry["validation"]["tests"].append(reference)
                self.assert_code(registry, "missing-test")
        ctests = checker.ctest_names(ROOT)
        self.assertIn("vellum.source-contracts", ctests)
        self.assertIn("vellum.framework.design-import-jsx-runtime", ctests)
        self.assertTrue(checker.test_resolves(ROOT, "lane:cli/tests/test_import_backend.py", ctests))
        self.assertTrue(checker.test_resolves(
            ROOT, "package:packages/vellum-design-ir/test/figma-plugin.test.js", ctests))

    def test_a_row_without_tests_needs_an_open_item(self) -> None:
        registry, entry = self.mutate("claude")
        entry["validation"]["tests"] = []
        self.assert_code(registry, "missing-tests")
        registry, entry = self.mutate("claude")
        entry["validation"]["tests"] = []
        entry["pending"].append({"check": "tests", "item": "x", "reason": "r", "pr": None})
        self.assertNotIn("missing-tests", codes(registry))

    def test_journeys_must_resolve_and_match_the_manifest(self) -> None:
        registry, entry = self.mutate("designmd")
        entry["validation"]["journey"] = "scripts/validate_installed_sdk.py::validate_missing"
        self.assert_code(registry, "missing-journey")
        registry, entry = self.mutate("designmd")
        entry["validation"]["journey"] = (
            "scripts/validate_installed_sdk.py::validate_installed_source_imports[nope]")
        self.assert_code(registry, "missing-journey")
        registry, entry = self.mutate("pencil")
        entry["validation"]["journey"] = None
        self.assert_code(registry, "missing-journey")
        findings: list = []
        entry = copy.deepcopy(contract(REGISTRY, "designmd"))
        checker._check_references(
            findings, ROOT, entry, checker._design_source_labels(ROOT), checker.ctest_names(ROOT),
            {"designmd": "scripts/validate_installed_sdk.py::validate_installed_source_imports[pencil]"})
        self.assertIn("journey-drift", {finding.code for finding in findings})

    def test_a_landed_pending_item_is_reported(self) -> None:
        registry, entry = self.mutate("rn")
        entry["pending"].append({"check": "tests", "item": "ctest:vellum.design-pipeline",
                                 "reason": "already there", "pr": None})
        self.assert_code(registry, "pending-item-landed")

    def test_every_dispatch_label_has_a_row(self) -> None:
        registry = copy.deepcopy(REGISTRY)
        registry["contracts"] = [entry for entry in registry["contracts"] if entry["source"] != "pencil"]
        self.assert_code(registry, "missing-source-row")
        self.assertIn("pencil", checker._design_source_labels(ROOT))


    def test_references_cannot_leave_the_checkout(self) -> None:
        outside = "../" * 12 + "etc/hosts"
        cases = {
            "parser file": lambda e: e["parser"].__setitem__("file", "/etc/hosts"),
            "parser runtime file": lambda e: e["parser"].__setitem__("runtime_file", outside),
            "fixture": lambda e: e["validation"]["fixtures"].append("fixtures/../../" + outside),
            "evidence": lambda e: e["upstream"][0].__setitem__("url", outside),
        }
        for name, mutate in cases.items():
            with self.subTest(reference=name):
                registry, entry = self.mutate("claude")
                mutate(entry)
                found = codes(registry)
                self.assertTrue({"missing-parser-file", "missing-fixture", "missing-evidence"} & found,
                                found)
        registry, entry = self.mutate("designmd")
        entry["validation"]["journey"] = (
            "../vellum/scripts/validate_installed_sdk.py::validate_installed_source_imports[designmd]")
        self.assert_code(registry, "missing-journey")
        self.assertFalse(checker.test_resolves(ROOT, "lane:../" + "x/cli/tests/test_cli.py", set()))

    def test_only_the_configured_cmake_graph_registers_tests(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "CMakeLists.txt").write_text("add_subdirectory(used)\n", encoding="utf-8")
            for name, test in (("used", "t.used"), ("orphan", "t.orphan")):
                (root / name).mkdir()
                (root / name / "CMakeLists.txt").write_text(f"add_test(NAME {test} COMMAND x)\n",
                                                            encoding="utf-8")
            self.assertEqual(checker.ctest_names(root), {"t.used"})
        self.assertIn(ROOT / "authoring/design_pipeline/CMakeLists.txt",
                      [path for path in checker.cmake_graph(ROOT)])

    def test_journey_required_must_be_a_boolean(self) -> None:
        registry, entry = self.mutate("claude")
        entry["validation"]["journey_required"] = "yes"
        self.assert_code(registry, "invalid-field")

    def test_dispatch_label_must_name_its_own_source(self) -> None:
        registry, entry = self.mutate("stitch")
        entry["dispatch"]["label"] = "pencil"
        self.assert_code(registry, "dispatch-label-mismatch")
        for bad in (["stitch"], {"label": "stitch"}, 7):
            with self.subTest(label=bad):
                registry, entry = self.mutate("stitch")
                entry["dispatch"]["label"] = bad
                self.assert_code(registry, "missing-design-source-label")

    def test_journey_lane_must_belong_to_the_named_function(self) -> None:
        registry, entry = self.mutate("v0")
        entry["validation"]["journey"] = (
            "scripts/validate_installed_sdk.py::validate_installed_source_imports[v0]")
        self.assert_code(registry, "missing-journey")
        text = ('def a(x):\n    return "one"\n\n\ndef b(x, lane):\n    return x\n\n\n'
                'def main():\n    a(1)\n    b(1, "two")\n    b(2, lane)\n    print("three")\n')
        self.assertTrue(checker._function_handles_lane(text, "a", "one"))
        self.assertTrue(checker._function_handles_lane(text, "b", "two"))
        self.assertFalse(checker._function_handles_lane(text, "a", "two"))
        self.assertFalse(checker._function_handles_lane(text, "b", "three"))
        commented = ('def a(x):\n    # "one"\n    return x\n\n\n'
                     'def main():\n    # a(1, "one")\n    print("a(1)")\n')
        self.assertFalse(checker._function_handles_lane(commented, "a", "one"))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "journey.py").write_text(
                'def run(x):\n    return "lane"\n\n\ndef main():\n    # run(1)\n    print("run(2)")\n',
                encoding="utf-8")
            self.assertFalse(checker.journey_resolves(root, "journey.py::run"))
            self.assertFalse(checker.journey_resolves(root, "journey.py::run[lane]"))
            (root / "journey.py").write_text(
                'def run(x):\n    return "lane"\n\n\ndef validate():\n    run(1)\n', encoding="utf-8")
            self.assertTrue(checker.journey_resolves(root, "journey.py::run[lane]"))

    def test_a_parser_symbol_needs_a_definition(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "only_mentions.cpp").write_text(
                "// parse_widget reads a widget\n/* parse_widget(x) { */\n"
                "int use() {\n    if (parse_widget(1)) { return 1; }\n    return parse_widget(2);\n}\n",
                encoding="utf-8")
            (root / "defines.cpp").write_text(
                "static std::optional<Widget>\nparse_widget(const std::string& s) {\n    return {};\n}\n",
                encoding="utf-8")
            (root / "mentions.py").write_text("# def run_capture(x):\nrun_capture(1)\n", encoding="utf-8")
            (root / "defines.py").write_text("async def run_capture(x):\n    pass\n", encoding="utf-8")
            self.assertFalse(checker._symbol_exists(root, "only_mentions.cpp", "parse_widget"))
            self.assertTrue(checker._symbol_exists(root, "defines.cpp", "parse_widget"))
            self.assertFalse(checker._symbol_exists(root, "mentions.py", "run_capture"))
            self.assertTrue(checker._symbol_exists(root, "defines.py", "run_capture"))

    def test_commented_out_cmake_registrations_do_not_count(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "CMakeLists.txt").write_text(
                "add_test(NAME t.live COMMAND x)\n"
                "# add_test(NAME t.line COMMAND x)\n"
                "#[[\nadd_test(NAME t.bracket COMMAND x)\n]]\n"
                "#[==[ vellum_add_framework_test(hidden) ]==]\n"
                "message(\"# not a comment\") # vellum_add_framework_test(trailing)\n",
                encoding="utf-8")
            self.assertEqual(checker.ctest_names(root), {"t.live"})
            (root / "CMakeLists.txt").write_text(
                "add_subdirectory(live)\n#[[\nadd_subdirectory(hidden)\n]]\n# add_subdirectory(line)\n",
                encoding="utf-8")
            for name in ("live", "hidden", "line"):
                (root / name).mkdir()
                (root / name / "CMakeLists.txt").write_text(f"add_test(NAME t.{name} COMMAND x)\n",
                                                            encoding="utf-8")
            self.assertEqual(checker.ctest_names(root), {"t.live"})

    def test_file_references_must_be_files(self) -> None:
        registry, entry = self.mutate("stitch")
        entry["validation"]["fixtures"].append("fixtures/runtime-import/stitch")
        self.assert_code(registry, "missing-fixture")
        registry, entry = self.mutate("rn")
        entry["pending"].append({"check": "fixtures", "item": "fixtures/runtime-import/rn",
                                 "reason": "a directory is not a fixture file", "pr": None})
        self.assertNotIn("pending-item-landed", codes(registry))

    def test_package_scripts_may_name_exact_test_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "packages" / "demo"
            (package / "test").mkdir(parents=True)
            for name in ("exact.test.js", "quoted.test.js", "glob.test.mjs", "other.test.js"):
                (package / "test" / name).write_text("", encoding="utf-8")
            (package / "package.json").write_text(json.dumps({"scripts": {
                "test": "node --test ./test/exact.test.js 'test/quoted.test.js' test/*.test.mjs"}}),
                encoding="utf-8")
            for name in ("exact.test.js", "quoted.test.js", "glob.test.mjs"):
                self.assertTrue(checker.test_resolves(root, f"package:packages/demo/test/{name}", set()),
                                name)
            self.assertFalse(checker.test_resolves(root, "package:packages/demo/test/other.test.js", set()))


if __name__ == "__main__":
    unittest.main()
