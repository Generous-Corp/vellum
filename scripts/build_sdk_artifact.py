#!/usr/bin/env python3
"""Build a deterministic, checksummed Vellum SDK archive.

The archive is the installation boundary: it contains the authoring CLI,
DesignIR import backend, SDK metadata, and a relocatable CMake install tree.
An explicit pinned-Skia mode additionally composes the GPU/authoring runtime,
the generic native application host, the TypeScript UI package, and the native
CLI backend when every required payload is present.
"""

from __future__ import annotations

import argparse
import fnmatch
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
from typing import Iterable


SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from install_core import (  # noqa: E402
    InstallError, NATIVE_HOST_FILES, NATIVE_HOST_IMAGES, RUNTIME_IMAGES_MANIFEST,
    declared_runtime_images, runtime_images,
)
from sdk_target_profile import (  # noqa: E402
    ArtifactError, SdkProfile, sdk_profile, signed_vendor_binaries,
)


REPO = SCRIPT_DIR.parent
FRAMEWORK_VERSION = "0.2.7"
CLI_VERSION = FRAMEWORK_VERSION
CLI_API = 1
METADATA_SCHEMA = "vellum.sdk-artifact.v1"
EVIDENCE_SCHEMA = "vellum.sdk-artifact-evidence.v1"
COMMAND_NAMES = ("import", "reimport", "build", "run", "test", "capture", "package")
NATIVE_COMMANDS = ("build", "run", "test", "capture", "package")
WEB_COMMANDS = ("build", "run", "test", "capture", "package")
NODE_PROVENANCE_SCHEMA = "vellum.node-runtime-provenance.v1"
DESIGN_IR_PAYLOAD_ENTRIES = ("LICENSE.md", "README.md", "bin", "package.json", "schema", "src")
# The RmlUi editor package a native SDK carries: VellumRmlUi::Core (which links
# RmlUi privately), SoftRenderer, and VellumRenderer on Vellum's GPU renderer,
# with RmlUi's licence because Core redistributes it.
RMLUI_PACKAGE_FILES = (
    "lib/cmake/VellumRmlUi/VellumRmlUiConfig.cmake",
    "lib/cmake/VellumRmlUi/VellumRmlUiTargets.cmake",
    "lib/cmake/VellumRmlUi/VellumRmlUiVellumRendererTargets.cmake",
    "share/doc/VellumRmlUi/RmlUi-LICENSE.txt",
)
# The install component that carries RmlUi's own headers, archives and CMake
# package. The SDK links RmlUi only inside VellumRmlUi::Core, so none of it ships.
RMLUI_UPSTREAM_COMPONENT = "VellumRmlUiUpstream"
# What RmlUi, FreeType and Lua install of their own. An SDK install tree may
# carry none of it, and it is all removing the upstream component may delete.
RMLUI_UPSTREAM_PATTERNS = (
    "include/RmlUi/*", "lib/cmake/RmlUi/*", "**/librmlui*",
    "include/freetype2/*", "**/libfreetype*",
    "include/lua*", "**/liblua*", "**/libvellum-rmlui-lua*",
)
# The mirror's CMake package, and the targets in it that SDK consumers link:
# an editor built on the mirror links MirrorView_core.
MIRROR_CMAKE_PACKAGE = "mirror/lib/cmake/VellumMirror"
MIRROR_PACKAGE_FILES = (f"{MIRROR_CMAKE_PACKAGE}/VellumMirrorTargets.cmake",)
MIRROR_REQUIRED_TARGETS = ("MirrorView_core",)
UI_PAYLOAD_ENTRIES = (
    "LICENSE.md", "README.md", "package.json", "package-lock.json", "scripts", "src", "test",
)
# Keep replacements the same length so paths can be canonicalized in place.
# Python versions use either six or eight random characters for a temporary
# directory name, so accept both forms at the installation boundary.
MACHO_TEMP_ROOT = b"vellum-sdk-artifact-00000000"
MACHO_TEMP_ROOT_SHORT = b"vellum-sdk-artifact-000000"
MACHO_TEMP_ROOT_TOKEN = re.compile(rb"vellum-sdk-artifact-[A-Za-z0-9_]{8}(?=$|[/\\\0])")
MACHO_TEMP_ROOT_SHORT_TOKEN = re.compile(rb"vellum-sdk-artifact-[A-Za-z0-9_]{6}(?=$|[/\\\0])")


