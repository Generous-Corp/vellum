"""Require the complete source port and its ledger coverage."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import mirror_package as mirror


class LandedPortTest(unittest.TestCase):
    def test_sources_and_ledger_rows_are_present(self):
        root = Path(__file__).resolve().parents[2]
        expected, added, _, scopes = mirror.framework_file_set_scoped(root)
        sources = (
            "framework/core/render/include/vellum/render/gpu_proc_installer.hpp",
            "framework/core/render/src/gpu_proc_installer.cpp",
            "framework/core/render/src/gpu_proc_installer_native.cpp",
        )
        for source in sources:
            with self.subTest(source=source):
                self.assertTrue((root / source).is_file(), source)
                self.assertIn(source, expected)
                self.assertIn(source, added)
                if source.endswith(".cpp"):
                    self.assertIn("linux-x64", scopes[source])
                    self.assertIn("windows-x64", scopes[source])

    def test_runtime_mode_source_compiles_without_alias_collisions(self):
        """The runtime alias must not leave duplicate Vellum definitions."""
        root = Path(__file__).resolve().parents[2]
        compiler = shutil.which("c++") or shutil.which("clang++")
        if compiler is None:
            self.skipTest("no C++ compiler available")
        with tempfile.TemporaryDirectory(prefix="vellum-gpu-proc-runtime-") as tmp:
            result = subprocess.run(
                [
                    compiler,
                    "-std=c++20",
                    "-DVELLUM_GPU_RUNTIME=1",
                    "-fsyntax-only",
                    "-I",
                    str(root / "framework/core/render/include"),
                    "-I",
                    str(root / "gpu-runtime/include"),
                    str(root / "framework/core/render/src/gpu_proc_installer.cpp"),
                ],
                cwd=root,
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_host_owned_table_is_usable_once_the_host_bootstraps_dawn(self):
        """GpuSurface failed on an installed SDK although the app had registered the bootstrap."""
        root = Path(__file__).resolve().parents[2]
        compiler = shutil.which("c++") or shutil.which("clang++")
        if compiler is None:
            self.skipTest("no C++ compiler available")
        with tempfile.TemporaryDirectory(prefix="vellum-gpu-proc-host-") as tmp:
            probe = Path(tmp) / "probe.cpp"
            probe.write_text('''
#include <gpu_runtime/dawn_bootstrap.hpp>
#include <vellum/render/gpu_proc_installer.hpp>
#include <vellum/runtime/log.hpp>
static bool registered = false;
namespace gpu_runtime { bool dawn_bootstrap_is_registered(std::string*) { return registered; } }
int main() {
    std::string error;
    if (vellum::render::ensure_dawn_procs(&error) || error.empty()) return 1;
    registered = true;
    return vellum::render::ensure_dawn_procs(&error) ? 0 : 2;
}
''')
            binary = Path(tmp) / "probe"
            includes = [f"-I{path}" for path in (*(root / "framework/core").glob("*/include"),
                                                  root / "gpu-runtime/include")]
            built = subprocess.run(
                [compiler, "-std=c++20", "-DVELLUM_DAWN_PROCS_HOST_OWNED=1", *includes, str(probe),
                 str(root / "framework/core/render/src/gpu_proc_installer.cpp"), "-o", str(binary)],
                capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr)
            self.assertEqual(subprocess.run([str(binary)]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
