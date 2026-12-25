"""The Skia provider's export list is one build rule over every Skia unit's archives."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

MIRROR = Path(__file__).resolve().parent
FUNCTIONS = (MIRROR / "VellumWindowsExports.cmake").as_posix()


def configure(body: str, extra: str = "") -> tuple[subprocess.CompletedProcess, str]:
    """Configure a scratch project that runs `body`; return the result and the export generator's command lines."""
    root = Path(tempfile.mkdtemp(prefix="provider-def-"))
    try:
        (root / "tools" / "mirror").mkdir(parents=True)
        (root / "tools" / "mirror" / "windows_exports.py").write_text("", encoding="utf-8")
        (root / "a.cpp").write_text("int a() { return 1; }\n", encoding="utf-8")
        header = (
            "cmake_minimum_required(VERSION 3.25)\nproject(t CXX)\n"
            "include(\"" + FUNCTIONS + "\")\n"
            "set(Python3_EXECUTABLE python3)\nset(VELLUM_DUMPBIN dumpbin CACHE FILEPATH \"\")\n"
            "foreach(n unit_a_only unit_b_only shared)\n  add_library(${n} STATIC a.cpp)\nendforeach()\n"
            "add_library(provider SHARED a.cpp)\n" + extra)
        (root / "CMakeLists.txt").write_text(header + body, encoding="utf-8")
        result = subprocess.run(["cmake", "-G", "Unix Makefiles", "-S", str(root), "-B", str(root / "out")],
                                capture_output=True, text=True, check=False)
        # Only the export generator's command lines: they name the archives it scans.
        generated = "\n".join(line for path in (root / "out").rglob("build.make") if path.is_file()
                              for line in path.read_text(errors="replace").splitlines() if "--reserve" in line)
        # The provider's archives are named in the list file its command reads.
        generated += "\n" + "\n".join(path.read_text() for path in (root / "out").glob("*.inputs"))
        return result, generated
    finally:
        shutil.rmtree(root, ignore_errors=True)


UNIT_ONE = "vellum_mirror_windows_provider_collect(unit_a_only shared)\n"
UNIT_TWO = "vellum_mirror_windows_provider_collect(unit_b_only shared)\n"
EXPORT = "vellum_mirror_windows_provider_export_def(provider provider 0)\n"


@unittest.skipUnless(shutil.which("cmake"), "cmake is required")
class ProviderExportDefTest(unittest.TestCase):
    def test_two_skia_units_feed_one_provider_rule_with_all_their_archives(self) -> None:
        # The production collect/export functions, called as the unit loop calls them.
        result, generated = configure(UNIT_ONE + UNIT_TWO + EXPORT)
        self.assertEqual(result.returncode, 0, result.stderr)
        for archive in ("libunit_a_only.a", "libunit_b_only.a", "libshared.a"):
            self.assertIn(archive, generated)
        self.assertEqual(generated.count("--reserve 0"), 1)
        # The provider's own objects are on the list, and the linked DLL is read back.
        self.assertIn("provider.dir/a.cpp.o", generated)

    def test_own_namespaces_become_the_filter(self) -> None:
        result, generated = configure(
            UNIT_ONE + "vellum_mirror_windows_provider_export_def(provider provider 0 "
            "OWN_NAMESPACES vellum gpu_runtime)\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--own-namespace vellum --own-namespace gpu_runtime", generated)

    def test_the_static_graphics_library_is_exported_with_the_provider(self) -> None:
        # Its process-wide state must be the provider's copy in every executable.
        text = (MIRROR / "VellumMirror.cmake").read_text(encoding="utf-8")
        collect = text.index("vellum_mirror_windows_provider_collect(vellum-graphics)")
        self.assertLess(collect, text.index("vellum_mirror_windows_provider_export_def(vellum-skia-dawn-provider"))

    def test_a_library_defined_after_the_export_rule_is_scanned(self) -> None:
        # graphics/ is added after the mirror that writes the rule.
        collect = "vellum_mirror_windows_provider_collect(later)\n"
        result, generated = configure(UNIT_ONE + collect + EXPORT + "add_library(later STATIC a.cpp)\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("liblater.a", generated)
        # Control: a name that never becomes a target stops the configure.
        result, _ = configure(UNIT_ONE + collect + EXPORT)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("later", result.stderr)

    def test_dawn_is_scanned_only_for_its_c_api_prefix(self) -> None:
        result, generated = configure(
            UNIT_ONE + "vellum_mirror_windows_provider_export_def(provider provider 0 "
            "C_API_TARGETS dawn_like C_API_PREFIX wgpu)\n", extra="add_library(dawn_like STATIC a.cpp)\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--c-api-prefix wgpu --c-api-archive", generated)
        self.assertIn("libdawn_like.a", generated)

    def test_without_c_api_targets_no_c_api_option_is_passed(self) -> None:
        # Control.
        result, generated = configure(UNIT_ONE + EXPORT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--c-api", generated)

    def test_a_provider_list_from_only_the_last_unit_is_caught(self) -> None:
        # Control: dropping the first unit's archives must fail the assertion above.
        result, generated = configure(UNIT_TWO + EXPORT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("libunit_a_only.a", generated)

    def test_an_export_rule_per_unit_is_refused_by_cmake(self) -> None:
        # Control: the first repair registered the provider output once per Skia unit.
        result, _ = configure(
            "vellum_mirror_windows_export_def(provider provider 0 unit_a_only)\n"
            "vellum_mirror_windows_export_def(provider provider 0 unit_b_only)\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already has a custom rule", result.stderr)


if __name__ == "__main__":
    unittest.main()
