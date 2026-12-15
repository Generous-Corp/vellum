#!/usr/bin/env python3
"""What a pinned-Skia SDK archive carries on each target.

A macOS archive is the native application SDK: the GPU renderer, the mirror,
the authoring runtime, the app host, @vellum/ui and the RmlUi editor package.
A Linux or Windows archive is the GPU + mirror SDK: the GPU renderer and the
mirror's units for CMake consumers such as a plug-in editor, without the
authoring runtime or the native application, so it needs no packaged Node or
@vellum/ui. A target outside PROFILES has no pinned-Skia archive.

A signed binary from another vendor cannot be normalized without breaking its
signature, so it is installed verbatim; SIGNED_VENDOR_BINARIES names each one a
target may carry, by install path and SHA-256.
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
        return options


NATIVE_APPLICATION = SdkProfile("native-application", application=True)
GPU_MIRROR = SdkProfile("gpu-mirror", application=False)
PROFILES = {
    "darwin-arm64": NATIVE_APPLICATION,
    "linux-x64": GPU_MIRROR,
    "windows-x64": GPU_MIRROR,
}


def sdk_profile(target: str) -> SdkProfile:
    profile = PROFILES.get(target)
    if profile is None:
        raise ArtifactError(f"no pinned-Skia SDK profile for target {target!r}")
    return profile


def signed_vendor_binaries(target: str, path: Path = SIGNED_VENDOR_BINARIES) -> dict[str, str]:
    """The signed vendor binaries a target's install tree may carry: install path to SHA-256."""

    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ArtifactError(f"cannot read the signed vendor binary list: {error}") from error
    rows = record.get("binaries") if isinstance(record, dict) else None
    if set(record) != {"schema", "binaries"} or record["schema"] != SIGNED_VENDOR_SCHEMA \
            or not isinstance(rows, list):
        raise ArtifactError("the signed vendor binary list is malformed")
    allowed: dict[str, str] = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"target", "path", "sha256", "publisher", "source"}
            or not all(isinstance(value, str) and value for value in row.values())
            or row["target"] not in PROFILES
            or re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is None
            or row["path"].startswith("/") or ".." in row["path"].split("/")
        ):
            raise ArtifactError(f"the signed vendor binary list has a malformed row: {row!r}")
        if row["target"] != target:
            continue
        if row["path"] in allowed:
            raise ArtifactError(f"the signed vendor binary list repeats {row['path']}")
        allowed[row["path"]] = row["sha256"]
    return allowed
