#!/usr/bin/env python3
"""Build the deterministic gpu-runtime archive published beside the Vellum SDK.

vellum-gpu-runtime-<version>-<target>.tar.gz is gpu-runtime's installed CMake
package: the device API headers, the Bootstrap, Device and SkiaLogBridge static
libraries, the locked Dawn library (exactly the bytes the renderer lock
names, never rewritten), the renderer lock and its readers, the license and the
third-party notices for everything linked from it, and gpu-runtime-artifact.json,
which names the source commit, the lock and every file's digest. An audio-only
GPU plug-in fetches this archive alone.

The archive is built from `cmake -S gpu-runtime` with the per-build temporary
root remapped out of every object, and static-library member headers
normalized, so two builds of one commit are byte-identical. CMake writes four
of the package files itself, and their text follows the CMake release, so the
build runs the CMake gpu-runtime/cmake-lock.json pins (see pinned_cmake.py),
never the one on PATH: another host can then regenerate those files exactly.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Iterable

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import pinned_cmake  # noqa: E402
import sdk_native_binaries  # noqa: E402
from sdk_release_matrix import COMPANION_TARGETS, GPU_RUNTIME_TARGETS, gpu_runtime_available  # noqa: E402
from build_sdk_artifact import (  # noqa: E402
    ArtifactError,
    build_root,
    deterministic_build_flags,
    windows_builder_roots,
    normalize_static_archive,
    payload_files,
    sha256,
    source_identity,
    target_name,
    write_archive,
)

METADATA_SCHEMA = "vellum.gpu-runtime-artifact.v1"
METADATA_NAME = "gpu-runtime-artifact.json"
LOCK = "gpu-runtime/renderer-lock.json"
PACKAGE_DIR = "lib/cmake/VellumGpuRuntime"
LIBRARIES = (
    "lib/libgpu-runtime-bootstrap.a",
    "lib/libgpu-runtime-device.a",
    "lib/libgpu-runtime-skia-log-bridge.a",
)
# Fixed, so PATH cannot change the build graph and with it the archive bytes.
GENERATOR = "Unix Makefiles"
DAWN_LIBRARY = "lib/libdawn_combined.a"
WINDOWS_DAWN = "lib/dawn_combined.lib"
WINDOWS_LIBRARIES = tuple(name.replace("lib/lib", "lib/").removesuffix(".a") + ".lib" for name in LIBRARIES)
WINDOWS_OBJECT = f"{PACKAGE_DIR}/windows_std_exceptions.obj"
DOC_DIR = "share/doc/VellumGpuRuntime"
DOC_FILES = (f"{DOC_DIR}/LICENSE.md", f"{DOC_DIR}/NOTICE.md")
DAWN_ARCHIVE = "libdawn_combined.a"
MACOS_ARCHITECTURES = {target: row[0] for target, row in COMPANION_TARGETS.items()
                       if target.startswith("darwin-")}
MACOS_LOCK_PLATFORM = "macos-arm64"
APACHE_HEADING = "Apache License, Version 2.0"
SKIA_HEADING = "Skia and skcms"
PACKAGE_FILES = (
    f"{PACKAGE_DIR}/GpuRuntimeDawn.cmake",
    f"{PACKAGE_DIR}/GpuRuntimeRendererLock.cmake",
    f"{PACKAGE_DIR}/VellumGpuRuntimeConfig.cmake",
    f"{PACKAGE_DIR}/VellumGpuRuntimeConfigVersion.cmake",
    f"{PACKAGE_DIR}/VellumGpuRuntimeTargets-release.cmake",
    f"{PACKAGE_DIR}/VellumGpuRuntimeTargets.cmake",
    f"{PACKAGE_DIR}/renderer-lock.json",
)


def normalize_library(path: Path) -> None:
    """normalize_static_archive, plus the member mode field, which Apple's ar
    copies from each object's st_mode and so differs with the host's umask."""
    if not path.read_bytes().startswith(b"!<arch>\n"):
        with tempfile.TemporaryDirectory(prefix="vellum-companion-slices-") as directory:
            slices = []
            for arch in ("arm64", "x86_64"):
                thin = Path(directory) / arch
                run(["lipo", str(path), "-thin", arch, "-output", str(thin)], env=dict(os.environ))
                normalize_library(thin)
                slices.append(str(thin))
            run(["lipo", "-create", *slices, "-output", str(path)], env=dict(os.environ))
        return
    normalize_static_archive(path)
    data = bytearray(path.read_bytes())
    offset = 8
    while offset < len(data):
        size = int(bytes(data[offset + 48:offset + 58]).decode("ascii").strip())
        data[offset + 40:offset + 48] = b"100644".ljust(8)
        offset += 60 + size
        if offset % 2:
            offset += 1
    path.write_bytes(data)


def macos_architecture(target: str, package: str) -> str:
    """Apple's name for the architecture `package` is built for on `target`."""
    if target not in MACOS_ARCHITECTURES:
        raise ArtifactError(f"the {package} artifact is built for {', '.join(MACOS_ARCHITECTURES)} "
                            f"only, not {target}")
    return MACOS_ARCHITECTURES[target]


