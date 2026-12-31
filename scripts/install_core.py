#!/usr/bin/env python3
"""Transactional installer for verified Vellum SDK archives.

Supported release bootstraps own acquisition. This module owns the security
boundary after an archive and SHA256SUMS exist locally: verification, safe
extraction, immutable storage, integrity receipts, and atomic activation.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import unicodedata
import uuid


ARCHIVE_SCHEMA = "vellum.sdk-artifact.v1"
INSTALL_SCHEMA = "vellum.sdk-install.v1"
OWNERSHIP_SCHEMA = "vellum.install-ownership.v1"
STATE_SCHEMA = "vellum.installer-state.v1"
MAX_MEMBERS = 20_000
MAX_BYTES = 4 * 1024**3
MAX_METADATA_BYTES = 16 * 1024**2
MAX_CHECKSUM_BYTES = 1024 * 1024
MAX_CHECKSUM_LINES = 10_000
MAX_RETAINED_FILE_BYTES = 8 * 1024**2
MAX_RETAINED_TOTAL_BYTES = 32 * 1024**2
CONTAMINATION_OVERLAP_BYTES = 256
SAFE_ROOTS = {
    ".agents",
    "bin",
    "design-ir",
    "metadata.json",
    "node",
    "sdk",
    "templates",
    "ui",
    "vellum_backend.py",
    "vellum_cli.py",
    "vellum_illustrator.py",
    "vellum_import_assets.py",
    "vellum_dev.py",
    "vellum_manifest.py",
    "vellum_native_backend.py",
    "vellum_png.py",
    "vellum_image_compare.py",
    "vellum_scenario.py",
    "vellum_cdp.py",
    "vellum_cdp_client.py",
    "vellum_browser.py",
    "vellum_interaction.py",
    "vellum_html_source.py",
    "vellum_web_backend.py",
    "vellum_ui_build.py",
    "vellum_ui_lint.py",
    "web",
}
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"(?:[0-9a-f]{64}|[0-9a-f]{40})")
SAFE_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,63}")
SAFE_INSTALL_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,255}")
MANAGED_LAUNCHER_MARKER = "# managed-by: vellum-install-core-v1"
COMMANDS = {"import", "reimport", "build", "run", "test", "capture", "package"}
NATIVE_COMMANDS = {"build", "run", "test", "capture", "package"}
WEB_TARGET_COMMANDS = {"build", "run", "test", "capture", "package"}
NODE_PROVENANCE_SCHEMA = "vellum.node-runtime-provenance.v1"
AGENT_INSTRUCTION_FILES = {
    ".agents/skills/vellum-app-authoring/SKILL.md",
    ".agents/skills/vellum-app-authoring/manifest.v1.json",
}
RUNTIME_IMAGES_MANIFEST = "share/vellum/runtime-images.json"
# Everything web/view/ may hold: these WebAssembly archives and CMake files, each
# required, and headers under these folders.
WEB_VIEW_SKIA_ARCHIVES = frozenset({
    "libskia.a", "libskparagraph.a", "libskresources.a", "libskshaper.a",
    "libskunicode_core.a", "libskunicode_icu.a", "libsvg.a",
})
WEB_VIEW_ARCHIVES = WEB_VIEW_SKIA_ARCHIVES | {
    "libvellum_bundled_fonts.a", "libvellum-value.a", "libvellum_web_view.a", "libyogacore.a",
}
# The builder's list of every header under view/include/, one path a line.
WEB_VIEW_INVENTORY = "view/include/HEADERS.txt"
WEB_VIEW_REQUIRED = frozenset(
    {f"view/lib/{name}" for name in WEB_VIEW_ARCHIVES}
    | {f"view/lib/cmake/VellumWebView/VellumWebView{name}.cmake"
       for name in ("Config", "Editor", "Targets", "Targets-release")}
    | {"view/NOTICE.md", WEB_VIEW_INVENTORY}
)
# The one generated web/view/ file that passes compile definitions to a consumer.
# It may name the switches listed here; the native-name rules refuse any other Pulp name.
WEB_VIEW_TARGETS = "web/view/lib/cmake/VellumWebView/VellumWebViewTargets.cmake"
WEB_VIEW_DEFINITIONS = frozenset({b"PULP_HAS_SKIA"})
WEB_VIEW_HEADER = re.compile(
    r"view/include/(?:vellum|skia/include|skia/modules/skcms|choc/containers)"
    r"/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:h|hpp)"
)
CONTRACT_RETAINED_FILES = {
    f"sdk/{RUNTIME_IMAGES_MANIFEST}",
    *AGENT_INSTRUCTION_FILES,
    "node/LICENSE",
    "node/provenance.json",
    "ui/package.json",
    "ui/package-lock.json",
    "ui/node_modules/esbuild/package.json",
    "ui/node_modules/typescript/package.json",
    "web/manifest.json",
    f"web/{WEB_VIEW_INVENTORY}",
}
FORBIDDEN_PAYLOAD_PATH_PATTERNS = {
    "retired-projection-path": re.compile(
        r"(?:^|/)(?:core|external/(?:fonts|nanosvg)|packages/pulp-import-ir|tools/figma-plugin)(?:/|$)",
        re.IGNORECASE,
    ),
    "pulp-named-payload": re.compile(
        r"(?:^|/)(?:pulp(?:[-_][^/]*)?)(?:/|$)", re.IGNORECASE
    ),
}
# These source adapters are Vellum-owned JavaScript ports. Their names retain
# the upstream format for the parity inventory, but they are not native Pulp
# payloads and must remain available in the DesignIR authoring package.
DESIGN_IR_PORT_PATHS = frozenset({
    "design-ir/src/pulp-v1.js",
    "design-ir/test/pulp-v1.test.js",
})
VELLUM_SKIA_PAYLOAD_SCOPE = re.compile(r"\A(?:sdk/include/vellum|web/view/include)/skia/")
# The Pulp names native payload refuses, CONTENT_SCAN_SUFFIXES,
# CONTENT_SCAN_BASENAMES and should_scan_payload_content are the shared
# contamination-scan policy (tools/provenance/content_scan_policy.py), carried
# here as literals because this installer ships as one checksummed file.
# cli/tests/test_sdk_mirror_scope.py holds them equal to it.
FORBIDDEN_PAYLOAD_CONTENT_PATTERNS = {
    "pulp-public-namespace": re.compile(
        rb"(?:\bnamespace\s+pulp\b|\bpulp::|#\s*include\s*[<\"]pulp/)",
        re.IGNORECASE,
    ),
    "pulp-package-or-target": re.compile(
        rb"(?:@pulp/|\bPULP_[A-Z0-9_]+|\bpulp[-_]"
        rb"(?:audio|canvas|format|gpu|graph|host|midi|plugin|render|runtime|signal|view)\b)",
        re.IGNORECASE,
    ),
    "audio-plugin-sdk": re.compile(
        rb"\b(?:AudioUnit|VST3|CLAP|LV2|Oboe)\b", re.IGNORECASE
    ),
    "renamed-mirror-namespace": re.compile(
        rb"(?:\bvellum\s*::\s*(?:android|canvas|dataplane|design|events|platform|render|simd|state|view)\b|\bnamespace\s+vellum\s*\{[\s\S]*?\bnamespace\s+(?:android|canvas|dataplane|design|events|platform|render|simd|state|view)\b|\bnamespace\s+vellum\b[\s\S]*?(?<![\w:])(?:android|canvas|dataplane|design|events|platform|render|simd|state|view)\s*::|#\s*(?:include|import)\s*[<\"][^>\"\n]*\bvellum/(?:android|canvas|dataplane|design|events|platform|render|simd|state|view)/|__has_include(?:_next)?\s*\(\s*[<\"][^>\"\n]*\bvellum/(?:android|canvas|dataplane|design|events|platform|render|simd|state|view)/|\busing\s+namespace\s+vellum\s*;[\s\S]*?(?<![\w:])(?:android|canvas|dataplane|design|events|platform|render|simd|state|view)\s*::)",
        0,
    ),
}
# Mirrored Pulp framework source (Vellum Decision 0010) keeps its Pulp paths
# and namespace byte for byte, so inside the mirror scope the Pulp-name rules
# give way to edge rules: no Pulp audio/DSP/MIDI/format/host/GPU-audio/content
# subsystem, no Pulp-kept view or state file, header or free function, no
# plug-in SDK, and no audio framework.
#
# The edge rules are the shared mirror-edge table
# (tools/provenance/mirror_edge_patterns.json, vendored from Pulp) carried here
# as literals, because this installer ships as one checksummed file that
# cannot read the table. cli/tests/test_installer.py holds them equal to it.
MIRROR_PAYLOAD_SCOPE = re.compile(r"\A(?:sdk/)?mirror/")
# The include roots the mirrored headers install under: the table's `roots`.
MIRROR_EDGE_INCLUDE_ROOTS = ('pulp', 'vellum')
_MIRROR_INCLUDE_ROOT = "(?:" + "|".join(re.escape(root) for root in MIRROR_EDGE_INCLUDE_ROOTS) + ")"
MIRROR_EDGE_CONTENT_PATTERNS = {
    'mirror-product-include': '#\\s*(?:include|import)\\s*[<\\"](?:(?:pulp|vellum)/(?:audio|content|format|gpu_audio|graph|host|midi|music|playback|sample_bank_manifest|signal|timebase)/|pluginterfaces/|public\\.sdk/|clap/|lv2/|AudioUnitSDK/|oboe/|AudioToolbox/|AudioUnit/|CoreAudio/|CoreAudioKit/|CoreMIDI/|AVFAudio/)',
    'mirror-product-symbol': '\\b(?:pulp|vellum)::(?:audio|content|format|gpu_audio|graph|host|midi|music|playback|sample_bank_manifest|signal|timebase)\\b|\\b(?:pulp|vellum)[-_](?:audio|content|format|gpu[-_]audio|graph|host|midi|music|playback|sample[-_]bank[-_]manifest|signal|timebase)\\b',
    'mirror-audio-framework-link': '\\b(?:AudioToolbox|AudioUnit|CoreAudio|CoreAudioKit|CoreMIDI|AVFAudio)\\.framework\\b|-framework\\s+(?:AudioToolbox|AudioUnit|CoreAudio|CoreAudioKit|CoreMIDI|AVFAudio)\\b',
    'mirror-pulp-kept-include': '#\\s*(?:include|import)\\s*[<\\"](?:(?:pulp|vellum)/view/(?:audio/|(?:widgets/)?(?:audio_bridge|audio_inspector_\\w+|eq_curve_view|midi_binding|midi_keyboard|musical_typing_keyboard\\w*|plugin_manager_panel|sample_asset_drop_target|step_grid_view|waveform_\\w+|graph_editor_view)\\.h)|(?:pulp|vellum)/state/content_registry\\.h|(?:(?:pulp|vellum)/view/audio_bridge\\.hpp|(?:pulp|vellum)/view/audio_inspector_panel\\.hpp|(?:pulp|vellum)/view/audio_inspector_window\\.hpp|(?:pulp|vellum)/view/audio_widgets\\.hpp|(?:pulp|vellum)/view/editor_bridge\\.hpp|(?:pulp|vellum)/view/eq_curve_view\\.hpp|(?:pulp|vellum)/view/host_param_surface\\.hpp|(?:pulp|vellum)/view/hosted_editor_attachment\\.hpp|(?:pulp|vellum)/view/inspector\\.hpp|(?:pulp|vellum)/view/inspector_window\\.hpp|(?:pulp|vellum)/view/midi_binding\\.hpp|(?:pulp|vellum)/view/midi_keyboard\\.hpp|(?:pulp|vellum)/view/musical_typing\\.hpp|(?:pulp|vellum)/view/musical_typing_keyboard\\.hpp|(?:pulp|vellum)/view/plugin_frame_renderer\\.hpp|(?:pulp|vellum)/view/plugin_manager_panel\\.hpp|(?:pulp|vellum)/view/register_audio_widgets\\.hpp|(?:pulp|vellum)/view/sample_asset_drop_target\\.hpp|(?:pulp|vellum)/view/script_inspector_bridge\\.hpp|(?:pulp|vellum)/view/step_grid_view\\.hpp|(?:pulp|vellum)/view/visualization_bridge\\.hpp|(?:pulp|vellum)/view/visualizers\\.hpp|(?:pulp|vellum)/view/waveform_editor_primitives\\.hpp|(?:pulp|vellum)/view/waveform_gpu_primitives\\.hpp|(?:pulp|vellum)/view/waveform_gpu_render_controller\\.hpp|(?:pulp|vellum)/view/waveform_headless_render_backend\\.hpp|(?:pulp|vellum)/view/waveform_overview_view\\.hpp|(?:pulp|vellum)/view/waveform_recorder_view\\.hpp|(?:pulp|vellum)/view/widgets/graph_editor_view\\.hpp)[>\\"])',
    'mirror-pulp-kept-symbol': '\\b(?:bind_midi_cc|bind_midi_note|dbfs_meter_fill|fill_waveform_peak_vertices|register_audio_widgets|to_cc_value)\\b',
}
MIRROR_EDGE_KEPT_FILE_PATTERN = '\\A(?:core/(?:view/(?:audio/|(?:.*/)?(?:audio_bridge|audio_inspector_\\w+|eq_curve_view|midi_binding|midi_keyboard|musical_typing_keyboard\\w*|plugin_manager_panel|sample_asset_drop_target|step_grid_view|waveform_\\w+|graph_editor_view)\\.)|host/|state/(?:.*/)?content_registry\\.)|(?:core/view/include/(?:pulp|vellum)/view/editor_bridge\\.hpp|core/view/include/(?:pulp|vellum)/view/host_param_surface\\.hpp|core/view/include/(?:pulp|vellum)/view/inspector\\.hpp|core/view/include/(?:pulp|vellum)/view/inspector_window\\.hpp|core/view/include/(?:pulp|vellum)/view/plugin_frame_renderer\\.hpp|core/view/include/(?:pulp|vellum)/view/script_inspector_bridge\\.hpp|core/view/include/(?:pulp|vellum)/view/waveform_editor_primitives\\.hpp|core/view/platform/ios/plugin_view_host_ios\\.mm|core/view/platform/linux/plugin_view_host_linux\\.cpp|core/view/platform/mac/plugin_view_host_mac\\.mm|core/view/platform/mac/plugin_view_host_mac_drag\\.mm|core/view/platform/mac/plugin_view_host_mac_script_keys\\.hpp|core/view/platform/mac/plugin_view_host_mac_text_input\\.mm|core/view/platform/mac/plugin_view_host_mac_view\\.h|core/view/platform/win/plugin_view_host_win\\.cpp|core/view/src/editor_bridge\\.cpp|core/view/src/inspector\\.cpp|core/view/src/inspector_window\\.cpp|core/view/src/plugin_frame_renderer\\.cpp|core/view/src/plugin_view_host_stub\\.cpp|core/view/src/script_inspector_bridge\\.cpp|core/view/src/waveform_editor_primitives\\.cpp)\\Z)'
# One exact line of one Pulp path exempt from one content rule, each tied to
# a recorded Pulp view-audio seam debt.
MIRROR_EDGE_EXCEPTIONS = frozenset({
    ('mirror-pulp-kept-include', 'core/view/include/pulp/view/widgets.hpp', '#include <pulp/view/audio_widgets.hpp>'),
    ('mirror-pulp-kept-include', 'core/view/include/vellum/view/widgets.hpp', '#include <vellum/view/audio_widgets.hpp>'),
})
# A header exempted at its Pulp source path (core/<module>/include/<rel>) is
# installed in the mirror at include/<rel>; both spellings name the same file.
MIRROR_EDGE_EXCEPTION_KEYS = MIRROR_EDGE_EXCEPTIONS | frozenset(
    (rule, "include/" + match.group(1), line)
    for rule, path, line in MIRROR_EDGE_EXCEPTIONS
    if (match := re.match(r"\Acore/[^/]+/include/(.+)\Z", path))
)
MIRROR_PAYLOAD_PATH_PATTERNS = {
    # Product source trees and installed product headers. Pulp-kept view and
    # state files are matched by the table's kept-file rule below.
    "mirror-product-path": re.compile(
        r"(?:^|/)(?:core/(?:audio|signal|midi|music|format|host|gpu_audio|graph"
        r"|playback|sequence|smf|timebase|timeline\w*|dawproject)"
        r"|include/" + _MIRROR_INCLUDE_ROOT + r"/(?:audio|signal|midi|music|format|host|gpu_audio|content))(?:/|$)",
        re.IGNORECASE,
    ),
}
# The table's path rules are relative to the mirror root; the macOS install
# filesystem is case-insensitive, so this one ignores case.
MIRROR_KEPT_FILE_PATH = re.compile(MIRROR_EDGE_KEPT_FILE_PATTERN, re.IGNORECASE)
MIRROR_PAYLOAD_CONTENT_PATTERNS = {
    name: re.compile(pattern.encode("utf-8")) for name, pattern in MIRROR_EDGE_CONTENT_PATTERNS.items()
}


def mirror_relative(name: str) -> str | None:
    """The payload path relative to the mirror root, or None outside it."""
    match = MIRROR_PAYLOAD_SCOPE.match(name)
    return name[match.end():] if match else None


def mirror_kept_path(relative: str) -> bool:
    """Whether a mirror-relative path is Pulp-kept: a kept source path by the
    table's path rule, or an installed header (`include/<root>/...`) whose
    include spelling the table's kept-include rule refuses."""
    if MIRROR_KEPT_FILE_PATH.search(relative):
        return True
    header = re.search(r"(?:^|/)include/(" + _MIRROR_INCLUDE_ROOT + r"/.+)$", relative, re.IGNORECASE)
    if header is None:
        return False
    # Kept names are lowercase and the install filesystem ignores case.
    spelled = f"#include <{header.group(1).lower()}>".encode("utf-8")
    return MIRROR_PAYLOAD_CONTENT_PATTERNS["mirror-pulp-kept-include"].search(spelled) is not None


