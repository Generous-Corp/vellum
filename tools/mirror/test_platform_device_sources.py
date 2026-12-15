"""The GPU device unit each platform record compiles is all in the landed mirror.

On macOS the device unit forwards to gpu-runtime, but the Linux and Windows
records were exported where Pulp still compiles its own device sources, so
Configure stops with "is not in the landed mirror" until the ports ledger
carries each one. Checked here, against the checked-in records and framework/,
so a missing source fails before a platform build reaches Configure.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))

import framework_ports  # noqa: E402
import mirror_package  # noqa: E402
import platform_closures  # noqa: E402

UNIT = "gpu-device-api"
# Device inputs another open port carries: absent until it merges, never required to stay absent.
PORTED_ELSEWHERE = {
    "core/render/src/gpu_startup_report.cpp": "Generous-Corp/vellum#1138",
    "core/canvas/src/skia_chromium_raw_ptr_compat.cpp": "Generous-Corp/vellum#1139",
}


def missing_device_inputs(repo: Path) -> list[str]:
    """Each record's device-unit sources and files that framework/ lacks, as 'platform: path'."""
    rows, errors = framework_ports.load(repo)
    if errors:
        raise AssertionError(errors)
    removed = {row["framework_path"] for row in rows if row["change"] == "removed"}
    missing = []
    for platform in sorted(platform_closures.index(repo)):
        _, units = platform_closures.load_record(repo, platform)
        for unit, closure in units:
            if unit != UNIT:
                continue
            paths = [source for target in closure.get("targets", []) for source in target.get("sources", [])]
            paths += [entry if isinstance(entry, str) else entry["path"] for entry in closure.get("files", [])]
            for path in sorted(set(paths)):
                if (not path.startswith("core/") or path in PORTED_ELSEWHERE
                        or mirror_package.ledger_removed(repo, path, removed)):
                    continue
                if not mirror_package.mirrored(repo, path).is_file():
                    missing.append(f"{platform}: {path}")
    return missing


class PlatformDeviceSourcesTest(unittest.TestCase):
    def test_every_recorded_device_input_is_in_the_landed_mirror(self) -> None:
        self.assertEqual(missing_device_inputs(REPO), [])


if __name__ == "__main__":
    unittest.main()
