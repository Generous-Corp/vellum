"""The blob-cache test reports what it did on a machine with no adapter, and does not misread Windows."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
TEST = (ROOT / "gpu-runtime" / "tests" / "dawn_blob_cache_test.cpp").read_text(encoding="utf-8")
WRAPPER = ROOT / "gpu-runtime" / "tests" / "expect_exit.cmake"
CMAKE = (ROOT / "gpu-runtime" / "CMakeLists.txt").read_text(encoding="utf-8")


def unguarded_permission_checks(text: str) -> list[int]:
    """Lines that read POSIX permission bits outside an #if !defined(_WIN32) block."""
    stack: list[bool] = []
    found: list[int] = []
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if re.match(r"#\s*if", stripped):
            stack.append(stripped.replace(" ", "") == "#if!defined(_WIN32)")
        elif re.match(r"#\s*(else|elif)\b", stripped) and stack:
            stack[-1] = False
        elif re.match(r"#\s*endif\b", stripped) and stack:
            stack.pop()
        elif "fs::status(dir).permissions()" in line and not any(stack):
            found.append(number)
    return found


class BlobCacheTestTest(unittest.TestCase):
    def test_the_permission_check_is_not_run_on_windows(self) -> None:
        self.assertEqual(unguarded_permission_checks(TEST), [])

    def test_control_an_unguarded_permission_check_is_caught(self) -> None:
        self.assertEqual(unguarded_permission_checks("x\n  const auto perms = fs::status(dir).permissions();\n"), [2])
        self.assertEqual(unguarded_permission_checks(
            "#if !defined(_WIN32)\n  auto p = fs::status(dir).permissions();\n#endif\n"), [])

    def test_a_host_owned_build_bootstraps_dawn_before_creating_a_device(self) -> None:
        start = TEST.index("#if defined(GPU_RUNTIME_HOST_OWNS_DAWN_PROCS)")
        self.assertIn("register_native_dawn_bootstrap", TEST[start:start + 400])
        self.assertLess(start, TEST.index("GpuSurface::create_dawn()"))

    def test_no_adapter_exits_with_the_skip_code_unless_one_is_required(self) -> None:
        self.assertIn("kSkipExitCode = 77", TEST)
        self.assertIn("return kSkipExitCode;", TEST)
        self.assertIn('"VELLUM_REQUIRE_GPU"', TEST)
        self.assertIn("no GPU adapter, and an adapter is required", TEST)

    def test_the_controls_run_through_the_exit_code_wrapper(self) -> None:
        self.assertRegex(CMAKE, r"gpu-runtime\.blob-cache PROPERTIES SKIP_RETURN_CODE 77")
        for name, code, env in (
            ("no-adapter", "77", "VELLUM_TEST_NO_GPU_ADAPTER=1"),
            ("adapter-required", "1", "VELLUM_REQUIRE_GPU=1"),
            ("setup-failure", "1", "VELLUM_TEST_GPU_SETUP_FAILURE=1"),
        ):
            block = CMAKE[CMAKE.index(f"add_test(NAME gpu-runtime.blob-cache-{name}"):]
            block = block[: block.index("expect_exit.cmake")]
            self.assertIn(f"-DEXPECT_EXIT={code}", block, name)
            self.assertIn(env, block, name)
            for banned in ("WILL_FAIL", "SKIP_RETURN_CODE", "PASS_REGULAR_EXPRESSION"):
                self.assertNotIn(banned, block, name)
        # Only the controls that choose the policy clear the caller's variables.
        for name in ("no-adapter", "setup-failure"):
            block = CMAKE[CMAKE.index(f"add_test(NAME gpu-runtime.blob-cache-{name}"):]
            self.assertIn("-DUNSET_ENV=${_blob_cache_policy_env}", block[:600], name)
        self.assertIn("VELLUM_REQUIRE_GPU GPU_RUNTIME_REQUIRE_ADAPTER", CMAKE)
        required = CMAKE[CMAKE.index("add_test(NAME gpu-runtime.blob-cache-adapter-required"):]
        self.assertIn("-DUNSET_ENV=GPU_RUNTIME_REQUIRE_ADAPTER", required[:900])
        self.assertIn("1 failure", required[:900])

    def test_the_diagnostics_the_controls_wait_for_are_what_the_test_prints(self) -> None:
        self.assertIn("no GPU adapter, and an adapter is required", TEST)
        self.assertIn("GPU setup failed with an adapter present", TEST)
        self.assertIn("skipped the device part", TEST)
        self.assertIn('std::fprintf(stderr, "FAIL: %s\\n", what)', TEST)
        self.assertIn('"dawn_blob_cache_test: %d failure(s)\\n"', TEST)

    def test_only_a_confirmed_missing_adapter_may_skip(self) -> None:
        # A null device is not proof of a missing adapter: surface creation and
        # initialization fail the same way.
        self.assertIn("DeviceOutcome::NoAdapter", TEST)
        self.assertIn("outcome != DeviceOutcome::NoAdapter", TEST)
        self.assertIn("timings.instance_ms >= 0.0 && timings.adapter_ms < 0.0", TEST)