def mirror_exempt(
    name: str, rule: str, window: bytes, start: int, window_at_start: bool = True
) -> bool:
    """Whether a content match sits on an approved exception line. The line
    must start inside the scan window (or the window must start the file), so
    a window cut cannot make a longer line look like the recorded one."""
    relative = mirror_relative(name)
    if relative is None:
        return False
    newline = window.rfind(b"\n", 0, start)
    if newline < 0 and not window_at_start:
        return False
    line_start = newline + 1
    line_end = window.find(b"\n", start)
    line = window[line_start:] if line_end < 0 else window[line_start:line_end]
    return (rule, relative, line.decode("utf-8", errors="replace")) in MIRROR_EDGE_EXCEPTION_KEYS


def content_rule_findings(
    name: str, rules: dict[str, re.Pattern], window: bytes, window_at_start: bool = True
) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    for rule, pattern in rules.items():
        for match in pattern.finditer(window):
            if name == WEB_VIEW_TARGETS and match.group(0) in WEB_VIEW_DEFINITIONS:
                continue
            if mirror_exempt(name, rule, window, match.start(), window_at_start):
                continue
            findings.append(
                {
                    "rule": rule,
                    "path": name,
                    "match": match.group(0).decode("utf-8", errors="replace")[:120],
                }
            )
            break
    return findings


def payload_rules(name: str) -> tuple[dict[str, re.Pattern], dict[str, re.Pattern]]:
    """Return the (path, content) rules that apply to one payload path."""
    if MIRROR_PAYLOAD_SCOPE.match(name):
        return MIRROR_PAYLOAD_PATH_PATTERNS, MIRROR_PAYLOAD_CONTENT_PATTERNS
    return FORBIDDEN_PAYLOAD_PATH_PATTERNS, FORBIDDEN_PAYLOAD_CONTENT_PATTERNS


CONTENT_SCAN_SUFFIXES = frozenset({
    ".c",
    ".cc",
    ".cmake",
    ".cpp",
    ".cs",
    ".css",
    ".cxx",
    ".entitlements",
    ".frag",
    ".glsl",
    ".go",
    ".gradle",
    ".h",
    ".hh",
    ".hpp",
    ".html",
    ".hxx",
    ".in",
    ".inc",
    ".ini",
    ".java",
    ".js",
    ".json",
    ".jsx",
    ".kt",
    ".kts",
    ".lock",
    ".m",
    ".manifest",
    ".map",
    ".md",
    ".metal",
    ".mjs",
    ".mm",
    ".pc",
    ".plist",
    ".properties",
    ".ps1",
    ".py",
    ".rs",
    ".sh",
    ".sksl",
    ".svg",
    ".swift",
    ".template",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".vert",
    ".wgsl",
    ".xml",
    ".yaml",
    ".yml",
})
CONTENT_SCAN_BASENAMES = frozenset({
    "LICENSE",
    "Makefile",
    "NOTICE",
    "vellum",
    "vellum-backend",
    "vellum-import-backend",
    "vellum-native-backend",
    "vellum-web-backend",
})
PROBE_ENV_ALLOWLIST = {
    "HOME",
    "LANG",
    "LC_ALL",
    "PATH",
    "SYSTEMROOT",
    "TMPDIR",
}


class InstallError(RuntimeError):
    pass


@contextmanager
def prefix_lock(prefix: Path):
    # Imported here: archive verification also runs on Windows, which has no
    # fcntl. Installing into a prefix still requires it.
    import fcntl

    prefix.mkdir(parents=True, exist_ok=True)
    lock_path = prefix / ".vellum-installer.lock"
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(lock_path, flags, 0o600)
    except OSError as error:
        raise InstallError(f"cannot open the installer lock: {lock_path}") from error
    try:
        lock_details = os.fstat(descriptor)
        if not stat.S_ISREG(lock_details.st_mode):
            raise InstallError(f"installer lock is not a regular file: {lock_path}")
        if lock_details.st_nlink != 1:
            raise InstallError(
                f"installer lock has unexpected hard links: {lock_path}"
            )
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield prefix
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_handle(handle) -> str:
    digest = hashlib.sha256()
    for block in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def should_scan_payload_content(name: str) -> bool:
    """Return whether a payload path is explicitly known to contain text.

    Path rules apply to every payload. Content rules apply only to this
    allowlist so executable/native/Wasm/archive/image/font bytes cannot produce
    accidental text-regex matches. Binary integrity remains covered by the
    archive inventory, checksums, and payload-specific provenance checks.
    """

    path = PurePosixPath(name)
    return (
        path.name in CONTENT_SCAN_BASENAMES
        or path.suffix.lower() in CONTENT_SCAN_SUFFIXES
    )


def payload_contamination_findings(
    name: str, content: bytes
) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    path_rules, content_rules = payload_rules(name)
    for rule, pattern in path_rules.items():
        # Skia's public headers intentionally contain an `include/core/`
        # subtree. It is vendor payload under the Vellum SDK, not a retired
        # Vellum/Pulp source projection.
        if rule == "retired-projection-path" and VELLUM_SKIA_PAYLOAD_SCOPE.match(name):
            continue
        if rule == "pulp-named-payload" and name in DESIGN_IR_PORT_PATHS:
            continue
        match = pattern.search(name)
        if match:
            findings.append(
                {"rule": rule, "path": name, "match": match.group(0)}
            )
    relative = mirror_relative(name)
    if relative is not None and mirror_kept_path(relative):
        findings.append(
            {"rule": "mirror-pulp-kept-file", "path": name, "match": relative}
        )
    if should_scan_payload_content(name):
        findings.extend(content_rule_findings(name, content_rules, content))
    return findings


