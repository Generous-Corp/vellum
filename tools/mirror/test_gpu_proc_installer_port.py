"""Require the complete source port and its ledger coverage."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import mirror_package as mirror


EDITOR_PROBE = r'''
#include <gpu_runtime/dawn_bootstrap.hpp>
#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <gpu_runtime/gpu_proc_installer.hpp>
#include <string>
#include <thread>

using gpu_runtime::DawnBootstrapResult;
static int installs = 0;
static int host_runs = 0;
static DawnBootstrapResult native_install(const gpu_runtime::DawnBootstrapRequest&, void*,
                                          std::string*) {
    ++installs;
    return DawnBootstrapResult::ready;
}
static DawnBootstrapResult host_install(const gpu_runtime::DawnBootstrapRequest&, void* ready,
                                        std::string*) {
    ++host_runs;
    return ready ? DawnBootstrapResult::ready : DawnBootstrapResult::identity_mismatch;
}
static gpu_runtime::DawnBootstrap host(bool ready) {
    static int yes = 1;
    return {gpu_runtime::kDawnBootstrapAbiVersion, &host_install, ready ? &yes : nullptr};
}
namespace gpu_runtime {
bool register_native_dawn_bootstrap(std::string_view bundle, std::string* error) {
    const DawnBootstrap native{kDawnBootstrapAbiVersion, &native_install, nullptr};
    if (bundle.empty()) return register_dawn_bootstrap(native, "rev", error);
    return register_dawn_bootstrap_for_bundle({.bundle = bundle, .runtime_version = "1.0.0"},
                                              native, "rev", error);
}
}
static bool no_install(void*, std::string* error) {
    if (error) *error = "host said no";
    return false;
}
#define CHECK(x) do { if (!(x)) return __LINE__ % 250; } while (false)

int main(int, char** argv) {
    const std::string scenario = argv[1];
    std::string error;
    if (scenario == "nothing") {
        CHECK(!device::ensure_dawn_procs(&error) && !error.empty() && installs == 0);
        CHECK(device::ensure_editor_dawn_procs(&error));
        CHECK(device::ensure_editor_dawn_procs(&error) && installs == 1);
        CHECK(device::ensure_dawn_procs(&error));
    } else if (scenario == "installer") {
        CHECK(device::set_dawn_proc_installer({&no_install, nullptr}, &error));
        CHECK(!device::ensure_editor_dawn_procs(&error) && error == "host said no");
        CHECK(installs == 0);
    } else if (scenario == "runtime-installer") {
        CHECK(gpu_runtime::set_dawn_proc_installer({&no_install, nullptr}, &error));
        CHECK(!device::ensure_editor_dawn_procs(&error) && installs == 0);
        CHECK(error.find("vellum::render::set_dawn_proc_installer") != std::string::npos);
    } else if (scenario == "host-first") {
        CHECK(!device::ensure_dawn_procs(&error) && !error.empty());
        CHECK(gpu_runtime::register_dawn_bootstrap(host(true), "rev", &error));
        CHECK(device::ensure_dawn_procs(&error));
        CHECK(device::ensure_editor_dawn_procs(&error) && installs == 0 && host_runs == 1);
    } else if (scenario == "hook-first") {
        CHECK(gpu_runtime::register_native_dawn_bootstrap({}, &error));
        CHECK(device::ensure_editor_dawn_procs(&error) && installs == 1);
        CHECK(gpu_runtime::register_native_dawn_bootstrap("com.example.plugin", &error));
    } else if (scenario == "bundle-after") {
        CHECK(device::ensure_editor_dawn_procs(&error));
        CHECK(gpu_runtime::register_native_dawn_bootstrap("com.example.plugin", &error));
        CHECK(gpu_runtime::dawn_bootstrap_record()->bundle == "com.example.plugin");
        CHECK(installs == 1);
    } else if (scenario == "refused") {
        CHECK(!gpu_runtime::register_dawn_bootstrap(host(false), "rev", &error));
        CHECK(!device::ensure_editor_dawn_procs(&error) && installs == 0);
        CHECK(error.find("refused") != std::string::npos);
        CHECK(gpu_runtime::register_dawn_bootstrap(host(true), "rev", &error));
        CHECK(!gpu_runtime::dawn_bootstrap_was_refused());
        CHECK(device::ensure_editor_dawn_procs(&error) && installs == 0 && host_runs == 2);
    } else if (scenario == "threads") {
        bool first = false, second = false;
        std::thread a([&] { first = device::ensure_editor_dawn_procs(nullptr); });
        std::thread b([&] { second = device::ensure_editor_dawn_procs(nullptr); });
        a.join();
        b.join();
        CHECK(first && second && installs == 1);
    } else {
        return 251;
    }
    return 0;
}
'''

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
        self._run_host_owned_scenarios(["host-first"])

    def test_an_editor_bootstraps_dawn_only_when_nobody_else_has(self):
        """GPU editors stayed on the CPU unless every plug-in registered Dawn itself."""
        self._run_host_owned_scenarios(
            ["nothing", "installer", "host-first", "hook-first", "bundle-after", "refused",
             "threads"])
        self._run_host_owned_scenarios(["runtime-installer"], layers=["framework"])

    def _run_host_owned_scenarios(self, scenarios, layers=("framework", "gpu-runtime")):
        """Both device layers, on the real coordinator, with a counting native bootstrap."""
        root = Path(__file__).resolve().parents[2]
        compiler = shutil.which("c++") or shutil.which("clang++")
        if compiler is None:
            self.skipTest("no C++ compiler available")
        builds = {
            "framework": ("vellum::render", "<vellum/render/gpu_proc_installer.hpp>",
                          root / "framework/core/render/src/gpu_proc_installer.cpp",
                          "-DVELLUM_DAWN_PROCS_HOST_OWNED=1",
                          "namespace gpu_runtime::detail { "
                          "void write_log(LogLevel, std::string_view) noexcept {} }"),
            "gpu-runtime": ("gpu_runtime", "<gpu_runtime/gpu_proc_installer.hpp>",
                            root / "gpu-runtime/src/gpu_proc_installer.cpp",
                            "-DGPU_RUNTIME_HOST_OWNS_DAWN_PROCS=1",
                            "namespace gpu_runtime::detail { "
                            "void write_log(LogLevel, std::string_view) noexcept {} }"),
        }
        includes = [f"-I{path}" for path in (*(root / "framework/core").glob("*/include"),
                                              root / "gpu-runtime/include",
                                              root / "gpu-runtime/src")]
        for layer in layers:
            namespace, header, source, define, stubs = builds[layer]
            with tempfile.TemporaryDirectory(prefix="vellum-gpu-proc-editor-") as tmp:
                probe = Path(tmp) / "probe.cpp"
                probe.write_text(
                    f"#include {header}\n#include <detail/log.hpp>\n"
                    f"#include <detail/editor_dawn_procs.hpp>\n{stubs}\n"
                    f"namespace device = {namespace};\n" + EDITOR_PROBE)
                binary = Path(tmp) / "probe"
                built = subprocess.run(
                    [compiler, "-std=c++20", "-pthread", define, '-DGPU_RUNTIME_VERSION="1.0.0"',
                     *includes, str(probe), str(source),
                     str(root / "gpu-runtime/src/dawn_bootstrap.cpp"),
                     # As in the provider image, the framework layer sits beside
                     # gpu-runtime's own registry.
                     *([str(root / "gpu-runtime/src/gpu_proc_installer.cpp")]
                       if layer == "framework" else []), "-o", str(binary)],
                    capture_output=True, text=True)
                self.assertEqual(built.returncode, 0, built.stderr)
                for scenario in scenarios:
                    with self.subTest(layer=layer, scenario=scenario):
                        ran = subprocess.run([str(binary), scenario], capture_output=True,
                                             text=True)
                        self.assertEqual(ran.returncode, 0,
                                         f"probe line {ran.returncode}: {ran.stderr}")


if __name__ == "__main__":
    unittest.main()
