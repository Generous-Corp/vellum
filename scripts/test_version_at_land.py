#!/usr/bin/env python3
"""version_at_land.py proposes the next version only from shipped changes, and writes every surface."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import version_at_land as val  # noqa: E402
import check_release_policy as release_policy  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "tools/provenance"))
import git_test_environment  # noqa: E402,F401  (turns off git's background maintenance for this process)

# Fixture repositories must not read the developer's git configuration. A
# global tag.gpgsign, for one, turns every bare `git tag` into an annotated tag
# that needs a message; CI runners have no global configuration at all. Every
# git this process starts, in a fixture or in the code under test, inherits this.
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
CMAKE = "cmake_minimum_required(VERSION 3.24)\nproject(Vellum\n    VERSION {v}\n    LANGUAGES CXX)\n"
NO_RETIRED = {"schema": "vellum.retired-release-tags.v1", "tags": []}


class Repo:
    """A scratch repository shaped like Vellum's main: every change lands as a queue merge."""

    def __init__(self, case: unittest.TestCase, version: str = "0.1.10") -> None:
        temporary = tempfile.TemporaryDirectory()
        case.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tick = 0
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@t")
        self.write("CMakeLists.txt", CMAKE.format(v=version))
        self.write("foundation/src/core.cpp", "int x;\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "root")
        self.main = self.git("rev-parse", "HEAD")
        self.tags: dict[str, str] = {}

    def git(self, *args: str) -> str:
        self.tick += 1
        stamp = f"@{1790000000 + self.tick} +0000"
        environment = {**os.environ, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
        done = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, env=environment)
        if done.returncode:
            raise AssertionError(f"git {' '.join(args)} exited {done.returncode}: {done.stderr.strip()}")
        return done.stdout.strip()

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def land(self, title: str, files: dict[str, str], body: str = "", branch: str = "topic",
             identity: tuple[str, str] = ("t", "t@t"), extra_commits: int = 0, start: str | None = None,
             mode: str | None = None) -> str:
        """A pull request with one commit titled `title`, cut from `start` (main), landed by the queue's merge."""
        self.git("checkout", "-q", "--detach", start or self.main)
        for index in range(extra_commits):
            self.git("commit", "-q", "--allow-empty", "-m", f"chore: extra {index}")
        for path, text in files.items():
            self.write(path, text)
        self.git("add", "-A")
        if mode:
            (self.root / "CMakeLists.txt").chmod(0o755 if mode == "+x" else 0o644)
            self.git("update-index", f"--chmod={mode}", "CMakeLists.txt")
        name, email = identity
        self.git("-c", f"user.name={name}", "-c", f"user.email={email}", "commit", "-q", "--allow-empty", "-m",
                 title + ("\n\n" + body if body else ""))
        head = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "--detach", self.main)
        number = self.tick
        self.git("merge", "-q", "--no-ff", "-m",
                 f"Merge pull request #{number} from Generous-Corp/{branch}\n\n{title}", head)
        self.main = self.git("rev-parse", "HEAD")
        return self.main

    def bot_bump(self, version: str, extra: dict[str, str] | None = None, **overrides) -> str:
        """The version-at-land pull request: the bot's one commit rewriting CMakeLists.txt, merged."""
        exact = val.rewrite(lambda path: val.blob(self.root, overrides.get("start") or self.main, path), version)
        files = {path: data.decode() for path, data in exact.items()}
        files.update(extra or {})
        options = dict(body=val.BOT_TRAILER, branch=val.BUMP_BRANCH, identity=(val.BOT_NAME, val.BOT_EMAIL))
        options.update(overrides)
        return self.land(f"chore(release): bump version to {version}", files, **options)

    def tag(self, name: str) -> None:
        self.tags[name] = self.main

    def plan(self, retired: dict = NO_RETIRED) -> val.Plan:
        return val.plan(self.root, self.main, self.tags, retired)


class Paths(unittest.TestCase):
    def test_shipped_paths_count_and_the_rest_do_not(self) -> None:
        for path in ("CMakeLists.txt", "foundation/src/core.cpp", "cli/vellum_cli.py", "mirror/core/x.hpp",
                     "scripts/install.sh", "provenance/renderer-attestation.json", "packages/vellum-ui/index.js",
                     "LICENSE.md", "tools/mirror/VellumMirror.cmake", "gpu-runtime/renderer-lock.json"):
            with self.subTest(path=path):
                self.assertTrue(val.ships(path))
        for path in ("cli/tests/test_cli.py", "web/tests/a.mjs", ".github/workflows/release-tag.yml",
                     "docs/ci/releasing.md", "provenance/pulp-observatory/cursor.json", "scripts/release_request.py",
                     "scripts/test_version_at_land.py", "README.md", "CMakeLists.txt.bak", "tools/provenance/x.py"):
            with self.subTest(path=path):
                self.assertFalse(val.ships(path))


class Levels(unittest.TestCase):
    def test_conventional_titles_under_the_0x_rule(self) -> None:
        cases = {
            "fix: a": "patch", "feat: a": "patch", "feat(ui): a": "patch", "refactor: a": "patch",
            "feat!: a": "minor", "fix(core)!: a": "minor", "no prefix at all": "patch",
        }
        for title, level in cases.items():
            with self.subTest(title=title):
                self.assertEqual(val.semantic_level([title], major=0), level)
        self.assertEqual(val.semantic_level(["fix: a\n\nBREAKING CHANGE: the API moved"], major=0), "minor")

    def test_conventional_titles_from_1_0(self) -> None:
        self.assertEqual(val.semantic_level(["fix: a"], major=1), "patch")
        self.assertEqual(val.semantic_level(["feat: a"], major=1), "minor")
        self.assertEqual(val.semantic_level(["feat!: a"], major=1), "major")

    def test_a_queue_merge_is_read_by_its_pull_request_title(self) -> None:
        merge = "Merge pull request #12 from Generous-Corp/x\n\nfeat!: replace the scene API"
        self.assertEqual(val.semantic_level([merge], major=1), "major")
        # The merge subject itself is not a conventional title.
        self.assertEqual(val.semantic_level(["Merge pull request #12 from Generous-Corp/x"], major=1), "patch")

    def test_trailers_set_or_skip_the_level(self) -> None:
        self.assertEqual(val.explicit_level(["fix: a\n\nVersion-Bump: vellum=minor"]), ("minor", False))
        self.assertEqual(val.explicit_level(['fix: a\n\nVersion-Bump: skip reason="docs only"']), (None, True))
        self.assertEqual(val.explicit_level(["a\n\nVersion-Bump: skip", "b\n\nVersion-Bump: vellum=patch"]),
                         ("patch", True))
        self.assertEqual(val.explicit_level(["a\n\nVersion-Bump: vellum=patch", "b\n\nVersion-Bump: vellum=major"]),
                         ("major", False))
        self.assertEqual(val.explicit_level(["fix: no trailer"]), (None, False))

    def test_only_the_trailer_block_counts(self) -> None:
        # A body line that quotes the syntax is prose, not a trailer.
        quoted = ("docs: explain trailers\n\nWrite `Version-Bump: vellum=major` to ask for a major.\n"
                  "Version-Bump: vellum=major\nis what the line looks like.\n")
        self.assertEqual(val.explicit_level([quoted]), (None, False))
        trailer = "fix: a\n\nThe body.\n\nVersion-Bump: vellum=minor\nCo-Authored-By: x <x@x>\n"
        self.assertEqual(val.explicit_level([trailer]), ("minor", False))

    def test_a_version_bump_line_outside_the_trailer_block_warns(self) -> None:
        for message in ("fix: x\nVersion-Bump: vellum=minor\n",
                        "fix: x\n\nA body line.\nVersion-Bump: vellum=minor\n"):
            with self.subTest(message=message):
                val.WARNINGS.clear()
                self.assertEqual(val.explicit_level([message]), (None, False))
                self.assertEqual(len(val.WARNINGS), 1)
                self.assertIn("outside the trailer block", val.WARNINGS[0])
        val.WARNINGS.clear()
        self.assertEqual(val.explicit_level(["fix: x\n\nVersion-Bump: vellum=minor\n"]), ("minor", False))
        self.assertEqual(val.WARNINGS, [])

    def test_an_explicit_major_is_minor_under_0x(self) -> None:
        # 1.0.0 is never proposed automatically.
        self.assertEqual(val.explicit_level(["a\n\nVersion-Bump: vellum=major"], major=0), ("minor", False))
        self.assertEqual(val.explicit_level(["a\n\nVersion-Bump: vellum=major"], major=1), ("major", False))
        repo = Repo(self)
        repo.tag("v0.1.10")
        repo.land("fix: a", {"runtime/s.cpp": "s\n"}, body="Version-Bump: vellum=major")
        self.assertEqual(repo.plan().version, "0.2.0")

    def test_an_unreadable_trailer_is_skipped_with_a_warning(self) -> None:
        # Must-pass: one bad line never stops every later plan. Must-fail: it is
        # still named, and it never counts as a level or a skip.
        for value in ("vellum=huge", "vellum = minor", "skip because", "Vellum=patch"):
            with self.subTest(value=value):
                val.WARNINGS.clear()
                self.assertEqual(val.explicit_level([f"fix: a\n\nVersion-Bump: {value}"]), (None, False))
                self.assertEqual(len(val.WARNINGS), 1)
                self.assertIn("unreadable trailer", val.WARNINGS[0])
        # Another project's key is not Vellum's and is ignored without a warning.
        val.WARNINGS.clear()
        self.assertEqual(val.explicit_level(["fix: a\n\nVersion-Bump: sdk=patch"]), (None, False))
        self.assertEqual(val.WARNINGS, [])
        repo = Repo(self)
        repo.tag("v0.1.10")
        repo.land("fix: a", {"runtime/s.cpp": "s\n"}, body="Version-Bump: vellum=huge")
        self.assertEqual(repo.plan().version, "0.1.11")
        self.assertEqual(len(val.lint(repo.root, f"{repo.tags['v0.1.10']}..{repo.main}")), 1)
        self.assertEqual(val.lint(repo.root, f"{repo.tags['v0.1.10']}..{repo.tags['v0.1.10']}"), [])