def web_view_twin(name: str) -> str | None:
    """The mirror's copy of a framework header in web/view/, or None for any other path.

    Such a header names the framework, which the native-name rules refuse. It is
    let through only when its bytes are its twin's, which the mirror rules judge.
    A header that differs, or that the mirror does not have (vellum/value/ and the
    browser host's own), must pass the native-name rules, like the rest of web/.
    """

    prefix = "web/view/include/vellum/"
    return "sdk/mirror/include/vellum/" + name[len(prefix):] if name.startswith(prefix) else None


def without_mirrored_headers(
    findings: list[dict[str, str]], records: dict[str, dict[str, object]]
) -> list[dict[str, str]]:
    """Drop the findings of each web/view/ header that equals the mirror's copy."""

    def mirrored(name: str) -> bool:
        twin = records.get(web_view_twin(name) or "")
        return twin is not None and all(twin[key] == records[name][key] for key in ("sha256", "size"))

    return [finding for finding in findings if not mirrored(finding["path"])]


def retained_contract_path(name: str) -> bool:
    return (
        name in CONTRACT_RETAINED_FILES
        or (
            name.startswith("sdk/lib/cmake/Vellum/")
            and name.endswith(".cmake")
        )
    )


def inspect_payload_stream(
    name: str,
    handle,
    *,
    retain: bool,
) -> tuple[int, str, bytes | None, list[dict[str, str]]]:
    digest = hashlib.sha256()
    size = 0
    retained = bytearray() if retain else None
    tail = b""
    findings = payload_contamination_findings(name, b"")
    scan_content = should_scan_payload_content(name)
    _path_rules, content_rules = payload_rules(name)
    window_at_start = True
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        size += len(chunk)
        digest.update(chunk)
        if retained is not None:
            retained.extend(chunk)
        if scan_content:
            window = tail + chunk
            findings.extend(content_rule_findings(name, content_rules, window, window_at_start))
            window_at_start = False
            tail = window[-CONTAMINATION_OVERLAP_BYTES:]
    return (
        size,
        digest.hexdigest(),
        bytes(retained) if retained is not None else None,
        findings,
    )


def require_single_link_regular(path: Path, label: str) -> os.stat_result:
    try:
        details = path.lstat()
    except OSError as error:
        raise InstallError(f"{label} is missing: {path}") from error
    if not stat.S_ISREG(details.st_mode):
        raise InstallError(f"{label} is not a regular file: {path}")
    if details.st_nlink != 1:
        raise InstallError(f"{label} has unexpected hard links: {path}")
    return details


def payload_has_cmake_target(contents: dict[str, bytes], target: str) -> bool:
    marker = f"Vellum::{target}".encode()
    return any(
        name.startswith("sdk/lib/cmake/Vellum/")
        and name.endswith(".cmake")
        and marker in content
        for name, content in contents.items()
    )


def esbuild_files(target: str) -> tuple[str, str]:
    """The package record and the program of the bundler an SDK for `target` carries."""
    package = {"linux-x64": "linux-x64", "linux-arm64": "linux-arm64", "windows-x64": "win32-x64",
               "windows-arm64": "win32-arm64"}.get(target, "darwin-arm64")
    program = "esbuild.exe" if package.startswith("win32-") else "bin/esbuild"
    return tuple(f"ui/node_modules/@esbuild/{package}/{name}" for name in ("package.json", program))


def validate_ui_payload(contents: dict[str, bytes], target: str) -> bool:
    if not any(name.startswith("ui/") for name in contents):
        return False
    required = {
        "ui/package.json",
        "ui/package-lock.json",
        "ui/src/index.js",
        "ui/node_modules/esbuild/package.json",
        *esbuild_files(target),
        "ui/node_modules/typescript/package.json",
    }
    if not required.issubset(contents):
        raise InstallError("@vellum/ui payload is incomplete")
    try:
        package = json.loads(contents["ui/package.json"])
        lock = json.loads(contents["ui/package-lock.json"])
        installed = {
            name: json.loads(
                contents[f"ui/node_modules/{name}/package.json"]
            )["version"]
            for name in ("esbuild", "typescript")
        }
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise InstallError(
            f"@vellum/ui dependency metadata is malformed: {error}"
        ) from error
    runtime_dependencies = package.get("dependencies")
    development_dependencies = package.get("devDependencies")
    locked_root = lock.get("packages", {}).get("", {})
    locked_runtime_dependencies = locked_root.get("dependencies")
    locked_development_dependencies = locked_root.get("devDependencies")
    dependency_maps = (
        runtime_dependencies,
        development_dependencies,
        locked_runtime_dependencies,
        locked_development_dependencies,
    )
    dependencies = (
        {**runtime_dependencies, **development_dependencies}
        if all(isinstance(value, dict) for value in dependency_maps)
        else {}
    )
    if (
        not all(isinstance(value, dict) for value in dependency_maps)
        or runtime_dependencies != locked_runtime_dependencies
        or development_dependencies != locked_development_dependencies
        or set(runtime_dependencies) & set(development_dependencies)
        or set(dependencies) != {"esbuild", "typescript"}
        or any(
            not isinstance(version, str)
            or version[:1] in {"^", "~", ">", "<", "*"}
            for version in dependencies.values()
        )
        or installed != dependencies
    ):
        raise InstallError(
            "@vellum/ui dependencies do not match their exact lock"
        )
    return True


def validate_node_runtime(
    contents: dict[str, bytes],
    payload_records: dict[str, dict[str, object]],
    target: str,
) -> bool:
    node_paths = {name for name in contents if name.startswith("node/")}
    if not node_paths:
        return False
    binaries = node_paths & {"node/bin/node", "node/bin/node.exe"}
    required = {*binaries, "node/LICENSE", "node/provenance.json"}
    if len(binaries) != 1 or node_paths != required:
        raise InstallError(
            "SDK-local Node runtime is partial or has unknown files"
        )
    try:
        provenance = json.loads(contents["node/provenance.json"])
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InstallError(f"Node provenance is malformed: {error}") from error
    if isinstance(provenance, dict) and provenance.get("schema") == "vellum.node-universal-provenance.v1":
        if (target != "darwin-universal" or set(provenance) != {"schema", "sources", "binary_sha256"}
                or not isinstance(provenance["sources"], dict)
                or set(provenance["sources"]) != {"darwin-arm64", "darwin-x64"}
                or provenance["binary_sha256"] != payload_records["node/bin/node"]["sha256"]):
            raise InstallError("universal Node provenance differs from the payload")
        versions = set()
        for source_target, source in provenance["sources"].items():
            if (not isinstance(source, dict) or source.get("schema") != NODE_PROVENANCE_SCHEMA
                    or re.fullmatch(r"[0-9a-f]{64}", source.get("binary_sha256", "")) is None):
                raise InstallError("universal Node source provenance is malformed")
            source_contents = {**contents, "node/provenance.json": json.dumps(source).encode()}
            source_records = {**payload_records, "node/bin/node": {"sha256": source["binary_sha256"]}}
            validate_node_runtime(source_contents, source_records, source_target)
            versions.add(source["version"])
        if len(versions) != 1:
            raise InstallError("universal Node source versions differ")
        return True
    fields = {
        "schema",
        "name",
        "version",
        "target",
        "source_url",
        "distribution_sha256",
        "binary_sha256",
        "license_file",
        "license_sha256",
    }
    binary = next(iter(binaries))
    if (
        not isinstance(provenance, dict)
        or set(provenance) != fields
        or provenance.get("schema") != NODE_PROVENANCE_SCHEMA
        or provenance.get("name") != "Node.js"
        or not isinstance(provenance.get("version"), str)
        or re.fullmatch(r"\d+(?:\.\d+){1,2}", provenance["version"]) is None
        or provenance.get("target") != target
        or not isinstance(provenance.get("source_url"), str)
        or not provenance["source_url"].startswith("https://")
        or provenance.get("license_file") != "LICENSE"
        or provenance.get("binary_sha256")
        != payload_records[binary]["sha256"]
        or provenance.get("license_sha256")
        != sha256_bytes(contents["node/LICENSE"])
        or re.fullmatch(
            r"[0-9a-f]{64}", provenance.get("distribution_sha256", "")
        )
        is None
        or len(contents["node/LICENSE"]) < 100
    ):
        raise InstallError(
            "Node license/provenance does not match the packaged runtime"
        )
    return True


def native_target(target: str) -> str:
    """The application target whose commands an SDK for `target` runs on its own system."""
    system = target.partition("-")[0]
    return system if system in ("linux", "windows") else "macos"


def native_host_files(target: str) -> tuple[str, ...]:
    """The application host and the libraries it loads that no runtime image names."""
    return {
        "linux": ("bin/vellum-app-host", "lib/libvellum-gpu.so"),
        "windows": ("bin/vellum-app-host.exe", "bin/vellum-gpu.dll"),
        "macos": ("bin/vellum-app-host", "lib/libvellum-authoring.dylib", "lib/libvellum-gpu.dylib"),
    }[native_target(target)]


NATIVE_HOST_IMAGES = ("provider", "foundation", "state-core")
RUNTIME_LOG_SHARED_STATE = "VELLUM_RUNTIME_LOG_SHARED_STATE=1"
# The definitions a runtime image manifest may give raw-path consumers. The
# installed-consumer gate hands them to CMake, which would evaluate a generator
# expression or a list separator inside one, so the set is closed and literal;
# tools/mirror/RuntimeImagesDefinitions.cmake keeps the same set.
RUNTIME_COMPILE_DEFINITIONS = frozenset({RUNTIME_LOG_SHARED_STATE})


# Where each operating system installs a runtime image and how the file is
# named: a Windows DLL is a RUNTIME artifact installed beside the binaries
# that load it (bin/), without the lib prefix; elsewhere a shared library
# lives in lib/. tools/mirror/VellumMirror.cmake installs to the same places.
# An iOS SDK installs static archives, and its manifest says so.
# A legacy layout (macOS) keeps the allowances of SDKs built before the
# manifest and its compile definitions existed: it may omit either, and its
# GPU claim is judged by its CMake package alone.
RUNTIME_IMAGE_LAYOUTS = {
    "darwin": ("lib", "lib", ".dylib", True),
    "ios": ("lib", "lib", ".a", False),
    "linux": ("lib", "lib", ".so", False),
    "android": ("lib", "lib", ".so", False),
    "windows": ("bin", "", ".dll", False),
}
STATIC_ARCHIVE_SUFFIX = ".a"
STATIC_ARCHIVE_MAGIC = b"!<arch>\n"
RUNTIME_IMAGE_UNITS = ("canvas", "foundation", "state-core")


def unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A decoded JSON object; a repeated key would make it ambiguous."""

    keys = [key for key, _ in pairs]
    if repeated := sorted({key for key in keys if keys.count(key) > 1}):
        raise InstallError(f"JSON object repeats the key {', '.join(repeated)}")
    return dict(pairs)


def runtime_image_layout(target: str) -> tuple[dict[str, str], str, bool]:
    """The path stem of each runtime image of a target, its file suffix, and whether the layout is legacy."""

    layout = RUNTIME_IMAGE_LAYOUTS.get(target.partition("-")[0])
    if layout is None:
        raise InstallError(f"no runtime image layout for target {target!r}")
    directory, prefix, suffix, legacy = layout
    stems = {
        "provider": f"{directory}/{prefix}vellum-skia-dawn-provider",
        **{unit: f"mirror/{directory}/{prefix}vellum-mirror-{unit}"
           for unit in RUNTIME_IMAGE_UNITS},
    }
    return stems, suffix, legacy


def runtime_images(manifest: bytes | None, target: str) -> dict[str, str]:
    stems, suffix, legacy = runtime_image_layout(target)
    if manifest is None:
        if not legacy:
            raise InstallError(f"a {target} SDK must carry its runtime image manifest")
        return {name: f"{stem}{suffix}" for name, stem in stems.items()}
    try:
        images = json.loads(manifest, object_pairs_hook=unique_json_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InstallError("malformed SDK runtime image manifest") from error
    static = suffix == STATIC_ARCHIVE_SUFFIX
    allowed_keys = set(stems) | {"compile_definitions"} | ({"linkage"} if static else set())
    if (
        not isinstance(images, dict)
        or set(images) - allowed_keys
        or (static and images.get("linkage") != "static")
        or any(name not in images for name in stems)
        or not isinstance(images.get("compile_definitions", []), list)
        or any(not isinstance(definition, str) or definition not in RUNTIME_COMPILE_DEFINITIONS
               for definition in images.get("compile_definitions", []))
        or len(set(images.get("compile_definitions", []))) != len(images.get("compile_definitions", []))
        # A manifest must carry the shared log state the provider was built
        # with; the installed-consumer gate needs it. A legacy manifest from
        # before the field existed omits it entirely.
        or RUNTIME_LOG_SHARED_STATE not in images.get(
            "compile_definitions", [RUNTIME_LOG_SHARED_STATE] if legacy else [])
        or any(
            not isinstance(images[name], str)
            or not re.fullmatch(rf"{re.escape(stem)}(?:-[0-9a-f]+)?{re.escape(suffix)}", images[name])
            for name, stem in stems.items()
        )
    ):
        raise InstallError("invalid SDK runtime image paths")
    return {name: images[name] for name in stems}


def declared_runtime_images(manifest: bytes | None, target: str, *, gpu_renderer: bool,
                            present: Callable[[str], bool]) -> dict[str, str] | None:
    """The runtime images an archive declares, or None when it declares none.

    A target outside RUNTIME_IMAGE_LAYOUTS has no runtime images and may
    carry no manifest. A present manifest is always validated against the
    target's layout. A legacy layout implies its images without a manifest;
    on any other layout the GPU renderer needs the manifest, and the provider
    and every mirror image it names must be present.
    """

    layout = RUNTIME_IMAGE_LAYOUTS.get(target.partition("-")[0])
    if layout is None:
        if manifest is not None:
            raise InstallError(f"target {target} has no runtime image layout but carries a runtime image manifest")
        return None
    legacy = layout[3]
    if manifest is None and not legacy and not gpu_renderer:
        return None
    images = runtime_images(manifest, target)
    if gpu_renderer and not legacy and (missing := sorted(path for path in images.values() if not present(path))):
        raise InstallError(f"SDK claims the GPU renderer without its runtime images: {', '.join(missing)}")
    return images


def web_view_problem(names: set[str], inventory: bytes) -> str | None:
    """Why the files of a web payload outside its top level are not one View library.

    `names` are relative to web/, and `inventory` is the content of WEB_VIEW_INVENTORY.
    A payload without a View library has neither.
    """

    if not names:
        return None
    if undeclared := sorted(name for name in names - WEB_VIEW_REQUIRED if not WEB_VIEW_HEADER.fullmatch(name)):
        return f"undeclared file: {undeclared[0]}"
    if missing := sorted(WEB_VIEW_REQUIRED - names):
        return f"missing file: {missing[0]}"
    headers = names - WEB_VIEW_REQUIRED
    if not any(name.startswith("view/include/vellum/") for name in headers):
        return "missing headers: view/include/vellum"
    listed = {f"view/include/{line}" for line in inventory.decode("utf-8", "replace").splitlines()}
    if differing := sorted(headers ^ listed):
        return f"{'unlisted' if differing[0] in headers else 'missing'} header: {differing[0]}"
    return None


def derived_capabilities(
    contents: dict[str, bytes],
    payload_records: dict[str, dict[str, object]],
    target: str,
) -> dict[str, object]:
    if not {"vellum_dev.py", "vellum_manifest.py", "vellum_png.py", "vellum_image_compare.py"}.issubset(contents):
        raise InstallError(
            "SDK artifact lacks application manifest or capture support"
        )
    cmake_sdk = "sdk/lib/cmake/Vellum/VellumConfig.cmake" in contents
    gpu_renderer = payload_has_cmake_target(contents, "Gpu")
    authoring_runtime = payload_has_cmake_target(contents, "Authoring")
    ui_runtime = validate_ui_payload(contents, target)
    import_backend = "design-ir/bin/vellum-backend.js" in contents
    native_backend = {"vellum_native_backend.py", "vellum_png.py", "vellum_scenario.py"}.issubset(contents)
    images = declared_runtime_images(contents.get(f"sdk/{RUNTIME_IMAGES_MANIFEST}"), target,
                                     gpu_renderer=gpu_renderer, present=lambda path: f"sdk/{path}" in contents)
    native_host = images is not None and all(f"sdk/{path}" in contents for path in (
        *native_host_files(target), *(images[name] for name in NATIVE_HOST_IMAGES),
    ))
    node_runtime = validate_node_runtime(contents, payload_records, target)
    native = native_target(target)
    # The Linux and Windows host holds the authoring runtime itself.
    native_ready = (gpu_renderer and (authoring_runtime or native != "macos") and ui_runtime
                    and native_backend and native_host and node_runtime)
    browser_capture_required = {
        "vellum_web_backend.py", "vellum_scenario.py", "vellum_cdp.py",
        "vellum_cdp_client.py", "vellum_browser.py", "vellum_interaction.py",
        "vellum_html_source.py",
    }
    if "vellum_web_backend.py" in contents and not browser_capture_required.issubset(contents):
        raise InstallError("browser capture payload is partial")
    web_required = browser_capture_required | {
        "web/manifest.json", "web/vellum_web_core.js", "web/vellum_web_core.wasm", "web/index.html",
        "web/style.css", "web/vellum_host.js", "web/browser_component_adapter.cpp",
        "web/text_semantics.js", "web/check_wasm_no_engine.py",
    }
    web_runtime = web_required.issubset(contents)
    web_present = any(name.startswith("web/") for name in contents)
    if web_present and not web_runtime:
        raise InstallError("web payload is partial")
    if web_runtime:
        try:
            web_manifest = json.loads(contents["web/manifest.json"])
        except json.JSONDecodeError as error:
            raise InstallError(f"web payload manifest is malformed: {error}") from error
        if web_manifest.get("schema") != "vellum.web-payload.v1":
            raise InstallError("web payload schema is unsupported")
        records = web_manifest.get("files")
        expected_names = {name.removeprefix("web/") for name in web_required if name.startswith("web/")}
        if not isinstance(records, dict) or set(records) != expected_names - {"manifest.json"}:
            raise InstallError("web payload manifest inventory is incomplete")
        view_records = web_manifest.get("view", {})
        view_names = {name.removeprefix("web/") for name in contents
                      if name.startswith("web/") and name.removeprefix("web/") not in expected_names}
        if not isinstance(view_records, dict) or set(view_records) != view_names:
            raise InstallError("web payload files do not match its manifest")
        if problem := web_view_problem(view_names, contents.get(f"web/{WEB_VIEW_INVENTORY}", b"")):
            raise InstallError(f"web payload View library: {problem}")
        for name, record in {**records, **view_records}.items():
            payload_record = payload_records[f"web/{name}"]
            if (
                not isinstance(record, dict)
                or record.get("size") != payload_record["size"]
                or record.get("sha256") != payload_record["sha256"]
            ):
                raise InstallError(f"web payload content mismatch: {name}")
    web_ready = web_runtime and ui_runtime and node_runtime
    custom_components = (
        native_ready
        and payload_has_cmake_target(contents, "ComponentAbi")
        and "sdk/include/vellum/components/abi.h" in contents
    )
    commands = {name: False for name in COMMANDS}
    commands["import"] = import_backend
    commands["reimport"] = import_backend
    for name in NATIVE_COMMANDS:
        commands[name] = native_ready
    for name in WEB_TARGET_COMMANDS:
        commands[name] = commands[name] or web_ready
    return {
        "cmake_sdk": cmake_sdk,
        "authoring_cli": "vellum_cli.py" in contents,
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
                "accessibility_text": native_ready and native == "macos" or web_ready,
                "mobile": False,
            },
            "scenario_v1": {
                "input": native_ready,
                "key": native_ready,
                "maximum_steps": 1000,
                "maximum_input_utf8_bytes": 64 * 1024,
                "keys": [
                    "Enter",
                    "Escape",
                    "Backspace",
                    "Tab",
                    "ArrowUp",
                    "ArrowDown",
                    "ArrowLeft",
                    "ArrowRight",
                    "Home",
                    "End",
                    "Delete",
                ]
                if native_ready
                else [],
            },
            "persistence": {
                "state_v1": native_ready,
                "macos_application_support": native_ready and native == "macos",
                "atomic_snapshot_write": native_ready,
                "migration_api": False,
                "key_value_store": False,
                "sync": False,
            },
        },
        "targets": {
            **{
                name: {"commands": {command: native_ready and name == native for command in NATIVE_COMMANDS}}
                # Only an SDK with the commands names its Linux or Windows system.
                for name in {"macos", native if native_ready else "macos"}
            },
            "web": {
                "commands": {
                    name: (
                        web_ready
                        if name in WEB_TARGET_COMMANDS
                        else False
                    )
                    for name in NATIVE_COMMANDS
                }
            },
        },
    }


def artifact_probe_environment(**overrides: str) -> dict[str, str]:
    environment = {
        name: value
        for name, value in os.environ.items()
        if name in PROBE_ENV_ALLOWLIST
    }
    environment.update(overrides)
    return environment


def exact_checksum(archive: Path, checksums: Path) -> str:
    matches: list[str] = []
    try:
        with checksums.open("rb") as handle:
            content = handle.read(MAX_CHECKSUM_BYTES + 1)
    except (OSError, UnicodeError) as error:
        raise InstallError(
            f"cannot read checksum manifest: {checksums}"
        ) from error
    if len(content) > MAX_CHECKSUM_BYTES:
        raise InstallError("checksum manifest exceeds the installer size limit")
    try:
        lines = content.decode("utf-8").splitlines()
    except UnicodeError as error:
        raise InstallError(
            f"cannot read checksum manifest: {checksums}"
        ) from error
    if len(lines) > MAX_CHECKSUM_LINES:
        raise InstallError("checksum manifest exceeds the installer line limit")
    for line in lines:
        fields = line.split()
        if len(fields) != 2:
            continue
        name = fields[1].removeprefix("*")
        if name == archive.name:
            matches.append(fields[0].lower())
    if len(matches) != 1:
        raise InstallError(
            f"expected exactly one checksum for {archive.name}; found {len(matches)}"
        )
    if not SHA256.fullmatch(matches[0]):
        raise InstallError(f"checksum for {archive.name} is not 64 lowercase hexadecimal characters")
    return matches[0]


def safe_relative_path(value: object) -> PurePosixPath | None:
    if not isinstance(value, str):
        return None
    path = PurePosixPath(value)
    if (
        not path.parts
        or path.is_absolute()
        or ".." in path.parts
        or "\\" in value
        or value != path.as_posix()
    ):
        return None
    return path


WINDOWS_RESERVED_NAME = re.compile(
    r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9\u00b9\u00b2\u00b3])(?:[ .].*)?", re.IGNORECASE)
WINDOWS_INVALID_NAME = re.compile(r'[<>:"\\|?*\x00-\x1f]|[. ]\Z')


def require_windows_paths(names: list[str]) -> None:
    """Refuse a member name Windows cannot create, or two Windows would make one.

    Every component of every name, and so of each implicit parent directory,
    must be a Windows file name: no reserved device name (with or without an
    extension), no character Windows forbids, no trailing dot or space.
    Windows compares names without case, so names that differ only by case
    or Unicode normalization, members or their parents, are one path there.
    """

    seen: dict[str, str] = {}
    for name in names:
        path = PurePosixPath(name)
        if any(WINDOWS_RESERVED_NAME.fullmatch(part) or WINDOWS_INVALID_NAME.search(part)
               for part in path.parts):
            raise InstallError(f"archive member is not a valid Windows path: {name}")
        for entry in (path, *list(path.parents)[:-1]):
            text = entry.as_posix()
            prior = seen.setdefault(unicodedata.normalize("NFC", text).casefold(), text)
            if prior != text:
                raise InstallError(f"archive members name one Windows path: {prior}, {text}")


# Path rules a member name must also meet on the system a target extracts to.
TARGET_PATH_RULES = {"windows": require_windows_paths}


def validate_metadata(metadata: object) -> dict[str, object]:
    if not isinstance(metadata, dict) or metadata.get("schema") != ARCHIVE_SCHEMA:
        raise InstallError("unsupported SDK artifact metadata")
    required_metadata = {
        "schema", "framework_version", "cli_version", "cli_api", "source_commit",
        "source_tree_clean", "target", "capabilities", "files",
    }
    if set(metadata) != required_metadata:
        raise InstallError("SDK artifact metadata has missing or unknown fields")
    if (
        not isinstance(metadata.get("framework_version"), str)
        or not SAFE_ID.fullmatch(metadata["framework_version"])
        or not isinstance(metadata.get("cli_version"), str)
        or metadata.get("cli_api") != 1
        or not isinstance(metadata.get("target"), str)
        or not SAFE_ID.fullmatch(metadata["target"])
        or not isinstance(metadata.get("source_commit"), str)
        or not COMMIT.fullmatch(metadata["source_commit"])
        or not isinstance(metadata.get("source_tree_clean"), bool)
        or not isinstance(metadata.get("files"), list)
    ):
        raise InstallError("SDK artifact compatibility/provenance fields are malformed")
    if metadata["cli_version"] != metadata["framework_version"]:
        raise InstallError("SDK artifact CLI version does not match framework version")
    capabilities = metadata["capabilities"]
    if (
        not isinstance(capabilities, dict)
        or set(capabilities) != {
            "cmake_sdk", "authoring_cli", "gpu_renderer", "node_runtime", "custom_components",
            "commands", "authoring", "targets",
        }
        or not isinstance(capabilities.get("cmake_sdk"), bool)
        or not isinstance(capabilities.get("authoring_cli"), bool)
        or not isinstance(capabilities.get("gpu_renderer"), bool)
        or not isinstance(capabilities.get("node_runtime"), bool)
        or not isinstance(capabilities.get("custom_components"), bool)
        or not isinstance(capabilities.get("commands"), dict)
        or not isinstance(capabilities.get("authoring"), dict)
        or set(capabilities["commands"]) != COMMANDS
        or not all(
            isinstance(value, bool)
            for value in capabilities["commands"].values()
        )
        or not {"macos", "web"} <= set(capabilities.get("targets", {})) <= {
            "macos", "web", native_target(str(metadata.get("target")))}
        or any(
            not isinstance(capabilities["targets"].get(target), dict)
            or set(capabilities["targets"][target]) != {"commands"}
            or set(capabilities["targets"][target]["commands"])
            != NATIVE_COMMANDS
            or not all(
                isinstance(value, bool)
                for value in capabilities["targets"][target][
                    "commands"
                ].values()
            )
            for target in capabilities["targets"]
        )
    ):
        raise InstallError("SDK artifact capability claims are malformed")
    return metadata


def inspect_open_archive(
    handle: tarfile.TarFile,
) -> tuple[dict[str, object], list[tarfile.TarInfo]]:
    members = handle.getmembers()
    if (
        len(members) > MAX_MEMBERS
        or any(member.size < 0 for member in members)
        or sum(member.size for member in members) > MAX_BYTES
    ):
        raise InstallError("archive exceeds installer safety limits")
    by_name = {member.name: member for member in members}
    if len(by_name) != len(members):
        raise InstallError("archive contains duplicate member names")
    portable_names: dict[str, str] = {}
    for member in members:
        path = PurePosixPath(member.name)
        portable_name = unicodedata.normalize("NFC", member.name).casefold()
        prior_name = portable_names.get(portable_name)
        if prior_name is not None and prior_name != member.name:
            raise InstallError(
                f"archive contains a portable-path collision: "
                f"{prior_name}, {member.name}"
            )
        portable_names[portable_name] = member.name
        if (
            not path.parts
            or path.parts[0] not in SAFE_ROOTS
            or path.is_absolute()
            or ".." in path.parts
            or "\\" in member.name
            or ":" in path.parts[0]
            or member.name != path.as_posix()
            or member.issym()
            or member.islnk()
            or not (member.isfile() or member.isdir())
            or member.mode & ~0o777
            or stat.S_IMODE(member.mode) != (
                0o755 if member.isdir() or member.mode & stat.S_IXUSR else 0o644
            )
        ):
            raise InstallError(f"unsafe archive member: {member.name}")
        for parent in path.parents:
            parent_member = by_name.get(parent.as_posix())
            if parent_member is not None and not parent_member.isdir():
                raise InstallError(f"archive member has a non-directory parent: {member.name}")
    metadata_member = by_name.get("metadata.json")
    if metadata_member is None or not metadata_member.isfile():
        raise InstallError("archive has no metadata.json")
    if metadata_member.size > MAX_METADATA_BYTES:
        raise InstallError("archive metadata exceeds the installer size limit")
    metadata_stream = handle.extractfile(metadata_member)
    if metadata_stream is None:
        raise InstallError("archive metadata cannot be read")
    metadata = validate_metadata(json.load(metadata_stream))
    # Inventory paths must name members, so the target's rules cover them too.
    TARGET_PATH_RULES.get(metadata["target"].partition("-")[0], lambda names: None)(
        [member.name for member in members])
    declared = metadata["files"]
    if declared != sorted(
        declared,
        key=lambda row: (
            row.get("path", "") if isinstance(row, dict) else ""
        ),
    ):
        raise InstallError("artifact file inventory is not in canonical path order")
    expected_files = {
        member.name for member in members
        if member.isfile() and member.name != "metadata.json"
    }
    seen: set[str] = set()
    payload_contents: dict[str, bytes] = {}
    payload_records: dict[str, dict[str, object]] = {}
    contamination_findings: list[dict[str, str]] = []
    retained_total = 0
    for row in declared:
        if (
            not isinstance(row, dict)
            or set(row) != {"path", "sha256", "size", "executable"}
            or safe_relative_path(row.get("path")) is None
            or row["path"] in seen
            or row["path"] not in expected_files
            or not isinstance(row.get("size"), int)
            or not isinstance(row.get("executable"), bool)
            or not isinstance(row.get("sha256"), str)
            or not SHA256.fullmatch(row["sha256"])
        ):
            raise InstallError("artifact file inventory is malformed")
        member = by_name[row["path"]]
        stream = handle.extractfile(member)
        if stream is None:
            raise InstallError(f"artifact member cannot be read: {row['path']}")
        # Only iOS archives are read for this: a universal macOS SDK holds fat ones.
        if (
            metadata["target"].startswith("ios-")
            and row["path"].endswith(STATIC_ARCHIVE_SUFFIX)
            and not stream.peek(len(STATIC_ARCHIVE_MAGIC)).startswith(STATIC_ARCHIVE_MAGIC)
        ):
            raise InstallError(f"artifact library is not a static archive: {row['path']}")
        retain = retained_contract_path(row["path"])
        if retain:
            if member.size > MAX_RETAINED_FILE_BYTES:
                raise InstallError(
                    "contract-retained payload exceeds the per-file "
                    f"memory limit: {row['path']}"
                )
            retained_total += member.size
            if retained_total > MAX_RETAINED_TOTAL_BYTES:
                raise InstallError("contract-retained payloads exceed the total memory limit")
        payload_size, payload_digest, retained, findings = (
            inspect_payload_stream(row["path"], stream, retain=retain)
        )
        if (
            payload_size != row["size"]
            or payload_digest != row["sha256"]
            or bool(member.mode & stat.S_IXUSR) != row["executable"]
        ):
            raise InstallError(f"artifact payload does not match metadata: {row['path']}")
        contamination_findings.extend(findings)
        payload_contents[row["path"]] = (
            retained if retained is not None else b""
        )
        payload_records[row["path"]] = row
        seen.add(row["path"])
    if seen != expected_files:
        raise InstallError("artifact metadata does not cover every payload file")
    capabilities = metadata["capabilities"]
    if capabilities["node_runtime"]:
        node_rows = [
            row
            for row in declared
            if row["path"] in {"node/bin/node", "node/bin/node.exe"}
        ]
        if len(node_rows) != 1 or node_rows[0]["executable"] is not True:
            raise InstallError("SDK-local Node runtime is not uniquely executable")
    if not AGENT_INSTRUCTION_FILES.issubset(payload_contents):
        raise InstallError("SDK artifact has no complete versioned agent-authoring contract")
    try:
        agent_manifest = json.loads(
            payload_contents[
                ".agents/skills/vellum-app-authoring/manifest.v1.json"
            ]
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InstallError(
            f"agent-authoring manifest is malformed: {error}"
        ) from error
    agent_skill = (
        agent_manifest.get("skill")
        if isinstance(agent_manifest, dict)
        else None
    )
    if (
        not isinstance(agent_manifest, dict)
        or agent_manifest.get("schema") != "vellum.agent-instructions.v1"
        or agent_manifest.get("version") != 1
        or not isinstance(agent_skill, dict)
        or agent_skill.get("path")
        != ".agents/skills/vellum-app-authoring/SKILL.md"
        or b"vellum.agent-instructions.v1"
        not in payload_contents[
            ".agents/skills/vellum-app-authoring/SKILL.md"
        ]
    ):
        raise InstallError("agent-authoring manifest and skill are incompatible")
    if contamination_findings := without_mirrored_headers(contamination_findings, payload_records):
        first = contamination_findings[0]
        raise InstallError(f"artifact contamination: {first['rule']} in {first['path']}")
    actual_capabilities = derived_capabilities(
        payload_contents, payload_records, metadata["target"]
    )
    if capabilities != actual_capabilities:
        raise InstallError("SDK artifact capability claims do not match installed payloads")
    if (
        "web/manifest.json" in payload_contents
        and json.loads(payload_contents["web/manifest.json"]).get(
            "source_commit"
        )
        != metadata["source_commit"]
    ):
        raise InstallError("web payload source commit does not match SDK provenance")
    if (
        capabilities["commands"]["import"] is not True
        or capabilities["commands"]["reimport"] is not True
    ):
        raise InstallError("SDK artifact must expose its packaged import/reimport backend")
    refused = refused_target_capabilities(metadata["target"], capabilities)
    if refused:
        raise InstallError(
            f"SDK artifact claims {', '.join(refused)}, "
            f"which target {metadata['target']} does not provide"
        )
    return metadata, members


# What an archive may claim on each target. The native application (the app
# host, the authoring runtime and the commands built on them) ships only for
# darwin-arm64; Intel macOS, iOS, Linux, Windows and Android archives carry the GPU renderer
# and the mirror for CMake consumers. A target outside the table may claim
# neither.
TARGET_CAPABILITIES = {
    "darwin-arm64": frozenset({"gpu_renderer", "native_application"}),
    "darwin-x64": frozenset({"gpu_renderer"}),
    "darwin-universal": frozenset({"gpu_renderer", "native_application"}),
    "ios-device-arm64": frozenset({"gpu_renderer"}),
    "ios-simulator-arm64": frozenset({"gpu_renderer"}),
    "linux-x64": frozenset({"gpu_renderer", "native_application"}),
    "linux-arm64": frozenset({"gpu_renderer", "native_application"}),
    "windows-x64": frozenset({"gpu_renderer", "native_application"}),
    "windows-arm64": frozenset({"gpu_renderer", "native_application"}),
    "android-arm64-v8a": frozenset({"gpu_renderer"}),
    "android-x86_64": frozenset({"gpu_renderer"}),
}


def refused_target_capabilities(target: str, capabilities: dict) -> list[str]:
    """The capabilities an archive claims that its target does not provide."""

    allowed = TARGET_CAPABILITIES.get(target, frozenset())
    claimed = []
    if capabilities["gpu_renderer"]:
        claimed.append("gpu_renderer")
    if any(enabled for name, native in capabilities["targets"].items() if name != "web"
           for enabled in native["commands"].values()):
        claimed.append("native_application")
    return [name for name in claimed if name not in allowed]


def inspect_pinned_archive(raw, digest: str, mismatch: str,
                           destination: Path | None = None) -> dict[str, object]:
    """Inspect, and extract into destination, an open archive that hashes to digest.

    The open file is hashed before and after it is read, so the bytes the
    inspection reads are the bytes the digest names even if the path is
    replaced or rewritten meanwhile.
    """

    if sha256_handle(raw) != digest:
        raise InstallError(mismatch)
    raw.seek(0)
    with tarfile.open(fileobj=raw, mode="r:gz") as handle:
        metadata, members = inspect_open_archive(handle)
        if destination is not None:
            handle.extractall(destination)
            verify_extracted_archive(destination, metadata, members)
    raw.seek(0)
    if sha256_handle(raw) != digest:
        raise InstallError("SDK archive changed while it was read")
    return metadata


def verify_archive_contract(archive: Path, checksums: Path) -> dict[str, object]:
    expected = exact_checksum(archive, checksums)
    try:
        with archive.open("rb") as raw:
            metadata = inspect_pinned_archive(raw, expected, f"SHA-256 mismatch for {archive.name}")
    except (OSError, tarfile.TarError, json.JSONDecodeError) as error:
        raise InstallError(f"cannot inspect SDK archive: {error}") from error
    return {
        "schema": "vellum.sdk-artifact-verification.v1",
        "ok": True,
        "artifact": archive.name,
        "sha256": expected,
        "framework_version": metadata["framework_version"],
        "cli_version": metadata["cli_version"],
        "source_commit": metadata["source_commit"],
        "source_tree_clean": metadata["source_tree_clean"],
        "target": metadata["target"],
        "claims": metadata["capabilities"],
        "file_count": len(metadata["files"]),
        "contamination_free": True,
        "contamination_findings": [],
    }


def extract_archive(
    archive: Path,
    destination: Path,
    expected_digest: str,
) -> dict[str, object]:
    try:
        with archive.open("rb") as raw:
            return inspect_pinned_archive(
                raw, expected_digest, "verified archive changed before extraction", destination)
    except (OSError, tarfile.TarError, json.JSONDecodeError) as error:
        raise InstallError(f"cannot extract SDK archive: {error}") from error


def verify_extracted_archive(
    destination: Path,
    metadata: dict[str, object],
    members: list[tarfile.TarInfo],
) -> None:
    expected_entries: set[str] = set()
    for member in members:
        path = PurePosixPath(member.name)
        expected_entries.add(member.name)
        expected_entries.update(
            parent.as_posix()
            for parent in path.parents
            if parent.as_posix() != "."
        )
    actual_entries: set[str] = set()
    for path in destination.rglob("*"):
        relative = path.relative_to(destination).as_posix()
        if path.is_symlink():
            raise InstallError(f"extracted SDK contains a symlink: {relative}")
        if not (path.is_file() or path.is_dir()):
            raise InstallError(f"extracted SDK contains a special entry: {relative}")
        actual_entries.add(relative)
    if actual_entries != expected_entries:
        raise InstallError("extracted SDK entries do not match the inspected archive")
    declared = {
        row["path"]: row
        for row in metadata["files"]
    }
    for member in members:
        path = destination.joinpath(*PurePosixPath(member.name).parts)
        if member.isdir():
            if not path.is_dir():
                raise InstallError(
                    f"extracted SDK directory is missing: {member.name}"
                )
            continue
        if not path.is_file() or path.is_symlink():
            raise InstallError(f"extracted SDK file is unsafe: {member.name}")
        if member.name == "metadata.json":
            continue
        row = declared[member.name]
        if (
            path.stat().st_size != row["size"]
            or sha256_file(path) != row["sha256"]
            # Windows has no executable bit: Python derives one from the file name there.
            or (os.name != "nt" and bool(path.stat().st_mode & stat.S_IXUSR) != row["executable"])
        ):
            raise InstallError(
                f"extracted SDK payload differs from metadata: {member.name}"
            )


def write_text_atomic(path: Path, content: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.chmod(mode)
    os.replace(temporary, path)


def sdk_launcher() -> str:
    return "\n".join([
        "#!/bin/sh",
        "set -eu",
        MANAGED_LAUNCHER_MARKER,
        'bindir=$(CDPATH="" cd -- "$(dirname -- "$0")" && pwd)',
        'sdk_root=$(CDPATH="" cd -- "$bindir/.." && pwd)',
        'export VELLUM_SDK_ROOT="$sdk_root"',
        "export PYTHONDONTWRITEBYTECODE=1",
        'exec python3 "$sdk_root/vellum_cli.py" "$@"',
        "",
    ])


def backend_launcher(module: str) -> str:
    return "\n".join([
        "#!/bin/sh",
        "set -eu",
        MANAGED_LAUNCHER_MARKER,
        'bindir=$(CDPATH="" cd -- "$(dirname -- "$0")" && pwd)',
        "export PYTHONDONTWRITEBYTECODE=1",
        f'exec python3 "$bindir/../{module}" "$@"',
        "",
    ])


def import_launcher() -> str:
    return "\n".join([
        "#!/bin/sh",
        "set -eu",
        MANAGED_LAUNCHER_MARKER,
        'bindir=$(CDPATH="" cd -- "$(dirname -- "$0")" && pwd)',
        'if [ -x "$bindir/../node/bin/node" ]; then',
        '  exec "$bindir/../node/bin/node" "$bindir/../design-ir/bin/vellum-backend.js" "$@"',
        "fi",
        'exec node "$bindir/../design-ir/bin/vellum-backend.js" "$@"',
        "",
    ])


def prefix_launcher() -> str:
    return "\n".join([
        "#!/bin/sh",
        "set -eu",
        MANAGED_LAUNCHER_MARKER,
        'bindir=$(CDPATH="" cd -- "$(dirname -- "$0")" && pwd)',
        'prefix=$(CDPATH="" cd -- "$bindir/.." && pwd)',
        'exec "$prefix/lib/vellum/bin/vellum" "$@"',
        "",
    ])


def install_manifest(metadata: dict[str, object], archive: Path, digest: str) -> str:
    """The record in an SDK's folder of the verified archive it came from."""
    return json.dumps({
        "schema": INSTALL_SCHEMA,
        "verified": True,
        "artifact": archive.name,
        "artifact_sha256": digest,
        "framework_version": metadata["framework_version"],
        "target": metadata["target"],
        "source_commit": metadata["source_commit"],
    }, indent=2, sort_keys=True) + "\n"