def run(arguments: list[str], *, cwd: Path | None = None) -> None:
    completed = subprocess.run(
        arguments,
        cwd=cwd,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if completed.returncode:
        raise ArtifactError(
            f"command failed ({completed.returncode}): {' '.join(arguments)}\n"
            f"{completed.stdout}"
        )


def verify_cli_identity(repo: Path) -> None:
    cli = repo / "cli/vellum_cli.py"
    completed = subprocess.run(
        [sys.executable, str(cli), "--version"],
        cwd=repo,
        text=True,
        capture_output=True,
        check=False,
    )
    expected = f"vellum {CLI_VERSION}"
    if completed.returncode or completed.stdout.strip() != expected:
        detail = (completed.stdout + completed.stderr).strip()
        raise ArtifactError(
            f"authoring CLI identity must be exactly {expected!r}; got {detail!r}"
        )


def installed_cmake_target(install_tree: Path, target: str,
                           package_dir: str = "lib/cmake/Vellum") -> bool:
    package = install_tree / package_dir
    marker = f"Vellum::{target}"
    return any(marker in path.read_text(encoding="utf-8") for path in package.glob("*.cmake"))


def missing_mirror_targets(install_tree: Path) -> list[str]:
    return [
        f"Vellum::{target}" for target in MIRROR_REQUIRED_TARGETS
        if not installed_cmake_target(install_tree, target, MIRROR_CMAKE_PACKAGE)
    ]


def missing_package_files(install_tree: Path, files: Iterable[str]) -> list[str]:
    return [path for path in files if not (install_tree / path).is_file()]


def is_upstream_rmlui_path(relative: str) -> bool:
    """Whether an install-tree path is one of RMLUI_UPSTREAM_PATTERNS."""

    path = PurePosixPath(relative)
    for pattern in RMLUI_UPSTREAM_PATTERNS:
        if pattern.startswith("**/"):
            if fnmatch.fnmatchcase(path.name, pattern[3:]):
                return True
        elif fnmatch.fnmatchcase(relative, pattern):
            return True
    return False


def upstream_rmlui_leaks(install_tree: Path) -> list[str]:
    """RmlUi, FreeType or Lua files an SDK install tree must not carry."""

    return sorted(
        relative
        for path in install_tree.rglob("*")
        if (path.is_file() or path.is_symlink())
        and is_upstream_rmlui_path(relative := path.relative_to(install_tree).as_posix())
    )


def remove_install_component(build_dir: Path, install_tree: Path, component: str,
                             scratch: Path) -> list[str]:
    """Remove from install_tree every file one install component installs.

    A plain `cmake --install` installs every component. The component is
    installed alone into scratch to learn its files, which are then removed
    from install_tree with any directory they leave empty. Only paths matching
    RMLUI_UPSTREAM_PATTERNS may be removed: a component that installs anything
    else is refused, so the removal can never delete a Vellum file. Returns
    the removed paths.
    """

    if scratch.exists():
        shutil.rmtree(scratch)
    run(["cmake", "--install", str(build_dir), "--config", "Release",
         "--component", component, "--prefix", str(scratch)])
    if not scratch.exists():
        return []
    files = [
        path.relative_to(scratch).as_posix()
        for path in sorted(scratch.rglob("*"), key=lambda item: item.as_posix())
        if not (path.is_dir() and not path.is_symlink())
    ]
    unexpected = [relative for relative in files if not is_upstream_rmlui_path(relative)]
    if unexpected:
        raise ArtifactError(
            f"install component {component} installs files that are not RmlUi's own: "
            + ", ".join(unexpected)
        )
    removed: list[str] = []
    for relative in files:
        target = install_tree / relative
        if target.is_symlink() or target.exists():
            target.unlink()
            removed.append(relative)
            parent = target.parent
            while parent != install_tree and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
    shutil.rmtree(scratch)
    return removed


def prepare_ui_payload(repo: Path, payload: Path) -> None:
    source = repo / "packages/vellum-ui"
    destination = payload / "ui"
    destination.mkdir()
    for entry in UI_PAYLOAD_ENTRIES:
        item = source / entry
        if not item.exists():
            raise ArtifactError(f"@vellum/ui payload entry is missing: {item}")
        if item.is_dir():
            shutil.copytree(item, destination / entry)
        else:
            shutil.copy2(item, destination / entry)

    package = json.loads((destination / "package.json").read_text(encoding="utf-8"))
    runtime_dependencies = package.get("dependencies")
    development_dependencies = package.get("devDependencies")
    if (
        not isinstance(runtime_dependencies, dict)
        or not isinstance(development_dependencies, dict)
        or set(runtime_dependencies) & set(development_dependencies)
    ):
        raise ArtifactError(
            "@vellum/ui authoring dependencies must be disjoint exact runtime and development maps"
        )
    dependencies = {**runtime_dependencies, **development_dependencies}
    if set(dependencies) != {"esbuild", "typescript"}:
        raise ArtifactError("@vellum/ui has no pinned authoring dependencies")
    if any(not isinstance(version, str) or version[:1] in {"^", "~", ">", "<", "*"}
           for version in dependencies.values()):
        raise ArtifactError("@vellum/ui authoring dependencies must use exact versions")
    npm = shutil.which("npm")
    if npm is None:
        raise ArtifactError("--skia-archive requires npm to package @vellum/ui dependencies")
    run([
        npm, "ci", "--include=dev", "--ignore-scripts", "--no-audit", "--no-fund",
    ], cwd=destination)
    shutil.rmtree(destination / "node_modules/.bin", ignore_errors=True)
    for name, version in dependencies.items():
        installed = destination / "node_modules" / name / "package.json"
        if not installed.is_file():
            raise ArtifactError(f"@vellum/ui dependency was not installed: {name}@{version}")
        actual = json.loads(installed.read_text(encoding="utf-8")).get("version")
        if actual != version:
            raise ArtifactError(
                f"@vellum/ui dependency version mismatch: expected {name}@{version}, got {actual}"
            )


def installed_runtime_images(install_tree: Path, target: str) -> dict[str, str]:
    """The runtime images a pinned-Skia install tree's manifest names."""

    manifest = install_tree / RUNTIME_IMAGES_MANIFEST
    try:
        return runtime_images(manifest.read_bytes(), target)
    except (OSError, InstallError) as error:
        raise ArtifactError(f"cannot read SDK runtime image manifest: {error}") from error


def derive_capabilities(payload: Path, install_tree: Path, target: str) -> dict[str, object]:
    cmake_sdk = (install_tree / "lib/cmake/Vellum/VellumConfig.cmake").is_file()
    gpu_renderer = installed_cmake_target(install_tree, "Gpu")
    authoring_runtime = installed_cmake_target(install_tree, "Authoring")
    import_backend = (payload / "design-ir/bin/vellum-backend.js").is_file()
    ui_runtime = all((payload / path).exists() for path in (
        "ui/package.json",
        "ui/package-lock.json",
        "ui/src/index.js",
        "ui/node_modules/esbuild/package.json",
        "ui/node_modules/typescript/package.json",
    ))
    native_backend = all((payload / name).is_file() for name in (
        "vellum_native_backend.py", "vellum_png.py", "vellum_scenario.py",
    ))
    manifest = install_tree / RUNTIME_IMAGES_MANIFEST
    try:
        images = declared_runtime_images(manifest.read_bytes() if manifest.exists() else None, target)
    except (OSError, InstallError) as error:
        raise ArtifactError(f"cannot read SDK runtime image manifest: {error}") from error
    native_host = images is not None and not missing_package_files(install_tree, (
        *NATIVE_HOST_FILES, *(images[name] for name in NATIVE_HOST_IMAGES),
    ))
    node_runtime = (
        any((payload / name).is_file() for name in ("node/bin/node", "node/bin/node.exe"))
        and (payload / "node/LICENSE").is_file()
        and (payload / "node/provenance.json").is_file()
    )
    native_ready = (
        gpu_renderer and authoring_runtime and ui_runtime and native_backend and
        native_host and node_runtime
    )
    web_backend = all((payload / name).is_file() for name in (
        "vellum_web_backend.py", "vellum_scenario.py", "vellum_browser.py",
        "vellum_interaction.py", "vellum_html_source.py",
    ))
    web_runtime = all((payload / "web" / name).is_file() for name in (
        "manifest.json", "vellum_web_core.js", "vellum_web_core.wasm",
        "index.html", "style.css", "vellum_host.js",
        "browser_component_adapter.cpp", "text_semantics.js",
        "check_wasm_no_engine.py",
    ))
    web_ready = ui_runtime and node_runtime and web_backend and web_runtime
    custom_components = (
        native_ready and installed_cmake_target(install_tree, "ComponentAbi") and
        (install_tree / "include/vellum/components/abi.h").is_file()
    )
    commands = {name: False for name in COMMAND_NAMES}
    commands["import"] = import_backend
    commands["reimport"] = import_backend
    for name in NATIVE_COMMANDS:
        commands[name] = native_ready
    for name in WEB_COMMANDS:
        commands[name] = commands[name] or web_ready
    return {
        "cmake_sdk": cmake_sdk,
        "authoring_cli": (payload / "vellum_cli.py").is_file(),
        "gpu_renderer": gpu_renderer,
        "node_runtime": node_runtime,
        "custom_components": custom_components,
        "commands": commands,
        "authoring": {
            "text_input_v1": {
                "retained_tree": ui_runtime,
                "native_pointer_focus": native_ready,
                "native_direct_text": native_ready,
                "ime_composition": native_ready or web_ready,
                "caret_and_selection": native_ready or web_ready,
                "clipboard_editing": False,
                "accessibility_text": native_ready or web_ready,
                "mobile": False,
            },
            "scenario_v1": {
                "input": native_ready,
                "key": native_ready,
                "maximum_steps": 1000,
                "maximum_input_utf8_bytes": 64 * 1024,
                "keys": [
                    "Enter", "Escape", "Backspace", "Tab", "ArrowUp", "ArrowDown",
                    "ArrowLeft", "ArrowRight", "Home", "End", "Delete",
                ] if native_ready else [],
            },
            "persistence": {
                "state_v1": native_ready,
                "macos_application_support": native_ready,
                "atomic_snapshot_write": native_ready,
                "migration_api": False,
                "key_value_store": False,
                "sync": False,
            },
        },
        "targets": {
            "macos": {"commands": {name: native_ready for name in NATIVE_COMMANDS}},
            "web": {"commands": {
                name: (web_ready if name in WEB_COMMANDS else False)
                for name in NATIVE_COMMANDS
            }},
        },
    }


def check_profile_install(install_tree: Path, profile: SdkProfile, target: str) -> None:
    """Refuse a pinned-Skia install tree that lacks what its profile ships.

    Every profile installs the GPU renderer and the landed mirror's units and
    carries none of RmlUi's own files; the native application profile also
    installs the authoring runtime, the app host and the VellumRmlUi package.
    """

    images = installed_runtime_images(install_tree, target)
    if not installed_cmake_target(install_tree, "Gpu") or missing_package_files(
        install_tree, (images["provider"],)
    ):
        raise ArtifactError("--skia-archive build did not install the GPU renderer")
    if profile.application and not (
        installed_cmake_target(install_tree, "Authoring") and
        not missing_package_files(install_tree, NATIVE_HOST_FILES)
    ):
        raise ArtifactError(
            "--skia-archive build did not install the complete native application runtime"
        )
    if missing_package_files(install_tree, (
        *MIRROR_PACKAGE_FILES, *(path for name, path in images.items() if name != "provider"),
    )):
        raise ArtifactError("--skia-archive build did not install the landed mirror's units")
    if missing := missing_mirror_targets(install_tree):
        raise ArtifactError(
            "--skia-archive build did not export the mirror's " + ", ".join(missing)
        )
    if leaks := upstream_rmlui_leaks(install_tree):
        raise ArtifactError("SDK install tree carries RmlUi's own files: " + ", ".join(leaks))
    if profile.application and (missing := missing_package_files(install_tree, RMLUI_PACKAGE_FILES)):
        raise ArtifactError(
            "--skia-archive build did not install the VellumRmlUi package: " + ", ".join(missing)
        )


def copy_web_payload(source: Path, destination: Path, commit: str) -> None:
    manifest_path = source / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ArtifactError(f"invalid web payload manifest: {error}") from error
    if (
        not isinstance(manifest, dict) or manifest.get("schema") != "vellum.web-payload.v1" or
        manifest.get("source_commit") != commit or not isinstance(manifest.get("files"), dict)
    ):
        raise ArtifactError("web payload does not match the SDK source commit")
    expected = manifest["files"]
    actual_names = {path.name for path in source.iterdir() if path.is_file() and path.name != "manifest.json"}
    if actual_names != set(expected):
        raise ArtifactError("web payload files do not match its manifest")
    for name, record in expected.items():
        path = source / name
        if (
            not isinstance(record, dict) or record.get("sha256") != sha256(path) or
            record.get("size") != path.stat().st_size
        ):
            raise ArtifactError(f"web payload hash or size mismatch: {name}")
    shutil.copytree(source, destination)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_node_inputs(
    binary: Path,
    license_path: Path,
    provenance_path: Path,
    *,
    version: str,
    target: str,
) -> dict[str, str]:
    try:
        provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ArtifactError(f"invalid --node-provenance JSON: {error}") from error
    required = {
        "schema", "name", "version", "target", "source_url", "distribution_sha256",
        "binary_sha256", "license_file", "license_sha256",
    }
    if not isinstance(provenance, dict) or set(provenance) != required:
        raise ArtifactError("--node-provenance has missing or unknown fields")
    if (
        provenance["schema"] != NODE_PROVENANCE_SCHEMA
        or provenance["name"] != "Node.js"
        or provenance["version"] != version.removeprefix("v")
        or provenance["target"] != target
        or not isinstance(provenance["source_url"], str)
        or not provenance["source_url"].startswith("https://")
        or provenance["license_file"] != "LICENSE"
        or any(
            not isinstance(provenance[field], str)
            or re.fullmatch(r"[0-9a-f]{64}", provenance[field]) is None
            for field in ("distribution_sha256", "binary_sha256", "license_sha256")
        )
    ):
        raise ArtifactError("--node-provenance compatibility fields are malformed")
    if not license_path.is_file() or license_path.stat().st_size < 100:
        raise ArtifactError("--node-license must be the complete Node.js license file")
    if provenance["binary_sha256"] != sha256(binary):
        raise ArtifactError("--node-provenance binary_sha256 does not match --node-binary")
    if provenance["license_sha256"] != sha256(license_path):
        raise ArtifactError("--node-provenance license_sha256 does not match --node-license")
    return provenance


def normalize_static_archive(path: Path) -> None:
    """Remove BSD ar member timestamps/owner ids without changing object bytes."""

    data = bytearray(path.read_bytes())
    if not data.startswith(b"!<arch>\n"):
        raise ArtifactError(f"installed static library is not an ar archive: {path}")
    offset = 8
    while offset < len(data):
        if offset + 60 > len(data) or data[offset + 58:offset + 60] != b"`\n":
            raise ArtifactError(f"installed static library has a malformed member header: {path}")
        try:
            member_size = int(bytes(data[offset + 48:offset + 58]).decode("ascii").strip())
        except ValueError as error:
            raise ArtifactError(f"installed static library has an invalid member size: {path}") from error
        data[offset + 16:offset + 28] = b"0".ljust(12)
        data[offset + 28:offset + 34] = b"0".ljust(6)
        data[offset + 34:offset + 40] = b"0".ljust(6)
        offset += 60 + member_size
        if offset % 2:
            offset += 1
    if offset != len(data):
        raise ArtifactError(f"installed static library has trailing malformed data: {path}")
    path.write_bytes(data)


def rewrite_macho_uuid(path: Path, identity: bytes) -> None:
    """Replace one thin 64-bit Mach-O LC_UUID without changing its layout."""

    if len(identity) != 16:
        raise ArtifactError("Mach-O UUID identity must contain exactly 16 bytes")
    data = bytearray(path.read_bytes())
    if len(data) < 32 or data[:4] != b"\xcf\xfa\xed\xfe":
        raise ArtifactError(f"installed native host is not a thin little-endian Mach-O 64 file: {path}")
    command_count, command_bytes = struct.unpack_from("<II", data, 16)
    command_end = 32 + command_bytes
    if command_end > len(data):
        raise ArtifactError(f"installed native host has malformed Mach-O load commands: {path}")
    offset = 32
    uuid_offsets: list[int] = []
    for _ in range(command_count):
        if offset + 8 > command_end:
            raise ArtifactError(f"installed native host has a truncated Mach-O command: {path}")
        command, size = struct.unpack_from("<II", data, offset)
        if size < 8 or offset + size > command_end:
            raise ArtifactError(f"installed native host has an invalid Mach-O command size: {path}")
        if command == 0x1B:
            if size != 24:
                raise ArtifactError(f"installed native host has a malformed LC_UUID: {path}")
            uuid_offsets.append(offset + 8)
        offset += size
    if offset != command_end or len(uuid_offsets) != 1:
        raise ArtifactError(f"installed native host must contain exactly one LC_UUID: {path}")
    uuid_offset = uuid_offsets[0]
    data[uuid_offset:uuid_offset + 16] = identity
    path.write_bytes(data)


def canonicalize_macho_temp_root(path: Path) -> None:
    """Replace random SDK build-root suffixes without changing Mach-O size."""

    original = path.read_bytes()
    matches = [
        (match, MACHO_TEMP_ROOT)
        for match in MACHO_TEMP_ROOT_TOKEN.finditer(original)
    ] + [
        (match, MACHO_TEMP_ROOT_SHORT)
        for match in MACHO_TEMP_ROOT_SHORT_TOKEN.finditer(original)
    ]
    if not matches:
        return
    data = bytearray(original)
    for match, replacement in sorted(matches, key=lambda item: item[0].start(), reverse=True):
        if len(replacement) != match.end() - match.start():
            raise ArtifactError(
                f"canonical Mach-O temporary-root token does not fit: {path}"
            )
        data[match.start():match.end()] = replacement
    if len(data) != len(original):
        raise ArtifactError(f"canonical Mach-O temporary-root rewrite changed size: {path}")
    path.write_bytes(data)


# Executables every native SDK installs, and those a configuration may leave
# out (vellum-design-debug needs the mirrored script unit, and its CMake skips
# it without one).
REQUIRED_NATIVE_EXECUTABLES = ("vellum-app-host", "vellum-source-adapter", "vellum-design-emit", "vellum-design-tool",
                               "vellum-gpu-adapter-probe")
OPTIONAL_NATIVE_EXECUTABLES = ("vellum-design-debug",)


def executables_to_normalize(bin_dir: Path) -> list[Path]:
    """The installed executables to normalize: every required one, and each optional one present."""
    paths = [bin_dir / name for name in REQUIRED_NATIVE_EXECUTABLES]
    paths += [bin_dir / name for name in OPTIONAL_NATIVE_EXECUTABLES if (bin_dir / name).is_file()]
    return paths


def normalize_macho_executable(path: Path, commit: str, target: str) -> None:
    """Give an installed executable a deterministic UUID and ad-hoc signature."""

    identity = bytearray(hashlib.sha256(
        f"{path.name}\0{commit}\0{target}".encode("utf-8")
    ).digest()[:16])
    identity[6] = (identity[6] & 0x0F) | 0x50
    identity[8] = (identity[8] & 0x3F) | 0x80
    rewrite_macho_uuid(path, bytes(identity))
    codesign = shutil.which("codesign")
    if codesign is None:
        raise ArtifactError("deterministic Darwin artifacts require codesign")
    canonicalize_macho_temp_root(path)
    run([
        codesign, "--force", "--sign", "-", "--identifier",
        f"org.generous.vellum.{path.name.removeprefix('vellum-')}", str(path),
    ])
    run([codesign, "--verify", "--strict", str(path)])


def normalize_macho_dylibs(install_tree: Path, commit: str, target: str) -> None:
    """Give every installed dylib stable UUID and ad-hoc signature identities."""

    codesign = shutil.which("codesign")
    if codesign is None:
        raise ArtifactError("deterministic Darwin artifacts require codesign")
    for path in sorted(install_tree.rglob("*.dylib")):
        # A versioned library installs with symlinks to it (libx.0.1.dylib ->
        # libx.0.1.10.dylib). Each real file is normalized once, under its own
        # name; the payload copy dereferences the links into identical files.
        if path.is_symlink():
            continue
        relative = path.relative_to(install_tree).as_posix()
        identity = bytearray(hashlib.sha256(
            f"vellum-dylib\0{relative}\0{commit}\0{target}".encode("utf-8")
        ).digest()[:16])
        identity[6] = (identity[6] & 0x0F) | 0x50
        identity[8] = (identity[8] & 0x3F) | 0x80
        canonicalize_macho_temp_root(path)
        rewrite_macho_uuid(path, bytes(identity))
        identifier = "org.generous.vellum.dylib." + hashlib.sha256(
            relative.encode("utf-8")
        ).hexdigest()[:16]
        run([codesign, "--force", "--sign", "-", "--identifier", identifier, str(path)])
        run([codesign, "--verify", "--strict", str(path)])


def native_identity(kind: str, relative: str, commit: str, target: str) -> bytes:
    """A stable 32-byte identity for one installed binary of one SDK build."""

    return hashlib.sha256(f"{kind}\0{relative}\0{commit}\0{target}".encode("utf-8")).digest()


# The machine each artifact architecture names, as ELF e_machine and PE
# Machine values. A binary built for another machine is refused, so a
# mislabelled archive cannot be produced.
ELF_MACHINES = {"x64": 62, "arm64": 183}
PE_MACHINES = {"x64": 0x8664, "arm64": 0xAA64}
ELF_NT_GNU_BUILD_ID = 3


def target_architecture(target: str) -> str:
    architecture = target.partition("-")[2]
    if architecture not in ELF_MACHINES:
        raise ArtifactError(f"unsupported artifact architecture in target {target!r}")
    return architecture


def elf_sections(data: bytes, path: Path) -> list[tuple[int, int, int, int]]:
    """(type, offset, size, link) of every section of a little-endian ELF64 file."""

    if len(data) < 64 or data[4] != 2 or data[5] != 1:
        raise ArtifactError(f"installed ELF file is not little-endian ELF64: {path}")
    section_offset, = struct.unpack_from("<Q", data, 0x28)
    entry_size, count = struct.unpack_from("<HH", data, 0x3A)
    if count == 0 or entry_size != 64 or section_offset + count * 64 > len(data):
        raise ArtifactError(f"installed ELF file has a malformed section table: {path}")
    sections = []
    for index in range(count):
        base = section_offset + index * 64
        kind, = struct.unpack_from("<I", data, base + 4)
        offset, size = struct.unpack_from("<QQ", data, base + 24)
        link, = struct.unpack_from("<I", data, base + 40)
        if kind != 8 and offset + size > len(data):  # SHT_NOBITS occupies no file bytes
            raise ArtifactError(f"installed ELF file has a section past its end: {path}")
        sections.append((kind, offset, size, link))
    return sections


def elf_build_id_offsets(data: bytes, sections: list[tuple[int, int, int, int]],
                         path: Path) -> list[tuple[int, int]]:
    """(offset, size) of the descriptor of every GNU build-id note."""

    found = []
    for kind, offset, size, _ in sections:
        if kind != 7:  # SHT_NOTE
            continue
        cursor, end = offset, offset + size
        while cursor + 12 <= end:
            name_size, descriptor_size, note_type = struct.unpack_from("<III", data, cursor)
            name_start = cursor + 12
            descriptor_start = name_start + ((name_size + 3) & ~3)
            cursor = descriptor_start + ((descriptor_size + 3) & ~3)
            if cursor > end:
                raise ArtifactError(f"installed ELF file has a truncated note: {path}")
            if note_type == ELF_NT_GNU_BUILD_ID and data[name_start:name_start + name_size] == b"GNU\0":
                found.append((descriptor_start, descriptor_size))
    return found


def elf_search_paths(data: bytes, sections: list[tuple[int, int, int, int]],
                     path: Path) -> list[str]:
    """Every DT_RPATH and DT_RUNPATH entry of the file's dynamic section."""

    entries = []
    for kind, offset, size, link in sections:
        if kind != 6:  # SHT_DYNAMIC
            continue
        if link >= len(sections):
            raise ArtifactError(f"installed ELF file has a dynamic section without strings: {path}")
        strings_offset, strings_size = sections[link][1], sections[link][2]
        for base in range(offset, offset + size - 15, 16):
            tag, value = struct.unpack_from("<qQ", data, base)
            if tag == 0:
                break
            if tag in (15, 29):  # DT_RPATH, DT_RUNPATH
                if value >= strings_size:
                    raise ArtifactError(f"installed ELF file has a malformed search path: {path}")
                start = strings_offset + value
                end = data.find(b"\0", start, strings_offset + strings_size)
                if end < 0:
                    raise ArtifactError(f"installed ELF file has an unterminated search path: {path}")
                text = data[start:end].decode("utf-8", "replace")
                # Empty components make the dynamic loader search its working
                # directory and are therefore unsafe, just like absolute paths.
                entries.extend(text.split(":"))
    return entries


def normalize_elf_binary(path: Path, relative: str, commit: str, target: str) -> None:
    """Give one installed ELF executable or shared object a stable identity.

    The file must be ELF64 for the target's machine, carry exactly one GNU
    build-id (the ELF counterpart of a Mach-O LC_UUID), and search for its
    libraries only relative to itself: an absolute RPATH would point into the
    machine that built it. The build-id is replaced by one derived from the
    file's install path, the source commit and the target, without changing
    the file's layout.
    """

    canonicalize_macho_temp_root(path)
    data = bytearray(path.read_bytes())
    sections = elf_sections(data, path)
    machine, = struct.unpack_from("<H", data, 18)
    if machine != ELF_MACHINES[target_architecture(target)]:
        raise ArtifactError(f"installed ELF file is not built for {target}: {path}")
    absolute = [
        entry for entry in elf_search_paths(data, sections, path)
        if entry not in ("$ORIGIN", "${ORIGIN}")
        and not entry.startswith(("$ORIGIN/", "${ORIGIN}/"))
    ]
    if absolute:
        raise ArtifactError(
            f"installed ELF file searches absolute library paths {absolute}: {path}"
        )
    build_ids = elf_build_id_offsets(data, sections, path)
    if len(build_ids) != 1:
        raise ArtifactError(f"installed ELF file must contain exactly one GNU build-id: {path}")
    offset, size = build_ids[0]
    if not 8 <= size <= 32:
        raise ArtifactError(f"installed ELF file has a malformed GNU build-id: {path}")
    data[offset:offset + size] = native_identity("vellum-elf", relative, commit, target)[:size]
    path.write_bytes(data)


def pe_checksum(data: bytes, checksum_offset: int) -> int:
    """The PE image checksum, computed with its own field read as zero."""

    padded = bytes(data[:checksum_offset]) + b"\0\0\0\0" + bytes(data[checksum_offset + 4:])
    if len(padded) % 2:
        padded += b"\0"
    total = 0
    for (word,) in struct.iter_unpack("<H", padded):
        total += word
        total = (total & 0xFFFF) + (total >> 16)
    total = (total & 0xFFFF) + (total >> 16)
    return (total + len(data)) & 0xFFFFFFFF


def normalize_pe_binary(path: Path, relative: str, commit: str, target: str) -> None:
    """Give one installed PE32+ executable or DLL a stable identity.

    The linker stamps the COFF header, the export directory and each debug
    directory entry with a time, and a CodeView record with a random GUID.
    Each is replaced by a value derived from the file's install path, the
    source commit and the target, and the image checksum is recomputed. The
    file must be PE32+ for the target's machine.
    """

    canonicalize_macho_temp_root(path)
    data = bytearray(path.read_bytes())
    if len(data) < 64 or data[:2] != b"MZ":
        raise ArtifactError(f"installed PE file has no DOS header: {path}")
    header, = struct.unpack_from("<I", data, 0x3C)
    if header + 24 > len(data) or data[header:header + 4] != b"PE\0\0":
        raise ArtifactError(f"installed PE file has no PE signature: {path}")
    machine, section_count = struct.unpack_from("<HH", data, header + 4)
    if machine != PE_MACHINES[target_architecture(target)]:
        raise ArtifactError(f"installed PE file is not built for {target}: {path}")
    optional_size, = struct.unpack_from("<H", data, header + 20)
    optional = header + 24
    if optional + optional_size > len(data) or optional_size < 112 or \
            struct.unpack_from("<H", data, optional)[0] != 0x20B:
        raise ArtifactError(f"installed PE file is not PE32+: {path}")
    directory_count, = struct.unpack_from("<I", data, optional + 108)
    if 112 + directory_count * 8 > optional_size:
        raise ArtifactError(f"installed PE file has a malformed data directory: {path}")
    section_table = optional + optional_size
    if section_table + section_count * 40 > len(data):
        raise ArtifactError(f"installed PE file has a malformed section table: {path}")
    sections = [struct.unpack_from("<IIII", data, section_table + index * 40 + 8)
                for index in range(section_count)]
    if directory_count > 4 and any(struct.unpack_from("<II", data, optional + 112 + 4 * 8)):
        # A signed image is someone else's binary; rewriting it would break
        # its Authenticode signature.
        raise ArtifactError(f"installed PE file carries a signature and is not Vellum's to rewrite: {path}")

    def file_offset(rva: int, size: int) -> int:
        for virtual_size, address, raw_size, raw_offset in sections:
            if address <= rva and rva + size <= address + max(virtual_size, raw_size):
                offset = raw_offset + rva - address
                if offset + size <= raw_offset + raw_size and offset + size <= len(data):
                    return offset
        raise ArtifactError(f"installed PE file has a directory outside its sections: {path}")

    def directory(index: int) -> tuple[int, int]:
        if index >= directory_count:
            return 0, 0
        return struct.unpack_from("<II", data, optional + 112 + index * 8)

    identity = native_identity("vellum-pe", relative, commit, target)
    stamp = identity[:4]
    data[header + 8:header + 12] = stamp
    export_rva, export_size = directory(0)
    if export_rva and export_size:
        offset = file_offset(export_rva, 40)
        data[offset + 4:offset + 8] = stamp
    debug_rva, debug_size = directory(6)
    if debug_rva and debug_size:
        if debug_size % 28:
            raise ArtifactError(f"installed PE file has a malformed debug directory: {path}")
        base = file_offset(debug_rva, debug_size)
        for entry in range(base, base + debug_size, 28):
            data[entry + 4:entry + 8] = stamp
            kind, size, _, pointer = struct.unpack_from("<IIII", data, entry + 12)
            if kind == 2:  # IMAGE_DEBUG_TYPE_CODEVIEW
                if size < 24 or pointer + size > len(data) or data[pointer:pointer + 4] != b"RSDS":
                    raise ArtifactError(f"installed PE file has a malformed CodeView record: {path}")
                data[pointer + 4:pointer + 20] = identity[4:20]
    checksum_offset = optional + 64
    struct.pack_into("<I", data, checksum_offset, pe_checksum(data, checksum_offset))
    path.write_bytes(data)


def normalize_native_binaries(install_tree: Path, commit: str, target: str,
                              signed_vendor: dict[str, str]) -> list[str]:
    """Normalize every installed ELF or PE executable and shared library of a target.

    Each real file whose leading bytes mark it as the target's executable
    format is normalized once under its install path; symlinks (versioned
    shared-object names) are skipped, as for dylibs. A Linux tree may carry no
    PE file and a Windows tree no ELF file. A signed vendor binary (install
    path to SHA-256, from signed_vendor_binaries) is kept verbatim when its
    digest matches and refused when it does not. Returns the normalized paths.
    """

    operating_system = target.partition("-")[0]
    if operating_system not in ("linux", "windows"):
        raise ArtifactError(f"no ELF or PE normalization for target {target!r}")
    target_architecture(target)
    if operating_system == "windows":
        # The CodeView GUID is rewritten, so a shipped PDB would no longer
        # match its image.
        if pdbs := sorted(path.relative_to(install_tree).as_posix()
                          for path in install_tree.rglob("*.pdb")):
            raise ArtifactError(f"{target} install tree carries program databases: {', '.join(pdbs)}")
    normalized = []
    for path in sorted(install_tree.rglob("*"), key=lambda item: item.as_posix()):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as handle:
            magic = handle.read(4)
        relative = path.relative_to(install_tree).as_posix()
        if relative in signed_vendor:
            if sha256(path) != signed_vendor[relative]:
                raise ArtifactError(f"signed vendor binary differs from its listed digest: {relative}")
            continue
        if magic == b"\x7fELF":
            if operating_system != "linux":
                raise ArtifactError(f"{target} install tree carries an ELF file: {relative}")
            normalize_elf_binary(path, relative, commit, target)
        elif magic[:2] == b"MZ":
            if operating_system != "windows":
                raise ArtifactError(f"{target} install tree carries a PE file: {relative}")
            normalize_pe_binary(path, relative, commit, target)
        else:
            continue
        normalized.append(relative)
    return normalized


def static_archives(install_tree: Path, target: str) -> list[Path]:
    """The installed static and import libraries, which are ar archives on every target."""

    patterns = ("*.a", "*.lib") if target.startswith("windows-") else ("*.a",)
    return sorted({path for pattern in patterns for path in install_tree.rglob(pattern)
                   if not path.is_symlink()})


def deterministic_build_flags(target: str, temporary: Path,
                              canonical_root: str) -> dict[str, str]:
    """Compiler and linker flags that keep a target's build reproducible.

    GCC and Clang remap the per-build temporary root in source, macro and
    debug paths. On Linux the linker always writes a GNU build-id, which
    normalization requires. MSVC has no prefix map: /Brepro replaces its
    object, library and image timestamps with content hashes, and the
    temporary root is canonicalized in the installed binaries afterwards. It
    is passed through the _INIT variables, to which CMake's MSVC platform
    module appends its defaults (/EHsc, /machine), where setting the flags
    themselves would replace them.
    """

    if target.startswith("windows-"):
        return {f"CMAKE_{name}_FLAGS_INIT": "/Brepro" for name in (
            "C", "CXX", "EXE_LINKER", "SHARED_LINKER", "STATIC_LINKER",
        )}
    path_map_flags = " ".join((
        f"-ffile-prefix-map={temporary}={canonical_root}",
        f"-fmacro-prefix-map={temporary}={canonical_root}",
        f"-fdebug-prefix-map={temporary}={canonical_root}",
    ))
    flags = {f"CMAKE_{language}_FLAGS": path_map_flags
             for language in ("C", "CXX", "OBJC", "OBJCXX")}
    if target.startswith("linux-"):
        flags["CMAKE_EXE_LINKER_FLAGS"] = "-Wl,--build-id=sha1"
        flags["CMAKE_SHARED_LINKER_FLAGS"] = "-Wl,--build-id=sha1"
    return flags


def generator_options(target: str) -> list[str]:
    """Ninja where it is on PATH, except on Windows, which uses the Visual Studio generator."""

    if target.startswith("windows-"):
        return ["-A", {"x64": "x64", "arm64": "ARM64"}[target_architecture(target)]]
    return ["-G", "Ninja"] if shutil.which("ninja") else []


def target_name() -> str:
    os_name = platform.system().lower()
    os_part = {"darwin": "darwin", "linux": "linux", "windows": "windows"}.get(os_name)
    if not os_part:
        raise ArtifactError(f"unsupported artifact operating system: {platform.system()}")
    machine = platform.machine().lower()
    # x64 is the name renderer-lock.json, the release matrix and Pulp's lock
    # give an x86-64 platform.
    arch_part = {
        "arm64": "arm64",
        "aarch64": "arm64",
        "x86_64": "x64",
        "amd64": "x64",
    }.get(machine)
    if not arch_part:
        raise ArtifactError(f"unsupported artifact architecture: {platform.machine()}")
    return f"{os_part}-{arch_part}"


def source_identity(repo: Path, override: str | None, allow_dirty: bool) -> tuple[str, bool]:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, text=True, capture_output=True, check=False
    )
    value = completed.stdout.strip()
    if completed.returncode or len(value) != 40:
        raise ArtifactError("could not resolve the Vellum source commit")
    if override:
        if len(override) != 40 or any(character not in "0123456789abcdef" for character in override):
            raise ArtifactError("--source-commit must be a lowercase 40-character Git SHA")
        if override != value:
            raise ArtifactError("--source-commit must equal the checked-out Vellum HEAD")
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=repo,
        text=True,
        capture_output=True,
        check=False,
    )
    if status.returncode:
        raise ArtifactError("could not inspect the Vellum source tree")
    clean = not bool(status.stdout.strip())
    if not clean and not allow_dirty:
        raise ArtifactError(
            "refusing to attribute an SDK artifact to HEAD from a dirty source tree; "
            "commit the source first"
        )
    return value, clean


