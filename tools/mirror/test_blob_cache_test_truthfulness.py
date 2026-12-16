"""The blob-cache test reports what it did on a machine with no adapter, and does not misread Windows."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
TEST = (ROOT / "gpu-runtime" / "tests" / "dawn_blob_cache_test.cpp").read_text(encoding="utf-8")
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
        self.assertIn("no GPU adapter, and VELLUM_REQUIRE_GPU is set", TEST)

    def test_both_outcomes_are_registered_with_ctest(self) -> None:
        self.assertRegex(CMAKE, r"gpu-runtime\.blob-cache PROPERTIES SKIP_RETURN_CODE 77")
        no_adapter = CMAKE[CMAKE.index("gpu-runtime.blob-cache-no-adapter PROPERTIES"):]
        self.assertIn("VELLUM_TEST_NO_GPU_ADAPTER=1", no_adapter[:200])
        self.assertIn("SKIP_RETURN_CODE 77", no_adapter[:200])
        required = CMAKE[CMAKE.index("gpu-runtime.blob-cache-adapter-required PROPERTIES"):]
        self.assertIn("VELLUM_REQUIRE_GPU=1", required[:200])
        # The outcome must be the required-adapter diagnostic. A bare nonzero
        # exit would also accept a skip (77) or a crash.
        self.assertIn('PASS_REGULAR_EXPRESSION "FAIL: no GPU adapter, and VELLUM_REQUIRE_GPU is set"', required[:400])
        self.assertNotIn("WILL_FAIL", required[:400])
        self.assertNotIn("SKIP_RETURN_CODE", required[:400])

    def test_the_diagnostic_the_pattern_waits_for_is_what_the_test_prints(self) -> None:
        self.assertIn("no GPU adapter, and VELLUM_REQUIRE_GPU is set", TEST)
        self.assertIn('std::fprintf(stderr, "FAIL: %s\\n", what)', TEST)


if __name__ == "__main__":
    unittest.main()