def require_architecture(path: Path, architecture: str) -> None:
    """Refuse a library built for anything but exactly `architecture`: the
    archive's name is what tells a user which Mac it is for."""
    completed = subprocess.run(["lipo", "-archs", str(path)], text=True, capture_output=True, check=False)
    found = completed.stdout.split()
    if completed.returncode or set(found) != set(architecture.split(";")) or len(found) != len(architecture.split(";")):
        raise ArtifactError(f"{path.name} is built for {' '.join(found) or 'no architecture'}, "
                            f"not {architecture}: {completed.stderr.strip()}")


def toolchain_identity(build_dir: Path, *, linux: bool = False, windows: bool = False) -> dict[str, str]:
    """The compiler, SDK and CMake this build actually used, read from the
    configured build rather than from whatever is first on PATH."""
    cache = (build_dir / "CMakeCache.txt").read_text(encoding="utf-8")

    def cached(name: str) -> str:
        match = re.search(rf"^{name}:[A-Z]+=(.*)$", cache, re.M)
        return match.group(1) if match else ""

    version = ""
    for compiler_file in sorted((build_dir / "CMakeFiles").glob("*/CMakeCXXCompiler.cmake")):
        match = re.search(r'set\(CMAKE_CXX_COMPILER_VERSION "([^"]+)"\)',
                          compiler_file.read_text(encoding="utf-8"))
        if match:
            version = match.group(1)
    identity = {
        "compiler": cached("CMAKE_CXX_COMPILER"),
        "compiler_version": version,
        "sysroot": cached("CMAKE_SYSROOT" if linux or windows else "CMAKE_OSX_SYSROOT"),
        "cmake": f"{cached('CMAKE_CACHE_MAJOR_VERSION')}.{cached('CMAKE_CACHE_MINOR_VERSION')}."
                 f"{cached('CMAKE_CACHE_PATCH_VERSION')}",
        "generator": cached("CMAKE_GENERATOR"),
    }
    if not identity["compiler"] or not version or identity["generator"] != ("Ninja" if windows else GENERATOR):
        raise ArtifactError("could not read the build's toolchain from its CMake cache")
    return identity


def configure_command(repo: Path, renderer_archive: Path, build_dir: Path, prefix: Path,
                      flags: str = "", *, architecture: str, linux: bool = False, windows: bool = False) -> list[str]:
    """The one configure both the builder and the verifier's regeneration use,
    so the generated package files they produce are comparable byte for byte.
    Both run it through pinned_cmake.use(), with the CMake the source pins."""
    command = [
        "cmake", "-S", str(repo / "gpu-runtime"), "-B", str(build_dir),
        "-G", "Ninja" if windows else GENERATOR,
        "-DCMAKE_BUILD_TYPE=Release",
        *(["-DCMAKE_INSTALL_LIBDIR=lib"] if linux or windows else [
            f"-DCMAKE_OSX_ARCHITECTURES={architecture}",
            "-DCMAKE_OSX_DEPLOYMENT_TARGET=13.3",
        ]),
        "-DGPU_RUNTIME_BUILD_TESTS=OFF",
        "-DGPU_RUNTIME_INSTALL=ON",
        "-DGPU_RUNTIME_REQUIRE_DEVICE=ON",
        f"-DGPU_RUNTIME_RENDERER_ARCHIVE={renderer_archive}",
        f"-DCMAKE_INSTALL_PREFIX={prefix}",
    ]
    if windows:
        command += ["-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded"]
        target = {"AMD64": "windows-x64", "ARM64": "windows-arm64"}[architecture]
        for name, value in deterministic_build_flags(target, build_dir, "").items():
            if name == "CMAKE_CXX_FLAGS_INIT":
                value += " /utf-8 /DNOMINMAX"
            command.append(f"-D{name}={value}")
    elif flags:
        for language in (("CXX",) if linux else ("CXX", "OBJCXX")):
            command.append(f"-DCMAKE_{language}_FLAGS={flags}")
    return command


