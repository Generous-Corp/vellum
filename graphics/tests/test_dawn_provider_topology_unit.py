#!/usr/bin/env python3
"""Unit tests for the ELF topology proof's relocation checks."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


MODULE_PATH = Path(__file__).with_name("test_dawn_provider_topology.py")
SPEC = importlib.util.spec_from_file_location("dawn_provider_topology", MODULE_PATH)
assert SPEC and SPEC.loader
topology = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(topology)


class ElfGotBindTest(unittest.TestCase):
    def test_mixed_got_relocation_kinds_count_as_one_symbol(self):
        readelf = "\n".join((
            "Relocation section '.rela.dyn'",
            "0000000000003fc0  0000000000000006 R_X86_64_GLOB_DAT 0000000000000000 dawn_entry@VER_1 + 0",
            "0000000000003fc8  0000000000000007 R_X86_64_JUMP_SLOT 0000000000000000 dawn_entry@VER_1 + 0",
            "0000000000003fd0  0000000000000008 R_X86_64_GOTPCRELX 0000000000000000 dawn_entry@VER_1 + 0",
        ))
        with (
            patch.object(topology, "run_text", return_value=readelf),
            patch.object(topology, "elf_imports", return_value=["dawn_entry"]),
        ):
            self.assertEqual(
                topology.elf_duplicate_got_binds(Path("provider.so")),
                ["dawn_entry"],
            )

    def test_stripped_non_provider_is_rejected_before_ownership_checks(self):
        host, gpu, provider = map(Path, ("host.so", "gpu.so", "provider.so"))
        with patch.object(
            topology,
            "has_symbol_table",
            side_effect=lambda path: path != host,
        ):
            with self.assertRaisesRegex(SystemExit, "host.so has no full symbol table"):
                topology.elf_main(host, gpu, provider, [])

    def test_stripped_provider_still_rejects_exact_symbols_in_other_images(self):
        host, gpu, provider = map(Path, ("host.so", "gpu.so", "provider.so"))
        definitions = {
            host: {"dawnProcSetProcs"},
            gpu: set(),
            provider: set(),
        }
        with (
            patch.object(topology, "has_symbol_table", side_effect=lambda path: path != provider),
            patch.object(topology, "elf_defined_symbols", side_effect=lambda path, **_: definitions[path]),
            patch.object(topology, "elf_imports", return_value=["imported_symbol"]),
            patch.object(topology, "elf_duplicate_got_binds", return_value=[]),
        ):
            with self.assertRaisesRegex(SystemExit, "host.so defines a second dawnProcSetProcs"):
                topology.elf_main(host, gpu, provider, [])

    def test_unrelated_get_procs_symbol_does_not_prove_dawn_ownership(self):
        host, gpu, provider = map(Path, ("host.so", "gpu.so", "provider.so"))
        definitions = {
            host: set(),
            gpu: set(),
            provider: {
                "dawnProcSetProcs",
                "dawnProcGetVersion",
                "_ZN6SkFont7setSizeEf",
                "SomeOtherGetProcs",
                "register_dawn_bootstrap",
            },
        }
        with (
            patch.object(topology, "has_symbol_table", return_value=True),
            patch.object(topology, "elf_defined_symbols", side_effect=lambda path, **_: definitions[path]),
            patch.object(topology, "elf_imports", return_value=["imported_symbol"]),
            patch.object(topology, "elf_duplicate_got_binds", return_value=[]),
        ):
            with self.assertRaisesRegex(SystemExit, "provider.so has incorrect dawn::native::GetProcs ownership"):
                topology.elf_main(host, gpu, provider, [])


if __name__ == "__main__":
    unittest.main()