def payload_files(payload: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    # Canonical order is the relative POSIX path string, the order the installer
    # verifies. Sorting Path objects compares components, which puts `view/x`
    # before `view-audio/y`; as strings `-` sorts before `/`.
    files = (item for item in payload.rglob("*") if item.is_file())
    for path in sorted(files, key=lambda item: item.relative_to(payload).as_posix()):
        relative = path.relative_to(payload).as_posix()
        rows.append(
            {
                "path": relative,
                "sha256": sha256(path),
                "size": path.stat().st_size,
                "executable": bool(path.stat().st_mode & stat.S_IXUSR),
            }
        )
    return rows


def normalized_tarinfo(path: Path, arcname: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(arcname)
    mode = path.stat().st_mode
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    if path.is_dir():
        info.type = tarfile.DIRTYPE
        info.mode = 0o755
        info.size = 0
    elif path.is_file():
        info.type = tarfile.REGTYPE
        info.mode = 0o755 if mode & stat.S_IXUSR else 0o644
        info.size = path.stat().st_size
    else:
        raise ArtifactError(f"artifact payload contains unsupported entry: {path}")
    return info


def write_archive(payload: Path, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    with temporary.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                for path in sorted(payload.rglob("*"), key=lambda item: item.relative_to(payload).as_posix()):
                    arcname = path.relative_to(payload).as_posix()
                    info = normalized_tarinfo(path, arcname)
                    if path.is_file():
                        with path.open("rb") as handle:
                            archive.addfile(info, handle)
                    else:
                        archive.addfile(info)
    os.replace(temporary, output)


def copy_payload(
    repo: Path,
    install_tree: Path,
    payload: Path,
    commit: str,
    source_tree_clean: bool,
    target: str,
    *,
    include_ui: bool,
    web_payload: Path | None = None,
    node_binary: Path | None = None,
    node_license: Path | None = None,
    node_provenance: dict[str, str] | None = None,
) -> dict[str, object]:
    shutil.copy2(repo / "cli/vellum_cli.py", payload / "vellum_cli.py")
    shutil.copy2(repo / "cli/vellum_illustrator.py", payload / "vellum_illustrator.py")
    shutil.copy2(repo / "cli/vellum_import_assets.py", payload / "vellum_import_assets.py")
    shutil.copy2(repo / "cli/vellum_dev.py", payload / "vellum_dev.py")
    shutil.copy2(repo / "cli/vellum_backend.py", payload / "vellum_backend.py")
    shutil.copy2(repo / "cli/vellum_manifest.py", payload / "vellum_manifest.py")
    shutil.copy2(repo / "cli/vellum_png.py", payload / "vellum_png.py")
    shutil.copy2(repo / "cli/vellum_image_compare.py", payload / "vellum_image_compare.py")
    shutil.copy2(repo / "cli/vellum_scenario.py", payload / "vellum_scenario.py")
    shutil.copy2(repo / "cli/vellum_cdp.py", payload / "vellum_cdp.py")
    shutil.copy2(repo / "cli/vellum_cdp_client.py", payload / "vellum_cdp_client.py")
    shutil.copy2(repo / "cli/vellum_browser.py", payload / "vellum_browser.py")
    shutil.copy2(repo / "cli/vellum_interaction.py", payload / "vellum_interaction.py")
    shutil.copy2(repo / "cli/vellum_ui_build.py", payload / "vellum_ui_build.py")
    shutil.copy2(repo / "cli/vellum_ui_lint.py", payload / "vellum_ui_lint.py")
    shutil.copytree(
        repo / ".agents/skills/vellum-app-authoring",
        payload / ".agents/skills/vellum-app-authoring",
    )
    shutil.copytree(repo / "templates", payload / "templates")
    shutil.copytree(install_tree, payload / "sdk")
    design_ir_source = repo / "packages/vellum-design-ir"
    design_ir_payload = payload / "design-ir"
    design_ir_payload.mkdir()
    for entry in DESIGN_IR_PAYLOAD_ENTRIES:
        source = design_ir_source / entry
        destination = design_ir_payload / entry
        if source.is_dir():
            shutil.copytree(source, destination)
        else:
            shutil.copy2(source, destination)
    if include_ui:
        prepare_ui_payload(repo, payload)
        native_backend = repo / "cli/vellum_native_backend.py"
        if native_backend.is_file():
            shutil.copy2(native_backend, payload / "vellum_native_backend.py")
    if web_payload is not None:
        copy_web_payload(web_payload, payload / "web", commit)
        shutil.copy2(repo / "cli/vellum_web_backend.py", payload / "vellum_web_backend.py")
        shutil.copy2(repo / "cli/vellum_html_source.py", payload / "vellum_html_source.py")
    if node_binary is not None:
        if node_license is None or node_provenance is None:
            raise ArtifactError("Node payload is missing validated license or provenance")
        node_destination = payload / "node/bin" / (
            "node.exe" if node_binary.suffix.lower() == ".exe" else "node"
        )
        node_destination.parent.mkdir(parents=True)
        shutil.copy2(node_binary, node_destination)
        node_destination.chmod(0o755)
        shutil.copy2(node_license, payload / "node/LICENSE")
        (payload / "node/provenance.json").write_text(
            json.dumps(node_provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    capabilities = derive_capabilities(payload, install_tree, target)
    metadata: dict[str, object] = {
        "schema": METADATA_SCHEMA,
        "framework_version": FRAMEWORK_VERSION,
        "cli_version": CLI_VERSION,
        "cli_api": CLI_API,
        "source_commit": commit,
        "source_tree_clean": source_tree_clean,
        "target": target,
        "capabilities": capabilities,
    }
    metadata["files"] = payload_files(payload)
    (payload / "metadata.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return metadata


def build(args: argparse.Namespace) -> dict[str, object]:
    repo = args.repo.resolve()
    output_dir = args.output_dir.resolve()
    verify_cli_identity(repo)
    commit, source_tree_clean = source_identity(repo, args.source_commit, args.allow_dirty)
    target = args.target or target_name()
    skia_archive = args.skia_archive.resolve() if args.skia_archive else None
    profile = sdk_profile(target) if skia_archive else None
    web_payload = args.web_payload.resolve() if args.web_payload else None
    node_binary = args.node_binary.resolve() if args.node_binary else None
    node_license = args.node_license.resolve() if args.node_license else None
    node_provenance_path = args.node_provenance.resolve() if args.node_provenance else None
    node_provenance = None
    if skia_archive and not skia_archive.is_file():
        raise ArtifactError(f"--skia-archive does not exist: {skia_archive}")
    if skia_archive and args.graphics == "off":
        raise ArtifactError("--skia-archive cannot be combined with --graphics off")
    if web_payload is not None and not web_payload.is_dir():
        raise ArtifactError(f"--web-payload does not exist: {web_payload}")
    if node_binary is not None and (not node_binary.is_file() or not os.access(node_binary, os.X_OK)):
        raise ArtifactError(f"--node-binary must be an executable file: {node_binary}")
    if node_binary is not None:
        node_probe = subprocess.run(
            [str(node_binary), "--version"], text=True, capture_output=True, check=False
        )
        match = re.fullmatch(r"v?(\d+)(?:\.\d+){0,2}", node_probe.stdout.strip())
        if node_probe.returncode or not match or int(match.group(1)) < 20:
            raise ArtifactError("--node-binary must execute as Node.js 20 or newer")
        if node_license is None or node_provenance_path is None:
            raise ArtifactError(
                "--node-binary requires exact --node-license and --node-provenance inputs"
            )
        node_provenance = validate_node_inputs(
            node_binary, node_license, node_provenance_path,
            version=node_probe.stdout.strip(), target=target,
        )
    elif node_license is not None or node_provenance_path is not None:
        raise ArtifactError("--node-license/--node-provenance require --node-binary")
    if (web_payload is not None or (profile and profile.application)) and node_binary is None:
        raise ArtifactError("application runtime payloads require an exact --node-binary")
    graphics = bool(skia_archive) or args.graphics == "on" or (
        args.graphics == "auto" and platform.system() == "Darwin"
    )
    output_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="vellum-sdk-artifact-") as temporary_text:
        temporary = Path(temporary_text)
        build_dir = temporary / "build"
        install_tree = temporary / "install"
        payload = temporary / "payload"
        payload.mkdir()
        # The artifact is built twice in the reproducibility gate. Remap the
        # per-build temporary root in source, macro, and DWARF paths so the
        # installed binaries do not retain a random TemporaryDirectory name.
        canonical_root = "/vellum-sdk-artifact"
        configure = [
            "cmake", "-S", str(repo), "-B", str(build_dir),
            "-DCMAKE_BUILD_TYPE=Release",
            "-DVELLUM_BUILD_TESTS=OFF",
            "-DVELLUM_BUILD_SMOKE_NATIVE=OFF",
            f"-DVELLUM_ENABLE_GRAPHICS={'ON' if graphics else 'OFF'}",
        ]
        for name, value in deterministic_build_flags(target, temporary, canonical_root).items():
            configure.append(f"-D{name}={value}")
        if profile:
            configure.extend(profile.configure_options(skia_archive))
            mirror_deps = os.environ.get("VELLUM_MIRROR_DEPS_DIR")
            if mirror_deps:
                configure.append(f"-DVELLUM_MIRROR_DEPS_DIR={Path(mirror_deps).resolve()}")
        configure.extend(generator_options(target))
        run(configure)
        cache = (build_dir / "CMakeCache.txt").read_text(encoding="utf-8")
        if f"CMAKE_PROJECT_VERSION:STATIC={FRAMEWORK_VERSION}" not in cache:
            raise ArtifactError(
                "artifact framework version does not match the configured CMake project version"
            )
        # A bare --parallel is unbounded with the Makefiles generator; take the
        # caller's level, else three jobs (the hosted macOS runner's cores).
        jobs = os.environ.get("CMAKE_BUILD_PARALLEL_LEVEL", "").strip() or "3"
        run(["cmake", "--build", str(build_dir), "--config", "Release", "--parallel", jobs])
        run(["cmake", "--install", str(build_dir), "--config", "Release", "--prefix", str(install_tree)])
        if profile and profile.application:
            remove_install_component(
                build_dir, install_tree, RMLUI_UPSTREAM_COMPONENT, temporary / "upstream-install"
            )
        for archive in static_archives(install_tree, target):
            normalize_static_archive(archive)
        if target.startswith(("linux-", "windows-")):
            normalize_native_binaries(install_tree, commit, target, signed_vendor_binaries(target))
        if profile and target == "darwin-arm64":
            normalize_macho_dylibs(install_tree, commit, target)
            for path in executables_to_normalize(install_tree / "bin"):
                normalize_macho_executable(path, commit, target)
        if profile:
            check_profile_install(install_tree, profile, target)
        metadata = copy_payload(
            repo, install_tree, payload, commit, source_tree_clean, target,
            include_ui=bool((profile and profile.application) or web_payload),
            web_payload=web_payload,
            node_binary=node_binary,
            node_license=node_license,
            node_provenance=node_provenance,
        )
        if profile and not (
            metadata["capabilities"]["gpu_renderer"] and all(
                native == profile.application
                for native in metadata["capabilities"]["targets"]["macos"]["commands"].values()
            )
        ):
            raise ArtifactError(
                f"--skia-archive payload did not derive the {profile.name} capabilities"
            )
        if web_payload and not all(
            metadata["capabilities"]["targets"]["web"]["commands"][name]
            for name in WEB_COMMANDS
        ):
            raise ArtifactError("web payload did not derive every web consumer capability")

        asset_name = f"vellum-sdk-{FRAMEWORK_VERSION}-{target}.tar.gz"
        archive = output_dir / asset_name
        write_archive(payload, archive)

    digest = sha256(archive)
    checksums = output_dir / "SHA256SUMS"
    checksums.write_text(f"{digest}  {asset_name}\n", encoding="utf-8")
    evidence: dict[str, object] = {
        "schema": EVIDENCE_SCHEMA,
        "artifact": asset_name,
        "artifact_sha256": digest,
        "checksums": checksums.name,
        "framework_version": FRAMEWORK_VERSION,
        "source_commit": commit,
        "source_tree_clean": source_tree_clean,
        "target": target,
        "claims": metadata["capabilities"],
    }
    evidence_path = output_dir / f"{asset_name}.evidence.json"
    evidence_path.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {**evidence, "artifact_path": str(archive), "evidence_path": str(evidence_path)}


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument("--repo", type=Path, default=REPO)
    value.add_argument("--output-dir", type=Path, default=REPO / "dist")
    value.add_argument("--source-commit")
    value.add_argument(
        "--allow-dirty",
        action="store_true",
        help="development/test only: build while recording source_tree_clean=false",
    )
    value.add_argument("--target", help="override the detected artifact target (tests/release coordinator)")
    value.add_argument("--graphics", choices=("auto", "on", "off"), default="auto")
    value.add_argument(
        "--skia-archive",
        type=Path,
        help="compose the exact pinned native GPU host, Authoring, @vellum/ui, and CLI payload",
    )
    value.add_argument(
        "--web-payload", type=Path,
        help="compose a source-matched payload from scripts/build_web_payload.py",
    )
    value.add_argument(
        "--node-binary", type=Path,
        help="compose one exact executable Node runtime for installed authoring tools",
    )
    value.add_argument(
        "--node-license", type=Path,
        help="complete license file for the exact Node distribution",
    )
    value.add_argument(
        "--node-provenance", type=Path,
        help="vellum.node-runtime-provenance.v1 JSON for the exact Node distribution",
    )
    value.add_argument("--json", action="store_true")
    return value


def main(argv: Iterable[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        evidence = build(args)
    except (ArtifactError, OSError) as error:
        print(f"vellum-sdk-artifact: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(evidence, sort_keys=True, separators=(",", ":")))
    else:
        print(f"Built {evidence['artifact_path']}")
        print(f"SHA-256 {evidence['artifact_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