class Plans(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Repo(self)
        self.repo.tag("v0.1.10")

    def test_nothing_shipped_proposes_nothing(self) -> None:
        self.repo.land("docs: explain", {"docs/x.md": "x\n"})
        self.repo.land("ci: tune", {".github/workflows/x.yml": "on: push\n"})
        self.repo.land("chore(provenance): coalesce Pulp observatory evidence",
                       {"provenance/pulp-observatory/cursor.json": "{}\n"})
        self.repo.land("fix: a test-only fix", {"cli/tests/test_x.py": "pass\n"})
        result = self.repo.plan()
        self.assertEqual((result.action, result.version, result.since), ("none", "", "v0.1.10"))
        self.assertEqual(len(result.changes), 4)

    def test_a_shipped_change_proposes_the_next_patch(self) -> None:
        self.repo.land("docs: explain", {"docs/x.md": "x\n"})
        self.repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"})
        result = self.repo.plan()
        self.assertEqual((result.action, result.version, result.level), ("bump", "0.1.11", "patch"))
        self.repo.land("feat: add a widget", {"components/w.cpp": "w\n"})
        self.assertEqual(self.repo.plan().version, "0.1.11")
        self.repo.land("feat!: replace the scene API", {"runtime/s.cpp": "s\n"})
        result = self.repo.plan()
        self.assertEqual((result.version, result.level), ("0.2.0", "minor"))

    def test_only_changes_after_the_newest_tag_count(self) -> None:
        self.repo.land("feat!: an old break", {"runtime/s.cpp": "s\n"})
        self.repo.land("chore(release): bump version to 0.2.0", {"CMakeLists.txt": CMAKE.format(v="0.2.0")},
                       body=val.BOT_TRAILER)
        self.repo.tag("v0.2.0")
        self.assertEqual(self.repo.plan().action, "none")
        self.repo.land("fix: after the release", {"runtime/s.cpp": "t\n"})
        result = self.repo.plan()
        self.assertEqual((result.version, result.since), ("0.2.1", "v0.2.0"))

    def test_a_retired_version_is_never_proposed(self) -> None:
        self.repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"})
        retired = {**NO_RETIRED, "tags": [{"tag": "v0.1.11"}, {"tag": "v0.1.12"}]}
        self.assertEqual(self.repo.plan(retired).version, "0.1.13")
        # Retired names count as used even when they are higher than any tag.
        self.assertEqual(self.repo.plan({**NO_RETIRED, "tags": [{"tag": "v0.3.4"}]}).version, "0.3.5")

    def test_a_main_behind_its_newest_tag_counts_from_the_tag(self) -> None:
        repo = Repo(self, version="0.1.9")
        repo.tag("v0.1.10")
        repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"})
        self.assertEqual(repo.plan().version, "0.1.11")

    def test_trailers_override_the_heuristic(self) -> None:
        self.repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"},
                       body='Version-Bump: skip reason="no user-visible change"')
        self.assertEqual(self.repo.plan().action, "none")
        self.repo.land("ci: a workflow-only change", {".github/workflows/x.yml": "x\n"},
                       body="Version-Bump: vellum=minor")
        self.assertEqual(self.repo.plan().version, "0.2.0")

    def test_the_bump_itself_is_never_counted(self) -> None:
        # A bump branch that also ships an edit still counts as nothing: the
        # trailer marks the bot's own commit.
        self.repo.land("chore(release): bump version to 0.1.11",
                       {"CMakeLists.txt": CMAKE.format(v="0.1.10") + "# touched\n"}, body=val.BOT_TRAILER)
        self.assertEqual(self.repo.plan().action, "none")

    def test_without_a_reachable_tag_it_refuses(self) -> None:
        with self.assertRaisesRegex(val.VersionError, "no release tag exists"):
            val.plan(self.repo.root, self.repo.main, {}, NO_RETIRED)
        # A tag off main's history, or one whose commit is not in the clone, refuses too.
        self.repo.git("checkout", "-q", "--detach", self.repo.main)
        self.repo.git("commit", "-q", "--allow-empty", "-m", "side")
        side = self.repo.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(val.VersionError, "is an ancestor"):
            val.plan(self.repo.root, self.repo.main, {"v0.1.10": side}, NO_RETIRED)
        with self.assertRaisesRegex(val.VersionError, "cannot compare"):
            val.plan(self.repo.root, self.repo.main, {"v0.1.10": "f" * 40}, NO_RETIRED)


