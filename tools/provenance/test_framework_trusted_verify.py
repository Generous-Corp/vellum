#!/usr/bin/env python3
"""framework_trusted_verify.py and its pull_request_target workflow."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.append(str(Path(__file__).resolve().parent))
from git_test_environment import hermetic_git_env, run_git  # noqa: E402


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WORKFLOW = ROOT / ".github/workflows/framework-trusted-verify.yml"
spec = importlib.util.spec_from_file_location("framework_trusted_verify", HERE / "framework_trusted_verify.py")
assert spec and spec.loader
trusted = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trusted)
verifier = trusted.load_verifier()



def git_tracked(root: Path) -> set[str] | None:
    """Paths git tracks under root, relative to it, or None when git cannot say for this exact tree.

    Bound to root with -C, with every inherited GIT_* variable (GIT_DIR, GIT_INDEX_FILE,
    GIT_WORK_TREE, ...) removed so the index read is root's own, and refused when root is
    not inside the worktree git reports.
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                             capture_output=True, check=False, env=env)
        done = subprocess.run(["git", "-C", str(root), "ls-files", "-z"],
                              capture_output=True, check=False, env=env)
    except OSError:
        return None
    if top.returncode or done.returncode:
        return None
    toplevel = Path(os.fsdecode(top.stdout).strip())
    try:
        Path(root).resolve().relative_to(toplevel.resolve())
    except ValueError:
        return None
    return set(os.fsdecode(done.stdout).split("\0")) - {""}


def copy_ignore(source_root: Path = ROOT):
    """shutil.copytree ignore for fixture copies of this checkout: skip __pycache__ and
    UNTRACKED Finder metadata (.DS_Store, ._*); a tracked one is still copied."""
    tracked = git_tracked(source_root)  # None means git could not say: keep every Finder-named file

    def ignore(directory: str, names: list[str]) -> set[str]:
        relative = Path(directory).relative_to(source_root).as_posix()
        skip = set()
        for name in names:
            if name == "__pycache__":
                skip.add(name)
            elif (name == ".DS_Store" or name.startswith("._")) and os.path.isfile(os.path.join(directory, name)):
                path = name if relative == "." else f"{relative}/{name}"
                if tracked is not None and path not in tracked:
                    skip.add(name)
        return skip

    return ignore


def git(root: Path, *args: str) -> str:
    return run_git(root, *args).strip()


