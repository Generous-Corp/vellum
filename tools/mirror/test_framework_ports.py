#!/usr/bin/env python3
"""The ports ledger's reading and replay, each rule with a passing case and a control."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("framework_ports", HERE / "framework_ports.py")
assert spec and spec.loader
fp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fp)
sys.path.insert(0, str(HERE))
import platform_closures  # noqa: E402

COMMIT = "a" * 40


def row(path: str = "framework/core/a/src/new.cpp", change: str = "added", **overrides) -> dict:
    base = {"framework_path": path, "change": change,
            "target": "a-target" if change == "added" and fp.compiled(path) else None,
            "origin": "pulp", "pulp_path": path.removeprefix("framework/"), "pulp_commits": [COMMIT],
            "framework_blob": "b" * 40 if change == "added" else None, "reason": "port"}
    return {**base, **overrides}


def ledger(rows: list) -> str:
    return json.dumps({"schema": fp.SCHEMA, "rows": rows})


class RowManifestTest(unittest.TestCase):
    def test_manifest_tracks_bytes_and_refuses_invalid_rows(self) -> None:
        import hashlib
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            rows = repo / fp.ROW_DIR
            rows.mkdir(parents=True)
            entry = row()
            path = repo / fp.next_row_file(repo, entry["framework_path"])
            path.write_text(json.dumps(entry))
            fp.write_row_manifest(repo)
            manifest = repo / "provenance/framework/ports.d-manifest.json"
            before = manifest.read_bytes()
            self.assertEqual(json.loads(before)["rows"], {
                path.relative_to(repo).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest(),
            })
            path.write_text("{}")
            with self.assertRaises(ValueError):
                fp.write_row_manifest(repo)
            self.assertEqual(manifest.read_bytes(), before)


class RowShapeTest(unittest.TestCase):
    def assertRowRefused(self, candidate, fragment: str) -> None:
        errors = fp.row_errors(candidate, "row")
        self.assertTrue(any(fragment in error for error in errors), errors)

    def test_well_formed_rows_pass(self) -> None:
        for candidate in (
            row(),
            row("framework/core/a/include/vellum/a/new.hpp"),
            row("framework/core/a/src/old.cpp", "removed"),
            row(origin="native", pulp_path=None, pulp_commits=[], framework_blob=None),
            row(pulp_commits=[COMMIT, "b" * 40]),
        ):
            self.assertEqual(fp.row_errors(candidate, "row"), [], candidate)

    def test_keys_are_exact(self) -> None:
        self.assertRowRefused({**row(), "extra": 1}, "must have exactly")
        missing = row()
        del missing["reason"]
        self.assertRowRefused(missing, "must have exactly")
        self.assertRowRefused("framework/a.cpp", "must have exactly")

    def test_paths_stay_inside_framework(self) -> None:
        for path in ("graphics/a.cpp", "framework/../graphics/a.cpp", "/framework/a.cpp", "framework/./a.cpp",
                     "framework//a.cpp", "framework/a b.cpp", "framework/", "frameworkx/a.cpp", 7):
            self.assertRowRefused(row(target="t") | {"framework_path": path}, "not a safe path inside framework/")

    def test_third_party_source_is_not_ported_through_the_ledger(self) -> None:
        self.assertRowRefused(row("framework/external/x/x.c"), "third-party source")
        self.assertRowRefused(row("framework/external/x/x.c", "removed"), "third-party source")

    def test_change_origin_and_reason_are_closed_sets(self) -> None:
        self.assertRowRefused(row(change="edited"), "change must be one of")
        self.assertRowRefused(row(origin="upstream"), "origin must be one of")
        self.assertRowRefused(row(reason="  "), "reason must be a non-empty string")

    def test_a_pulp_row_names_full_distinct_commits(self) -> None:
        for commits in ([], [COMMIT[:12]], [COMMIT, COMMIT], COMMIT, ["A" * 40], [None]):
            self.assertRowRefused(row(pulp_commits=commits), "distinct full Pulp commit ids")
        self.assertRowRefused(row(pulp_path="../core/a.cpp"), "not a safe relative path")
        self.assertRowRefused(row(pulp_path=None), "not a safe relative path")

    def test_only_an_added_pulp_row_records_the_joining_blob(self) -> None:
        for blob in (None, "b" * 39, "B" * 40, 7):
            self.assertRowRefused(row(framework_blob=blob), "records the file's git blob id")
        self.assertRowRefused(row("framework/core/a/src/old.cpp", "removed", framework_blob="b" * 40),
                              "framework_blob is null unless")
        self.assertRowRefused(row(origin="native", pulp_path=None, pulp_commits=[]), "framework_blob is null unless")

    def test_a_native_row_names_no_pulp_source(self) -> None:
        self.assertRowRefused(row(origin="native"), "a native row has pulp_path null")
        self.assertRowRefused(row(origin="native", pulp_path=None), "a native row has pulp_path null")

    def test_only_an_added_compilable_source_names_a_target(self) -> None:
        for suffix in sorted(fp.SOURCE_SUFFIXES):
            self.assertRowRefused(row(f"framework/core/a/src/new{suffix}", target=None), "target must name")
        self.assertRowRefused(row(target="bad target"), "target must name")
        self.assertRowRefused(row("framework/core/a/include/vellum/a/new.hpp", target="a-target"),
                              "target is null unless")
        self.assertRowRefused(row("framework/core/a/src/old.cpp", "removed", target="a-target"),
                              "target is null unless")


class LedgerReadTest(unittest.TestCase):
    def test_document_shape(self) -> None:
        self.assertEqual(fp.parse(ledger([row()])), ([row()], []))
        for text in ("[", "[]", json.dumps({"schema": "other", "rows": []}),
                     json.dumps({"schema": fp.SCHEMA, "rows": {}}),
                     json.dumps({"schema": fp.SCHEMA, "rows": [], "note": ""})):
            rows, errors = fp.parse(text)
            self.assertEqual(rows, [])
            self.assertTrue(errors, text)

    def test_one_bad_row_withholds_every_row(self) -> None:
        rows, errors = fp.parse(ledger([row(), row(change="edited")]))
        self.assertEqual(rows, [])
        self.assertIn("rows[1]", errors[0])

    def test_a_missing_ledger_is_empty_and_a_symlink_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            self.assertEqual(fp.load(repo), ([], []))
            (repo / fp.LEDGER).parent.mkdir(parents=True)
            (repo / "elsewhere.json").write_text(ledger([row()]), encoding="utf-8")
            (repo / fp.LEDGER).symlink_to(repo / "elsewhere.json")
            self.assertEqual(fp.load(repo), ([], [f"{fp.LEDGER}: is a symlink"]))
            (repo / fp.LEDGER).unlink()
            (repo / fp.LEDGER).write_text(ledger([row()]), encoding="utf-8")
            self.assertEqual(fp.load(repo), ([row()], []))


class RowFileTest(unittest.TestCase):
    """ports.d/: one row per file, so concurrent ports add different files and never conflict."""

    def write(self, repo: Path, entry: dict, n: int = 1, name: str | None = None) -> Path:
        path = repo / fp.ROW_DIR / (name or fp.row_file_name(entry["framework_path"], n))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entry), encoding="utf-8")
        return path

    def test_row_files_load_after_the_ledger_in_path_order(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo / fp.LEDGER).parent.mkdir(parents=True)
            (repo / fp.LEDGER).write_text(ledger([row("framework/core/a/src/z.cpp")]), encoding="utf-8")
            b, a = row("framework/core/a/src/b.cpp"), row("framework/core/a/src/a.cpp")
            self.write(repo, b)
            self.write(repo, a)
            scoped = row("framework/core/a/src/a.cpp", "scoped", platforms=["macos-arm64", "linux-x64"],
                         framework_blob=None, target="a-target")
            self.write(repo, scoped, 2)
            entries, errors = fp.load_entries(repo)
            self.assertEqual(errors, [])
            self.assertEqual([ident.split("/")[-1] for ident, _ in entries],
                             ["ports.json rows[0]", fp.row_file_name(a["framework_path"], 1),
                              fp.row_file_name(a["framework_path"], 2), fp.row_file_name(b["framework_path"], 1)])
            self.assertEqual(fp.scopes(repo, set()), ({"framework/core/a/src/a.cpp": frozenset(["macos-arm64",
                                                       "linux-x64"]), "framework/core/a/src/b.cpp":
                                                       frozenset(["macos-arm64"]), "framework/core/a/src/z.cpp":
                                                       frozenset(["macos-arm64"])}, []))

    def test_a_row_file_must_carry_its_own_name(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            self.write(repo, row())
            self.assertEqual(fp.load(repo), ([row()], []))  # control
            cases = {
                "misnamed": (fp.row_file_name("framework/core/a/src/other.cpp", 1), "names another path"),
                "wrong pattern": ("new.cpp.json", "is named <basename>"),
                "numbered from 2": (fp.row_file_name(row()["framework_path"], 2), "count from 1"),
            }
            for label, (name, fragment) in cases.items():
                with self.subTest(label), tempfile.TemporaryDirectory() as other:
                    self.write(Path(other), row(), name=name)
                    rows, errors = fp.load(Path(other))
                    self.assertEqual(rows, [])
                    self.assertTrue(any(fragment in error for error in errors), errors)

    def test_a_row_file_is_a_regular_file_and_a_well_formed_row(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            target = self.write(repo, row())
            link = target.parent / fp.row_file_name("framework/core/a/src/linked.cpp", 1)
            link.symlink_to(target.name)
            self.assertTrue(any("not a link" in e for e in fp.load(repo)[1]))
            link.unlink()
            target.write_text(json.dumps(dict(row(), reason="")), encoding="utf-8")
            self.assertTrue(any("reason must be" in e for e in fp.load(repo)[1]))
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo / fp.ROW_DIR).parent.mkdir(parents=True)
            (repo / "elsewhere").mkdir()
            (repo / fp.ROW_DIR).symlink_to(repo / "elsewhere")
            self.assertEqual(fp.load(repo), ([], [f"{fp.ROW_DIR}: is a symlink"]))

    def test_two_concurrent_ports_load_the_same_in_either_merge_order(self) -> None:
        first, second = row("framework/core/a/src/first.cpp"), row("framework/core/b/src/second.cpp")
        results = []
        for order in ((first, second), (second, first)):
            with tempfile.TemporaryDirectory() as temporary:
                repo = Path(temporary)
                for entry in order:
                    self.write(repo, entry)
                results.append(fp.load_entries(repo))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0][1], [])
        # Distinct paths give distinct file names, so the two pull requests touch no common file.
        self.assertNotEqual(fp.row_file_name(first["framework_path"], 1),
                            fp.row_file_name(second["framework_path"], 1))

    def test_replay_judges_each_path_on_its_own(self) -> None:
        # The reason row files may sort by path: interleaving the rows of different
        # paths, each path's own order kept, never changes replay's result.
        import random
        a, b, c = "framework/core/a/src/a.cpp", "framework/core/a/src/b.cpp", "framework/core/a/src/c.cpp"
        transferred = {c}
        per_path = [
            [row(a), row(a, "scoped", platforms=["macos-arm64", "linux-x64"], framework_blob=None, target="a-target"),
             row(a, "removed", target=None, framework_blob=None)],
            [row(b, platforms=["linux-x64"]), row(b, "scoped", platforms=["wasm32"], framework_blob=None, target="a-target")],
            [row(c, "removed", target=None, framework_blob=None), row(c)],  # re-adding a transferred path fails
        ]
        reference = fp.replay_scoped([r for rows in per_path for r in rows], transferred)
        generator = random.Random(1215)
        for _ in range(200):
            queues = [list(rows) for rows in per_path]
            merged = []
            while any(queues):
                queue = generator.choice([q for q in queues if q])
                merged.append(queue.pop(0))
            result = fp.replay_scoped(merged, transferred)
            self.assertEqual(result[:3], reference[:3])
            self.assertEqual(sorted(e.split(": ", 1)[1] for e in result[3]),
                             sorted(e.split(": ", 1)[1] for e in reference[3]))
        self.assertTrue(reference[3])  # control: the fixture does exercise an error

    def test_row_file_paths_fit_the_windows_checkout(self) -> None:
        repo = HERE.parents[1]
        paths = [p.relative_to(repo).as_posix() for p in (repo / "framework").rglob("*") if p.is_file()]
        self.assertTrue(paths)
        longest = max(len(f"{fp.ROW_DIR}/{fp.row_file_name(path, 99)}") for path in paths)
        self.assertLessEqual(longest, fp.ROW_PATH_LIMIT)
        # The loader refuses a name past the limit.
        long_name = "x" * 120 + ".cpp"
        path = f"framework/core/a/src/{long_name}"
        with tempfile.TemporaryDirectory() as temporary:
            self.write(Path(temporary), row(path))
            self.assertTrue(any("Windows checkout" in e for e in fp.load(Path(temporary))[1]))

    def test_the_name_command_prints_the_next_free_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            path = "framework/core/a/src/new.cpp"
            self.assertEqual(fp.next_row_file(repo, path), f"{fp.ROW_DIR}/{fp.row_file_name(path, 1)}")
            self.write(repo, row(path))
            self.assertEqual(fp.next_row_file(repo, path), f"{fp.ROW_DIR}/{fp.row_file_name(path, 2)}")


class ReplayTest(unittest.TestCase):
    TRANSFERRED = {"framework/core/a/src/a.cpp", "framework/core/a/src/b.cpp"}

    def replay(self, rows: list) -> tuple:
        return fp.replay(rows, set(self.TRANSFERRED))

    def test_additions_and_removals_make_the_file_set(self) -> None:
        new, gone = "framework/core/a/src/new.cpp", "framework/core/a/src/a.cpp"
        added, removed, errors = self.replay([row(new), row(gone, "removed")])
        self.assertEqual((sorted(added), removed, errors), ([new], {gone}, []))
        self.assertEqual(added[new]["target"], "a-target")

    def test_a_transferred_file_may_only_be_removed_and_only_once(self) -> None:
        gone = "framework/core/a/src/a.cpp"
        _, _, errors = self.replay([row(gone)])
        self.assertIn("a ledger row may only remove it", errors[0])
        _, _, errors = self.replay([row(gone, "removed"), row(gone)])
        self.assertIn("a ledger row may only remove it", errors[0])
        _, _, errors = self.replay([row(gone, "removed"), row(gone, "removed")])
        self.assertIn("cannot be removed", errors[0])

    def test_a_path_is_added_only_while_absent_and_removed_only_while_present(self) -> None:
        new = "framework/core/a/src/new.cpp"
        _, _, errors = self.replay([row(new), row(new)])
        self.assertIn("already added", errors[0])
        _, _, errors = self.replay([row(new, "removed")])
        self.assertIn("cannot be removed", errors[0])
        # Control: add, remove, add again replays, ending added.
        added, removed, errors = self.replay([row(new), row(new, "removed"), row(new)])
        self.assertEqual((sorted(added), removed, errors), ([new], set(), []))

    def test_a_broken_ledger_never_widens_the_file_set(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo / fp.LEDGER).parent.mkdir(parents=True)
            (repo / fp.LEDGER).write_text(ledger([row(), row("framework/core/a/src/a.cpp", "removed")]),
                                          encoding="utf-8")
            expected, added, removed, errors = fp.file_set(repo, set(self.TRANSFERRED))
            self.assertEqual(errors, [])
            self.assertEqual(expected, {"framework/core/a/src/b.cpp", "framework/core/a/src/new.cpp"})
            (repo / fp.LEDGER).write_text(ledger([row(), row()]), encoding="utf-8")
            expected, added, removed, errors = fp.file_set(repo, set(self.TRANSFERRED))
            self.assertTrue(errors)
            self.assertEqual((expected, added, removed), (self.TRANSFERRED, {}, set()))


LIB_SOURCE = "framework/core/example/src/example.cpp"
TOOL_SOURCE = "framework/core/example/src/example_tool.cpp"


def unit_target(name: str = "vellum-example", **overrides) -> dict:
    base = {"name": name, "type": "STATIC_LIBRARY", "unit": "example", "sources": [LIB_SOURCE],
            "include_dirs": ["core/example/include"], "compile_definitions": ["VELLUM_EXAMPLE=1"],
            "link_targets": ["pulp-runtime"], "reason": "a unit no closure builds"}
    return {**base, **overrides}


def tool_target(**overrides) -> dict:
    fields = {"type": "EXECUTABLE", "unit": None, "sources": [TOOL_SOURCE], "include_dirs": [],
              "compile_definitions": [], "link_targets": ["vellum-example"], **overrides}
    return unit_target("vellum-example-tool", **fields)


def manifest(targets: list) -> str:
    return json.dumps({"schema": fp.UNITS_SCHEMA, "targets": targets})


class UnitTargetShapeTest(unittest.TestCase):
    def assertTargetRefused(self, candidate, fragment: str) -> None:
        errors = fp.unit_target_errors(candidate, "target")
        self.assertTrue(any(fragment in error for error in errors), (candidate, errors))

    def test_well_formed_targets_pass(self) -> None:
        for candidate in (unit_target(), tool_target(), unit_target(compile_definitions=["A", "B=x.y"])):
            self.assertEqual(fp.unit_target_errors(candidate, "target"), [], candidate)

    def test_keys_are_exact(self) -> None:
        self.assertTargetRefused({**unit_target(), "extra": 1}, "must have exactly")
        missing = unit_target()
        del missing["link_targets"]
        self.assertTargetRefused(missing, "must have exactly")

    def test_name_type_and_unit(self) -> None:
        self.assertTargetRefused(unit_target("bad name"), "is not a target name")
        self.assertTargetRefused(unit_target(type="SHARED_LIBRARY"), "type must be one of")
        self.assertTargetRefused(unit_target(unit=None), "names the new unit")
        self.assertTargetRefused(tool_target(unit="example"), "an executable belongs to no unit")

    def test_a_new_target_carries_no_pulp_name(self) -> None:
        self.assertTargetRefused(unit_target("pulp-example"), "may not carry a Pulp name")
        self.assertTargetRefused(unit_target(unit="pulp-scene"), "may not carry a Pulp name")

    def test_sources_are_compilable_framework_paths(self) -> None:
        for sources in ([], [LIB_SOURCE, LIB_SOURCE], "x.cpp", None):
            self.assertTargetRefused(unit_target(sources=sources), "sources must list")
        for source in ("graphics/a.cpp", "framework/../a.cpp", "framework/core/example/include/e.hpp"):
            self.assertTargetRefused(unit_target(sources=[source]), "is not a compilable path inside")

    def test_include_dirs_definitions_links_and_reason(self) -> None:
        self.assertTargetRefused(unit_target(include_dirs=["../graphics"]), "is not a safe path")
        self.assertTargetRefused(unit_target(include_dirs="core"), "include_dirs must be a list")
        self.assertTargetRefused(unit_target(compile_definitions=["-DX"]), "compile_definitions must be")
        self.assertTargetRefused(unit_target(compile_definitions=["X=a b"]), "compile_definitions must be")
        self.assertTargetRefused(unit_target(link_targets=["a", "a"]), "link_targets must be")
        self.assertTargetRefused(unit_target(link_targets=["vellum-example"]), "links itself")
        self.assertTargetRefused(unit_target(reason=" "), "reason must be")

    def test_reserved_definitions_are_refused(self) -> None:
        for item in ("VELLUM_MIRROR_BUILD", "VELLUM_MIRROR_BUILD=1", "GPU_RUNTIME_BENCHMARK=1", "GPU_RUNTIME_X"):
            self.assertTargetRefused(unit_target(compile_definitions=[item]), "is reserved")
        self.assertEqual(fp.unit_target_errors(unit_target(compile_definitions=["VELLUM_MIRROR_BUILDER=1"]), "t"), [])

    def test_document_shape_and_one_bad_target_withholds_all(self) -> None:
        for text in ("[", json.dumps({"schema": "other", "targets": []}),
                     json.dumps({"schema": fp.UNITS_SCHEMA, "targets": {}}),
                     json.dumps({"schema": fp.UNITS_SCHEMA, "targets": [], "note": ""})):
            self.assertEqual(fp.parse_units(text)[0], [])
            self.assertTrue(fp.parse_units(text)[1], text)
        targets, errors = fp.parse_units(manifest([unit_target(), unit_target(type="X")]))
        self.assertEqual(targets, [])
        self.assertIn("targets[1]", errors[0])
        self.assertEqual(fp.parse_units(manifest([unit_target()])), ([unit_target()], []))


class DeclaredUnitsTest(unittest.TestCase):
    """A declared target agrees with the ledger, source by source, and links only what is declared before it."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.repo = Path(self.temporary.name)
        (self.repo / "framework/core/example/include").mkdir(parents=True)
        self.added = {LIB_SOURCE: row(LIB_SOURCE, target="vellum-example"),
                      TOOL_SOURCE: row(TOOL_SOURCE, target="vellum-example-tool")}

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, targets: list) -> None:
        (self.repo / fp.UNITS).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / fp.UNITS).write_text(manifest(targets), encoding="utf-8")

    def assertDeclaredRefused(self, targets: list, fragment: str) -> None:
        self.write(targets)
        declared, errors = fp.declared_units(self.repo, self.added)
        self.assertEqual(declared, [])
        self.assertTrue(any(fragment in error for error in errors), errors)

    def test_a_missing_manifest_declares_nothing_and_a_symlink_is_refused(self) -> None:
        self.assertEqual(fp.declared_units(self.repo, {}), ([], []))
        (self.repo / fp.UNITS).parent.mkdir(parents=True)
        (self.repo / "elsewhere.json").write_text(manifest([]), encoding="utf-8")
        (self.repo / fp.UNITS).symlink_to(self.repo / "elsewhere.json")
        self.assertEqual(fp.declared_units(self.repo, {}), ([], [f"{fp.UNITS}: is a symlink"]))

    def test_matching_targets_are_declared(self) -> None:
        self.write([unit_target(), tool_target()])
        self.assertEqual(fp.declared_units(self.repo, self.added), ([unit_target(), tool_target()], []))

    def test_a_source_needs_its_ledger_row_with_this_target(self) -> None:
        del self.added[TOOL_SOURCE]
        self.assertDeclaredRefused([unit_target(), tool_target()], "has no ports ledger row adding it")
        self.added[TOOL_SOURCE] = row(TOOL_SOURCE, target="vellum-example")
        self.assertDeclaredRefused([unit_target(), tool_target()], "is added by its ledger row to vellum-example")

    def test_a_ledger_row_for_a_declared_target_must_be_listed(self) -> None:
        self.assertDeclaredRefused([unit_target(), tool_target(sources=[LIB_SOURCE])],
                                   "does not list it in")

    def test_a_declared_link_names_an_earlier_library(self) -> None:
        self.assertDeclaredRefused([tool_target(), unit_target()], "which is declared after it")
        tool = tool_target()
        self.assertDeclaredRefused([unit_target(), tool, unit_target("vellum-other", sources=[TOOL_SOURCE],
                                                                     link_targets=["vellum-example-tool"])],
                                   "links the executable")
        self.assertDeclaredRefused([unit_target(), unit_target()], "is declared twice")

    def test_an_include_directory_must_exist_under_framework(self) -> None:
        self.assertDeclaredRefused([unit_target(include_dirs=["core/missing/include"]), tool_target()],
                                   "is not a directory framework/ holds")