def prepare_install_root(
    root: Path,
    metadata: dict[str, object],
    archive: Path,
    digest: str,
) -> None:
    write_text_atomic(root / "install-manifest.json", install_manifest(metadata, archive, digest), 0o644)
    bin_dir = root / "bin"
    bin_dir.mkdir(exist_ok=True)
    write_text_atomic(bin_dir / "vellum", sdk_launcher(), 0o755)
    write_text_atomic(bin_dir / "vellum-backend", backend_launcher("vellum_backend.py"), 0o755)
    write_text_atomic(bin_dir / "vellum-import-backend", import_launcher(), 0o755)
    if (root / "vellum_native_backend.py").is_file():
        write_text_atomic(
            bin_dir / "vellum-native-backend",
            backend_launcher("vellum_native_backend.py"),
            0o755,
        )
    if (root / "vellum_web_backend.py").is_file():
        write_text_atomic(
            bin_dir / "vellum-web-backend",
            backend_launcher("vellum_web_backend.py"),
            0o755,
        )


def owned_files(root: Path) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        if not path.is_file() or path.name == ".vellum-install-ownership.json":
            continue
        details = require_single_link_regular(
            path, "installed SDK managed file"
        )
        result.append({
            "path": path.relative_to(root).as_posix(),
            "sha256": sha256_file(path),
            "size": details.st_size,
            "mode": stat.S_IMODE(details.st_mode),
        })
    return result