def generated_package_files(build_dir: Path) -> dict[str, bytes]:
    """The four package files CMake generates for a configured build: the
    config and version files at configure time, the exports at generate."""
    exports = sorted((build_dir / "CMakeFiles" / "Export").glob("*/VellumGpuRuntimeTargets*.cmake"))
    files = {f"{PACKAGE_DIR}/{path.name}": path.read_bytes() for path in exports}
    for name in ("VellumGpuRuntimeConfig.cmake", "VellumGpuRuntimeConfigVersion.cmake"):
        files[f"{PACKAGE_DIR}/{name}"] = (build_dir / name).read_bytes()
    expected = {f"{PACKAGE_DIR}/{name}" for name in (
        "VellumGpuRuntimeConfig.cmake", "VellumGpuRuntimeConfigVersion.cmake",
        "VellumGpuRuntimeTargets.cmake", "VellumGpuRuntimeTargets-release.cmake")}
    if set(files) != expected:
        raise ArtifactError(f"unexpected generated package files: {sorted(files)}")
    return files


def archive_name(version: str, target: str) -> str:
    return f"vellum-gpu-runtime-{version}-{target}.tar.gz"


def vellum_version(repo: Path) -> str:
    text = (repo / "CMakeLists.txt").read_text(encoding="utf-8")
    match = re.search(r"^project\(Vellum\s*\n\s*VERSION ([0-9]+\.[0-9]+\.[0-9]+)\s*$", text, re.M)
    if match is None:
        raise ArtifactError("could not read the Vellum version from CMakeLists.txt")
    return match.group(1)


def run(arguments: list[str], *, env: dict[str, str]) -> None:
    completed = subprocess.run(arguments, env=env, text=True, capture_output=True, check=False)
    if completed.returncode:
        sys.stderr.write(completed.stdout[-4000:])
        sys.stderr.write(completed.stderr[-4000:])
        raise ArtifactError(f"command failed ({completed.returncode}): {' '.join(arguments)}")


def expected_headers(repo: Path) -> list[str]:
    root = repo / "gpu-runtime" / "include"
    return sorted("include/" + path.relative_to(root).as_posix()
                  for path in (root / "gpu_runtime").rglob("*.hpp"))


def expected_files(repo: Path, *, windows: bool = False) -> list[str]:
    binaries = (*WINDOWS_LIBRARIES, WINDOWS_DAWN, WINDOWS_OBJECT) if windows else (*LIBRARIES, DAWN_LIBRARY)
    return sorted([*expected_headers(repo), *binaries, *PACKAGE_FILES,
                   *DOC_FILES, METADATA_NAME])


def notice_sections(text: str) -> dict[str, str]:
    """The `### <name>` sections of NOTICE.md's renderer-components part."""
    start = text.index("## Renderer components\n")
    end = text.index("\n## ", start + 1)
    body = text[start:end]
    sections: dict[str, str] = {}
    for chunk in re.split(r"(?m)^(?=### )", body)[1:]:
        heading, _, rest = chunk.partition("\n")
        sections[heading.removeprefix("### ").strip()] = chunk.rstrip() + "\n"
    return sections


