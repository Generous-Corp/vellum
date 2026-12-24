#!/usr/bin/env python3
"""gpu-runtime/include must be the tree the platform records were built against.

The macOS records compile against gpu-runtime's public headers at a recorded
commit, and the mirror refuses to configure when that folder differs. Without
this test the first sign is every macOS build failing to configure.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/mirror"))

import mirror_package  # noqa: E402

NAME = "vellum-gpu-runtime"
PREFIX = f"@external/{NAME}/"


def recorded_dependencies() -> dict[tuple[str, str], dict]:
    """Every (platform, pin) a platform record holds gpu-runtime to."""
    found: dict[tuple[str, str], dict] = {}
    for record in sorted((ROOT / "provenance/framework/platforms").glob("*/*.json")):
        closure = json.loads(record.read_text(encoding="utf-8"))
        for row in closure.get("external_inputs") or []:
            path = row.get("path", "")
            if not path.startswith(PREFIX):
                continue
            entry = found.setdefault(
                (record.parent.name, row["pin"]),
                {"pin": row["pin"], "source": row["source"], "files": {}})
            entry["files"][path[len(PREFIX):].split("/", 1)[1]] = row["sha256"]
    return found


class GpuRuntimeIncludePinTest(unittest.TestCase):
    def test_the_public_headers_match_every_platform_record(self):
        recorded = recorded_dependencies()
        self.assertTrue(recorded, "no platform record names gpu-runtime any more; remove this test")
        for (platform, _pin), entry in recorded.items():
            with self.subTest(platform=platform):
                try:
                    mirror_package.prepare_in_tree(NAME, entry, ROOT)
                except mirror_package.PlanError as error:
                    self.fail(
                        f"{error}\nDo not add or change anything under gpu-runtime/include: "
                        f"the {platform} records are built against it, so it would stop "
                        "configuring. Declare new functions in gpu-runtime/src/detail "
                        "instead, or land the header change with re-exported records.")


if __name__ == "__main__":
    unittest.main()