def owned_directories(root: Path) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        if path.is_symlink():
            raise InstallError(
                f"installed SDK contains an unsafe symlink: "
                f"{path.relative_to(root).as_posix()}"
            )
        if path.is_dir():
            result.append({
                "path": path.relative_to(root).as_posix(),
                "mode": stat.S_IMODE(path.stat().st_mode),
            })
        elif not path.is_file():
            raise InstallError(
                f"installed SDK contains a special entry: "
                f"{path.relative_to(root).as_posix()}"
            )
    return result


def write_ownership(root: Path, install_id: str) -> dict[str, object]:
    receipt = {
        "schema": OWNERSHIP_SCHEMA,
        "install_id": install_id,
        "root_mode": stat.S_IMODE(root.stat().st_mode),
        "directories": owned_directories(root),
        "files": owned_files(root),
    }
    (root / ".vellum-install-ownership.json").write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return receipt


def verify_install_root(
    root: Path,
    *,
    expected_install_id: str | None = None,
) -> dict[str, object]:
    if root.is_symlink() or not root.is_dir():
        raise InstallError(f"installed SDK root is not an immutable directory: {root}")
    receipt_path = root / ".vellum-install-ownership.json"
    if receipt_path.is_symlink():
        raise InstallError(f"installed SDK ownership receipt is unsafe: {root}")
    try:
        require_single_link_regular(
            receipt_path, "installed SDK ownership receipt"
        )
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise InstallError(f"installed SDK has no valid ownership receipt: {root}") from error
    if (
        not isinstance(receipt, dict)
        or set(receipt) != {
            "schema",
            "install_id",
            "root_mode",
            "directories",
            "files",
        }
        or receipt.get("schema") != OWNERSHIP_SCHEMA
        or not isinstance(receipt.get("install_id"), str)
        or not SAFE_INSTALL_ID.fullmatch(receipt["install_id"])
        or receipt["install_id"] != (expected_install_id or root.name)
        or not isinstance(receipt.get("root_mode"), int)
        or isinstance(receipt.get("root_mode"), bool)
        or not 0 <= receipt["root_mode"] <= 0o777
        or stat.S_IMODE(root.stat().st_mode) != receipt["root_mode"]
        or not isinstance(receipt.get("directories"), list)
        or not isinstance(receipt.get("files"), list)
    ):
        raise InstallError(f"installed SDK ownership receipt is incompatible: {root}")
    expected_directories: dict[str, int] = {}
    for row in receipt["directories"]:
        relative = safe_relative_path(row.get("path")) if isinstance(row, dict) else None
        if (
            not isinstance(row, dict)
            or set(row) != {"path", "mode"}
            or relative is None
            or row["path"] in expected_directories
            or not isinstance(row["mode"], int)
            or isinstance(row["mode"], bool)
            or not 0 <= row["mode"] <= 0o777
        ):
            raise InstallError(f"installed SDK directory ownership is malformed: {root}")
        expected_directories[row["path"]] = row["mode"]
    expected: set[str] = set()
    for row in receipt["files"]:
        relative = safe_relative_path(row.get("path")) if isinstance(row, dict) else None
        if (
            not isinstance(row, dict)
            or set(row) != {"path", "sha256", "size", "mode"}
            or relative is None
            or row["path"] in expected
            or not isinstance(row["sha256"], str)
            or not SHA256.fullmatch(row["sha256"])
            or not isinstance(row["size"], int)
            or isinstance(row["size"], bool)
            or row["size"] < 0
            or not isinstance(row["mode"], int)
            or isinstance(row["mode"], bool)
            or row["mode"] not in {0o644, 0o755}
        ):
            raise InstallError(f"installed SDK ownership row is malformed: {root}")
        path = root.joinpath(*relative.parts)
        details = require_single_link_regular(
            path, "installed SDK managed file"
        )
        if (
            details.st_size != row["size"]
            or sha256_file(path) != row["sha256"]
            or stat.S_IMODE(details.st_mode) != row["mode"]
        ):
            raise InstallError(f"installed SDK integrity check failed: {row['path']}")
        expected.add(row["path"])
    actual: set[str] = set()
    actual_directories: dict[str, int] = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise InstallError(f"installed SDK contains an unsafe symlink: {relative}")
        if path.is_dir():
            actual_directories[relative] = stat.S_IMODE(path.stat().st_mode)
        elif path.is_file():
            if path != receipt_path:
                actual.add(relative)
        else:
            raise InstallError(f"installed SDK contains a special entry: {relative}")
    if actual != expected:
        extra = sorted(actual - expected)
        missing = sorted(expected - actual)
        raise InstallError(
            "installed SDK ownership differs"
            + (f"; extra={extra[:3]}" if extra else "")
            + (f"; missing={missing[:3]}" if missing else "")
        )
    if actual_directories != expected_directories:
        actual_names = set(actual_directories)
        expected_names = set(expected_directories)
        extra = sorted(actual_names - expected_names)
        missing = sorted(expected_names - actual_names)
        changed = sorted(
            name
            for name in actual_names & expected_names
            if actual_directories[name] != expected_directories[name]
        )
        raise InstallError(
            "installed SDK directory ownership differs"
            + (f"; extra={extra[:3]}" if extra else "")
            + (f"; missing={missing[:3]}" if missing else "")
            + (f"; mode_changed={changed[:3]}" if changed else "")
        )
    return receipt


