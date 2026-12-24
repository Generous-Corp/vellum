#!/usr/bin/env python3
"""The parts of android_installed_consumer.py that need no Android SDK."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("android_installed_consumer",
                                              ROOT / "scripts/android_installed_consumer.py")
aic = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(aic)


class ArchiveTest(unittest.TestCase):
    def test_the_archive_digest_is_checked_before_unpacking(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "sdk.tar.gz"
            archive.write_bytes(b"not an SDK")
            with self.assertRaisesRegex(aic.CheckFailed, "SHA-256"):
                aic.unpack(archive, "0" * 64, Path(directory) / "out")
            self.assertFalse((Path(directory) / "out").exists())


class LibraryClosureTest(unittest.TestCase):
    def closure(self, needs):
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            for name in ("libvellum-gpu.so", "libvellum-extra.so"):
                (prefix / name).touch()
            original, aic.needed = aic.needed, lambda _, library: needs.get(library.name, [])
            try:
                return {path.name for path in
                        aic.runtime_libraries(Path("readelf"), prefix / "app.so", prefix)}
            finally:
                aic.needed = original

    def test_only_needed_libraries_are_packed(self) -> None:
        self.assertEqual(self.closure({"app.so": ["libvellum-gpu.so", "libc.so"]}),
                         {"app.so", "libvellum-gpu.so"})

    def test_a_library_nobody_ships_is_refused(self) -> None:
        with self.assertRaisesRegex(aic.CheckFailed, r"libvellum-gpu.so needs libc\+\+_shared.so"):
            self.closure({"app.so": ["libvellum-gpu.so"], "libvellum-gpu.so": ["libc++_shared.so"]})


if __name__ == "__main__":
    unittest.main()
