#!/usr/bin/env python3
"""Negative controls for the one-gpu-runtime-per-process census."""

from __future__ import annotations

import importlib.util
import sys
import unittest
import tempfile
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("gpu_runtime_census", HERE / "gpu_runtime_census.py")
assert spec and spec.loader
census = importlib.util.module_from_spec(spec)
sys.modules["gpu_runtime_census"] = census
spec.loader.exec_module(census)

COORDINATOR = "__ZN11gpu_runtime23register_dawn_bootstrapERKNS_14DawnBootstrapEPNSt3__112basic_stringIcEE"
PROVIDER = f"{COORDINATOR} t 100 10\n_dawnProcSetProcs T 200 10\n_unrelated T 300 1\n"
UNIT = "_unit T 10 1\n_dawnProcSetProcs U\n"


class GpuRuntimeCensusTest(unittest.TestCase):
    def run_census(self, listings: dict[str, str]) -> list[str]:
        return census.census([Path(name) for name in listings], nm=lambda image: listings[str(image)])

    def test_one_provider_owning_both_passes(self) -> None:
        self.assertEqual(self.run_census({"provider.dylib": PROVIDER, "unit.dylib": UNIT}), [])

    def test_hidden_second_coordinator_in_a_unit_fails(self) -> None:
        # A unit dylib that linked its own static gpu-runtime: the copy is a
        # local (hidden) definition, which an exported-only census would miss.
        second = UNIT + f"{COORDINATOR} t 40 10\n"
        findings = self.run_census({"provider.dylib": PROVIDER, "unit.dylib": second})
        self.assertEqual(len(findings), 1)
        self.assertIn("gpu-runtime coordinator is defined by 2 images", findings[0])

    def test_second_dawn_proc_table_fails(self) -> None:
        second = UNIT.replace("_dawnProcSetProcs U", "_dawnProcSetProcs t 50 4")
        findings = self.run_census({"provider.dylib": PROVIDER, "unit.dylib": second})
        self.assertTrue(any("Dawn proc table is defined by 2 images" in f for f in findings), findings)

    def test_elf_names_count_the_same(self) -> None:
        # ELF names carry no added underscore.
        elf = {name: listing.replace("__ZN", "_ZN").replace("\n_dawn", "\ndawn")
               for name, listing in (("provider.so", PROVIDER), ("unit.so", UNIT))}
        self.assertEqual(self.run_census(elf), [])
        elf["unit.so"] += f"{COORDINATOR[1:]} t 40 10\n"
        findings = self.run_census(elf)
        self.assertEqual(len(findings), 1)
        self.assertIn("gpu-runtime coordinator is defined by 2 images", findings[0])

    def test_no_owner_fails_so_a_wrong_image_list_is_visible(self) -> None:
        findings = self.run_census({"unit.dylib": UNIT})
        self.assertEqual(len(findings), 2)

    def test_stripped_provider_uses_bound_link_map_and_still_rejects_second_owner(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "provider.map"
            path.write_text("# Path: /build/provider.dylib\n# Arch: arm64\n"
                            "# Object files:\n[ 1] /build/provider.o\n# Sections:\n# Symbols:\n"
                            f"0x100\t0x10\t[ 1] {COORDINATOR}\n"
                            "0x200\t0x10\t[ 1] _dawnProcSetProcs\n"
                            "0x300\t0x10\t[ 1] _export\n")
            provider = Path("provider.dylib")
            unit = Path("unit.dylib")
            with mock.patch.object(census.provider_proof, "architectures", return_value=["arm64"]), \
                 mock.patch.object(census.provider_proof, "export_offsets", return_value={"_export": 0x300}):
                def run(second=UNIT):
                    return census.census([provider, unit],
                        nm=lambda image: "_export T 300 10\n" if image == provider else second,
                        provider=provider, provider_maps=[path])
                self.assertEqual(run(), [])
                self.assertTrue(run(UNIT + f"{COORDINATOR} t 100 10\n"))
                good = path.read_text()
                path.write_text(good.replace("0x300", "0x400"))
                with self.assertRaisesRegex(census.provider_proof.InspectionError, "another address"):
                    run()
                path.write_text(good.replace("arm64", "x86_64"))
                with self.assertRaises(census.provider_proof.InspectionError):
                    run()
                path.write_text(good.replace(f"0x100\t0x10\t[ 1] {COORDINATOR}\n", ""))
                with self.assertRaisesRegex(RuntimeError, "no gpu-runtime coordinator"):
                    run()
        script = (HERE / "RunMirrorConsumer.cmake").read_text()
        self.assertIn('list(APPEND _gpu_census_args "--provider-map=${_map}")', script)

    def test_the_linux_consumer_runs_the_census_over_the_installed_libraries(self) -> None:
        script = (HERE / "RunPortableMirrorConsumer.cmake").read_text()
        self.assertRegex(script, r'gpu_runtime_census\.py" \$\{_libraries\}\)')
        self.assertIn("NOT CHECKED on Windows: gpu-runtime census", script)

    def test_undefined_references_do_not_count(self) -> None:
        self.assertEqual(census.defined_symbols("_a U\n_b u\n_c w\n_d T 0 1\n"), {"_d"})


if __name__ == "__main__":
    unittest.main()
