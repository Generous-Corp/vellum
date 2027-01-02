#!/usr/bin/env python3
"""Build a deterministic, checksummed Vellum SDK archive.

The archive is the installation boundary: it contains the authoring CLI,
DesignIR import backend, SDK metadata, and a relocatable CMake install tree.
An explicit pinned-Skia mode additionally composes the target's profile: on
macOS the GPU/authoring runtime, the generic native application host, the
TypeScript UI package and the native CLI backend; on Linux and Windows the GPU
renderer and the mirror's units for CMake consumers.
"""

from __future__ import annotations

import argparse
import contextlib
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
import zipfile
from typing import Iterable, Iterator

if os.name == "nt":
    import msvcrt
else:
    import fcntl


SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import build_web_payload  # noqa: E402
import check_release_hooks  # noqa: E402
import ios_static_provider  # noqa: E402
import pinned_cmake  # noqa: E402
import provider_exports  # noqa: E402
from install_core import (  # noqa: E402
    InstallError, NATIVE_HOST_FILES, NATIVE_HOST_IMAGES, RUNTIME_IMAGES_MANIFEST, WEB_VIEW_INVENTORY,
    WEB_VIEW_REQUIRED, declared_runtime_images, runtime_images, web_view_problem,
)
from sdk_target_profile import (  # noqa: E402,F401  (re-exported for the tests)
    WEBASSEMBLY_RENDERERS, ArtifactError, SdkProfile, require_sdk_archive_target, sdk_profile, signed_vendor_binaries,
    universal_leg_profile,
)
from sdk_android_binaries import (  # noqa: E402
    check_android_libraries, check_no_builder_paths, split_debug_info, symbols_archive_name,
    write_symbols_archive,
)
from sdk_native_binaries import (  # noqa: E402,F401  (re-exported for the tests)
    MACHO_TEMP_ROOT, canonicalize_macho_temp_root, clear_macho_signature_padding, native_identity, normalize_elf_binary,
    normalize_native_binaries, normalize_pe_binary, pe_checksum, target_architecture,
    check_builder_roots, check_web_payload_file, rewrite_builder_roots,
)


REPO = SCRIPT_DIR.parent
FRAMEWORK_VERSION = "0.2.17"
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
# Draco 1.5.9's Apache-2.0 license is part of every Draco-enabled SDK. Keep
# the digest pinned so a placeholder or substituted notice cannot enter a
# release artifact while avoiding a second copy of the third-party text here.
DRACO_LICENSE_SHA256 = "d3709b0fb4b8a94bbb1d02b8a2e484f258b0d9c5c5a01f940391f3fe662cd1a4"
DRACO_LICENSE_PATH = "mirror/share/licenses/draco/LICENSE"
# The mirror's CMake package, and the targets in it that SDK consumers link:
# an editor built on the mirror links MirrorView_core.
MIRROR_CMAKE_PACKAGE = "mirror/lib/cmake/VellumMirror"
MIRROR_PACKAGE_FILES = (f"{MIRROR_CMAKE_PACKAGE}/VellumMirrorTargets.cmake",)
MIRROR_REQUIRED_TARGETS = ("MirrorView_core",)
# Test settings an SDK may name: they only keep windows off the screen during tests.
SHIPPED_TEST_SETTINGS = {"VELLUM_TEST_OFFSCREEN", "VELLUM_TEST_SHOW_WINDOWS"}
UI_PAYLOAD_ENTRIES = (
    "LICENSE.md", "README.md", "package.json", "package-lock.json", "scripts", "src", "test",
)
def run(arguments: list[str], *, cwd: Path | None = None) -> str:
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
    return completed.stdout


