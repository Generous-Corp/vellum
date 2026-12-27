"""The Skia provider's export list is one build rule over every Skia unit's archives."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

MIRROR = Path(__file__).resolve().parent
FUNCTIONS = (MIRROR / "VellumWindowsExports.cmake").as_posix()


def configure(body: str, extra: str = "", before: str = "",
              lines_with: str = "--reserve") -> tuple[subprocess.CompletedProcess, str]:
    """Configure a scratch project that runs `body`; return the result and the export generator's command lines."""
    root = Path(tempfile.mkdtemp(prefix="provider-def-"))
    try:
        (root / "tools" / "mirror").mkdir(parents=True)
        (root / "tools" / "mirror" / "windows_exports.py").write_text("", encoding="utf-8")
        (root / "a.cpp").write_text("int a() { return 1; }\n", encoding="utf-8")
        header = (
            "cmake_minimum_required(VERSION 3.25)\nproject(t CXX)\n"
            "include(\"" + FUNCTIONS + "\")\n"
            "set(Python3_EXECUTABLE python3)\nset(VELLUM_DUMPBIN dumpbin CACHE FILEPATH \"\")\n" + before +
            "foreach(n unit_a_only unit_b_only shared)\n  add_library(${n} STATIC a.cpp)\nendforeach()\n"
            "add_library(provider-objects OBJECT a.cpp)\n"
            "add_library(provider SHARED $<TARGET_OBJECTS:provider-objects>)\n" + extra)
        (root / "CMakeLists.txt").write_text(header + body, encoding="utf-8")
        result = subprocess.run(["cmake", "-G", "Unix Makefiles", "-S", str(root), "-B", str(root / "out")],
                                capture_output=True, text=True, check=False)
        # Only the export generator's command lines: they name the archives it scans.
        generated = "\n".join(line for path in (root / "out").rglob("build.make") if path.is_file()
                              for line in path.read_text(errors="replace").splitlines() if lines_with in line)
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
        self.assertIn("provider-objects.dir/a.cpp.o", generated)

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

    def test_the_provider_rule_passes_its_budget_to_the_list_and_the_dll_check(self) -> None:
        _, generated = configure(UNIT_ONE + EXPORT, lines_with="windows_exports.py")
        commands = [line for line in generated.splitlines() if "--dumpbin" in line]
        self.assertEqual([("--check-dll" in line, line.count("--budget 60000")) for line in commands],
                         [(False, 1), (True, 1)])

    def test_apple_provider_export_list_reads_the_provider_object_target(self) -> None:
        text = (MIRROR.parent.parent / "cmake" / "VellumSkiaDawn.cmake").read_text(encoding="utf-8")
        self.assertIn('TARGET_OBJECTS:vellum-skia-dawn-provider-objects', text)
        self.assertNotIn('TARGET_OBJECTS:vellum-skia-dawn-provider>"', text)

    def test_the_provider_ignores_a_global_export_all(self) -> None:
        show = "get_target_property(all {} WINDOWS_EXPORT_ALL_SYMBOLS)\nmessage(STATUS \"{} exports all: ${{all}}\")\n"
        body = (UNIT_ONE + EXPORT + "add_library(other SHARED a.cpp)\n"
                + show.format("provider", "provider") + show.format("other", "other"))
        result, _ = configure(body, before="set(CMAKE_WINDOWS_EXPORT_ALL_SYMBOLS ON)\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("provider exports all: OFF", result.stdout)
        # Control: the global setting reaches a library without the rule.
        self.assertIn("other exports all: ON", result.stdout)


@unittest.skipUnless(shutil.which("cmake") and os.name != "nt", "needs cmake; the fake dumpbin is a script")
class UnitExportBudgetTest(unittest.TestCase):
    def build_def(self, count: int) -> tuple[subprocess.CompletedProcess, bool]:
        """Run the unit rule's own generated command over an archive that defines `count` symbols."""
        with tempfile.TemporaryDirectory(prefix="unit-def-") as directory:
            root = Path(directory)
            (root / "tools" / "mirror").mkdir(parents=True)
            shutil.copy(MIRROR / "windows_exports.py", root / "tools" / "mirror")
            (root / "a.cpp").write_text("int a() { return 1; }\n", encoding="utf-8")
            dumpbin = root / "dumpbin"
            dumpbin.write_text(f"#!{sys.executable}\nfor i in range({count}):\n"
                               "    print(f'007 00000000 SECT3  notype ()    External     | ?f{i}@@YAXXZ')\n",
                               encoding="utf-8")
            dumpbin.chmod(0o755)
            (root / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.25)\nproject(t CXX)\n"
                f'include("{FUNCTIONS}")\nset(Python3_EXECUTABLE "{sys.executable}")\n'
                "add_library(unit STATIC a.cpp)\nadd_library(image SHARED a.cpp)\n"
                "vellum_mirror_windows_export_def(image image 1 unit)\n"
                'add_custom_target(list DEPENDS "${CMAKE_CURRENT_BINARY_DIR}/image.def")\n', encoding="utf-8")
            subprocess.run(["cmake", "-G", "Unix Makefiles", "-S", str(root), "-B", str(root / "out"),
                            f"-DVELLUM_DUMPBIN={dumpbin}"], capture_output=True, text=True, check=True)
            result = subprocess.run(["cmake", "--build", str(root / "out"), "--target", "list"],
                                    capture_output=True, text=True, check=False)
            return result, (root / "out" / "image.def").is_file()

    def test_a_unit_may_fill_the_dll_limit_but_for_its_anchor(self) -> None:
        result, written = self.build_def(65534)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(written)

    def test_a_unit_that_leaves_no_slot_for_its_anchor_is_refused(self) -> None:
        result, written = self.build_def(65535)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("image: 65535 exports exceed the budget of 65534", result.stdout + result.stderr)
        self.assertFalse(written)


if __name__ == "__main__":
    unittest.main()