@unittest.skipUnless(shutil.which("cmake"), "cmake is needed to run the wrapper")
class ExpectExitWrapperTest(unittest.TestCase):
    """Run expect_exit.cmake against a stand-in child, with a negative control per rule."""

    def run_wrapper(self, child_exit: int, text: str = "diag", expect_exit: int = 1,
                    expect_output: str = "diag", unset: str = "", set_env: str = "",
                    env: dict[str, str] | None = None, child_code: str | None = None):
        code = child_code or f"import sys; print({text!r}); sys.exit({child_exit})"
        with tempfile.TemporaryDirectory() as tmp:
            child = Path(tmp) / "child.py"
            child.write_text(code, encoding="utf-8")
            launcher = Path(tmp) / "child.sh"
            launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{child}"\n', encoding="utf-8")
            launcher.chmod(0o755)
            args = ["cmake", f"-DCOMMAND={launcher}", f"-DEXPECT_EXIT={expect_exit}",
                    f"-DEXPECT_OUTPUT={expect_output}", f"-DUNSET_ENV={unset}", f"-DSET_ENV={set_env}",
                    "-P", str(WRAPPER)]
            full_env = {**os.environ, **(env or {})}
            return subprocess.run(args, capture_output=True, text=True, env=full_env)

    def test_the_expected_exit_and_output_pass(self) -> None:
        self.assertEqual(self.run_wrapper(1).returncode, 0)

    def test_control_a_wrong_exit_code_fails_even_when_the_output_matches(self) -> None:
        for code in (0, 77, 2):
            self.assertNotEqual(self.run_wrapper(code).returncode, 0, code)
        self.assertNotEqual(self.run_wrapper(0, expect_exit=77).returncode, 0)
        self.assertEqual(self.run_wrapper(77, expect_exit=77).returncode, 0)

    def test_control_a_crash_fails(self) -> None:
        # SIGKILL, not SIGSEGV: the wrapper treats any signal exit as a failure, and
        # SIGSEGV/SIGABRT make macOS write a crash report (Python-*.ips) every run.
        crash = "import os, signal; print('diag'); os.kill(os.getpid(), signal.SIGKILL)"
        self.assertNotEqual(self.run_wrapper(0, child_code=crash).returncode, 0)

    def test_control_missing_output_fails(self) -> None:
        self.assertNotEqual(self.run_wrapper(1, text="other").returncode, 0)
        self.assertNotEqual(self.run_wrapper(1, expect_output="diag;second").returncode, 0)

    def test_every_output_pattern_must_match(self) -> None:
        self.assertEqual(self.run_wrapper(1, text="diag second", expect_output="diag;second").returncode, 0)

    def test_the_callers_gpu_policy_is_cleared_and_set_env_applies(self) -> None:
        probe = ("import os, sys\n"
                 "print('diag')\n"
                 "sys.exit(77 if 'VELLUM_REQUIRE_GPU' not in os.environ and "
                 "'GPU_RUNTIME_REQUIRE_ADAPTER' not in os.environ and "
                 "os.environ.get('PINNED') == '1' else 1)\n")
        inherited = {"VELLUM_REQUIRE_GPU": "1", "GPU_RUNTIME_REQUIRE_ADAPTER": "1"}
        for name in inherited:
            one = {name: "1"}
            kept = self.run_wrapper(0, expect_exit=77, child_code=probe, env=one, set_env="PINNED=1")
            self.assertNotEqual(kept.returncode, 0, name)  # control: not cleared
            cleared = self.run_wrapper(0, expect_exit=77, child_code=probe, env=one, set_env="PINNED=1",
                                       unset="VELLUM_REQUIRE_GPU;GPU_RUNTIME_REQUIRE_ADAPTER")
            self.assertEqual(cleared.returncode, 0, name + cleared.stderr)


if __name__ == "__main__":
    unittest.main()
