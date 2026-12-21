"""vellum-gpu is a forwarding DLL whose only symbol is its anchor; on Windows the anchor must be exported."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ANCHOR = Path(__file__).resolve().parent.parent.parent / "graphics" / "src" / "gpu_frontend_anchor.cpp"


def anchor_is_exported_on_windows(text: str) -> bool:
    return bool(re.search(r"#if defined\(_WIN32\)\s*__declspec\(dllexport\)\s*#endif\s*void gpu_frontend_anchor\(\)", text))


class GpuFrontendAnchorTest(unittest.TestCase):
    def test_the_anchor_is_exported_on_windows(self) -> None:
        self.assertTrue(anchor_is_exported_on_windows(ANCHOR.read_text(encoding="utf-8")))

    def test_the_check_refuses_an_unexported_anchor(self) -> None:
        # Control.
        self.assertFalse(anchor_is_exported_on_windows("void gpu_frontend_anchor() noexcept {}"))


if __name__ == "__main__":
    unittest.main()
