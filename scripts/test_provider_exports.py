#!/usr/bin/env python3
"""provider_exports keeps the provider's export list covering what consumers use."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import provider_exports as pe  # noqa: E402

VIEW = "__ZN6vellum4view4View8hit_testENS0_5PointE"
GUARD = "__ZGVZN6vellum7runtime8registryEvE8instance"
STATIC = "__ZZN6vellum7runtime8registryEvE8instance"
RUNTIME = "__ZN11gpu_runtime9bootstrapEv"

FIXUPS = f"""\
/tmp/consumer [arm64]:
    -fixups:
        segment         section          address             type   target
        __DATA_CONST    __const          0x00001000         rebase  0x00002000
        __DATA_CONST    __const          0x00001008           bind  libvellum-skia-dawn-provider-0123456789ab/{VIEW}
        __DATA_CONST    __got            0x00001010           bind  <weak-def-coalesce>/{STATIC}
        __DATA_CONST    __got            0x00001018           bind  <weak-def-coalesce>/{GUARD}
        __DATA_CONST    __got            0x00001020           bind  <weak-def-coalesce>/__Znwm
        __DATA_CONST    __got            0x00001028           bind  libc++/__ZTISt12length_error
"""


class OwnershipTests(unittest.TestCase):
    def test_vellum_and_gpu_runtime_symbols_are_owned(self) -> None:
        for symbol in (VIEW, GUARD, STATIC, RUNTIME, "__ZTVN6vellum4view4ViewE"):
            self.assertTrue(pe.owned(symbol), symbol)

    def test_runtime_and_system_symbols_are_not(self) -> None:
        for symbol in ("__Znwm", "__ZTISt12length_error", "_wgpuDeviceRelease", "_malloc"):
            self.assertFalse(pe.owned(symbol), symbol)


class NeededTests(unittest.TestCase):
    def needed(self, defined: set[str]) -> set[str]:
        def fake_run(cmd: list[str]) -> str:
            if cmd[0] == "nm":
                return "\n".join(sorted(defined)) + "\n"
            return FIXUPS
        with mock.patch.object(pe, "run", side_effect=fake_run):
            return pe.needed([Path("/tmp/consumer")], Path("/tmp/provider"))

    def test_bound_and_owned_coalesced_symbols_are_needed(self) -> None:
        self.assertEqual(self.needed({VIEW, STATIC, GUARD}), {VIEW, STATIC, GUARD})

    def test_a_coalesced_symbol_the_provider_does_not_define_is_not_needed(self) -> None:
        # Exporting a symbol the provider lacks would fail its link.
        self.assertEqual(self.needed({VIEW, STATIC}), {VIEW, STATIC})

    def test_coalesced_runtime_symbols_are_left_to_the_cpp_runtime(self) -> None:
        self.assertNotIn("__Znwm", self.needed({VIEW, STATIC, GUARD, "__Znwm"}))


class ConsumerTests(unittest.TestCase):
    def test_the_provider_and_copies_of_it_are_not_consumers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("libvellum-skia-dawn-provider-0123456789ab.dylib",
                         "duplicate-libvellum-skia-dawn-provider-0123456789ab.dylib"):
                path = Path(tmp) / name
                path.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(60))
                with mock.patch.object(pe.subprocess, "run") as run:
                    self.assertFalse(pe.links_provider(path))
                    run.assert_not_called()

    def test_sdk_libraries_are_consumers_without_linking_the_provider(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "libvellum-mirror-foundation-0123456789ab.dylib"
            path.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(60))
            self.assertTrue(pe.links_provider(path))


class LiteralPatternTests(unittest.TestCase):
    def test_a_literal_pattern_matches_only_its_symbol(self) -> None:
        import fnmatch
        pattern = pe.literal_pattern(VIEW)
        self.assertNotEqual(pattern, VIEW)
        self.assertTrue(fnmatch.fnmatchcase(VIEW, pattern))
        self.assertFalse(fnmatch.fnmatchcase(VIEW + "x", pattern))
        self.assertFalse(fnmatch.fnmatchcase(VIEW[:-1], pattern))


class ExportListTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.manifests = root / "consumers"
        self.manifests.mkdir()
        (self.manifests / "a.symbols").write_text(f"{VIEW}\n{STATIC}\n", encoding="utf-8")
        (self.manifests / "b.symbols").write_text(f"{GUARD}\n_vellum_version\n", encoding="utf-8")
        self.exports = root / "provider.exports"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self) -> int:
        return pe.main(["write", "--manifests", str(self.manifests), "--out", str(self.exports)])

    def check(self) -> int:
        return pe.main(["check", "--manifests", str(self.manifests), "--exports", str(self.exports)])

    def test_the_written_list_covers_every_manifest(self) -> None:
        self.assertEqual(self.write(), 0)
        self.assertEqual(self.check(), 0)
        rules = pe.export_rules(self.exports)
        self.assertIn(pe.literal_pattern(VIEW), rules)
        self.assertIn(pe.literal_pattern(GUARD), rules)
        # The C entry points stay a pattern, not an enumerated list.
        self.assertIn("_vellum_*", rules)
        self.assertNotIn("_vellum_version", rules)

    def test_a_needed_symbol_missing_from_the_list_fails_the_check(self) -> None:
        self.write()
        text = self.exports.read_text(encoding="utf-8").replace(f"{pe.literal_pattern(STATIC)}\n", "")
        self.exports.write_text(text, encoding="utf-8")
        self.assertEqual(self.check(), 1)

    def test_a_list_that_differs_from_the_manifests_is_stale(self) -> None:
        self.write()
        (self.manifests / "c.symbols").write_text(f"{RUNTIME}\n", encoding="utf-8")
        argv = ["write", "--manifests", str(self.manifests), "--out", str(self.exports), "--check"]
        self.assertEqual(pe.main(argv), 1)
        self.assertEqual(self.check(), 1)
        self.write()
        self.assertEqual(pe.main(argv), 0)

    def test_a_build_check_needs_no_manifest_directory(self) -> None:
        self.write()
        absent_dir = Path(self.tmp.name) / "no-manifests"
        argv = ["check", "--manifests", str(absent_dir), "--exports", str(self.exports),
                "--build-dir", self.tmp.name, "--provider", "/tmp/provider"]
        with mock.patch.object(pe, "consumers", return_value=[Path("/tmp/consumer")]), \
                mock.patch.object(pe, "needed", return_value={VIEW}):
            self.assertEqual(pe.main(argv), 0)
        with mock.patch.object(pe, "consumers", return_value=[Path("/tmp/consumer")]), \
                mock.patch.object(pe, "needed", return_value={RUNTIME}):
            self.assertEqual(pe.main(argv), 1)

    def test_no_manifests_is_a_usage_error_not_a_pass(self) -> None:
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        with self.assertRaises(SystemExit):
            pe.main(["check", "--manifests", str(empty), "--exports", str(self.exports)])


class CommittedListTests(unittest.TestCase):
    def test_the_committed_list_matches_the_committed_manifests(self) -> None:
        self.assertEqual(pe.main(["write", "--check"]), 0)
        self.assertEqual(pe.main(["check"]), 0)


if __name__ == "__main__":
    unittest.main()