def commit_all(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD")


class FixtureCopyIgnoreTests(unittest.TestCase):
    """Fixture copies of the checkout skip untracked Finder metadata and keep tracked files."""

    def test_untracked_finder_metadata_is_not_copied_but_a_tracked_one_is(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            (source / "tools").mkdir(parents=True)
            git(source, "init", "-q")
            (source / "tools/a.py").write_text("a\n", encoding="utf-8")
            (source / "tools/._tracked").write_bytes(b"x")
            git(source, "add", "-f", "tools/a.py", "tools/._tracked")
            (source / "tools/.DS_Store").write_bytes(b"x")
            (source / "tools/._loose").write_bytes(b"x")
            copied = Path(temporary) / "copy"
            shutil.copytree(source / "tools", copied, ignore=copy_ignore(source))
            # copytree passes directories under tools/, so check against the tracked set of the source root.
            self.assertEqual(sorted(p.name for p in copied.iterdir()), ["._tracked", "a.py"])

    def test_the_filter_fails_closed_when_the_git_lookup_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"  # not a git checkout: ls-files exits nonzero
            source.mkdir()
            (source / ".DS_Store").write_bytes(b"x")
            (source / "a.py").write_text("a\n", encoding="utf-8")
            copied = Path(temporary) / "copy"
            shutil.copytree(source, copied, ignore=copy_ignore(source))
            self.assertEqual(sorted(p.name for p in copied.iterdir()), [".DS_Store", "a.py"])
            with mock.patch.object(subprocess, "run", side_effect=OSError("no git")):
                ignore = copy_ignore(source)
            self.assertEqual(ignore(str(source), [".DS_Store", "a.py"]), set())

    def test_inherited_git_context_cannot_hide_a_tracked_finder_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            source, other = Path(temporary) / "source", Path(temporary) / "other"
            source.mkdir()
            other.mkdir()
            (other / "x").write_text("x\n", encoding="utf-8")
            git(source, "init", "-q")
            git(other, "init", "-q")
            (source / ".DS_Store").write_bytes(b"x")
            git(source, "add", "-f", ".DS_Store")
            git(other, "add", "x")
            for name, value in (("GIT_INDEX_FILE", other / ".git/index"), ("GIT_DIR", other / ".git")):
                with mock.patch.dict(os.environ, {name: str(value)}):
                    ignore = copy_ignore(source)
                self.assertEqual(ignore(str(source), [".DS_Store"]), set(), name)

    def test_the_filter_descends_into_directories_named_like_finder_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            (source / "._x").mkdir(parents=True)
            (source / "._x/keep.py").write_text("k\n", encoding="utf-8")
            git(source, "init", "-q")
            copied = Path(temporary) / "copy"
            shutil.copytree(source, copied, ignore=copy_ignore(source))
            self.assertTrue((copied / "._x/keep.py").exists())

    def test_the_checkout_copy_works_with_a_planted_ds_store(self):
        planted = ROOT / "tools/provenance/.DS_Store"
        existed = planted.exists()
        planted.write_bytes(b"x") if not existed else None
        try:
            with tempfile.TemporaryDirectory() as temporary:
                shutil.copytree(ROOT / "tools/provenance", Path(temporary) / "p", ignore=copy_ignore())
                self.assertFalse((Path(temporary) / "p/.DS_Store").exists())
        finally:
            if not existed:
                planted.unlink()


class HermeticGitTests(unittest.TestCase):
    """Fixture repositories must not depend on the machine's Git configuration."""

    def test_a_hostile_global_and_system_config_does_not_reach_fixture_repositories(self):
        with tempfile.TemporaryDirectory() as temporary:
            hostile = Path(temporary) / "gitconfig"
            hostile.write_text("[core]\n\thooksPath = /nonexistent\n[broken\n")
            repo = Path(temporary) / "repo"
            repo.mkdir()
            with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(hostile), "GIT_CONFIG_SYSTEM": str(hostile),
                                              "GIT_DIR": str(Path(temporary) / "elsewhere")}):
                git(repo, "init", "-q")
                (repo / "f").write_text("x")
                self.assertEqual(len(commit_all(repo, "c")), 40)
                self.assertEqual(git(repo, "symbolic-ref", "--short", "HEAD"), "main")

    def test_a_failing_git_call_reports_its_stderr(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(RuntimeError) as caught:
                git(Path(temporary), "rev-parse", "--verify", "no-such-ref")
            self.assertIn("no-such-ref", str(caught.exception))
            self.assertIn("exit 128", str(caught.exception))


class GitBatchTransportTests(unittest.TestCase):
    def run_batch(self, child: str, data: bytes) -> bytes:
        command = [sys.executable, "-I", "-c", child]
        with mock.patch.object(trusted, "SAFE_GIT", command):
            return trusted.git(ROOT, "cat-file", "--batch", data=data)

    def test_batch_handles_pressure_with_private_regular_streams(self):
        child = """
import os
import signal
import stat
import sys

signal.alarm(5)
for fd in (0, 1, 2):
    mode = os.fstat(fd).st_mode
    if not stat.S_ISREG(mode) or mode & 0o077:
        sys.exit(f"batch descriptor {fd} is not a private regular file")
# Fill both output streams before reading any of the request.
sys.stdout.buffer.write(b"\\x00\\xff" * 524288)
sys.stdout.buffer.flush()
sys.stderr.buffer.write(b"diagnostic\\n" * 131072)
sys.stderr.buffer.flush()
sys.stdout.buffer.write(sys.stdin.buffer.read())
"""
        request = bytes(range(256)) * 4096
        self.assertEqual(self.run_batch(child, request), b"\x00\xff" * 524288 + request)

    def test_batch_child_failure_reports_stderr_and_discards_stdout(self):
        child = """
import sys

sys.stdout.buffer.write(b"partial")
sys.stderr.buffer.write(b"bad object\\xff\\n")
sys.exit(7)
"""
        with self.assertRaisesRegex(trusted.InputError, "^git cat-file --batch failed: bad object\ufffd$"):
            self.run_batch(child, b"request\n")

    def test_batch_has_a_child_deadline(self):
        # The child exits on its own even when the caller has no timeout.
        with mock.patch.object(trusted, "GIT_BATCH_TIMEOUT_SECONDS", 0.25, create=True):
            with self.assertRaises(trusted.InputError) as caught:
                self.run_batch("import time; time.sleep(5)", b"request\n")
        self.assertIsInstance(caught.exception.__cause__, subprocess.TimeoutExpired)
        self.assertEqual(str(caught.exception), "git cat-file --batch timed out after 0.25 seconds")


class BatchValidationTests(unittest.TestCase):
    def test_batch_records_are_exact_and_ordered(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary, "source")
            source.mkdir()
            git(source, "init", "-q")
            (source / "a").write_bytes(b"a\x00\xff\n")
            (source / "b").write_bytes(b"second")
            head = commit_all(source, "blobs")
            listing = trusted.git(source, "ls-tree", "-r", "-z", head)
            ids = [row.split(b"\t")[0].split()[2] for row in listing.split(b"\0") if row]
            records = [oid + b" blob " + str(len(data)).encode() + b"\n" + data + b"\n"
                       for oid, data in zip(ids, (b"a\x00\xff\n", b"second"))]
            real_git = trusted.git
            def materialize(batch):
                def intercepted(repo, *args, **kwargs):
                    if args == ("cat-file", "--batch"):
                        return batch
                    return real_git(repo, *args, **kwargs)
                with mock.patch.object(trusted, "git", side_effect=intercepted):
                    return trusted.materialize(source, head, Path(temporary))
            good = b"".join(records)
            dest = materialize(good)
            self.assertEqual((dest / "a").read_bytes(), b"a\x00\xff\n")
            self.assertEqual((dest / "b").read_bytes(), b"second")
            for bad in (good.replace(ids[0], b"0" * 40, 1),
                        good.replace(ids[0], ids[0][:12], 1),
                        good.replace(b" blob ", b" tree ", 1),
                        good.replace(b" blob 4", b" blob 04", 1),
                        good.replace(b" blob 4", b" blob +4", 1),
                        good.replace(b" blob 4", b" blob -4", 1),
                        good.replace(b" blob 4", b" blob 4000", 1),
                        good.replace(b" blob 4", b" blob 3", 1),
                        good.replace(b"second", b"SECOND", 1),
                        good.replace(b"a\x00\xff\n", b"b\x00\xff\n", 1),
                        good[:20], good[:-2], good[:-1], good + b"x",
                        good + records[0], records[1] + records[0],
                        records[0][:-1] + records[1]):
                with self.subTest(batch=bad[:100]), self.assertRaises(trusted.InputError):
                    materialize(bad)

    def test_real_large_batch_preserves_bytes_for_each_object_format(self):
        for object_format in ("sha1", "sha256"):
            with self.subTest(object_format=object_format), tempfile.TemporaryDirectory() as temporary:
                source = Path(temporary, "source")
                source.mkdir()
                git(source, "init", "-q", f"--object-format={object_format}")
                expected = {}
                for index in range(1800):
                    data = bytes(range(256)) * 4 + str(index).encode()
                    name = f"f{index:04d}"
                    (source / name).write_bytes(data)
                    expected[name] = data
                (source / "empty").write_bytes(b"")
                expected["empty"] = b""
                head = commit_all(source, "large binary tree")
                dest = trusted.materialize(source, head, Path(temporary))
                self.assertEqual({name: (dest / name).read_bytes() for name in expected}, expected)
                self.assertEqual(git(dest, "rev-parse", "HEAD"), head)
                self.assertEqual(git(dest, "diff", "--exit-code", "HEAD"), "")


class Repository:
    """A Vellum-shaped repository: a base with a mirror export, and a pull request on top."""

    MIRROR = {
        "mirror/core/a/include/pulp/a/a.hpp": b"#pragma once\nnamespace pulp::a {\nint f();\n}\n",
        "mirror/core/a/src/a.cpp": b"#include <pulp/a/a.hpp>\n#if PULP_HAS_A\n#endif\n"
                                   b"namespace pulp::a {\nint f() { return 1; }\n}\n",
    }

    def __init__(self, root: Path) -> None:
        self.root = root
        git(root, "init", "-q", "-b", "main")
        for relative, data in self.MIRROR.items():
            self.write(relative, data)
        git(root, "add", "mirror")
        mirror_tree = git(root, "write-tree", "--prefix=mirror/")
        receipt = {"pulp_repository": "Generous-Corp/pulp", "pulp_sha": "a" * 40, "mirror_tree": mirror_tree,
                   "files": [{"pulp_path": p.removeprefix("mirror/"), "blob": verifier.git_blob_sha(d)}
                             for p, d in self.MIRROR.items()]}
        self.write("provenance/mirror/receipts/r.json", json.dumps(receipt).encode())
        self.write("provenance/mirror/receipts/index.json",
                   json.dumps({"receipts": ["provenance/mirror/receipts/r.json"]}).encode())
        self.write("docs/readme.md", b"Vellum\n")
        self.write("tools/mirror/rename_literal_exclusions.json", b"[]\n")
        # Native Vellum, so the collision census has a native side to read.
        self.write("runtime/include/vellum/runtime/kernel.hpp",
                   b"#pragma once\nnamespace vellum::runtime {\nclass Kernel;\n}\n")
        self.base = commit_all(root, "base")
        git(root, "checkout", "-q", "-b", "change")

    def write(self, relative: str, data: bytes) -> None:
        (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
        (self.root / relative).write_bytes(data)

    def introduce_transfer(self) -> None:
        """The data change, made the way the landed rename tool makes it."""
        with tempfile.TemporaryDirectory() as scratch:
            derived = verifier.derive_framework_transfer(self.root, self.base, Path(scratch))
            shutil.copytree(derived["framework"], self.root / "framework")
        git(self.root, "rm", "-q", "-r", "mirror")
        git(self.root, "add", "framework")
        tree = git(self.root, "write-tree", "--prefix=framework/")
        record = dict(derived["record"], framework_tree=tree)
        self.write(verifier.FRAMEWORK_TRANSFER_RECORD, (json.dumps(record, indent=2, sort_keys=True) + "\n").encode())
        counts, _ = verifier.framework_name_debt(self.root)
        debt = {"schema": "vellum.framework-name-debt.v1", "rules": {r: f for r, f in counts.items() if f}}
        self.write(verifier.FRAMEWORK_NAME_DEBT, json.dumps(debt).encode())

    def judge(self) -> tuple[int, dict]:
        head = commit_all(self.root, "the pull request")
        with tempfile.TemporaryDirectory() as out:
            output = Path(out) / "verdict.json"
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = trusted.main(["--repo", str(self.root), "--head", head, "--base", self.base,
                                     "--dest-parent", out, "--output", str(output)])
            return code, json.loads(output.read_text()) if output.exists() else {}


class FrameworkTrustedVerifyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("VELLUM_GIT_BASE", None)
        self.repo = Repository(Path(self.temporary.name))

    def test_a_clean_data_change_passes(self):
        self.repo.introduce_transfer()
        code, verdict = self.repo.judge()
        self.assertEqual((code, verdict["mode"], verdict["errors"]), (0, "introduction", []))

    def test_a_data_change_that_also_edits_a_rule_file_is_refused(self):
        for rule in ("tools/mirror/rename_mirror_namespace.py", ".github/workflows/framework-trusted-verify.yml",
                     ".github/workflows/provenance.yml", "tools/provenance/framework_trusted_verify.py"):
            with self.subTest(rule=rule):
                repo = Repository(Path(tempfile.mkdtemp(dir=self.temporary.name)))
                repo.introduce_transfer()
                repo.write(rule, b"# looser\n")
                code, verdict = repo.judge()
                self.assertEqual(code, 1)
                self.assertTrue(any("edits the rules that judge it" in e for e in verdict["errors"]), verdict)

    def test_editing_the_rule_list_itself_does_not_help(self):
        # The PR's own verify_extraction.py (with an empty rule list) is data
        # here: the trusted copy judges, and the edit is a rule-file change.
        self.repo.introduce_transfer()
        self.repo.write("tools/provenance/verify_extraction.py", b"FRAMEWORK_RULE_PATHS = ()\n")
        code, verdict = self.repo.judge()
        self.assertEqual(code, 1)
        self.assertIn("tools/provenance/verify_extraction.py", verdict["rule_files"])

    def test_a_data_change_whose_tree_is_not_the_tool_output_is_refused(self):
        self.repo.introduce_transfer()
        target = self.repo.root / "framework/core/a/src/a.cpp"
        target.write_bytes(target.read_bytes() + b"// smuggled\n")
        code, verdict = self.repo.judge()
        self.assertEqual(code, 1)
        self.assertTrue(any("is not the landed rename tool's output" in e for e in verdict["errors"]), verdict)

    def fresh(self) -> Repository:
        return Repository(Path(tempfile.mkdtemp(dir=self.temporary.name)))

    def test_moving_a_rule_file_in_or_out_is_refused(self):
        for case, move in {"out": ("tools/mirror/rename_literal_exclusions.json", "docs/exclusions.json"),
                           "in": ("docs/readme.md", "tools/mirror/readme.md")}.items():
            with self.subTest(case=case):
                repo = self.fresh()
                repo.introduce_transfer()
                git(repo.root, "mv", *move)
                code, verdict = repo.judge()
                self.assertEqual(code, 1)
                self.assertTrue(any("edits the rules that judge it" in e for e in verdict["errors"]), verdict)

    def test_adding_beside_the_rules_is_refused(self):
        for added in ("tools/provenance/argparse.py", ".github/workflows/new.yml"):
            with self.subTest(added=added):
                repo = self.fresh()
                repo.introduce_transfer()
                repo.write(added, b"x = 1\n")
                code, verdict = repo.judge()
                self.assertEqual(code, 1)
                self.assertTrue(any("edits the rules that judge it" in e for e in verdict["errors"]), verdict)

    def test_transfer_data_without_framework_is_refused(self):
        for path in (verifier.FRAMEWORK_TRANSFER_RECORD, verifier.FRAMEWORK_NAME_DEBT,
                     verifier.FRAMEWORK_EXTERNAL_UPDATES, verifier.FRAMEWORK_UNITS):
            with self.subTest(path=path):
                repo = self.fresh()
                repo.write(path, b"{}\n")
                code, verdict = repo.judge()
                self.assertEqual(code, 1)
                self.assertTrue(any("exist without framework/" in e for e in verdict["errors"]), verdict)

    PORTED = "framework/core/a/src/ported.cpp"
    PORTED_BYTES = b"int ported_value() { return 2; }\n"

    def ports_ledger(self, rows: list[dict]) -> bytes:
        return json.dumps({"schema": "vellum.framework-ports.v1", "rows": rows}).encode()

    def ported_row(self) -> dict:
        return {"framework_path": self.PORTED, "change": "added", "target": "a-target", "origin": "pulp",
                "pulp_path": "core/a/src/ported.cpp", "pulp_commits": ["9" * 40],
                "framework_blob": verifier.git_blob_sha(self.PORTED_BYTES), "reason": "port"}

    def test_a_port_is_refused_without_its_ledger_row_and_passes_with_it(self):
        self.repo.introduce_transfer()
        self.repo.base = commit_all(self.repo.root, "land the transfer")
        self.repo.write(self.PORTED, self.PORTED_BYTES)
        code, verdict = self.repo.judge()
        self.assertEqual((code, verdict["mode"]), (1, "framework-change"))
        self.assertTrue(any("does not list" in e and self.PORTED in e for e in verdict["errors"]), verdict)
        # The row makes the file part of the set. This judge has no Pulp
        # checkout, so the commits are proved by the required provenance lane.
        self.repo.write(verifier.FRAMEWORK_PORTS, self.ports_ledger([self.ported_row()]))
        # The file must join as the blob its row records; this judge needs no Pulp checkout for that.
        self.repo.write(self.PORTED, self.PORTED_BYTES + b"// not what the row records\n")
        code, verdict = self.repo.judge()
        self.assertEqual(code, 1)
        self.assertTrue(any("not the recorded" in e for e in verdict["errors"]), verdict)
        self.repo.write(self.PORTED, self.PORTED_BYTES)
        code, verdict = self.repo.judge()
        self.assertEqual((code, verdict["mode"], verdict["errors"]), (0, "framework-change", []))
        # Once landed, the row cannot be rewritten or dropped.
        self.repo.base = git(self.repo.root, "rev-parse", "HEAD")
        self.repo.write(verifier.FRAMEWORK_PORTS, self.ports_ledger([dict(self.ported_row(), reason="rewritten")]))
        code, verdict = self.repo.judge()
        self.assertEqual(code, 1)
        self.assertTrue(any("the ledger is append-only" in e for e in verdict["errors"]), verdict)
        (self.repo.root / verifier.FRAMEWORK_PORTS).unlink()
        (self.repo.root / self.PORTED).unlink()
        code, verdict = self.repo.judge()
        self.assertEqual(code, 1)
        self.assertTrue(any("present at the merge base and removed" in e for e in verdict["errors"]), verdict)

    def test_a_ports_ledger_without_framework_is_refused(self):
        self.repo.write(verifier.FRAMEWORK_PORTS, self.ports_ledger([]))
        code, verdict = self.repo.judge()
        self.assertEqual(code, 1)
        self.assertTrue(any("exist without framework/" in e for e in verdict["errors"]), verdict)

    def test_a_ports_ledger_cannot_ride_in_with_the_transfer(self):
        # The introduction must be the rename tool's output exactly, whatever a ledger says.
        self.repo.introduce_transfer()
        self.repo.write(self.PORTED, self.PORTED_BYTES)
        self.repo.write(verifier.FRAMEWORK_PORTS, self.ports_ledger([self.ported_row()]))
        code, verdict = self.repo.judge()
        self.assertEqual((code, verdict["mode"]), (1, "introduction"))
        self.assertTrue(any("is not the landed rename tool's output" in e for e in verdict["errors"]), verdict)

    def test_framework_without_its_record_is_refused(self):
        self.repo.introduce_transfer()
        (self.repo.root / verifier.FRAMEWORK_TRANSFER_RECORD).unlink()
        code, verdict = self.repo.judge()
        self.assertEqual(code, 1)
        self.assertTrue(any("framework/ exists without" in e for e in verdict["errors"]), verdict)

    def test_mirror_beside_framework_is_refused(self):
        self.repo.introduce_transfer()
        git(self.repo.root, "checkout", self.repo.base, "--", "mirror")
        code, verdict = self.repo.judge()
        self.assertEqual(code, 1)
        self.assertTrue(any("mirror/ and framework/ both exist" in e for e in verdict["errors"]), verdict)

    def test_removing_a_landed_framework_is_refused(self):
        self.repo.introduce_transfer()
        landed = commit_all(self.repo.root, "land the transfer")
        self.repo.base = landed
        git(self.repo.root, "rm", "-q", "-r", "framework", *verifier.FRAMEWORK_DATA_FILES[:2])
        code, verdict = self.repo.judge()
        self.assertEqual(code, 1)
        self.assertTrue(any("cannot be removed" in e for e in verdict["errors"]), verdict)

    def test_the_two_step_attack_is_refused_at_each_step(self):
        # Step 1: a record (naming a receipt that does not exist yet) and an
        # inflated baseline, without framework/.
        record = {"schema": verifier.FRAMEWORK_TRANSFER_SCHEMA,
                  "export_receipt": "provenance/mirror/receipts/future.json", "records": []}
        self.repo.write(verifier.FRAMEWORK_TRANSFER_RECORD, json.dumps(record).encode())
        self.repo.write(verifier.FRAMEWORK_NAME_DEBT,
                        json.dumps({"schema": "x", "rules": {"pulp-package-or-target": {"framework/a.cpp": 999}}}).encode())
        code, verdict = self.repo.judge()
        self.assertEqual(code, 1)
        self.assertTrue(any("exist without framework/" in e for e in verdict["errors"]), verdict)
        # Forced through anyway: step 2 adds framework/ with an edit. framework/
        # is new against that base, so it is an introduction and judged in full.
        self.repo.base = git(self.repo.root, "rev-parse", "HEAD")
        (self.repo.root / verifier.FRAMEWORK_TRANSFER_RECORD).unlink()
        (self.repo.root / verifier.FRAMEWORK_NAME_DEBT).unlink()
        self.repo.introduce_transfer()
        target = self.repo.root / "framework/core/a/src/a.cpp"
        target.write_bytes(target.read_bytes() + b"// arbitrary\n")
        code, verdict = self.repo.judge()
        self.assertEqual((code, verdict["mode"]), (1, "introduction"))
        self.assertTrue(any("is not the landed rename tool's output" in e for e in verdict["errors"]), verdict)

    def test_an_origin_ledger_change_alone_is_judged_on_its_history(self):
        record = {"mirror_path": "mirror/core/a/src/a.cpp", "git_blob_sha": "b" * 40, "pulp_commit": "c" * 40,
                  "pulp_path": "core/a/src/a.cpp", "export_receipt": "provenance/mirror/receipts/r.json"}
        self.assertEqual(set(record), verifier.MIRROR_RECORD_KEYS)

        def ledger(records):
            return json.dumps({"schema": verifier.MIRROR_ORIGIN_SCHEMA, "pulp_repository": "Generous-Corp/pulp",
                               "records": records}).encode()

        self.repo.write(verifier.MIRROR_ORIGIN_RECORDS, ledger([record]))
        self.repo.base = commit_all(self.repo.root, "the base holds one origin record")
        # Dropping the base's record is refused, though nothing else changed.
        self.repo.write(verifier.MIRROR_ORIGIN_RECORDS, ledger([]))
        code, verdict = self.repo.judge()
        self.assertEqual(code, 1, verdict)
        self.assertNotEqual(verdict.get("mode"), "no-op")
        self.assertTrue(any("append-only" in e for e in verdict["errors"]), verdict)
        # Keeping the base's record does not excuse an invalid head: a changed schema, or a bad appended row.
        for name, data in (("schema", json.dumps({"schema": "other", "pulp_repository": "Generous-Corp/pulp",
                                                    "records": [record]}).encode()),
                           ("appended row", ledger([record, dict(record, git_blob_sha="not-a-sha")]))):
            with self.subTest(name):
                self.repo.write(verifier.MIRROR_ORIGIN_RECORDS, data)
                code, verdict = self.repo.judge()
                self.assertEqual(code, 1, verdict)
                self.assertTrue(any("invalid at the head" in e for e in verdict["errors"]), verdict)
        # Control: appending a record keeps the history.
        self.repo.write(verifier.MIRROR_ORIGIN_RECORDS, ledger([record, dict(record, git_blob_sha="d" * 40)]))
        code, verdict = self.repo.judge()
        self.assertEqual((code, verdict["errors"]), (0, []), verdict)

    def test_an_unrelated_change_is_a_no_op(self):
        self.repo.write("docs/readme.md", b"Vellum, edited\n")
        code, verdict = self.repo.judge()
        self.assertEqual((code, verdict["mode"]), (0, "no-op"))
        with mock.patch.object(trusted, "load_verifier", wraps=trusted.load_verifier) as loaded:
            self.repo.write("docs/other.md", b"x\n")
            code, verdict = self.repo.judge()
        self.assertEqual(verdict["mode"], "no-op")

    def test_the_no_op_path_is_fast_and_reads_nothing_more(self):
        self.repo.write("docs/readme.md", b"Vellum, edited\n")
        verifier_module = trusted.load_verifier()
        def refuse(*args, **kwargs):
            raise AssertionError("an unrelated change must not run the rename or the regime")
        verifier_module.derive_framework_transfer = refuse
        verifier_module.verify_framework = refuse
        verifier_module.load_rename_tool = refuse
        started = time.monotonic()
        with mock.patch.object(trusted, "load_verifier", lambda: verifier_module):
            code, verdict = self.repo.judge()
        self.assertEqual((code, verdict["mode"], verdict["errors"]), (0, "no-op", []))
        self.assertLess(time.monotonic() - started, 10)

    def test_the_pull_request_tree_is_written_from_blobs_only(self):
        # A filter, attribute or hook the pull request declares never runs:
        # the tree is read from git objects, not checked out.
        marker = Path(self.temporary.name) / "smudge-ran"
        self.repo.write(".gitattributes", b"* filter=evil\n*.md export-ignore\n")
        self.repo.write("docs/readme.md", b"Vellum, edited\n")
        head = commit_all(self.repo.root, "attributes")
        git(self.repo.root, "config", "filter.evil.smudge", f"touch {marker} && cat")
        with tempfile.TemporaryDirectory() as out:
            dest = trusted.materialize(self.repo.root, head, Path(out))
            self.assertEqual((dest / "docs/readme.md").read_bytes(), b"Vellum, edited\n")
            self.assertEqual(oct(dest.stat().st_mode & 0o777), "0o700")
            self.assertEqual(git(dest, "rev-parse", "HEAD"), head)
            self.assertIn("docs/readme.md", git(dest, "ls-files").splitlines())
        self.assertFalse(marker.exists())

    def crafted_commit(self, entries: list[tuple[str, str, str]]) -> str:
        """A commit whose root tree lists exactly `entries` (mode, name, object), duplicates included."""
        raw = b"".join(f"{mode} {name}".encode() + b"\0" + bytes.fromhex(sha) for mode, name, sha in entries)
        tree = run_git(self.repo.root, "hash-object", "-t", "tree", "-w", "--literally", "--stdin",
                       input=raw, text=False).decode().strip()
        return git(self.repo.root, "commit-tree", tree, "-m", "crafted")

    def blob(self, data: bytes) -> str:
        return run_git(self.repo.root, "hash-object", "-w", "--stdin", input=data, text=False).decode().strip()

    def assert_refused_and_untouched(self, head: str, outside: Path, before: bytes) -> None:
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaises(trusted.InputError):
                trusted.materialize(self.repo.root, head, Path(out))
        self.assertEqual(outside.read_bytes(), before)

    def test_a_duplicate_entry_cannot_write_through_a_symlink(self):
        outside = Path(self.temporary.name) / "outside.txt"
        outside.write_bytes(b"untouched\n")
        head = self.crafted_commit([("120000", "a", self.blob(str(outside).encode())),
                                    ("100644", "a", self.blob(b"overwritten\n"))])
        self.assert_refused_and_untouched(head, outside, b"untouched\n")

    def test_a_symlinked_parent_directory_is_refused(self):
        outside_dir = Path(self.temporary.name) / "outside-dir"
        outside_dir.mkdir()
        (outside_dir / "x").write_bytes(b"untouched\n")
        sub = run_git(self.repo.root, "mktree", input=f"100644 blob {self.blob(b'evil')}\tx\n").strip()
        head = self.crafted_commit([("120000", "d", self.blob(str(outside_dir).encode())), ("40000", "d", sub)])
        self.assert_refused_and_untouched(head, outside_dir / "x", b"untouched\n")

    def test_a_symlink_into_the_trusted_checkout_is_refused(self):
        judge = Path(trusted.__file__)
        before = judge.read_bytes()
        head = self.crafted_commit([("120000", "link", self.blob(str(judge).encode())),
                                    ("100644", "link", self.blob(b"print('owned')\n"))])
        self.assert_refused_and_untouched(head, judge, before)
        lone = self.crafted_commit([("120000", "link", self.blob(str(judge).encode()))])
        self.assert_refused_and_untouched(lone, judge, before)

    def test_an_incomplete_tree_listing_is_refused(self):
        # A listing that omits a tracked regular file would leave the index
        # complete while the files on disk are a subset.
        head = self.repo.base
        real_git = trusted.git

        def drop_one(repo, *args, **kwargs):
            out = real_git(repo, *args, **kwargs)
            if args[:1] == ("ls-tree",):
                return b"\0".join(out.split(b"\0")[1:])
            return out

        with tempfile.TemporaryDirectory() as out:
            with mock.patch.object(trusted, "git", side_effect=drop_one):
                with self.assertRaisesRegex(trusted.InputError, "does not match the committed tree"):
                    trusted.materialize(self.repo.root, head, Path(out))
            self.assertIsNotNone(trusted.materialize(self.repo.root, head, Path(out)))  # control

    def test_a_tree_listing_without_strict_nul_framing_is_refused(self):
        real_git = trusted.git

        def unterminated(repo, *args, **kwargs):
            out = real_git(repo, *args, **kwargs)
            return out[:-1] if args[:1] == ("ls-tree",) else out

        with tempfile.TemporaryDirectory() as out:
            with mock.patch.object(trusted, "git", side_effect=unterminated):
                with self.assertRaisesRegex(trusted.InputError, "not NUL-terminated"):
                    trusted.materialize(self.repo.root, self.repo.base, Path(out))

    def test_a_repeated_index_record_is_refused(self):
        # Identical duplicate records would collapse in a set and still match the listing.
        real_git = trusted.git

        def repeated(repo, *args, **kwargs):
            out = real_git(repo, *args, **kwargs)
            if args[:1] == ("ls-files",):
                return out + out.split(b"\0")[0] + b"\0"
            return out

        with tempfile.TemporaryDirectory() as out:
            with mock.patch.object(trusted, "git", side_effect=repeated):
                with self.assertRaisesRegex(trusted.InputError, "the index lists .* twice"):
                    trusted.materialize(self.repo.root, self.repo.base, Path(out))

    def test_a_gitlink_is_refused(self):
        head = self.crafted_commit([("100644", "a.txt", self.blob(b"a\n")), ("160000", "sub", "1" * 40)])
        with tempfile.TemporaryDirectory() as out:
            with self.assertRaisesRegex(trusted.InputError, "only regular files are judged"):
                trusted.materialize(self.repo.root, head, Path(out))

    def test_the_change_is_never_materialized_inside_the_trusted_checkout(self):
        with self.assertRaisesRegex(trusted.InputError, "inside, or around, the trusted checkout"):
            trusted.materialize(self.repo.root, self.repo.base, self.repo.root)

    def test_malformed_commit_ids_are_refused_before_anything_runs(self):
        with contextlib.redirect_stderr(io.StringIO()):
            code = trusted.main(["--repo", str(self.repo.root), "--head", "main; rm -rf /", "--base", self.repo.base,
                                 "--dest-parent", self.temporary.name])
        self.assertEqual(code, 2)


WORKFLOWS = ROOT / ".github/workflows"
# Each still runs a verifier without -I and is listed so the exception is
# visible and cannot grow: sdk-release.yml is a release-path file, and
# gpu-macos.yml's fetch step must stay identical to it but for --root
# (scripts/test_ci_runner_policy.py). Both go isolated together, in a
# release-path change.
UNISOLATED_EXCEPTIONS = {("sdk-release.yml", "python3 tools/mirror/fetch_view_audio_archive.py"),
                         ("gpu-macos.yml", "python3 tools/mirror/fetch_view_audio_archive.py")}
UNISOLATED = re.compile(r"\bpython3?\s+(?!-I\b)(?:-[A-Za-z]+\s+)*(tools/[\w./-]+\.py)")


def run_blocks(text: str) -> list[str]:
    return [body for _, body in re.findall(r"^( +)(?:- )?run: \|\n((?:\1  .*\n|\n)+)", text, re.MULTILINE)] + \
        re.findall(r"^ +(?:- )?run: ([^|\n][^\n]*)$", text, re.MULTILINE)


def unisolated_invocations(directory: Path) -> set[tuple[str, str]]:
    found = set()
    for path in sorted(directory.glob("*.yml")):
        for body in run_blocks(path.read_text(encoding="utf-8")):
            for match in UNISOLATED.finditer(body):
                found.add((path.name, match.group(0).split("\n")[0].strip()))
    return found


class WorkflowIsTrustedOnlyTests(unittest.TestCase):
    """The pull_request_target workflow runs nothing from the pull request and always reports."""

    FORBIDDEN_CONTEXT = re.compile(
        r"github\.event\.pull_request\.(title|body|head\.ref|head\.label|labels|user|head\.repo)"
        r"|github\.head_ref|github\.event\.merge_group\.head_ref|github\.sha\b"
        # The payload's base sha is a stale snapshot once the head merges main.
        r"|github\.event\.pull_request\.base\b")

    def setUp(self) -> None:
        # Read as text, so the check needs nothing beyond the standard library.
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.runs = run_blocks(self.text)

    def test_it_runs_on_the_base_definition_with_exactly_actions_read_contents_read_and_statuses_write(self):
        trigger = self.text.split("\non:\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(re.findall(r"^  (\w+):", trigger, re.MULTILINE), ["pull_request_target", "merge_group"])
        self.assertEqual(re.findall(r"^ *permissions:\n((?: +\w[\w-]*: \w+\n)+)", self.text, re.MULTILINE),
                         ["  actions: read\n  contents: read\n  statuses: write\n",
                          "      actions: read\n      contents: read\n      statuses: write\n"])
        self.assertNotIn("secrets.", self.text)
        self.assertEqual(re.findall(r"\$\{\{ *github\.token *\}\}", self.text), ["${{ github.token }}"])
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", self.text)

    def test_the_check_reports_on_every_pull_request_and_queue_entry(self):
        # A required status that is never posted blocks a pull request
        # forever, so nothing may narrow when the job runs or skip it.
        trigger = self.text.split("\non:\n", 1)[1].split("\n\n", 1)[0]
        blocks = dict(re.findall(r"^  (\w+):\n((?:    .*\n?)*)", trigger, re.MULTILINE))
        self.assertEqual(set(blocks), {"pull_request_target", "merge_group"})
        self.assertEqual(re.findall(r"^    ([\w-]+):", blocks["pull_request_target"], re.MULTILINE), ["types"])
        self.assertEqual(blocks["merge_group"].strip(), "branches: [main]")
        for block in blocks.values():
            for narrowing in ("paths", "paths-ignore", "branches-ignore", "tags"):
                self.assertNotIn(f"{narrowing}:", block)
        jobs = self.text.split("\njobs:\n", 1)[1]
        self.assertIsNone(re.search(r"^\s*(?:-\s+)?if:", jobs, re.MULTILINE))
        self.assertNotIn("continue-on-error", jobs)
        self.assertEqual(len(re.findall(r"^      - name:", jobs, re.MULTILINE)), 1)  # one step: nothing runs before the trap

    def test_the_job_is_not_named_after_the_status(self):
        self.assertEqual(re.findall(r"^jobs:\n  ([\w-]+):\n    name: ([\w-]+)$", self.text, re.MULTILINE),
                         [("framework-trusted-judge", "framework-trusted-judge")])
        self.assertNotRegex(self.text, r"name: framework-trusted-verify\b")

    def test_the_verdict_is_a_status_on_the_change_s_head(self):
        self.assertIn("HEAD_SHA: ${{ github.event.pull_request.head.sha || github.event.merge_group.head_sha }}",
                      self.text)
        run = self.runs[0]
        self.assertIn('"${GITHUB_API_URL}/repos/${GITHUB_REPOSITORY}/statuses/${HEAD_SHA}"', run)
        self.assertIn('"context":"framework-trusted-verify"', run)
        self.assertIn('"target_url":"%s"', run)
        self.assertIn('run_url="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"', run)
        self.assertEqual(run.count("/statuses/"), 1)

    def test_the_status_is_never_left_pending_or_missing(self):
        run = self.runs[0]
        self.assertIn("trap on_exit EXIT", run)
        # A signal is a cancellation: the newer run owns the status, so it posts nothing more.
        self.assertIn("trap 'cancelled=1; exit 130' INT TERM", run)
        self.assertRegex(run, r'on_exit\(\) \{\n\s+if \[ "\$guard_cleared" = 1 \] && \[ "\$finished" != 1 \] && \[ "\$cancelled" != 1 \]; then\n'
                              r'\s+post_owned failure ')
        # Genuine timeouts are this step's own deadlines, exit statuses posted as failure.
        self.assertEqual(len(re.findall(r"\btimeout \d+m ", run)), 4)
        self.assertRegex(run, r"124\) post_owned failure ")
        lines = run.splitlines()
        index = {name: next(i for i, line in enumerate(lines) if needle in line)
                 for name, needle in (("trap", "trap on_exit EXIT"), ("pending", "post_owned pending"),
                                      ("clone", " clone "))}
        self.assertLess(index["trap"], index["clone"])
        self.assertLess(index["clone"], index["pending"])
        # Nothing posts before the newest-run guard has cleared this run.
        guard = next(i for i, line in enumerate(lines) if 'newest-run "${pages[@]}"' in line)
        self.assertLess(guard, index["pending"])
        self.assertRegex(run, r'if \[ "\$guard_cleared" = 1 \]')
        self.assertRegex(run, r"0\) post_owned success ")
        self.assertEqual(len(re.findall(r"post_owned success", run)), 1)
        # Every verdict post outside the trap.
        posts = [i for i, line in enumerate(lines) if re.search(r"\bpost_owned (success|failure) ", line)
                 and "did not finish" not in line]
        # control: three refusals before the judge, four verdicts after. The guard's failure
        # path, where ownership is unconfirmed, only withdraws a standing success.
        self.assertEqual(len(posts), 7)
        guard_failure = run[run.index('case "$owner" in'):run.index("post_owned pending")]
        self.assertNotIn("post_status", guard_failure)
        self.assertNotIn("post_owned", guard_failure)
        self.assertIn("withdraw_unowned_success || true", guard_failure)
        # Every write re-checks ownership at publication: post_status is reached only through post_owned,
        # or, as a failure, through the withdrawal of a success an unconfirmed run cannot vouch for.
        withdraw = run[run.index("withdraw_unowned_success() {"):run.index("post_owned() {")]
        owned = run[run.index("post_owned() {"):run.index('case "$owner" in')]
        elsewhere = run.replace(withdraw, "").replace(owned, "").replace("post_status() {", "")
        self.assertEqual(len(re.findall(r"\bpost_status\b", elsewhere)), 1, "the token comment only")
        self.assertEqual(re.findall(r"\bpost_status\b.*", withdraw), [
            'post_status failure "Ownership not confirmed; earlier results withdrawn, rerun the newest run" || return 5'])
        self.assertRegex(run, r'post_owned\(\) \{\n\s+local owner=0 after=0\n\s+check_owner \|\| owner=\$\?\n\s+if \[ "\$owner" = 0 \]; then\n(?:\s+#.*\n)*\s+post_status "\$@" \|\| return 5\n')
        finishes = [i for i, line in enumerate(lines) if line.strip() == "finished=1"]
        self.assertGreater(max(finishes), max(posts))
        # Every verdict the step posts itself is marked finished before the
        # step exits, so the trap cannot post a second one over it.
        for post in posts:
            after = [line.strip() for line in lines[post + 1:] if line.strip() and line.strip() not in ("fi", "esac")
                     and not re.match(r"\S+\) post_owned ", line.strip())]
            self.assertEqual(after[0], "finished=1", lines[post])

    def test_no_run_can_cancel_or_replace_another(self):
        # A concurrency group keeps one pending run and cancels the rest, and a cancelled run
        # would still rank as the newest owner; each run therefore has its own group.
        concurrency = self.text.split("\nconcurrency:\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("cancel-in-progress: false", concurrency)
        self.assertIn("group: framework-trusted-verify-${{ github.run_id }}", concurrency)
        self.assertNotIn("true", concurrency)

    def test_the_status_token_never_reaches_git_or_the_judge(self):
        run = self.runs[0]
        lines = [line.strip() for line in run.splitlines()]
        moved = lines.index('status_token="$GITHUB_TOKEN"')
        self.assertEqual(lines[moved + 1], "unset GITHUB_TOKEN GH_TOKEN")
        # Nothing runs before the token leaves the environment.
        self.assertEqual([line for line in lines[:moved] if line and not line.startswith("#")], ["set -euo pipefail"])
        uses = [i for i, line in enumerate(lines) if "GITHUB_TOKEN" in line or "status_token" in line]
        self.assertEqual([lines[i] for i in uses if i not in (moved, moved + 1)],
                         ["printf 'Authorization: Bearer %s\\n' \"$status_token\" |",
                          "printf 'Authorization: Bearer %s\\n' \"$status_token\" |",
                          "printf 'Authorization: Bearer %s\\n' \"$status_token\" |",
                          "timeout 8m env -u GITHUB_TOKEN -u GH_TOKEN -u ACTIONS_RUNTIME_TOKEN -u ACTIONS_ID_TOKEN_REQUEST_TOKEN \\"])
        self.assertIsNone(re.search(r"(?<![\w-])(export|declare -x)\s", run))
        # The token reaches curl on stdin, never in its argv.
        self.assertIn("--header @- \\", run)
        self.assertNotIn("Bearer ${status_token}\"", run)

    def test_no_expression_reaches_a_shell(self):
        self.assertEqual(len(self.runs), 1)  # control: the run block was read
        for body in self.runs:
            self.assertNotIn("${{", body)

    TRUSTED_SHA = "TRUSTED_SHA: ${{ github.event_name == 'pull_request_target' && github.sha || '' }}"
    MAIN_TIP = ('TRUSTED_SHA="$("${safe_git[@]}" -C trusted rev-parse -q --verify'
                ' \'refs/remotes/origin/main^{commit}\')" || TRUSTED_SHA=""')
    MERGE_BASE = ('merge_bases="$("${safe_git[@]}" -C trusted merge-base --all refs/framework-verify/head'
                  ' "$TRUSTED_SHA")" || merge_bases=""')

    def test_no_pull_request_controlled_text_is_used_anywhere(self):
        # github.sha is the base tip on pull_request_target, and is read only
        # in TRUSTED_SHA, which merge_group leaves empty.
        text = self.text.replace(self.TRUSTED_SHA, "")
        self.assertIsNone(self.FORBIDDEN_CONTEXT.search(text), self.FORBIDDEN_CONTEXT.search(text))

    def test_the_rules_come_from_the_definition_s_commit_never_the_pull_request_s_base(self):
        self.assertEqual(self.text.count(self.TRUSTED_SHA), 1)
        self.assertEqual(len(re.findall(r"github\.sha\b", self.text)), 1)
        run = self.runs[0]
        self.assertIn('checkout --quiet --detach "$TRUSTED_SHA"', run)
        self.assertEqual(run.count(" checkout "), 1)

    def test_a_queue_run_takes_the_rules_from_main_s_tip_never_the_event_s_base(self):
        # A stacked group's base_sha is the group of the entry ahead, which may
        # never land: its rules and its diff would judge this entry alone.
        self.assertNotIn("merge_group.base_sha", self.text)
        run = self.runs[0]
        self.assertEqual(run.count(self.MAIN_TIP), 1)
        # main's tip is read after the clone and before the only checkout, and
        # with no tip there is no checkout and no verdict.
        self.assertLess(run.index("clone --quiet --no-checkout"), run.index(self.MAIN_TIP))
        self.assertLess(run.index(self.MAIN_TIP), run.index('checkout --quiet --detach "$TRUSTED_SHA"'))
        self.assertRegex(run, r'if \[ -z "\$TRUSTED_SHA" \]; then\n[^\n]*\n\s+exit 2\n')
        # The head must sit strictly above main's tip, checked once the head is fetched.
        strict = run.index('merge-base --is-ancestor "$TRUSTED_SHA" refs/framework-verify/head')
        self.assertLess(run.index("refs/framework-verify/head)\" = \"$HEAD_SHA\""), strict)
        self.assertLess(strict, run.index("python3 -I tools/provenance"))
        self.assertIn('[ "$TRUSTED_SHA" = "$HEAD_SHA" ]', run)

    def test_the_change_is_judged_from_where_it_meets_the_rules_never_the_payload_base(self):
        # The payload's base sha is a snapshot from the pull request's last
        # synchronize; once the head merges main past it, diffing against it
        # counts main's merged-in changes as the pull request's.
        self.assertNotIn("pull_request.base", self.text)
        self.assertNotIn("BASE_SHA", self.text)
        run = self.runs[0]
        self.assertEqual(run.count(self.MERGE_BASE), 1)
        self.assertIn('--base "$merge_base"', run)
        self.assertEqual(len(re.findall(r"--base ", run)), 1)
        self.assertIn('merge_base="$merge_bases"', run)
        # No merge base, or more than one, is refused before the judge runs.
        self.assertRegex(run, r'if \[ -z "\$merge_bases" \]; then\n\s+post_owned failure ')
        self.assertRegex(run, r'if \[ "\$\(printf \'%s\\n\' "\$merge_bases" \| wc -l\)" -ne 1 \]; then\n'
                              r'\s+post_owned failure ')
        self.assertLess(run.index(self.MERGE_BASE), run.index("python3 -I tools/provenance"))

    def test_every_command_is_trusted_code(self):
        self.assertIsNone(re.search(r"^\s*(?:-\s+)?uses:", self.text, re.MULTILINE))  # the base is cloned in the step
        runs = "\n".join(self.runs)
        for forbidden in ("pip ", "npm ", "make ", "cmake ", "source ", "bash ", " sh ", "./", "pr/", "lfs"):
            self.assertNotIn(forbidden, runs, forbidden)
        interpreters = re.findall(r"python3?\b[^\n]*", runs)
        # The first is the completeness check for a parser without the paged protocol, the third reads the
        # head's current status for an unconfirmed run: isolated, inline, trusted.
        self.assertEqual(len(interpreters), 4, interpreters)
        self.assertEqual(interpreters[0], "python3 -I -c '", interpreters[0])
        self.assertEqual(interpreters[2], "python3 -I -c '", interpreters[2])
        interpreters = [interpreters[1], interpreters[3]]
        self.assertEqual(interpreters, ['python3 -I "$judge" newest-run "${pages[@]}" --run-id "$GITHUB_RUN_ID" || guard=$?',
                                         "python3 -I tools/provenance/framework_trusted_verify.py \\"])
        # The judge runs with no token in its environment.
        self.assertIn("timeout 8m env -u GITHUB_TOKEN -u GH_TOKEN -u ACTIONS_RUNTIME_TOKEN -u ACTIONS_ID_TOKEN_REQUEST_TOKEN \\\n"
                      "            python3 -I tools/provenance/framework_trusted_verify.py", runs)
        self.assertIn('--dest-parent "$RUNNER_TEMP"', runs)
        git_lines = [line.strip() for line in runs.splitlines() if '"${safe_git[@]}"' in line]
        self.assertEqual(len(git_lines), 9)
        self.assertIn("-c fetch.fsckObjects=true -c transfer.fsckObjects=true)", runs)
        self.assertIn("-c core.hooksPath=/dev/null", runs)
        self.assertIn('checkout --quiet --detach "$TRUSTED_SHA"', runs)
        self.assertEqual(runs.count(" checkout "), 1)
        self.assertIn("clone --quiet --no-checkout", runs)

    def test_the_rule_list_covers_this_workflow_and_its_judge(self):
        for path in (".github/workflows/framework-trusted-verify.yml", ".github/workflows/provenance.yml",
                     ".github/workflows/new.yml", "tools/provenance/framework_trusted_verify.py",
                     "tools/provenance/verify_extraction.py", "tools/provenance/argparse.py", "tools/mirror/x.py"):
            self.assertTrue(path.startswith(verifier.FRAMEWORK_RULE_PATHS), path)


# main's newest-run parser before strict rows and pagination, verbatim (origin/main at the time of 1071-r5-f1).
LEGACY_NEWEST_RUN = 'def newest_run_decision(runs: object, own_run_id: object) -> tuple[bool, int]:\n    """Whether `own_run_id` may post the status, and which run owns it.\n\n    `runs` is the workflow\'s run list for one head commit (the `workflow_runs`\n    array of the Actions API). The newest run is the latest `created_at`, ties\n    broken by the higher run id. Raises InputError when the list cannot be\n    trusted: malformed, or not containing this run, so callers fail closed.\n    """\n    try:\n        own = int(own_run_id)\n        if not isinstance(runs, list) or not runs:\n            raise InputError("the run list is empty or not a list")\n        ranked = [(str(run["created_at"]), int(run["id"])) for run in runs]\n    except InputError:\n        raise\n    except (TypeError, ValueError, KeyError) as exc:\n        raise InputError(f"the run list is unreadable: {exc!r}") from exc\n    if own not in {run_id for _, run_id in ranked}:\n        raise InputError(f"run {own} is not in the run list")\n    owner = max(ranked)[1]\n    return owner == own, owner\n\n\ndef newest_run_main(argv: list[str]) -> int:\n    parser = argparse.ArgumentParser(prog="framework_trusted_verify.py newest-run")\n    parser.add_argument("--runs-file", type=Path, required=True, help="the Actions API run-list JSON for the head")\n    parser.add_argument("--run-id", required=True)\n    args = parser.parse_args(argv)\n    try:\n        document = json.loads(args.runs_file.read_text(encoding="utf-8"))\n        runs = document.get("workflow_runs") if isinstance(document, dict) else None\n        may_post, owner = newest_run_decision(runs, args.run_id)\n    except (InputError, ValueError, OSError) as exc:\n        print(f"framework-trusted-verify: cannot tell whether run {args.run_id} is the newest, posting nothing: {exc}",\n              file=sys.stderr)\n        return 2\n    if may_post:\n        return 0\n    print(f"framework-trusted-verify: run {owner} is newer than run {args.run_id} for this head and owns the "\n          f"status; run {args.run_id} posts nothing")\n    return 3\n\n\n'


class WorkflowStepBehaviourTests(unittest.TestCase):
    """The workflow's one step, run for real against a local server with a curl shim."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.top = Path(self.temporary.name)
        self.bin = self.top / "bin"
        self.bin.mkdir()
        self.posts = self.top / "posts.log"
        (self.bin / "curl").write_text(
            "#!/bin/bash\nfor a in \"$@\"; do case \"$prev\" in --data) printf '%s\\n' \"$a\" >> "
            f"{self.posts}; esac; case \"$a\" in */actions/workflows/*) cat {self.top}/runs.json;; */commits/*/status*) cat {self.top}/status.json 2>/dev/null || echo '{{\"total_count\": 0, \"statuses\": []}}';; esac; prev=\"$a\"; done\ncat > /dev/null\n",
            encoding="utf-8")
        (self.top / "runs.json").write_text(json.dumps({"total_count": 1, "workflow_runs": [{"id": 1, "created_at": "2026-11-13T05:00:00Z"}]}),
                                            encoding="utf-8")
        if not shutil.which("timeout"):
            (self.bin / "timeout").write_text("#!/bin/bash\nshift\nexec \"$@\"\n", encoding="utf-8")
        # The run-list retry pauses are recorded, not waited out.
        self.sleeps = self.top / "sleeps.log"
        (self.bin / "sleep").write_text(f"#!/bin/bash\nprintf '%s\\n' \"$*\" >> {self.sleeps}\n", encoding="utf-8")
        for shim in self.bin.iterdir():
            shim.chmod(0o755)
        body = re.search(r"run: \|\n((?:          .*\n|\n)+)", WORKFLOW.read_text(encoding="utf-8")).group(1)
        self.step = self.top / "step.sh"
        self.step.write_text("\n".join(line[10:] for line in body.splitlines()) + "\n", encoding="utf-8")
        # The server: an old main (before the judge existed), a new main tip
        # carrying the judge, and an unrelated pull request based on the old main.
        work = self.top / "work-repo"
        git(work.parent, "init", "-q", "-b", "main", str(work))
        (work / "README.md").write_text("old main\n", encoding="utf-8")
        self.old_main = commit_all(work, "old main, before the judge")
        for tree in ("tools/provenance", "tools/mirror"):
            shutil.copytree(ROOT / tree, work / tree, ignore=copy_ignore())
        self.new_main = commit_all(work, "new main, with the judge")
        git(work, "checkout", "-q", "-b", "change", self.old_main)
        (work / "docs").mkdir()
        (work / "docs/note.md").write_text("an unrelated change\n", encoding="utf-8")
        self.head = commit_all(work, "an unrelated pull request")
        self.server = self.top / "server"
        (self.server / "Generous-Corp").mkdir(parents=True)
        bare = self.server / "Generous-Corp/vellum.git"
        git(self.top, "init", "-q", "--bare", str(bare))
        git(work, "push", "-q", str(bare), f"{self.new_main}:refs/heads/main", f"{self.head}:refs/pull/7/head")

    def environment(self, trusted: str) -> dict[str, str]:
        runner_temp = Path(tempfile.mkdtemp(dir=self.top))
        return dict(hermetic_git_env(), PATH=f"{self.bin}:{os.environ['PATH']}", GITHUB_TOKEN="token", GH_TOKEN="token",
                    EVENT_NAME="pull_request_target", PR_NUMBER="7", HEAD_SHA=self.head, BASE_SHA=self.old_main,
                    TRUSTED_SHA=trusted, GITHUB_SERVER_URL=f"file://{self.server}",
                    GITHUB_REPOSITORY="Generous-Corp/vellum", GITHUB_RUN_ID="1", GITHUB_API_URL="https://api.invalid",
                    RUNNER_TEMP=str(runner_temp))

    def states(self) -> list[tuple[str, str]]:
        if not self.posts.exists():
            return []
        rows = [json.loads(line) for line in self.posts.read_text(encoding="utf-8").splitlines()]
        return [(row["state"], row["description"]) for row in rows]

    def test_an_unrelated_change_on_an_old_base_is_judged_by_the_new_rules(self):
        work = Path(tempfile.mkdtemp(dir=self.top))
        done = subprocess.run(["bash", str(self.step)], cwd=work, env=self.environment(self.new_main),
                              capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-500:])
        self.assertEqual(self.states(), [("pending", "Judging with the base rules"),
                                         ("success", "Passed the base rules")])

    def test_an_older_rerun_posts_nothing_and_exits_clean(self):
        (self.top / "runs.json").write_text(json.dumps({"total_count": 2, "workflow_runs": [
            {"id": 1, "created_at": "2026-11-13T05:00:00Z"}, {"id": 2, "created_at": "2026-11-13T05:05:00Z"}]}),
            encoding="utf-8")
        work = Path(tempfile.mkdtemp(dir=self.top))
        done = subprocess.run(["bash", str(self.step)], cwd=work, env=self.environment(self.new_main),
                              capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-500:])
        self.assertIn("run 2 is newer than run 1", done.stdout)
        self.assertEqual(self.states(), [])

    def test_an_unreadable_run_list_posts_nothing_and_fails_the_job(self):
        (self.top / "runs.json").write_text("{", encoding="utf-8")
        work = Path(tempfile.mkdtemp(dir=self.top))
        done = subprocess.run(["bash", str(self.step)], cwd=work, env=self.environment(self.new_main),
                              capture_output=True, text=True, timeout=300)
        self.assertNotEqual(done.returncode, 0)
        # Ownership is unconfirmed: an older rerun must not replace the newest run's status.
        self.assertEqual(self.states(), [])

    def serve_run_lists(self, answers: list) -> Path:
        """Answers the run-list requests in turn from `answers` (None is a failed request), the last one thereafter."""
        for number, answer in enumerate(answers):
            if answer is not None:
                (self.top / f"runs-answer-{number}.json").write_text(answer, encoding="utf-8")
        count = self.top / "run-list-reads"
        last = len(answers) - 1
        (self.bin / "curl").write_text(
            "#!/bin/bash\nfor a in \"$@\"; do case \"$prev\" in --data) printf '%s\\n' \"$a\" >> "
            f"{self.posts}; esac; case \"$a\" in */actions/workflows/*) n=$(cat {count} 2>/dev/null || echo 0); "
            f"echo $((n + 1)) > {count}; [ \"$n\" -gt {last} ] && n={last}; "
            f"[ -f {self.top}/runs-answer-$n.json ] || exit 22; cat {self.top}/runs-answer-$n.json;; "
            f"*/commits/*/status*) echo '{{\"total_count\": 0, \"statuses\": []}}';; esac; prev=\"$a\"; done\n"
            "cat > /dev/null\n", encoding="utf-8")
        (self.bin / "curl").chmod(0o755)
        return count

    OWN_RUN_LIST = json.dumps({"total_count": 1, "workflow_runs": [{"id": 1, "created_at": "2026-11-13T05:00:00Z"}]})
    EMPTY_RUN_LIST = '{"total_count": 0, "workflow_runs": []}'
    # A list that has another run for the head but not yet this one.
    OTHERS_RUN_LIST = json.dumps({"total_count": 1, "workflow_runs": [{"id": 9, "created_at": "2026-11-13T04:00:00Z"}]})

    def pauses(self) -> list:
        return self.sleeps.read_text(encoding="utf-8").split() if self.sleeps.exists() else []

    def fresh_run(self, answers: list) -> tuple:
        for log in (self.posts, self.sleeps, self.top / "run-list-reads"):
            log.unlink(missing_ok=True)
        reads = self.serve_run_lists(answers)
        done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                              env=self.environment(self.new_main), capture_output=True, text=True, timeout=300)
        return done, reads

    def test_a_run_list_that_lags_the_run_is_read_again_before_anything_is_posted(self):
        # Just after a run starts the API can list no runs for the head, list others but not this one,
        # or fail the request outright.
        for first in (self.EMPTY_RUN_LIST, self.OTHERS_RUN_LIST, None):
            with self.subTest(first=first):
                done, reads = self.fresh_run([first, self.OWN_RUN_LIST])
                self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-500:])
                self.assertEqual(self.states(), [("pending", "Judging with the base rules"),
                                                 ("success", "Passed the base rules")])
                self.assertEqual(self.pauses(), ["5"])  # one pause, then the second read confirms ownership

    def test_a_run_list_that_never_confirms_ownership_posts_nothing_after_three_tries(self):
        for answer in (self.EMPTY_RUN_LIST, self.OTHERS_RUN_LIST, None):
            with self.subTest(answer=answer):
                done, reads = self.fresh_run([answer])
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(self.states(), [])
                # Each ownership check reads three times, pausing 5 s then 15 s, and then fails closed.
                pauses = self.pauses()
                self.assertGreaterEqual(len(pauses), 2)
                self.assertEqual(pauses, ["5", "15"] * (len(pauses) // 2))
                self.assertEqual(int(reads.read_text(encoding="utf-8")), 3 * len(pauses) // 2)

    def test_a_newer_run_is_believed_at_once_without_a_retry(self):
        newer = json.dumps({"total_count": 2, "workflow_runs": [
            {"id": 1, "created_at": "2026-11-13T05:00:00Z"}, {"id": 2, "created_at": "2026-11-13T05:05:00Z"}]})
        done, reads = self.fresh_run([newer])
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-500:])
        self.assertEqual(self.states(), [])
        self.assertEqual(self.pauses(), [])
        self.assertEqual(reads.read_text(encoding="utf-8").strip(), "1")

    def test_a_probe_error_is_unconfirmed_ownership_not_a_legacy_base(self):
        (self.bin / "grep").write_text("#!/bin/bash\nexit 2\n", encoding="utf-8")
        (self.bin / "grep").chmod(0o755)
        work = Path(tempfile.mkdtemp(dir=self.top))
        done = subprocess.run(["bash", str(self.step)], cwd=work, env=self.environment(self.new_main),
                              capture_output=True, text=True, timeout=300)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.states(), [])

    def test_a_failed_pending_publication_with_exit_three_still_fails_the_job(self):
        # curl exits 3 for a malformed URL; the step must not read that as "a newer run owns the status".
        (self.bin / "curl").write_text(
            "#!/bin/bash\nfor a in \"$@\"; do case \"$prev\" in --data) exit 3;; esac; "
            f"case \"$a\" in */actions/workflows/*) cat {self.top}/runs.json;; esac; prev=\"$a\"; done\ncat > /dev/null\n",
            encoding="utf-8")
        (self.bin / "curl").chmod(0o755)
        done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                              env=self.environment(self.new_main), capture_output=True, text=True, timeout=300)
        self.assertNotEqual(done.returncode, 0, done.stdout[-300:] + done.stderr[-300:])
        self.assertNotIn("a newer run owns the status", done.stderr)

    def test_an_unsuccessful_judge_file_probe_posts_nothing(self):
        # A tree read that fails is not proof that the base predates the guard.
        (self.bin / "git").write_text(
            "#!/bin/bash\nfor a in \"$@\"; do [ \"$a\" = ls-tree ] && exit 1; done\n"
            f"exec {shutil.which('git')} \"$@\"\n", encoding="utf-8")
        (self.bin / "git").chmod(0o755)
        done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                              env=self.environment(self.new_main), capture_output=True, text=True, timeout=300)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.states(), [])

    def test_a_newest_run_parser_without_pagination_cannot_authorize_from_a_partial_page(self):
        work = self.top / "work-repo"
        git(work, "checkout", "-q", "-b", "unpaged", self.new_main)
        script = work / "tools/provenance/framework_trusted_verify.py"
        text = script.read_text(encoding="utf-8")
        self.assertIn('NEWEST_RUN_PROTOCOL = "paged-v1"', text)  # control: the rewrite below changes something
        self.assertIn("        if len(runs) < total:", text)
        # A parser from before pagination: no protocol marker, and a partial page is taken as the whole list.
        script.write_text(text.replace('NEWEST_RUN_PROTOCOL = "paged-v1"', 'NEWEST_RUN_PROTOCOL = "none"')
                          .replace("        if len(runs) < total:", "        if False:"), encoding="utf-8")
        unpaged = commit_all(work, "main with a parser before pagination")
        git(work, "push", "-q", "-f", str(self.server / "Generous-Corp/vellum.git"), f"{unpaged}:refs/heads/main")
        # Page one holds only this run; the list says there are two.
        (self.top / "runs.json").write_text(json.dumps({"total_count": 2, "workflow_runs": [
            {"id": 1, "created_at": "2026-11-13T05:00:00Z"}]}), encoding="utf-8")
        env = self.merge_group_environment(unpaged)
        done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)), env=env,
                              capture_output=True, text=True, timeout=300)
        self.assertNotEqual(done.returncode, 0, done.stdout[-300:] + done.stderr[-300:])
        self.assertEqual(self.states(), [])
        # Duplicate rows or duplicate fields cannot stand in for a complete list.
        for text in ('{"total_count": 2, "workflow_runs": [{"id": 1, "created_at": "2026-11-13T05:00:00Z"}, '
                     '{"id": 1, "created_at": "2026-11-13T05:00:00Z"}]}',
                     '{"total_count": 1, "total_count": 1, "workflow_runs": [{"id": 1, "created_at": "2026-11-13T05:00:00Z"}]}'):
            (self.top / "runs.json").write_text(text, encoding="utf-8")
            self.posts.unlink(missing_ok=True)
            done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)), env=env,
                                  capture_output=True, text=True, timeout=300)
            self.assertNotEqual(done.returncode, 0, text)
            self.assertEqual(self.states(), [], text)
        # Control: the same parser takes a complete list.
        (self.top / "runs.json").write_text(json.dumps({"total_count": 1, "workflow_runs": [
            {"id": 1, "created_at": "2026-11-13T05:00:00Z"}]}), encoding="utf-8")
        done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)), env=env,
                              capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-300:] + done.stderr[-300:])

    def serve_run_pages(self, rows: list[dict]) -> Path:
        """Answers the run-list request by its page= parameter, 100 rows a page, and logs each page asked for."""
        for number, start in enumerate(range(0, len(rows), 100), 1):
            (self.top / f"runs-page-{number}.json").write_text(
                json.dumps({"total_count": len(rows), "workflow_runs": rows[start:start + 100]}), encoding="utf-8")
        asked = self.top / "pages-asked.log"
        (self.bin / "curl").write_text(
            "#!/bin/bash\nfor a in \"$@\"; do case \"$prev\" in --data) printf '%s\\n' \"$a\" >> "
            f"{self.posts}; esac; case \"$a\" in */actions/workflows/*) p=\"${{a##*page=}}\"; echo \"$p\" >> {asked}; "
            f"cat {self.top}/runs-page-$p.json;; */commits/*/status*) echo '{{\"total_count\": 0, \"statuses\": []}}';; "
            "esac; prev=\"$a\"; done\ncat > /dev/null\n", encoding="utf-8")
        (self.bin / "curl").chmod(0o755)
        return asked

    @staticmethod
    def hundred_and_one_runs(own_created_at: str) -> list[dict]:
        # This run (1) on page one, then 100 older runs: the list spans two pages.
        return [{"id": 1, "created_at": own_created_at}] + [
            {"id": run_id, "created_at": "2026-11-13T04:00:00Z"} for run_id in range(2, 102)]

    def test_more_than_a_page_of_runs_is_read_whole_before_publishing(self):
        asked = self.serve_run_pages(self.hundred_and_one_runs("2026-11-13T05:00:00Z"))
        done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                              env=self.environment(self.new_main), capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-500:])
        # Every ownership check reads both pages; a per-page count check would stop at page one.
        pages = asked.read_text(encoding="utf-8").split()
        self.assertGreaterEqual(len(pages), 2)
        self.assertEqual(pages, ["1", "2"] * (len(pages) // 2))
        self.assertEqual(self.states(), [("pending", "Judging with the base rules"),
                                         ("success", "Passed the base rules")])

    def test_a_newer_run_on_a_later_page_owns_the_status(self):
        rows = self.hundred_and_one_runs("2026-11-13T03:00:00Z")
        rows[-1]["created_at"] = "2026-11-13T06:00:00Z"
        self.serve_run_pages(rows)
        done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                              env=self.environment(self.new_main), capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-500:])
        self.assertIn("run 101 is newer than run 1", done.stdout)
        self.assertEqual(self.states(), [])

    def test_a_judge_without_pagination_fails_closed_on_more_than_a_page_of_runs(self):
        work = self.top / "work-repo"
        git(work, "checkout", "-q", "-b", "unpaged-many", self.new_main)
        script = work / "tools/provenance/framework_trusted_verify.py"
        text = script.read_text(encoding="utf-8")
        self.assertIn('NEWEST_RUN_PROTOCOL = "paged-v1"', text)  # control: the rewrite below changes something
        script.write_text(text.replace('NEWEST_RUN_PROTOCOL = "paged-v1"', 'NEWEST_RUN_PROTOCOL = "none"'),
                          encoding="utf-8")
        unpaged = commit_all(work, "main with a judge that cannot page")
        git(work, "push", "-q", "-f", str(self.server / "Generous-Corp/vellum.git"), f"{unpaged}:refs/heads/main")
        asked = self.serve_run_pages(self.hundred_and_one_runs("2026-11-13T05:00:00Z"))
        done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                              env=self.merge_group_environment(unpaged), capture_output=True, text=True, timeout=300)
        # Page one is incomplete and this judge cannot ask for page two, so ownership is unconfirmed.
        self.assertNotEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-500:])
        # Each of the three tries reads page one only: an incomplete list is never taken as the whole.
        self.assertEqual(asked.read_text(encoding="utf-8").split(), ["1", "1", "1"])
        self.assertEqual(self.states(), [])

    def test_the_actual_legacy_parser_ranks_only_strictly_valid_rows(self):
        work = self.top / "work-repo"
        git(work, "checkout", "-q", "-b", "legacy-parser", self.new_main)
        script = work / "tools/provenance/framework_trusted_verify.py"
        text = script.read_text(encoding="utf-8")
        start, end = text.index("def newest_run_decision("), text.index("def main(")
        legacy_text = text[:start] + LEGACY_NEWEST_RUN + text[end:]
        self.assertNotIn("NEWEST_RUN_PROTOCOL", LEGACY_NEWEST_RUN)
        script.write_text(legacy_text.replace('NEWEST_RUN_PROTOCOL = "paged-v1"', ""), encoding="utf-8")
        legacy = commit_all(work, "main with the legacy newest-run parser")
        git(work, "push", "-q", "-f", str(self.server / "Generous-Corp/vellum.git"), f"{legacy}:refs/heads/main")
        env = self.merge_group_environment(legacy)
        newer = {"id": 2, "created_at": "2026-11-13T05:00:00Z"}
        # Each list is complete and duplicate-free, and the legacy parser would rank this run (1) newest.
        cases = {
            "offset timestamp, earlier in time": [{"id": 1, "created_at": "2026-11-13T05:05:00+09:00"}, newer],
            "null timestamp": [{"id": 1, "created_at": None}, newer],
            "fractional timestamp": [{"id": 1, "created_at": "2026-11-13T05:00:00.5Z"}, newer],
            "string run ID": [{"id": "1", "created_at": "2026-11-13T06:00:00Z"}, newer],
            "boolean run ID": [{"id": True, "created_at": "2026-11-13T06:00:00Z"}, newer],
        }
        for name, rows in cases.items():
            with self.subTest(name):
                (self.top / "runs.json").write_text(json.dumps({"total_count": len(rows), "workflow_runs": rows}),
                                                    encoding="utf-8")
                self.posts.unlink(missing_ok=True)
                done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)), env=env,
                                      capture_output=True, text=True, timeout=300)
                self.assertNotEqual(done.returncode, 0, done.stdout[-300:] + done.stderr[-300:])
                self.assertEqual(self.states(), [])
        # Control: the legacy parser still decides a strictly valid list, both ways.
        for rows, owner in (([{"id": 1, "created_at": "2026-11-13T05:05:00Z"}, newer], True),
                            ([{"id": 1, "created_at": "2026-11-13T04:55:00Z"}, newer], False)):
            (self.top / "runs.json").write_text(json.dumps({"total_count": 2, "workflow_runs": rows}), encoding="utf-8")
            self.posts.unlink(missing_ok=True)
            done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)), env=env,
                                  capture_output=True, text=True, timeout=300)
            self.assertEqual(done.returncode, 0, done.stdout[-300:] + done.stderr[-300:])
            self.assertEqual(bool(self.states()), owner)

    def test_a_superseded_run_exits_clean_whatever_its_verdict(self):
        # The judge refuses, but a newer run owns the status by publication time: that run reports.
        (self.top / "runs-later.json").write_text(json.dumps({"total_count": 2, "workflow_runs": [
            {"id": 1, "created_at": "2026-11-13T05:00:00Z"}, {"id": 2, "created_at": "2026-11-13T05:05:00Z"}]}),
            encoding="utf-8")
        counter = self.top / "owner-reads"
        (self.bin / "curl").write_text(
            "#!/bin/bash\nfor a in \"$@\"; do case \"$prev\" in --data) printf '%s\\n' \"$a\" >> "
            f"{self.posts}; esac; case \"$a\" in */actions/workflows/*) echo x >> {counter}; "
            f"if [ \"$(wc -l < {counter})\" -le 2 ]; then cat {self.top}/runs.json; else cat {self.top}/runs-later.json; fi;; "
            "esac; prev=\"$a\"; done\ncat > /dev/null\n", encoding="utf-8")
        (self.bin / "python3").write_text(
            f"#!/bin/bash\ncase \"$*\" in *newest-run*) exec {sys.executable} \"$@\";; esac\nexit 1\n", encoding="utf-8")
        for shim in ("curl", "python3"):
            (self.bin / shim).chmod(0o755)
        done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                              env=self.environment(self.new_main), capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-500:])
        self.assertEqual(self.states(), [("pending", "Judging with the base rules")])
        self.assertIn("a newer run owns the status now", done.stderr)

    def test_an_older_run_finishing_after_a_newer_one_posts_no_verdict(self):
        # The run owns the status when it starts and posts pending, then a newer run appears
        # for the same head before it publishes: its verdict must not overwrite the newer run's.
        later = {"total_count": 2, "workflow_runs": [
            {"id": 1, "created_at": "2026-11-13T05:00:00Z"}, {"id": 2, "created_at": "2026-11-13T05:05:00Z"}]}
        (self.top / "runs-later.json").write_text(json.dumps(later), encoding="utf-8")
        counter = self.top / "owner-reads"
        (self.bin / "curl").write_text(
            "#!/bin/bash\nfor a in \"$@\"; do case \"$prev\" in --data) printf '%s\\n' \"$a\" >> "
            f"{self.posts}; esac; case \"$a\" in */actions/workflows/*) echo x >> {counter}; "
            f"if [ \"$(wc -l < {counter})\" -le 2 ]; then cat {self.top}/runs.json; else cat {self.top}/runs-later.json; fi;; "
            "esac; prev=\"$a\"; done\ncat > /dev/null\n", encoding="utf-8")
        (self.bin / "curl").chmod(0o755)
        work = Path(tempfile.mkdtemp(dir=self.top))
        done = subprocess.run(["bash", str(self.step)], cwd=work, env=self.environment(self.new_main),
                              capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-500:])
        self.assertEqual(self.states(), [("pending", "Judging with the base rules")])
        self.assertIn("a newer run owns the status now", done.stderr)

    def test_a_failed_final_publication_fails_the_job(self):
        (self.bin / "curl").write_text(
            "#!/bin/bash\nfor a in \"$@\"; do case \"$prev\" in --data) case \"$a\" in *'\"success\"'*) exit 22;; esac; "
            f"printf '%s\\n' \"$a\" >> {self.posts}; esac; case \"$a\" in */actions/workflows/*) cat {self.top}/runs.json; esac; "
            "prev=\"$a\"; done\ncat > /dev/null\n", encoding="utf-8")
        (self.bin / "curl").chmod(0o755)
        work = Path(tempfile.mkdtemp(dir=self.top))
        done = subprocess.run(["bash", str(self.step)], cwd=work, env=self.environment(self.new_main),
                              capture_output=True, text=True, timeout=300)
        self.assertNotEqual(done.returncode, 0, done.stdout[-300:] + done.stderr[-300:])
        self.assertEqual(self.states(), [("pending", "Judging with the base rules")])

    def legacy_main(self) -> str:
        """A main whose judge predates the newest-run command, as merge_group's base was for this change."""
        work = self.top / "work-repo"
        git(work, "checkout", "-q", "-b", "legacy", self.old_main)
        for tree in ("tools/provenance", "tools/mirror"):
            shutil.copytree(ROOT / tree, work / tree, ignore=copy_ignore())
        script = work / "tools/provenance/framework_trusted_verify.py"
        text = script.read_text(encoding="utf-8")
        self.assertIn("newest_run_main", text)  # control: the rewrite below changes something
        script.write_text(text.replace("newest_run_main", "legacy_main").replace('["newest-run"]', '["legacy"]'),
                          encoding="utf-8")
        legacy = commit_all(work, "main before the newest-run guard")
        # A queue run reads its rules from main's tip, so main is the legacy commit.
        git(work, "push", "-q", "-f", str(self.server / "Generous-Corp/vellum.git"), f"{legacy}:refs/heads/main")
        return legacy

    def queue_head(self, main: str) -> str:
        """The queue commit for the unrelated change: main, then the change."""
        work = self.top / "work-repo"
        git(work, "checkout", "-q", "-B", f"queue-{main[:8]}", main)
        git(work, "merge", "-q", "--no-ff", "--no-edit", self.head)
        queue = git(work, "rev-parse", "HEAD")
        git(work, "push", "-q", "-f", str(self.server / "Generous-Corp/vellum.git"),
            f"{queue}:refs/heads/gh-readonly-queue/main/pr-7-{main[:8]}")
        return queue

    def merge_group_environment(self, trusted: str) -> dict[str, str]:
        env = self.environment(trusted)
        env.update(EVENT_NAME="merge_group", PR_NUMBER="", HEAD_SHA=self.queue_head(trusted))
        return env

    def test_a_merge_group_run_on_a_base_without_the_guard_still_judges(self):
        # The defect: the guard ran the base's script with its own arguments, the base
        # had no such command, argparse demanded the judge's arguments, and no status posted.
        legacy = self.legacy_main()
        work = Path(tempfile.mkdtemp(dir=self.top))
        done = subprocess.run(["bash", str(self.step)], cwd=work, env=self.merge_group_environment(legacy),
                              capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-500:])
        self.assertIn("predate the newest-run guard", done.stdout)
        self.assertNotIn("arguments are required", done.stderr)
        self.assertEqual(self.states(), [("pending", "Judging with the base rules"),
                                         ("success", "Passed the base rules")])

    def test_a_merge_group_run_on_a_base_with_the_guard_judges(self):
        done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                              env=self.merge_group_environment(self.new_main),
                              capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-500:] + done.stderr[-500:])
        self.assertEqual(self.states(), [("pending", "Judging with the base rules"),
                                         ("success", "Passed the base rules")])

    def test_a_judge_that_errors_still_posts_a_failure(self):
        (self.bin / "python3").write_text(
            f"#!/bin/bash\ncase \"$*\" in *newest-run*) exec {sys.executable} \"$@\";; esac\nexit 5\n", encoding="utf-8")
        (self.bin / "python3").chmod(0o755)
        for event, trusted in (("pull_request_target", self.new_main), ("merge_group", self.new_main)):
            with self.subTest(event=event):
                self.posts.unlink(missing_ok=True)
                env = self.environment(trusted) if event != "merge_group" else self.merge_group_environment(trusted)
                done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)), env=env,
                                      capture_output=True, text=True, timeout=300)
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(self.states(), [("pending", "Judging with the base rules"),
                                                 ("failure", "The change could not be read")])

    def test_rules_from_the_old_base_cannot_be_read(self):
        # The defect this guards against: the old base predates the judge.
        work = Path(tempfile.mkdtemp(dir=self.top))
        done = subprocess.run(["bash", str(self.step)], cwd=work, env=self.environment(self.old_main),
                              capture_output=True, text=True, timeout=300)
        # The judge does not exist on the old base: the run fails, and says so in a status.
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.states(), [("pending", "Judging with the base rules"),
                                         ("failure", "The change could not be read")])

    def test_a_cancelled_run_posts_nothing_more(self):
        started = self.top / "judge-started"
        (self.bin / "python3").write_text(
            f"#!/bin/bash\ncase \"$*\" in *newest-run*) exec {sys.executable} \"$@\";; esac\ntouch {started}\n/bin/sleep 15\n",
            encoding="utf-8")
        (self.bin / "python3").chmod(0o755)
        work = Path(tempfile.mkdtemp(dir=self.top))
        process = subprocess.Popen(["bash", str(self.step)], cwd=work, env=self.environment(self.new_main),
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        # Cancel mid-judgement, as a newer run's arrival would.
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and not started.exists():
            time.sleep(0.1)
        self.assertTrue(started.exists())
        self.assertEqual(self.states(), [("pending", "Judging with the base rules")])
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=60)
        self.assertEqual(self.states(), [("pending", "Judging with the base rules")])

    def published(self) -> list[dict]:
        if not self.posts.exists():
            return []
        return [json.loads(line) for line in self.posts.read_text(encoding="utf-8").splitlines()]

    def run_url_prefix(self) -> str:
        return f"file://{self.server}/Generous-Corp/vellum/actions/runs/"

    def test_a_success_that_loses_ownership_while_publishing_is_withdrawn(self):
        # Run 1 confirms ownership for its final publication, then run 2 starts for the same
        # head and publishes its verdict before run 1's success POST lands, so run 1's success
        # lands last. Run 1 must not leave it standing.
        url_1, url_2 = self.run_url_prefix() + "1", self.run_url_prefix() + "2"
        newer = [{"state": "pending", "context": "framework-trusted-verify", "description": "Judging with the base rules",
                  "target_url": url_2},
                 {"state": "failure", "context": "framework-trusted-verify", "description": "Refused by the base rules",
                  "target_url": url_2}]
        (self.top / "newer.log").write_text("".join(json.dumps(row) + "\n" for row in newer), encoding="utf-8")
        landed = self.top / "success-landed"
        (self.bin / "curl").write_text(
            "#!/bin/bash\nfor a in \"$@\"; do case \"$prev\" in --data) case \"$a\" in *'\"success\"'*) "
            f"cat {self.top}/newer.log >> {self.posts}; touch {landed};; esac; printf '%s\\n' \"$a\" >> {self.posts}; esac; "
            f"case \"$a\" in */actions/workflows/*) if [ -e {landed} ]; then cat {self.top}/runs-later.json; "
            f"else cat {self.top}/runs.json; fi;; esac; prev=\"$a\"; done\ncat > /dev/null\n", encoding="utf-8")
        (self.bin / "curl").chmod(0o755)
        later = json.dumps({"total_count": 2, "workflow_runs": [
            {"id": 1, "created_at": "2026-11-13T05:00:00Z"}, {"id": 2, "created_at": "2026-11-13T05:05:00Z"}]})
        # A newer owner is a clean exit (its run reports); a run list that cannot be read after the
        # POST is unconfirmed ownership and fails the job. Both withdraw the success.
        for name, runs_later, clean in (("newer owner", later, True), ("unreadable list", "{", False)):
            with self.subTest(name):
                (self.top / "runs-later.json").write_text(runs_later, encoding="utf-8")
                self.posts.unlink(missing_ok=True)
                landed.unlink(missing_ok=True)
                done = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                                      env=self.environment(self.new_main), capture_output=True, text=True, timeout=300)
                self.assertEqual(done.returncode == 0, clean, done.stdout[-500:] + done.stderr[-500:])
                self.assertEqual([(row["state"], row["target_url"]) for row in self.published()], [
                    ("pending", url_1), ("pending", url_2), ("failure", url_2), ("success", url_1), ("failure", url_1)])
                self.assertEqual(self.published()[-1]["description"], "Superseded while publishing; the newest run reports")

    def test_an_unconfirmed_rerun_withdraws_an_earlier_success(self):
        # Attempt 1 of run 1 judges and publishes success.
        first = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                               env=dict(self.environment(self.new_main), GITHUB_RUN_ATTEMPT="1"),
                               capture_output=True, text=True, timeout=300)
        self.assertEqual(first.returncode, 0, first.stdout[-500:] + first.stderr[-500:])
        url = self.run_url_prefix() + "1"
        self.assertEqual([(row["state"], row["target_url"]) for row in self.published()],
                         [("pending", url), ("success", url)])
        # Attempt 2 cannot read the run list. The head's status is attempt 1's success, under the run
        # URL both attempts share, or cannot be read: either way the success is withdrawn.
        (self.top / "runs.json").write_text("{", encoding="utf-8")
        success = json.dumps({"total_count": 1, "statuses": [
            {"context": "framework-trusted-verify", "state": "success", "target_url": url}]})
        for name, status in (("earlier success", success), ("unreadable status", "{"),
                             ("incomplete status list", success.replace('"total_count": 1', '"total_count": 2'))):
            with self.subTest(name):
                (self.top / "status.json").write_text(status, encoding="utf-8")
                self.posts.unlink(missing_ok=True)
                second = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                                        env=dict(self.environment(self.new_main), GITHUB_RUN_ATTEMPT="2"),
                                        capture_output=True, text=True, timeout=300)
                self.assertNotEqual(second.returncode, 0)
                self.assertEqual([(row["state"], row["description"], row["target_url"]) for row in self.published()],
                                 [("failure", "Ownership not confirmed; earlier results withdrawn, rerun the newest run",
                                   url)])
        # Control: a head whose status is not a success gets nothing from an unconfirmed run.
        (self.top / "status.json").write_text(success.replace('"success"', '"failure"'), encoding="utf-8")
        self.posts.unlink(missing_ok=True)
        third = subprocess.run(["bash", str(self.step)], cwd=Path(tempfile.mkdtemp(dir=self.top)),
                               env=dict(self.environment(self.new_main), GITHUB_RUN_ATTEMPT="3"),
                               capture_output=True, text=True, timeout=300)
        self.assertNotEqual(third.returncode, 0)
        self.assertEqual(self.published(), [])


