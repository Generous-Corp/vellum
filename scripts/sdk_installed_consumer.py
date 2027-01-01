#!/usr/bin/env python3
"""Build and run CMake consumers of an installed SDK's GPU renderer and mirror.

Every pinned-Skia SDK carries the GPU renderer and the landed mirror's units,
installed where its runtime image manifest names them. A macOS SDK is also
the native application SDK on Apple silicon, which validate_installed_sdk.py installs and
drives through its whole journey. An Intel Mac, Linux or Windows SDK is the GPU + mirror
SDK: no app host, authoring runtime, @vellum/ui or RmlUi package, and no
shell installer or activation on Windows. It is verified and extracted by
the installer core alone, then judged by the mirror's CMake consumer.

The iOS and Android checks cross-compile and link their consumers. The receipt
records the links without running the consumers.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Iterable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from install_core import RUNTIME_IMAGES_MANIFEST, extract_archive, runtime_images  # noqa: E402
import ios_installed_consumer  # noqa: E402
from sdk_native_binaries import check_elf_image  # noqa: E402
from sdk_target_profile import ArtifactError  # noqa: E402
from sdk_release_matrix import (  # noqa: E402
    ANDROID_PLATFORMS, GPU_MIRROR_SCHEMA, IOS_PLATFORMS, RECEIPTS, assess_sdk, claimed_application_commands,
    linked_consumer_output, read_json,
)

REPO = SCRIPT_DIR.parents[0]
SUPPORT_ROOT = (
    SCRIPT_DIR / "sterile-support"
    if (SCRIPT_DIR / "sterile-support").is_dir()
    else REPO
)
# The GPU frontend image the provider topology probe compares with the
# provider, by operating system. The probe reads Mach-O images with Apple's
# object tools and ELF images with binutils. It cannot read a Windows DLL, so a
# Windows SDK is judged by the installed consumer alone.
TOPOLOGY_GPU_IMAGES = {
    "darwin": "lib/libvellum-gpu.dylib",
    "linux": "lib/libvellum-gpu.so",
}


class ValidationError(RuntimeError):
    pass


def run(arguments: list[str], *, cwd: Path | None = None,
        env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(arguments, cwd=cwd, text=True, capture_output=True, check=False,
                               env=env)
    if completed.returncode:
        raise ValidationError(
            f"command failed ({completed.returncode}): {' '.join(arguments)}\n"
            f"{completed.stdout}{completed.stderr}"
        )
    return completed


def validate_sdk_launcher(prefix: Path) -> None:
    launcher = prefix / "bin" / ("vellum.cmd" if os.name == "nt" else "vellum")
    if not launcher.is_file():
        raise ValidationError(f"SDK CLI launcher is missing: {launcher}")
    with tempfile.TemporaryDirectory(prefix="vellum-cli-") as directory:
        cwd = Path(directory)
        if os.name == "nt":
            env = {"PATH": str(Path(sys.executable).parent), "SystemRoot": os.environ["SystemRoot"]}
            commands = [launcher]
        else:
            python_bin = cwd / "bin"
            python_bin.mkdir()
            (python_bin / "python3").symlink_to(sys.executable)
            env = {"PATH": os.pathsep.join((str(python_bin), "/usr/bin", "/bin"))}

            linked = cwd / "vellum via symlink"
            linked.symlink_to(os.path.relpath(launcher, cwd))
            alias = cwd / "vellum via symlink chain"
            alias.symlink_to(linked)
            commands = [launcher, alias]
        for command in commands:
            for subcommand in ([], ["import"]):
                result = run([str(command), *subcommand, "--help"], cwd=cwd, env=env)
                usage = " ".join(("usage:", "vellum", *subcommand))
                if not result.stdout.startswith(usage):
                    raise ValidationError(f"{command} did not print {usage}")


def validate_diagnose_gpu(launcher: Path, probe: Path, env: dict[str, str], *,
                          require_adapter: bool = False) -> bool:
    """`vellum diagnose-gpu` runs the probe the SDK installed, and its control fails.

    The installed probe must be the one found, and it must give a typed verdict:
    `pass` on a host with an adapter, `unavailable` (exit 4) on one without.
    With require_adapter only `pass` counts: a probe that never finds an
    adapter would otherwise go through, and its control would never run.
    "This SDK does not provide a GPU adapter probe" is a packaging failure.
    Each run starts in an empty directory, so the probe cannot load a library
    from the caller's.
    """
    expected = probe.resolve()
    if not expected.is_file():
        raise ValidationError(f"the installed SDK has no sdk/bin/{probe.name}")

    def diagnose(*extra: str) -> dict:
        with tempfile.TemporaryDirectory() as empty:
            completed = subprocess.run([str(launcher.absolute()), "--json", "diagnose-gpu", *extra], cwd=empty,
                                       text=True, capture_output=True, check=False, env=env)
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise ValidationError(
                f"vellum diagnose-gpu printed no JSON: {completed.stdout}{completed.stderr}") from error
        ran = (payload.get("data") or {}).get("probe")
        if ran is None or Path(ran).resolve() != expected:
            raise ValidationError(f"vellum diagnose-gpu did not run the installed probe: {payload}")
        # The CLI contract: ok exactly for status ok, and an exit code for each status.
        exits = {"ok": 0, "capability_unavailable": 4}
        if (payload.get("ok") is not (payload.get("status") == "ok")
                or completed.returncode != exits.get(payload.get("status"), 5)):
            raise ValidationError(
                f"vellum diagnose-gpu exited {completed.returncode}, which its result contradicts: {payload}")
        return payload

    payload = diagnose()
    data = payload["data"]
    if payload["status"] == "ok":
        control = diagnose("--simulate-empty-adapter")
        # A probe that ignores the control also fails, as `negative-control-ignored`.
        if (control.get("ok") is not False or control.get("status") != "gpu_probe_failed"
                or (control.get("data") or {}).get("reason") != "empty-adapter"):
            raise ValidationError(f"the diagnose-gpu negative control did not fail: {control}")
        return True
    if payload.get("status") == "capability_unavailable" and data.get("verdict") == "unavailable":
        if require_adapter:
            raise ValidationError(f"the installed probe found no GPU adapter, and this check needs one: {payload}")
        return True
    raise ValidationError(f"vellum diagnose-gpu failed on the installed probe: {payload}")


IOS_SDKS = {"ios-device-arm64": "iphoneos", "ios-simulator-arm64": "iphonesimulator"}


ANDROID_NDK_VERSION = "30.0.14904198"
ANDROID_API = 26


def cross_arguments(target: str, android_ndk: Path | None = None) -> list[str]:
    """The CMake arguments that build a consumer for a target the host cannot run; none for a host target."""

    if target in IOS_PLATFORMS:
        return ["-DCMAKE_SYSTEM_NAME=iOS", f"-DCMAKE_OSX_SYSROOT={IOS_SDKS[target]}",
                "-DCMAKE_OSX_ARCHITECTURES=arm64",
                f"-DCMAKE_OSX_DEPLOYMENT_TARGET={ios_installed_consumer.MINIMUM_IOS}",
                # CMake searches only the iOS SDK for packages unless told otherwise.
                "-DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=BOTH"]
    if target in ANDROID_PLATFORMS:
        if android_ndk is None:
            raise ValidationError("Android installed validation requires --android-ndk")
        toolchain = android_ndk / "build/cmake/android.toolchain.cmake"
        properties = android_ndk / "source.properties"
        if not toolchain.is_file() or not properties.is_file():
            raise ValidationError("Android NDK toolchain or source.properties is missing")
        revisions = re.findall(r"^Pkg\.BaseRevision[ \t]*=[ \t]*(\S+)[ \t]*$",
                               properties.read_text(encoding="utf-8"), re.MULTILINE)
        if revisions != [ANDROID_NDK_VERSION]:
            raise ValidationError(f"Android installed validation requires NDK {ANDROID_NDK_VERSION}")
        return [f"-DCMAKE_TOOLCHAIN_FILE={toolchain}", f"-DANDROID_ABI={target.removeprefix('android-')}",
                f"-DANDROID_PLATFORM=android-{ANDROID_API}", "-DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=BOTH"]
    return []


def validate_ios_consumers(sdk_prefix: Path, root: Path, target: str) -> None:
    """Link an app and its AUv3 extension, and require the refusals an iOS SDK promises."""

    output = io.StringIO()
    try:
        with contextlib.redirect_stdout(output):
            source = root / "ios-consumer-source"
            ios_installed_consumer.stage_consumer(source)
            ios_installed_consumer.validate_sdk(source, root / "ios-consumer", sdk_prefix, IOS_SDKS[target])
    except subprocess.CalledProcessError as error:
        raise ValidationError(f"command failed ({error.returncode}): {' '.join(error.cmd)}\n"
                              f"{error.stdout}{error.stderr}") from error
    except RuntimeError as error:
        raise ValidationError(str(error)) from error


def android_consumer_tools():
    # Keep the helper beside its tools/ tree in the source-free bundle.
    scripts = str(SUPPORT_ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.append(scripts)
    import android_installed_consumer
    return android_installed_consumer


def android_ndk_tool(ndk: Path, name: str) -> Path:
    tools = list(ndk.glob(f"toolchains/llvm/prebuilt/*/bin/{name}"))
    if len(tools) != 1 or not tools[0].is_file():
        raise ValidationError(f"Android NDK must carry one {name} tool")
    return tools[0]


def check_android_abi(paths: Iterable[Path], target: str) -> None:
    for path in paths:
        try:
            check_elf_image(path.read_bytes(), path, target)
        except ArtifactError as error:
            raise ValidationError(str(error)) from error


def android_apk_tools(ndk: Path) -> tuple[Path, Path, Path] | None:
    sdk = Path(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or ndk.parent.parent)
    platform = sdk / "platforms/android-35"
    java_home = os.environ.get("JAVA_HOME")
    javac = shutil.which("javac")
    java = Path(java_home) if java_home else (Path(javac).resolve().parent.parent if javac else None)
    if java is None or not (java / "bin/javac").is_file() or not (java / "bin/keytool").is_file():
        return None
    if not (platform / "android.jar").is_file():
        return None
    versions = [path for path in (sdk / "build-tools").glob("*")
                if re.fullmatch(r"\d+\.\d+\.\d+", path.name) and int(path.name.partition(".")[0]) >= 35]
    for tools in sorted(versions, key=lambda path: tuple(map(int, path.name.split("."))), reverse=True):
        if all((tools / name).is_file() for name in ("aapt2", "d8", "zipalign", "apksigner")):
            return java, tools, platform
    return None


def validate_android_consumer(sdk_prefix: Path, work: Path, target: str,
                              ndk: Path, cross: list[str]) -> None:
    android = android_consumer_tools()
    readelf = android_ndk_tool(ndk, "llvm-readelf")
    work.mkdir()
    build = work / "build"
    try:
        if tools := android_apk_tools(ndk):
            java, build_tools, platform = tools
            apk = android.build_apk(argparse.Namespace(ndk=ndk, abi=target.removeprefix("android-"),
                                                       java_home=java, build_tools=build_tools, platform=platform),
                                    sdk_prefix, work)
            if not apk.is_file():
                raise ValidationError("Android consumer produced no APK")
        else:
            source = work / "consumer"
            shutil.copytree(android.CONSUMER, source)
            run(["cmake", "-S", str(source), "-B", str(build), "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
                 *cross, f"-DVELLUM_SDK_PREFIX={sdk_prefix}"], cwd=work)
            run(["cmake", "--build", str(build), "--config", "Release"], cwd=work)
        check_resolved_from(build, sdk_prefix)
        app = build / android.LIBRARY
        check_android_abi([app], target)
        libraries = android.runtime_libraries(readelf, app, sdk_prefix)
        shipped = {library.name for library in libraries if library != app}
        public = read_json(ndk / "meta/system_libs.json")
        for library in libraries:
            for name in set(android.needed(readelf, library)) - shipped:
                since = public.get(name)
                if not isinstance(since, str) or not since.isdecimal() or int(since) > ANDROID_API:
                    raise ValidationError(f"{library.name} needs {name}, unavailable at Android API {ANDROID_API}")
    except android.CheckFailed as error:
        raise ValidationError(str(error)) from error


def built_executable(build: Path, name: str) -> Path:
    """The executable a CMake build produced: Windows adds .exe, a multi-config generator a Release/, iOS a bundle."""

    for candidate in (build / name, build / f"{name}.app" / name, build / f"{name}.exe", build / "Release" / name,
                      build / "Release" / f"{name}.exe"):
        if candidate.is_file():
            return candidate
    raise ValidationError(f"the consumer build produced no {name} executable")


def check_resolved_from(build: Path, sdk_prefix: Path) -> None:
    """Fail unless CMake resolved every Vellum package the consumer found from the extracted SDK.

    A search hint does not stop CMake from finding an ambient package, so the
    configured cache, not the hint, is the evidence. VellumMirror is included
    by the Vellum package from its own prefix.
    """

    cache = (build / "CMakeCache.txt").read_text(encoding="utf-8", errors="replace")
    resolved = dict(re.findall(r"^(Vellum[A-Za-z]*)_DIR:PATH=(.*)$", cache, re.MULTILINE))
    prefix = sdk_prefix.resolve()
    if "Vellum" not in resolved or any(not Path(path).resolve().is_relative_to(prefix)
                                       for path in resolved.values()):
        raise ValidationError(f"the consumer did not resolve its Vellum packages from the extracted SDK: {resolved}")


# The generate-step error CMake gives the provider-conflict consumer when its
# second provider meets the package's; any other failure is not that proof.
PROVIDER_CONFLICT = ('property of "alternate-provider" does not agree with the value of '
                     'VELLUM_SKIA_DAWN_PROVIDER')


def provider_conflict_refused(completed: subprocess.CompletedProcess[str], build: Path,
                              sdk_prefix: Path) -> bool:
    """Whether the extracted SDK's package refused a second Skia/Dawn provider."""

    if completed.returncode == 0 or PROVIDER_CONFLICT not in " ".join(completed.stderr.split()):
        return False
    check_resolved_from(build, sdk_prefix)
    return True


