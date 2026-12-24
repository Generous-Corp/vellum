#!/usr/bin/env python3
"""Build an app from a packed arm64-v8a Android SDK.

The script unpacks the archive and builds one signed APK from it. A library that the
app needs and neither the SDK nor Android supplies fails the run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CONSUMER = ROOT / "tools/mirror/consumer/android-installed"
LIBRARY = "libvellum_installed_test.so"
ABI = "arm64-v8a"
API = 26
# Every library an app may load that the SDK does not ship. All are in the NDK's public list.
SYSTEM_LIBRARIES = frozenset({"libGLESv1_CM.so", "libGLESv2.so", "libandroid.so", "libc.so",
                              "libdl.so", "liblog.so", "libm.so", "libvulkan.so"})


class CheckFailed(RuntimeError):
    """The app or the SDK did not do what the check requires."""


def run(command: list[str | Path], **options) -> subprocess.CompletedProcess[str]:
    result = subprocess.run([str(part) for part in command], capture_output=True, text=True,
                            check=False, **options)
    if result.returncode != 0:
        raise CheckFailed(f"{Path(str(command[0])).name} failed ({result.returncode}):\n"
                          f"{(result.stdout + result.stderr)[-4000:]}")
    return result


# Building --------------------------------------------------------------------

def unpack(archive: Path, digest: str, destination: Path) -> Path:
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    if actual != digest:
        raise CheckFailed(f"{archive.name} has SHA-256 {actual}, not {digest}")
    destination.mkdir()
    with tarfile.open(archive) as stream:
        stream.extractall(destination, filter="data")
    configs = list(destination.glob("**/lib/cmake/Vellum/VellumConfig.cmake"))
    if len(configs) != 1:
        raise CheckFailed(f"{archive.name} holds {len(configs)} Vellum packages, not 1")
    return configs[0].parents[3]


def needed(readelf: Path, library: Path) -> list[str]:
    return re.findall(r"\(NEEDED\)\s+Shared library: \[(.+?)\]", run([readelf, "-d", library]).stdout)


def runtime_libraries(readelf: Path, app: Path, prefix: Path) -> list[Path]:
    """The app and every SDK library it needs. An unknown name is an SDK or app defect."""
    shipped = {path.name: path for path in prefix.rglob("*.so")}
    found: dict[str, Path] = {}
    pending = [app]
    while pending:
        library = pending.pop()
        if library.name in found:
            continue
        found[library.name] = library
        for name in needed(readelf, library):
            if name in shipped:
                pending.append(shipped[name])
            elif name not in SYSTEM_LIBRARIES:
                raise CheckFailed(f"{library.name} needs {name}, which the SDK does not ship")
    return list(found.values())


def build_apk(args: argparse.Namespace, prefix: Path, work: Path) -> Path:
    source, build = work / "consumer", work / "build"
    shutil.copytree(CONSUMER, source)
    run(["cmake", "-S", source, "-B", build, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
         f"-DCMAKE_TOOLCHAIN_FILE={args.ndk}/build/cmake/android.toolchain.cmake",
         f"-DANDROID_ABI={ABI}", f"-DANDROID_PLATFORM=android-{API}",
         f"-DVELLUM_SDK_PREFIX={prefix}"])
    run(["cmake", "--build", build, "--parallel", "4"])
    readelf = next((args.ndk / "toolchains/llvm/prebuilt").glob("*/bin/llvm-readelf"))
    libraries = runtime_libraries(readelf, build / LIBRARY, prefix)

    environment = {**os.environ, "JAVA_HOME": str(args.java_home)}
    java, tools = args.java_home / "bin", args.build_tools
    platform = args.platform / "android.jar"
    classes, stage = work / "classes", work / "apk"
    classes.mkdir()
    stage.mkdir()
    run([java / "javac", "--release", "11", "-classpath", platform, "-d", classes,
         *sorted((source / "java").rglob("*.java"))])
    run([tools / "d8", "--release", "--lib", platform, "--min-api", str(API), "--output", stage,
         *sorted(classes.rglob("*.class"))], env=environment)
    assets = work / "assets"
    shutil.copytree(prefix / "share/vellum/fonts", assets / "fonts")
    unsigned, aligned, apk = (work / name for name in ("unsigned.apk", "aligned.apk", "test.apk"))
    run([tools / "aapt2", "link", "-I", platform, "--manifest", source / "AndroidManifest.xml",
         "-A", assets, "-o", unsigned])
    # The SDK archive's files are dated 1970, which ZIP cannot store.
    with zipfile.ZipFile(unsigned, "a", strict_timestamps=False) as package:
        package.write(stage / "classes.dex", "classes.dex")
        # Stored and page-aligned, so the loader maps the libraries straight from the APK.
        for library in sorted(libraries):
            package.write(library, f"lib/{ABI}/{library.name}", zipfile.ZIP_STORED)
    run([tools / "zipalign", "-P", "16", "4", unsigned, aligned])
    store = work / "test.keystore"
    run([java / "keytool", "-genkeypair", "-keystore", store, "-storepass", "android", "-alias",
         "test", "-keyalg", "RSA", "-validity", "30", "-dname", "CN=Vellum installed test"])
    run([tools / "apksigner", "sign", "--ks", store, "--ks-pass", "pass:android", "--out", apk,
         aligned], env=environment)
    return apk


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--sha256", required=True, help="the archive's expected digest")
    parser.add_argument("--work-directory", type=Path, required=True,
                        help="new directory outside the source checkout")
    parser.add_argument("--android-sdk", type=Path, required=True)
    parser.add_argument("--ndk", type=Path, required=True)
    parser.add_argument("--java-home", type=Path, required=True)
    parser.add_argument("--build-tools", default="36.1.0")
    parser.add_argument("--platform", default="android-35")
    args = parser.parse_args()
    work = args.work_directory.resolve()
    if work.is_relative_to(ROOT):
        parser.error("the work directory must be outside the source checkout")
    args.build_tools = args.android_sdk / "build-tools" / args.build_tools
    args.platform = args.android_sdk / "platforms" / args.platform
    work.mkdir(parents=True)

    receipt: dict[str, object] = {"archive": args.archive.name, "sha256": args.sha256,
                                  "result": "failed"}
    try:
        prefix = unpack(args.archive, args.sha256, work / "sdk")
        build_apk(args, prefix, work)
        receipt["result"] = "built"
        return 0
    except (CheckFailed, subprocess.SubprocessError, OSError) as error:
        receipt["error"] = str(error)
        print(f"FAILED: {error}", file=sys.stderr)
        return 1
    finally:
        (work / "result.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    sys.exit(main())