def dawn_notice(repo: Path) -> str:
    """NOTICE.md for the archive: Dawn's own notice, every component the
    renderer legal inventory places inside libdawn_combined.a, and Skia's
    (SkiaLogBridge), copied verbatim from Vellum's NOTICE.md. A component
    without a notice section stops the build."""
    lock = json.loads((repo / "provenance/third-party-lock.json").read_text(encoding="utf-8"))
    renderer = lock["runtime_toolchain_dependencies"]["renderer"]
    if renderer.get("bundled_components_completeness", {}).get("claim") != "exhaustive":
        raise ArtifactError("the renderer legal inventory is not exhaustive")
    components = [row for row in renderer["bundled_components"]
                  if row.get("parent_archive") == DAWN_ARCHIVE]
    sections = notice_sections((repo / "NOTICE.md").read_text(encoding="utf-8"))
    # SkiaLogBridge's library holds code compiled from Skia headers.
    names = ["Dawn and Tint", *(row["name"] for row in components), SKIA_HEADING]
    missing = [name for name in names if name not in sections]
    if missing:
        raise ArtifactError(f"NOTICE.md has no section for {', '.join(missing)}")
    parts = [
        "# Third-Party Notices\n",
        "This archive redistributes `libdawn_combined.a` exactly as the locked\n"
        f"skia-builder `{json.loads((repo / LOCK).read_text())['milestone']}` asset ships it "
        "(see `lib/cmake/VellumGpuRuntime/renderer-lock.json`).\n"
        "Its legal inventory places the components below inside that archive, and\n"
        "`libgpu-runtime-skia-log-bridge.a` holds code compiled from Skia's headers;\n"
        "the texts are Vellum's NOTICE.md sections for them, unchanged.\n",
    ]
    parts.extend(sections[name] for name in names)
    if any("Apache-2.0" in row.get("license", "") for row in components):
        parts.append(sections[APACHE_HEADING])
    return "\n".join(parts)


def artifact_notice(repo: Path, target: str) -> str:
    notice = dawn_notice(repo)
    if target.startswith("windows-"):
        notice = notice.replace("`libdawn_combined.a`", "`dawn_combined.lib`", 1)
        notice = notice.replace("`libgpu-runtime-skia-log-bridge.a`", "`gpu-runtime-skia-log-bridge.lib`", 1)
        title, body = notice.split("\n\n", 1)
        return f"{title}\n\nWindows release qualification target: software graphics.\n\n{body}"
    if target.startswith("linux-"):
        title, body = notice.split("\n\n", 1)
        return f"{title}\n\nLinux release qualification target: software graphics.\n\n{body}"
    return notice


