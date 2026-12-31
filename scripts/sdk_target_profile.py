#!/usr/bin/env python3
"""What a pinned-Skia SDK archive carries on each target.

A darwin-arm64 archive is the native application SDK: the GPU renderer, the mirror,
the authoring runtime, the app host, @vellum/ui and the RmlUi editor package.
A darwin-x64 archive is the GPU + mirror SDK: the GPU renderer and the
mirror's units for CMake consumers such as a plug-in editor, without the
authoring runtime or the native application, so it needs no packaged Node or
@vellum/ui. Linux and Windows archives follow their platform profiles. A target outside
PROFILES has no pinned-Skia archive.

WebAssembly has none. Its locked renderer rows are Ganesh archives without Dawn,
so neither profile can build on them; the browser runtime ships inside a host SDK
as the payload scripts/build_web_payload.py makes.

A signed binary from another vendor cannot be normalized without breaking its
signature, so it is installed verbatim; SIGNED_VENDOR_BINARIES names each one a
target may carry, by install path and SHA-256. Without that file no target
carries one.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re


SCRIPT_DIR = Path(__file__).resolve().parent
SIGNED_VENDOR_BINARIES = SCRIPT_DIR / "sdk_signed_vendor_binaries.json"
SIGNED_VENDOR_SCHEMA = "vellum.sdk-signed-vendor-binaries.v1"


class ArtifactError(RuntimeError):
    pass


@dataclass(frozen=True)
class SdkProfile:
    name: str
    # The native application: Authoring, the app host, @vellum/ui, the RmlUi
    # editor package and the native commands, which need a packaged Node.
    application: bool
    # A Linux or Windows application SDK: the application host, @vellum/ui, a
    # packaged Node and the native commands, without a C++ package of Authoring.
    desktop_application: bool = False

    @property
    def commands(self) -> bool:
        """Whether the SDK carries the native commands for its own system."""
        return self.application or self.desktop_application

    def configure_options(self, skia_archive: Path) -> list[str]:
        """The CMake options of this profile's build on the pinned Skia/Dawn archive."""

        options = [
            "-DVELLUM_ENABLE_GPU=ON",
            "-DVELLUM_REQUIRE_GPU=ON",
            f"-DVELLUM_ENABLE_AUTHORING={'ON' if self.application else 'OFF'}",
            f"-DVELLUM_SKIA_ARCHIVE={skia_archive}",
            # Every pinned-Skia package carries the units built from the
            # landed mirror (Decision 0010).
            "-DVELLUM_ENABLE_MIRROR=ON",
        ]
        if self.application:
            options += [
                # decode_draco decodes in the SDK (the pinned Draco decoder is
                # linked into the provider) instead of reporting itself
                # unavailable.
                "-DVELLUM_ENABLE_DRACO=ON",
                # And the RmlUi editor package, with its renderer on Vellum's GPU path.
                "-DVELLUM_ENABLE_RMLUI=ON",
                "-DVELLUM_RMLUI_VELLUM_RENDERER=ON",
            ]
        if self.desktop_application:
            options.append("-DVELLUM_ENABLE_DESKTOP_APPLICATION=ON")
        return options


NATIVE_APPLICATION = SdkProfile("native-application", application=True)
GPU_MIRROR = SdkProfile("gpu-mirror", application=False)
DESKTOP_APPLICATION = SdkProfile("desktop-application", application=False, desktop_application=True)
PROFILES = {
    "darwin-arm64": NATIVE_APPLICATION,
    "darwin-x64": GPU_MIRROR,
    "darwin-universal": NATIVE_APPLICATION,
    "linux-x64": DESKTOP_APPLICATION,
    "linux-arm64": DESKTOP_APPLICATION,
    "windows-x64": DESKTOP_APPLICATION,
    "windows-arm64": DESKTOP_APPLICATION,
    "ios-device-arm64": GPU_MIRROR,
    "ios-simulator-arm64": GPU_MIRROR,
    "android-arm64-v8a": GPU_MIRROR,
    "android-x86_64": GPU_MIRROR,
}