class VersionLanding(unittest.TestCase):
    def test_shallow_boundary_does_not_prove_parent_absence(self) -> None:
        repo = Repo(self)
        repo.land("release: 0.1.11", {"CMakeLists.txt": CMAKE.format(v="0.1.11")})
        landing = repo.land("release: 0.1.12", {"CMakeLists.txt": CMAKE.format(v="0.1.12")})
        tip = repo.land("docs: comment", {"CMakeLists.txt": CMAKE.format(v="0.1.12") + "# comment\n"})
        self.assertEqual(val.version_landing(repo.root, tip), landing)
        shallow = Path(self.enterContext(tempfile.TemporaryDirectory())) / "shallow"
        subprocess.run(["git", "clone", "-q", "--depth=1", repo.root.as_uri(), str(shallow)],
                       capture_output=True, check=True)
        with self.assertRaisesRegex(val.VersionError, "history is incomplete"):
            val.version_landing(shallow, tip)

    def test_batch_failure_is_a_version_error(self) -> None:
        repo = Repo(self)
        tip = repo.land("release: 0.1.11", {"CMakeLists.txt": CMAKE.format(v="0.1.11")})
        real = subprocess.run

        def fail_batch(command, **kwargs):
            if "--batch-check=%(objectname) %(objecttype) %(rest)" in command:
                return subprocess.CompletedProcess(command, 128, "", "fatal: unreadable")
            return real(command, **kwargs)

        with mock.patch.object(subprocess, "run", side_effect=fail_batch):
            with self.assertRaisesRegex(val.VersionError, "batch-check failed"):
                val.version_landing(repo.root, tip)

    def test_first_parent_batch_reads_requests_from_a_file(self) -> None:
        repo = Repo(self)
        initial = repo.main
        bumped = CMAKE.format(v="0.1.11")
        landing = repo.land("release: 0.1.11", {"CMakeLists.txt": bumped})
        tip = repo.land("build: edit project comment", {"CMakeLists.txt": bumped + "# project\n"})
        specs = [f"{commit}{suffix}:CMakeLists.txt" for commit in (tip, landing, initial) for suffix in ("", "^1")]
        expected = "".join(f"{spec} {row}\n" for row, spec in enumerate(specs)).encode("ascii")
        batch = ["git", "-C", str(repo.root), "cat-file", "--batch-check=%(objectname) %(objecttype) %(rest)"]
        run_git = subprocess.run

        def inspect_batch(command, **kwargs):
            if command == batch:
                self.assertIsNone(kwargs.get("input"), "batch requests must use file-backed stdin")
                source = kwargs["stdin"]
                self.assertTrue(stat.S_ISREG(os.fstat(source.fileno()).st_mode))
                self.assertEqual(source.tell(), 0)
                self.assertEqual(source.read(), expected)
                source.seek(0)
            return run_git(command, **kwargs, timeout=30)

        with mock.patch.object(val.subprocess, "run", side_effect=inspect_batch) as run:
            self.assertEqual(val.version_landing(repo.root, tip), landing)
        self.assertEqual(sum(call.args[0] == batch for call in run.call_args_list), 1)

    def test_a_mode_only_change_after_the_bump_still_finds_the_bump(self) -> None:
        repo = Repo(self)
        landing = repo.land("release: 0.1.11", {"CMakeLists.txt": CMAKE.format(v="0.1.11")})
        os.chmod(repo.root / "CMakeLists.txt", 0o755)
        repo.git("add", "-A")
        repo.git("commit", "-q", "-m", "build: mark CMakeLists executable")
        tip = repo.git("rev-parse", "HEAD")
        self.assertEqual(val.version_landing(repo.root, tip), landing)

    def test_an_unreadable_present_object_is_an_error_not_no_version(self) -> None:
        repo = Repo(self)
        landing = repo.land("release: 0.1.11", {"CMakeLists.txt": CMAKE.format(v="0.1.11")})
        # A comment-only edit: the blob changes, the version does not.
        tip = repo.land("chore: comment", {"CMakeLists.txt": CMAKE.format(v="0.1.11") + "# note\n"})
        self.assertEqual(val.version_landing(repo.root, tip), landing)  # control
        run_git = subprocess.run
        parents = {repo.git("rev-parse", f"{tip}:CMakeLists.txt"), repo.git("rev-parse", f"{tip}^1:CMakeLists.txt")}

        def failing(unreadable):
            def run(command, **kwargs):
                if "cat-file" in command and "blob" in command and command[-1] in unreadable:
                    return subprocess.CompletedProcess(command, 128, b"", b"fatal: unreadable")
                return run_git(command, **kwargs)
            return run

        for name, unreadable in {"parent": {repo.git("rev-parse", f"{tip}^1:CMakeLists.txt")},
                                 "both": parents}.items():
            with self.subTest(name), mock.patch.object(subprocess, "run", side_effect=failing(unreadable)):
                with self.assertRaises(val.VersionError):
                    val.version_landing(repo.root, tip)

    def test_an_older_non_file_entry_does_not_block_a_newer_bump(self) -> None:
        repo = Repo(self)
        (repo.root / "CMakeLists.txt").unlink(missing_ok=True)
        (repo.root / "CMakeLists.txt").mkdir()
        (repo.root / "CMakeLists.txt/old.txt").write_text("a directory once\n", encoding="utf-8")
        repo.git("add", "-A")
        repo.git("commit", "-q", "-m", "an old layout")
        repo.git("rm", "-q", "-r", "CMakeLists.txt")
        repo.git("commit", "-q", "-m", "drop the old layout")
        repo.main = repo.git("rev-parse", "HEAD")
        self.assertEqual(repo.git("cat-file", "-t", f"{repo.main}^:CMakeLists.txt"), "tree")  # control: a directory once
        landing = repo.land("release: 0.1.11", {"CMakeLists.txt": CMAKE.format(v="0.1.11")})
        tip = repo.land("fix: unrelated", {"foundation/src/core.cpp": "int z;\n"})
        self.assertEqual(val.version_landing(repo.root, tip), landing)

    def test_a_read_whose_bytes_do_not_hash_to_the_object_is_refused(self) -> None:
        repo = Repo(self)
        landing = repo.land("release: 0.1.11", {"CMakeLists.txt": CMAKE.format(v="0.1.11")})
        tip = repo.land("chore: comment", {"CMakeLists.txt": CMAKE.format(v="0.1.11") + "# note\n"})
        self.assertEqual(val.version_landing(repo.root, tip), landing)  # control
        run_git = subprocess.run
        current = repo.git("rev-parse", f"{tip}:CMakeLists.txt")
        # The read succeeds, but its bytes are another version's: they do not hash to the ID asked for.
        substituted = CMAKE.format(v="0.2.0").encode()

        def substituting(command, **kwargs):
            if "cat-file" in command and "blob" in command and command[-1] == current:
                return subprocess.CompletedProcess(command, 0, substituted, b"")
            return run_git(command, **kwargs)

        with mock.patch.object(subprocess, "run", side_effect=substituting):
            with self.assertRaisesRegex(val.VersionError, "do not hash to it"):
                val.version_landing(repo.root, tip)

    def test_a_batch_that_substitutes_other_existing_blobs_is_refused(self) -> None:
        repo = Repo(self)
        older = repo.land("release: 0.1.11", {"CMakeLists.txt": CMAKE.format(v="0.1.11")})
        newest = repo.land("release: 0.1.12", {"CMakeLists.txt": CMAKE.format(v="0.1.12")})
        tip = repo.land("fix: unrelated", {"foundation/src/core.cpp": "int y;\n"})
        self.assertEqual(val.version_landing(repo.root, tip), newest)  # control
        real = repo.root / "CMakeLists.txt"
        bump = repo.git("rev-parse", f"{newest}:CMakeLists.txt")
        # An existing blob that declares the older version, standing in for the newest bump's file.
        stand_in = subprocess.run(["git", "-C", str(repo.root), "hash-object", "-w", "--stdin"], check=True,
                                  input=(CMAKE.format(v="0.1.11") + "# stand-in\n").encode(), capture_output=True,
                                  ).stdout.decode().strip()
        run_git = subprocess.run

        def run(command, **kwargs):
            result = run_git(command, **kwargs)
            if any("--batch-check" in part for part in command):
                # Every row keeps its number, its first-parent continuity and its equal/unequal transitions.
                result.stdout = result.stdout.replace(bump, stand_in)
            return result

        with mock.patch.object(val.subprocess, "run", side_effect=run):
            with self.assertRaisesRegex(val.VersionError, "different .* objects than its history"):
                val.version_landing(repo.root, tip)
        self.assertNotEqual(older, newest)
        self.assertTrue(real.exists())

    def test_inconsistent_batch_cannot_select_an_older_bump(self) -> None:
        repo = Repo(self)
        older = repo.land("release: 0.1.11", {"CMakeLists.txt": CMAKE.format(v="0.1.11")})
        newest = repo.land("release: 0.1.12", {"CMakeLists.txt": CMAKE.format(v="0.1.12")})
        tip = repo.land("fix: unrelated", {"foundation/src/core.cpp": "int y;\n"})
        self.assertEqual(val.version_landing(repo.root, tip), newest)  # control
        run_git = subprocess.run
        chain = repo.git("rev-list", "--first-parent", tip).split()

        def answer_with(rewrite):
            def run(command, **kwargs):
                result = run_git(command, **kwargs)
                if any("--batch-check" in part for part in command):
                    result.stdout = rewrite(result.stdout.splitlines())
                return result
            return run

        def forge(lines, rows, oid):
            # Replace only the object ID, keeping each row's number so the echo still matches.
            for row in rows:
                lines[row] = f"{oid} blob {row}"
            return "\n".join(lines) + "\n"

        def hide_the_newest_bump(lines):
            # Valid-looking rows, but the newest bump's file is reported unchanged from its parent.
            index = 2 * chain.index(newest)
            return forge(lines, [index + 1], lines[index].split()[0])

        def both_rows_wrong(lines):
            # A forgery that keeps row numbers and first-parent continuity: every row below the tip
            # reports the newest bump's blob, so no skipped commit looks changed.
            index = 2 * chain.index(newest)
            return forge(lines, range(index, len(lines) - 1), lines[index].split()[0])

        def wrong_object_type(lines):
            lines[0] = lines[0].replace(" blob ", " tree ")
            return "\n".join(lines) + "\n"

        def swapped_rows(lines):
            lines[0], lines[1] = lines[1], lines[0]
            return "\n".join(lines) + "\n"

        for name, rewrite, message in (
                ("hidden bump", hide_the_newest_bump, "continuity"),
                ("both rows wrong", both_rows_wrong, "disagree with its history"),
                ("truncated final row", lambda lines: "\n".join(lines), "different number of objects"),
                ("wrong type", wrong_object_type, "not a file"),
                ("rows from the wrong request", swapped_rows, "unexpected line")):
            with self.subTest(name), mock.patch.object(val.subprocess, "run", side_effect=answer_with(rewrite)):
                with self.assertRaisesRegex(val.VersionError, message):
                    val.version_landing(repo.root, tip)
        self.assertNotEqual(older, newest)


class Apply(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for relative in val.VERSION_SURFACES:
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"version 0.1.10; not 0.1.100, 10.1.10 or 0.1.10.5\n")
        (self.root / "CMakeLists.txt").write_text(CMAKE.format(v="0.1.10"))
        (self.root / "scripts/install.sh").write_text(
            '  "framework_version": "0.1.10",\n'
            '  "cli_version": "0.1.10",\n'
            '    0.1.7|0.1.10) exit 2 ;;\n'
        )
        (self.root / "scripts/install_core.py").write_text("core\n")
        (self.root / val.INSTALLER_SUMS).write_text(f"{'0' * 64}  install_core.py\n{'0' * 64}  install.sh\n")

    def snapshot(self) -> dict[str, str]:
        return {str(p.relative_to(self.root)): p.read_text() for p in self.root.rglob("*") if p.is_file()}

    def test_every_surface_moves_and_the_installer_sums_follow(self) -> None:
        written = val.apply(self.root, "0.1.11")
        self.assertEqual(written, [*val.VERSION_SURFACES, val.INSTALLER_SUMS])
        self.assertEqual(val.project_version((self.root / "CMakeLists.txt").read_text()), "0.1.11")
        self.assertEqual((self.root / "README.md").read_text(),
                         "version 0.1.11; not 0.1.100, 10.1.10 or 0.1.10.5\n")
        expected = (f"{hashlib.sha256(b'core' + bytes([10])).hexdigest()}  install_core.py\n"
                    f"{hashlib.sha256((self.root / 'scripts/install.sh').read_bytes()).hexdigest()}  install.sh\n")
        self.assertEqual((self.root / val.INSTALLER_SUMS).read_text(), expected)

    def test_installer_bump_preserves_the_retired_version(self) -> None:
        val.apply(self.root, "0.1.11")
        self.assertEqual(
            (self.root / "scripts/install.sh").read_text(),
            '  "framework_version": "0.1.11",\n'
            '  "cli_version": "0.1.11",\n'
            '    0.1.7|0.1.10) exit 2 ;;\n',
        )

    def test_files_outside_the_surfaces_are_never_rewritten(self) -> None:
        other = self.root / "docs/history.md"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text("v0.1.10 shipped the Phase 4 promotion.\n")
        val.apply(self.root, "0.1.11")
        self.assertEqual(other.read_text(), "v0.1.10 shipped the Phase 4 promotion.\n")

    def test_a_surface_without_the_version_refuses_and_writes_nothing(self) -> None:
        (self.root / "docs/cli/contract.md").write_text("no version here\n")
        before = self.snapshot()
        with self.assertRaisesRegex(val.VersionError, "docs/cli/contract.md does not state the current version"):
            val.apply(self.root, "0.1.11")
        self.assertEqual(self.snapshot(), before)

    def test_only_a_newer_version_is_written(self) -> None:
        for version in ("0.1.10", "0.1.9", "0.1", "v0.1.11"):
            with self.subTest(version=version), self.assertRaises(val.VersionError):
                val.apply(self.root, version)