# CTest exits zero when it finds no test; a consumer test run must run one.
CTEST = ("ctest", "--no-tests=error", "--output-on-failure")


def runtime_search_environment(sdk_prefix: Path, images: Iterable[str]) -> dict[str, str]:
    """The environment with each runtime image's directory first on PATH.

    Windows finds a DLL on PATH; the other loaders find the images through
    the consumer's own search paths and ignore it.
    """

    directories = sorted({str((sdk_prefix / image).parent) for image in images})
    return {**os.environ, "PATH": os.pathsep.join([*directories, os.environ.get("PATH", "")])}


def mirror_build_origin(mirror: Path, target: str, receipt_origin: str) -> str:
    """Use the selected platform export for build info, keeping transfer provenance separate."""
    platform_dir = mirror / "share/provenance/platform"
    if not platform_dir.exists():
        return receipt_origin
    record = read_json(platform_dir / "record.json")
    # Every macOS SDK builds the one macOS export, whatever its architecture
    # (VellumMirrorPlatform.cmake).
    platform = "macos-arm64" if target.startswith("darwin-") else target
    origin = record.get("pulp_sha")
    if (record.get("schema") != "vellum.framework-platform-closure.v1"
            or record.get("platform") != platform
            or record.get("pulp_repository") != "Generous-Corp/pulp"
            or not isinstance(origin, str) or re.fullmatch(r"[0-9a-f]{40}", origin) is None):
        raise ValidationError("installed mirror platform record names no matching build origin")
    return origin


