#!/usr/bin/env python3
"""The source half of the runtime identity changes whenever the tree does."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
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
               print_source: bool = False,
               env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    args = ["cmake", f"-DVELLUM_SOURCE_DIR={repo}", f"-DVELLUM_PYTHON={sys.executable}",
            f"-DVELLUM_EXPECTED_SOURCE={expected}"]
    if stamp is not None:
        args.append(f"-DVELLUM_RECONFIGURE_STAMP={stamp}")
    if print_source:
        args.append("-DVELLUM_PRINT_SOURCE=1")
    return subprocess.run([*args, "-P", str(SCRIPT)], capture_output=True, text=True, env=env)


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
        (self.repo / ".gitignore").write_text("/build*/\n.DS_Store\n._*\n", encoding="utf-8")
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

    def test_finder_metadata_after_configure_does_not_change_identity(self) -> None:
        configured = source(self.repo)
        (self.repo / ".DS_Store").write_bytes(b"finder\n")
        (self.repo / "._view.mm").write_bytes(b"appledouble\n")
        self.assertEqual(source(self.repo), configured)
        stamp = Path(self._tmp.name) / "reconfigure.stamp"
        self.assertEqual(run_script(self.repo, configured, stamp).returncode, 0)
        self.assertFalse(stamp.exists())

    def test_repository_ignores_finder_metadata(self) -> None:
        ignore = (HERE.parents[1] / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".DS_Store", ignore)
        self.assertIn("._*", ignore)

    def test_an_untracked_name_with_a_list_separator_is_hashed_whole(self) -> None:
        clean = source(self.repo)
        (self.repo / "a;b.cpp").write_text("int c = 1;\n", encoding="utf-8")
        first = source(self.repo)
        self.assertNotEqual(first, clean)
        # Read as a CMake list, "a;b.cpp" would be the two missing files "a"
        # and "b.cpp", and its content would never reach the hash.
        (self.repo / "a;b.cpp").write_text("int c = 2;\n", encoding="utf-8")
        second = source(self.repo)
        self.assertNotEqual(second, first)
        (self.repo / "a;b.cpp").rename(self.repo / "a;c.cpp")
        self.assertNotEqual(source(self.repo), second)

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

    def test_a_git_config_count_without_its_value_does_not_stop_the_check(self) -> None:
        # Windows hands a build command GIT_CONFIG_COUNT=1 with the empty
        # GIT_CONFIG_VALUE_0 dropped; git then fails with "missing config value".
        configured = source(self.repo)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")}
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="credential.helper")
        control = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"],
                                 capture_output=True, text=True, env=env)
        self.assertNotEqual(control.returncode, 0)
        self.assertIn("GIT_CONFIG_VALUE_0", control.stderr)
        self.assertEqual(run_script(self.repo, configured, env=env).returncode, 0)

    def test_a_complete_git_config_from_the_environment_is_kept(self) -> None:
        # A runner can hand git a valid count with every entry, such as a
        # safe.directory. Only an unusable count is dropped, so the config still
        # reaches git: diff.noprefix changes the tracked diff the identity hashes.
        (self.repo / "view.mm").write_text("int a = 2;\n", encoding="utf-8")
        base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")}
        plain = run_script(self.repo, print_source=True, env=base)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        env = dict(base, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="diff.noprefix",
                   GIT_CONFIG_VALUE_0="true")
        kept = run_script(self.repo, print_source=True, env=env)
        self.assertEqual(kept.returncode, 0, kept.stderr)
        self.assertNotEqual(kept.stderr.strip(), plain.stderr.strip())

    def test_the_build_check_stops_on_a_new_commit(self) -> None:
        configured = source(self.repo)
        (self.repo / "view.mm").write_text("int a = 2;\n", encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "next")
        self.assertNotEqual(run_script(self.repo, configured).returncode, 0)

    def test_mirror_cmake_uses_the_shared_wiring(self) -> None:
        cmake = (HERE / "VellumMirror.cmake").read_text(encoding="utf-8")
        self.assertIn('include("${CMAKE_CURRENT_LIST_DIR}/VellumRuntimeSource.cmake")', cmake)
        self.assertIn('vellum_runtime_source_track("${PROJECT_SOURCE_DIR}" "${Python3_EXECUTABLE}" '
                      '_vellum_runtime_source)', cmake)
        self.assertIn('"${_vellum_runtime_source}" ${_vellum_runtime_abi_inputs})', cmake)
        # The stamp, the configure dependency and the check target live only in
        # VellumRuntimeSource.cmake, which BuildFixtureTests exercises.
        for private in ("rev-parse HEAD", "vellum-runtime-source.reconfigure", "vellum-runtime-source-check",
                        "add_dependencies(\"${target}\""):
            self.assertNotIn(private, cmake)
        # Every target that carries the identity waits for the build-time check.
        for line in (
            'vellum_runtime_source_checked("${_vellum_mirror_target}")',
            "vellum_runtime_source_checked(vellum-skia-dawn-provider)",
            'vellum_runtime_source_checked("${_image}")',
            "vellum_runtime_source_checked(gpu-runtime-device-provider)",
            'vellum_runtime_source_checked("${_provided}")',
        ):
            self.assertIn(line, cmake)


FIXTURE_TOP = """cmake_minimum_required(VERSION 3.24)
project(RuntimeSourceFixture LANGUAGES C)
find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
include("{script}")
vellum_runtime_source_track("${{PROJECT_SOURCE_DIR}}" "${{Python3_EXECUTABLE}}" identity)
message(STATUS "fixture configured ${{identity}}")
add_subdirectory(probe)
vellum_runtime_source_checked(Fixture::Probe)
"""

FIXTURE_PROBE = """add_executable(probe main.c)
add_executable(Fixture::Probe ALIAS probe)
target_compile_definitions(probe PRIVATE "VELLUM_IDENTITY=\\"${identity}\\"")
"""

FIXTURE_MAIN = """#include <stdio.h>
static const int value = {value};
int main(void) {{ printf("%s value=%d\\n", VELLUM_IDENTITY, value); return 0; }}
"""


def fixture_generator() -> list[str] | None:
    if shutil.which("ninja"):
        return ["-G", "Ninja"]
    if os.name == "posix" and shutil.which("make"):
        return ["-G", "Unix Makefiles"]
    return None


class BuildFixtureTests(unittest.TestCase):
    """Configures and builds a small project through VellumRuntimeSource.cmake.

    The probe executable carries the configured identity as a compile
    definition and prints it beside a value from its own source, so its output
    shows which identity was stamped on which code.
    """

    def setUp(self) -> None:
        self.generator = fixture_generator()
        if self.generator is None or shutil.which("cmake") is None:
            self.skipTest("needs cmake and Ninja or make")
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.repo = root / "src"
        self.build = root / "build"
        (self.repo / "probe").mkdir(parents=True)
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "test")
        (self.repo / "CMakeLists.txt").write_text(
            FIXTURE_TOP.format(script=SCRIPT.as_posix()), encoding="utf-8")
        (self.repo / "probe" / "CMakeLists.txt").write_text(FIXTURE_PROBE, encoding="utf-8")
        self.set_value(1)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "base")
        self.revision = git(self.repo, "rev-parse", "HEAD")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def set_value(self, value: int) -> None:
        (self.repo / "probe" / "main.c").write_text(FIXTURE_MAIN.format(value=value),
                                                     encoding="utf-8")

    def configure(self) -> None:
        result = subprocess.run(
            ["cmake", "-S", str(self.repo), "-B", str(self.build), *self.generator,
             f"-DPython3_EXECUTABLE={sys.executable}"],
            capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def build_once(self) -> subprocess.CompletedProcess[str]:
        # Keep going past a failure, so anything that does not wait for the
        # check still compiles and shows up in the probe's output.
        keep_going = ["-k", "0"] if self.generator[1] == "Ninja" else ["-k"]
        return subprocess.run(
            ["cmake", "--build", str(self.build), "--parallel", "1", "--", *keep_going],
            capture_output=True, text=True, env=self.env)

    def probe(self) -> str:
        exe = self.build / "probe" / ("probe.exe" if os.name == "nt" else "probe")
        return subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout.strip()

    def assert_stops_then_reconfigures(self, before: str, value: int) -> str:
        """Edits the probe's source; returns the identity of the rebuilt probe."""
        self.set_value(value)
        stopped = self.build_once()
        log = stopped.stdout + stopped.stderr
        self.assertNotEqual(stopped.returncode, 0, log)
        self.assertIn("changed since configure", log)
        # Nothing carrying the old identity was rebuilt from the new source.
        self.assertEqual(self.probe(), before, log)

        rebuilt = self.build_once()
        log = rebuilt.stdout + rebuilt.stderr
        self.assertEqual(rebuilt.returncode, 0, log)
        self.assertIn("fixture configured", log, "the next build did not reconfigure")
        identity, shown = self.probe().rsplit(" value=", 1)
        self.assertEqual(shown, str(value))
        self.assertNotEqual(identity, before.rsplit(" value=", 1)[0])
        self.assertTrue(identity.startswith(f"source={self.revision}|modified="), identity)
        return identity

    def test_a_clean_configure_stops_on_an_edit_and_reconfigures(self) -> None:
        self.configure()
        built = self.build_once()
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        clean = self.probe()
        # A clean tree keeps the release name.
        self.assertEqual(clean, f"source={self.revision} value=1")
        self.assert_stops_then_reconfigures(clean, 2)

    def test_a_modified_configure_stops_on_an_edit_and_reconfigures(self) -> None:
        self.set_value(2)
        self.configure()
        built = self.build_once()
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        modified = self.probe()
        self.assertTrue(modified.startswith(f"source={self.revision}|modified="), modified)
        self.assertTrue(modified.endswith(" value=2"), modified)
        identity = self.assert_stops_then_reconfigures(modified, 3)
        # A further edit gets yet another identity.
        third = f"{identity} value=3"
        self.assertNotEqual(self.assert_stops_then_reconfigures(third, 4), identity)


if __name__ == "__main__":
    unittest.main()