def load_install_manifest(root: Path) -> dict[str, object]:
    manifest_path = root / "install-manifest.json"
    if manifest_path.is_symlink():
        raise InstallError(f"installed SDK manifest is unsafe: {root}")
    try:
        require_single_link_regular(
            manifest_path, "installed SDK manifest"
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise InstallError(f"installed SDK has no valid install manifest: {root}") from error
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {
            "schema",
            "verified",
            "artifact",
            "artifact_sha256",
            "framework_version",
            "target",
            "source_commit",
        }
        or manifest.get("schema") != INSTALL_SCHEMA
        or manifest.get("verified") is not True
        or not isinstance(manifest.get("artifact"), str)
        or Path(manifest["artifact"]).name != manifest["artifact"]
        or not SHA256.fullmatch(str(manifest.get("artifact_sha256", "")))
        or not SAFE_ID.fullmatch(str(manifest.get("framework_version", "")))
        or not SAFE_ID.fullmatch(str(manifest.get("target", "")))
        or not COMMIT.fullmatch(str(manifest.get("source_commit", "")))
        or root.name != (
            f"{manifest['framework_version']}-{manifest['target']}-"
            f"{manifest['artifact_sha256']}"
        )
    ):
        raise InstallError(f"installed SDK manifest is incompatible: {root}")
    return manifest


def installer_paths(prefix: Path) -> dict[str, Path]:
    return {
        "active": prefix / "lib/vellum",
        "cache": prefix / "lib/vellum-cache",
        "installs": prefix / "lib/vellum-installs",
        "launcher": prefix / "bin/vellum",
        "state": prefix / "lib/vellum-installer-state.json",
    }


def validate_prefix(prefix: Path) -> Path:
    resolved = prefix.expanduser().resolve()
    if (
        str(resolved) in {"/", ".", ""}
        or resolved == Path.home().resolve()
        or len(resolved.parts) < 3
    ):
        raise InstallError(f"refusing unsafe install prefix: {prefix}")
    for managed_path in (
        resolved / "bin",
        resolved / "lib",
        resolved / "lib/vellum-cache",
        resolved / "lib/vellum-installs",
    ):
        if managed_path.is_symlink():
            raise InstallError(
                f"refusing symlinked installer storage: {managed_path}"
            )
    return resolved


def managed_launcher(path: Path) -> bool:
    try:
        details = path.lstat()
        return (
            stat.S_ISREG(details.st_mode)
            and details.st_nlink == 1
            and path.read_text(encoding="utf-8") == prefix_launcher()
        )
    except OSError:
        return False


def activation_presence(paths: dict[str, Path]) -> tuple[bool, bool, bool]:
    active = paths["active"]
    launcher = paths["launcher"]
    state = paths["state"]
    return (
        active.is_symlink() or active.exists(),
        launcher.is_symlink() or launcher.exists(),
        state.is_symlink() or state.exists(),
    )


def verify_installer_state(
    state_path: Path,
    *,
    active_root: Path,
    install_id: str,
    launcher: Path,
) -> dict[str, object]:
    if state_path.is_symlink() or not state_path.is_file():
        raise InstallError("Vellum installer state is missing or unsafe")
    try:
        require_single_link_regular(
            state_path, "Vellum installer state"
        )
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise InstallError("Vellum installer state is invalid") from error
    if (
        not isinstance(state, dict)
        or set(state) != {
            "schema",
            "active_install_id",
            "active_install",
            "launcher_sha256",
        }
        or state.get("schema") != STATE_SCHEMA
        or state.get("active_install_id") != install_id
        or state.get("active_install") != str(active_root)
        or state.get("launcher_sha256") != sha256_file(launcher)
    ):
        raise InstallError("Vellum installer state does not match the active SDK")
    return state


def restore_file(path: Path, content: bytes | None, mode: int | None) -> None:
    if content is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.rollback")
    temporary.write_bytes(content)
    temporary.chmod(mode if mode is not None else 0o644)
    os.replace(temporary, path)


def restore_active_link(active: Path, previous_target: str | None) -> None:
    if previous_target is None:
        active.unlink(missing_ok=True)
        return
    temporary = active.with_name(f".vellum-active-{uuid.uuid4().hex}.rollback")
    temporary.symlink_to(previous_target)
    os.replace(temporary, active)


def activate(prefix: Path, install_root: Path, install_id: str) -> None:
    paths = installer_paths(prefix)
    active = paths["active"]
    presence = activation_presence(paths)
    if any(presence):
        if not all(presence):
            raise InstallError(
                "refusing to replace incomplete or unmanaged installer state"
            )
        verify_installed(prefix)
    if active.exists() and not active.is_symlink():
        raise InstallError(
            f"legacy mutable SDK exists at {active}; move it aside before transactional install"
        )
    launcher = paths["launcher"]
    if launcher.exists() and not managed_launcher(launcher):
        raise InstallError(f"refusing to replace unmanaged launcher: {launcher}")
    state_path = paths["state"]
    if state_path.exists() and not state_path.is_file():
        raise InstallError(f"refusing to replace invalid installer state: {state_path}")
    previous_target = os.readlink(active) if active.is_symlink() else None
    previous_launcher = launcher.read_bytes() if launcher.is_file() else None
    previous_launcher_mode = stat.S_IMODE(launcher.stat().st_mode) if launcher.is_file() else None
    previous_state = state_path.read_bytes() if state_path.is_file() else None
    previous_state_mode = stat.S_IMODE(state_path.stat().st_mode) if state_path.is_file() else None
    relative_target = Path("vellum-installs") / install_id
    active.parent.mkdir(parents=True, exist_ok=True)
    temporary_link = active.with_name(f".vellum-active-{uuid.uuid4().hex}")
    temporary_link.symlink_to(relative_target)
    state = {
        "schema": STATE_SCHEMA,
        "active_install_id": install_id,
        "active_install": str(install_root),
        "launcher_sha256": None,
    }
    try:
        write_text_atomic(launcher, prefix_launcher(), 0o755)
        state["launcher_sha256"] = sha256_file(launcher)
        os.replace(temporary_link, active)
        write_text_atomic(
            state_path,
            json.dumps(state, indent=2, sort_keys=True) + "\n",
        )
        if os.environ.get("VELLUM_INSTALL_FAIL_AFTER_ACTIVATE") == "1":
            raise InstallError("injected failure after activation")
        verify_installed(prefix)
    except Exception:
        temporary_link.unlink(missing_ok=True)
        restore_active_link(active, previous_target)
        restore_file(launcher, previous_launcher, previous_launcher_mode)
        restore_file(state_path, previous_state, previous_state_mode)
        raise


def cache_archive(prefix: Path, archive: Path, digest: str) -> Path:
    cache_root = installer_paths(prefix)["cache"]
    digest_root = cache_root / digest
    if digest_root.is_symlink():
        raise InstallError(f"verified archive cache path is a symlink: {digest_root}")
    digest_root.mkdir(parents=True, exist_ok=True)
    if digest_root.is_symlink() or not digest_root.is_dir():
        raise InstallError(f"verified archive cache path is unsafe: {digest_root}")
    destination = digest_root / archive.name
    if destination.is_symlink():
        raise InstallError(f"verified archive cache entry is a symlink: {destination}")
    if destination.is_file():
        require_single_link_regular(
            destination, "verified archive cache entry"
        )
        if sha256_file(destination) != digest:
            raise InstallError(f"verified archive cache is corrupt: {destination}")
        return destination
    if destination.exists():
        raise InstallError(
            f"verified archive cache entry is unsafe: {destination}"
        )
    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    shutil.copy2(archive, temporary)
    require_single_link_regular(
        temporary, "staged verified archive cache entry"
    )
    if sha256_file(temporary) != digest:
        temporary.unlink(missing_ok=True)
        raise InstallError("verified archive changed while entering cache")
    os.replace(temporary, destination)
    require_single_link_regular(
        destination, "verified archive cache entry"
    )
    return destination


def require_expected_release(
    verification: dict[str, object],
    expected_version: str | None,
    expected_target: str | None,
) -> None:
    if expected_version is not None and verification["framework_version"] != expected_version:
        raise InstallError(
            "release asset framework version does not match the requested version"
        )
    if expected_target is not None and verification["target"] != expected_target:
        raise InstallError(
            "release asset target does not match the requested target"
        )


def verify_release_archive(
    archive: Path,
    checksums: Path,
    *,
    expected_version: str | None = None,
    expected_target: str | None = None,
) -> dict[str, object]:
    """Verify an archive as install() would, without a prefix or its lock."""

    verification = verify_archive_contract(archive, checksums)
    require_expected_release(verification, expected_version, expected_target)
    return {**verification, "status": "verified"}


def rename_new(source: Path, target: Path) -> None:
    """Rename source to target in one step that raises FileExistsError if target exists.

    os.rename does that on Windows. Elsewhere it replaces an empty folder, so the
    system's own no-replace rename is used, and without one nothing is renamed.
    """

    if os.name == "nt":
        os.rename(source, target)
        return
    library = ctypes.CDLL(None, use_errno=True)
    names = os.fsencode(source), os.fsencode(target)
    here = ctypes.c_int(-2 if sys.platform == "darwin" else -100)  # AT_FDCWD
    name, no_replace = ("renameatx_np", 4) if sys.platform == "darwin" else ("renameat2", 1)
    rename = getattr(library, name, None)
    if rename is None:
        raise InstallError("this system has no rename that refuses an existing folder")
    if rename(here, ctypes.c_char_p(names[0]), here, ctypes.c_char_p(names[1]), ctypes.c_uint(no_replace)) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(source), None, str(target))


