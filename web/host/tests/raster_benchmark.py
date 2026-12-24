#!/usr/bin/env python3
"""Compares Skia's scalar and SIMD WebAssembly archives: pixels and CPU painting time.

    raster_benchmark.py <scalar build>/web/host/tests/raster <SIMD build>/web/host/tests/raster

The pixels must be equal. The times are only printed.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import sys
import tempfile

from page_driver import Page, run

MODULE = "vellum-web-raster-benchmark"
TRIALS = 6


def timing(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    return {f"p{part}": round(ordered[math.ceil(part / 100 * len(ordered)) - 1], 2) for part in (50, 95)}


def verify(page: Page) -> None:
    trials: dict[str, list[dict]] = {"scalar": [], "simd": []}
    for trial in range(TRIALS):
        # Neither variant always runs first.
        for variant in sorted(trials, reverse=bool(trial % 2)):
            trials[variant].append(page.fixture(f"measure('{variant}', {trial})"))
    results = [result for runs in trials.values() for result in runs]
    wanted = results[0]["hashes"]
    page.check(all(result["painted"] for result in results), "every trial paints the blur and the text")
    page.check(len(set(wanted)) == len(wanted), "different frames have different pixels", wanted)
    page.check(all(result["hashes"] == wanted for result in results), "both variants paint the same pixels",
               {variant: runs[0]["hashes"] for variant, runs in trials.items()})
    print(json.dumps({"milliseconds": {variant: {
        "startup": timing([result["startup"] for result in runs]),
        "frame": timing([sample for result in runs for sample in result["frames"]]),
    } for variant, runs in trials.items()}}, indent=2))


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="vellum-raster-") as temporary:
        root = Path(temporary)
        for variant, built in zip(("scalar", "simd"), sys.argv[1:]):
            (root / variant).mkdir()
            for suffix in (".js", ".wasm"):
                shutil.copy2(Path(built) / f"{MODULE}{suffix}", root / variant)
        if len({(root / variant / f"{MODULE}.wasm").read_bytes() for variant in ("scalar", "simd")}) == 1:
            print("raster_benchmark: both folders hold the same module", file=sys.stderr)
            return 2
        shutil.copy2(Path(__file__).with_suffix(".html"), root / "index.html")
        return run(root, verify)


if __name__ == "__main__":
    raise SystemExit(main())