class Repository(unittest.TestCase):
    def test_every_version_surface_states_the_current_version(self) -> None:
        # The surfaces apply rewrites must all name main's version today, or
        # the next bump refuses; this says so at the change that broke it.
        current = val.project_version((ROOT / "CMakeLists.txt").read_text())
        for relative in val.VERSION_SURFACES:
            with self.subTest(surface=relative):
                text = (ROOT / relative).read_text(encoding="utf-8")
                self.assertRegex(text, val.TOKEN.format(current.replace(".", r"\.")))

    def test_a_bump_of_the_repository_surfaces_applies(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        sums = (ROOT / val.INSTALLER_SUMS).read_text().split()
        for relative in {*val.VERSION_SURFACES, val.INSTALLER_SUMS, "scripts/install_core.py",
                         *(f"scripts/{name}" for name in sums[1::2])}:
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, root / relative)
        current = val.parse_version(val.project_version((ROOT / "CMakeLists.txt").read_text()))
        new = val.render(val.bumped(current, "patch"))
        val.apply(root, new)
        result = subprocess.run(["shasum", "-a", "256", "-c", "INSTALLER_SHA256SUMS"], cwd=root / "scripts",
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_apply_refuses_a_surface_behind_a_linked_directory(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        top = Path(temporary.name)
        root, outside = top / "checkout", top / "outside"
        outside.mkdir()
        sums = (ROOT / val.INSTALLER_SUMS).read_text().split()
        needed = {*val.VERSION_SURFACES, val.INSTALLER_SUMS, "scripts/install_core.py",
                  *(f"scripts/{name}" for name in sums[1::2])}
        parent = Path(val.INSTALLER_SUMS).parts[0]
        self.assertGreater(len(Path(val.INSTALLER_SUMS).parts), 1)  # control: the sums sit behind a directory
        for relative in needed:
            target = (outside if relative.split("/")[0] == parent else root) / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, target)
        root.mkdir(exist_ok=True)
        os.symlink(outside / parent, root / parent)
        before = {path: path.read_bytes() for path in outside.rglob("*") if path.is_file()}
        current = val.parse_version(val.project_version((ROOT / "CMakeLists.txt").read_text()))
        with self.assertRaisesRegex(val.VersionError, "symbolic link"):
            val.apply(root, val.render(val.bumped(current, "patch")))
        self.assertEqual(before, {path: path.read_bytes() for path in outside.rglob("*") if path.is_file()})


class Workflow(unittest.TestCase):
    """version-at-land.yml plans with no write token and pushes with one, in separate jobs."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.text = (ROOT / ".github/workflows/version-at-land.yml").read_text()
        _, _, jobs = cls.text.partition("\njobs:\n")
        cls.plan_job, _, cls.push_job = jobs.partition("\n  push:\n")

    def step(self, job: str, title: str) -> str:
        start = job.index(f"- name: {title}")
        following = job.find("\n      - name:", start + 1)
        return job[start:following if following != -1 else None]

    def test_only_main_is_counted_and_nothing_is_tagged(self) -> None:
        self.assertIn("on:\n  push:\n    branches: [main]\n", self.text)
        self.assertNotIn("pull_request", self.text.split("\njobs:\n")[0])
        self.assertNotIn("git tag", self.text)
        # Only the push job names an environment: the main-only `app-key`, which
        # holds the App key. Neither job may name `release`.
        self.assertEqual(self.text.count("environment:"), 1)
        self.assertIn("\n    environment: app-key\n", self.push_job)
        self.assertNotIn("environment:", self.plan_job)
        self.assertIn("permissions:\n  contents: read\n  actions: read\n  pull-requests: read\n", self.text)
        self.assertIn(f"BUMP_BRANCH: {val.BUMP_BRANCH}\n", self.text)

    def test_the_plan_job_holds_no_secret_and_the_push_job_runs_no_python(self) -> None:
        self.assertNotIn("secrets.", self.plan_job)
        self.assertNotIn("outputs.token", self.plan_job)
        self.assertNotIn("python", self.push_job)
        self.assertIn("needs: plan", self.push_job)
        self.assertIn("ref: ${{ needs.plan.outputs.main }}", self.push_job)
        order = [self.push_job.index(f"- name: {name}") for name in (
            "Check out the planned main commit", "Fetch the planned bump", "Apply the planned bump",
            "Mint the bump token", "Push the bump branch and open its pull request")]
        self.assertEqual(order, sorted(order))
        apply = self.step(self.push_job, "Apply the planned bump")
        self.assertIn("-c core.hooksPath=/dev/null", apply)
        push = self.step(self.push_job, "Push the bump branch and open its pull request")
        self.assertIn('clean() { /usr/bin/env -i PATH=/usr/bin:/bin HOME="$RUNNER_TEMP" GH_TOKEN="$GH_TOKEN" ', push)
        for command in push.split("\n"):
            if command.strip().startswith(("git ", "gh ")):
                self.fail(f"a token-holding command runs outside the clean environment: {command.strip()}")
        # main is only read, never pushed, by the bump job.
        self.assertNotIn(":refs/heads/main", push)

    def clean_function(self) -> str:
        push = self.step(self.push_job, "Push the bump branch and open its pull request")
        start = push.index("          clean() {")
        end = push.index("\n", start)
        return textwrap.dedent(push[start:end])

    def test_clean_preserves_only_the_inherited_token_and_safe_settings(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            token = "dummy=token\nsecond line"
            environment = {
                "GH_TOKEN": token, "GITHUB_TOKEN": "wrong-token", "RUNNER_TEMP": temporary,
                "PATH": "/untrusted", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.sshCommand",
                "GIT_CONFIG_VALUE_0": "untrusted", "GIT_DIR": "/untrusted/git", "GIT_WORK_TREE": "/untrusted",
                "GH_CONFIG_DIR": "/untrusted/gh", "PYTHONPATH": "/untrusted", "strange-name": "bad\nvalue",
                "BASH_FUNC_untrusted%%": "() { echo should-not-run; }",
            }
            result = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-c",
                                     self.clean_function() + "\nclean /usr/bin/env -0"],
                                    env=environment, capture_output=True, check=True)
            actual = dict(entry.split(b"=", 1) for entry in result.stdout.split(b"\0") if entry)
            self.assertEqual(actual, {b"GH_TOKEN": token.encode(), b"PATH": b"/usr/bin:/bin",
                                      b"HOME": temporary.encode(), b"GIT_CONFIG_NOSYSTEM": b"1"})

    def test_clean_ignores_inherited_bash_functions(self) -> None:
        # An exported function named like a builtin or a command must not
        # change what clean passes: a shadowed read once emptied its inventory,
        # so hostile Git settings reached token-holding commands.
        hostile = {name: "() { builtin echo shadowed >&2; return 0; }" for name in (
            "BASH_FUNC_read%%", "BASH_FUNC_env%%", "BASH_FUNC_builtin%%", "BASH_FUNC_local%%",
            "BASH_FUNC_printf%%", "BASH_FUNC_command%%", "BASH_FUNC_exec%%", "BASH_FUNC_unset%%",
            "BASH_FUNC_/usr/bin/env%%")}
        settings = {"GIT_EXEC_PATH": "/untrusted", "GIT_SSH_COMMAND": "/untrusted/ssh", "GIT_CONFIG_GLOBAL": "/untrusted",
                    "GITHUB_TOKEN": "wrong-token", "GH_CONFIG_DIR": "/untrusted/gh"}
        for shell in sorted({"/bin/bash", shutil.which("bash") or "/bin/bash"}):
            with self.subTest(shell=shell), tempfile.TemporaryDirectory() as temporary:
                environment = {"GH_TOKEN": "dummy", "RUNNER_TEMP": temporary, **settings, **hostile}
                result = subprocess.run([shell, "--noprofile", "--norc", "-c",
                                         self.clean_function() + "\nclean /usr/bin/env -0"],
                                        env=environment, capture_output=True, check=True)
                actual = dict(entry.split(b"=", 1) for entry in result.stdout.split(b"\0") if entry)
                self.assertEqual(actual, {b"GH_TOKEN": b"dummy", b"PATH": b"/usr/bin:/bin",
                                          b"HOME": temporary.encode(), b"GIT_CONFIG_NOSYSTEM": b"1"})
                self.assertNotIn(b"shadowed", result.stderr)

    def test_the_push_job_applies_only_version_surfaces(self) -> None:
        apply = self.step(self.push_job, "Apply the planned bump")
        listed = apply.split("allowed=(\n", 1)[1].split("\n          )", 1)[0].split()
        self.assertEqual(listed, [*val.VERSION_SURFACES, val.INSTALLER_SUMS])

    def run_apply_step(self, change, *, fail_listing: bool = False) -> subprocess.CompletedProcess[str]:
        """Run the committed apply step on a real patch in a throwaway repository."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root, runner = Path(temporary.name) / "repo", Path(temporary.name) / "runner"
        root.mkdir()
        (runner / "bump").mkdir(parents=True)
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}

        def git(*args: str) -> str:
            return subprocess.run(["git", *args], cwd=root, env=env, check=True,
                                  capture_output=True, text=True).stdout.strip()

        git("init", "-q", "-b", "main")
        (root / "CMakeLists.txt").write_text("version 1\n")
        (root / "forbidden.txt").write_text("not a version surface\n")
        (root / ".gitmodules").write_text(
            '[submodule "vendor"]\n\tpath = vendor\n\turl = ./vendor\n\tignore = all\n')
        (root / "vendor").mkdir()
        git("add", "CMakeLists.txt", "forbidden.txt", ".gitmodules")
        git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},vendor")
        git("commit", "-qm", "base")
        main = git("rev-parse", "HEAD")
        change(root, git)
        git("commit", "-qm", "planned bump")
        patch = subprocess.run(["git", "format-patch", "-1", "--stdout", "--ignore-submodules=none"],
                               cwd=root, env=env, check=True, capture_output=True).stdout
        (runner / "bump" / "bump.patch").write_bytes(patch)
        git("reset", "-q", "--hard", main)
        script = textwrap.dedent(self.step(self.push_job, "Apply the planned bump").split("run: |\n", 1)[1])
        if fail_listing:
            # Whatever lists the paths fails; applying the patch still works.
            script = ('git() { case " $* " in *" diff "*|*" apply --numstat "*) return 73 ;; esac; '
                      'command git "$@"; }\n') + script
        return subprocess.run(["/bin/bash", "--noprofile", "--norc", "-c", script],
                              cwd=root, env={**env, "MAIN": main, "RUNNER_TEMP": str(runner)},
                              capture_output=True, text=True)

    def assert_refused(self, result: subprocess.CompletedProcess[str], path: str) -> None:
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"the planned bump touches {path}, which is not a version surface", result.stdout)

    def test_the_apply_step_accepts_a_version_surface_change(self) -> None:
        def change(root: Path, git) -> None:
            (root / "CMakeLists.txt").write_text("version 2\n")
            git("add", "CMakeLists.txt")

        result = self.run_apply_step(change)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_apply_step_checks_both_sides_of_a_rename(self) -> None:
        for source, destination, refused in (("forbidden.txt", "README.md", "forbidden.txt"),
                                             ("CMakeLists.txt", "elsewhere.txt", "elsewhere.txt")):
            with self.subTest(source=source, destination=destination):
                result = self.run_apply_step(lambda root, git: git("mv", source, destination))
                self.assert_refused(result, refused)

    def test_the_apply_step_sees_a_submodule_that_git_is_told_to_ignore(self) -> None:
        def change(root: Path, git) -> None:
            git("update-index", "--cacheinfo", f"160000,{'2' * 40},vendor")

        self.assert_refused(self.run_apply_step(change), "vendor")

    def test_the_apply_step_checks_the_mode_of_each_path(self) -> None:
        def link(root: Path, git) -> None:
            (root / "CMakeLists.txt").unlink()
            (root / "CMakeLists.txt").symlink_to("forbidden.txt")
            git("add", "CMakeLists.txt")

        def executable(root: Path, git) -> None:
            git("update-index", "--chmod=+x", "CMakeLists.txt")

        for name, change in (("link", link), ("executable", executable)):
            with self.subTest(name):
                result = self.run_apply_step(change)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("must keep CMakeLists.txt a regular file", result.stdout)

    def test_a_failed_path_listing_stops_the_apply_step(self) -> None:
        def change(root: Path, git) -> None:
            (root / "CMakeLists.txt").write_text("version 2\n")
            git("add", "CMakeLists.txt")

        result = self.run_apply_step(change, fail_listing=True)
        self.assertEqual(result.returncode, 73, result.stdout + result.stderr)

    def run_push_step(self, outcome: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        """Run the committed push step with isolated git and gh command stubs."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        log = root / "calls.log"
        main = "a" * 40
        lease = "b" * 40
        body = root / "body.md"
        body.write_text("bump body\n")

        (bin_dir / "git").write_text(textwrap.dedent(f"""\
            #!/bin/sh
            printf 'git %s\\n' "$*" >> {log}
            case "$*" in
              *"refs/heads/main"*) printf '%s\\n' {main} ;;
              *"ls-remote"*) printf '%s\\n' {lease} ;;
              *) exit 0 ;;
            esac
            case "$*" in *" push "*) exit 0 ;; esac
        """))
        (bin_dir / "git").chmod(0o755)
        identity = {
            "number": 42,
            "state": "OPEN",
            "baseRefName": "main",
            "headRefName": "automation/version-bump",
            "headRefOid": lease,
            "headRepository": {"nameWithOwner": "Generous-Corp/vellum"},
        }
        if outcome == "mismatching identity":
            identity["headRefOid"] = "c" * 40
        identity_json = json.dumps(identity)
        gh_view = "" if outcome == "failing gh pr view" else f"printf '%s\\n' {json.dumps(identity_json)}"
        gh_view_exit = "exit 17" if outcome == "failing gh pr view" else ""
        patch_exit = "exit 18" if outcome == "failing PATCH" else ""
        (bin_dir / "gh").write_text(textwrap.dedent(f"""\
            #!/bin/sh
            printf 'gh %s\\n' "$*" >> {log}
            case "$1" in
              pr) {gh_view}; {gh_view_exit} ;;
              api) {patch_exit} ;;
            esac
        """))
        (bin_dir / "gh").chmod(0o755)

        script = textwrap.dedent(self.step(
            self.push_job, "Push the bump branch and open its pull request"
        ).split("run: |\n", 1)[1])
        script = script.replace("PATH=/usr/bin:/bin", f"PATH={bin_dir}:/usr/bin:/bin")
        script = script.replace("/usr/bin/gh", "gh")
        result = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-c", script],
            cwd=root,
            env={
                "PATH": "/usr/bin:/bin",
                "GH_TOKEN": "token",
                "MAIN": main,
                "VERSION": "1.2.3",
                "NUMBER": "42",
                "BUMP_BRANCH": "automation/version-bump",
                "GITHUB_REPOSITORY": "Generous-Corp/vellum",
                "RUNNER_TEMP": str(root),
                "GITHUB_STEP_SUMMARY": str(root / "summary.md"),
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
            },
            capture_output=True,
            text=True,
        )
        return result, log.read_text().splitlines() if log.exists() else []

    def test_the_standing_pr_is_updated_before_its_branch_is_pushed(self) -> None:
        for outcome in ("failing gh pr view", "mismatching identity", "failing PATCH"):
            with self.subTest(outcome):
                result, calls = self.run_push_step(outcome)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(any(" push " in call for call in calls))

        result, calls = self.run_push_step("success")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        patch = next(index for index, call in enumerate(calls) if call.startswith("gh api"))
        push = next(index for index, call in enumerate(calls) if " push " in call)
        self.assertLess(patch, push)

    def test_a_standing_bump_is_kept_only_when_it_is_this_exact_patch(self) -> None:
        # An extra file (or commit) on automation/version-bump changes the
        # patch id or the commit count, so the branch is rewritten.
        standing = self.step(self.plan_job, "Read the standing bump pull request")
        self.assertIn("patch-id --stable", standing)
        self.assertIn('"$(git rev-list --count origin/main..FETCH_HEAD)" = 1', standing)
        self.assertIn('[ "$ours" = "$theirs" ]', standing)
        self.assertNotIn("CMakeLists", standing)
        # ... and only when that commit is the bot's own, with its trailer.
        self.assertIn('"$(git log -1 --format=%an%n%ae%n%cn%n%ce FETCH_HEAD)" = "$bot"', standing)
        self.assertIn("grep -qxF 'Version-Bump: skip reason=\"the version-at-land bump itself\"'", standing)

    def test_release_policy_requires_the_quoted_main_tip_range(self) -> None:
        name = "version-at-land.yml"
        self.assertEqual(release_policy.run_body_problems(name, self.text), [])
        unquoted = self.text.replace(
            'git rev-list --count "FETCH_HEAD..$main_tip"',
            'git rev-list --count FETCH_HEAD..$main_tip',
        )
        problems = release_policy.run_body_problems(name, unquoted)
        self.assertEqual(len(problems), 1)
        self.assertIn("Read the standing bump pull request of job plan", problems[0])
        self.assertIn("unsupported run body", problems[0])

    def test_a_red_standing_bump_is_rebuilt_only_when_main_is_ahead(self) -> None:
        standing = self.step(self.plan_job, "Read the standing bump pull request")
        self.assertIn("actions: read", self.text)
        self.assertIn('actions/runs?head_sha=$(git rev-parse FETCH_HEAD)&event=pull_request&per_page=100', standing)
        self.assertIn('select(.conclusion == "failure" or .conclusion == "timed_out" or .conclusion == "cancelled")', standing)
        self.assertIn('behind="$(git rev-list --count "FETCH_HEAD..$main_tip")"', standing)
        decision = re.search(r'^([ ]+)if [^\n]*"\$failed_runs"[^\n]*; then\n[\s\S]*?^\1fi$',
                             standing, re.MULTILINE)
        self.assertIsNotNone(decision, "standing bump decision block is missing")
        keep = "::notice::#42 already proposes this bump"
        rebuild = "::notice::#42 has failed workflow runs (test) and is behind main; rebuilding the bump"
        for failed_runs, behind, notice in (("test", "2", rebuild), ("", "2", keep), ("test", "0", keep)):
            with self.subTest(failed_runs=failed_runs, behind=behind):
                result = subprocess.run(
                    ["/bin/bash", "--noprofile", "--norc", "-c", decision.group(0)],
                    env={"PATH": "", "failed_runs": failed_runs, "behind": behind, "number": "42"},
                    check=True, capture_output=True, text=True,
                )
                self.assertEqual(result.stdout.splitlines(), [notice])

    def test_a_moved_main_ends_the_push_cleanly(self) -> None:
        push = self.step(self.push_job, "Push the bump branch and open its pull request")
        moved = push[push.index('live="$('):push.index('lease="$(')]
        self.assertIn('if [ "$live" != "$MAIN" ]; then', moved)
        self.assertIn("exit 0", moved)
        self.assertLess(push.index('if [ "$live" != "$MAIN" ]'), push.index(" push \\"))

    def test_the_planned_outputs_are_checked_before_use(self) -> None:
        decide = self.step(self.plan_job, "Decide the next version")
        self.assertIn('[[ "$version" =~ ^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)$ ]]', decide)
        self.assertIn('[[ "$main" =~ ^[0-9a-f]{40}$ ]]', decide)
        self.assertIn('python3 -I scripts/version_at_land.py plan --commit "$main"', decide)
        write = self.step(self.plan_job, "Write the version bump")
        self.assertIn('python3 -I scripts/version_at_land.py apply --to "$VERSION"', write)
        self.assertIn(val.BOT_TRAILER, write)
        self.assertIn(f"user.email={val.BOT_EMAIL}", write)


class Parser(unittest.TestCase):
    def test_comments_never_declare_the_version(self) -> None:
        text = CMAKE.format(v="0.1.10")
        self.assertEqual(val.project_version(text), "0.1.10")
        self.assertEqual(val.project_version("# project(Vellum VERSION 9.9.9)\n" + text), "0.1.10")
        self.assertEqual(val.project_version("#[[\nproject(Vellum VERSION 9.9.9)\n]]\n" + text), "0.1.10")
        self.assertEqual(val.project_version(text.replace("LANGUAGES CXX", 'DESCRIPTION "a # b" LANGUAGES CXX')),
                         "0.1.10")
        with self.assertRaisesRegex(val.VersionError, "more than once"):
            val.project_version(text + "project(Vellum VERSION 9.9.9)\n")
        with self.assertRaisesRegex(val.VersionError, "no project VERSION"):
            val.project_version("# project(Vellum VERSION 0.1.10)\n")
        for bad in ("0.1", "0.1.10.1", "0.1.010", "0.1.10-rc1"):
            with self.subTest(bad=bad), self.assertRaises(val.VersionError):
                val.project_version(CMAKE.format(v=bad))


class VerifyBump(unittest.TestCase):
    """Only the bot's own bump, exactly as plan and apply would make it, is a release."""

    def setUp(self) -> None:
        saved = (val.VERSION_SURFACES, val.INSTALLER_SUMS)
        val.VERSION_SURFACES, val.INSTALLER_SUMS = ("CMakeLists.txt",), None
        self.addCleanup(lambda: setattr(val, "VERSION_SURFACES", saved[0]) or setattr(val, "INSTALLER_SUMS", saved[1]))
        self.repo = Repo(self)
        self.repo.tag("v0.1.10")
        self.repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"})

    def verify(self) -> str | None:
        return val.verify_bump(self.repo.root, self.repo.main, self.repo.tags, NO_RETIRED)

    def test_the_bots_exact_bump_is_a_release(self) -> None:
        self.repo.bot_bump("0.1.11")
        self.assertIsNone(self.verify())

    def test_a_human_pull_request_setting_9_0_0_is_refused(self) -> None:
        self.repo.land("release: 9.0.0", {"CMakeLists.txt": CMAKE.format(v="9.0.0")})
        self.assertIn("does not merge the automation/version-bump branch", self.verify())

    def test_a_human_commit_on_the_bot_branch_is_refused(self) -> None:
        self.repo.bot_bump("0.1.11", identity=("someone", "someone@example.com"))
        self.assertIn("not the version-at-land bot's commit", self.verify())

    def test_a_bot_pull_request_with_an_extra_hunk_is_refused(self) -> None:
        self.repo.bot_bump("0.1.11", extra={"foundation/src/core.cpp": "int smuggled;\n"})
        self.assertIn("beyond the rewrite", self.verify())

    def test_an_extra_hunk_in_a_version_surface_is_refused(self) -> None:
        self.repo.bot_bump("0.1.11", extra={"CMakeLists.txt": CMAKE.format(v="0.1.11") + "add_subdirectory(x)\n"})
        self.assertIn("differs from the rewrite", self.verify())

    def test_a_level_plan_would_not_choose_is_refused(self) -> None:
        self.repo.bot_bump("0.2.0")
        self.assertIn("derives 0.1.11", self.verify())

    def test_a_skipped_version_is_refused(self) -> None:
        self.repo.bot_bump("0.1.12")
        self.assertIn("derives 0.1.11", self.verify())

    def test_a_bump_with_nothing_shipped_is_refused(self) -> None:
        repo = Repo(self)
        repo.tag("v0.1.10")
        repo.land("docs: only", {"docs/x.md": "x\n"})
        repo.bot_bump("0.1.11")
        self.assertIn("derives none", val.verify_bump(repo.root, repo.main, repo.tags, NO_RETIRED))

    def test_a_bump_pull_request_of_more_than_one_commit_is_refused(self) -> None:
        self.repo.bot_bump("0.1.11", extra_commits=1)
        self.assertIn("is not one commit", self.verify())

    def test_retired_bump_with_main_merged_proposes_the_next_version(self) -> None:
        self.check_retired_bump("0.2.10", "0.2.11", historical=True)

    def test_retired_v0211_bump_proposes_a_valid_successor(self) -> None:
        self.check_retired_bump("0.2.11", "0.2.12")

    def check_retired_bump(self, retired_version: str, successor: str, historical: bool = False) -> None:
        repo = Repo(self, version="0.2.9")
        repo.tag("v0.2.9")
        repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"})
        planned = repo.main
        landing = repo.bot_bump(retired_version)
        bot = repo.git("rev-parse", f"{landing}^2")
        repo.main = planned
        main = repo.land("docs: clarify usage", {"docs/usage.md": "Usage\n"})
        repo.git("checkout", "-q", "--detach", bot)
        repo.git("merge", "-q", "--no-ff", "-m", "Merge main into bump", main)
        repaired = repo.git("rev-parse", "HEAD")
        repo.git("checkout", "-q", "--detach", main)
        repo.git("merge", "-q", "--no-ff", "-m",
                 "Merge pull request #1 from Generous-Corp/automation/version-bump", repaired)
        repo.main = repo.git("rev-parse", "HEAD")
        self.assertIn("is not one commit", val.bot_structure_problem(repo.root, repo.main))
        record = json.loads((ROOT / val.RETIRED_TAGS).read_text())
        if historical:
            record = {**record, "tags": [row for row in record["tags"] if row["tag"] != "v0.2.11"]}
        result = repo.plan(record)
        self.assertEqual((result.action, result.version), ("bump", successor))
        unretired = {**record, "tags": [row for row in record["tags"] if row["tag"] != f"v{retired_version}"]}
        with self.assertRaisesRegex(val.VersionError, "is not one commit"):
            repo.plan(unretired)
        repo.bot_bump(successor)
        self.assertIsNone(val.verify_bump(repo.root, repo.main, repo.tags, record))

    def test_a_bump_without_the_bot_trailer_is_refused(self) -> None:
        self.repo.bot_bump("0.1.11", body="")
        self.assertIn("lacks the version-at-land trailer", self.verify())

    def test_a_bump_still_covering_what_landed_after_it_is_pending(self) -> None:
        # Control: a harmless fix after the bump keeps the patch sufficient.
        self.repo.bot_bump("0.1.11")
        self.repo.land("fix: another core fix", {"runtime/s.cpp": "s\n"})
        result = self.repo.plan()
        self.assertEqual((result.action, result.version), ("pending", ""))
        self.assertIsNone(val.coverage_problem(self.repo.root, self.repo.main, self.repo.tags, NO_RETIRED, "0.1.11"))

    def test_a_breaking_change_after_the_bump_makes_the_patch_insufficient(self) -> None:
        self.repo.bot_bump("0.1.11")
        self.assertIsNone(self.verify())
        self.repo.land("feat!: replace the scene API", {"runtime/s.cpp": "s\n"})
        self.assertIn("needs at least 0.2.0",
                      val.coverage_problem(self.repo.root, self.repo.main, self.repo.tags, NO_RETIRED, "0.1.11"))
        result = self.repo.plan()
        self.assertEqual((result.action, result.version), ("bump", "0.2.0"))
        self.assertIn("v0.1.11 is passed over", result.reason)
        self.repo.bot_bump("0.2.0")
        self.assertIsNone(self.verify())
        self.assertEqual(self.repo.plan().action, "pending")

    def test_a_breaking_change_landed_ahead_of_the_bump_refuses_the_patch(self) -> None:
        # The race: the bot plans 0.1.11 from main, a `feat!:` lands first,
        # then the bump. The bump is the bot's exact one, but 0.1.11 does not
        # cover the breaking change, so plan proposes 0.2.0, which is accepted.
        planned = self.repo.main
        self.repo.land("feat!: replace the scene API", {"runtime/s.cpp": "s\n"})
        self.repo.bot_bump("0.1.11", start=planned)
        self.assertIsNone(self.verify())
        self.assertIn("needs at least 0.2.0",
                      val.coverage_problem(self.repo.root, self.repo.main, self.repo.tags, NO_RETIRED, "0.1.11"))
        result = self.repo.plan()
        self.assertEqual((result.action, result.version), ("bump", "0.2.0"))
        self.repo.bot_bump("0.2.0")
        self.assertIsNone(self.verify())
        self.assertIsNone(val.coverage_problem(self.repo.root, self.repo.main, self.repo.tags, NO_RETIRED, "0.2.0"))
        self.assertEqual(self.repo.plan().action, "pending")

    def test_a_bump_refused_after_a_race_is_passed_over_by_the_next_one(self) -> None:
        # A change ahead edits a version surface, so the merged tree is not the
        # rewrite and the bump is refused; plan then proposes the next number
        # instead of waiting forever, and that bump verifies.
        planned = self.repo.main
        self.repo.land("build: touch the project", {"CMakeLists.txt": CMAKE.format(v="0.1.10") + "# 0.1.10\n"})
        self.repo.bot_bump("0.1.11", start=planned)
        self.assertIn("differs from the rewrite", self.verify())
        result = self.repo.plan()
        self.assertEqual((result.action, result.version), ("bump", "0.1.12"))
        # The skipped number is stated where the bump pull request body shows it.
        self.assertRegex(result.reason, r"v0\.1\.11 is passed over \(refused bump at [0-9a-f]{12}\); not tagged")
        self.assertIn(result.reason, val.describe(result).splitlines()[0])
        self.repo.bot_bump("0.1.12")
        self.assertIsNone(self.verify())
        self.assertEqual(self.repo.plan().action, "pending")

    def test_a_hand_set_version_stops_plan_instead_of_being_passed_over(self) -> None:
        # A one-step hand bump (0.2.0) cannot steer the next version either:
        # only the bot's own refused merge is passed over.
        for version in ("9.0.0", "0.2.0", "0.1.11"):
            with self.subTest(version=version):
                repo = Repo(self)
                repo.tag("v0.1.10")
                repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"})
                repo.land(f"release: {version}", {"CMakeLists.txt": CMAKE.format(v=version)})
                with self.assertRaisesRegex(val.VersionError, f"revert it, or retire v{version} in "
                                                              "provenance/retired-release-tags.json"):
                    repo.plan()

    def test_a_bump_planned_off_main_is_refused(self) -> None:
        self.repo.git("checkout", "-q", "--detach", self.repo.main)
        self.repo.git("commit", "-q", "--allow-empty", "-m", "never landed")
        side = self.repo.git("rev-parse", "HEAD")
        self.repo.bot_bump("0.1.11", start=side)
        self.assertIn("is not one commit", self.verify())

    def test_a_changed_file_mode_is_refused(self) -> None:
        self.repo.bot_bump("0.1.11", mode="+x")
        self.assertIn("not mode 100644", self.verify())

    def test_a_symlinked_version_surface_is_not_a_regular_file(self) -> None:
        # Verification reads the stored link text while apply reads the file it
        # points to, so a linked surface must be refused by both.
        root = self.repo.root
        self.repo.git("checkout", "-q", "--detach", self.repo.main)
        (root / "CMakeLists.txt").rename(root / "real.cmake")
        os.symlink("real.cmake", root / "CMakeLists.txt")
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "link a surface")
        head = self.repo.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(val.VersionError, "not a regular file blob"):
            val.blob(root, head, "CMakeLists.txt")
        with self.assertRaisesRegex(val.VersionError, "symbolic link"):
            val.apply(root, "0.1.11")

    def test_a_symlinked_cmakelists_is_refused_by_history_and_plan(self) -> None:
        # The first-parent history and the plan must apply the same regular-file
        # rule as the direct reader, or a link's text could stand for a declaration.
        root = self.repo.root
        self.repo.git("checkout", "-q", "--detach", self.repo.main)
        (root / "CMakeLists.txt").rename(root / "real.cmake")
        os.symlink("real.cmake", root / "CMakeLists.txt")
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "link a surface")
        head = self.repo.git("rev-parse", "HEAD")
        chain = self.repo.git("rev-list", "--first-parent", head).split()
        with self.assertRaisesRegex(val.VersionError, "invalid path history row"):
            val.first_parent_blobs(root, head, chain)
        with self.assertRaisesRegex(val.VersionError, "not a regular file blob"):
            val.plan(root, head, {}, NO_RETIRED)

    def test_contradictory_raw_history_records_are_refused(self) -> None:
        # Only the raw mode/status columns change; the object ids stay intact, so a
        # reader that matches the row and then discards them would accept it.
        # A later modification gives the history an M row whose old mode must match the
        # mode the preceding record established.
        self.repo.land("fix: touch the build file", {"CMakeLists.txt": CMAKE.format(v="0.1.10") + "# touched\n"})
        root = self.repo.root
        head = self.repo.git("rev-parse", "HEAD")
        chain = self.repo.git("rev-list", "--first-parent", head).split()
        real = val.git
        self.assertIsInstance(val.first_parent_blobs(root, head, chain), dict)  # control
        edits = {
            "new side mode zero with a nonzero id": lambda row: re.sub(r"^(:\d+) \d+ ", r"\1 000000 ", row),
            "added with a present old mode": lambda row: re.sub(r"^:000000 ", ":100644 ", row),
            "status contradicts modes": lambda row: re.sub(r" [AMD]\t", " D\t", row),
            "old mode contradicts the preceding record": lambda row: re.sub(r"^:100644 ", ":100755 ", row),
        }
        for name, edit in edits.items():
            def doctored(*args, _edit=edit, **kwargs):
                out = real(*args, **kwargs)
                if isinstance(out, bytes):
                    return b"\n".join(_edit(line.decode()).encode() if line.startswith(b":") else line
                                      for line in out.split(b"\n"))
                return "\n".join(_edit(line) if line.startswith(":") else line for line in out.split("\n"))
            with self.subTest(name), mock.patch.object(val, "git", doctored):
                with self.assertRaises(val.VersionError):
                    val.first_parent_blobs(root, head, chain)

    def test_a_direct_commit_is_refused(self) -> None:
        self.repo.git("checkout", "-q", "--detach", self.repo.main)
        self.repo.write("CMakeLists.txt", CMAKE.format(v="0.1.11"))
        self.repo.git("commit", "-qam", "direct")
        self.repo.main = self.repo.git("rev-parse", "HEAD")
        self.assertIn("not a merge queue merge", self.verify())