IOS = frozenset({"ios-device-arm64", "ios-simulator-arm64"})
ANDROID = frozenset({"android-arm64-v8a", "android-x86_64"})


class PlatformScopeTest(unittest.TestCase):
    """Schema v2: a compiled source carries the platforms it is compiled on."""

    SRC = "framework/core/a/src/new.cpp"

    def scoped(self, platforms, path: str = SRC, **overrides) -> dict:
        fields = {"target": "a-target", "framework_blob": None, "platforms": platforms, **overrides}
        return row(path, "scoped", **fields)

    def errors(self, candidate) -> list:
        return fp.row_errors(candidate, "row")

    def assertRefused(self, candidate, fragment: str) -> None:
        errors = self.errors(candidate)
        self.assertTrue(any(fragment in error for error in errors), errors)

    def test_a_compiled_row_may_name_known_platforms(self) -> None:
        self.assertEqual(self.errors(row(platforms=["linux-x64", "macos-arm64"])), [])
        self.assertEqual(self.errors(self.scoped(["windows-x64"])), [])

    def test_platform_lists_are_checked(self) -> None:
        self.assertRefused(row(platforms=["beos-ppc"]), "unknown platform")
        self.assertRefused(row(platforms=[]), "non-empty list")
        self.assertRefused(row(platforms=["linux-x64", "linux-x64"]), "non-empty list")
        self.assertRefused(row(platforms="linux-x64"), "non-empty list")

    def test_only_compiled_sources_carry_a_scope(self) -> None:
        self.assertRefused(row("framework/core/a/include/vellum/a/new.hpp", platforms=["linux-x64"]),
                           "platforms scope only a compilable source")
        self.assertRefused(row("framework/core/a/src/old.cpp", "removed", platforms=["linux-x64"]),
                           "platforms scope only a compilable source")
        self.assertRefused(self.scoped(["linux-x64"], path="framework/core/a/include/a.hpp", target=None),
                           "only a compilable source can be scoped")

    def test_a_scoped_row_names_its_platforms_and_target(self) -> None:
        missing = self.scoped(["linux-x64"])
        del missing["platforms"]
        self.assertRefused(missing, "names the platforms")
        self.assertRefused(self.scoped(["linux-x64"], target=None), "target must name")
        self.assertRefused(self.scoped(["linux-x64"], framework_blob="b" * 40), "framework_blob is null")

    def test_a_v1_document_holds_no_scope(self) -> None:
        document = json.dumps({"schema": fp.SCHEMA_V1, "rows": [row(platforms=["linux-x64"])]})
        rows, errors = fp.parse(document)
        self.assertEqual(rows, [])
        self.assertTrue(any("needs schema" in error for error in errors), errors)
        document = json.dumps({"schema": fp.SCHEMA_V1, "rows": [row(), self.scoped(["linux-x64"])]})
        self.assertTrue(any("needs schema" in error for error in fp.parse(document)[1]))
        # Control: the landed v1 shape still reads, and v2 reads the same rows with a scope.
        self.assertEqual(fp.parse(json.dumps({"schema": fp.SCHEMA_V1, "rows": [row()]}))[1], [])
        self.assertEqual(fp.parse(ledger([row(platforms=["linux-x64"])]))[1], [])

    def test_the_committed_ledger_reads_the_same_as_v1_and_v2(self) -> None:
        # The ledger moved from v1 to v2 with its rows unchanged: every
        # unscoped row reads identically under both schemas, and a scope is
        # refused only under v1.
        repo = HERE.parent.parent
        committed = json.loads((repo / fp.LEDGER).read_text(encoding="utf-8"))
        self.assertEqual(committed["schema"], fp.SCHEMA)
        unscoped = [r for r in committed["rows"] if "platforms" not in r and r["change"] != "scoped"]
        self.assertGreaterEqual(len(unscoped), 29)
        as_v1 = fp.parse(json.dumps({"schema": fp.SCHEMA_V1, "rows": unscoped}))
        as_v2 = fp.parse(json.dumps({"schema": fp.SCHEMA, "rows": unscoped}))
        self.assertEqual(as_v1[1], [])
        self.assertEqual(as_v1, as_v2)
        self.assertEqual(as_v2[0], unscoped)
        # Control: a v1 document carrying a scoped row is refused, so the equality
        # above is not the parser accepting anything.
        scoped = [dict(unscoped[0], platforms=["linux-x64"])] if fp.compiled(unscoped[0]["framework_path"]) else \
            [row(platforms=["linux-x64"])]
        self.assertTrue(fp.parse(json.dumps({"schema": fp.SCHEMA_V1, "rows": scoped}))[1])

    def test_replay_scopes_each_added_source(self) -> None:
        header = row("framework/core/a/include/vellum/a/new.hpp")
        added, _, scopes, errors = fp.replay_scoped([row(), header], set())
        self.assertEqual(errors, [])
        self.assertEqual(scopes, {self.SRC: frozenset({"macos-arm64"})})
        self.assertIn(header["framework_path"], added)
        _, _, scopes, _ = fp.replay_scoped([row(platforms=["linux-x64"])], set())
        self.assertEqual(scopes[self.SRC], frozenset({"linux-x64"}))

    def test_a_scoped_row_replaces_the_scope_and_keeps_the_adding_row(self) -> None:
        adding = row(platforms=["linux-x64"])
        added, _, scopes, errors = fp.replay_scoped([adding, self.scoped(["linux-x64", "windows-x64"])], set())
        self.assertEqual(errors, [])
        self.assertEqual(scopes[self.SRC], frozenset({"linux-x64", "windows-x64"}))
        # The joining-blob check keys on the adding row; a scope change never replaces it.
        self.assertIs(added[self.SRC], adding)

    def test_a_scoped_row_needs_a_source_the_ledger_adds_to_the_same_target(self) -> None:
        _, _, scopes, errors = fp.replay_scoped([self.scoped(["linux-x64"])], set())
        self.assertTrue(any("cannot be scoped" in error for error in errors), errors)
        _, _, _, errors = fp.replay_scoped([self.scoped(["linux-x64"])], {self.SRC})
        self.assertTrue(any("cannot be scoped" in error for error in errors), errors)  # a transferred file
        _, _, _, errors = fp.replay_scoped([row(), self.scoped(["linux-x64"], target="b-target")], set())
        self.assertTrue(any("cannot move it" in error for error in errors), errors)

    def test_removing_and_re_adding_resets_the_scope(self) -> None:
        rows = [row(platforms=["linux-x64"]), self.scoped(["windows-x64"]), row(change="removed"), row()]
        _, _, scopes, errors = fp.replay_scoped(rows, set())
        self.assertEqual(errors, [])
        self.assertEqual(scopes[self.SRC], frozenset({"macos-arm64"}))
        _, removed, scopes, _ = fp.replay_scoped(rows[:3], set())
        self.assertNotIn(self.SRC, scopes)
        self.assertIn(self.SRC, removed)

    def test_a_scope_change_cannot_leave_the_macos_build(self) -> None:
        # The macOS closure is the only one landed: leaving it would leave the
        # source compiled nowhere a lane checks.
        for adding in (row(), row(platforms=["macos-arm64", "linux-x64"])):
            _, _, scopes, errors = fp.replay_scoped([adding, self.scoped(["linux-x64"])], set())
            self.assertTrue(any("cannot take it out of the macos-arm64 build" in e for e in errors), errors)
            # Control: a scope change that keeps macOS is accepted.
            _, _, scopes, errors = fp.replay_scoped([adding, self.scoped(["macos-arm64", "wasm32"])], set())
            self.assertEqual(errors, [])
            self.assertEqual(scopes[self.SRC], frozenset({"macos-arm64", "wasm32"}))
        # A source never compiled on macOS may gain it, then cannot lose it again.
        rows = [row(platforms=["linux-x64"]), self.scoped(["linux-x64", "macos-arm64"])]
        self.assertEqual(fp.replay_scoped(rows, set())[3], [])
        errors = fp.replay_scoped(rows + [self.scoped(["linux-x64"])], set())[3]
        self.assertTrue(any("cannot take it out" in e for e in errors), errors)

    def test_a_removal_cannot_carry_a_source_out_of_the_macos_build(self) -> None:
        removed = row(change="removed")
        for readd in (row(platforms=["wasm32"]), row(platforms=["linux-x64"])):
            errors = fp.replay_scoped([row(), removed, readd], set())[3]
            self.assertTrue(any("comes back only with macos-arm64" in e for e in errors), errors)
        # Also after a scope change brought it into macOS.
        rows = [row(platforms=["linux-x64"]), self.scoped(["linux-x64", "macos-arm64"]), removed,
                row(platforms=["linux-x64"])]
        self.assertTrue(any("comes back only" in e for e in fp.replay_scoped(rows, set())[3]))
        # Controls: back with macOS is fine; a source never on macOS may come back off it.
        self.assertEqual(fp.replay_scoped([row(), removed, row(platforms=["macos-arm64", "wasm32"])],
                                          set())[3], [])
        self.assertEqual(fp.replay_scoped([row(platforms=["linux-x64"]), removed, row(platforms=["wasm32"])],
                                          set())[3], [])

    def test_a_scoped_row_makes_no_provenance_claim_of_its_own(self) -> None:
        adding = row(platforms=["linux-x64"])
        for other, fragment in (({"pulp_path": "core/unrelated/x.cpp"}, "a scope change names the same"),
                                ({"origin": "native", "pulp_path": None, "pulp_commits": []},
                                 "a scope change names the same")):
            errors = fp.replay_scoped([adding, self.scoped(["windows-x64"], **other)], set())[3]
            self.assertTrue(any(fragment in e for e in errors), (other, errors))
        errors = fp.replay_scoped([adding, self.scoped(["windows-x64"], pulp_commits=["c" * 40])], set())[3]
        self.assertTrue(any("a scope change names the same" in e for e in errors), errors)
        # Control: the adding row's origin, Pulp path and commits.
        self.assertEqual(fp.replay_scoped([adding, self.scoped(["windows-x64"])], set())[3], [])

    def test_the_landed_ledger_scopes_only_rows_that_name_a_platform(self) -> None:
        # The last adding or scoping row sets the active source's scope.
        # An adding row without a platform list defaults to macOS.
        repo = HERE.parents[1]
        rows, errors = fp.load(repo)
        self.assertEqual(errors, [])
        added, _, scopes, replay_errors = fp.replay_scoped(rows, set())
        self.assertTrue(added, "the landed ledger adds no compiled source; this check sees nothing")
        self.assertEqual(replay_errors, [])
        active_rows = {r["framework_path"]: r for r in rows
                       if r["change"] in {"added", "scoped"}
                       and r["framework_path"] in added and fp.compiled(r["framework_path"])}
        self.assertTrue(any("platforms" not in r for r in active_rows.values()),
                        "no unscoped compiled row; this check sees nothing")
        self.assertEqual(scopes, {path: frozenset(r.get("platforms", ["macos-arm64"]))
                                  for path, r in active_rows.items()})

    def test_linux_platform_sources_keep_both_architectures(self) -> None:
        scopes, errors = fp.scopes(HERE.parents[1], set())
        self.assertEqual(errors, [])
        expected = frozenset({"linux-x64", "linux-arm64"})
        for path in (
            "framework/core/events/platform/linux/avahi_backend.cpp",
            "framework/core/events/platform/linux/libnotify_backend.cpp",
            "framework/core/platform/platform/linux/clipboard_linux.cpp",
            "framework/core/platform/platform/linux/environment_linux.cpp",
            "framework/core/platform/platform/linux/file_dialog_portal_linux.cpp",
        ):
            with self.subTest(path=path):
                # The Android closures compile the same two event backends.
                android = ANDROID if "/core/events/" in path else frozenset()
                self.assertEqual(scopes.get(path), expected | android)

    def test_shared_linux_sources_keep_macos_and_gain_windows_scope(self) -> None:
        scopes, errors = fp.scopes(HERE.parents[1], set())
        self.assertEqual(errors, [])
        expected = frozenset({"macos-arm64", "linux-arm64", "linux-x64", "windows-arm64", "windows-x64"}) | IOS | ANDROID
        for directory, sources in (
            ("platform", ("dialog_session", "open_url", "platform_dialogs_stub")),
            ("render", ("gpu_capabilities", "wgsl_compile", "wgsl_diagnostics")),
        ):
            for source in sources:
                path = f"framework/core/{directory}/src/{source}.cpp"
                with self.subTest(path=path):
                    self.assertEqual(scopes.get(path), expected)

    def test_wgsl_sources_compile_in_the_target_each_closure_uses(self) -> None:
        repo = HERE.parents[1]
        rows, errors = fp.load(repo)
        self.assertEqual(errors, [])
        added, _, scopes, _ = fp.replay_scoped(rows, set())
        overrides = fp.platform_targets(rows)
        for source in ("wgsl_compile", "wgsl_diagnostics"):
            path = f"framework/core/render/src/{source}.cpp"
            built = {}
            # A scope may land before its platform has a closure record.
            for platform in scopes[path] & set(platform_closures.index(repo)):
                _, units = platform_closures.load_record(repo, platform)
                built[platform] = [t["name"] for _, closure in units for t in closure.get("targets", [])
                                   if any(str(s).endswith(f"/{source}.cpp") for s in t.get("sources", []))]
            with self.subTest(source=source):
                self.assertEqual({platform: [fp.target_on(overrides, path, added[path], platform)]
                                  for platform in built}, built)
                self.assertLessEqual({"macos-arm64", "linux-x64"}, set(built))

    def test_no_source_loses_a_platform_an_earlier_row_gave_it(self) -> None:
        # A removal and a new adding row do not reset this: the file would
        # silently stop compiling on the platform.
        rows, errors = fp.load(HERE.parents[1])
        self.assertEqual(errors, [])
        scopes, errors = fp.scopes(HERE.parents[1], set())
        self.assertEqual(errors, [])
        self.assertEqual(fp.lost_platforms(rows, scopes), {})
        # Control: the same check sees a narrowing across a removal.
        history = [row(platforms=["macos-arm64", "linux-x64"]),
                   row(change="removed", target=None, framework_blob=None), row(platforms=["macos-arm64"])]
        _, _, narrowed, errors = fp.replay_scoped(history, set())
        self.assertEqual(errors, [])
        self.assertEqual(fp.lost_platforms(history, narrowed), {history[0]["framework_path"]: ["linux-x64"]})

    def test_platform_targets_follow_the_newest_row(self) -> None:
        scope = ["linux-x64", "macos-arm64"]
        adding = row(platforms=scope)
        path = adding["framework_path"]
        moved = self.scoped(scope, platform_targets={"linux-x64": "pulp-other"})
        self.assertEqual(fp.row_errors(moved, "row"), [])
        self.assertEqual(fp.replay_scoped([adding, moved], set())[3], [])
        overrides = fp.platform_targets([adding, moved])
        self.assertEqual(fp.target_on(overrides, path, adding, "linux-x64"), "pulp-other")
        self.assertEqual(fp.target_on(overrides, path, adding, "macos-arm64"), adding["target"])
        self.assertEqual(fp.platform_targets([adding, moved, self.scoped(scope)]), {})

    def test_malformed_platform_targets_are_refused(self) -> None:
        for value, fragment in (({}, "non-empty map"), ([], "non-empty map"),
                                ({"windows-x64": "pulp-other"}, "not in the row's platforms"),
                                ({"linux-x64": "bad name"}, "must name a mirrored target"),
                                ({"linux-x64": row()["target"]}, "repeats the row's target")):
            with self.subTest(value=value):
                errors = fp.row_errors(self.scoped(["linux-x64", "macos-arm64"], platform_targets=value), "row")
                self.assertTrue(any(fragment in e for e in errors), errors)
        errors = fp.row_errors(row(platforms=["linux-x64"], platform_targets={"linux-x64": "pulp-other"}), "row")
        self.assertTrue(any("only a scoped row" in e for e in errors), errors)

    def test_dialog_sources_are_scoped_to_every_platform(self) -> None:
        scopes, errors = fp.scopes(HERE.parents[1], set())
        self.assertEqual(errors, [])
        expected = frozenset({"macos-arm64", "linux-arm64", "linux-x64", "windows-arm64", "windows-x64"}) | IOS | ANDROID
        for source in ("alert", "file_dialog_async", "popup_menu_async"):
            path = f"framework/core/platform/src/{source}.cpp"
            with self.subTest(path=path):
                self.assertEqual(scopes.get(path), expected)

    def test_windows_popup_backend_is_native_and_scoped(self) -> None:
        rows, errors = fp.load(HERE.parents[1])
        self.assertEqual(errors, [])
        path = "framework/core/platform/platform/win/popup_window_win.cpp"
        entry = next(row for row in rows if row["framework_path"] == path)
        self.assertEqual(entry["origin"], "native")
        self.assertEqual(entry["target"], "pulp-platform")
        scopes, scope_errors = fp.scopes(HERE.parents[1], set())
        self.assertEqual(scope_errors, [])
        self.assertEqual(scopes[path], frozenset({"windows-arm64", "windows-x64"}))
    def test_windows_popup_replaces_the_null_backend(self) -> None:
        import mirror_package as mp
        repo = HERE.parents[1]
        native = str(repo / "framework/core/platform/platform/win/popup_window_win.cpp")
        fallback = str(repo / "framework/core/platform/src/popup_window_stub.cpp")
        for platform in ("windows-x64", "windows-arm64"):
            self.assertEqual(mp.select_popup_sources(repo, "pulp-platform", platform,
                                                     [native, fallback]), [native])
            self.assertEqual(mp.select_popup_sources(repo, "pulp-platform", platform,
                                                     [fallback]), [fallback])
        for target, platform in (("other", "windows-x64"), ("pulp-platform", "linux-x64")):
            self.assertEqual(mp.select_popup_sources(repo, target, platform, [native, fallback]),
                             [native, fallback])

    def test_windows_main_thread_fallback_is_pinned_and_scoped(self) -> None:
        rows, errors = fp.load(HERE.parents[1])
        self.assertEqual(errors, [])
        by_path = {row["framework_path"]: row for row in rows}
        source = by_path["framework/core/platform/src/main_thread_win32.cpp"]
        header = by_path["framework/core/platform/src/main_thread_win32.hpp"]
        self.assertEqual(source["platforms"], ["windows-arm64", "windows-x64"])
        self.assertEqual(source["origin"], "native")
        self.assertEqual(source["pulp_commits"], [])
        self.assertIsNone(source["pulp_path"])
        self.assertIsNone(source["framework_blob"])
        self.assertEqual(header["origin"], "native")
        self.assertEqual(header["pulp_commits"], [])
        self.assertIsNone(header["pulp_path"])
        self.assertIsNone(header["framework_blob"])
        self.assertEqual(source["target"], "pulp-platform")
        self.assertIsNone(header["target"])
        source_text = (HERE.parents[1] / source["framework_path"]).read_text(encoding="utf-8")
        self.assertIn("PostMessageW", source_text)
        self.assertIn("SetTimer", source_text)
        self.assertNotIn("namespace pulp::", source_text)

    # The Windows fallback cannot run on the hosts that run these tests, so its
    # thread-safety rules are pinned on the source: each check reads one member
    # function and fails when the rule is not written there. Each rule has a
    # control that removes it from a copy of the source and must be reported.
    WIN32_SOURCE = "framework/core/platform/src/main_thread_win32.cpp"

    @staticmethod
    def win32_body(text: str, signature: str) -> str:
        start = text.index(signature)
        depth, i = 0, text.index("{", start)
        begin = i
        while True:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
            if depth == 0:
                body = text[begin:i]
                return "\n".join(line for line in body.splitlines()
                                 if not line.lstrip().startswith("//"))

    def win32_rule_failures(self, text: str) -> list[str]:
        failures = []
        remove = self.win32_body(text, "void remove_timer(")
        touches = remove.find("timers_")
        guard = remove.find("on_ui_thread()")
        if guard < 0 or touches < 0 or guard > touches or "request_drain(" not in remove[:touches]:
            failures.append("1305-r1-f1: remove_timer touches timers_ before handing off a non-owner call")
        for name in ("acquire", "release"):
            body = self.win32_body(text, f"bool acquire(" if name == "acquire" else "void release(")
            if "lock_guard<std::mutex> own(ownership_mutex_)" not in body:
                failures.append(f"1305-r1-f2: {name} does not hold the ownership mutex")
        post = self.win32_body(text, "bool request_drain(")
        if "if (!PostMessageW(" not in post or "return false" not in post[post.index("PostMessageW"):]:
            failures.append("request_drain reports success when PostMessageW fails")
        return failures

    def test_windows_main_thread_fallback_thread_rules_are_written(self) -> None:
        text = (HERE.parents[1] / self.WIN32_SOURCE).read_text(encoding="utf-8")
        self.assertEqual(self.win32_rule_failures(text), [])
        header = (HERE.parents[1] / "framework/core/platform/src/main_thread_win32.hpp").read_text(
            encoding="utf-8")
        for declared in ("bool win32_fallback_live() noexcept;",
                         "const wchar_t* win32_fallback_class_name() noexcept;"):
            self.assertIn(declared, header)

    def test_windows_main_thread_fallback_rules_catch_each_defect(self) -> None:
        text = (HERE.parents[1] / self.WIN32_SOURCE).read_text(encoding="utf-8")
        # The original defects, written back into a copy of the source.
        no_handoff = text.replace("if (!on_ui_thread()) {\n            // timers_ and KillTimer",
                                  "if (false) {\n            // timers_ and KillTimer", 1)
        self.assertNotEqual(no_handoff, text)
        self.assertTrue(any("f1" in f for f in self.win32_rule_failures(no_handoff.replace(
            "request_drain([this, id] { remove_timer(id); });", ""))))
        no_lock = text.replace("std::lock_guard<std::mutex> own(ownership_mutex_);", "")
        self.assertNotEqual(no_lock, text)
        self.assertEqual(sum("f2" in f for f in self.win32_rule_failures(no_lock)), 2)
        ignores_post = text.replace("if (!PostMessageW(", "if (PostMessageW(")
        self.assertNotEqual(ignores_post, text)
        self.assertTrue(any("PostMessageW" in f for f in self.win32_rule_failures(ignores_post)))

    def test_main_thread_scope_includes_linux_and_windows(self) -> None:
        # Pulp compiles main_thread.cpp on every platform. The platform
        # records currently use it on macOS, both Linux architectures, and both Windows architectures.
        scopes, errors = fp.scopes(HERE.parents[1], set())
        self.assertEqual(errors, [])
        self.assertEqual(scopes.get("framework/core/platform/src/main_thread.cpp"),
                         frozenset({"macos-arm64", "linux-arm64", "linux-x64", "windows-arm64", "windows-x64"}) | IOS | ANDROID)

    def test_main_thread_dependent_sources_include_linux_arm64_and_windows_x64(self) -> None:
        # These sources are compiled by the platform records for all three
        # platforms that provide the current main-thread backend.
        scopes, errors = fp.scopes(HERE.parents[1], set())
        self.assertEqual(errors, [])
        for name in ("file_drag.cpp", "file_drag_stub.cpp", "popup_window_stub.cpp"):
            with self.subTest(name=name):
                self.assertEqual(scopes.get(f"framework/core/platform/src/{name}"),
                                 frozenset({"macos-arm64", "linux-arm64", "linux-x64", "windows-arm64", "windows-x64"}) | IOS | ANDROID)

    def test_platform_extensions_preserve_prior_scope_rows(self) -> None:
        rows, errors = fp.load(HERE.parents[1])
        self.assertEqual(errors, [])
        prior_scopes = {
            "file_drag.cpp": {"macos-arm64", "linux-x64", "windows-x64"},
            "file_drag_stub.cpp": {"macos-arm64", "linux-x64", "windows-x64"},
            "main_thread.cpp": {"macos-arm64", "linux-x64", "windows-x64"},
            "popup_window_stub.cpp": {"macos-arm64", "linux-x64", "windows-x64"},
        }
        for name, prior_scope in prior_scopes.items():
            with self.subTest(name=name):
                path = f"framework/core/platform/src/{name}"
                history = [row for row in rows if row["framework_path"] == path
                           and not (IOS | ANDROID) & set(row.get("platforms", ()))]
                # Linux ARM64 and then Windows ARM64 each extended the scope by one platform.
                for back, expected in ((2, prior_scope), (1, prior_scope | {"linux-arm64"})):
                    _, _, scopes_by_path, errors = fp.replay_scoped(history[:-back], set())
                    self.assertEqual(errors, [])
                    self.assertEqual(scopes_by_path.get(path), expected)
                    self.assertEqual(history[-back]["change"], "scoped")

    def test_plugin_instance_hooks_are_compiled_where_pulp_compiles_them(self) -> None:
        # Pulp's core/runtime/CMakeLists.txt adds plugin_instance_hooks.cpp to
        # pulp-runtime on every platform, so the ledger scope names macOS too.
        scopes, errors = fp.scopes(HERE.parents[1], set())
        self.assertEqual(errors, [])
        scope = scopes.get("framework/core/runtime/src/plugin_instance_hooks.cpp")
        self.assertIn("macos-arm64", scope)
        self.assertTrue({"linux-x64", "windows-x64"} <= scope)

    def test_scopes_reads_the_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / fp.LEDGER).parent.mkdir(parents=True)
            (repo / fp.LEDGER).write_text(ledger([row(platforms=["linux-x64"])]), encoding="utf-8")
            scopes, errors = fp.scopes(repo, set())
            self.assertEqual(errors, [])
            self.assertTrue(fp.compiled_on(scopes, self.SRC, "linux-x64"))
            self.assertFalse(fp.compiled_on(scopes, self.SRC, "macos-arm64"))
            # A broken ledger scopes nothing.
            (repo / fp.LEDGER).write_text(ledger([row(platforms=["nope"])]), encoding="utf-8")
            self.assertEqual(fp.scopes(repo, set())[0], {})

    def test_every_non_apple_slice_compiling_main_thread_also_defines_the_scope(self) -> None:
        # main_thread.cpp defines MainThreadScope only for Apple; elsewhere the
        # definitions come from the host run-loop source. A slice that compiles
        # the first without the second ships the header with nothing behind it.
        main, host = ("framework/core/platform/src/main_thread.cpp",
                      "framework/core/platform/src/main_thread_host.cpp")
        self.assertIn("MainThreadScope::MainThreadScope()",
                      (HERE.parents[1] / host).read_text(encoding="utf-8"))
        scopes, errors = fp.scopes(HERE.parents[1], set())
        self.assertEqual(errors, [])
        for platform in sorted(scopes.get(main, frozenset()) - {"macos-arm64"} - IOS):
            with self.subTest(platform=platform):
                self.assertTrue(fp.compiled_on(scopes, host, platform),
                                f"{main} is compiled on {platform}, {host} is not")

    def test_declared_targets_carry_a_covered_scope(self) -> None:
        target = {"name": "vellum-a", "type": "STATIC_LIBRARY", "unit": "a", "sources": [self.SRC],
                  "include_dirs": [], "compile_definitions": [], "link_targets": [], "reason": "r",
                  "platforms": ["linux-x64"]}
        self.assertEqual(fp.unit_target_errors(target, "t"), [])
        self.assertTrue(fp.unit_target_errors({**target, "platforms": ["nope"]}, "t"))
        added = {self.SRC: row(target="vellum-a", platforms=["linux-x64"])}
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            self.assertEqual(fp.units_errors(repo, [target], added), [])
            wider = {**target, "platforms": ["linux-x64", "macos-arm64"]}
            self.assertTrue(any("is not scoped" in e for e in fp.units_errors(repo, [wider], added)))
            # An unscoped target means macOS, which this source is not scoped to.
            plain = {k: v for k, v in target.items() if k != "platforms"}
            self.assertTrue(any("is not scoped" in e for e in fp.units_errors(repo, [plain], added)))
            # A later scoped row widens the source, so the wider target is covered.
            widened = {self.SRC: frozenset({"linux-x64", "macos-arm64"})}
            self.assertEqual(fp.units_errors(repo, [wider], added, widened), [])
        # A declared target links only declared targets that cover its platforms.
        lib_b = {**target, "name": "vellum-b", "unit": "b", "sources": [], "link_targets": ["vellum-a"],
                 "platforms": ["linux-x64", "macos-arm64"]}
        with tempfile.TemporaryDirectory() as directory:
            errors = fp.units_errors(Path(directory), [target, lib_b], added)
            self.assertTrue(any("where the target it links, vellum-a, is not" in e for e in errors), errors)
            lib_b["platforms"] = ["linux-x64"]
            self.assertFalse(any("target it links" in e for e in fp.units_errors(Path(directory),
                                                                                    [target, lib_b], added)))
        v1 = json.dumps({"schema": fp.UNITS_SCHEMA_V1, "targets": [target]})
        self.assertTrue(any("needs schema" in e for e in fp.parse_units(v1)[1]))


