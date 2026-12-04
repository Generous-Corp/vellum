#!/usr/bin/env python3
"""The source half of the runtime identity changes whenever the tree does."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "VellumRuntimeSource.cmake"


def git(repo: Path, *args: str) -> str:
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()


def run_script(repo: Path, expected: str = "", stamp: Path | None = None,
               print_source: bool = False) -> subprocess.CompletedProcess[str]:
    args = ["cmake", f"-DVELLUM_SOURCE_DIR={repo}", f"-DVELLUM_EXPECTED_SOURCE={expected}"]
    if stamp is not None:
        args.append(f"-DVELLUM_RECONFIGURE_STAMP={stamp}")
    if print_source:
        args.append("-DVELLUM_PRINT_SOURCE=1")
    return subprocess.run([*args, "-P", str(SCRIPT)], capture_output=True, text=True)


def source(repo: Path) -> str:
    result = run_script(repo, print_source=True)
    if result.returncode != 0:
        raise AssertionError(result.stderr + result.stdout)
    return result.stderr.strip()


class RuntimeSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name) / "src"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "test")
        (self.repo / ".gitignore").write_text("/build*/\n", encoding="utf-8")
        (self.repo / "view.mm").write_text("int a = 1;\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "base")
        self.revision = git(self.repo, "rev-parse", "HEAD")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_a_clean_tree_is_named_by_its_revision_alone(self) -> None:
        self.assertEqual(source(self.repo), f"source={self.revision}")

    def test_ignored_build_output_leaves_the_tree_clean(self) -> None:
        (self.repo / "build-gpu").mkdir()
        (self.repo / "build-gpu" / "lib.dylib").write_bytes(b"\0")
        self.assertEqual(source(self.repo), f"source={self.revision}")

    def test_an_edit_changes_the_identity_and_each_edit_differs(self) -> None:
        clean = source(self.repo)
        (self.repo / "view.mm").write_text("int a = 2;\n", encoding="utf-8")
        first = source(self.repo)
        self.assertNotEqual(first, clean)
        self.assertTrue(first.startswith(f"source={self.revision}|modified="))
        (self.repo / "view.mm").write_text("int a = 3;\n", encoding="utf-8")
        second = source(self.repo)
        self.assertNotEqual(second, first)
        self.assertNotEqual(second, clean)
        # Reverting the edit restores the release identity.
        (self.repo / "view.mm").write_text("int a = 1;\n", encoding="utf-8")
        self.assertEqual(source(self.repo), clean)

    def test_a_staged_edit_counts(self) -> None:
        clean = source(self.repo)
        (self.repo / "view.mm").write_text("int a = 2;\n", encoding="utf-8")
        git(self.repo, "add", "view.mm")
        self.assertNotEqual(source(self.repo), clean)

    def test_an_untracked_source_counts_by_content(self) -> None:
        clean = source(self.repo)
        (self.repo / "extra.cpp").write_text("int b = 1;\n", encoding="utf-8")
        first = source(self.repo)
        self.assertNotEqual(first, clean)
        (self.repo / "extra.cpp").write_text("int b = 2;\n", encoding="utf-8")
        self.assertNotEqual(source(self.repo), first)

    def test_the_build_check_stops_on_a_change_after_a_clean_configure(self) -> None:
        configured = source(self.repo)
        stamp = Path(self._tmp.name) / "reconfigure.stamp"
        self.assertEqual(run_script(self.repo, configured, stamp).returncode, 0)
        self.assertFalse(stamp.exists())

        (self.repo / "view.mm").write_text("int a = 2;\n", encoding="utf-8")
        result = run_script(self.repo, configured, stamp)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("changed since configure", result.stderr)
        # The stamp is a configure dependency: the next build reconfigures.
        self.assertTrue(stamp.exists())

    def test_the_build_check_stops_on_a_new_commit(self) -> None:
        configured = source(self.repo)
        (self.repo / "view.mm").write_text("int a = 2;\n", encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "next")
        self.assertNotEqual(run_script(self.repo, configured).returncode, 0)

    def test_mirror_cmake_seeds_the_identity_from_the_source_half(self) -> None:
        cmake = (HERE / "VellumMirror.cmake").read_text(encoding="utf-8")
        self.assertIn('include("${CMAKE_CURRENT_LIST_DIR}/VellumRuntimeSource.cmake")', cmake)
        self.assertIn('"${_vellum_runtime_source}" ${_vellum_runtime_abi_inputs})', cmake)
        self.assertNotIn("rev-parse HEAD", cmake)
        # Every target that carries the identity waits for the build-time check.
        for line in (
            '_vellum_runtime_source_checked("${_vellum_mirror_target}")',
            "_vellum_runtime_source_checked(vellum-skia-dawn-provider)",
            '_vellum_runtime_source_checked("${_library}")',
        ):
            self.assertIn(line, cmake)


if __name__ == "__main__":
    unittest.main()