# Fields from GitHub's exact-tag response for v0.2.15.
RELEASE_RESPONSE = {
    "url": "https://api.github.com/repos/Generous-Corp/vellum/releases/501827379",
    "id": 501827379,
    "tag_name": "v0.2.15",
    "draft": False,
    "published_at": "2026-12-29T03:55:24Z",
    "prerelease": False,
}
RELEASE_TAG_URL = "https://api.github.com/repos/Generous-Corp/vellum/releases/tags/v0.2.15"


def release_answer(response: object, url: str = RELEASE_TAG_URL) -> mock.MagicMock:
    answer = mock.MagicMock()
    answer.__enter__.return_value = answer
    answer.geturl.return_value = url
    answer.read.return_value = json.dumps(response).encode()
    return answer


class PublishedFirst(unittest.TestCase):
    """The next version waits until the release before it is published."""

    def test_a_tag_arriving_during_planning_is_seen_before_the_bump(self) -> None:
        repo = Repo(self)
        repo.tag("v0.1.10")
        root_sha = repo.tags["v0.1.10"]
        repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"})
        snapshots = [{"v0.1.10": root_sha}, {"v0.1.10": root_sha, "v0.1.11": root_sha}]
        with mock.patch.object(val, "remote_release_tags", side_effect=snapshots) as lookup, \
             mock.patch.object(val, "published_release", side_effect=lambda tag: tag == "v0.1.10"):
            result = val.proposal(repo.root, repo.main, "origin", NO_RETIRED)
        self.assertEqual(result.action, "pending")
        self.assertEqual(lookup.call_count, 2)

    def test_tag_changes_during_publication_lookup_refuse_the_bump(self) -> None:
        repo = Repo(self)
        repo.tag("v0.1.9")
        repo.tag("v0.1.10")
        repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"})
        original = repo.tags.copy()
        snapshots = {
            "new unpublished tag": {**original, "v0.1.11": repo.main},
            "moved tag": {**original, "v0.1.10": repo.main},
            "all tags removed": {},
        }
        for case, changed in snapshots.items():
            with self.subTest(case=case):
                live = original.copy()

                def published(tag: str) -> bool:
                    live.clear()
                    live.update(changed)
                    return tag == "v0.1.10"

                with mock.patch.object(val, "remote_release_tags", side_effect=lambda *_: live.copy()), \
                     mock.patch.object(val, "published_release", side_effect=published) as release:
                    with self.assertRaisesRegex(val.VersionError, "release tags changed"):
                        val.proposal(repo.root, repo.main, "origin", NO_RETIRED)
                    release.assert_called_once_with("v0.1.10")

    def test_stable_published_tag_allows_the_bump(self) -> None:
        repo = Repo(self)
        repo.tag("v0.1.9")
        repo.tag("v0.1.10")
        repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"})
        with mock.patch.object(val, "remote_release_tags", return_value=repo.tags), \
             mock.patch.object(val, "published_release", side_effect=lambda tag: tag == "v0.1.10") as release:
            result = val.proposal(repo.root, repo.main, "origin", NO_RETIRED)
        self.assertEqual(result.action, "bump")
        release.assert_called_once_with("v0.1.10")

    def test_exact_release_lookup_accepts_github_response(self) -> None:
        with mock.patch.object(val.urllib.request, "urlopen", return_value=release_answer(RELEASE_RESPONSE)) as read:
            self.assertTrue(val.published_release("v0.2.15"))
        self.assertEqual(read.call_args.args[0].full_url, RELEASE_TAG_URL)

    def test_exact_release_lookup_rejects_a_different_origin_repository_or_tag(self) -> None:
        other_repo = RELEASE_RESPONSE["url"].replace("/vellum/", "/other/")
        cases = (
            ({**RELEASE_RESPONSE, "tag_name": "v0.2.14"}, RELEASE_TAG_URL),
            ({**RELEASE_RESPONSE, "url": other_repo}, RELEASE_TAG_URL),
            ({**RELEASE_RESPONSE, "url": ""}, RELEASE_TAG_URL),
            ({}, RELEASE_TAG_URL),
            (RELEASE_RESPONSE, RELEASE_TAG_URL.replace("api.github.com", "example.com")),
            (RELEASE_RESPONSE, RELEASE_TAG_URL.replace("/vellum/", "/other/")),
        )
        for response, url in cases:
            with self.subTest(response=response, url=url):
                with mock.patch.object(val.urllib.request, "urlopen", return_value=release_answer(response, url)):
                    with self.assertRaises(val.VersionError):
                        val.published_release("v0.2.15")

    def test_exact_release_lookup_requires_a_valid_publication_timestamp(self) -> None:
        for timestamp in ("", "not a date", "2026-02-30T03:55:24Z", "2026-12-29", 0):
            with self.subTest(timestamp=timestamp):
                answer = release_answer({**RELEASE_RESPONSE, "published_at": timestamp})
                with mock.patch.object(val.urllib.request, "urlopen", return_value=answer):
                    with self.assertRaisesRegex(val.VersionError, "invalid publication timestamp"):
                        val.published_release("v0.2.15")

    def test_exact_release_lookup_waits_for_a_draft_or_unpublished_tag(self) -> None:
        for changes in ({"draft": True}, {"published_at": None}):
            with self.subTest(changes=changes):
                answer = release_answer({**RELEASE_RESPONSE, **changes})
                with mock.patch.object(val.urllib.request, "urlopen", return_value=answer):
                    self.assertFalse(val.published_release("v0.2.15"))

    def test_exact_release_lookup_failure_is_an_error(self) -> None:
        for url, status in ((RELEASE_TAG_URL, 503), ("https://example.com", 404)):
            with self.subTest(url=url, status=status):
                error = urllib.error.HTTPError(url, status, "", {}, None)
                with mock.patch.object(val.urllib.request, "urlopen", side_effect=error):
                    with self.assertRaisesRegex(val.VersionError, "cannot read release"):
                        val.published_release("v0.2.15")