def run_output(arguments: list[str], *, cwd: Path | None = None) -> str:
    """Run a tool whose output is part of artifact validation."""

    completed = subprocess.run(
        arguments,
        cwd=cwd,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode:
        raise ArtifactError(
            f"command failed ({completed.returncode}): {' '.join(arguments)}\n"
            f"{completed.stdout}{completed.stderr}"
        )
    return completed.stdout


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
    expected = f"Vellum::{target}"
    declarations = re.compile(
        r"^\s*add_library\s*\(\s*(Vellum::[^\s\)]+)(.*?)\)",
        re.MULTILINE | re.DOTALL,
    )
    for path in package.glob("*.cmake"):
        text = path.read_text(encoding="utf-8")
        for match in declarations.finditer(text):
            if match.group(1) == expected and re.search(r"\bIMPORTED\b", match.group(2)):
                return True
    return False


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


def package_cmake(repo: Path, target: str, profile: SdkProfile | None, directory: Path) -> str:
    """The CMake that configures, builds and installs this SDK.

    CMake writes the exported targets files, and their text follows its
    release. The two published macOS SDKs come from different hosts and are
    joined into the universal one, so both use the CMake
    gpu-runtime/cmake-lock.json pins. Every other build uses the one on PATH.
    """

    if profile is None or not target.startswith("darwin-"):
        return "cmake"
    try:
        return str(pinned_cmake.provide(repo, directory)[0])
    except (pinned_cmake.PinnedCMakeError, ValueError, EOFError, tarfile.TarError) as error:
        raise ArtifactError(f"the pinned CMake is unavailable: {error}") from error


def remove_install_component(build_dir: Path, install_tree: Path, component: str,
                             scratch: Path, cmake: str = "cmake") -> list[str]:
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
    run([cmake, "--install", str(build_dir), "--config", "Release",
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
        images = declared_runtime_images(
            manifest.read_bytes() if manifest.exists() else None, target, gpu_renderer=gpu_renderer,
            present=lambda path: (install_tree / path).is_file())
    except (OSError, InstallError) as error:
        raise ArtifactError(f"cannot read SDK runtime images: {error}") from error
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
    No native file may carry a development hook.
    """

    images = installed_runtime_images(install_tree, target)
    if not installed_cmake_target(install_tree, "Gpu") or missing_package_files(
        install_tree, (images["provider"],)
    ):
        raise ArtifactError("--skia-archive build did not install the GPU renderer")
    if target.startswith(("linux-", "windows-")):
        probe = "bin/vellum-gpu-adapter-probe" + (".exe" if target.startswith("windows-") else "")
        if missing_package_files(install_tree, (probe,)):
            raise ArtifactError(f"--skia-archive build did not install {probe}")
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
    if profile.draco:
        if missing_package_files(install_tree, (DRACO_LICENSE_PATH,)):
            raise ArtifactError(f"--skia-archive build did not install {DRACO_LICENSE_PATH}")
        license_path = install_tree / DRACO_LICENSE_PATH
        if hashlib.sha256(license_path.read_bytes()).hexdigest() != DRACO_LICENSE_SHA256:
            raise ArtifactError(
                f"--skia-archive build installed a Draco license that does not match "
                f"the pinned {DRACO_LICENSE_PATH}"
            )
    if leaks := upstream_rmlui_leaks(install_tree):
        raise ArtifactError("SDK install tree carries RmlUi's own files: " + ", ".join(leaks))
    if profile.application and (missing := missing_package_files(install_tree, RMLUI_PACKAGE_FILES)):
        raise ArtifactError(
            "--skia-archive build did not install the VellumRmlUi package: " + ", ".join(missing)
        )
    if problems := check_release_hooks.problems([install_tree]):
        raise ArtifactError("SDK is not fit for release: " + "; ".join(problems))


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
    view = manifest.get("view", {})
    if not isinstance(view, dict) or any(not name.startswith("view/") for name in view):
        raise ArtifactError("invalid web payload manifest: view must list files under view/")
    if nested := sorted(path.name for path in source.iterdir() if path.is_symlink() or not (
            path.is_file() or (path.name == "view" and path.is_dir()))):
        raise ArtifactError("web payload carries more than regular files: " + ", ".join(nested))
    view_paths = list((source / "view").rglob("*"))
    if irregular := sorted(path.relative_to(source).as_posix() for path in view_paths
                           if path.is_symlink() or not (path.is_file() or path.is_dir())):
        raise ArtifactError("web payload carries more than regular files: " + ", ".join(irregular))
    actual_names = {path.name for path in source.iterdir() if path.is_file() and path.name != "manifest.json"}
    view_names = {path.relative_to(source).as_posix() for path in view_paths if path.is_file()}
    if actual_names != set(manifest["files"]) or view_names != set(view) or (
            (source / "view").exists() and not view_names):
        raise ArtifactError("web payload files do not match its manifest")
    inventory = source / WEB_VIEW_INVENTORY
    if problem := web_view_problem(view_names, inventory.read_bytes() if inventory.is_file() else b""):
        raise ArtifactError(f"web payload View library: {problem}")
    if view and (problem := build_web_payload.header_problem(REPO, source / "view/include")):
        raise ArtifactError(f"web payload View library: {problem}")
    lock = json.loads((REPO / "gpu-runtime/renderer-lock.json").read_text(encoding="utf-8"))
    skia = lock["platforms"]["wasm32"]["archives"] if view else {}
    for name, digest in skia.items():
        if sha256(source / "view/lib" / name) != digest:
            raise ArtifactError(f"web payload Skia archive differs from the renderer lock: {name}")
    for name, record in {**manifest["files"], **view}.items():
        path = source / name
        if (
            not isinstance(record, dict) or record.get("sha256") != sha256(path) or
            record.get("size") != path.stat().st_size
        ):
            raise ArtifactError(f"web payload hash or size mismatch: {name}")
        check_web_payload_file(path, archive=name in WEB_VIEW_REQUIRED and path.suffix == ".a")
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
    clear_macho_signature_padding(path)
    run([codesign, "--verify", "--strict", str(path)])


def normalize_macho_dylibs(
    install_tree: Path, commit: str, target: str, *, canonicalize_paths: bool = True
) -> None:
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
        if canonicalize_paths:
            canonicalize_macho_temp_root(path)
        rewrite_macho_uuid(path, bytes(identity))
        identifier = "org.generous.vellum.dylib." + hashlib.sha256(
            relative.encode("utf-8")
        ).hexdigest()[:16]
        run([codesign, "--force", "--sign", "-", "--identifier", identifier, str(path)])
        clear_macho_signature_padding(path)
        run([codesign, "--verify", "--strict", str(path)])


def provider_dsym_members(bundle: Path) -> dict[str, tuple[Path, bool]]:
    """Validate the whole tree without following links, including empty directories."""
    members = {}

    def visit(path: Path) -> None:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            raise ArtifactError(f"provider dSYM contains a symlink: {path}")
        directory = stat.S_ISDIR(mode)
        if not directory and not stat.S_ISREG(mode):
            raise ArtifactError(f"provider dSYM contains unsupported entry: {path}")
        if path == bundle and not directory:
            raise ArtifactError("provider dSYM root must be a directory")
        members[path.relative_to(bundle).as_posix()] = (path, directory)
        if directory:
            for child in sorted(path.iterdir()):
                visit(child)

    visit(bundle)
    return members


def check_linux_cxx_floor(payload: Path, target: str) -> None:
    """Refuse a linux-x64 SDK that Ubuntu 22.04's C++ library cannot load."""

    if target != "linux-x64":
        return
    if not any(payload.rglob("libvellum-linux-cxx-runtime.a")):
        raise ArtifactError("the SDK lacks its C++ runtime archive, libvellum-linux-cxx-runtime.a")
    # Shared libraries and programs: ELF files of type EXEC (2) or DYN (3).
    images = []
    for path in sorted(payload.rglob("*")):
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                header = stream.read(18)
            if header[:4] == b"\x7fELF" and header[16:18] in (b"\x02\0", b"\x03\0"):
                images.append(str(path))
    if not images:
        raise ArtifactError("the SDK has no ELF image to check")
    run([sys.executable, "-I", str(REPO / "tools" / "mirror" / "check_elf_cxx_floor.py"), *images])


def installed_provider(install_tree: Path) -> Path:
    providers = sorted(
        path for path in install_tree.rglob("libvellum-skia-dawn-provider*.dylib")
        if path.is_file() and not path.is_symlink()
    )
    if len(providers) != 1:
        raise ArtifactError(f"expected one installed provider for dSYM, found {len(providers)}")
    return providers[0]


def missing_provider_functions(build_dir: Path, provider: Path, target: str) -> list[str]:
    """Check the debug map against the functions that survived dead stripping."""
    # Release uses -x, so the dylib's ordinary symbol table omits local names.
    # The link map identifies which object supplied each coalesced definition.
    link_map = build_dir / "vellum-skia-dawn-provider-Release.map"
    arch = {"darwin-x64": "x86_64", "darwin-arm64": "arm64"}.get(target)
    if not arch:
        raise ArtifactError(f"expected a single macOS provider architecture, got {target}")
    direct: dict[str, set[tuple[int, str]]] = {}
    try:
        image = provider_exports.read_link_map(link_map, arch, direct_symbols=direct)
    except (provider_exports.InspectionError, provider_exports.UsageError) as error:
        raise ArtifactError(str(error)) from error
    if (build_dir / image.output).resolve() != provider.resolve():
        raise ArtifactError(f"{link_map} names a different provider: {image.output}")

    expected = set()
    for source, kept in direct.items():
        obj = (build_dir / source).resolve()
        if "vellum-skia-dawn-provider.dir" not in obj.parts:
            continue
        # Clang puts static initializers in a separate code section on Intel.
        symbols = run_output(["nm", "-m", str(obj)])
        definitions = re.findall(
            r"^[0-9a-fA-F]+ (\([^)]+\)) .+ (\S+)$", symbols, re.MULTILINE
        )
        if not definitions:
            raise ArtifactError(f"nm found no definitions in {obj}")
        functions = {name for section, name in definitions
                     if section in ("(__TEXT,__text)", "(__TEXT,__StaticInit)")}
        expected.update((obj, address, name) for address, name in kept if name in functions)
    if not expected:
        raise ArtifactError(f"{link_map} identifies no live provider functions")

    # Each function has a start, a named FUN, an unnamed FUN for its size and an end.
    # Two objects can define local functions with the same name.
    records = run_output(["nm", "-ap", str(provider)]).splitlines()
    obj = None
    for index, line in enumerate(records):
        fields = line.split(maxsplit=5)
        if len(fields) < 5 or fields[1] != "-":
            continue
        if fields[4] == "OSO" and len(fields) == 6:
            obj = (build_dir / fields[5]).resolve()
        elif fields[4] == "SO":
            obj = None
        elif fields[4] == "BNSYM" and obj and index + 3 < len(records):
            fun, size, end = (row.split() for row in records[index + 1:index + 4])
            if (len(fun) == 6 and fun[4] == "FUN" and size[4:] == ["FUN"]
                    and end[4:] == ["ENSYM"] and fields[0] == fun[0] == end[0]
                    and all(row[1] == "-" and re.fullmatch("[0-9a-fA-F]+", row[0])
                            for row in (fun, size, end))):
                expected.discard((obj, int(fun[0], 16), fun[5]))
    return [f"{obj.name} {name} at {address:#x}" for obj, address, name in sorted(expected)]


def check_provider_link(build_dir: Path, target: str, build_command: list[str]) -> None:
    provider = installed_provider(build_dir)
    for attempt in range(1, 4):
        missing = missing_provider_functions(build_dir, provider, target)
        if not missing:
            return
        message = (f"provider debug map is incomplete ({len(missing)} missing) after link {attempt} "
                   f"of 3: {', '.join(missing[:5])}")
        if attempt == 3:
            raise ArtifactError(message)
        print(f"{message}. Relinking.", file=sys.stderr)
        # Removing only the build output forces CMake to link the same objects again.
        provider.unlink()
        run([*build_command, "--target", "vellum-skia-dawn-provider"])


def keep_provider_debug_inputs(provider: Path, directory: Path) -> None:
    """Keep what dsymutil reads for the provider, to explain two builds whose dSYMs differ.

    The objects vanish with the build directory and `strip -S` removes the
    debug map, so neither can be looked at afterwards. The build directory's
    random name is replaced, so `diff -r` of two builds' directories shows
    whether the compiler (objects) or the linker (debug-map.txt) made the
    difference. When both agree, it was dsymutil or a path it was given:
    paths.txt keeps the real paths and object times, which always differ.
    """

    copies = directory / "objects"
    copies.mkdir(parents=True)
    debug_map, objects, paths = [], [], []
    for line in run_output(["nm", "-ap", str(provider)]).splitlines():
        entry = re.match(r"([0-9a-f]+) - \S+ \S+ +(\S+) ?(.*)$", line)
        if not entry:
            continue
        if entry[2] != "OSO":
            debug_map.append(line)
            continue
        debug_map.append(f"OSO {entry[3]}")
        paths.append(f"{int(entry[1], 16)} {entry[3]}")
        # A member of a static library, `lib.a(member.o)`, is hashed with its
        # library and not copied: the renderer's libraries are very large.
        library = re.fullmatch(r"(.+\.a)\([^()]*\)", entry[3])
        if library:
            digest = sha256(Path(library[1]))
        else:
            copy = copies / f"{len(objects):02}-{Path(entry[3]).name}"
            shutil.copyfile(entry[3], copy)
            canonicalize_macho_temp_root(copy)
            digest = sha256(copy)
        objects.append(f"{digest} {entry[3]}")
    if not objects:
        raise ArtifactError("the provider names no object file in its debug map")
    for name, lines in (("debug-map.txt", debug_map), ("objects.txt", objects), ("paths.txt", paths)):
        (directory / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
        if name != "paths.txt":
            canonicalize_macho_temp_root(directory / name)


def emit_provider_dsym(install_tree: Path, output_dir: Path, version: str, target: str) -> Path:
    """Emit the provider's debug symbols as a release asset outside the SDK payload."""

    if not target.startswith("darwin-"):
        raise ArtifactError("provider dSYM assets are supported only for Darwin SDKs")
    dsymutil = shutil.which("dsymutil")
    if dsymutil is None:
        raise ArtifactError("Darwin SDK artifacts require dsymutil for provider debug symbols")
    dwarfdump = shutil.which("dwarfdump") or shutil.which("llvm-dwarfdump")
    if dwarfdump is None:
        raise ArtifactError("Darwin SDK artifacts require dwarfdump for provider debug symbols")
    provider = installed_provider(install_tree)
    archive_name = f"vellum-sdk-{version}-{target}-provider.dSYM.zip"
    staging = Path(tempfile.mkdtemp(prefix=f".{archive_name}.", dir=output_dir))
    first_bundle = staging / "first" / archive_name.removesuffix(".zip")
    second_bundle = staging / "second" / archive_name.removesuffix(".zip")
    archive = staging / archive_name
    partial = staging / f"{archive_name}.tmp"
    try:
        def generate(bundle: Path) -> None:
            # dsymutil can emit debug sections in worker-completion order, so
            # keep it single-threaded. The count must be its own argument:
            # Apple's dsymutil ignores "--num-threads=1" with only a warning.
            output = run([dsymutil, "--num-threads", "1", str(provider), "-o", str(bundle)])
            if output and re.search(r"\bwarning\b", output, re.IGNORECASE):
                raise ArtifactError(f"dsymutil emitted a warning; refusing provider dSYM:\n{output}")
            provider_dsym_members(bundle)
            dwarf = bundle / "Contents" / "Resources" / "DWARF" / provider.name
            if not dwarf.is_file() or dwarf.stat().st_size == 0:
                raise ArtifactError("dsymutil produced no usable DWARF for the provider")
            # dsymutil also leaves its relocation map, which only dsymutil reads
            # back. The release checks admit the DWARF and Info.plist alone.
            relocations = bundle / "Contents" / "Resources" / "Relocations"
            if relocations.is_dir():
                shutil.rmtree(relocations)
            # dsymutil needs the original debug-map paths while it resolves object
            # files, but the resulting DWARF is part of the reproducible sidecar.
            # Normalize them in every file before validation and archiving.
            for path in sorted(bundle.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    canonicalize_macho_temp_root(path)
            from sdk_release_matrix import validate_provider_dwarf
            try:
                validate_provider_dwarf(provider, dwarf, output=run_output)
            except ValueError as error:
                raise ArtifactError(str(error)) from error

        # Run twice from the same installed provider. This catches an
        # unrepeatable dsymutil before the SDK's second full build starts.
        generate(first_bundle)
        generate(second_bundle)
        first_members = provider_dsym_members(first_bundle)
        second_members = provider_dsym_members(second_bundle)
        first_types = {name: directory for name, (_, directory) in first_members.items()}
        second_types = {name: directory for name, (_, directory) in second_members.items()}
        if first_types != second_types:
            changed = sorted(name for name in first_types.keys() | second_types.keys()
                             if first_types.get(name) != second_types.get(name))
            raise ArtifactError(
                f"dsymutil produced non-repeatable provider dSYM: member sets or types differ ({changed})"
            )
        for name, (path, directory) in sorted(first_members.items()):
            if not directory and path.read_bytes() != second_members[name][0].read_bytes():
                raise ArtifactError(
                    "dsymutil produced non-repeatable provider dSYM: "
                    f"canonical member differs: {name}"
                )
        temporary = staging / archive_name.removesuffix(".zip")
        first_bundle.rename(temporary)

        with zipfile.ZipFile(partial, "w") as bundle:
            for path in sorted((temporary, *temporary.rglob("*")), key=lambda item: item.as_posix()):
                name = path.relative_to(staging).as_posix()
                if path.is_symlink():
                    raise ArtifactError(f"provider dSYM contains a symlink: {path}")
                is_directory = path.is_dir()
                info = zipfile.ZipInfo(
                    name + "/" if is_directory else name, date_time=(1980, 1, 1, 0, 0, 0)
                )
                info.create_system = 3
                if is_directory:
                    info.external_attr = ((stat.S_IFDIR | 0o755) << 16) | 0x10
                    contents = b""
                elif path.is_file():
                    info.external_attr = (stat.S_IFREG | 0o644) << 16
                    contents = path.read_bytes()
                else:
                    raise ArtifactError(f"provider dSYM contains unsupported entry: {path}")
                bundle.writestr(info, contents, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        os.replace(partial, archive)
        return archive
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


@contextlib.contextmanager
def publication_lock(output_dir: Path):
    lock_path = output_dir / ".vellum-sdk-publish.lock"
    with lock_path.open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


def sync_directory(path: Path) -> None:
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def recover_publication(output_dir: Path, expected_names: set[str]) -> None:
    journal = output_dir / ".vellum-sdk-transaction.json"
    if not journal.exists():
        return
    if journal.is_symlink() or not journal.is_file():
        raise ArtifactError("artifact publication journal is not a regular file")
    try:
        record = json.loads(journal.read_text(encoding="utf-8"))
        rollback_name = record["rollback"]
        destinations = record["destinations"]
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise ArtifactError("artifact publication journal is invalid") from error
    if (not isinstance(rollback_name, str)
            or rollback_name != Path(rollback_name).name
            or not rollback_name.startswith(".vellum-sdk-rollback-")):
        raise ArtifactError("artifact publication journal has an unsafe rollback path")
    rollback = output_dir / rollback_name
    if rollback.parent != output_dir or rollback.is_symlink() or not rollback.is_dir():
        raise ArtifactError("artifact publication rollback is not a private directory")
    if not isinstance(destinations, list) or not destinations:
        raise ArtifactError("artifact publication journal has no destinations")
    names: list[str] = []
    for entry in destinations:
        if (not isinstance(entry, (list, tuple)) or len(entry) != 2
                or not isinstance(entry[0], str) or not isinstance(entry[1], bool)):
            raise ArtifactError("artifact publication journal has invalid destinations")
        name = entry[0]
        if (not name or name != Path(name).name or name in {".", ".."}
                or name not in expected_names or name in names):
            raise ArtifactError("artifact publication journal has an unsafe destination")
        names.append(name)
    if set(names) != expected_names:
        raise ArtifactError("artifact publication journal does not match the expected artifacts")
    try:
        for name, existed in destinations:
            destination = output_dir / name
            if existed:
                backup = rollback / name
                if backup.is_symlink() or not backup.is_file():
                    raise ArtifactError(f"artifact publication backup is invalid: {name}")
                restore_fd, restore_name = tempfile.mkstemp(
                    prefix=f".{name}.restore-", dir=rollback
                )
                restore = Path(restore_name)
                try:
                    with os.fdopen(restore_fd, "wb") as stream, backup.open("rb") as source:
                        shutil.copyfileobj(source, stream)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.chmod(restore, stat.S_IMODE(backup.stat().st_mode))
                    os.replace(restore, destination)
                finally:
                    restore.unlink(missing_ok=True)
            elif destination.exists():
                destination.unlink()
        sync_directory(output_dir)
        journal.unlink()
        sync_directory(output_dir)
    except BaseException as error:
        if isinstance(error, ArtifactError):
            raise
        raise ArtifactError(f"artifact publication rollback failed; recovery files retained at {rollback}") from error
    shutil.rmtree(rollback)


def publish_artifacts(artifacts: list[tuple[Path | None, Path]], output_dir: Path) -> None:
    """Journal the previous set before replacement; recover it after interruption."""
    expected_names = {destination.name for _, destination in artifacts}
    with publication_lock(output_dir):
        recover_publication(output_dir, expected_names)
        rollback = Path(tempfile.mkdtemp(prefix=".vellum-sdk-rollback-", dir=output_dir))
        journal = output_dir / ".vellum-sdk-transaction.json"
        prepared: Path | None = None
        destinations = []
        try:
            for source, destination in artifacts:
                if destination.parent != output_dir or destination.name in [n for n, _ in destinations]:
                    raise ArtifactError("artifact destinations must be distinct files in the output directory")
                if source is not None and (not source.is_file() or source.is_symlink()):
                    raise ArtifactError(f"staged artifact is missing: {source.name}")
                existed = destination.exists()
                if destination.is_symlink() or (existed and not destination.is_file()):
                    raise ArtifactError(f"artifact destination is not a regular file: {destination.name}")
                if existed:
                    backup = rollback / destination.name
                    shutil.copy2(destination, backup)
                    with backup.open("r+b") as stream:
                        os.fsync(stream.fileno())
                destinations.append((destination.name, existed))
            sync_directory(rollback)
            prepared_fd, prepared_name = tempfile.mkstemp(
                prefix=".vellum-sdk-transaction-", suffix=".tmp", dir=output_dir
            )
            prepared = Path(prepared_name)
            with os.fdopen(prepared_fd, "w", encoding="utf-8") as stream:
                json.dump({"rollback": rollback.name, "destinations": destinations}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(prepared, journal)
            sync_directory(output_dir)
            for source, destination in artifacts:
                if source is None:
                    if destination.exists():
                        destination.unlink()
                else:
                    with source.open("r+b") as stream:
                        os.fsync(stream.fileno())
                    os.replace(source, destination)
            sync_directory(output_dir)
            journal.unlink()
            sync_directory(output_dir)
        except BaseException:
            recover_publication(output_dir, expected_names)
            raise
        finally:
            if not journal.exists():
                shutil.rmtree(rollback, ignore_errors=True)
                if prepared is not None:
                    prepared.unlink(missing_ok=True)


def normalize_darwin_binaries(install_tree: Path, commit: str, target: str, profile: SdkProfile) -> None:
    """Normalize every installed dylib and native executable.

    The application SDK must install each required executable. A smaller SDK
    (the Intel one installs only the adapter probe) normalizes those present.
    """

    normalize_macho_dylibs(install_tree, commit, target)
    bin_dir = install_tree / "bin"
    paths = executables_to_normalize(bin_dir) if profile.application else [
        bin_dir / name for name in (*REQUIRED_NATIVE_EXECUTABLES, *OPTIONAL_NATIVE_EXECUTABLES)
        if (bin_dir / name).is_file()
    ]
    for path in paths:
        normalize_macho_executable(path, commit, target)


def static_archives(install_tree: Path, target: str) -> list[Path]:
    """The installed static and import libraries, which are ar archives on every target."""

    patterns = ("*.a", "*.lib") if target.startswith("windows-") else ("*.a",)
    return sorted({path for pattern in patterns for path in install_tree.rglob(pattern)
                   if not path.is_symlink()})


# MSVC records full object and source paths, and /Brepro hashes them into the
# object stamps, so a Windows build needs the same directory every time.
# No longer than the random name it replaces, so no build path grows.
WINDOWS_BUILD_ROOT = "vellum-sdk-artifact-winbuild"


@contextlib.contextmanager
def build_root(target: str) -> Iterator[Path]:
    """The scratch directory a target builds in, removed afterwards."""

    if not target.startswith("windows-"):
        with tempfile.TemporaryDirectory(prefix="vellum-sdk-artifact-") as name:
            yield Path(name)
        return
    root = Path(tempfile.gettempdir()) / WINDOWS_BUILD_ROOT
    try:
        root.mkdir()
    except FileExistsError:
        raise ArtifactError(f"the Windows build directory already exists (another build, or a "
                            f"killed one to remove): {root}") from None
    try:
        yield root
    finally:
        remove_tree(root)


def remove_tree(root: Path) -> None:
    """Delete a build tree, including the read-only files Git writes on Windows."""

    def writable_then_retry(function, path, _info):
        os.chmod(path, stat.S_IWRITE)
        function(path)

    shutil.rmtree(root, onerror=writable_then_retry)


def windows_builder_roots(temporary: Path, repo: Path) -> list[str]:
    """The directories a Windows build may write into what it compiles."""
    roots = [temporary, temporary.resolve(), repo]
    if os.environ.get("VELLUM_MIRROR_DEPS_DIR"):
        roots.append(Path(os.environ["VELLUM_MIRROR_DEPS_DIR"]).resolve())
    return [str(root) for root in roots]


def deterministic_build_flags(target: str, temporary: Path, canonical_root: str,
                              ndk: Path | None = None) -> dict[str, str]:
    """Compiler and linker flags that keep a target's build reproducible.

    GCC and Clang remap the per-build temporary root in source, macro and
    debug paths, and an Android build its NDK, whose headers debug
    information names. On Linux the linker always writes a GNU build-id, which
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
    # macOS temporary directories sit under /var, a link to /private/var. CMake
    # gives fetched sources the resolved spelling, and the compiler records its
    # working directory by it. Map both.
    prefixes = [(root, canonical_root) for root in dict.fromkeys((temporary, temporary.resolve()))]
    if ndk is not None:
        prefixes.append((ndk.resolve(), "/android-ndk"))
    path_map_flags = " ".join(
        f"-f{kind}-prefix-map={source}={mapped}"
        for source, mapped in prefixes for kind in ("file", "macro", "debug"))
    flags = {f"CMAKE_{language}_FLAGS": path_map_flags
             for language in ("C", "CXX", "OBJC", "OBJCXX")}
    if target.startswith("linux-"):
        flags["CMAKE_EXE_LINKER_FLAGS"] = "-Wl,--build-id=sha1"
        flags["CMAKE_SHARED_LINKER_FLAGS"] = "-Wl,--build-id=sha1"
    return flags


def android_toolchain_options(target: str, ndk: Path | None) -> list[str]:
    if not target.startswith("android-"):
        if ndk is not None:
            raise ArtifactError("--android-ndk requires an Android target")
        return []
    if target not in ("android-arm64-v8a", "android-x86_64"):
        raise ArtifactError(f"unsupported Android target: {target}")
    if ndk is None:
        raise ArtifactError("Android SDK builds require --android-ndk")
    toolchain = ndk.resolve() / "build/cmake/android.toolchain.cmake"
    if not toolchain.is_file():
        raise ArtifactError(f"Android NDK toolchain is missing: {toolchain}")
    return [f"-DCMAKE_TOOLCHAIN_FILE={toolchain}",
            f"-DANDROID_ABI={target.removeprefix('android-')}",
            "-DANDROID_PLATFORM=android-26"]


def check_ios_archives(install_tree: Path) -> None:
    """Refuse an iOS install tree whose archives an app could not link together."""
    if errors := ios_static_provider.check(install_tree):
        raise ArtifactError("the iOS SDK's archives do not form one SDK:\n  " + "\n  ".join(errors))


def check_test_settings(payload: Path) -> None:
    """Refuse a payload that names a test setting other than the two that ship on purpose.

    A setting that makes the SDK fail or skip work belongs to test builds alone: anyone who
    can set the environment of a process that uses the SDK could turn it on.
    """
    found: dict[str, str] = {}
    for path in sorted(item for item in payload.rglob("*") if item.is_file()):
        for name in set(re.findall(rb"VELLUM_TEST_[A-Z0-9_]*", path.read_bytes())):
            found.setdefault(name.decode(), path.relative_to(payload).as_posix())
    if extra := sorted((n, p) for n, p in found.items() if n not in SHIPPED_TEST_SETTINGS):
        raise ArtifactError("the SDK names test settings that must not ship: " +
                            ", ".join(f"{name} in {path}" for name, path in extra))


def generator_options(target: str) -> list[str]:
    """Ninja where it is on PATH, except on Windows, which uses the Visual Studio generator."""

    if target.startswith("windows-"):
        return ["-A", {"x64": "x64", "arm64": "ARM64"}[target_architecture(target)]]
    if target.startswith("ios-"):
        # The SDK ships unsigned (the consumer signs its app), and a build host has no development team.
        return ["-G", "Xcode", "-DCMAKE_XCODE_ATTRIBUTE_CODE_SIGNING_ALLOWED=NO"]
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


def verify_staged_node(binary: Path, expected_version: str) -> None:
    """Probe the same Node executable layout a relocated SDK consumer gets."""
    environment = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("DYLD_", "LD_")) and key not in {"NODE_OPTIONS", "NODE_PATH"}
    }
    try:
        probe = subprocess.run(
            [str(binary), "--version"], cwd=binary.parent, env=environment,
            text=True, capture_output=True, check=False, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ArtifactError(f"staged Node runtime could not run: {error}") from error
    if probe.returncode or probe.stdout.strip().removeprefix("v") != expected_version:
        detail = probe.stderr.strip() or probe.stdout.strip() or f"exit status {probe.returncode}"
        raise ArtifactError(f"staged Node runtime could not run as {expected_version}: {detail}")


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
    bin_dir = payload / "sdk/bin"
    bin_dir.mkdir(exist_ok=True)
    launcher = "vellum.cmd" if target.startswith("windows-") else "vellum"
    shutil.copy2(repo / "cli" / launcher, bin_dir / launcher)
    if launcher == "vellum":
        (bin_dir / launcher).chmod(0o755)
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
        # Native authoring imports HTML through Chromium even without a WASM target.
        shutil.copy2(repo / "cli/vellum_web_backend.py", payload / "vellum_web_backend.py")
        shutil.copy2(repo / "cli/vellum_html_source.py", payload / "vellum_html_source.py")
    if web_payload is not None:
        copy_web_payload(web_payload, payload / "web", commit)
    if node_binary is not None:
        if node_license is None or node_provenance is None:
            raise ArtifactError("Node payload is missing validated license or provenance")
        node_destination = payload / "node/bin" / (
            "node.exe" if node_binary.suffix.lower() == ".exe" else "node"
        )
        node_destination.parent.mkdir(parents=True)
        shutil.copy2(node_binary, node_destination)
        node_destination.chmod(0o755)
        verify_staged_node(node_destination, node_provenance["version"])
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
    require_sdk_archive_target(target)
    android_options = android_toolchain_options(target, getattr(args, "android_ndk", None))
    skia_archive = args.skia_archive.resolve() if args.skia_archive else None
    profile = sdk_profile(target) if skia_archive else None
    if getattr(args, "universal_application_leg", False):
        if not skia_archive:
            raise ArtifactError("universal application legs require pinned Skia")
        profile = universal_leg_profile(target)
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
    publication_dir = Path(tempfile.mkdtemp(prefix=".vellum-sdk-publish-", dir=output_dir))
    sidecar_archive: Path | None = None

    try:
        with build_root(target) as temporary:
            build_dir = temporary / "build"
            install_tree = temporary / "install"
            payload = temporary / "payload"
            payload.mkdir()
            builder_roots = windows_builder_roots(temporary, repo) if target.startswith("windows-") else []
            check_builder_roots(builder_roots)
            # The artifact is built twice in the reproducibility gate. Remap the
            # per-build temporary root in source, macro, and DWARF paths so the
            # installed binaries do not retain a random TemporaryDirectory name.
            canonical_root = "/vellum-sdk-artifact"
            cmake = package_cmake(repo, target, profile, temporary / "cmake")
            configure = [
                cmake, "-S", str(repo), "-B", str(build_dir),
                "-DCMAKE_BUILD_TYPE=Release",
                "-DVELLUM_BUILD_TESTS=OFF",
                "-DVELLUM_BUILD_SMOKE_NATIVE=OFF",
                f"-DVELLUM_ENABLE_GRAPHICS={'ON' if graphics else 'OFF'}",
            ]
            if target.startswith("ios-"):
                configure.extend([
                    "-DCMAKE_SYSTEM_NAME=iOS",
                    "-DCMAKE_OSX_SYSROOT=" + ("iphoneos" if target == "ios-device-arm64" else "iphonesimulator"),
                    "-DCMAKE_OSX_ARCHITECTURES=arm64",
                ])
            for name, value in deterministic_build_flags(
                target, temporary, canonical_root, args.android_ndk if android_options else None,
            ).items():
                configure.append(f"-D{name}={value}")
            if profile:
                configure.extend(profile.configure_options(skia_archive))
                mirror_deps = os.environ.get("VELLUM_MIRROR_DEPS_DIR")
                if mirror_deps:
                    configure.append(f"-DVELLUM_MIRROR_DEPS_DIR={Path(mirror_deps).resolve()}")
            configure.extend(android_options)
            configure.extend(generator_options(target))
            run(configure)
            cache = (build_dir / "CMakeCache.txt").read_text(encoding="utf-8")
            versions = re.findall(
                r"^CMAKE_PROJECT_VERSION(?::([^=\n]*))?=(.*)$", cache, re.MULTILINE
            )
            if versions != [("STATIC", FRAMEWORK_VERSION)]:
                raise ArtifactError(
                    "artifact framework version does not match the configured CMake project version"
                )
            # A bare --parallel is unbounded with the Makefiles generator; take the
            # caller's level, else three jobs (the hosted macOS runner's cores).
            jobs = os.environ.get("CMAKE_BUILD_PARALLEL_LEVEL", "").strip() or "3"
            build_command = [cmake, "--build", str(build_dir), "--config", "Release", "--parallel", jobs]
            run(build_command)
            if profile and target.startswith("darwin-"):
                check_provider_link(build_dir, target, build_command)
            run([cmake, "--install", str(build_dir), "--config", "Release", "--prefix", str(install_tree)])
            if profile and profile.application:
                remove_install_component(
                    build_dir, install_tree, RMLUI_UPSTREAM_COMPONENT, temporary / "upstream-install", cmake
                )
            if target.startswith("windows-"):
                # Before normalization, which stamps identities over the bytes.
                rewrite_builder_roots(install_tree, builder_roots, signed_vendor_binaries(target))
            symbols_tree = temporary / "symbols"
            if android_options:
                split_debug_info(install_tree, symbols_tree, static_archives(install_tree, target),
                                 args.android_ndk, run)
            for archive in (*static_archives(install_tree, target), *static_archives(symbols_tree, target)):
                normalize_static_archive(archive)
            if target.startswith(("linux-", "windows-", "android-")):
                normalize_native_binaries(install_tree, commit, target, signed_vendor_binaries(target))
            if android_options:
                # The same install path, commit and target give each debug
                # file the build-id its library just received.
                normalize_native_binaries(symbols_tree, commit, target, {})
                check_android_libraries(install_tree, target)
                check_no_builder_paths(install_tree, (args.android_ndk, temporary, repo))
                sidecar_archive = write_symbols_archive(
                    install_tree, symbols_tree, publication_dir / symbols_archive_name(
                        f"vellum-sdk-{FRAMEWORK_VERSION}-{target}.tar.gz"), target)
            if profile and target.startswith("darwin-"):
                # Keep the original debug-map paths resolvable for dsymutil,
                # while assigning the deterministic UUID that the final
                # normalized provider will retain.
                normalize_macho_dylibs(install_tree, commit, target, canonicalize_paths=False)
                if getattr(args, "provider_debug_inputs", None):
                    try:
                        keep_provider_debug_inputs(installed_provider(install_tree), args.provider_debug_inputs)
                    except (ArtifactError, OSError, ValueError) as error:
                        # Only evidence for a later difference; the SDK itself is not affected.
                        # An incomplete copy must not look like an equal one.
                        shutil.rmtree(args.provider_debug_inputs, ignore_errors=True)
                        print(f"vellum-sdk-artifact: no provider debug inputs kept: {error}", file=sys.stderr)
                sidecar_archive = emit_provider_dsym(
                    install_tree, publication_dir, FRAMEWORK_VERSION, target
                )
                strip_tool = shutil.which("strip")
                if strip_tool is None:
                    raise ArtifactError("Darwin SDK artifacts require strip to remove debug maps")
                provider_binary = next(path for path in sorted(install_tree.rglob(
                    "libvellum-skia-dawn-provider*.dylib"
                )) if path.is_file() and not path.is_symlink())
                run([strip_tool, "-S", str(provider_binary)])
                normalize_darwin_binaries(install_tree, commit, target, profile)
                if problems := provider_exports.release_problems(provider_binary):
                    raise ArtifactError("SDK is not fit for release: " + "; ".join(problems))
            if profile and target.startswith("ios-"):
                check_ios_archives(install_tree)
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
            check_linux_cxx_floor(payload, target)
            check_test_settings(payload)
            if web_payload and not all(
                metadata["capabilities"]["targets"]["web"]["commands"][name]
                for name in WEB_COMMANDS
            ):
                raise ArtifactError("web payload did not derive every web consumer capability")

            # Generate the sidecar in the private publication directory. Nothing
            # reaches the destination until the SDK, sidecar, checksums and
            # evidence have all been produced and validated.
            asset_name = f"vellum-sdk-{FRAMEWORK_VERSION}-{target}.tar.gz"
            archive = publication_dir / asset_name
            write_archive(payload, archive)

        digest = sha256(archive)
        checksums = publication_dir / "SHA256SUMS"
        checksum_lines = [f"{digest}  {asset_name}"]
        if sidecar_archive is not None:
            checksum_lines.append(f"{sha256(sidecar_archive)}  {sidecar_archive.name}")
        checksums.write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")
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
        evidence_path = publication_dir / f"{asset_name}.evidence.json"
        evidence_path.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        final_archive = output_dir / asset_name
        final_checksums = output_dir / checksums.name
        final_evidence = output_dir / evidence_path.name
        artifacts = [
            (archive, final_archive),
            (checksums, final_checksums),
            (evidence_path, final_evidence),
        ]
        if sidecar_archive is not None:
            artifacts.insert(1, (sidecar_archive, output_dir / sidecar_archive.name))
        else:
            artifacts.append((None, output_dir /
                              f"vellum-sdk-{FRAMEWORK_VERSION}-{target}-provider.dSYM.zip"))
        publish_artifacts(artifacts, output_dir)
        return {**evidence, "artifact_path": str(final_archive), "evidence_path": str(final_evidence)}
    finally:
        shutil.rmtree(publication_dir, ignore_errors=True)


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
    value.add_argument("--android-ndk", type=Path, help="NDK root for an Android SDK build")
    value.add_argument("--target", help="override the detected artifact target (tests/release coordinator)")
    value.add_argument("--universal-application-leg", action="store_true",
                       help="build an intermediate macOS application payload for universal assembly")
    value.add_argument("--graphics", choices=("auto", "on", "off"), default="auto")
    value.add_argument(
        "--skia-archive",
        type=Path,
        help="compose the target's pinned-Skia profile: on darwin-arm64 the native GPU host, Authoring, "
             "@vellum/ui and CLI payload (needs --node-binary); on darwin-x64, linux-x64, linux-arm64, windows-x64 "
             "and windows-arm64 the GPU renderer and mirror units only, without Node, including ios-device-arm64 and ios-simulator-arm64",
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
    value.add_argument(
        "--provider-debug-inputs", type=Path,
        help="new directory, outside --output-dir, that keeps the objects and debug map behind a Darwin provider dSYM",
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