def validate_installed_mirror(
    sdk_prefix: Path, root: Path, target: str, view_audio_archive: Path | None = None,
    *, android_ndk: Path | None = None,
) -> dict[str, object]:
    """Build and run a consumer of the landed mirror's units from the package alone.

    The package carries the export receipt it was built from. The consumer
    must report the selected platform export's commit (or the receipt's when
    no platform record is selected). The deferred view-audio debts must be
    inert in it, both frontends must use the shared provider, and an alternate
    Skia/Dawn provider must be rejected. The runtime images are
    the ones the package's manifest names in the target's layout.
    """
    mirror = sdk_prefix / "mirror"
    receipts = sorted((mirror / "share/provenance").glob("*.json"))
    if len(receipts) != 1 or not (mirror / "lib/cmake/VellumMirror").is_dir():
        raise ValidationError("GPU artifact does not carry the landed mirror's units and receipt")
    receipt = read_json(receipts[0])
    origin = receipt.get("pulp_sha")
    if not isinstance(origin, str) or len(origin) != 40:
        raise ValidationError("installed mirror receipt names no origin commit")
    build_origin = mirror_build_origin(mirror, target, origin)
    manifest = sdk_prefix / RUNTIME_IMAGES_MANIFEST
    images = runtime_images(manifest.read_bytes() if manifest.exists() else None, target)

    cmake_common = [
        f"-DCMAKE_PREFIX_PATH={sdk_prefix}",
        "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE",
        "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=FALSE",
        "-DCMAKE_BUILD_TYPE=Release",
        *(cross := cross_arguments(target, android_ndk)),
    ]
    ninja = shutil.which("ninja")
    if (target.startswith("windows-") or cross) and not ninja:
        raise ValidationError(f"Ninja is required for {target} installed-consumer dependency evidence")
    if ninja:
        cmake_common.extend(["-G", "Ninja"])
    inertness_tool = SUPPORT_ROOT / "tools/mirror/verify_mirror_inertness.py"
    source = root / "mirror-consumer-source"
    shutil.copytree(SUPPORT_ROOT / "tools/mirror/consumer", source)
    # One generated translation unit compiles every debt header the package
    # ships, so the inertness proof reads the shims instead of passing beside them.
    debt_probe = root / "mirror-debt-probe.cpp"
    debt_probe_includes = json.loads(run([
        sys.executable, str(inertness_tool), "--prefix", str(sdk_prefix),
        *(('--view-audio-archive', str(view_audio_archive))
          if view_audio_archive is not None else ()),
        "--write-debt-probe", str(debt_probe),
    ], cwd=root).stdout)["includes"]
    build = root / "mirror-consumer-build"
    run(["cmake", "-S", str(source), "-B", str(build), *cmake_common,
         f"-DVELLUM_MIRROR_DEBT_PROBE={debt_probe}",
         *([f"-DVELLUM_EXPECTED_ORIGIN={build_origin}"] if cross else [])], cwd=root)
    check_resolved_from(build, sdk_prefix)
    run(["cmake", "--build", str(build), "--config", "Release"], cwd=root)
    consumer = built_executable(build, "vellum-mirror-consumer")
    if cross:
        consumer_output = linked_consumer_output(target)
    else:
        consumer_output = run([str(consumer), build_origin], cwd=root,
                              env=runtime_search_environment(sdk_prefix, images.values())).stdout.strip()

    gpu_image = TOPOLOGY_GPU_IMAGES.get(target.partition("-")[0])
    if gpu_image is not None:
        run([
            sys.executable, str(SUPPORT_ROOT / "graphics/tests/test_dawn_provider_topology.py"),
            str(consumer), str(sdk_prefix / gpu_image),
            str(sdk_prefix / images["provider"]),
            str(sdk_prefix / images["canvas"]),
        ], cwd=root)

    inertness_path = root / "mirror-inertness.json"
    symbol_environment = None
    if target in ANDROID_PLATFORMS:
        # The pinned view-audio floor is Mach-O. GNU nm on Linux only reads the ELF images.
        llvm_nm = android_ndk_tool(android_ndk, "llvm-nm")
        symbol_tools = root / "android-symbol-tools"
        symbol_tools.mkdir()
        (symbol_tools / "nm").symlink_to(llvm_nm.resolve())
        symbol_environment = {
            **os.environ, "PATH": os.pathsep.join((str(symbol_tools), os.environ.get("PATH", ""))),
        }
    completed = subprocess.run([
        sys.executable, str(inertness_tool),
        "--prefix", str(sdk_prefix), "--target", target, "--consumer-build", str(build),
        "--image", str(consumer), "--output", str(inertness_path),
        *(('--view-audio-archive', str(view_audio_archive))
          if view_audio_archive is not None else ()),
    ], text=True, capture_output=True, check=False, env=symbol_environment)
    if completed.returncode not in (0, 1) or not inertness_path.is_file():
        raise ValidationError(
            f"mirror inertness evidence is unusable:\n{completed.stdout}{completed.stderr}"
        )
    inertness = read_json(inertness_path)

    conflict_source = root / "mirror-provider-conflict"
    shutil.copytree(SUPPORT_ROOT / "tools/mirror/provider-conflict", conflict_source)
    conflict_build = root / "mirror-provider-conflict-build"
    conflict = subprocess.run([
        "cmake", "-S", str(conflict_source), "-B", str(conflict_build),
        *cmake_common,
    ], cwd=root, text=True, capture_output=True, check=False)
    two_providers_refused = (
        provider_conflict_refused(conflict, conflict_build, sdk_prefix)
    )
    return {
        "export_id": receipt.get("export_id"),
        "origin_commit": origin,
        "mirror_sha": receipt.get("mirror_sha"),
        "consumer_ran": consumer_output.startswith("mirror consumer: ok"),
        "consumer_output": consumer_output,
        "debt_probe_includes": debt_probe_includes,
        "inertness": inertness,
        "two_providers_refused": two_providers_refused,
    }