def build(args: argparse.Namespace) -> dict[str, object]:
    repo = args.repo.resolve()
    renderer_archive = args.renderer_archive.resolve()
    if not renderer_archive.is_file():
        raise ArtifactError(f"--renderer-archive does not exist: {renderer_archive}")
    commit, clean = source_identity(repo, args.source_commit, args.allow_dirty)
    version = vellum_version(repo)
    target = args.target or target_name()
    linux = target.startswith("linux-")
    windows = target.startswith("windows-")
    if linux or windows:
        if target not in GPU_RUNTIME_TARGETS or not gpu_runtime_available(version, target):
            raise ArtifactError(f"gpu-runtime is unavailable for {target} at Vellum {version}")
        if windows:
            sdk_native_binaries.require_native_windows(target)
        else:
            sdk_native_binaries.require_native_linux(target)
        architecture = GPU_RUNTIME_TARGETS[target][0]
    else:
        architecture = macos_architecture(target, "gpu-runtime")
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    scratch = build_root(target) if windows else tempfile.TemporaryDirectory(prefix="vellum-gpu-runtime-artifact-")
    with scratch as temporary_text:
        temporary = Path(temporary_text)
        build_dir = temporary / "build"
        payload = temporary / "payload"
        # Builds of one commit must match byte for byte, so neither the
        # temporary root nor the checkout path may reach an object.
        canonical_build = "/vellum-gpu-runtime-artifact"
        canonical_source = "/vellum-gpu-runtime-source"
        maps = []
        for flag in ("file", "macro", "debug"):
            maps.append(f"-f{flag}-prefix-map={temporary}={canonical_build}")
            maps.append(f"-f{flag}-prefix-map={repo}={canonical_source}")
        flags = " ".join(maps)
        env = dict(os.environ, ZERO_AR_DATE="1")
        cmake_platform = target if linux or windows else pinned_cmake.PLATFORM
        cmake, cmake_version = pinned_cmake.provide(repo, temporary / "cmake", platform=cmake_platform)
        configure = configure_command(repo, renderer_archive, build_dir, payload, flags,
                                      architecture=architecture, linux=linux, windows=windows)
        run(pinned_cmake.use(configure, cmake), env=env)
        jobs = str(max(1, min(args.jobs, os.cpu_count() or 1)))
        run([str(cmake), "--build", str(build_dir), "--parallel", jobs], env=env)
        run([str(cmake), "--install", str(build_dir)], env=env)
        toolchain = toolchain_identity(build_dir, linux=linux, windows=windows)
        if toolchain["cmake"] != cmake_version:
            raise ArtifactError(f"the build was configured by CMake {toolchain['cmake']}, "
                                f"not the pinned {cmake_version}")
        dawn = WINDOWS_DAWN if windows else DAWN_LIBRARY
        if windows:
            sdk_native_binaries.rewrite_builder_roots(payload, windows_builder_roots(temporary, repo), [dawn])
            sdk_native_binaries.require_windows_object((payload / WINDOWS_OBJECT).read_bytes(), WINDOWS_OBJECT, target)
        for relative in WINDOWS_LIBRARIES if windows else LIBRARIES:
            library = payload / relative
            if windows:
                sdk_native_binaries.require_windows_library(library.read_bytes(), library.name, target)
            elif linux:
                sdk_native_binaries.require_linux_archive(library.read_bytes(), library.name, target)
            else:
                require_architecture(library, architecture)
            normalize_library(library)
        for name, data in generated_package_files(build_dir).items():
            if (payload / name).read_bytes() != data:
                raise ArtifactError(f"installed {name} differs from the generated one")
        lock = json.loads((repo / LOCK).read_text(encoding="utf-8"))
        locked_dawn = lock["platforms"][GPU_RUNTIME_TARGETS[target][1]]["archives"][Path(dawn).name]
        if sha256(payload / dawn) != locked_dawn:
            raise ArtifactError(f"the installed {dawn} differs from the lock")
        docs = payload / DOC_DIR
        docs.mkdir(parents=True, exist_ok=True)
        (docs / "LICENSE.md").write_bytes((repo / "LICENSE.md").read_bytes())
        (docs / "NOTICE.md").write_bytes(artifact_notice(repo, target).encode("utf-8"))

        lock_bytes = (repo / LOCK).read_bytes()
        if (payload / PACKAGE_DIR / "renderer-lock.json").read_bytes() != lock_bytes:
            raise ArtifactError("the installed renderer lock differs from the source lock")
        metadata = {
            "schema": METADATA_SCHEMA,
            "name": "vellum-gpu-runtime",
            "version": version,
            "target": target,
            "source_commit": commit,
            "source_tree_clean": clean,
            "renderer_lock_sha256": sha256(repo / LOCK),
            "renderer_milestone": json.loads(lock_bytes)["milestone"],
            "toolchain": toolchain,
            "files": payload_files(payload),
        }
        (payload / METADATA_NAME).write_text(
            json.dumps(metadata, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        found = sorted(path.relative_to(payload).as_posix()
                       for path in payload.rglob("*") if path.is_file())
        expected = expected_files(repo, windows=windows)
        if found != expected:
            missing = sorted(set(expected) - set(found))
            extra = sorted(set(found) - set(expected))
            raise ArtifactError(f"unexpected installed files; missing {missing}, extra {extra}")
        output = output_dir / archive_name(version, target)
        write_archive(payload, output)
    return {
        "archive": str(output),
        "sha256": sha256(output),
        "version": version,
        "target": target,
        "source_commit": commit,
        "renderer_lock_sha256": metadata["renderer_lock_sha256"],
    }


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    result.add_argument("--repo", type=Path, default=REPO)
    result.add_argument("--renderer-archive", type=Path, required=True,
                        help="the locked skia-builder asset named by gpu-runtime/renderer-lock.json")
    result.add_argument("--output-dir", type=Path, required=True)
    result.add_argument("--target", choices=sorted(GPU_RUNTIME_TARGETS),
                        help="the target to build for (default: this host)")
    result.add_argument("--source-commit", help="require HEAD to be exactly this commit")
    result.add_argument("--allow-dirty", action="store_true",
                        help="development only: attribute a dirty tree to HEAD")
    result.add_argument("--jobs", type=int, default=3)
    result.add_argument("--json", action="store_true")
    return result


def main(argv: Iterable[str] | None = None) -> int:
    args = parser().parse_args(list(argv) if argv is not None else None)
    try:
        result = build(args)
    except (ArtifactError, OSError, ValueError, pinned_cmake.PinnedCMakeError) as error:
        print(f"vellum-gpu-runtime-artifact: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(f"{result['archive']}  {result['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