class Cli(unittest.TestCase):
    def run_plan(self, repo: Repo, commit: str) -> subprocess.CompletedProcess[str]:
        args = ["plan", "--commit", commit]
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(val, "ROOT", repo.root), \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = val.main(args)
        return subprocess.CompletedProcess(args, code, stdout.getvalue(), stderr.getvalue())

    def test_plan_help_omits_the_latest_release_option(self) -> None:
        result = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/version_at_land.py"), "plan", "--help"],
                                capture_output=True, text=True, check=True)
        self.assertNotIn("--latest-release", result.stdout)
        self.assertNotIn("--release-api", result.stdout)

    def test_plan_prints_its_decision(self) -> None:
        repo = Repo(self)
        remote = repo.root.parent / (repo.root.name + "-remote.git")
        self.addCleanup(shutil.rmtree, remote, True)
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        repo.git("tag", "-a", "-m", "v0.1.10", "v0.1.10")
        repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"})
        repo.write("provenance/retired-release-tags.json", json.dumps(NO_RETIRED))
        repo.git("add", "-A")
        repo.git("commit", "-q", "-m", "retired tags")
        repo.git("remote", "add", "origin", str(remote))
        repo.git("push", "-q", "origin", "HEAD:refs/heads/main", "refs/tags/v0.1.10")
        head = repo.git("rev-parse", "HEAD")

        url = RELEASE_TAG_URL.replace("v0.2.15", "v0.1.10")
        answer = release_answer({**RELEASE_RESPONSE, "tag_name": "v0.1.10"}, url)
        with mock.patch.object(val.urllib.request, "urlopen", return_value=answer):
            done = self.run_plan(repo, head)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines(), ["action=bump", "version=0.1.11", "level=patch",
                                                    "since=v0.1.10", "current=0.1.10"])
        self.assertIn("bump: patch from 1 landed change(s) since v0.1.10", done.stderr)
        # The workflow accepts `pending` only with an empty version.
        error = urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        with mock.patch.object(val.urllib.request, "urlopen", side_effect=error):
            held = self.run_plan(repo, head)
        self.assertEqual(held.returncode, 0, held.stderr)
        self.assertEqual(held.stdout.splitlines()[:2], ["action=pending", "version="])
        self.assertIn("0.1.11 waits until v0.1.10 is published", held.stderr)
        failed = self.run_plan(repo, "abc")
        self.assertEqual(failed.returncode, 1)
        self.assertIn("full SHA", failed.stderr)

    def test_retired_newest_tag_skips_the_release_endpoint(self) -> None:
        repo = Repo(self)
        repo.tag("v0.1.10")
        repo.land("fix: correct the core", {"foundation/src/core.cpp": "int y;\n"})
        repo.write("provenance/retired-release-tags.json", json.dumps({"schema": NO_RETIRED["schema"],
                                                                        "tags": [{"tag": "v0.1.10"}]}))
        repo.git("add", "-A")
        repo.git("commit", "-q", "-m", "retire tag")
        repo.git("tag", "v0.1.10", repo.tags["v0.1.10"])
        remote = repo.root.parent / (repo.root.name + "-remote.git")
        self.addCleanup(shutil.rmtree, remote, True)
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        repo.git("remote", "add", "origin", str(remote))
        repo.git("push", "-q", "origin", "HEAD:refs/heads/main", "refs/tags/v0.1.10")
        with mock.patch.object(val.urllib.request, "urlopen") as read:
            result = self.run_plan(repo, repo.git("rev-parse", "HEAD"))
        read.assert_not_called()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[:2], ["action=bump", "version=0.1.11"])