class CarriedHeadBehaviourTests(unittest.TestCase):
    """The step's merge base, run for real: a head that merged main, one that did not, and the queue.

    Main B carries the judge. Main M then edits a rule path (a workflow), and
    adds a later rule to the judge that a change can only meet by merging M.
    Every run is given a stale payload base (B) in BASE_SHA, which the step
    must not read."""

    LATER_RULE = '''

_verify_framework_before_later_rule = verify_framework


def verify_framework(root, *args, **kwargs):
    errors, checks = _verify_framework_before_later_rule(root, *args, **kwargs)
    if not (Path(root) / "docs/later-rule.md").is_file():
        errors = errors + ["a later rule on main: docs/later-rule.md is missing"]
    return errors, checks
'''

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.top = Path(self.temporary.name)
        self.bin = self.top / "bin"
        self.bin.mkdir()
        self.posts = self.top / "posts.log"
        (self.bin / "curl").write_text(
            "#!/bin/bash\nfor a in \"$@\"; do case \"$prev\" in --data) printf '%s\\n' \"$a\" >> "
            f"{self.posts}; esac; case \"$a\" in */actions/workflows/*) cat {self.top}/runs.json;; */commits/*/status*) cat {self.top}/status.json 2>/dev/null || echo '{{\"total_count\": 0, \"statuses\": []}}';; esac; prev=\"$a\"; done\ncat > /dev/null\n",
            encoding="utf-8")
        (self.top / "runs.json").write_text(json.dumps({"total_count": 1, "workflow_runs": [{"id": 1, "created_at": "2026-11-13T05:00:00Z"}]}),
                                            encoding="utf-8")
        if not shutil.which("timeout"):
            (self.bin / "timeout").write_text("#!/bin/bash\nshift\nexec \"$@\"\n", encoding="utf-8")
        # The run-list retry pauses are recorded, not waited out.
        self.sleeps = self.top / "sleeps.log"
        (self.bin / "sleep").write_text(f"#!/bin/bash\nprintf '%s\\n' \"$*\" >> {self.sleeps}\n", encoding="utf-8")
        for shim in self.bin.iterdir():
            shim.chmod(0o755)
        body = re.search(r"run: \|\n((?:          .*\n|\n)+)", WORKFLOW.read_text(encoding="utf-8")).group(1)
        self.step = self.top / "step.sh"
        self.step.write_text("\n".join(line[10:] for line in body.splitlines()) + "\n", encoding="utf-8")

        work = self.top / "work-repo"
        work.mkdir()
        repo = Repository(work)
        self.repo = repo
        git(work, "checkout", "-q", "main")
        for tree in ("tools/provenance", "tools/mirror"):
            shutil.copytree(ROOT / tree, work / tree, ignore=copy_ignore(), dirs_exist_ok=True)
        repo.write("tools/mirror/rename_literal_exclusions.json", b"[]\n")
        self.main_b = commit_all(work, "main B, with the judge")
        repo.write(".github/workflows/pulp-observatory-watchdog.yml", b"name: a later workflow edit on main\n")
        repo.write("docs/later-rule.md", b"what the later rule asks for\n")
        verify = work / "tools/provenance/verify_extraction.py"
        verify.write_text(verify.read_text(encoding="utf-8") + self.LATER_RULE, encoding="utf-8")
        self.main_m = commit_all(work, "main M: a rule-path edit and a later rule")

        # A framework introduction branched from B, never synchronized with M.
        git(work, "checkout", "-q", "-b", "not-carried", self.main_b)
        repo.base = self.main_b
        repo.introduce_transfer()
        self.not_carried = commit_all(work, "the introduction, on B")
        # The same introduction after the steward carry merged M into it.
        git(work, "checkout", "-q", "-b", "carried", self.not_carried)
        git(work, "merge", "-q", "--no-ff", "--no-edit", self.main_m)
        self.carried = git(work, "rev-parse", "HEAD")
        # The queue's commit for the not-carried change: M, then the change.
        git(work, "checkout", "-q", "-b", "queue", self.main_m)
        git(work, "merge", "-q", "--no-ff", "--no-edit", self.not_carried)
        self.queue = git(work, "rev-parse", "HEAD")
        # A criss-cross: two merge bases between the head and the rules' commit.
        git(work, "checkout", "-q", "-b", "x", self.main_b)
        repo.write("docs/x.md", b"x\n")
        x = commit_all(work, "x")
        git(work, "checkout", "-q", "-b", "y", self.main_b)
        repo.write("docs/y.md", b"y\n")
        y = commit_all(work, "y")
        git(work, "merge", "-q", "--no-edit", x)
        self.criss_rules = git(work, "rev-parse", "HEAD")
        git(work, "checkout", "-q", "x")
        git(work, "merge", "-q", "--no-edit", y)
        self.criss_head = git(work, "rev-parse", "HEAD")
        # A head with no history in common with the rules.
        git(work, "checkout", "-q", "--orphan", "orphan")
        git(work, "rm", "-q", "-r", "-f", ".")
        repo.write("docs/orphan.md", b"no shared history\n")
        self.orphan = commit_all(work, "an unrelated root")

        self.server = self.top / "server"
        (self.server / "Generous-Corp").mkdir(parents=True)
        bare = self.server / "Generous-Corp/vellum.git"
        git(self.top, "init", "-q", "--bare", str(bare))
        git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")
        git(work, "push", "-q", str(bare), f"{self.main_m}:refs/heads/main", f"{self.criss_rules}:refs/heads/criss",
            f"{self.carried}:refs/pull/7/head", f"{self.not_carried}:refs/pull/8/head",
            f"{self.criss_head}:refs/pull/9/head", f"{self.orphan}:refs/pull/10/head",
            f"{self.queue}:refs/heads/gh-readonly-queue/main/pr-8")

    def run_step(self, *, head: str, trusted: str, pr: str = "", event: str = "pull_request_target",
                 step: Path | None = None) -> subprocess.CompletedProcess:
        if self.posts.exists():
            self.posts.unlink()
        runner_temp = Path(tempfile.mkdtemp(dir=self.top))
        work = Path(tempfile.mkdtemp(dir=self.top))
        env = dict(hermetic_git_env(), PATH=f"{self.bin}:{os.environ['PATH']}", GITHUB_TOKEN="token", GH_TOKEN="token",
                   EVENT_NAME=event, PR_NUMBER=pr, HEAD_SHA=head, TRUSTED_SHA=trusted,
                   # The stale payload base. The step must not read it.
                   BASE_SHA=self.main_b,
                   GITHUB_SERVER_URL=f"file://{self.server}", GITHUB_REPOSITORY="Generous-Corp/vellum",
                   GITHUB_RUN_ID="1", GITHUB_API_URL="https://api.invalid", RUNNER_TEMP=str(runner_temp))
        return subprocess.run(["bash", str(step or self.step)], cwd=work, env=env, capture_output=True, text=True,
                              timeout=600)

    def states(self) -> list[tuple[str, str]]:
        rows = [json.loads(line) for line in self.posts.read_text(encoding="utf-8").splitlines()] \
            if self.posts.exists() else []
        return [(row["state"], row["description"]) for row in rows]

    def judged_against(self, done: subprocess.CompletedProcess) -> str:
        found = re.search(r"judging (?:[0-9a-f]{64}|[0-9a-f]{40}) against merge base ((?:[0-9a-f]{64}|[0-9a-f]{40}))", done.stdout)
        return found.group(1) if found else ""

    def test_a_carried_head_is_judged_from_where_it_meets_main(self):
        # Control: the stale payload base would count M's rule edits as the
        # pull request's, which is the defect.
        stale = self.repo.root
        git(stale, "checkout", "-q", "carried")
        # The in-process judge sets VELLUM_GIT_BASE; it must not leak into later tests.
        with tempfile.TemporaryDirectory() as out, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()), mock.patch.dict(os.environ):
            output = Path(out) / "verdict.json"
            code = trusted.main(["--repo", str(stale), "--head", self.carried, "--base", self.main_b,
                                 "--dest-parent", out, "--output", str(output)])
            verdict = json.loads(output.read_text())
        self.assertEqual(code, 1)
        self.assertIn(".github/workflows/pulp-observatory-watchdog.yml", verdict["rule_files"])
        done = self.run_step(head=self.carried, trusted=self.main_m, pr="7")
        self.assertEqual(done.returncode, 0, done.stdout[-1500:] + done.stderr[-1500:])
        self.assertEqual(self.judged_against(done), self.main_m)
        self.assertEqual(self.states(), [("pending", "Judging with the base rules"),
                                         ("success", "Passed the base rules")])

    def test_a_head_that_never_merged_main_is_judged_from_its_branch_point(self):
        # Its own rules, the ones it branched from, pass it.
        done = self.run_step(head=self.not_carried, trusted=self.main_b, pr="8")
        self.assertEqual(done.returncode, 0, done.stdout[-1500:] + done.stderr[-1500:])
        self.assertEqual(self.judged_against(done), self.main_b)
        # Main's later rule refuses it until it merges main.
        done = self.run_step(head=self.not_carried, trusted=self.main_m, pr="8")
        self.assertEqual(done.returncode, 1, done.stdout[-1500:] + done.stderr[-1500:])
        self.assertEqual(self.judged_against(done), self.main_b)
        self.assertIn("a later rule on main: docs/later-rule.md is missing", done.stderr)
        self.assertEqual(self.states()[-1], ("failure", "Refused by the base rules"))

    def test_a_queue_entry_is_judged_against_the_queue_s_base(self):
        done = self.run_step(head=self.queue, trusted=self.main_m, event="merge_group")
        self.assertEqual(done.returncode, 0, done.stdout[-1500:] + done.stderr[-1500:])
        self.assertEqual(self.judged_against(done), self.main_m)
        self.assertEqual(self.states()[-1], ("success", "Passed the base rules"))

    def stacked_queue(self) -> tuple[str, str]:
        """Entry A, which main's rules refuse, then evidence-only entry B queued on A's group."""
        work = self.repo.root
        git(work, "checkout", "-q", "-b", "entry-a", self.queue)
        git(work, "rm", "-q", "docs/later-rule.md")
        group_a = commit_all(work, "entry A: the introduction without what main's later rule asks for")
        self.repo.write("docs/entry-b.md", b"an evidence-only entry\n")
        group_b = commit_all(work, "entry B")
        git(work, "push", "-q", str(self.server / "Generous-Corp/vellum.git"),
            f"{group_a}:refs/heads/gh-readonly-queue/main/pr-11", f"{group_b}:refs/heads/gh-readonly-queue/main/pr-12")
        return group_a, group_b

    def test_a_stacked_queue_entry_is_judged_with_main_s_rules_from_main_s_tip(self):
        group_a, group_b = self.stacked_queue()
        # The event names A's group as B's base; judged from there, B is a no-op.
        done = self.run_step(head=group_b, trusted=group_a, event="merge_group")
        self.assertEqual(done.returncode, 1, done.stdout[-1500:] + done.stderr[-1500:])
        self.assertEqual(self.judged_against(done), self.main_m)
        self.assertIn("a later rule on main: docs/later-rule.md is missing", done.stderr)
        self.assertEqual(self.states()[-1], ("failure", "Refused by the base rules"))
        # Control: once A is main's tip, the same head is judged from A and passes.
        bare = self.server / "Generous-Corp/vellum.git"
        git(self.repo.root, "push", "-q", "-f", str(bare), f"{group_a}:refs/heads/main")
        done = self.run_step(head=group_b, trusted=self.main_m, event="merge_group")
        self.assertEqual(done.returncode, 0, done.stdout[-1500:] + done.stderr[-1500:])
        self.assertEqual(self.judged_against(done), group_a)
        self.assertEqual(self.states()[-1], ("success", "Passed the base rules"))

    def test_a_queue_head_not_strictly_above_main_is_refused(self):
        group_a, group_b = self.stacked_queue()
        bare = self.server / "Generous-Corp/vellum.git"
        for case, tip in (("main is the head", group_b), ("main is beside the head", self.criss_rules)):
            with self.subTest(case=case):
                git(self.repo.root, "push", "-q", "-f", str(bare), f"{tip}:refs/heads/main")
                done = self.run_step(head=group_b, trusted=group_a, event="merge_group")
                self.assertEqual(done.returncode, 2, done.stdout[-1500:] + done.stderr[-1500:])
                self.assertEqual(self.states()[-1], ("failure", "Main's tip is not strictly below the queue commit"))

    def test_a_queue_run_without_main_judges_nothing(self):
        _, group_b = self.stacked_queue()
        git(self.server / "Generous-Corp/vellum.git", "update-ref", "-d", "refs/heads/main")
        done = self.run_step(head=group_b, trusted=self.main_m, event="merge_group")
        self.assertEqual(done.returncode, 2, done.stdout[-1500:] + done.stderr[-1500:])
        self.assertIn("no base branch tip to take the rules from", done.stderr)
        self.assertEqual(self.states(), [])

    def test_more_than_one_merge_base_is_refused(self):
        done = self.run_step(head=self.criss_head, trusted=self.criss_rules, pr="9")
        self.assertEqual(done.returncode, 2, done.stdout[-1500:] + done.stderr[-1500:])
        self.assertEqual(self.states(), [("pending", "Judging with the base rules"),
                                         ("failure", "The change has more than one merge base with the base rules")])

    def test_no_shared_history_is_refused(self):
        done = self.run_step(head=self.orphan, trusted=self.main_m, pr="10")
        self.assertEqual(done.returncode, 2, done.stdout[-1500:] + done.stderr[-1500:])
        self.assertEqual(self.states(), [("pending", "Judging with the base rules"),
                                         ("failure", "The change shares no history with the base rules")])


