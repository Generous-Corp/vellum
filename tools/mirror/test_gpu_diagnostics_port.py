"""Require the complete source port and its ledger coverage."""

from pathlib import Path
import subprocess
import tempfile
import unittest

import mirror_package as mirror


class LandedPortTest(unittest.TestCase):
    def test_diagnostic_targets_link_available_tracing(self):
        root = Path(__file__).resolve().parents[2]
        for tracing in (False, True):
            with self.subTest(tracing=tracing), tempfile.TemporaryDirectory(
                prefix="diagnostics-cmake-", dir=root.parent
            ) as directory:
                source = Path(directory)
                tracing_target = "add_library(vellum-tracing INTERFACE)" if tracing else ""
                (source / "CMakeLists.txt").write_text(
                    f'''cmake_minimum_required(VERSION 3.24)
project(DiagnosticLinkage LANGUAGES CXX)
enable_testing()
set(PROJECT_SOURCE_DIR "{root.as_posix()}")
{tracing_target}
set(VELLUM_HAS_SKIA_DAWN ON)
add_library(test-skia INTERFACE)
set(_vellum_skia_core test-skia)
set(_vellum_skia_include "{root.as_posix()}")
include("{root.as_posix()}/tools/gpu-diagnostics/CMakeLists.txt")
foreach(target IN ITEMS vellum-gpu-diagnostics-test vellum-gpu-diagnostics-skia-test)
    get_target_property(links "${{target}}" LINK_LIBRARIES)
    if({"TRUE" if tracing else "FALSE"})
        if(NOT "vellum-tracing" IN_LIST links)
            message(SEND_ERROR "${{target}} does not link vellum-tracing")
        endif()
    elseif("vellum-tracing" IN_LIST links)
        message(SEND_ERROR "${{target}} links an unavailable tracing target")
    endif()
endforeach()
'''
                )
                result = subprocess.run(
                    ["cmake", "-S", str(source), "-B", str(source / "build")],
                    text=True, capture_output=True, timeout=120,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_sources_and_ledger_rows_are_present(self):
        root = Path(__file__).resolve().parents[2]
        expected, added, _, scopes = mirror.framework_file_set_scoped(root)
        sources = (
            "framework/core/render/src/gpu_diagnostics.cpp",
        )
        for source in sources:
            with self.subTest(source=source):
                self.assertTrue((root / source).is_file(), source)
                self.assertIn(source, expected)
                self.assertIn(source, added)
                if source.endswith(".cpp"):
                    self.assertIn("linux-x64", scopes[source])
                    self.assertIn("windows-x64", scopes[source])


if __name__ == "__main__":
    unittest.main()
