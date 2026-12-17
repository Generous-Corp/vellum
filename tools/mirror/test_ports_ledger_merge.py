#!/usr/bin/env python3
"""The ports ledger merge helper: a conflict-shaped merge, an interleaved ledger and an edited base row."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("ports_ledger_merge", HERE / "ports_ledger_merge.py")
assert spec and spec.loader
plm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plm)


def row(name: str) -> dict:
    return {"framework_path": f"framework/{name}.txt", "change": "added", "target": None, "origin": "native",
            "pulp_path": None, "pulp_commits": [], "framework_blob": None, "reason": name}


def source_row(name: str, change: str = "added", platforms: list[str] | None = None) -> dict:
    value = {**row(name), "framework_path": f"framework/{name}.cpp", "change": change,
             "target": "target", "reason": f"{name}-{change}"}
    if platforms is not None:
        value["platforms"] = platforms
    return value


def ledger(rows: list[dict]) -> str:
    return json.dumps({"schema": "vellum.framework-ports.v2", "rows": rows}, indent=2) + "\n"


class PureRulesTest(unittest.TestCase):
    def test_main_rows_come_first_then_the_branchs_additions(self) -> None:
        base, main_only, mine = [row("a")], [row("m")], [row("x")]
        merged = plm.merge_rows(base, base + main_only, base + mine)
        self.assertEqual(merged, base + main_only + mine)
        self.assertEqual(plm.append_only_errors(base + main_only, merged), [])

    def test_a_row_both_sides_added_is_kept_once(self) -> None:
        base, same = [row("a")], row("s")
        self.assertEqual(plm.merge_rows(base, base + [same], base + [same]), base + [same])

    def test_an_edited_base_row_is_refused(self) -> None:
        base = [row("a"), row("b")]
        edited = [dict(base[0], reason="changed"), base[1]]
        with self.assertRaises(plm.LedgerMergeError):
            plm.merge_rows(base, base, edited)

    def test_a_removed_base_row_is_refused(self) -> None:
        base = [row("a"), row("b")]
        with self.assertRaises(plm.LedgerMergeError):
            plm.merge_rows(base, base, base[:1])

    def test_a_path_added_removed_and_added_again_keeps_every_occurrence(self) -> None:
        added = row("p")
        removed = dict(row("p"), change="removed", reason="gone")
        base = [added]
        merged = plm.merge_rows(base, base, base + [removed, added])
        self.assertEqual(merged, [added, removed, added])

    def test_a_missing_base_occurrence_is_refused_even_when_an_equal_row_survives(self) -> None:
        added = row("p")
        removed = dict(row("p"), change="removed", reason="gone")
        base = [added, removed, added]
        with self.assertRaises(plm.LedgerMergeError):
            plm.merge_rows(base, base, [added, removed, row("x")])

    def test_reordered_base_rows_are_refused_for_every_input(self) -> None:
        base = [row("a"), row("b")]
        reordered = [base[1], base[0], row("x")]
        for args in ((base, base, reordered), (base, base, base + [row("x")], reordered),
                     (base, reordered, base + [row("x")])):
            with self.assertRaises(plm.LedgerMergeError, msg=args):
                plm.merge_rows(*args)

    def test_a_working_file_that_kept_only_mains_rows_does_not_lose_the_branchs_additions(self) -> None:
        base, main_only, mine = [row("a")], [row("m")], [row("x")]
        merged = plm.merge_rows(base, base + main_only, base + mine, base + main_only)
        self.assertEqual(merged, base + main_only + mine)

    def test_an_interleaved_ledger_is_detected(self) -> None:
        base, main_only, mine = [row("a")], [row("m")], [row("x")]
        interleaved = base + mine + main_only  # main's row after the branch's: the shape a tail merge can leave
        self.assertEqual(len(plm.append_only_errors(base + main_only, interleaved)), 1)

    def test_migrated_rows_preserve_multi_row_windows_replay(self) -> None:
        adding = source_row("shared")
        scoped = {**adding, "change": "scoped", "platforms": ["macos-arm64", "windows-x64", "windows-arm64"],
                  "reason": "shared-scoped"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {}
            writes = plm.migrate_row_files(root, [adding, scoped], files)
            files.update({target.name: content for target, content in writes})
            row_files, errors = plm.fp.parse_row_files(files)
            self.assertEqual(errors, [])
            legacy = [adding, scoped]
            migrated = [row for _, row in row_files]
            self.assertEqual(plm.fp.replay(legacy, set()), plm.fp.replay(migrated, set()))
            self.assertEqual([row["reason"] for _, row in row_files], ["shared-added", "shared-scoped"])


class GitMergeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "rerere.enabled", "false")
        self.write([row("a"), row("b")])
        self.commit("base")
        self.git("branch", "feature")
        self.write([row("a"), row("b"), row("m")])
        self.commit("main adds m")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-q", "feature")
        self.write([row("a"), row("b"), row("x")])
        self.commit("feature adds x")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        done = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, check=False)
        if check and done.returncode:
            raise AssertionError(done.stderr)
        return done

    def write(self, rows: list[dict]) -> None:
        path = self.root / plm.LEDGER
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(ledger(rows), encoding="utf-8")

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def rows(self) -> list[dict]:
        return json.loads((self.root / plm.LEDGER).read_text())["rows"]

    def test_legacy_tail_append_is_the_conflict_the_row_files_remove(self) -> None:
        # Negative control: appending to the ledger tail on both sides conflicts in git; the helper's
        # row-file migration is what resolves it, and --check then validates the migrated row file.
        merge = self.git("merge", "-q", "origin/main", check=False)
        self.assertNotEqual(merge.returncode, 0, "legacy tail appends on both sides must conflict")
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 1)
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 0)
        self.assertEqual([r["reason"] for r in self.rows()], ["a", "b", "m"])
        self.assertEqual(len(plm.fp.read_row_files(self.root)[0]), 1)
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 0)
        (target,) = sorted((self.root / plm.fp.ROW_DIR).iterdir())
        target.write_text("{not json", encoding="utf-8")  # the migrated row file is what --check must cover
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 1)

    def test_a_conflicted_merge_is_rebuilt_with_main_first(self) -> None:
        main_bytes = self.git("show", "origin/main:provenance/framework/ports.json").stdout.encode()
        merge = self.git("merge", "-q", "origin/main", check=False)
        self.assertNotEqual(merge.returncode, 0, "the fixture must conflict at the tail")
        with self.assertRaises(plm.LedgerMergeError):
            plm.parse_rows((self.root / plm.LEDGER).read_text(), "conflicted")
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 0)
        names = [r["reason"] for r in self.rows()]
        self.assertEqual(names, ["a", "b", "m"])
        self.assertEqual((self.root / plm.LEDGER).read_bytes(), main_bytes)
        files, errors = plm.fp.read_row_files(self.root)
        self.assertEqual(errors, [])
        self.assertEqual([r["reason"] for _, r in plm.fp.parse_row_files(files)[0]], ["x"])
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 0)

    def test_check_fails_on_conflict_markers_and_on_an_interleaved_merge_result(self) -> None:
        self.git("merge", "-q", "origin/main", check=False)
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 1)  # unparseable
        self.write([row("a"), row("b"), row("x"), row("m")])  # parses, but main's row follows the branch's
        self.commit("merge main")
        self.assertEqual(self.git("merge-base", "HEAD", "origin/main").stdout.strip(),
                         self.git("rev-parse", "origin/main").stdout.strip())
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 1)
        self.write([row("a"), row("b"), row("m"), row("x")])
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 0)

    def test_a_parseable_resolution_that_kept_only_mains_rows_still_rebuilds_with_the_branchs_rows(self) -> None:
        self.git("merge", "-q", "origin/main", check=False)
        self.write([row("a"), row("b"), row("m")])  # parses, but the branch's x is gone
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 0)
        self.assertEqual([r["reason"] for r in self.rows()], ["a", "b", "m"])
        self.assertEqual(len(plm.fp.read_row_files(self.root)[0]), 1)

    def test_two_branches_migrated_to_row_files_merge_cleanly(self) -> None:
        self.git("merge", "-q", "origin/main", check=False)
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 0)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "migrate feature row")
        self.git("branch", "sibling", "origin/main")
        self.git("checkout", "-q", "sibling")
        self.write([row("a"), row("b"), row("m"), row("y")])
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "sibling adds y")
        self.assertEqual(plm.main(["--root", str(self.root), "--reference", "origin/main", "--merge", "--write"]), 0)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "migrate sibling row")
        self.git("checkout", "-q", "feature")
        merge = self.git("merge", "-q", "sibling", check=False)
        self.assertEqual(merge.returncode, 0, merge.stderr)
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 0)
        files, file_errors = plm.fp.read_row_files(self.root)
        self.assertEqual((len(files), file_errors), (2, []))
        parsed, parse_errors = plm.fp.parse_row_files(files)
        self.assertEqual(parse_errors, [])
        self.assertEqual([r["reason"] for _, r in parsed], ["x", "y"])
        rows = self.rows() + [r for _, r in parsed]
        self.assertEqual(plm.replay_errors(self.root, rows), [])

    def merged_with_one_row_file(self) -> Path:
        self.git("merge", "-q", "origin/main", check=False)
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 0)
        (target,) = sorted((self.root / plm.fp.ROW_DIR).iterdir())
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 0)
        return target

    def test_check_fails_on_a_malformed_row_file(self) -> None:
        target = self.merged_with_one_row_file()
        target.write_text("{not json", encoding="utf-8")
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 1)

    def test_check_fails_on_a_misnamed_row_file(self) -> None:
        target = self.merged_with_one_row_file()
        target.rename(target.with_name("stray.json"))
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 1)

    def test_check_fails_on_a_row_file_that_conflicts_in_replay(self) -> None:
        self.merged_with_one_row_file()
        clash = row("a")  # the ledger already adds framework/a.txt; a second add cannot replay
        name = plm.fp.row_file_name(clash["framework_path"], 1)
        (self.root / plm.fp.ROW_DIR / name).write_text(json.dumps(clash), encoding="utf-8")
        files, _ = plm.fp.read_row_files(self.root)
        parsed, parse_errors = plm.fp.parse_row_files(files)
        self.assertEqual(parse_errors, [])  # well formed: only the replay can reject it
        self.assertTrue(plm.replay_errors(self.root, self.rows() + [r for _, r in parsed]))
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 1)

    def test_a_symlinked_ledger_is_never_read_or_written_through(self) -> None:
        outside = Path(self.temporary.name + "-outside.json")
        outside.write_text("untouched", encoding="utf-8")
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        self.git("merge", "-q", "origin/main", check=False)
        path = self.root / plm.LEDGER
        path.unlink()
        path.symlink_to(outside)
        for argv in (["--merge", "--write"], ["--check"]):
            self.assertEqual(plm.main(["--root", str(self.root), *argv]), 1, argv)
        self.assertEqual(outside.read_text(encoding="utf-8"), "untouched")

    def test_a_symlinked_transfer_record_is_refused_and_never_read(self) -> None:
        outside = Path(self.temporary.name + "-transfer.json")
        outside.write_text(json.dumps({"records": [{"framework_path": "framework/x.txt"}]}), encoding="utf-8")
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        self.git("merge", "-q", "origin/main", check=False)
        self.write([row("a"), row("b"), row("m"), row("x")])
        link = self.root / plm.TRANSFER
        link.symlink_to(outside)
        with self.assertRaises(plm.LedgerMergeError):
            plm.transferred_paths(self.root)
        before = (self.root / plm.LEDGER).read_bytes()
        for argv in (["--check"], ["--merge", "--write"]):
            self.assertEqual(plm.main(["--root", str(self.root), *argv]), 1, argv)
        self.assertEqual((self.root / plm.LEDGER).read_bytes(), before)

    def test_an_unreadable_or_malformed_transfer_record_fails_instead_of_meaning_none(self) -> None:
        self.git("merge", "-q", "origin/main", check=False)
        self.write([row("a"), row("b"), row("m"), row("x")])
        record = self.root / plm.TRANSFER
        before = (self.root / plm.LEDGER).read_bytes()
        for content in (b"not json", b'{"records": [{"no_path": 1}]}', b'{"records": 7}', b"\xff\xfe"):
            record.write_bytes(content)
            for argv in (["--check"], ["--merge", "--write"]):
                self.assertEqual(plm.main(["--root", str(self.root), *argv]), 1, (content, argv))
            self.assertEqual((self.root / plm.LEDGER).read_bytes(), before)
        record.write_text(json.dumps({"records": []}), encoding="utf-8")
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 0)

    def test_an_invalid_working_ledger_outside_a_merge_conflict_is_left_alone(self) -> None:
        path = self.root / plm.LEDGER
        path.write_text("{ not valid json", encoding="utf-8")  # an edit, with no merge in progress
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 1)
        self.assertEqual(path.read_text(encoding="utf-8"), "{ not valid json")

    def test_a_branch_that_reordered_base_rows_is_refused_by_the_command(self) -> None:
        self.write([row("b"), row("a"), row("x")])
        self.commit("reorder base rows")
        self.git("merge", "-q", "origin/main", check=False)
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 1)

    def test_check_rejects_a_document_the_ledger_parser_rejects(self) -> None:
        document = json.loads(ledger([row("a"), row("b"), row("m")]))
        document["schema"] = "vellum.something-else"
        self.git("merge", "-q", "origin/main", check=False)
        (self.root / plm.LEDGER).write_text(json.dumps(document), encoding="utf-8")
        self.commit("merge main")
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 1)

    def test_divergent_appends_that_replay_rejects_write_nothing(self) -> None:
        # main and the branch each add the same absent path with different rows
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.write([row("a"), row("b"), dict(row("m"), reason="branch's version")])
        self.commit("feature adds m differently")
        self.git("merge", "-q", "origin/main", check=False)
        before = (self.root / plm.LEDGER).read_bytes()
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 1)
        self.assertEqual((self.root / plm.LEDGER).read_bytes(), before)

    def test_a_non_utf8_working_file_is_a_diagnostic_not_a_traceback(self) -> None:
        self.git("merge", "-q", "origin/main", check=False)
        (self.root / plm.LEDGER).write_bytes(b"\xff\xfe not utf-8")
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 1)
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 0)  # HEAD carries the branch rows
        self.assertEqual([r["reason"] for r in self.rows()], ["a", "b", "m"])
        self.assertEqual(len(plm.fp.read_row_files(self.root)[0]), 1)

    def test_an_edited_base_row_is_refused_by_the_command(self) -> None:
        self.write([dict(row("a"), reason="edited"), row("b"), row("x")])
        self.commit("edit a base row")
        self.git("merge", "-q", "origin/main", check=False)
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 1)


if __name__ == "__main__":
    unittest.main()
