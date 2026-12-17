#!/usr/bin/env python3
"""scratch_dir tolerates a file that appears while its directory is removed."""

from __future__ import annotations

import errno
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.append(str(Path(__file__).resolve().parent))  # -I drops the script dir; append keeps the standard library first
from scratch_dir import scratch_dir


def refuse_the_final_rmdir(real_rmdir):
    """os.rmdir as seen when a .DS_Store lands just before the directory goes."""
    def rmdir(path, *args, **kwargs):
        raise OSError(errno.ENOTEMPTY, "Directory not empty", os.fspath(path))
    return rmdir


class ScratchDirTests(unittest.TestCase):
    def test_a_late_file_does_not_fail_the_cleanup(self) -> None:
        with mock.patch("os.rmdir", refuse_the_final_rmdir(os.rmdir)):
            with scratch_dir() as name:
                (Path(name) / "sub").mkdir()
        # Reaching here is the assertion: no OSError escaped the with block.

    def test_the_stock_directory_fails_the_same_way(self) -> None:
        # Control: this is the failure scratch_dir exists to avoid.
        with mock.patch("os.rmdir", refuse_the_final_rmdir(os.rmdir)):
            with self.assertRaises(OSError):
                with tempfile.TemporaryDirectory() as name:
                    (Path(name) / "sub").mkdir()

    def test_an_explicit_choice_is_respected(self) -> None:
        with mock.patch("os.rmdir", refuse_the_final_rmdir(os.rmdir)):
            with self.assertRaises(OSError):
                with scratch_dir(ignore_cleanup_errors=False) as name:
                    (Path(name) / "sub").mkdir()

    def test_the_directory_is_removed_when_nothing_interferes(self) -> None:
        with scratch_dir() as name:
            kept = Path(name)
            (kept / "a.txt").write_text("x", encoding="utf-8")
        self.assertFalse(kept.exists())


if __name__ == "__main__":
    unittest.main()