def unpack(
    archive: Path,
    checksums: Path,
    directory: Path,
    *,
    expected_version: str | None = None,
    expected_target: str | None = None,
) -> dict[str, object]:
    """Verify an archive and unpack it into a new folder named after its version.

    This needs neither fcntl nor symlinks, so it is how an SDK is installed on
    Windows. Nothing is activated, and an existing folder is never changed.
    """

    directory = directory.expanduser().resolve()
    verification = verify_release_archive(
        archive, checksums, expected_version=expected_version, expected_target=expected_target)
    final = directory / f"vellum-sdk-{verification['framework_version']}-{verification['target']}"
    refusal = f"{final} already exists; remove it or choose another directory"
    if os.path.lexists(final):
        raise InstallError(refusal)
    directory.mkdir(parents=True, exist_ok=True)
    # A short name: Windows limits the length of a path.
    staging = directory / f".unpack-{uuid.uuid4().hex[:8]}"
    staging.mkdir()
    try:
        extract_archive(archive, staging, verification["sha256"])
        (staging / "install-manifest.json").write_text(
            install_manifest(verification, archive, verification["sha256"]), encoding="utf-8")
        try:
            rename_new(staging, final)
        except FileExistsError as error:
            raise InstallError(refusal) from error
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return {
        "schema": "vellum.unpack-result.v1",
        "status": "unpacked",
        "artifact": verification["artifact"],
        "artifact_sha256": verification["sha256"],
        "framework_version": verification["framework_version"],
        "target": verification["target"],
        "directory": str(final),
    }


def install(
    archive: Path,
    checksums: Path,
    prefix: Path,
    *,
    expected_version: str | None = None,
    expected_target: str | None = None,
) -> dict[str, object]:
    prefix = validate_prefix(prefix)
    verification = verify_archive_contract(archive, checksums)
    actual = verification["sha256"]
    cached = cache_archive(prefix, archive, actual)
    require_expected_release(verification, expected_version, expected_target)
    framework_version = verification["framework_version"]
    target = verification["target"]
    install_id = (
        f"{framework_version}-{target}-{actual}"
    )
    paths = installer_paths(prefix)
    final = paths["installs"] / install_id
    if final.is_symlink():
        raise InstallError(f"immutable install path is an unsafe symlink: {final}")
    if final.exists():
        receipt = verify_install_root(final)
        manifest = load_install_manifest(final)
        if (
            manifest.get("artifact") != archive.name
            or manifest.get("artifact_sha256") != actual
            or receipt["install_id"] != install_id
        ):
            raise InstallError("existing immutable install has the wrong artifact identity")
        status = "already_installed"
    else:
        paths["installs"].mkdir(parents=True, exist_ok=True)
        staging = paths["installs"] / f".staging-{install_id}-{uuid.uuid4().hex}"
        staging.mkdir()
        try:
            extracted_metadata = extract_archive(cached, staging, actual)
            prepare_install_root(staging, extracted_metadata, archive, actual)
            probe = subprocess.run(
                [str(staging / "bin/vellum"), "--version"],
                text=True,
                capture_output=True,
                check=False,
                env=artifact_probe_environment(VELLUM_SDK_ROOT=str(staging)),
            )
            if probe.returncode != 0:
                raise InstallError(
                    "staged Vellum CLI self-test failed: "
                    + (probe.stderr.strip() or probe.stdout.strip())
                )
            write_ownership(staging, install_id)
            verify_install_root(staging, expected_install_id=install_id)
            os.replace(staging, final)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        status = "installed"
    presence = activation_presence(paths)
    if status == "already_installed" and all(presence):
        active_verification = verify_installed(prefix)
        if (
            active_verification["install_id"] == install_id
            and paths["active"].resolve() == final.resolve()
        ):
            return {
                "schema": "vellum.install-result.v1",
                "status": status,
                "artifact_sha256": actual,
                "install_id": install_id,
                "active": str(final),
            }
    if os.environ.get("VELLUM_INSTALL_FAIL_BEFORE_ACTIVATE") == "1":
        raise InstallError("injected failure before activation")
    activate(prefix, final, install_id)
    return {
        "schema": "vellum.install-result.v1",
        "status": status,
        "artifact_sha256": actual,
        "install_id": install_id,
        "active": str(final),
    }


def verify_installed(prefix: Path) -> dict[str, object]:
    prefix = validate_prefix(prefix)
    paths = installer_paths(prefix)
    active = paths["active"]
    if not active.is_symlink():
        raise InstallError(f"Vellum has no transactional active install at {active}")
    if active.lstat().st_nlink != 1:
        raise InstallError("active Vellum pointer has unexpected hard links")
    resolved = active.resolve()
    try:
        resolved.relative_to(paths["installs"].resolve())
    except ValueError as error:
        raise InstallError("active Vellum pointer escapes immutable install storage") from error
    if resolved.parent != paths["installs"].resolve():
        raise InstallError("active Vellum pointer is not a direct immutable install")
    receipt = verify_install_root(resolved)
    manifest = load_install_manifest(resolved)
    cached = (
        paths["cache"]
        / manifest["artifact_sha256"]
        / manifest["artifact"]
    )
    require_single_link_regular(cached, "verified archive cache entry")
    if sha256_file(cached) != manifest["artifact_sha256"]:
        raise InstallError(f"verified archive cache is corrupt: {cached}")
    launcher = paths["launcher"]
    if not managed_launcher(launcher):
        raise InstallError("active Vellum launcher is missing or unmanaged")
    verify_installer_state(
        paths["state"],
        active_root=resolved,
        install_id=receipt["install_id"],
        launcher=launcher,
    )
    completed = subprocess.run(
        [str(launcher), "--version"],
        text=True,
        capture_output=True,
        check=False,
        env=artifact_probe_environment(),
    )
    if completed.returncode != 0:
        raise InstallError("active Vellum CLI self-test failed")
    return {
        "schema": "vellum.install-verification.v1",
        "status": "verified",
        "install_id": receipt["install_id"],
        "active": str(resolved),
    }


def remove_empty_parents(path: Path, stop: Path) -> None:
    current = path
    while current != stop and current.exists():
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def uninstall(prefix: Path) -> dict[str, object]:
    prefix = validate_prefix(prefix)
    paths = installer_paths(prefix)
    removed: list[str] = []
    active = paths["active"]
    launcher = paths["launcher"]
    if launcher.exists():
        if not managed_launcher(launcher):
            raise InstallError(f"refusing to remove unmanaged launcher: {launcher}")
    elif launcher.is_symlink():
        raise InstallError(f"refusing to remove unsafe launcher symlink: {launcher}")
    verified_installs: list[
        tuple[Path, dict[str, object], dict[str, object]]
    ] = []
    installs = paths["installs"]
    if installs.is_dir():
        for install_root in sorted(installs.iterdir()):
            if install_root.is_symlink():
                raise InstallError(
                    f"refusing to follow install-root symlink: {install_root}"
                )
            if not install_root.is_dir() or install_root.name.startswith(".staging-"):
                continue
            receipt_path = install_root / ".vellum-install-ownership.json"
            if not receipt_path.is_file():
                if any(install_root.iterdir()):
                    raise InstallError(
                        f"refusing to remove install without ownership receipt: {install_root}"
                    )
                continue
            receipt = verify_install_root(install_root)
            verified_installs.append(
                (install_root, receipt, load_install_manifest(install_root))
            )
    presence = activation_presence(paths)
    if any(presence):
        if not all(presence):
            raise InstallError(
                "refusing to remove incomplete or unmanaged installer state"
            )
        verify_installed(prefix)
    cache = paths["cache"]
    owned_cache_entries = {
        (manifest["artifact_sha256"], manifest["artifact"])
        for _root, _receipt, manifest in verified_installs
    }
    owned_cache_paths: list[Path] = []
    for digest, artifact in sorted(owned_cache_entries):
        cached = cache / digest / artifact
        require_single_link_regular(
            cached, "verified archive cache entry"
        )
        if sha256_file(cached) != digest:
            raise InstallError(f"verified archive cache is corrupt: {cached}")
        owned_cache_paths.append(cached)
    if active.is_symlink():
        active.unlink()
        removed.append(str(active))
    elif active.exists():
        raise InstallError(f"refusing to remove non-transactional SDK: {active}")
    if launcher.exists():
        launcher.unlink()
        removed.append(str(launcher))
    if all(presence):
        paths["state"].unlink()
    if installs.is_dir():
        for install_root, receipt, _manifest in verified_installs:
            receipt_path = install_root / ".vellum-install-ownership.json"
            for row in reversed(receipt["files"]):
                path = install_root / row["path"]
                path.unlink()
            receipt_path.unlink()
            for relative in sorted(
                receipt["directories"],
                key=lambda row: len(PurePosixPath(row["path"]).parts),
                reverse=True,
            ):
                install_root.joinpath(
                    *PurePosixPath(relative["path"]).parts
                ).rmdir()
            install_root.rmdir()
            removed.append(str(install_root))
        remove_empty_parents(installs, prefix / "lib")
    if cache.is_dir():
        for cached in owned_cache_paths:
            cached.unlink()
            remove_empty_parents(cached.parent, cache)
        remove_empty_parents(cache, prefix / "lib")
    remove_empty_parents(prefix / "bin", prefix)
    remove_empty_parents(prefix / "lib", prefix)
    return {
        "schema": "vellum.uninstall-result.v1",
        "status": "uninstalled" if removed else "already_absent",
        "removed": removed,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    install_parser = subparsers.add_parser("install")
    install_parser.add_argument("--archive", type=Path, required=True)
    install_parser.add_argument("--checksums", type=Path, required=True)
    install_parser.add_argument("--prefix", type=Path, required=True)
    install_parser.add_argument("--expected-version")
    install_parser.add_argument("--expected-target")
    # Verification alone touches no prefix, so it also runs where the
    # installer cannot activate an SDK (Windows).
    verify_parser = subparsers.add_parser("verify-archive")
    verify_parser.add_argument("--archive", type=Path, required=True)
    verify_parser.add_argument("--checksums", type=Path, required=True)
    verify_parser.add_argument("--expected-version")
    verify_parser.add_argument("--expected-target")
    unpack_parser = subparsers.add_parser("unpack")
    unpack_parser.add_argument("--archive", type=Path, required=True)
    unpack_parser.add_argument("--checksums", type=Path, required=True)
    unpack_parser.add_argument("--directory", type=Path, required=True)
    unpack_parser.add_argument("--expected-version")
    unpack_parser.add_argument("--expected-target")
    for name in ("verify-installed", "uninstall"):
        child = subparsers.add_parser(name)
        child.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        if args.command == "verify-archive":
            result = verify_release_archive(
                args.archive.resolve(),
                args.checksums.resolve(),
                expected_version=args.expected_version,
                expected_target=args.expected_target,
            )
            print(json.dumps(result, sort_keys=True, separators=(",", ":"))
                  if args.json else f"Verified {result['artifact']} for {result['target']}")
            return 0
        if args.command == "unpack":
            result = unpack(
                args.archive.resolve(),
                args.checksums.resolve(),
                args.directory,
                expected_version=args.expected_version,
                expected_target=args.expected_target,
            )
            print(json.dumps(result, sort_keys=True, separators=(",", ":"))
                  if args.json else f"Unpacked {result['artifact']} to {result['directory']}")
            return 0
        prefix = validate_prefix(args.prefix)
        with prefix_lock(prefix):
            if (prefix / ".vellum-local-installing").exists():
                raise InstallError(
                    "a local-development install is using this prefix"
                )
            if args.command == "install":
                result = install(
                    args.archive.resolve(),
                    args.checksums.resolve(),
                    prefix,
                    expected_version=args.expected_version,
                    expected_target=args.expected_target,
                )
            elif args.command == "verify-installed":
                result = verify_installed(prefix)
            else:
                result = uninstall(prefix)
    except (InstallError, OSError, json.JSONDecodeError) as error:
        print(f"vellum-install: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    else:
        print(f"Vellum installer: {result['status']}")
        if "active" in result:
            print(f"Active SDK: {result['active']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