class CheckedInLedgerIsAppendOnlyTest(unittest.TestCase):
    """The judge's append-only rule, run before CI: the ledger parses and keeps the merge base's rows first."""

    @staticmethod
    def ledger_text(root: Path) -> str:
        """The ledger text through the helper's guarded reader: a symlink on the path is an error, not followed."""
        plm_spec = importlib.util.spec_from_file_location("ports_ledger_merge", HERE / "ports_ledger_merge.py")
        assert plm_spec and plm_spec.loader
        plm = importlib.util.module_from_spec(plm_spec)
        plm_spec.loader.exec_module(plm)
        return plm.read_working(root)

    def test_a_symlinked_ledger_is_refused_even_with_no_comparison_ref(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "checkout"
            outside = Path(directory) / "outside.json"
            outside.write_text('{"schema": "x", "rows": []}', encoding="utf-8")
            (root / fp.LEDGER).parent.mkdir(parents=True)
            (root / fp.LEDGER).symlink_to(outside)  # no git repo, so no origin/main: the helper never runs
            with self.assertRaises(Exception) as caught:
                self.ledger_text(root)
            self.assertIn("symlink", str(caught.exception))

    def test_the_checked_in_ledger_parses_and_is_append_only_against_origin_main(self) -> None:
        import subprocess
        import sys
        root = HERE.parents[1]
        text = self.ledger_text(root)
        self.assertEqual(fp.parse(text)[1], [], "the ledger must parse; if a merge broke it, run "
                         "tools/mirror/ports_ledger_merge.py --merge --write")
        ref = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "--quiet", "origin/main"],
                             capture_output=True, text=True, check=False)
        if ref.returncode == 1:  # rev-parse --verify --quiet: 1 means the ref is absent
            self.skipTest("no origin/main to compare against")
        self.assertEqual(ref.returncode, 0, f"git rev-parse origin/main failed: {ref.stderr.strip()}")
        probe = subprocess.run(["git", "-C", str(root), "merge-base", "HEAD", "origin/main"],
                               capture_output=True, text=True, check=False)
        self.assertEqual(probe.returncode, 0, f"origin/main exists but git merge-base failed: {probe.stderr.strip()}")
        done = subprocess.run([sys.executable, str(HERE / "ports_ledger_merge.py"), "--root", str(root), "--check"],
                              capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)


