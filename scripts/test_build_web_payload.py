#!/usr/bin/env python3
"""vellum_add_web_editor refuses a wrong call."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_web_payload  # noqa: E402


class EditorHelper(unittest.TestCase):
    """vellum_add_web_editor checks its arguments before it makes a target, which a script cannot."""

    def call(self, arguments: str) -> str:
        helper = build_web_payload.REPO / "web/host/cmake/VellumWebViewEditor.cmake"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "other").mkdir()
            for name in ("a.txt", "b.txt", "other/a.txt"):
                (root / name).write_text("x")
            script = root / "call.cmake"
            script.write_text(f'include("{helper.as_posix()}")\nvellum_add_web_editor(e {arguments})\n')
            result = subprocess.run(["cmake", "-P", str(script)], cwd=root, text=True, capture_output=True, check=False)
            self.assertNotEqual(result.returncode, 0)
            return " ".join(result.stderr.split())

    def test_a_wrong_call_is_refused(self) -> None:
        self.assertIn("add_executable command is not scriptable",
                      self.call("SOURCES a.cpp EXPORTED_FUNCTIONS open ASSETS a.txt b.txt"))
        for arguments, message in (
            ("", "SOURCES is required"),
            ("a.cpp SOURCES a.cpp", "unexpected or empty: a.cpp"),
            ("SOURCES a.cpp ASSETS", "unexpected or empty: ASSETS"),
            ("SOURCES a.cpp ASSETS absent.txt", "no asset file"),
            ("SOURCES a.cpp ASSETS other", "no asset file"),
            ("SOURCES a.cpp ASSETS a.txt other/a.txt", "two assets are named a.txt"),
        ):
            with self.subTest(arguments):
                self.assertIn(message, self.call(arguments))


if __name__ == "__main__":
    unittest.main()
