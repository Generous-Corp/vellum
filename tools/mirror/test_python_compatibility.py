"""Checks for the Python version used while configuring Vellum."""

import ast
import shutil
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[2]
CONFIGURE_ENTRYPOINTS = (
    ROOT / "tools/mirror/mirror_package.py",
    ROOT / "scripts/build_notices_manifest.py",
    ROOT / "tools/mirror/runtime_source_untracked.py",
)


class PythonCompatibilityTest(unittest.TestCase):
    def test_configure_sources_do_not_pass_newline_to_path_text_methods(self):
        offenders = []
        for directory in (ROOT / "tools/mirror", ROOT / "tools/provenance"):
            for path in sorted(directory.glob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                        continue
                    if node.func.attr not in {"read_text", "write_text"}:
                        continue
                    if any(keyword.arg == "newline" for keyword in node.keywords):
                        offenders.append(f"{path}:{node.lineno}")
        self.assertEqual([], offenders, "Path.read_text/write_text newline= needs Python 3.10")

    def test_configure_entrypoints_run_with_python39_when_available(self):
        interpreter = sys.executable if sys.version_info[:2] == (3, 9) else shutil.which("python3.9")
        if interpreter is None:
            self.skipTest("Python 3.9 is not installed")
        for entrypoint in CONFIGURE_ENTRYPOINTS:
            with self.subTest(entrypoint=entrypoint):
                completed = subprocess.run(
                    [interpreter, "-I", str(entrypoint), "--help"],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(0, completed.returncode, completed.stderr)


if __name__ == "__main__":
    unittest.main()