class ShippedLedgerScopeTest(unittest.TestCase):
    """The committed ledger compiles each view-script source on every platform that builds the target."""

    @staticmethod
    def closure_scope_mismatches(repo: Path, platforms: tuple[str, ...]) -> list[str]:
        """List selected closure sources whose active ledger scope omits that platform."""
        rows, errors = fp.load(repo)
        if errors:
            return [f"ports ledger: {error}" for error in errors]
        _, _, scopes, errors = fp.replay_scoped(rows, set())
        if errors:
            return [f"ports ledger: {error}" for error in errors]
        mismatches = []
        for platform in platforms:
            if platform not in platform_closures.index(repo):
                continue
            _, units = platform_closures.load_record(repo, platform)
            for _, closure in units:
                for target in closure.get("targets", []):
                    for source in target.get("sources", []):
                        if not isinstance(source, str) or source.startswith("@"):
                            continue
                        framework_path = "framework/" + fp.relocated(source)
                        if (fp.compiled(framework_path) and framework_path in scopes
                                and platform not in scopes[framework_path]):
                            mismatches.append(f"{platform}: {framework_path}")
        return mismatches

    # The platforms whose sources have all landed. Add a platform with the change that lands its last one.
    COMPLETE_PLATFORMS = ("linux-arm64", "macos-arm64")

    def test_complete_platforms_scope_every_source_their_closures_compile(self) -> None:
        self.assertEqual(self.closure_scope_mismatches(HERE.parents[1], self.COMPLETE_PLATFORMS), [])

    def test_a_merge_that_keeps_one_of_two_rows_with_the_same_number_is_seen(self) -> None:
        # Two branches each wrote row 2 for a source. Keeping one file drops the other branch's platform,
        # and no row is left to say so: only the closure still names the source there.
        path = "framework/core/a/src/new.cpp"
        first = row(platforms=["macos-arm64"])
        kept = row(change="scoped", target="a-target", framework_blob=None, platforms=["macos-arm64", "linux-x64"])
        both = row(change="scoped", target="a-target", framework_blob=None, platforms=["macos-arm64", "linux-x64", "linux-arm64"])
        closure = {"targets": [{"name": "a", "sources": ["core/a/src/new.cpp"]}]}
        for newest, expected in ((kept, [f"linux-arm64: {path}"]), (both, [])):
            with mock.patch.object(fp, "load", return_value=([first, newest], [])), \
                    mock.patch.object(platform_closures, "index", return_value={"linux-arm64": "a"}), \
                    mock.patch.object(platform_closures, "load_record", return_value=({}, [("a", closure)])):
                self.assertEqual(self.closure_scope_mismatches(HERE.parents[1], ("linux-arm64",)), expected)

    def test_error_scopes_are_compiled_beside_the_binding_that_calls_them(self) -> None:
        repo = HERE.parent.parent
        rows, errors = fp.load(repo)
        self.assertEqual(errors, [])
        _, _, scoped, errors = fp.replay_scoped(rows, set())
        self.assertEqual(errors, [])
        path = "framework/core/view/src/widget_bridge/gpu_error_scopes.cpp"
        for platform in ("macos-arm64", "linux-x64", "windows-x64"):
            self.assertIn(platform, scoped[path], platform)

    def test_the_linux_provider_links_what_the_skia_archive_leaves_undefined(self) -> None:
        text = (HERE.parent.parent / "cmake/VellumSkiaDawn.cmake").read_text(encoding="utf-8")
        self.assertRegex(text, r"PRIVATE vulkan fontconfig GL dl pthread m\)")
        self.assertIn("LINKER:--no-undefined", text)


