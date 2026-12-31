#!/usr/bin/env python3
"""Link an app and its AUv3 extension against the installed iOS SDKs, device and simulator.

The device build shows that the archives link; nothing here runs on a device.
The AUv3 controller test runs in a simulator only with --run-runtime.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR / "sterile-support" if (SCRIPT_DIR / "sterile-support").is_dir() else SCRIPT_DIR.parent
MINIMUM_IOS = "16.3"
CONSUMER_FILES = ("CMakeLists.txt", "ExtensionInfo.plist.in", "extension_main.mm",
                  "other_skia.cpp", "other_skia.hpp", "second_skia_main.mm")
FRAMEWORK_SOURCES = ("ios_au_editor_controller_test.mm", "ios_installed_app_test.mm")
APPS = ("vellum-installed-ios-auv3", "vellum-installed-ios-app")
EXTENSION = "vellum-installed-ios-app.app/PlugIns/vellum-installed-ios-extension.appex/vellum-installed-ios-extension"
CONTROLLER_CLASS = "_OBJC_CLASS_$_VellumAUv3EditorController"
MARKER = "AUv3 attach, resize and teardown: ok"


def stage_consumer(destination: Path) -> None:
    """Copy test inputs only, with no library implementation or source-tree links."""
    destination.mkdir(parents=True)
    inputs = (
        *(ROOT / "tools/mirror/consumer/ios-installed" / name for name in CONSUMER_FILES),
        *(ROOT / "tools/framework-tests" / name for name in FRAMEWORK_SOURCES),
        ROOT / "tools/mirror/consumer/ios-auv3/run_ios_sim.sh",
    )
    staged_support = Path(__file__).resolve().parent / "consumer"
    if staged_support.is_dir():
        inputs = tuple(staged_support / path.name for path in inputs)
    for source in inputs:
        shutil.copyfile(source, destination / source.name)


def configure_command(source: Path, build: Path, prefix: Path, sdk: str = "iphonesimulator") -> list[str]:
    return ["cmake", "-S", str(source), "-B", str(build), "-G", "Xcode",
            "-DCMAKE_SYSTEM_NAME=iOS", f"-DCMAKE_OSX_SYSROOT={sdk}",
            "-DCMAKE_OSX_ARCHITECTURES=arm64", f"-DCMAKE_OSX_DEPLOYMENT_TARGET={MINIMUM_IOS}",
            "-DCMAKE_XCODE_ATTRIBUTE_CODE_SIGNING_ALLOWED=NO",
            f"-DVELLUM_SDK_PREFIX={prefix}"]


def family_refused(result: subprocess.CompletedProcess[str]) -> bool:
    return result.returncode != 0 and "iOS SDK family mismatch" in result.stdout + result.stderr


def build_command(build: Path, target: str) -> list[str]:
    return ["cmake", "--build", str(build), "--config", "Release", "--target", target]


# What Xcode 27 prints for a duplicate symbol: its name, then one line for each file that defines it.
#     duplicate symbol 'SkCanvas::~SkCanvas()' in:
#         /path/libother-skia.a[2](other_skia.o)
DUPLICATE_OWNER = r" {4}/[^\n:'\"()]*\.a(?:\[\d+\])?\([^\n:'\"()/]+\)(?:\n|\Z)"
DUPLICATE_SKCANVAS = re.compile(rf"^duplicate symbol 'SkCanvas::[^'\n]*' in:\n((?:{DUPLICATE_OWNER})+)", re.M)


def second_skia_refused(result: subprocess.CompletedProcess[str]) -> bool:
    """The link failed because Vellum's provider and the other Skia both define SkCanvas."""
    # Only those exact lines count, up to the first line that names no owner. Older linkers print
    # them as a warning, which a build that failed for another reason can hold too.
    if result.returncode == 0:
        return False
    for stream in (result.stdout, result.stderr):
        for owners in DUPLICATE_SKCANVAS.findall(stream):
            names = re.findall(r"/([^/\n]+\.a)(?:\[\d+\])?\([^\n]*\)$", owners, re.M)
            if "libother-skia.a" in names and any(re.fullmatch(r"libvellum-skia-dawn-provider[\w-]*\.a", name)
                                                  for name in names):
                return True
    return False