# The Linux and Windows SDKs a release can carry, and the hosted runner that
# builds and validates each one. sdk-desktop-release.yml builds the enabled
# rows for a release tag, and sdk-release.yml reads this table at the tagged
# commit, so an enabled row that produced no SDK fails that release. The value
# stays a literal: the release reads it without running the tagged file.
# sdk_release_matrix.py keeps an equal copy, because the release policy lets it
# import only policy files; cli/tests/test_gpu_mirror_validation.py compares them.
DESKTOP_RELEASE_LEGS = {
    "linux-x64": {"enabled": True, "runner": "ubuntu-22.04"},
    "linux-arm64": {"enabled": True, "runner": "ubuntu-24.04-arm"},
    "windows-x64": {"enabled": True, "runner": "windows-2022"},
    "windows-arm64": {"enabled": True, "runner": "windows-11-arm"},
}


# The renderer lock's WebAssembly rows. wasm32-simd is a renderer variant of
# wasm32 (VELLUM_SKIA_WASM_SIMD), not another platform.
WEBASSEMBLY_RENDERERS = ("wasm32", "wasm32-simd")


def require_sdk_archive_target(target: str) -> None:
    """Refuse a WebAssembly renderer row named as an SDK archive target.

    Without this a build that names one and no renderer archive would label the
    host's own binaries wasm32.
    """

    if target in WEBASSEMBLY_RENDERERS:
        raise ArtifactError(
            f"{target} has no SDK archive: build the browser runtime with "
            "scripts/build_web_payload.py and add it to a host SDK with --web-payload"
        )


def sdk_profile(target: str) -> SdkProfile:
    require_sdk_archive_target(target)
    profile = PROFILES.get(target)
    if profile is None:
        raise ArtifactError(f"no pinned-Skia SDK profile for target {target!r}")
    return profile


def universal_leg_profile(target: str) -> SdkProfile:
    """Both intermediate macOS payloads carry the universal application's profile."""
    if target not in ("darwin-arm64", "darwin-x64"):
        raise ArtifactError(f"not a universal macOS build leg: {target!r}")
    return sdk_profile("darwin-universal")


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A JSON object whose keys are all distinct; a repeated key is ambiguous."""

    keys = [key for key, _ in pairs]
    if repeated := sorted({key for key in keys if keys.count(key) > 1}):
        raise ArtifactError(f"the signed vendor binary list repeats the key {', '.join(repeated)}")
    return dict(pairs)


def signed_vendor_binaries(target: str, path: Path = SIGNED_VENDOR_BINARIES) -> dict[str, str]:
    """The signed vendor binaries a target's install tree may carry: install path to SHA-256.

    An absent list names none. A present list is validated whole, every row of
    every target, before the target's rows are selected.
    """

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError) as error:
        raise ArtifactError(f"cannot read the signed vendor binary list: {error}") from error
    try:
        record = json.loads(text, object_pairs_hook=unique_object)
    except json.JSONDecodeError as error:
        raise ArtifactError(f"cannot read the signed vendor binary list: {error}") from error
    if not isinstance(record, dict) or set(record) != {"schema", "binaries"} \
            or record["schema"] != SIGNED_VENDOR_SCHEMA or not isinstance(record["binaries"], list):
        raise ArtifactError("the signed vendor binary list is malformed")
    listed: dict[tuple[str, str], str] = {}
    for row in record["binaries"]:
        if (
            not isinstance(row, dict)
            or set(row) != {"target", "path", "sha256", "publisher", "source"}
            or not all(isinstance(value, str) and value for value in row.values())
            or row["target"] not in PROFILES
            or re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is None
            or row["path"].startswith("/") or ".." in row["path"].split("/")
        ):
            raise ArtifactError(f"the signed vendor binary list has a malformed row: {row!r}")
        if (row["target"], row["path"]) in listed:
            raise ArtifactError(f"the signed vendor binary list repeats {row['path']} for {row['target']}")
        listed[(row["target"], row["path"])] = row["sha256"]
    return {path: digest for (row_target, path), digest in listed.items() if row_target == target}