DRACO_CASE = "draco_decodes_a_triangle_with_its_gltf_ids_or_is_the_stub"


def validate_draco_decoder(sdk_prefix: Path, root: Path, images: Iterable[str]) -> None:
    """Build the decoder test against the installed SDK alone, and run it: it decodes a Draco mesh."""
    source, build = root / "draco-consumer-source", root / "draco-consumer-build"
    shutil.copytree(SUPPORT_ROOT / "tools/mirror/draco-consumer", source)
    run(["cmake", "-S", str(source), "-B", str(build), f"-DCMAKE_PREFIX_PATH={sdk_prefix}",
         "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE", "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=FALSE",
         "-DCMAKE_BUILD_TYPE=Release", f"-DVELLUM_FRAMEWORK_TESTS={SUPPORT_ROOT / 'tools/framework-tests'}"], cwd=root)
    check_resolved_from(build, sdk_prefix)
    run(["cmake", "--build", str(build), "--config", "Release"], cwd=root)
    output = run([str(built_executable(build, "vellum-draco-consumer"))], cwd=root,
                 env=runtime_search_environment(sdk_prefix, images)).stdout
    if f"PASS {DRACO_CASE}" not in output.splitlines():
        raise ValidationError(f"the installed SDK did not decode a Draco mesh: {output!r}")


