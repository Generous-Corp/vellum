#!/usr/bin/env python3
"""Run and summarize the first-frame latency harness on a macOS GPU host."""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
from pathlib import Path
from typing import Any

STAGES = (
    "adapter_device_creation",
    "dawn_shader_work",
    "graphite_pipeline_compilation",
    "first_present",
    "offscreen_readback",
)
MODES = ("cold", "warm", "cache-disabled")


def validate_sample(sample: dict[str, Any]) -> None:
    if sample.get("schema") != "vellum.first-frame-latency.v1":
        raise ValueError("sample has an unknown schema")
    if sample.get("mode") not in MODES:
        raise ValueError("sample has an unknown mode")
    if sample.get("presented") is not True:
        raise ValueError("sample did not present a frame")
    timings = sample.get("timings_ms")
    if not isinstance(timings, dict):
        raise ValueError("sample has no timings_ms object")
    for stage in STAGES:
        value = timings.get(stage)
        if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f"sample has an invalid {stage} timing")


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def summarize(samples: list[dict[str, Any]]) -> dict[str, Any]:
    for sample in samples:
        validate_sample(sample)
    grouped: dict[str, list[dict[str, Any]]] = {mode: [] for mode in MODES}
    for sample in samples:
        grouped[sample["mode"]].append(sample)
    if any(not values for values in grouped.values()):
        missing = ", ".join(mode for mode, values in grouped.items() if not values)
        raise ValueError(f"missing samples for {missing}")
    modes: dict[str, Any] = {}
    for mode, values in grouped.items():
        stages: dict[str, Any] = {}
        for stage in STAGES:
            numbers = [float(value["timings_ms"][stage]) for value in values]
            stages[stage] = {
                "median_ms": statistics.median(numbers),
                "p90_ms": percentile(numbers, 0.90),
            }
        modes[mode] = {
            "samples": len(values),
            "backend": values[0]["backend"],
            "device": values[0]["device"],
            "sandboxed": values[0]["sandboxed"],
            "stages": stages,
        }
    return {"schema": "vellum.first-frame-latency.summary.v1", "modes": modes}


def write_report(summary: dict[str, Any], path: Path) -> None:
    lines = ["# Vellum first-frame latency", "", "Each value is in milliseconds.", ""]
    for mode in MODES:
        entry = summary["modes"][mode]
        lines.append(f"## {mode}")
        lines.append("")
        lines.append(f"Samples: {entry['samples']}. Backend: {entry['backend']}. Device: {entry['device']}. Sandboxed: {entry['sandboxed']}.")
        lines.append("")
        lines.append("| Stage | Median | p90 |")
        lines.append("| --- | ---: | ---: |")
        for stage in STAGES:
            values = entry["stages"][stage]
            lines.append(f"| {stage} | {values['median_ms']:.2f} | {values['p90_ms']:.2f} |")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def run_samples(harness: Path, output_dir: Path, repetitions: int) -> list[dict[str, Any]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    samples: list[dict[str, Any]] = []
    for mode in MODES:
        for index in range(repetitions):
            output = output_dir / f"{mode}-{index + 1}.json"
            environment = os.environ.copy()
            environment["VELLUM_FIRST_FRAME_MODE"] = mode
            if mode == "cache-disabled":
                environment["VELLUM_DAWN_BLOB_CACHE"] = "0"
            environment["VELLUM_FIRST_FRAME_SAMPLE"] = str(output)
            subprocess.run([str(harness)], check=True, env=environment)
            sample = json.loads(output.read_text(encoding="utf-8"))
            validate_sample(sample)
            samples.append(sample)
    return samples


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--harness", type=Path)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--json", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.samples < 2:
        parser.error("--samples must be at least 2")
    if not args.harness:
        parser.error("--harness is required for a measurement run")
    summary = summarize(run_samples(args.harness, args.output_dir, args.samples))
    args.json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    write_report(summary, args.report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