def unplannable_rows(rows: list, scope: dict, closure_targets: dict, declared: list) -> list[str]:
    """Rows that name a target the platform they are compiled on cannot plan.

    A platform plans the targets its own closures build plus the declared
    targets scoped to it; a target another platform builds does not count.
    """
    missing = []
    active: dict = {}
    for r in rows:
        if r["change"] == "added":
            active[r["framework_path"]] = r
        elif r["change"] == "removed":
            active.pop(r["framework_path"], None)
    overrides = fp.platform_targets(rows)
    for platform, built in sorted(closure_targets.items()):
        known = set(built) | {t["name"] for t in declared if platform in fp.platforms_of(t)}
        for path, r in active.items():
            target = fp.target_on(overrides, path, r, platform)
            if fp.compiled_on(scope, path, platform) and target is not None and target not in known:
                missing.append(f"{platform}: {path} -> {target}")
    return missing


class CheckedInLedgerTargetsTest(unittest.TestCase):
    """Every compiled row names a target its own platform's closures or declared units build."""

    REPO = HERE.parents[1]
    SRC = "framework/core/a/src/new.cpp"

    def test_every_compiled_row_names_a_target_each_of_its_platforms_can_plan(self) -> None:
        rows, errors = fp.load(self.REPO)
        self.assertEqual(errors, [])
        scope, errors = fp.scopes(self.REPO, set())
        self.assertEqual(errors, [])
        declared, errors = fp.load_units(self.REPO)
        self.assertEqual(errors, [])
        built = {}
        for platform in sorted(platform_closures.index(self.REPO)):
            _, units = platform_closures.load_record(self.REPO, platform)
            built[platform] = {t["name"] for _, closure in units for t in closure.get("targets", [])}
        self.assertEqual(unplannable_rows(rows, scope, built, declared), [])

    def scoped_row(self, platforms: list, target: str = "only-on-linux") -> tuple[list, dict]:
        added = row(self.SRC, target=target, platforms=platforms)
        return [added], {self.SRC: frozenset(platforms)}

    def test_a_target_the_platform_builds_passes(self) -> None:
        rows, scope = self.scoped_row(["linux-x64"])
        self.assertEqual(unplannable_rows(rows, scope, {"linux-x64": {"only-on-linux"}}, []), [])

    def test_a_target_only_the_wrong_platform_builds_is_refused(self) -> None:
        rows, scope = self.scoped_row(["windows-x64"])
        closures = {"linux-x64": {"only-on-linux"}, "windows-x64": {"other"}}
        self.assertEqual(unplannable_rows(rows, scope, closures, []),
                         [f"windows-x64: {self.SRC} -> only-on-linux"])

    def test_a_declared_target_scoped_to_another_platform_does_not_count(self) -> None:
        rows, scope = self.scoped_row(["windows-x64"])
        declared = [{"name": "only-on-linux", "platforms": ["linux-x64"]}]
        closures = {"windows-x64": set()}
        self.assertEqual(unplannable_rows(rows, scope, closures, declared),
                         [f"windows-x64: {self.SRC} -> only-on-linux"])
        declared[0]["platforms"] = ["windows-x64"]
        self.assertEqual(unplannable_rows(rows, scope, closures, declared), [])


if __name__ == "__main__":
    unittest.main()