class Fixture(unittest.TestCase):
    def test_a_developers_signing_settings_do_not_reach_the_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "gitconfig"
            config.write_text("[tag]\n\tgpgsign = true\n[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = false\n")
            result = subprocess.run(
                [sys.executable, __file__, "Cli.test_retired_newest_tag_skips_the_release_endpoint"],
                env={**os.environ, "GIT_CONFIG_GLOBAL": str(config)}, stdin=subprocess.DEVNULL,
                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ran 1 test", result.stderr)

    def test_fixture_commits_start_no_background_maintenance(self) -> None:
        # A detached repack writes into the repository while the test removes it.
        with tempfile.TemporaryDirectory() as temporary:
            trace = Path(temporary) / "trace"
            with mock.patch.dict(os.environ, {"GIT_TRACE2_EVENT": str(trace)}):
                Repo(self)
            events = [json.loads(line) for line in trace.read_text().splitlines()]
        self.assertTrue(any("commit" in event.get("argv", []) for event in events))
        self.assertEqual([event["argv"] for event in events if "maintenance" in event.get("argv", [])], [])

    def test_a_failed_git_command_states_gits_reason(self) -> None:
        with self.assertRaisesRegex(AssertionError, "git tag v1 missing exited 128: fatal: .*missing"):
            Repo(self).git("tag", "v1", "missing")


if __name__ == "__main__":
    unittest.main()