def linker_report(result: subprocess.CompletedProcess[str]) -> str:
    """The end of a build's output, for a failure message."""
    return "\n".join((result.stdout + result.stderr).splitlines()[-40:])


def self_contained(libraries: str) -> bool:
    """Whether `otool -L` output names only system libraries."""
    loaded = [line.strip().split(" (")[0] for line in libraries.splitlines()[1:] if line.strip()]
    return bool(loaded) and all(path.startswith(("/System/Library/", "/usr/lib/")) for path in loaded)


def link_consumers(source: Path, build: Path, prefix: Path, sdk: str) -> Path:
    """Build the app with its extension, check both binaries, and return the products directory."""
    run(configure_command(source, build, prefix, sdk))
    for target in APPS:
        run(build_command(build, target))
    products = build / f"Release-{sdk}"
    extension = products / EXTENSION
    for binary in (*(products / f"{name}.app" / name for name in APPS), extension):
        if not self_contained(run(["xcrun", "otool", "-L", str(binary)]).stdout):
            raise RuntimeError(f"{binary.name} loads a library that is not part of iOS")
    if CONTROLLER_CLASS not in subprocess.run(["xcrun", "nm", str(extension)], capture_output=True,
                                              text=True, check=True).stdout:
        raise RuntimeError("the extension lost the controller class its Info.plist names")
    for order in ("first", "last"):
        refused = subprocess.run(build_command(build, f"vellum-installed-ios-second-skia-{order}"),
                                 capture_output=True, text=True, check=False)
        (build / f"second-skia-{order}.log").write_text(refused.stdout + refused.stderr)
        if not second_skia_refused(refused):
            raise RuntimeError(f"a second Skia ({order} on the link line) was not refused as a duplicate; "
                               f"the build exited {refused.returncode}:\n{linker_report(refused)}")
    return products


def validate_sdk(source: Path, work: Path, prefix: Path, sdk: str) -> Path:
    """Require the other iOS SDK to be refused, then link the consumers. Returns the products directory."""
    work.mkdir()
    other = "iphoneos" if sdk == "iphonesimulator" else "iphonesimulator"
    # Only a family refusal counts. Missing packages or toolchains are failures.
    negative = subprocess.run(configure_command(source, work / "refusal", prefix, other),
                              capture_output=True, text=True, check=False)
    (work / "refusal.log").write_text(negative.stdout + negative.stderr)
    if not family_refused(negative):
        raise RuntimeError(f"the {sdk} package was not refused by an {other} build")
    return link_consumers(source, work / "build", prefix, sdk)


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
    source = work / "consumer"
    stage_consumer(source)
    if args.stage_only:
        shutil.copyfile(__file__, work / "ios_installed_consumer.py")
        return
    products = validate_sdk(source, work / "simulator", prefix, "iphonesimulator")
    validate_sdk(source, work / "device", device, "iphoneos")
    receipt = {"other_sdk_refused": True, "installed_consumer_compiled": True,
               "app_and_extension_linked": ["iphonesimulator", "iphoneos"], "second_skia_refused": True,
               "simulator_runtime": "not-run", "signed_device_runtime": "not-run"}
    if args.run_runtime:
        app = products / "vellum-installed-ios-auv3.app"
        result = run(["/bin/sh", str(source / "run_ios_sim.sh"), str(app)])
        if MARKER not in result.stdout:
            raise RuntimeError("simulator exited without the AUv3 acceptance marker")
        receipt["simulator_runtime"] = "passed"
    (work / "result.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    main()