class NewestRunGuardTests(unittest.TestCase):
    """Only the newest run for a head may post the status."""

    @staticmethod
    def run_row(run_id, created_at):
        return {"id": run_id, "created_at": created_at}

    def test_the_newest_run_posts(self):
        runs = [self.run_row(10, "2026-11-13T05:00:00Z"), self.run_row(11, "2026-11-13T05:05:00Z")]
        self.assertEqual(trusted.newest_run_decision(runs, 11, 2), (True, 11))

    def test_an_older_rerun_does_not_post_and_names_the_owner(self):
        runs = [self.run_row(10, "2026-11-13T05:00:00Z"), self.run_row(11, "2026-11-13T05:05:00Z")]
        self.assertEqual(trusted.newest_run_decision(runs, 10, 2), (False, 11))
        self.assertEqual(trusted.newest_run_decision(runs, "10", 2), (False, 11))

    def test_equal_timestamps_are_ordered_by_run_id(self):
        runs = [self.run_row(12, "2026-11-13T05:00:00Z"), self.run_row(11, "2026-11-13T05:00:00Z")]
        self.assertEqual(trusted.newest_run_decision(runs, 12, 2), (True, 12))
        self.assertEqual(trusted.newest_run_decision(runs, 11, 2), (False, 12))

    def test_a_repeated_run_id_is_ambiguous(self):
        conflicting = [self.run_row(10, "2026-11-13T05:00:00Z"), self.run_row(10, "2026-11-13T06:00:00Z"),
                       self.run_row(11, "2026-11-13T05:30:00Z")]
        with self.assertRaisesRegex(trusted.InputError, "appears more than once"):
            trusted.newest_run_decision(conflicting, 11, 3)
        # The identical row twice is refused too: every repeated id is ambiguous.
        same = [self.run_row(10, "2026-11-13T05:00:00Z"), self.run_row(10, "2026-11-13T05:00:00Z"),
                self.run_row(11, "2026-11-13T05:00:00Z")]
        with self.assertRaisesRegex(trusted.InputError, "appears more than once"):
            trusted.newest_run_decision(same, 11, 3)
        distinct = [self.run_row(10, "2026-11-13T05:00:00Z"), self.run_row(11, "2026-11-13T05:00:00Z")]
        self.assertEqual(trusted.newest_run_decision(distinct, 11, 2), (True, 11))  # control

    def test_duplicate_ownership_fields_in_the_json_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            runs = Path(temporary, "runs.json")
            # Valid totals, so only the duplicate field can make these fail; the control passes.
            runs.write_text('{"total_count": 1, "workflow_runs": [{"id": 10, "created_at": "2026-11-13T05:00:00Z"}]}',
                            encoding="utf-8")
            self.assertEqual(trusted.main(["newest-run", "--runs-file", str(runs), "--run-id", "10"]), 0)
            for text in ('{"total_count": 1, "workflow_runs": [{"id": 10, "id": 11, "created_at": "2026-11-13T05:00:00Z"}]}',
                         '{"total_count": 1, "workflow_runs": [{"id": 10, "created_at": "2026-11-13T05:00:00Z", '
                         '"created_at": "2026-11-13T07:00:00Z"}]}',
                         '{"total_count": 1, "workflow_runs": [], "workflow_runs": [{"id": 10, "created_at": "2026-11-13T05:00:00Z"}]}',
                         '{"total_count": 1, "total_count": 1, "workflow_runs": [{"id": 10, "created_at": "2026-11-13T05:00:00Z"}]}'):
                runs.write_text(text, encoding="utf-8")
                with self.subTest(text=text), contextlib.redirect_stderr(io.StringIO()) as captured:
                    self.assertEqual(trusted.main(["newest-run", "--runs-file", str(runs), "--run-id", "10"]), 2)
                    self.assertIn("repeats the field", captured.getvalue())

    def test_run_ids_must_be_exact_positive_integers(self):
        stamp = "2026-11-13T05:00:00Z"
        for bad in (True, False, 0, -1, 10.0, 10.9, "10", None, [], {}):
            with self.subTest(api_id=bad), self.assertRaises(trusted.InputError):
                trusted.newest_run_decision([self.run_row(10, stamp), self.run_row(bad, stamp)], 10, 2)
        for bad in (True, False, 0, -1, 10.0, 10.9, "010", "+10", " 10", "10 ", None):
            with self.subTest(own_id=bad), self.assertRaises(trusted.InputError):
                trusted.newest_run_decision([self.run_row(10, stamp)], bad, 1)

    def test_run_timestamps_must_be_real_supported_strings(self):
        good = self.run_row(10, "2026-11-13T05:00:00Z")
        for bad in (None, True, 123, {}, [], "", "t", "9999", "2026-02-30T05:00:00Z",
                    "2026-11-13T25:00:00Z", "2026-11-13T05:60:00Z", "2026-11-13T05:00:60Z",
                    "2026-11-13T05:00:00", "2026-11-13", "2026-11-13T05:00:00+24:00",
                    "2026-11-13T05:00:00+00:60"):
            with self.subTest(stamp=bad), self.assertRaises(trusted.InputError):
                trusted.newest_run_decision([good, self.run_row(11, bad)], 10, 2)
        # Actions reports UTC seconds; an offset or a fraction is not accepted.
        for odd in ("2026-11-13T06:00:00+01:00", "2026-11-13T05:00:00.000001Z"):
            with self.subTest(stamp=odd), self.assertRaises(trusted.InputError):
                trusted.newest_run_decision([good, self.run_row(11, odd)], 11, 2)
        self.assertEqual(trusted.newest_run_decision([good, self.run_row(11, "2026-11-13T06:00:00Z")], 11, 2),
                         (True, 11))  # control

    def test_an_unreadable_list_fails_closed(self):
        good = [self.run_row(10, "2026-11-13T05:00:00Z")]
        self.assertEqual(trusted.newest_run_decision(good, 10, 1), (True, 10))  # control
        for bad in (None, [], "x", [{"id": "n/a", "created_at": "t"}], [{"created_at": "t"}], [self.run_row(9, "t")]):
            with self.subTest(runs=bad), self.assertRaises(trusted.InputError):
                trusted.newest_run_decision(bad, 10, 1)

    def test_untrustworthy_rows_are_refused(self):
        ok = self.run_row(10, "2026-11-13T05:00:00Z")
        self.assertEqual(trusted.newest_run_decision([ok], 10, 1), (True, 10))  # control
        bad_lists = {
            "bool id": [ok, self.run_row(True, "2026-11-13T05:05:00Z")],
            "float id": [ok, self.run_row(11.0, "2026-11-13T05:05:00Z")],
            "zero id": [ok, self.run_row(0, "2026-11-13T05:05:00Z")],
            "negative id": [ok, self.run_row(-3, "2026-11-13T05:05:00Z")],
            "text id": [ok, self.run_row("1e3", "2026-11-13T05:05:00Z")],
            "no zone": [ok, self.run_row(11, "2026-11-13T05:05:00")],
            "offset zone": [ok, self.run_row(11, "2026-11-13T05:05:00+00:00")],
            "garbage stamp": [ok, self.run_row(11, "zzzz")],
            "impossible date": [ok, self.run_row(11, "2026-13-45T05:05:00Z")],
            "stamp not text": [ok, self.run_row(11, 1789275900)],
            "conflicting duplicate": [ok, self.run_row(10, "2026-11-13T05:09:00Z")],
            # A stale run duplicated while the newer run (11) is omitted, count preserved.
            "identical duplicate hiding a newer run": [ok, self.run_row(10, "2026-11-13T05:00:00Z")],
            "non-object row": [ok, "x"],
        }
        for name, runs in bad_lists.items():
            with self.subTest(name), self.assertRaises(trusted.InputError):
                trusted.newest_run_decision(runs, 10, len(runs))

    def test_identical_duplicate_rows_are_refused(self):
        runs = [self.run_row(10, "2026-11-13T05:00:00Z"), self.run_row(10, "2026-11-13T05:00:00Z")]
        with self.assertRaises(trusted.InputError):
            trusted.newest_run_decision(runs, 10, 2)

    def test_an_incomplete_page_is_refused(self):
        older = self.run_row(10, "2026-11-13T05:00:00Z")
        self.assertEqual(trusted.newest_run_decision([older], 10, 1), (True, 10))  # control
        for total in (None, "2", True, -1):
            with self.subTest(total=total), self.assertRaises(trusted.InputError):
                trusted.newest_run_decision([older], 10, total)
        # The API says 2 runs exist but only the older one was fetched: it must not look newest.
        with self.assertRaises(trusted.InputError):
            trusted.newest_run_decision([older], 10, 2)
        # More rows than the API counted is just as inconsistent.
        for total in (0, 1):
            with self.subTest(total=total), self.assertRaises(trusted.InputError):
                trusted.newest_run_decision([older, self.run_row(11, "2026-11-13T05:05:00Z")], 11, total)

    def test_the_command_exit_codes(self):
        with tempfile.TemporaryDirectory() as temporary:
            runs = Path(temporary, "runs.json")
            runs.write_text(json.dumps({"total_count": 2, "workflow_runs": [self.run_row(10, "2026-11-13T05:00:00Z"),
                                                          self.run_row(11, "2026-11-13T05:05:00Z")]}), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(trusted.main(["newest-run", "--runs-file", str(runs), "--run-id", "10"]), 3)
            self.assertIn("run 11 is newer than run 10", out.getvalue())
            self.assertEqual(trusted.main(["newest-run", "--runs-file", str(runs), "--run-id", "11"]), 0)
            runs.write_text("not json", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(trusted.main(["newest-run", "--runs-file", str(runs), "--run-id", "11"]), 2)

    def test_an_incomplete_run_list_cannot_authorize_a_status_write(self):
        row = self.run_row(10, "2026-11-13T05:00:00Z")
        with tempfile.TemporaryDirectory() as temporary:
            runs = Path(temporary, "runs.json")
            runs.write_text(json.dumps({"total_count": 1, "workflow_runs": [row]}), encoding="utf-8")
            self.assertEqual(trusted.main(["newest-run", "--runs-file", str(runs), "--run-id", "10"]), 0)  # control
            for document in ({"workflow_runs": [row]}, {"total_count": "1", "workflow_runs": [row]},
                             {"total_count": True, "workflow_runs": [row]}, {"total_count": 0, "workflow_runs": [row]}):
                runs.write_text(json.dumps(document), encoding="utf-8")
                with self.subTest(document=document), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(trusted.main(["newest-run", "--runs-file", str(runs), "--run-id", "10"]), 2)
            # A page that reports more runs than it holds asks for the next page; it never authorizes a write.
            runs.write_text(json.dumps({"total_count": 2, "workflow_runs": [row]}), encoding="utf-8")
            self.assertEqual(trusted.main(["newest-run", "--runs-file", str(runs), "--run-id", "10"]), 4)

    def test_run_lists_spanning_pages_are_ranked_whole(self):
        old, new = self.run_row(10, "2026-11-13T05:00:00Z"), self.run_row(11, "2026-11-13T05:05:00Z")
        with tempfile.TemporaryDirectory() as temporary:
            first, second, empty = (Path(temporary, name) for name in ("1.json", "2.json", "3.json"))
            first.write_text(json.dumps({"total_count": 2, "workflow_runs": [old]}), encoding="utf-8")
            second.write_text(json.dumps({"total_count": 2, "workflow_runs": [new]}), encoding="utf-8")
            empty.write_text(json.dumps({"total_count": 2, "workflow_runs": []}), encoding="utf-8")
            def exit_of(*pages, run_id="10"):
                args = ["newest-run", "--run-id", run_id]
                for page in pages:
                    args += ["--runs-file", str(page)]
                with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                    return trusted.main(args)
            self.assertEqual(exit_of(first), 4)
            self.assertEqual(exit_of(first, second), 3)  # the newer run sits on page two
            self.assertEqual(exit_of(first, second, run_id="11"), 0)
            self.assertEqual(exit_of(first, empty), 2)  # a page that ends early cannot complete the list
            second.write_text(json.dumps({"total_count": 3, "workflow_runs": [new]}), encoding="utf-8")
            self.assertEqual(exit_of(first, second), 2)  # the total changed between pages
            second.write_text(json.dumps({"total_count": 2, "workflow_runs": [old]}), encoding="utf-8")
            self.assertEqual(exit_of(first, second), 2)  # overlapping pages repeat a run and hide the missing one


class NoLinksOnTheDefaultBranchTests(unittest.TestCase):
    def test_the_tree_holds_no_symlink_or_gitlink(self):
        # framework_trusted_verify.materialize() refuses any symlink (120000)
        # or gitlink (160000) anywhere in a pull request's tree, so one
        # landed here would fail every later pull request's required status.
        # Adding one is a deliberate decision: change the materializer first.
        listing = run_git(ROOT, "ls-tree", "-r", "HEAD").splitlines()
        self.assertGreater(len(listing), 100)  # control: the tree was read
        links = [line for line in listing if line.split(" ", 1)[0] in ("120000", "160000")]
        self.assertEqual(links, [], "a symlink or gitlink would be refused by framework_trusted_verify.materialize()")


class WorkflowFleetLintTests(unittest.TestCase):
    """Rules over every workflow: isolated verifier runs, and no status-writing PR lane."""

    def test_every_tools_verifier_runs_isolated(self):
        found = unisolated_invocations(WORKFLOWS)
        self.assertEqual(found, UNISOLATED_EXCEPTIONS)

    def test_the_isolation_lint_catches_each_spelling(self):
        for line in ("python3 tools/provenance/verify_extraction.py --x", "python tools/mirror/a.py",
                     "python3 -u tools/provenance/observatory.py verify", "python3 tools/agent_instructions/verify.py"):
            with self.subTest(line=line), tempfile.TemporaryDirectory() as temporary:
                Path(temporary, "w.yml").write_text(f"on:\n  push:\n\njobs:\n  a:\n    steps:\n"
                                                    f"      - run: |\n          {line}\n", encoding="utf-8")
                self.assertEqual(len(unisolated_invocations(Path(temporary))), 1)
        with tempfile.TemporaryDirectory() as temporary:
            Path(temporary, "w.yml").write_text("on:\n  push:\n\njobs:\n  a:\n    steps:\n"
                                                "      - run: python3 -I tools/provenance/a.py\n", encoding="utf-8")
            self.assertEqual(unisolated_invocations(Path(temporary)), set())

    def test_a_planted_standard_module_is_not_imported_under_the_ci_invocation(self):
        # -I drops the script's directory from sys.path, and scripts that need
        # their siblings append it after the standard library, so a planted
        # argparse.py or json.py beside them is never what they import.
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary) / "tools"
            shutil.copytree(ROOT / "tools/provenance", tools / "provenance",
                            ignore=copy_ignore())
            shutil.copytree(ROOT / "tools/mirror", tools / "mirror", ignore=copy_ignore())
            # collect_release_evidence.py also appends scripts/ for the counted-verdict parser.
            (Path(temporary) / "scripts").mkdir()
            shutil.copy2(ROOT / "scripts/counted_verdicts.py", Path(temporary) / "scripts/counted_verdicts.py")
            for name in ("argparse", "json"):
                for directory in (tools / "provenance", Path(temporary) / "scripts"):
                    (directory / f"{name}.py").write_text("raise SystemExit('SHADOWED')\n", encoding="utf-8")
            scripts = ("verify_extraction.py", "framework_trusted_verify.py", "observatory.py",
                       "collect_release_evidence.py", "receiver.py")
            for script in scripts:
                with self.subTest(script=script):
                    isolated = subprocess.run(["python3", "-I", str(tools / "provenance" / script), "--help"],
                                              capture_output=True, text=True, cwd=temporary)
                    self.assertNotIn("SHADOWED", isolated.stdout + isolated.stderr)
                    self.assertEqual(isolated.returncode, 0, isolated.stderr[-400:])
                    # The directory a script adds comes after the standard library,
                    # so a module it imports later cannot be shadowed either.
                    probe = ("import runpy, sys, sysconfig\n"
                             f"script = {str(tools / 'provenance' / script)!r}\n"
                             "sys.argv = [script, '--help']\n"
                             "try:\n    runpy.run_path(script, run_name='__main__')\nexcept SystemExit:\n    pass\n"
                             "import pathlib\nhere = str(pathlib.Path(script).resolve().parent)\n"
                             "import os\nreal = [os.path.realpath(p) for p in sys.path]\n"
                             "std = real.index(os.path.realpath(sysconfig.get_paths()['stdlib']))\n"
                             "mine = [i for i, p in enumerate(real) if p == os.path.realpath(here)]\n"
                             "print('ORDER-OK' if all(i > std for i in mine) else 'ORDER-BAD')\n")
                    order = subprocess.run(["python3", "-I", "-c", probe], capture_output=True, text=True, cwd=temporary)
                    self.assertIn("ORDER-OK", order.stdout, order.stdout[-300:] + order.stderr[-300:])
            # Control: without -I the plant is what the script imports.
            plain = subprocess.run(["python3", str(tools / "provenance" / "verify_extraction.py"), "--help"],
                                   capture_output=True, text=True, cwd=temporary)
            self.assertIn("SHADOWED", plain.stdout + plain.stderr)

if __name__ == "__main__":
    unittest.main()