def validate_gpu_mirror_sdk(verification: dict, archive: Path, root: Path,
                            view_audio_archive: Path | None = None,
                            forbid_path: Path | None = None,
                            require_release_claims: bool = False, *,
                            android_ndk: Path | None = None) -> dict[str, object]:
    """Validate a verified GPU + mirror SDK through its installed CMake consumers.

    The installer core extracts the archive it verified (and re-verifies it
    while extracting); nothing is activated, so no shell or file lock is
    needed. The SDK must claim the GPU renderer and nothing of the native or
    web application, and its relocatable CMake package must export
    Vellum::Gpu. The minimal scene consumer and the mirror's consumer build
    and run against it. A release run also holds the artifact and this
    receipt to the release verifier's contract for the GPU + mirror profile.
    """

    claims = verification["claims"]
    if claims["gpu_renderer"] is not True:
        raise ValidationError("a GPU + mirror SDK must claim the GPU renderer")
    if claimed := claimed_application_commands(claims):
        raise ValidationError(f"a GPU + mirror SDK claims application commands it does not carry: {claimed}")
    coordinates = (verification.get("sha256"), verification.get("framework_version"), verification.get("target"),
                   verification.get("source_commit"))
    if require_release_claims:
        assess_sdk(verification, RECEIPTS[0][1], *coordinates)
    target = verification["target"]
    cross = cross_arguments(target, android_ndk)
    extracted = root / "extracted"
    if target in ANDROID_PLATFORMS:
        android = android_consumer_tools()
        # The helper hashes and extracts in separate reads. Give it a private copy.
        snapshot = root / archive.name
        shutil.copyfile(archive, snapshot)
        try:
            sdk_prefix = android.unpack(snapshot, verification["sha256"], extracted)
        except android.CheckFailed as error:
            raise ValidationError(str(error)) from error
        finally:
            snapshot.unlink()
        check_android_abi(sorted(sdk_prefix.rglob("*.so")), target)
    else:
        extracted.mkdir()
        extract_archive(archive, extracted, verification["sha256"])
        sdk_prefix = extracted / "sdk"
    package_text = "\n".join(path.read_text(encoding="utf-8")
                             for path in sorted((sdk_prefix / "lib/cmake/Vellum").glob("*.cmake")))
    if "Vellum::Gpu" not in package_text:
        raise ValidationError("GPU + mirror SDK does not export Vellum::Gpu from its CMake package")
    if forbid_path and str(forbid_path.resolve()) in package_text:
        raise ValidationError("installed CMake package refers to the forbidden source checkout")
    images = runtime_images((sdk_prefix / RUNTIME_IMAGES_MANIFEST).read_bytes(), verification["target"])
    if missing := sorted(path for path in images.values() if not (sdk_prefix / path).is_file()):
        raise ValidationError(f"GPU + mirror SDK lacks the runtime images its manifest names: {missing}")
    intel = verification["target"] == "darwin-x64"
    if intel:
        for image in sorted((*sdk_prefix.rglob("*.dylib"), *sdk_prefix.rglob("*.a"))):
            # The image goes first: Xcode 16.4 reads every word after
            # -verify_arch as an architecture, the path included.
            run(["lipo", str(image), "-verify_arch", "x86_64"], cwd=root)
        validate_sdk_launcher(sdk_prefix)
    windows = verification["target"].startswith("windows-")
    probed = windows or verification["target"].startswith("linux-")
    if probed:
        # The CLI must find the probe and the probe its libraries, as a person
        # who unpacks the archive runs them: nothing here may lead either to others.
        env = {name: value for name, value in os.environ.items()
               if not name.startswith("VELLUM_") and name != "LD_LIBRARY_PATH"}
        if windows:
            # Windows also looks for a DLL on PATH. The launcher needs only Python there.
            env["PATH"] = str(Path(sys.executable).parent)
        launcher, probe = ("vellum.cmd", "vellum-gpu-adapter-probe.exe") if windows else (
            "vellum", "vellum-gpu-adapter-probe")
        validate_diagnose_gpu(sdk_prefix / "bin" / launcher, sdk_prefix / "bin" / probe,
                              env, require_adapter=True)
    consumer_source, consumer_build = root / "consumer-source", root / "consumer-build"
    shutil.copytree(SUPPORT_ROOT / "apps/minimal-scene", consumer_source)
    run(["cmake", "-S", str(consumer_source), "-B", str(consumer_build), f"-DCMAKE_PREFIX_PATH={sdk_prefix}",
         "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE", "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=FALSE",
         "-DCMAKE_BUILD_TYPE=Release", *cross], cwd=root)
    check_resolved_from(consumer_build, sdk_prefix)
    run(["cmake", "--build", str(consumer_build), "--config", "Release", "--parallel"], cwd=root)
    if not cross:
        run([*CTEST, "--test-dir", str(consumer_build), "-C", "Release"], cwd=root,
            env=runtime_search_environment(sdk_prefix, images.values()))
    if verification["target"].startswith("linux-"):
        validate_draco_decoder(sdk_prefix, root, images.values())
    mirror = validate_installed_mirror(sdk_prefix, root, target, view_audio_archive, android_ndk=android_ndk)
    checks = {
        "checksum_and_payload_manifest": True,
        "artifact_contamination_scan": verification["contamination_free"],
        "extracted_without_activation": True,
        "installed_gpu_package": True,
        "relocatable_cmake_package": True,
        "sterile_consumer_configure": True,
        "sterile_consumer_build": True,
        "sterile_consumer_test": not cross,
        "installed_mirror_consumer": mirror["consumer_ran"],
        "installed_mirror_phase6_debts_inert": mirror["inertness"]["inert"],
        "installed_mirror_single_skia_provider": mirror["two_providers_refused"],
    }
    if cross:
        # Nothing ran, so the receipt carries no run check, not even a false one.
        del checks["sterile_consumer_test"], checks["installed_mirror_consumer"]
        checks["installed_mirror_consumer_linked"] = True
    if verification["target"] in IOS_PLATFORMS:
        validate_ios_consumers(sdk_prefix, root, verification["target"])
        checks |= {"installed_app_and_extension_linked": True, "installed_second_skia_refused": True,
                   "other_ios_sdk_refused": True}
    if target in ANDROID_PLATFORMS:
        validate_android_consumer(sdk_prefix, root / "android-consumer", target, android_ndk, cross)
        checks |= {"installed_android_app_linked": True, "installed_android_runtime_dependencies_available": True}
    if intel:
        checks.update(installed_x64_binaries=True, installed_cli_identity=True)
    if probed:
        checks["installed_diagnose_gpu"] = True
    if not all(passed is True for passed in checks.values()):
        failed = sorted(name for name, passed in checks.items() if passed is not True)
        raise ValidationError(f"installed GPU + mirror SDK validation checks failed: {failed}")
    receipt = {
        "schema": GPU_MIRROR_SCHEMA,
        "ok": True,
        **{key: verification[key] for key in ("artifact", "framework_version", "cli_version",
                                              "source_commit", "source_tree_clean", "target", "claims")},
        "artifact_sha256": verification["sha256"],
        "checks": checks,
        "mirror": mirror,
    }
    if require_release_claims:
        assess_sdk(receipt, GPU_MIRROR_SCHEMA, *coordinates, verification)
    return receipt
