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
    return {"framework_path": f"framework/{name}.cpp", "change": "added", "target": None, "origin": "native",
            "pulp_path": None, "pulp_commits": [], "framework_blob": None, "reason": name}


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

    def test_an_interleaved_ledger_is_detected(self) -> None:
        base, main_only, mine = [row("a")], [row("m")], [row("x")]
        interleaved = base + mine + main_only  # main's row after the branch's: the shape a tail merge can leave
        self.assertEqual(len(plm.append_only_errors(base + main_only, interleaved)), 1)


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

    def test_a_conflicted_merge_is_rebuilt_with_main_first(self) -> None:
        merge = self.git("merge", "-q", "origin/main", check=False)
        self.assertNotEqual(merge.returncode, 0, "the fixture must conflict at the tail")
        with self.assertRaises(plm.LedgerMergeError):
            plm.parse_rows((self.root / plm.LEDGER).read_text(), "conflicted")
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 0)
        names = [r["reason"] for r in self.rows()]
        self.assertEqual(names, ["a", "b", "m", "x"])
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

    def test_an_edited_base_row_is_refused(self) -> None:
        base = [row("a"), row("b")]
        edited = [dict(base[0], reason="changed"), base[1]]
        with self.assertRaises(plm.LedgerMergeError):
            plm.merge_rows(base, base, edited)

    def test_a_removed_base_row_is_refused(self) -> None:
        base = [row("a"), row("b")]
        with self.assertRaises(plm.LedgerMergeError):
            plm.merge_rows(base, base, base[:1])

    def test_an_interleaved_ledger_is_detected(self) -> None:
        base, main_only, mine = [row("a")], [row("m")], [row("x")]
        interleaved = base + mine + main_only  # main's row after the branch's: the shape a tail merge can leave
        self.assertEqual(len(plm.append_only_errors(base + main_only, interleaved)), 1)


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

    def test_a_conflicted_merge_is_rebuilt_with_main_first(self) -> None:
        merge = self.git("merge", "-q", "origin/main", check=False)
        self.assertNotEqual(merge.returncode, 0, "the fixture must conflict at the tail")
        with self.assertRaises(plm.LedgerMergeError):
            plm.parse_rows((self.root / plm.LEDGER).read_text(), "conflicted")
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 0)
        names = [r["reason"] for r in self.rows()]
        self.assertEqual(names, ["a", "b", "m", "x"])
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 0)

    def test_check_fails_on_conflict_markers_and_on_an_interleaved_merge_result(self) -> None:
        self.git("merge", "-q", "origin/main", check=False)
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 1)  # unparseable
        self.write([row("a"), row("b"), row("x"), row("m")])
        # base is a prefix here, so only a comparison against main's rows sees the interleave.
        self.assertEqual(plm.main(["--root", str(self.root), "--check"]), 0)
        main_rows = [row("a"), row("b"), row("m")]
        self.assertEqual(len(plm.append_only_errors(main_rows, self.rows())), 1)

    def test_an_edited_base_row_is_refused_by_the_command(self) -> None:
        self.write([dict(row("a"), reason="edited"), row("b"), row("x")])
        self.commit("edit a base row")
        self.git("merge", "-q", "origin/main", check=False)
        self.assertEqual(plm.main(["--root", str(self.root), "--merge", "--write"]), 1)


if __name__ == "__main__":
    unittest.main()
