#!/usr/bin/env python3
"""Compile an installed simulator AUv3 consumer; run it only with --run-runtime."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
MARKER = "AUv3 attach, resize and teardown: ok"


def stage_consumer(destination: Path) -> None:
    """Copy test inputs only, with no library implementation or source-tree links."""
    destination.mkdir(parents=True)
    inputs = (
        ROOT / "tools/mirror/consumer/ios-installed/CMakeLists.txt",
        ROOT / "tools/framework-tests/ios_au_editor_controller_test.mm",
        ROOT / "tools/mirror/consumer/ios-auv3/run_ios_sim.sh",
    )
    staged_support = Path(__file__).resolve().parent / "consumer"
    if staged_support.is_dir():
        inputs = tuple(staged_support / path.name for path in inputs)
    for source in inputs:
        shutil.copyfile(source, destination / source.name)


def configure_command(source: Path, build: Path, prefix: Path) -> list[str]:
    return ["cmake", "-S", str(source), "-B", str(build), "-G", "Xcode",
            "-DCMAKE_SYSTEM_NAME=iOS", "-DCMAKE_OSX_SYSROOT=iphonesimulator",
            "-DCMAKE_OSX_ARCHITECTURES=arm64", "-DCMAKE_OSX_DEPLOYMENT_TARGET=16.0",
            "-DCMAKE_XCODE_ATTRIBUTE_CODE_SIGNING_ALLOWED=NO",
            f"-DVELLUM_SDK_PREFIX={prefix}"]


def device_refused(result: subprocess.CompletedProcess[str]) -> bool:
    return result.returncode != 0 and "iOS SDK family mismatch" in result.stdout + result.stderr


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    print(result.stdout, end="")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--device-prefix", type=Path, required=True)
    parser.add_argument("--work-directory", type=Path, required=True,
                        help="new directory outside both source checkouts and SDK prefixes")
    parser.add_argument("--stage-only", action="store_true")
    parser.add_argument("--run-runtime", action="store_true",
                        help="requires an approved simulator/GPU host")
    args = parser.parse_args()
    prefix, device = args.prefix.resolve(), args.device_prefix.resolve()
    work = args.work_directory.resolve()
    if args.stage_only and args.run_runtime:
        parser.error("--stage-only and --run-runtime are mutually exclusive")
    forbidden = [prefix, device]
    if (ROOT / ".git").exists():
        forbidden.append(ROOT)
    if any(work.is_relative_to(path) for path in forbidden):
        parser.error("work directory must be outside the source checkout and SDK prefixes")
    for path in (prefix, device):
        if not (path / "lib/cmake/Vellum/VellumConfig.cmake").is_file():
            parser.error(f"missing installed Vellum package in {path}")
    work.mkdir(parents=True, exist_ok=False)
    source, build = work / "consumer", work / "build"
    stage_consumer(source)
    if args.stage_only:
        shutil.copyfile(__file__, work / "ios_installed_consumer.py")
        return
    # Only a family refusal counts. Missing packages or toolchains are failures.
    negative = subprocess.run(configure_command(source, work / "device-refusal", device),
                              capture_output=True, text=True, check=False)
    (work / "device-refusal.log").write_text(negative.stdout + negative.stderr)
    if not device_refused(negative):
        raise RuntimeError("the iPhoneOS package was not refused for an iOS SDK family mismatch")
    run(configure_command(source, build, prefix))
    run(["cmake", "--build", str(build), "--config", "Release",
         "--target", "vellum-installed-ios-auv3"])
    receipt = {"device_archive_refused": True, "installed_consumer_compiled": True,
               "simulator_runtime": "not-run", "signed_device_runtime": "not-run"}
    if args.run_runtime:
        app = build / "Release-iphonesimulator/vellum-installed-ios-auv3.app"
        for relative in ("lib", "mirror/lib"):
            shutil.copytree(prefix / relative, app / "sdk" / relative)
        result = run(["/bin/sh", str(source / "run_ios_sim.sh"), str(app)])
        if MARKER not in result.stdout:
            raise RuntimeError("simulator exited without the AUv3 acceptance marker")
        receipt["simulator_runtime"] = "passed"
    (work / "result.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    main()
