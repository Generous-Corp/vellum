#!/usr/bin/env python3
"""Run an app built on the installed iOS simulator SDK, and judge it by touches and screenshots.

Creates its own simulator device, headless, and deletes it afterwards. The UI tests
start through simctl instead of xcodebuild, which refuses every simulator when the
host's CoreSimulator is older than its Xcode.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from ios_installed_consumer import MINIMUM_IOS

SOURCES = Path(__file__).resolve().parents[1] / "tools/mirror/consumer/ios-installed-runtime"
APP = "org.vellum.installed-ios-runtime"
RUNNER = f"{APP}.tests.xctrunner"
DEVICE_TYPE = "com.apple.CoreSimulator.SimDeviceType."
TIMEOUT = 1800


def run(command: list[str], **options) -> str:
    result = subprocess.run(command, capture_output=True, text=True, check=False, **options)
    if result.returncode:
        text = result.stdout + result.stderr
        errors = [line for line in text.splitlines() if re.search(r"error:|^Undefined|^  \"", line)]
        raise RuntimeError(f"{' '.join(command[:4])} failed:\n" + ("\n".join(errors[-40:]) or text[-4000:]))
    return result.stdout


def newest_ios_runtime(listing: str) -> str:
    runtimes = [entry for entry in json.loads(listing)["runtimes"]
                if entry["isAvailable"] and ".iOS-" in entry["identifier"]]
    if not runtimes:
        raise RuntimeError("no iOS simulator runtime is installed")
    return max(runtimes, key=lambda entry: [int(part) for part in entry["version"].split(".")])["identifier"]


def test_names(source: str) -> list[str]:
    return re.findall(r"^- \(void\)(test\w+) \{", source, re.MULTILINE)


def unmet(expected: list[str], output: str) -> list[str]:
    """The expected tests that did not report a pass. A crash or a skip is not a pass."""
    return [name for name in expected
            if not re.search(rf"Test Case '-\[RuntimeTests {name}\]' passed", output)]


def unfinished(output: str, status: int) -> str | None:
    """Why the test run as a whole did not succeed, or None. Every test can pass before the runner crashes."""
    if status:
        return f"the test runner ended with status {status}"
    if not re.search(r"^Test Suite 'All tests' passed at .*\s+Executed \d+ tests?, with 0 failures", output, re.MULTILINE):
        return "the test suite did not finish"
    return None


def accepted_broken_app(output: str, status: int) -> str | None:
    """Why the run with a wrong corner colour is not the expected failure, or None. A runner that
    never started or crashed, or a test that failed for another reason, does not show that the check works.
    The runner ends with status 0 when a test fails and the suite finishes."""
    if status:
        return f"with a wrong corner colour the test runner ended with status {status}"
    results = re.findall(r"Test Case '-\[RuntimeTests (\w+)\]' (passed|failed|skipped)", output)
    if results != [("testWindowDrawsAndAnimates", "failed")]:
        return f"with a wrong corner colour the tests reported {results}, not one failure"
    corner = re.search(r"window-portrait: corner 0 of \d+x\d+ is (\d+),(\d+),(\d+)", output)
    if not corner or not (int(corner[1]) <= 8 and int(corner[2]) >= 247 and int(corner[3]) >= 247):
        return "with a wrong corner colour the test failed for another reason"
    if not re.search(r"^Test Suite 'All tests' failed at .*\s+Executed 1 test, with 1 failure \(0 unexpected\)",
                     output, re.MULTILINE):
        return "with a wrong corner colour the test suite did not finish"
    return None


def build(prefix: Path, work: Path) -> Path:
    directory = work / "build"
    run(["cmake", "-S", str(SOURCES), "-B", str(directory), "-G", "Xcode", "-DCMAKE_SYSTEM_NAME=iOS",
         "-DCMAKE_OSX_SYSROOT=iphonesimulator", "-DCMAKE_OSX_ARCHITECTURES=arm64",
         f"-DCMAKE_OSX_DEPLOYMENT_TARGET={MINIMUM_IOS}", "-DCMAKE_XCODE_ATTRIBUTE_CODE_SIGN_IDENTITY=-",
         f"-DVELLUM_SDK_PREFIX={prefix}"])
    run(["cmake", "--build", str(directory), "--config", "Release"])
    return directory / "Release-iphonesimulator"


def drive(device: str, products: Path, evidence: Path) -> tuple[str, int, str, int]:
    run(["xcrun", "simctl", "boot", device])
    run(["xcrun", "simctl", "bootstatus", device, "-b"], timeout=TIMEOUT)
    for app in ("vellum-runtime-app.app", "vellum-runtime-tests-Runner.app"):
        run(["xcrun", "simctl", "install", device, str(products / app)])
    platform = Path(run(["xcrun", "--sdk", "iphonesimulator", "--show-sdk-platform-path"]).strip()) / "Developer"
    environment = dict(
        os.environ,
        SIMCTL_CHILD_DYLD_FRAMEWORK_PATH=f"{platform}/Library/Frameworks:{platform}/Library/PrivateFrameworks",
        SIMCTL_CHILD_DYLD_LIBRARY_PATH=f"{platform}/usr/lib")
    log = evidence / "tests.log"
    with log.open("w") as output:
        status = subprocess.run(["xcrun", "simctl", "launch", "--console-pty", device, RUNNER], stdout=output,
                                stderr=subprocess.STDOUT, env=environment, timeout=TIMEOUT, check=False).returncode
    # Simulator processes cannot open files on every host volume, so each app writes in
    # its own container.
    for bundle in (APP, RUNNER):
        container = Path(run(["xcrun", "simctl", "get_app_container", device, bundle, "data"]).splitlines()[-1])
        for path in (container / "Documents").iterdir():
            if path.suffix in (".log", ".png"):
                shutil.copyfile(path, evidence / path.name)
    control = evidence / "broken-app.log"
    with control.open("w") as output:
        broken_status = subprocess.run(["xcrun", "simctl", "launch", "--console-pty", device, RUNNER], stdout=output,
                                       stderr=subprocess.STDOUT, timeout=TIMEOUT, check=False,
                                       env=dict(environment, SIMCTL_CHILD_RUNTIME_BREAK_APP="1")).returncode
    return log.read_text(errors="replace"), status, control.read_text(errors="replace"), broken_status


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True, help="extracted iOS simulator SDK")
    parser.add_argument("--work-directory", type=Path, required=True, help="new directory for the build and evidence")
    parser.add_argument("--device-type", action="append",
                        help="simulator model, repeatable (default: iPhone-17 and iPad-A16)")
    args = parser.parse_args()
    if not shutil.which("xcrun"):
        parser.error("xcrun is not on PATH")
    work = args.work_directory.resolve()
    work.mkdir(parents=True)
    products = build(args.prefix.resolve(), work)
    runtime = newest_ios_runtime(run(["xcrun", "simctl", "list", "runtimes", "-j"]))
    expected = test_names((SOURCES / "ui_tests.m").read_text())
    failures = {}
    for model in args.device_type or ["iPhone-17", "iPad-A16"]:
        evidence = work / model
        evidence.mkdir()
        device = run(["xcrun", "simctl", "create", f"vellum-runtime-{os.getpid()}-{model}",
                      DEVICE_TYPE + model, runtime]).split()[-1]
        try:
            output, status, broken, broken_status = drive(device, products, evidence)
        finally:
            subprocess.run(["xcrun", "simctl", "shutdown", device], capture_output=True, check=False)
            subprocess.run(["xcrun", "simctl", "delete", device], capture_output=True, check=False)
        missing = unmet(expected, output)
        print(f"{model}: {len(expected) - len(missing)} of {len(expected)} tests passed, evidence in {evidence}")
        if problem := unfinished(output, status):
            missing.append(problem)
        if problem := accepted_broken_app(broken, broken_status):
            missing.append(problem)
        else:
            print(f"{model}: testWindowDrawsAndAnimates failed as it must when the app draws a wrong corner")
        if missing:
            failures[model] = missing
    if failures:
        raise SystemExit(f"error: not passed: {json.dumps(failures)}")


if __name__ == "__main__":
    main()
