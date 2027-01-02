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
START_ATTEMPTS = 3


class RunnerDidNotStart(Exception):
    """No test ran, so nothing is known about the app."""


def run(command: list[str], **options) -> str:
    result = subprocess.run(command, capture_output=True, text=True, check=False, **options)
    if result.returncode:
        text = result.stdout + result.stderr
        errors = [line for line in text.splitlines() if re.search(r"error:|^Undefined|^  \"", line)]
        raise RuntimeError(f"{' '.join(command[:4])} failed:\n" + ("\n".join(errors[-40:]) or text[-4000:]))
    return result.stdout


def newest_ios_runtime(listing: str, model: str) -> str:
    """Return the newest iOS runtime that can run the model. Some runtimes are for one iPhone only."""
    runtimes = [entry for entry in json.loads(listing)["runtimes"]
                if entry["isAvailable"] and ".iOS-" in entry["identifier"]
                and any(kind["identifier"] == DEVICE_TYPE + model for kind in entry["supportedDeviceTypes"])]
    if not runtimes:
        raise RuntimeError(f"no installed iOS simulator runtime can run {model}")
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


# How each test must fail in the run with the broken app. The first draws a cyan corner. The
# others keep their GPU, so the white card stays where the mark of the first new GPU belongs.
_LIGHT = r"2(?:4[7-9]|5[0-5])"
BROKEN_APP_FAILURES = {
    "testWindowDrawsAndAnimates": rf"window-portrait: corner 0 of \d+x\d+ is [0-8],{_LIGHT},{_LIGHT}\b",
    "testWindowReplacesALostGpu": rf"lost-replaced-1 is {_LIGHT},{_LIGHT},{_LIGHT}\b",
    "testEditorReplacesALostGpu": rf"lost-editor-replaced-1 is {_LIGHT},{_LIGHT},{_LIGHT}\b",
}


def accepted_broken_app(output: str, status: int) -> str | None:
    """Why the run with the broken app is not the expected failure, or None. A runner that
    never started or crashed, or a test that failed for another reason, does not show that the checks work.
    The runner ends with status 0 when a test fails and the suite finishes."""
    if status:
        return f"with the broken app the test runner ended with status {status}"
    results = re.findall(r"Test Case '-\[RuntimeTests (\w+)\]' (passed|failed|skipped)", output)
    if sorted(results) != sorted((name, "failed") for name in BROKEN_APP_FAILURES):
        return f"with the broken app the tests reported {results}, not one failure each"
    for name, reason in BROKEN_APP_FAILURES.items():
        if not re.search(rf"error: -\[RuntimeTests {name}\] : .*{reason}", output):
            return f"with the broken app {name} failed for another reason"
    count = len(BROKEN_APP_FAILURES)
    if not re.search(rf"^Test Suite 'All tests' failed at .*\s+Executed {count} tests, with {count} failures \(0 unexpected\)",
                     output, re.MULTILINE):
        return "with the broken app the test suite did not finish"
    return None


# What XCTest prints only once a test runs: its start, steps, assertions and result, and the
# suite's result. A log can be cut off anywhere, so each of them counts.
TEST_RAN = re.compile(r"Test Case '|-\[RuntimeTests\b|\bui_tests\.m:\d+|Start Test at |"
                      r"Test Suite '[^'\n]*' (?:passed|failed)|Executed \d+ tests?\b")


def start_failure(output: str) -> str | None:
    """Why XCTest began no test at all, or None when anything shows that one began."""
    if TEST_RAN.search(output):
        return None
    reason = re.search(r"Failed to initialize for UI testing: .*?(?= UserInfo=|$)", output, re.MULTILINE)
    return reason.group(0) if reason else "it ended without a reason"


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
    # A new simulator can be too busy to start the runner. Only that is tried again: once
    # a test has begun, its result stands.
    for attempt in range(1, START_ATTEMPTS + 1):
        with log.open("w") as output:
            status = subprocess.run(["xcrun", "simctl", "launch", "--console-pty", "--terminate-running-process",
                                     device, RUNNER], stdout=output, stderr=subprocess.STDOUT, env=environment,
                                    timeout=TIMEOUT, check=False).returncode
        failure = start_failure(log.read_text(errors="replace"))
        if not failure:
            break
        print(f"attempt {attempt} of {START_ATTEMPTS}: the test runner did not start: {failure}", flush=True)
        subprocess.run(["xcrun", "simctl", "io", device, "screenshot", str(evidence / f"start-{attempt}.png")],
                       capture_output=True, check=False)
        shutil.copyfile(log, evidence / f"start-{attempt}.log")
    else:
        raise RunnerDidNotStart(failure)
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
    listing = run(["xcrun", "simctl", "list", "runtimes", "-j"])
    expected = test_names((SOURCES / "ui_tests.m").read_text())
    failures = {}
    unstarted = {}
    for model in args.device_type or ["iPhone-17", "iPad-A16"]:
        evidence = work / model
        evidence.mkdir()
        device = run(["xcrun", "simctl", "create", f"vellum-runtime-{os.getpid()}-{model}",
                      DEVICE_TYPE + model, newest_ios_runtime(listing, model)]).split()[-1]
        try:
            output, status, broken, broken_status = drive(device, products, evidence)
        except RunnerDidNotStart as error:
            print(f"{model}: no test ran, evidence in {evidence}")
            unstarted[model] = str(error)
            continue
        finally:
            subprocess.run(["xcrun", "simctl", "shutdown", device], capture_output=True, check=False)
            subprocess.run(["xcrun", "simctl", "delete", device], capture_output=True, check=False)
        for line in output.splitlines():
            if "VoiceOver hosted" in line:
                print(line)
        missing = unmet(expected, output)
        print(f"{model}: {len(expected) - len(missing)} of {len(expected)} tests passed, evidence in {evidence}")
        if problem := unfinished(output, status):
            missing.append(problem)
        if problem := accepted_broken_app(broken, broken_status):
            missing.append(problem)
        else:
            print(f"{model}: {', '.join(BROKEN_APP_FAILURES)} failed as they must with the broken app")
        if missing:
            failures[model] = missing
    errors = [f"error: {model}: the simulator's test runner did not start, so no test ran: {reason}"
              for model, reason in unstarted.items()]
    if failures:
        errors.append(f"error: not passed: {json.dumps(failures)}")
    if errors:
        raise SystemExit("\n".join(errors))


if __name__ == "__main__":
    main()
