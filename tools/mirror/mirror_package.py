#!/usr/bin/env python3
"""Plan the Vellum package build of the landed mirror (Decision 0010).

The newest landed export receipt names the mirrored units, their closure
manifests and every mirrored blob. This tool turns that record into a CMake
build plan and refuses to plan anything it cannot prove:

- every file under ``mirror/`` must be exactly a blob the receipt lists, and
  every listed blob must be present (identity with the landed mirror);
- each closure manifest must hash to the digest the receipt records;
- every pinned external input the closures name is fetched at its recorded
  commit, and every file the closures list from it must hash to the recorded
  digest, so a moved tag or a forked upstream cannot slip in;
- every generated input the build needs is produced here or by its mirrored
  producer, and must hash to the closure's recorded digest.

A closure names the Skia/Dawn archive it was exported against. When Vellum
locks a different archive, the closure is accepted only by content: the new
archive must be the one Vellum's records attest and declare release eligible,
built from the closure's Skia commit and its archive's recorded Dawn commit
(both records naming the same Skia and Dawn commits), every other file under
an emitted Skia include directory must be a pinned library or a recorded
file, its whole header tree must equal both the lock's recorded tree
and the tree recorded for the closure's own archive in
``tools/mirror/closure_renderer_headers.json``, and every file the closure pins
must be present with an identical digest. The plan records each closure
accepted that way. Decision 0016 states the rule.

Once the units are transferred to ``framework/`` the file set is the transfer
record's, minus the removals and plus the additions of the ports ledger
(``tools/mirror/framework_ports.py``). A ledger-added source is compiled into
the target its row names, a closure source the ledger removed is left out, and
the JavaScript preludes are generated from the framework's own sources: they
are held to the closure digest only while every input is still the
transferred blob, and to a repeatable result always.

The closures describe the mirrored targets, but not how third-party link
targets are built. ``DEPENDENCIES`` below is the Vellum-owned recipe for each
pinned dependency a closure names; a closure dependency or link target with no
recipe is refused rather than guessed.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.append(str(Path(__file__).resolve().parent))
import source_compile_options  # noqa: E402
import framework_ports  # noqa: E402
import gpu_surface_guard  # noqa: E402
import platform_closures  # noqa: E402


def write_utf8_lf(path: Path, text: str) -> None:
    """Write UTF-8 text with explicit LF endings on Python 3.9."""
    path.write_bytes(text.encode("utf-8"))


RECEIPT_SCHEMA = "pulp.vellum.export-receipt.v2"
CLOSURE_SCHEMA = "pulp.vellum.closure.v1"
INDEX_SCHEMA = "vellum.mirror-receipt-index.v1"
PLAN_SCHEMA = "vellum.mirror-build-plan.v1"
INDEX_PATH = "provenance/mirror/receipts/index.json"
MIRROR_DIR = "mirror"
# Decision 0010 option (a), M2 8b: the renamed units live in framework/, with
# the export's layout below it and every include/pulp/ renamed include/vellum/.
# The transfer record lists them; closures and receipts keep Pulp's paths, so
# each path is mapped through the rename when it is read.
FRAMEWORK_DIR = "framework"
FRAMEWORK_TRANSFER = "provenance/framework/transfer.json"


def is_finder_metadata(path: Path) -> bool:
    """A macOS Finder file (.DS_Store, AppleDouble ._*); only an untracked one is outside the file set."""
    return path.name == ".DS_Store" or path.name.startswith("._")


def tracked_paths(repo: Path) -> set[str]:
    """Paths git tracks under repo; empty when repo is not a git checkout."""
    done = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=False)
    if done.returncode:
        return set()
    return set(done.stdout.decode("utf-8", errors="surrogateescape").split("\0"))


def transferred(repo: Path) -> bool:
    """Whether the units were transferred to framework/; a half-transferred checkout is refused.

    framework/ and its transfer record exist together or not at all, and
    mirror/ is gone once they exist (verify_extraction.framework_transfer_state
    holds the same rule in the provenance lanes).
    """
    has_framework = (repo / FRAMEWORK_DIR).is_dir()
    has_record = (repo / FRAMEWORK_TRANSFER).is_file()
    if has_framework != has_record:
        raise PlanError(f"{FRAMEWORK_DIR}/ and {FRAMEWORK_TRANSFER} must exist together")
    if has_framework and (repo / MIRROR_DIR).exists():
        raise PlanError(f"{MIRROR_DIR}/ and {FRAMEWORK_DIR}/ both exist")
    return has_framework


def renamed_path(relative: str) -> str:
    parts = relative.split("/")
    for i in range(len(parts) - 1):
        if parts[i] == "include" and parts[i + 1] == "pulp":
            parts[i + 1] = "vellum"
    return "/".join(parts)


# Pulp paths moved since the transfer, mapped back to where framework/ keeps
# them. The ports-ledger proof (tools/provenance/verify_extraction.py) reads the
# same table, so a ported row's framework path agrees with the mirror's.
PULP_RELOCATIONS = framework_ports.PULP_RELOCATIONS
relocated = framework_ports.relocated


def mirrored(repo: Path, relative: str, *, confined: bool = False) -> Path:
    """Where a Pulp-relative exported path lives in this checkout."""
    if confined and not platform_closures.safe_relative_path(relative):
        raise PlanError(f"closure source {relative!r} is not a safe relative path")
    root = repo / (FRAMEWORK_DIR if transferred(repo) else MIRROR_DIR)
    candidate = root / (renamed_path(relocated(relative)) if transferred(repo) else relative)
    if confined and not platform_closures.contained_under(root, candidate):
        raise PlanError(f"closure source {relative!r} escapes the landed mirror")
    return candidate


def inverse_renamed(data: bytes) -> bytes:
    """The rename's tool-free inverse (tools/mirror/verify_mirror_rename_identity.py).

    A generated input produced from the renamed sources is checked against the
    closure's digest of Pulp's bytes through it.
    """
    if not hasattr(inverse_renamed, "_impl"):
        spec = importlib.util.spec_from_file_location(
            "verify_mirror_rename_identity", Path(__file__).with_name("verify_mirror_rename_identity.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        inverse_renamed._impl = module.inverse_bytes
    return inverse_renamed._impl(data, "pulp", "vellum", "VellumMirror")


def generated_matches(repo: Path, data: bytes, digest: str) -> bool:
    """A generated input equals the closure's recorded digest, through the rename once transferred."""
    if transferred(repo):
        data = inverse_renamed(data)
    return sha256_bytes(data) == digest
SOURCE_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".m", ".mm"}

# Build switches a closure defines under a Pulp name, with the Vellum spelling
# each is also defined as. A framework file ported with its macros respelled
# tests the Vellum name; defining both from the same closure entry keeps that
# file compiled exactly where Pulp's copy would be, instead of silently
# preprocessed away. test_definition_respellings.py fails when framework/
# tests a VELLUM_* macro that nothing defines.
DEFINITION_RESPELLINGS = {
    "PULP_GPU_RUNTIME": "VELLUM_GPU_RUNTIME",
    "PULP_HAS_DAWN": "VELLUM_HAS_DAWN",
    "PULP_HAS_SKIA": "VELLUM_HAS_SKIA",
    "PULP_HAS_WEBGPU": "VELLUM_HAS_WEBGPU",
    "PULP_DAWN_PROCS_HOST_OWNED": "VELLUM_DAWN_PROCS_HOST_OWNED",
    "PULP_VIEW_HAS_GPU_CAPTURE": "VELLUM_VIEW_HAS_GPU_CAPTURE",
}


# VELLUM_* switches a ported file tests that no Vellum build defines, each with
# its reason. Every one is an option that is OFF or absent in every recorded
# closure, so code under it is compiled out exactly as in Pulp's own build.
# test_definition_respellings.py accepts these as undefined and fails if any
# record turns one on. Adding a name needs a lead ruling.
NEVER_DEFINED_SWITCHES = {
    "VELLUM_BENCHMARK": "Pulp's PULP_BENCHMARK option: tooling-only perf counters, OFF in every record.",
}


# Switches a Vellum build sets itself, whatever value the closure recorded. The
# records describe Pulp's development build; an SDK is built for release.
RELEASE_DEFINITIONS = {
    "PULP_BRIDGE_EXEC_ENABLED": "0",
}


def with_respelled_definitions(definitions) -> list[str]:
    """The definitions with RELEASE_DEFINITIONS' values, plus each DEFINITION_RESPELLINGS spelling, same value."""
    result = set()
    for definition in definitions:
        name, separator, value = definition.partition("=")
        if name in RELEASE_DEFINITIONS:
            definition = f"{name}={RELEASE_DEFINITIONS[name]}"
        result.add(definition)
        if name in DEFINITION_RESPELLINGS:
            result.add(DEFINITION_RESPELLINGS[name] + separator + value)
    return sorted(result)
SHA40 = re.compile(r"(?:[0-9a-f]{64}|[0-9a-f]{40})\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
# A Visual Studio generator adds this utility target as a dependency of every
# target it builds, so a platform record exported on Windows names it in each
# target's link list. It builds nothing and is not part of the mirror.
GENERATOR_UTILITY_TARGETS = frozenset({"ZERO_CHECK"})

BUILD_TIMESTAMP_PLACEHOLDER = "<build-timestamp>"

# Vellum-owned build recipes for the pinned dependencies a closure may name.
# `kind`:
#   cmake   - add_subdirectory() the fetched tree with `options`; it provides
#             the closure link targets listed in `provides`.
#   headers - header-only; nothing is linked.
#   sources - the closure lists compilable files from this tree as inputs of a
#             mirrored target; they are compiled into the target whose include
#             directories name the dependency.
#   archive - the pinned Skia/Dawn release archive Vellum already locks in
#             cmake/VellumSkiaDawn.cmake (identified by its asset digest).
#   in-tree - a project in this repository that Vellum's own build already
#             adds before the mirror, so nothing is fetched or built twice:
#             the mirror links the targets in `provides` directly. The
#             closure's pin must be a commit of this repository, an ancestor
#             of HEAD, whose `abi_tree` equals HEAD's, so the mirror compiles
#             exactly the interface Pulp exported against.
# `patches` names Vellum transformations applied after checkout. Each is
# proved only by the closure: the patched bytes must hash to the recorded
# digest, so a patch that drifts from the export fails the plan.
# `post_patches` names Vellum-only fixes that Pulp does not carry. They are
# applied after the closure digests are checked, so the digests keep proving
# the Pulp-equivalent bytes, and a reused checkout is restored first so the
# check never sees them.
DEPENDENCIES: dict[str, dict[str, Any]] = {
    "highway": {
        "kind": "cmake",
        "sources": ["https://github.com/google/highway.git"],
        "provides": ["hwy"],
        "options": {
            "HWY_ENABLE_EXAMPLES": "OFF",
            "HWY_ENABLE_TESTS": "OFF",
            "HWY_ENABLE_INSTALL": "OFF",
            "HWY_ENABLE_CONTRIB": "OFF",
            "BUILD_TESTING": "OFF",
        },
    },
    "mbed-tls": {
        "kind": "cmake",
        "sources": ["https://github.com/Mbed-TLS/mbedtls.git"],
        "submodules": True,
        "provides": ["mbedtls", "mbedx509", "mbedcrypto", "everest", "p256m"],
        "options": {
            "ENABLE_PROGRAMS": "OFF",
            "ENABLE_TESTING": "OFF",
            "MBEDTLS_FATAL_WARNINGS": "OFF",
            "DISABLE_PACKAGE_CONFIG_AND_INSTALL": "ON",
        },
    },
    "sheenbidi": {
        "kind": "cmake",
        "sources": ["https://github.com/Tehreer/SheenBidi.git"],
        "provides": ["SheenBidi"],
        "options": {
            "SB_CONFIG_UNITY": "ON",
            "BUILD_GENERATOR": "OFF",
            "BUILD_TESTING": "OFF",
        },
    },
    "choc": {
        "kind": "headers",
        "sources": ["https://github.com/danielraffel/choc.git"],
        "patches": ["v8-compatibility", "json-positive-exponent", "file-watcher-lifetime"],
        "post_patches": ["v8-module-resolution", "v8-callback-data", "json-input-bounds"],
    },
    "brotli": {"kind": "sources", "sources": ["https://github.com/google/brotli.git"]},
    "woff2": {"kind": "sources", "sources": ["https://github.com/google/woff2.git"]},
    "skia": {"kind": "archive", "sources": ["https://skia.googlesource.com/skia.git"]},
    # Vellum initialises only SDL's video subsystem. The audio, camera,
    # joystick, haptic and HIDAPI subsystems stay out of the image: the
    # provider is a shared library, so nothing dead-strips them, and their
    # CoreAudio HAL, AVCapture and IOHIDManager imports are what macOS privacy
    # prompts key on (any HAL query draws a Microphone check).
    "sdl3": {"kind": "cmake", "sources": ["https://github.com/libsdl-org/SDL.git"], "provides": ["SDL3-static"],
             "options": {"SDL_SHARED": "OFF", "SDL_STATIC": "ON", "SDL_TEST": "OFF", "CMAKE_DISABLE_PRECOMPILE_HEADERS": "ON",
                         "SDL_AUDIO": "OFF", "SDL_CAMERA": "OFF", "SDL_JOYSTICK": "OFF", "SDL_HAPTIC": "OFF", "SDL_HIDAPI": "OFF"}},
    # Yoga's project defaults compile with -fno-rtti, which gives yogacore its
    # own hidden copy of std::exception's typeinfo; a catch elsewhere in the
    # image can then miss an exception thrown through it. Pulp re-enables RTTI
    # on yogacore (PulpDependencies.cmake), and the mirror build does the same.
    "yoga": {"kind": "cmake", "sources": ["https://github.com/facebook/yoga.git"], "source_subdir": "yoga", "provides": ["yogacore"], "options": {},
             "cxx_options": ["-frtti"]},
    # Pulp's device layer forwards to gpu-runtime, which lives in this
    # repository. A second, fetched copy would put two Dawn proc tables and two
    # device coordinators in one image, so the mirror links Vellum's own build.
    # The pin is bound through `abi_tree`, the public headers, not the whole
    # subtree: the mirror compiles only against that interface, and Vellum owns
    # gpu-runtime, so an implementation, test or build change here must not
    # wait on Pulp re-pinning. A header change does, because the mirror would
    # otherwise compile against an interface Pulp never exported against.
    #
    # The interface is also configuration: GPU_RUNTIME_* definitions change
    # what those headers declare (GPU_RUNTIME_BENCHMARK changes the GpuCompute
    # vtable). Every mirrored target that links gpu-runtime must have been
    # exported with exactly the GPU_RUNTIME_* definitions the in-tree targets
    # carry in their INTERFACE_COMPILE_DEFINITIONS (VellumMirror.cmake passes
    # them in), and it compiles against `interface_target` so they apply.
    # Accepted residual: compile options that also change the ABI (RTTI,
    # exceptions, the libc++ ABI namespace) are not compared. Both builds use
    # the toolchain and flags Vellum's root project sets for every target.
    #
    # The static links may only reach the one Skia/Dawn provider image: a
    # unit that does not route into vellum-skia-dawn-provider would link its
    # own static copy, a second coordinator and Dawn proc table in one process.
    #
    # Headers reach far more targets than the links do. Pulp's pulp-platform
    # carries the header-only interface target in its link interface, and the
    # CMake file API reports an INTERFACE library to its consumers only as an
    # include directory, never as a link dependency. So a target that compiles
    # with gpu-runtime's include directory (`build_include_dirs` names the
    # FetchContent spelling the closures record) is bound like a linking one:
    # it compiles against `interface_target` and is held to the GPU_RUNTIME_*
    # comparison. The header-only use carries no objects, so it needs no
    # provider routing.
    "vellum-gpu-runtime": {
        "kind": "in-tree",
        "subtree": "gpu-runtime",
        "abi_tree": "gpu-runtime/include",
        "abi_definition_prefix": "GPU_RUNTIME_",
        "interface_target": "VellumGpuRuntime::DeviceApi",
        "sources": ["https://github.com/Generous-Corp/vellum.git", "https://github.com/Generous-Corp/vellum"],
        "provides": ["gpu-runtime-bootstrap", "gpu-runtime-device", "gpu-runtime-skia-log-bridge"],
        "build_include_dirs": {"@build/_deps/vellum_gpu_runtime-src/gpu-runtime/include": "gpu-runtime/include"},
    },
    "yaml-cpp": {"kind": "cmake", "sources": ["https://github.com/jbeder/yaml-cpp.git"], "provides": ["yaml-cpp"], "options": {"YAML_CPP_BUILD_TESTS": "OFF", "YAML_CPP_BUILD_TOOLS": "OFF", "YAML_CPP_BUILD_CONTRIB": "OFF", "YAML_BUILD_SHARED_LIBS": "OFF", "YAML_CPP_INSTALL": "OFF", "CMAKE_POLICY_VERSION_MINIMUM": "3.5"}},
}

# The build-tree include directories a closure may name, by the generated
# inputs they hold. Anything else under @build/ is refused.
BUILD_INCLUDE_DIRS = {
    "@build/_deps/pulp-mutable-choc-src": "choc",
    "@build/core/runtime/generated/Release": "build-info",
    "@build/core/canvas": "binary-data",
    "@build/core/view": "preludes",
    "@build/_deps/sdl3-build/include-revision": "sdl3-generated",
}
BUILD_INFO_PATH = re.compile(
    r"@build/core/runtime/generated/(?P<config>[^/]+)/pulp/runtime/build_info\.hpp\Z"
)
BINARY_DATA_PATH = re.compile(
    r"@build/core/canvas/(?P<target>[A-Za-z0-9-]+?)_data(?:_(?P<var>[A-Za-z0-9_]+)\.cpp|\.hpp)\Z"
)
PRELUDE_PATH = re.compile(r"@build/core/view/web_compat_preludes_gen\.(?P<suffix>hpp|cpp)\Z")
# Values the build-info template needs that the receipt does not record. Each
# is proved by the closure's digest of the rendered header, so a wrong value
# fails the plan instead of shipping a mislabelled build.
BUILD_INFO_INPUTS = {
    "20261014-34d16417a460": {"version": "0.964.1"},
    "20261025-46cee5e4e6e2": {"version": "1.11.0"},
    "20261102-0f616a440cec": {"version": "1.46.1"},
    "20261107-f0ac0a4ff392": {"version": "1.88.0"},
}

# A platform record is exported at its own Pulp commit, so its build-info
# header carries that commit's SDK version, not the receipt's. The closure
# digest proves each entry: a wrong version fails the digest check.
PLATFORM_BUILD_INFO_VERSIONS = {
    # Darwin arm64 m161 export: Pulp 1a5a21161cc7 and its 1.305.2 SDK.
    "1a5a21161cc746a9b67f67b3ff438ead0602dbc6": "1.305.2",
    # The Linux m161 exports and their view-audio archives.
    "c7de27c5224eaa47fce71ec8cdb49b636b593318": "1.307.0",
    # The iOS and Android m161 exports.
    "b104a6d518524813fc22565af31a4cbf8484cd9e": "1.306.0",
    "5634b008db55543aa9a1e6812317198356ed88da": "1.300.0",
    "6b15ff0b5db9c3c38179f0993ecfc6cf025f168d": "1.288.3",
    "f93601aef1049ea1266b91dbfd4fb0b5d7b98df8": "1.294.3",
    "f3f5ad76870cfc2fa7e03181c969f9e3395d68b6": "1.294.6",
    "988e9e695747c9f73643becae6269f01e02af212": "1.299.0",
    "5f4faf4d03d91e7c6f99989c49330a5f411eb877": "1.299.0",
    "b6e63c404d49778cae843cee5ad4ab2adc3091a4": "1.300.0",
    "e9b2c57acc5d21190b28fb6f4cc9841e48f634bf": "1.307.0",
}

# Exports that chose a GPU runtime commit. Pulp writes that commit into two
# tracked pin files before it configures, so the exported header says the
# checkout was dirty. The digest check expects that for these commits only.
STAGED_PIN_EXPORTS = frozenset({
    "1a5a21161cc746a9b67f67b3ff438ead0602dbc6",
})

# Pulp's CHOC standards patch, re-expressed: the JSON number parser accepts a
# positive exponent sign. Proved by the closure digest of choc_JSON.h.
CHOC_QUICKJS_HEADER = "choc/javascript/choc_javascript_QuickJS.h"
CHOC_JSON_HEADER = "choc/text/choc_JSON.h"
CHOC_V8_HEADER = "choc/javascript/choc_javascript_V8.h"
CHOC_FILE_WATCHER_HEADER = "choc/platform/choc_FileWatcher.h"
PATCHED_PATHS = {
    "v8-compatibility": CHOC_V8_HEADER,
    "json-positive-exponent": CHOC_JSON_HEADER,
    "file-watcher-lifetime": CHOC_FILE_WATCHER_HEADER,
    "v8-module-resolution": CHOC_V8_HEADER,
    "v8-callback-data": CHOC_V8_HEADER,
    "json-input-bounds": CHOC_JSON_HEADER,
}
CHOC_JSON_BEFORE = (
    "                    hadExponent = true;\n"
    "                    popIf ('-');\n"
    "                    continue;"
)
CHOC_JSON_AFTER = (
    "                    hadExponent = true;\n"
    "                    if (! popIf ('-'))\n"
    "                        popIf ('+');\n"
    "                    continue;"
)


class PlanError(RuntimeError):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise PlanError(f"cannot read {path}: {error}") from error


def newest_receipt(repo: Path) -> tuple[str, dict[str, Any]]:
    index = load_json(repo / INDEX_PATH)
    if not isinstance(index, dict) or index.get("schema") != INDEX_SCHEMA:
        raise PlanError(f"{INDEX_PATH} is not a {INDEX_SCHEMA} index")
    receipts = index.get("receipts")
    if not isinstance(receipts, list) or not receipts:
        raise PlanError("no landed export receipt: the mirror has nothing to package")
    relative = receipts[-1]
    receipt = load_json(repo / relative)
    if not isinstance(receipt, dict) or receipt.get("schema") != RECEIPT_SCHEMA:
        raise PlanError(f"{relative} is not a {RECEIPT_SCHEMA} receipt")
    for key in ("pulp_sha", "mirror_sha", "mirror_tree"):
        if not SHA40.match(str(receipt.get(key, ""))):
            raise PlanError(f"{relative}: {key} is not a full commit/tree SHA")
    if receipt.get("rename") != {"from_prefix": "", "to_prefix": f"{MIRROR_DIR}/"}:
        raise PlanError(f"{relative}: unsupported rename")
    return relative, receipt


def framework_file_set(repo: Path) -> tuple[set[str], dict[str, dict[str, Any]], set[str]]:
    """The files framework/ must hold: (expected, ledger-added rows by path, ledger-removed paths).

    The transfer record's paths, minus the ports ledger's removals, plus its
    additions. A ledger that is malformed or does not replay is refused.
    """
    expected, added, removed, _ = framework_file_set_scoped(repo)
    return expected, added, removed


def framework_file_set_scoped(repo: Path
                              ) -> tuple[set[str], dict[str, dict[str, Any]], set[str], dict[str, frozenset[str]]]:
    """framework_file_set, plus the platforms each ledger-added source is compiled on."""
    record = load_json(repo / FRAMEWORK_TRANSFER)
    transferred = {row["framework_path"] for row in record.get("records", [])}
    expected, added, removed, scopes, errors = framework_ports.file_set_scoped(repo, transferred)
    if errors:
        raise PlanError(errors[0])
    return expected, added, removed, scopes


# The platform the landed receipt's closures describe (load_closures refuses
# any closure not exported for the Darwin arm64 Skia build). framework_ports
# defines it; this module re-exports it, and plan() refuses every other
# platform.
RECEIPT_PLATFORM = framework_ports.RECEIPT_PLATFORM


def verify_framework_identity(repo: Path, receipt_path: str, receipt: dict[str, Any]) -> int:
    """Hold framework/ to its file set: the transfer record and the ports ledger.

    The record itself is proved against authoritative Pulp by
    verify_extraction's framework check, which also proves the ledger
    append-only and its Pulp commits real. framework/ is Vellum-native after
    the transfer (Decision 0010), so a file's bytes may change by a reviewed
    Vellum edit. A file may join or leave only through a ledger row: a file
    with neither a record nor a row is refused, and so is a listed file that
    is absent.
    """
    record = load_json(repo / FRAMEWORK_TRANSFER)
    if record.get("export_receipt") != receipt_path or record.get("mirror_tree") != receipt.get("mirror_tree"):
        raise PlanError(f"{FRAMEWORK_TRANSFER} does not name the newest receipt {receipt_path}")
    expected, _, _ = framework_file_set(repo)
    root = repo / FRAMEWORK_DIR
    tracked = tracked_paths(repo)
    actual = {path.relative_to(repo).as_posix() for path in root.rglob("*")
              if (path.is_file() or path.is_symlink())
              and (not is_finder_metadata(path) or path.relative_to(repo).as_posix() in tracked)}
    extra, missing = sorted(actual - expected), sorted(expected - actual)
    if extra:
        raise PlanError("framework/ holds files its file set (the transfer record and the ports ledger) "
                        f"does not list: {extra[:5]}")
    if missing:
        raise PlanError("framework/ is missing files its file set (the transfer record and the ports ledger) "
                        f"lists: {missing[:5]}")
    symlinks = sorted(path for path in expected if (repo / path).is_symlink())
    if symlinks:
        raise PlanError(f"framework/ holds symlinks: {symlinks[:5]}")
    return len(expected)


def framework_native_edits(repo: Path) -> list[str]:
    """Transferred framework/ files whose bytes differ from the transfer record: Vellum edits since the transfer.

    A file the ports ledger removed is not an edit; the plan reports it as a port.
    """
    record = load_json(repo / FRAMEWORK_TRANSFER)
    _, _, removed = framework_file_set(repo)
    return sorted(row["framework_path"] for row in record.get("records", [])
                  if row["framework_path"] not in removed
                  and git_blob_sha((repo / row["framework_path"]).read_bytes()) != row["framework_git_blob_sha"])


def ledger_removed(repo: Path, relative: str, removed: set[str]) -> bool:
    """Whether the ports ledger removed the file a closure names by its Pulp-relative path."""
    return bool(removed) and f"{FRAMEWORK_DIR}/{renamed_path(relocated(relative))}" in removed


def prelude_inputs_transferred(repo: Path, inputs: list[Path]) -> bool:
    """Whether every prelude input is still the blob the transfer record lists for it.

    While that holds the generated preludes are Pulp's, and the closure digest
    still proves them. Once an input is edited, or joined through the ports
    ledger, the preludes are Vellum's own and no Pulp digest describes them.
    """
    record = load_json(repo / FRAMEWORK_TRANSFER)
    blobs = {row["framework_path"]: row["framework_git_blob_sha"] for row in record.get("records", [])}
    for path in inputs:
        relative = path.relative_to(repo).as_posix()
        if not path.is_file() or blobs.get(relative) != git_blob_sha(path.read_bytes()):
            return False
    return True


def verify_mirror_identity(repo: Path, receipt: dict[str, Any]) -> int:
    """Prove the working tree's mirror/ is byte-identical to the receipt."""
    expected: dict[str, str] = {}
    for row in receipt.get("files", []):
        path, blob = row.get("mirror_path"), row.get("blob")
        if not isinstance(path, str) or not path.startswith(f"{MIRROR_DIR}/") or not SHA40.match(str(blob)):
            raise PlanError(f"receipt file row is malformed: {row!r}")
        expected[path] = blob
    mirror = repo / MIRROR_DIR
    actual = {
        path.relative_to(repo).as_posix()
        for path in mirror.rglob("*")
        if path.is_file() or path.is_symlink()
    }
    extra = sorted(actual - set(expected))
    missing = sorted(set(expected) - actual)
    if extra:
        raise PlanError(f"mirror/ holds files the landed receipt does not list: {extra[:5]}")
    if missing:
        raise PlanError(f"mirror/ is missing files the landed receipt lists: {missing[:5]}")
    for path, blob in sorted(expected.items()):
        data = (repo / path).read_bytes()
        if git_blob_sha(data) != blob:
            raise PlanError(f"{path} differs from the landed mirror blob {blob}")
    return len(expected)


def load_closures(repo: Path, receipt: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    units = []
    for unit in receipt.get("units", []):
        relative = unit.get("closure_manifest")
        if not platform_closures.safe_relative_path(relative):
            raise PlanError(f"closure manifest path is unsafe: {relative!r}")
        path = (repo / relative).resolve()
        if not path.is_relative_to(repo.resolve()):
            raise PlanError(f"closure manifest path escapes the checkout: {relative}")
        if not path.is_file():
            raise PlanError(f"closure manifest is missing: {relative}")
        if sha256_file(path) != unit.get("closure_sha256"):
            raise PlanError(f"closure manifest {relative} does not match the receipt digest")
        closure = load_json(path)
        if closure.get("schema") != CLOSURE_SCHEMA:
            raise PlanError(f"{relative} is not a {CLOSURE_SCHEMA} manifest")
        identity = (unit.get("configure") or {}).get("identity") or {}
        if identity.get("system") != "Darwin" or identity.get("processor") != "arm64" or not identity.get("skia"):
            raise PlanError(f"unit {unit.get('name')} was not exported for the Darwin arm64 Skia build Vellum packages")
        units.append((str(unit["name"]), closure))
    if not units:
        raise PlanError("the landed receipt names no units")
    return units


def mirror_cmake_files(repo: Path) -> dict[str, str]:
    """The landed mirror's CMake files, keyed by Pulp-relative path."""
    root = repo / (FRAMEWORK_DIR if transferred(repo) else MIRROR_DIR)
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8", errors="replace")
        for path in sorted(root.rglob("*"))
        if path.is_file() and (path.name == "CMakeLists.txt" or path.suffix == ".cmake")
    }


def source_compile_options_for(repo: Path, receipt: dict[str, Any],
                               units: list[tuple[str, dict[str, Any]]],
                               platform: str = RECEIPT_PLATFORM,
                               ledger: tuple[dict[str, dict[str, Any]], dict[str, frozenset[str]]] | None = None,
                               selected_record: dict[str, Any] | None = None
                               ) -> dict[str, list[str]]:
    """Exported source -> the per-source COMPILE_OPTIONS Pulp's CMake applies to it
    under the closures' configure (tools/mirror/source_compile_options.py).

    `ledger` is the replayed (added rows, scopes) when the caller holds it.
    """
    configures = {json.dumps((closure.get("configure") or {}).get("options"), sort_keys=True)
                  for _, closure in units}
    if len(configures) != 1:
        raise PlanError("the landed closures were exported under different configures")
    options = json.loads(configures.pop())
    if not isinstance(options, dict):
        raise PlanError("the landed closures record no configure options")
    # The selected platform closures, rather than the Darwin receipt, define
    # the source set whenever a platform record is selected. A platform record
    # may carry sources absent from the historical receipt, and those sources
    # still need their CMake per-source options evaluated. Keep the receipt
    # file set only for the macOS fallback with no indexed record, so exported
    # files that are not compiled by a closure still fail closed.
    # The CMake files in framework/ retain their transfer-time paths, while a
    # platform closure can name a source after Pulp moved its directory.  Keep
    # the closure spelling for the plan's target attachment, but evaluate the
    # source properties against the spelling CMake resolves in framework/.
    relocated_sources: dict[str, str] = {}

    def framework_source(source: str) -> str:
        if source.startswith("@"):
            return source
        normalized = relocated(source)
        previous = relocated_sources.setdefault(normalized, source)
        if previous != source:
            raise PlanError(f"relocated sources {previous!r} and {source!r} resolve to {normalized!r}")
        return normalized

    if platform == RECEIPT_PLATFORM and selected_record is None:
        exported = {str(row.get("mirror_path", "")).removeprefix(f"{MIRROR_DIR}/")
                    for row in receipt.get("files", [])}
        exported = {framework_source(path) for path in exported}
    else:
        exported = {
            framework_source(str(source))
            for _, closure in units
            for target in closure.get("targets", [])
            for source in target.get("sources", [])
            if isinstance(source, str) and not source.startswith("@")
        }
    if transferred(repo):
        # A ledger-added source is compiled like an exported one, so the
        # framework's CMake may set its per-source options the same way.
        # Only on the platforms its scope lists.
        if ledger is None:
            _, added, _, scopes = framework_file_set_scoped(repo)
        else:
            added, scopes = ledger
        exported |= {path.removeprefix(f"{FRAMEWORK_DIR}/") for path in added
                     if framework_ports.compiled(path) and framework_ports.compiled_on(scopes, path, platform)}
    try:
        targets = {target["name"] for _, closure in units for target in closure.get("targets", [])}
        evaluated = source_compile_options.evaluate(mirror_cmake_files(repo), options, exported, targets)
        return {relocated_sources.get(source, source): values for source, values in evaluated.items()}
    except source_compile_options.SourceOptionsError as error:
        raise PlanError(f"per-source compile options: {error}") from error


def dependency_order(units: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    """Units with each one after every unit whose targets it links, otherwise in the given order.

    A platform record lists its units alphabetically, but the packaged build
    creates each unit library before a later unit links it.
    """
    owner = {target["name"]: unit for unit, closure in units for target in closure.get("targets", [])}
    needs = {unit: {owner[link] for target in closure.get("targets", [])
                    for link in target.get("link_targets", []) if owner.get(link, unit) != unit}
             for unit, closure in units}
    ordered: list[tuple[str, dict[str, Any]]] = []
    placed: set[str] = set()
    pending = list(units)
    while pending:
        ready = next((row for row in pending if needs[row[0]] <= placed), None)
        if ready is None:
            raise PlanError(f"units link each other in a cycle: {sorted(row[0] for row in pending)}")
        pending.remove(ready)
        placed.add(ready[0])
        ordered.append(ready)
    return ordered


def external_dependencies(units: list[tuple[str, dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    """Collect each pinned dependency and the exact files the closures read from it."""
    deps: dict[str, dict[str, Any]] = {}
    for unit, closure in units:
        for row in closure.get("external_inputs", []):
            path = row.get("path", "")
            match = re.match(r"@external/(?P<name>[A-Za-z0-9_.-]+)/(?P<root>[^/]+)/(?P<rel>.+)\Z", path)
            if not match:
                raise PlanError(f"{unit}: external input path is malformed: {path}")
            name = match.group("name")
            if name not in DEPENDENCIES:
                raise PlanError(f"{unit}: closure names dependency {name!r}, which has no Vellum build recipe")
            recipe = DEPENDENCIES[name]
            source = row.get("source")
            if source not in recipe.get("sources", ()):
                raise PlanError(f"{unit}: {name} source {source!r} is not an allowlisted dependency source")
            root = match.group("root")
            relative = match.group("rel")
            if not platform_closures.safe_relative_path(root) or not platform_closures.safe_relative_path(relative):
                raise PlanError(f"{unit}: external input path is not a safe dependency-relative path: {path}")
            pin = row.get("pin")
            if not SHA40.match(str(pin)):
                raise PlanError(f"{unit}: {name} is not pinned to a full commit")
            entry = deps.setdefault(name, {
                "pin": pin, "source": source, "asset_sha256": row.get("asset_sha256"),
                "root": root, "files": {},
            })
            if (entry["pin"], entry["source"], entry["root"]) != (pin, source, root):
                raise PlanError(f"closures disagree on the pin of {name}")
            if entry["asset_sha256"] != row.get("asset_sha256"):
                raise PlanError(f"closures disagree on the archive of {name}: "
                                f"{entry['asset_sha256']} and {row.get('asset_sha256')}")
            if not SHA256.match(str(row.get("sha256"))):
                raise PlanError(f"{unit}: {path} has no recorded digest")
            previous = entry["files"].get(match.group("rel"))
            if previous and previous != row["sha256"]:
                raise PlanError(f"closures disagree on the digest of {path}")
            entry["files"][relative] = row["sha256"]
    return deps


def reusable_checkout(destination: Path, pin: str, patched: set[str]) -> bool:
    """A cached checkout is reused only at the pin with no edit but its patches.

    Untracked and ignored files count as edits: a source glob in a dependency's
    own build would pick them up. A checkout that is not reusable is fetched
    again from scratch.
    """
    if not (destination / ".git").exists():
        return False
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=destination, capture_output=True, text=True, check=False)
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--ignored=matching",
         "--ignore-submodules=none"],
        cwd=destination, capture_output=True, text=True, check=False)
    if head.returncode or status.returncode or head.stdout.strip() != pin:
        return False
    changed = set()
    for line in status.stdout.splitlines():
        if not line.strip():
            continue
        if line.startswith(("??", "!!")):
            return False
        changed.add(line[3:])
    return changed <= patched


# One git command of a dependency fetch. A shallow fetch of one pinned commit
# takes seconds; a server that stops answering must fail the plan, not hold it.
GIT_FETCH_TIMEOUT_SECONDS = 900
# Waits between attempts when git reports a network fault. A runner that cannot
# resolve a host for a few seconds must not fail a release build an hour in.
GIT_RETRY_DELAYS_SECONDS = (5, 20, 60)
GIT_TRANSIENT_FAULT = re.compile(
    r"could not resolve (?:host|proxy)|failed to connect|connection (?:timed out|reset|refused)|"
    r"operation timed out|early eof|unexpected disconnect|the remote end hung up|"
    # curl 22 is any HTTP error; only its status says whether waiting can help.
    r"RPC failed; (?:curl (?!22\b)\d+|HTTP (?:5\d\d|429))|requested URL returned error: (?:5\d\d|429)\b",
    re.IGNORECASE)


def fetch_git(name: str, source: str, pin: str, destination: Path, *, submodules: bool,
              patched: set[str] = frozenset()) -> None:
    def git(*args: str, cwd: Path) -> None:
        # Its own session, so a timeout also ends git's children (git-remote-https,
        # a credential helper), which would otherwise outlive it holding the pipes.
        posix = os.name == "posix"
        with subprocess.Popen(["git", *args], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=posix) as process:
            try:
                _, stderr = process.communicate(timeout=GIT_FETCH_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                if posix:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
                try:
                    process.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
                raise PlanError(f"fetching {name} timed out after {GIT_FETCH_TIMEOUT_SECONDS}s: "
                                f"git {' '.join(args)}") from None
        if process.returncode:
            raise PlanError(f"fetching {name} failed: git {' '.join(args)}\n{stderr.strip()}")

    def git_network(*args: str) -> None:
        for delay in (*GIT_RETRY_DELAYS_SECONDS, None):
            try:
                return git(*args, cwd=destination)
            except PlanError as error:
                if delay is None or not GIT_TRANSIENT_FAULT.search(str(error).partition("\n")[2]):
                    raise
                print(f"vellum-mirror-package: {error}\nretrying in {delay}s", file=sys.stderr)
                time.sleep(delay)

    if reusable_checkout(destination, pin, patched):
        return
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    git("init", "-q", cwd=destination)
    git("remote", "add", "origin", source, cwd=destination)
    git_network("fetch", "-q", "--depth", "1", "origin", pin)
    git("-c", "advice.detachedHead=false", "checkout", "-q", "FETCH_HEAD", cwd=destination)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=destination, capture_output=True, text=True, check=False)
    if head.stdout.strip() != pin:
        raise PlanError(f"{name} checked out {head.stdout.strip()!r}, not the pinned {pin}")
    if submodules:
        git_network("submodule", "update", "--init", "--recursive", "--depth", "1")


CHOC_V8_ITERATE_BEFORE = (
    "                using IteratorType = decltype (iterator);\n"
    "\n"
    "                propNames.ToLocalChecked()->Iterate (c, +[] (uint32_t, v8::Local<v8::Value> key, void* i)\n"
    "                {\n"
    "                    (*static_cast<IteratorType*> (i)) (key);\n"
    "                    return v8::Array::CallbackResult::kContinue;\n"
    "                },\n"
    "                std::addressof (iterator));"
)
CHOC_V8_ITERATE_AFTER = (
    "                auto names = propNames.ToLocalChecked();\n"
    "\n"
    "                for (uint32_t i = 0; i < names->Length(); ++i)\n"
    "                {\n"
    "                    auto key = names->Get (c, i);\n"
    "\n"
    "                    if (! key.IsEmpty())\n"
    "                        iterator (key.ToLocalChecked());\n"
    "                }"
)


def apply_choc_v8_patch(root: Path) -> None:
    header = root / CHOC_V8_HEADER
    text = header.read_text(encoding="utf-8")
    if "Utf8LengthV2 (isolate)" in text:
        return
    original = text
    text = text.replace('#include "choc_javascript.h"', '#include "choc_javascript.h"\n#include <v8-version.h>', 1)
    text = text.replace('c->GetIsolate()->GetData (0)', 'v8::Isolate::GetCurrent()->GetData (0)')
    text = text.replace('v8::Local<v8::FixedArray> /*importAssertions*/)\n        {', 'v8::Local<v8::FixedArray> /*importAssertions*/)\n            -> v8::MaybeLocal<v8::Promise>\n        {', 1)
    text = text.replace('v8::Local<v8::FixedArray>, v8::Local<v8::Module>)\n        {', 'v8::Local<v8::FixedArray>, v8::Local<v8::Module>)\n            -> v8::MaybeLocal<v8::Module>\n        {', 1)
    text = text.replace('        auto len = s.Utf8Length (isolate);\n        result.resize (static_cast<std::string::size_type> (len));\n        s.WriteUtf8 (isolate, result.data(), len);', '       #if defined(V8_MAJOR_VERSION) && V8_MAJOR_VERSION >= 14\n        auto len = s.Utf8LengthV2 (isolate);\n        result.resize (static_cast<std::string::size_type> (len));\n        s.WriteUtf8V2 (isolate, result.data(), static_cast<size_t> (len), v8::String::WriteFlags::kNone);\n       #else\n        auto len = s.Utf8Length (isolate);\n        result.resize (static_cast<std::string::size_type> (len));\n        s.WriteUtf8 (isolate, result.data(), len);\n       #endif', 1)
    text = text.replace('#if V8_MAJOR_VERSION >= 14', '#if defined(V8_MAJOR_VERSION) && V8_MAJOR_VERSION >= 14')
    # Pulp's "V8 v8ToChoc property walk": walk property names by index rather
    # than through Array::Iterate, whose callback runs in its own HandleScope.
    text = text.replace(CHOC_V8_ITERATE_BEFORE, CHOC_V8_ITERATE_AFTER, 1)
    if text == original or "Utf8LengthV2 (isolate)" not in text or CHOC_V8_ITERATE_AFTER not in text:
        raise PlanError("choc V8 compatibility patch did not match reviewed source")
    write_utf8_lf(header, text)


# Pulp's CHOC file watcher lifetime patch (pulp_patch_choc_file_watcher):
# ~Pimpl drains the FSEvents dispatch queue, unless it runs on that queue, so
# no callback still running there reads the Watcher being destroyed.
CHOC_FILE_WATCHER_EDITS = (
    (
        "        FSEventStreamSetDispatchQueue (eventStream, dispatchQueue);\n"
        "        FSEventStreamStart (eventStream);",
        "        // Tags the queue so ~Pimpl can tell when it runs on it.\n"
        "        dispatch_queue_set_specific (dispatchQueue, this, this, nullptr);\n"
        "        FSEventStreamSetDispatchQueue (eventStream, dispatchQueue);\n"
        "        FSEventStreamStart (eventStream);",
    ),
    (
        "            FSEventStreamStop (eventStream);\n"
        "            FSEventStreamInvalidate (eventStream);\n"
        "            FSEventStreamRelease (eventStream);",
        "            FSEventStreamStop (eventStream);\n"
        "            FSEventStreamInvalidate (eventStream);\n"
        "            // Stop and Invalidate schedule no new callbacks but do not wait for\n"
        "            // one already running on the queue, which reads the Watcher being\n"
        "            // destroyed. Draining the serial queue waits for it, except when\n"
        "            // this destructor runs on that queue itself.\n"
        "            if (dispatchQueue && dispatch_get_specific (this) != this)\n"
        "                dispatch_sync_f (dispatchQueue, nullptr, [] (void*) {});\n"
        "            FSEventStreamRelease (eventStream);",
    ),
)


def apply_choc_file_watcher_patch(root: Path) -> None:
    """Apply each edit once; an edit already present is left alone, as Pulp's patch does."""
    header = root / CHOC_FILE_WATCHER_HEADER
    text = header.read_text(encoding="utf-8")
    original = text
    for before, after in CHOC_FILE_WATCHER_EDITS:
        if after in text:
            continue
        if text.count(before) != 1:
            raise PlanError("choc file watcher lifetime patch no longer matches the expected source")
        text = text.replace(before, after)
    if text != original:
        write_utf8_lf(header, text)


# An unresolvable import makes choc's loadStaticModule return an empty
# MaybeLocal without throwing, so the TryCatch holds no exception and no
# message; reading either through an empty handle dereferences null. The
# resolver now throws a JS Error naming the specifier, and the exception
# reader tolerates an empty exception, an empty message and a missing origin.
CHOC_V8_MODULE_EDITS = (
    (
        "        v8::String::Utf8Value str (isolate, v);\n"
        "        return *str;",
        "        if (v.IsEmpty())\n"
        "            return {};\n"
        "\n"
        "        v8::String::Utf8Value str (isolate, v);\n"
        "        return *str ? std::string (*str) : std::string();",
    ),
    (
        "        v8::Local<v8::Message> message = tryCatch.Message();\n"
        "\n"
        "        auto desc = v8StringToStd (tryCatch.Exception());\n"
        "\n"
        "        if (desc.empty())\n"
        "            return {};\n"
        "\n"
        "        auto filename = v8StringToStd (message->GetScriptOrigin().ResourceName());\n"
        "        int lineNumber = message->GetLineNumber (localContext).FromJust();\n"
        "        int startCol = message->GetStartColumn (localContext).FromJust();\n"
        "        int endCol = message->GetEndColumn (localContext).FromJust();\n",
        "        v8::Local<v8::Message> message = tryCatch.Message();\n"
        "\n"
        "        auto desc = v8StringToStd (tryCatch.Exception());\n"
        "\n"
        "        if (desc.empty())\n"
        "            return {};\n"
        "\n"
        "        if (message.IsEmpty())\n"
        "            return desc;\n"
        "\n"
        "        auto filename = v8StringToStd (message->GetScriptOrigin().ResourceName());\n"
        "        int lineNumber = message->GetLineNumber (localContext).FromMaybe (0);\n"
        "        int startCol = message->GetStartColumn (localContext).FromMaybe (0);\n"
        "        int endCol = message->GetEndColumn (localContext).FromMaybe (0);\n",
    ),
    (
        "        if (auto sourceLine = v8StringToStd (message->GetSourceLine (localContext).ToLocalChecked()); ! sourceLine.empty())",
        "        v8::Local<v8::String> sourceLineHandle;\n"
        "\n"
        "        if (message->GetSourceLine (localContext).ToLocal (&sourceLineHandle)\n"
        "             && ! v8StringToStd (sourceLineHandle).empty())",
    ),
    (
        "            result << sourceLine << std::endl;",
        "            auto sourceLine = v8StringToStd (sourceLineHandle);\n"
        "            result << sourceLine << std::endl;",
    ),
    (
        "        if (currentModuleResolver != nullptr)\n"
        "        {\n"
        "            auto path = v8StringToStd (specifier);\n"
        "            auto maybeCode = (*currentModuleResolver) (path);\n"
        "\n"
        "            if (maybeCode)\n"
        "                return loadModule (c, stringToV8 (*maybeCode));\n"
        "        }\n"
        "\n"
        "        return {};",
        "        auto path = v8StringToStd (specifier);\n"
        "\n"
        "        if (currentModuleResolver != nullptr)\n"
        "        {\n"
        "            auto maybeCode = (*currentModuleResolver) (path);\n"
        "\n"
        "            if (maybeCode)\n"
        "                return loadModule (c, stringToV8 (*maybeCode));\n"
        "        }\n"
        "\n"
        "        isolate->ThrowException (v8::Exception::Error (stringToV8 (\"Cannot find module '\" + path + \"'\")));\n"
        "        return {};",
    ),
)


def apply_choc_v8_module_patch(root: Path) -> None:
    """Apply each edit once; an edit already present is left alone."""
    header = root / CHOC_V8_HEADER
    text = header.read_text(encoding="utf-8")
    original = text
    for before, after in CHOC_V8_MODULE_EDITS:
        if after in text:
            continue
        if text.count(before) != 1:
            raise PlanError("choc V8 module resolution patch no longer matches the expected source")
        text = text.replace(before, after)
    if text != original:
        write_utf8_lf(header, text)


# These configure-time edits are replayed when the closure pins the edited
# header. Older closures pin the bytes before these edits were introduced.
CHOC_CLOSURE_EDITS = {
    CHOC_QUICKJS_HEADER: (
        (b"""#include <math.h>
#include <atomic>""",
         b"""#include <math.h>
#include <atomic>
#if defined(_MSC_VER) && ! defined(__clang__)
 #include <intrin.h>
#endif"""),
        (b"""#if ! (defined(EMSCRIPTEN) || CHOC_QUICKJS_NO_STACK_CHECK || _MSC_VER)""",
         b"""#if ! (defined(EMSCRIPTEN) || CHOC_QUICKJS_NO_STACK_CHECK)"""),
        (b"""    return (uintptr_t)__builtin_frame_address(0);""",
         b"""#if defined(_MSC_VER) && ! defined(__clang__)
    return (uintptr_t)_AddressOfReturnAddress();
#else
    return (uintptr_t)__builtin_frame_address(0);
#endif"""),
    ),
    CHOC_JSON_HEADER: (
        (b"""[[nodiscard]] value::Value parseValue (std::string_view);""",
         b"""[[nodiscard]] value::Value parseValue (std::string_view);

/// Optional exact-number conversion, before the default signed/double conversion.
/// The token excludes the sign; negative reports whether a minus was consumed.
using NumberTokenParser = value::Value (*) (std::string_view token, bool negative);
[[nodiscard]] value::Value parseWithNumberTokenParser (std::string_view, NumberTokenParser);"""),
        (b"""inline value::Value parse (text::UTF8Pointer text, bool parseBareValue)
{
    struct Parser
    {
        text::UTF8Pointer source, current;""",
         b"""inline value::Value parseWithNumberTokenParser (text::UTF8Pointer text, bool parseBareValue,
                                                    NumberTokenParser numberTokenParser)
{
    struct Parser
    {
        text::UTF8Pointer source, current;
        NumberTokenParser numberTokenParser;"""),
        (b"""                    current = lastPos;
                    char* endOfParsedNumber = nullptr;""",
         b"""                    current = lastPos;
                    if (numberTokenParser != nullptr)
                        return numberTokenParser (
                            std::string_view (startPos.data(),
                                              static_cast<size_t> (lastPos.data() - startPos.data())),
                            negate);
                    char* endOfParsedNumber = nullptr;"""),
        (b"""    Parser p { text, text };
    return parseBareValue ? p.parseValue()
                          : p.parseTopLevel();
}""",
         b"""    Parser p { text, text, numberTokenParser };
    return parseBareValue ? p.parseValue()
                          : p.parseTopLevel();
}

inline value::Value parse (text::UTF8Pointer text, bool parseBareValue)
{
    return parseWithNumberTokenParser (text, parseBareValue, nullptr);
}

inline value::Value parseWithNumberTokenParser (std::string_view text, NumberTokenParser parser)
{
    const std::string terminated (text);
    if (auto error = text::findInvalidUTF8Data (terminated.data(), terminated.size()))
        throwParseError ("Illegal UTF8 data", text::UTF8Pointer (terminated.c_str()), text::UTF8Pointer (error));
    return parseWithNumberTokenParser (text::UTF8Pointer (terminated.c_str()), false, parser);
}"""),
    ),
}


# Pulp's two input bounds on the JSON parser: a string_view parse stays inside
# the view, and arrays and objects nest at most 512 deep. A closure exported
# before Pulp carried them pins the unbounded bytes, so the `json-input-bounds`
# post-patch adds them after the digest check; a later closure pins them, and
# the check replays them stage by stage.
CHOC_JSON_BOUNDED_EDITS = (
    (b"""    if (auto error = text::findInvalidUTF8Data (text, numbytes))
        throwParseError ("Illegal UTF8 data", text::UTF8Pointer (text), text::UTF8Pointer (error));

    return parse (text::UTF8Pointer (text), parseBareValue);""",
     b"""    // The parser stops at a null, which the caller's buffer need not contain.
    const std::string bounded (text, numbytes);

    if (auto error = text::findInvalidUTF8Data (bounded.data(), bounded.size()))
        throwParseError ("Illegal UTF8 data", text::UTF8Pointer (bounded.c_str()), text::UTF8Pointer (error));

    return parse (text::UTF8Pointer (bounded.c_str()), parseBareValue);"""),
)
CHOC_JSON_NESTING_EDITS = (
    (b"""/// A parse exception, thrown by choc::json::parse() as needed.""",
     b"""/// The deepest array and object nesting the parser accepts.
inline constexpr uint32_t maximumNestingDepth = 512;

/// A parse exception, thrown by choc::json::parse() as needed."""),
    (b"""        NumberTokenParser numberTokenParser;""",
     b"""        NumberTokenParser numberTokenParser;
        uint32_t depth = 0;

        struct Nesting
        {
            uint32_t& depth;
            ~Nesting()      { --depth; }
        };

        [[nodiscard]] Nesting enterContainer()
        {
            if (depth >= maximumNestingDepth)
                throwError ("Nesting too deep");

            ++depth;
            return { depth };
        }"""),
    (b"""        value::Value parseArray()
        {
            auto result = value::createEmptyArray();""",
     b"""        value::Value parseArray()
        {
            const auto nesting = enterContainer();
            auto result = value::createEmptyArray();"""),
    (b"""        value::Value parseObject()
        {
            auto result = value::createObject ({});""",
     b"""        value::Value parseObject()
        {
            const auto nesting = enterContainer();
            auto result = value::createObject ({});"""),
)


def replay_choc_edits(header: Path, relative: str, edits: tuple[tuple[bytes, bytes], ...]) -> None:
    original = header.read_bytes()
    content = original
    for before, after in edits:
        if after in content:
            continue
        if content.count(before) != 1:
            raise PlanError(f"choc closure patch no longer matches the expected source: {relative}")
        content = content.replace(before, after)
    if content != original:
        header.write_bytes(content)


def apply_choc_closure_edits(header: Path, relative: str) -> None:
    replay_choc_edits(header, relative, CHOC_CLOSURE_EDITS[relative])


def apply_choc_json_input_bounds(header: Path) -> None:
    # The bounds rewrite a function the closure edits introduce, so those go in
    # first, and are not replayed over a header that already has the bounds.
    if CHOC_JSON_BOUNDED_EDITS[0][1] not in header.read_bytes():
        apply_choc_closure_edits(header, CHOC_JSON_HEADER)
        replay_choc_edits(header, CHOC_JSON_HEADER, CHOC_JSON_BOUNDED_EDITS)
    replay_choc_edits(header, CHOC_JSON_HEADER, CHOC_JSON_NESTING_EDITS)


def apply_patch(name: str, patch: str, root: Path) -> None:
    if name != "choc" or patch not in PATCHED_PATHS:
        raise PlanError(f"unknown patch {patch!r} for {name}")
    if patch == "v8-compatibility":
        apply_choc_v8_patch(root)
        return
    if patch == "file-watcher-lifetime":
        apply_choc_file_watcher_patch(root)
        return
    if patch == "v8-module-resolution":
        apply_choc_v8_module_patch(root)
        return
    if patch == "v8-callback-data":
        header = root / CHOC_V8_HEADER
        text = header.read_text(encoding="utf-8")
        before = "auto data = info.Data()->Int32Value (localContext);"
        after = "auto data = info.Data().As<v8::Value>()->Int32Value (localContext);"
        if after in text:
            return
        if text.count(before) != 1:
            raise PlanError("choc V8 callback data patch did not match reviewed source")
        write_utf8_lf(header, text.replace(before, after))
        return
    header = root / CHOC_JSON_HEADER
    if patch == "json-input-bounds":
        apply_choc_json_input_bounds(header)
        return
    text = header.read_text(encoding="utf-8")
    if CHOC_JSON_AFTER in text:
        return
    if text.count(CHOC_JSON_BEFORE) != 1:
        raise PlanError("choc JSON exponent parser no longer matches the expected source")
    write_utf8_lf(header, text.replace(CHOC_JSON_BEFORE, CHOC_JSON_AFTER))


def dependency_source_dir(name: str, root: Path) -> Path:
    """The directory the mirror build adds for a fetched dependency.

    A recipe's `source_subdir` names the project to build inside the fetched
    tree, as FetchContent's SOURCE_SUBDIR does; Yoga's top level also adds its
    own tests, which the mirror never builds.
    """
    subdir = DEPENDENCIES[name].get("source_subdir")
    if not subdir:
        return root
    candidate = root / subdir
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise PlanError(f"{name} source_subdir {subdir} leaves the fetched checkout")
    if not (candidate / "CMakeLists.txt").is_file():
        raise PlanError(f"{name} has no {subdir}/CMakeLists.txt to build")
    return candidate


def git_output(repo: Path, *args: str) -> tuple[int, str]:
    completed = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)
    return completed.returncode, completed.stdout.strip()


def prepare_in_tree(name: str, entry: dict[str, Any], repo: Path) -> Path:
    """Resolve an in-tree dependency to this repository, or refuse.

    The closure recorded a commit of this repository and the exact files it
    read. The mirror uses the working tree, so each check binds that tree to
    the recorded commit: the commit is in this history before HEAD, the ABI
    tree is the same object at both commits, nothing under it is modified or
    untracked, and every recorded file is inside the subtree.
    """
    recipe = DEPENDENCIES[name]
    pin = entry["pin"]
    # Metadata consistency, not a guard: the URL is whatever Pulp's configure
    # recorded. The binding is the pin's history, the ABI tree and the digests.
    if entry.get("source") not in recipe["sources"]:
        raise PlanError(f"{name} metadata names source {entry.get('source')!r}, not this repository")
    subtree, abi_tree = recipe["subtree"], recipe["abi_tree"]
    for relative in entry["files"]:
        if not relative.startswith(f"{subtree}/") or ".." in Path(relative).parts:
            raise PlanError(f"{name} closure reads {relative}, outside {subtree}/")
    code, _ = git_output(repo, "cat-file", "-e", f"{pin}^{{commit}}")
    if code:
        raise PlanError(f"{name}@{pin[:12]} is not a commit of this repository")
    code, _ = git_output(repo, "merge-base", "--is-ancestor", pin, "HEAD")
    if code:
        raise PlanError(f"{name}@{pin[:12]} is not an ancestor of HEAD")
    pinned = git_output(repo, "rev-parse", f"{pin}:{abi_tree}")
    current = git_output(repo, "rev-parse", f"HEAD:{abi_tree}")
    if pinned[0] or current[0] or pinned[1] != current[1]:
        raise PlanError(
            f"{name}: {abi_tree} at {pin[:12]} ({pinned[1] or 'absent'}) is not the tree at HEAD "
            f"({current[1] or 'absent'}); Pulp must re-pin and re-export")
    # --ignored as well: an ignored header is still on the include path.
    code, dirty = git_output(repo, "status", "--porcelain", "--untracked-files=all", "--ignored",
                             "--", abi_tree)
    if code or dirty:
        raise PlanError(f"{name}: {abi_tree} has uncommitted changes: {dirty or 'git status failed'}")
    return repo


def restore_patched(name: str, root: Path, paths: list[str]) -> None:
    """Return the patched files of a reused checkout to the pinned bytes."""
    completed = subprocess.run(["git", "checkout", "-q", "--", *paths], cwd=root,
                               capture_output=True, text=True, check=False)
    if completed.returncode:
        raise PlanError(f"restoring {name} patched files failed: {completed.stderr.strip()}")


RENDERER_ATTESTATION = "provenance/renderer-attestation.json"
THIRD_PARTY_LOCK = "provenance/third-party-lock.json"
# The header tree of each renderer archive the landed closures were exported
# against, keyed by that archive's sha256. A closure is accepted against
# another archive only when the new archive's whole header tree is this one.
CLOSURE_RENDERER_HEADERS = "tools/mirror/closure_renderer_headers.json"
RENDERER_LOCK = "gpu-runtime/renderer-lock.json"
CLOSURE_RENDERER_HEADERS_SCHEMA = "vellum.mirror-closure-renderer-headers.v1"


def refuse_symlinked_ancestors(anchor: Path, relative: str) -> None:
    """Refuse when anchor/relative, or any directory between them, is a symlink.

    A symlinked ancestor such as build -> /elsewhere lets a header root that
    looks like it lies inside the extracted archive resolve to files outside it.
    """
    current = anchor
    for part in [p for p in relative.split("/") if p]:
        current = current / part
        if current.is_symlink():
            raise PlanError(f"{current} is a symlink, so {relative} could resolve outside {anchor}")


def header_tree_digest(root: Path, anchor: Path | None = None) -> tuple[str, int]:
    """The digest third-party-lock.json's headers.digest_command gives for root.

    That command is, from root, `find . -type f -print0 | LC_ALL=C sort -z |
    xargs -0 shasum -a 256 | shasum -a 256`: the sha256 of one
    "<sha256>  ./<path>" line per file, in byte order of "./<path>". A symlink,
    or any entry that is neither a directory nor a regular file, is refused
    rather than skipped, since find would skip it while the compiler could
    still read through it. So is a name shasum would escape. With an anchor,
    a symlink anywhere between the anchor and root is refused too.
    """
    if anchor is not None:
        refuse_symlinked_ancestors(anchor, root.relative_to(anchor).as_posix())
    if not root.is_dir() or root.is_symlink():
        raise PlanError(f"renderer header tree {root} is not a directory")
    paths: list[str] = []
    def refuse_walk_error(error: OSError) -> None:
        raise PlanError(f"cannot enumerate renderer header tree {root}: {error}")

    for directory, subdirs, names in os.walk(root, onerror=refuse_walk_error):
        for item in [*subdirs, *names]:
            candidate = Path(directory) / item
            if candidate.is_symlink() or not (candidate.is_dir() or candidate.is_file()):
                raise PlanError(f"renderer header tree holds {candidate}, which is not a plain file")
            if "\n" in item or "\\" in item:
                raise PlanError(f"renderer header tree holds a name shasum would escape: {candidate!r}")
        paths.extend("./" + (Path(directory) / name).relative_to(root).as_posix() for name in names)
    paths.sort(key=lambda path: path.encode("utf-8"))
    listing = "".join(f"{sha256_file(root / path[2:])}  {path}\n" for path in paths)
    return hashlib.sha256(listing.encode("utf-8")).hexdigest(), len(paths)


def attested_renderer(repo: Path | None, asset_sha256: str) -> dict[str, Any] | None:
    """The locked renderer's identity, when Vellum's records attest exactly it.

    Both records must name this archive: the attestation record in its
    builder-attested state, and the third-party lock with the renderer release
    eligible. Their Skia and Dawn commits must agree. Anything else returns None.
    """
    if repo is None:
        return None
    try:
        record = json.loads((repo / RENDERER_ATTESTATION).read_text(encoding="utf-8"))
        renderer = json.loads((repo / THIRD_PARTY_LOCK).read_text(encoding="utf-8"))[
            "runtime_toolchain_dependencies"]["renderer"]
        if (record["state"] != "builder-attested" or record["artifact"]["sha256"] != asset_sha256
                or renderer["release_eligibility"] != "eligible"
                or renderer["artifact"]["sha256"] != asset_sha256):
            return None
        skia = renderer["source_identities"]["skia"]["commit"]
        if record["source_identities"]["skia"]["commit"] != skia:
            return None
        dawn = renderer["source_identities"]["dawn"]["commit"]
        if record["source_identities"]["dawn"]["commit"] != dawn:
            return None
        headers = renderer["headers"]
        identity = {"skia_commit": skia, "dawn_commit": dawn, "header_root": headers["root"],
                    "header_tree_sha256": headers["construction_specific_sha256"],
                    "header_file_count": headers["file_count"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not (isinstance(identity["header_root"], str)
            and platform_closures.safe_relative_path(identity["header_root"])
            and isinstance(identity["header_tree_sha256"], str)
            and SHA256.match(identity["header_tree_sha256"])
            and isinstance(identity["header_file_count"], int)):
        return None
    return identity


def closure_header_tree(repo: Path, asset_sha256: str) -> dict[str, Any] | None:
    """The recorded header tree of the archive a closure was exported against, or None."""
    try:
        record = json.loads((repo / CLOSURE_RENDERER_HEADERS).read_text(encoding="utf-8"))
        if record["schema"] != CLOSURE_RENDERER_HEADERS_SCHEMA:
            return None
        tree = record["archives"][asset_sha256]
        if (not isinstance(tree["header_tree_sha256"], str) or not SHA256.match(tree["header_tree_sha256"])
                or not isinstance(tree["file_count"], int)
                or not isinstance(tree["dawn_commit"], str) or not SHA40.match(tree["dawn_commit"])):
            return None
        others = tree.get("other_files", {})
        if not isinstance(others, dict) or not all(
                isinstance(path, str) and platform_closures.safe_relative_path(path)
                and isinstance(digest, str) and SHA256.match(digest) for path, digest in others.items()):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return tree


def locked_header_tree(repo: Path | None, asset_sha256: str) -> dict[str, Any] | None:
    """The header tree third-party-lock.json records for asset_sha256, or None if it records none."""
    if repo is None:
        return None
    try:
        renderer = json.loads((repo / THIRD_PARTY_LOCK).read_text(encoding="utf-8"))[
            "runtime_toolchain_dependencies"]["renderer"]
        if renderer["artifact"]["sha256"] != asset_sha256:
            return None
        headers = renderer["headers"]
        tree = {"root": headers["root"], "sha256": headers["construction_specific_sha256"],
                "file_count": headers["file_count"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not (isinstance(tree["root"], str) and platform_closures.safe_relative_path(tree["root"])):
        raise PlanError(f"{THIRD_PARTY_LOCK} records a malformed renderer header root: {tree['root']!r}")
    return tree


def locked_archive_files(repo: Path | None, asset_sha256: str) -> dict[str, str] | None:
    """Archive-relative path -> sha256 of every static library the lock pins for asset_sha256."""
    if repo is None:
        return None
    try:
        renderer = json.loads((repo / THIRD_PARTY_LOCK).read_text(encoding="utf-8"))[
            "runtime_toolchain_dependencies"]["renderer"]
        if renderer["artifact"]["sha256"] != asset_sha256:
            return None
        archive_root = renderer["artifact"]["archive_root"]
        files = {f"{archive_root}/{row['name']}": row["sha256"] for row in renderer["archives"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not (isinstance(archive_root, str) and platform_closures.safe_relative_path(archive_root)
            and all(platform_closures.safe_relative_path(path) and isinstance(digest, str)
                    and SHA256.match(digest) for path, digest in files.items())):
        raise PlanError(f"{THIRD_PARTY_LOCK} records a malformed renderer archive inventory")
    return files


def emitted_skia_include_roots(target_lists: list[list[dict[str, Any]]]) -> set[str]:
    """Archive-relative Skia include directories any planned target puts on the include path."""
    found: set[str] = set()
    for targets in target_lists:
        for target in targets:
            for path in target.get("include_dirs", []):
                match = re.match(r"@external/skia/[^/]+(?:/(?P<rel>.*))?\Z", path)
                if match:
                    found.add((match.group("rel") or "").rstrip("/"))
    return found


def check_skia_include_roots(skia_dir: Path, header_root: str, allowed: dict[str, str],
                             include_roots: set[str]) -> None:
    """Every file a Skia include directory can expose is bound.

    Files under header_root are bound by the header-tree digest. Any other file
    under an emitted include directory must be a library the lock pins or a
    file recorded for the closure's archive, with that digest. Anything else,
    such as a planted build/vector or build/modules/x.h ahead of build/include,
    is refused.
    """
    header_prefix = header_root.rstrip("/") + "/"
    refuse_symlinked_ancestors(skia_dir, header_root)
    for relative in sorted(include_roots):
        if relative == header_root or relative.startswith(header_prefix):
            continue
        base = skia_dir / relative if relative else skia_dir
        if base.is_symlink():
            raise PlanError(f"Skia include directory {relative or '.'} is a symlink")
        if not base.is_dir():
            continue
        def refuse_walk_error(error: OSError) -> None:
            raise PlanError(f"cannot enumerate Skia include directory {relative or '.'}: {error}")

        for directory, subdirs, names in os.walk(base, onerror=refuse_walk_error):
            for item in [*subdirs, *names]:
                candidate = Path(directory) / item
                if candidate.is_symlink() or not (candidate.is_dir() or candidate.is_file()):
                    raise PlanError(f"Skia include directory {relative or '.'} holds {candidate}, "
                                    "which is not a plain file")
            for name in names:
                path = (Path(directory) / name).relative_to(skia_dir).as_posix()
                if path.startswith(header_prefix):
                    continue
                expected = allowed.get(path)
                if expected is None:
                    raise PlanError(f"Skia include directory {relative or '.'} holds {path}, which is "
                                    f"neither under {header_root} nor a file the lock or "
                                    f"{CLOSURE_RENDERER_HEADERS} records")
                if sha256_file(Path(directory) / name) != expected:
                    raise PlanError(f"Skia include directory {relative or '.'} holds {path}, whose "
                                    "digest is not the recorded one")


def skia_include_binding(repo: Path | None, deps: dict[str, dict[str, Any]],
                         skia_asset_sha256: str | None) -> tuple[str, dict[str, str]] | None:
    """The header root and allowed files that bind the Skia include directories, or None.

    On the content-equivalent path this is required; on the exact path it applies
    whenever the lock records the archive's header tree and libraries.
    """
    entry = deps.get("skia")
    if entry is None or not skia_asset_sha256:
        return None
    tree = locked_header_tree(repo, skia_asset_sha256)
    libraries = locked_archive_files(repo, skia_asset_sha256)
    by_content = entry["asset_sha256"] != skia_asset_sha256
    if tree is None or libraries is None:
        if by_content:
            raise PlanError(f"{THIRD_PARTY_LOCK} records no header tree and library inventory for "
                            f"the locked archive {skia_asset_sha256}")
        return None
    recorded = closure_header_tree(repo, entry["asset_sha256"]) if repo is not None else None
    others = (recorded or {}).get("other_files", {})
    return tree["root"], {**others, **libraries}


def archive_mismatch(name: str, entry: dict[str, Any], skia_asset_sha256: str,
                     repo: Path | None, skia_dir: Path | None = None) -> tuple[str | None, dict[str, Any]]:
    """Check a closure exported against another archive by content.

    Returns (refusal, None-or-empty) when it cannot be accepted, and
    (None, header tree) when the locked archive is attested, built from the
    closure's Skia commit, and its whole header tree equals both the lock's
    recorded tree and the tree recorded for the closure's own archive. The
    pinned files themselves are then checked by prepare_dependencies.
    """
    refusal = (f"closure was exported against {name} archive {entry['asset_sha256']}, "
               f"but Vellum locks {skia_asset_sha256}")
    attested = attested_renderer(repo, skia_asset_sha256)
    if attested is None or repo is None:
        return f"{refusal}, which {RENDERER_ATTESTATION} and {THIRD_PARTY_LOCK} do not attest as eligible", {}
    if entry["pin"] != attested["skia_commit"]:
        return f"{refusal}, built from Skia {attested['skia_commit']}, not the closure's {entry['pin']}", {}
    if not entry["files"]:
        return f"{refusal}, and the closure pins no file to compare", {}
    recorded = closure_header_tree(repo, entry["asset_sha256"])
    if recorded is None:
        return f"{refusal}, and {CLOSURE_RENDERER_HEADERS} records no header tree for the closure's archive", {}
    if attested["dawn_commit"] != recorded["dawn_commit"]:
        return (f"{refusal}, built from Dawn {attested['dawn_commit']}, not the closure archive's "
                f"{recorded['dawn_commit']}"), {}
    if (attested["header_tree_sha256"], attested["header_file_count"]) != (
            recorded["header_tree_sha256"], recorded["file_count"]):
        return (f"{refusal}, whose locked header tree {attested['header_tree_sha256']} "
                f"({attested['header_file_count']} files) is not the closure archive's "
                f"{recorded['header_tree_sha256']} ({recorded['file_count']} files)"), {}
    if skia_dir is None:
        return f"{refusal}, and no extracted archive was given to check its header tree", {}
    digest, count = header_tree_digest(skia_dir / attested["header_root"], skia_dir)
    if (digest, count) != (recorded["header_tree_sha256"], recorded["file_count"]):
        return (f"{refusal}, and the extracted {attested['header_root']} tree is {digest} ({count} files), "
                f"not the closure archive's {recorded['header_tree_sha256']} ({recorded['file_count']} files)"), {}
    return None, {"header_root": attested["header_root"], "header_tree_sha256": digest,
                  "header_file_count": count}


def flattened_archive_member(repo: Path | None, asset_sha256: str | None, relative: str,
                             digest: str) -> str | None:
    """Where the locked archive holds a library a closure names at its flattened path, or None.

    Pulp's Skia fetcher moves the static libraries out of the archive's
    architecture directory (lib/Release/x64/libskia.a becomes
    lib/Release/libskia.a), so a closure exported from Pulp's cache names the
    flattened path. The archive itself keeps the directory, which the renderer
    lock records as the platform's archive_root. A path maps only to that root,
    one directory below the recorded one, and only for a library the lock pins
    for this exact asset with the digest the closure recorded.
    """
    if repo is None or not asset_sha256:
        return None
    try:
        platforms = json.loads((repo / RENDERER_LOCK).read_text(encoding="utf-8"))["platforms"]
        rows = [row for row in platforms.values() if row.get("sha256") == asset_sha256]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if len(rows) != 1:
        return None
    archive_root, archives = rows[0].get("archive_root"), rows[0].get("archives")
    if not (isinstance(archive_root, str) and platform_closures.safe_relative_path(archive_root)
            and isinstance(archives, dict)):
        return None
    parent, _, name = relative.rpartition("/")
    if not parent or parent != archive_root.rpartition("/")[0] or archives.get(name) != digest:
        return None
    return f"{archive_root}/{name}"


def prepare_dependencies(deps: dict[str, dict[str, Any]], deps_dir: Path, skia_dir: Path | None,
                         skia_asset_sha256: str | None, repo: Path | None = None,
                         content_equivalence: list[dict[str, Any]] | None = None) -> dict[str, Path]:
    """Fetch or locate each dependency and prove every file the closures pin from it.

    A closure exported against an archive other than the locked one is
    accepted only by content (see archive_mismatch); each such acceptance is
    appended to content_equivalence when given.
    """
    roots: dict[str, Path] = {}
    for name, entry in sorted(deps.items()):
        recipe = DEPENDENCIES[name]
        by_content = False
        header_tree: dict[str, Any] = {}
        if recipe["kind"] == "in-tree":
            if repo is None:
                raise PlanError(f"{name} is an in-tree dependency but no repository was given")
            root = prepare_in_tree(name, entry, repo)
        elif recipe["kind"] == "archive":
            if skia_dir is None or not skia_asset_sha256:
                raise PlanError(f"closure needs {name} but no extracted Skia/Dawn archive was given")
            if entry["asset_sha256"] != skia_asset_sha256:
                problem, header_tree = archive_mismatch(name, entry, skia_asset_sha256, repo, skia_dir)
                if problem:
                    raise PlanError(problem)
                by_content = True
            elif (locked := locked_header_tree(repo, skia_asset_sha256)) is not None:
                # An extracted directory (VELLUM_SKIA_DIR) binds no archive
                # digest, so an unpinned header there could shadow a pinned
                # one. When the lock records the archive's header tree, the
                # extract must hold exactly that tree.
                digest, count = header_tree_digest(skia_dir / locked["root"], skia_dir)
                if (digest, count) != (locked["sha256"], locked["file_count"]):
                    raise PlanError(
                        f"the extracted {locked['root']} tree is {digest} ({count} files), not the "
                        f"{locked['sha256']} ({locked['file_count']} files) {THIRD_PARTY_LOCK} records "
                        f"for archive {skia_asset_sha256}")
            root = skia_dir
        else:
            root = dependency_checkout_dir(deps_dir, name, entry)
            patch_names = [*recipe.get("patches", []), *recipe.get("post_patches", [])]
            patched_paths = {PATCHED_PATHS[patch] for patch in patch_names}
            if name == "choc":
                patched_paths.update(CHOC_CLOSURE_EDITS)
            fetch_git(name, entry["source"], entry["pin"], root, submodules=bool(recipe.get("submodules")),
                      patched=patched_paths)
            if patched_paths:
                restore_patched(name, root, sorted(patched_paths))
            for patch in recipe.get("patches", []):
                apply_patch(name, patch, root)
        for relative, digest in sorted(entry["files"].items()):
            candidate = root / relative
            if recipe["kind"] == "archive" and not candidate.is_file():
                member = flattened_archive_member(repo, skia_asset_sha256, relative, digest)
                if member is not None:
                    candidate = root / member
            try:
                candidate.resolve().relative_to(root.resolve())
            except ValueError:
                raise PlanError(f"{name}@{entry['pin'][:12]}:{relative} escapes the dependency checkout")
            if not candidate.is_file():
                raise PlanError(f"{name}@{entry['pin'][:12]} has no {relative}")
            if sha256_file(candidate) == digest:
                continue
            if name == "choc" and relative in CHOC_CLOSURE_EDITS:
                apply_choc_closure_edits(candidate, relative)
                if sha256_file(candidate) == digest:
                    continue
                if relative == CHOC_JSON_HEADER:
                    replay_choc_edits(candidate, relative, CHOC_JSON_BOUNDED_EDITS)
                    if sha256_file(candidate) == digest:
                        continue
                    replay_choc_edits(candidate, relative, CHOC_JSON_NESTING_EDITS)
                    if sha256_file(candidate) == digest:
                        continue
            raise PlanError(f"{name}@{entry['pin'][:12]}:{relative} does not match the closure digest")
        if by_content and content_equivalence is not None:
            content_equivalence.append({
                "dependency": name, "pin": entry["pin"],
                "closure_asset_sha256": entry["asset_sha256"],
                "locked_asset_sha256": skia_asset_sha256,
                "files_verified": len(entry["files"]), **header_tree})
        for patch in recipe.get("post_patches", []):
            apply_patch(name, patch, root)
        roots[name] = root
    return roots


def dependency_checkout_dir(deps_dir: Path, name: str, entry: dict[str, Any]) -> Path:
    """The checkout one closure entry verifies against.

    Closures for different platforms can pin different bytes for the CHOC
    headers the planner edits at the same commit. A shared deps dir must not
    hand one configure a tree another configure restored or re-edited after
    it was verified, so those pinned digests are part of the CHOC path.
    """
    base = deps_dir / f"{name}-{entry['pin']}"
    if name != "choc":
        return base
    edited = sorted((relative, digest) for relative, digest in entry["files"].items()
                    if relative in CHOC_CLOSURE_EDITS)
    if not edited:
        return base
    identity = hashlib.sha256(json.dumps(edited).encode("utf-8")).hexdigest()[:16]
    return deps_dir / f"{name}-{entry['pin']}-{identity}"


def check_skia_link(row: dict[str, Any], target: str, skia_asset_sha256: str | None,
                    content_equivalence: list[dict[str, Any]]) -> None:
    """A target links the locked archive, or one its closure was proven against by content."""
    if row.get("asset_sha256") == skia_asset_sha256:
        return
    if any(row.get("asset_sha256") == proof["closure_asset_sha256"] and row.get("pin") == proof["pin"]
           and proof["locked_asset_sha256"] == skia_asset_sha256 for proof in content_equivalence):
        return
    raise PlanError(f"{target} links skia archive {row.get('asset_sha256')}, "
                    f"but Vellum locks {skia_asset_sha256}")


def render_build_info(template: str, receipt: dict[str, Any], version: str, config: str, timestamp: str,
                      dirty: bool = False) -> str:
    stamp = f"{version} ({config}, {receipt['pulp_sha']}{'+dirty' if dirty else ''}, {timestamp})"
    values = {
        "PULP_BUILD_TYPE": config,
        "PULP_BUILD_ISO8601": timestamp,
        "PULP_GIT_SHA": receipt["pulp_sha"],
        "PULP_GIT_DIRTY": "true" if dirty else "false",
        "PULP_VERSION": version,
        "PULP_BUILD_STAMP": stamp,
    }
    def substitute(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise PlanError(f"build_info template names an unknown value @{key}@")
        return values[key]
    return re.sub(r"@([A-Z0-9_]+)@", substitute, template)


def read_producer(repo: Path, relative: str) -> str:
    """The text of a file the plan generates from; a missing one is refused, not a crash.

    The ports ledger may remove a transferred file, but not one the build
    plan still reads to produce a generated input.
    """
    path = mirrored(repo, relative)
    if not path.is_file():
        raise PlanError(f"{relative} is not in the landed mirror, and the build plan generates from it")
    return path.read_text(encoding="utf-8")


def binary_data_targets(repo: Path) -> dict[str, dict[str, Any]]:
    """Read the mirrored canvas CMake for each binary-data target's inputs."""
    text = read_producer(repo, "core/canvas/CMakeLists.txt")
    targets: dict[str, dict[str, Any]] = {}
    for match in re.finditer(r"pulp_add_binary_data\(\s*([A-Za-z0-9-]+)\s+SOURCES\s+(.*?)\s+NAMESPACE\s+([A-Za-z0-9_]+)\s*\)", text, re.S):
        sources = [
            re.sub(r"^\$\{[A-Z_]+\}/", "", item)
            for item in match.group(2).split()
        ]
        targets[match.group(1)] = {"namespace": match.group(3), "sources": sources}
    return targets


def c_identifier(name: str) -> str:
    ident = re.sub(r"[^A-Za-z0-9_]", "_", name)
    return f"_{ident}" if ident[:1].isdigit() else ident


CMAKE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "$": "$"}
PRELUDE_DECLS_SET = re.compile(r'set\(_pulp_prelude_decls\s+"((?:[^"\\]|\\.)*)"\s*\)')
PRELUDE_DECLS_APPEND = re.compile(r'string\(APPEND _pulp_prelude_decls\s+"((?:[^"\\]|\\.)*)"\s*\)')
PRELUDE_VAR = "${_prelude_var}"


def cmake_unquote(text: str) -> str:
    """The value of a CMake quoted argument, for the escapes the prelude list uses."""
    out: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char != "\\":
            out.append(char)
            index += 1
            continue
        escape = text[index + 1:index + 2]
        if escape not in CMAKE_ESCAPES:
            raise PlanError(f"unsupported CMake escape \\{escape} in the prelude declarations")
        out.append(CMAKE_ESCAPES[escape])
        index += 2
    return "".join(out)


def render_prelude_header(cmake: str, js_paths: list[str]) -> str:
    """Render web_compat_preludes_gen.hpp the way the mirrored PulpViewJsPreludes.cmake does.

    The header text is read from the mirrored producer itself: its leading
    set(), the one per-prelude APPEND inside the foreach, and the closing
    APPEND after it. So the header follows whatever declaration format the
    landed export carries, and the closure digest proves the result.
    """
    head = PRELUDE_DECLS_SET.findall(cmake)
    appends = PRELUDE_DECLS_APPEND.findall(cmake)
    per_prelude = [item for item in appends if PRELUDE_VAR in item]
    closing = [item for item in appends if PRELUDE_VAR not in item]
    if len(head) != 1 or len(per_prelude) != 1 or len(closing) != 1:
        raise PlanError(
            "the mirrored PulpViewJsPreludes.cmake does not have exactly one leading, one per-prelude "
            f"and one closing _pulp_prelude_decls string (found {len(head)}, {len(per_prelude)}, {len(closing)})"
        )
    line = cmake_unquote(per_prelude[0])
    names = [Path(js).stem.replace("-", "_") for js in js_paths]
    return cmake_unquote(head[0]) + "".join(line.replace(PRELUDE_VAR, name) for name in names) + cmake_unquote(closing[0])


def prepare_generated(repo: Path, receipt: dict[str, Any], units: list[tuple[str, dict[str, Any]]],
                      generated_dir: Path) -> dict[str, Any]:
    """Produce or prove every generated input the closures name."""
    build_info_dir = generated_dir / "build-info"
    prelude_dir = generated_dir / "preludes"
    binary_targets = binary_data_targets(repo)
    used_binary: dict[str, dict[str, Any]] = {}
    native_preludes: dict[str, str] = {}
    seen: set[str] = set()
    # A path several units name is verified once, so every row for it must say
    # the same thing: whichever order the units come in, a disagreement is
    # refused rather than left to whichever row happens to be read first.
    first_row: dict[str, tuple[str, dict[str, Any]]] = {}
    for unit, closure in units:
        for row in closure.get("generated_inputs", []):
            path = row.get("path", "")
            earlier = first_row.setdefault(path, (unit, row))
            if earlier[1] != row:
                raise PlanError(f"{unit}: generated input {path} is recorded differently from {earlier[0]}'s row "
                                "for the same path")
    for unit, closure in units:
        for row in closure.get("generated_inputs", []):
            path = row.get("path", "")
            if path in seen:
                continue
            seen.add(path)
            digest = row.get("sha256")
            if not SHA256.match(str(digest)):
                raise PlanError(f"{unit}: generated input {path} has no recorded digest")
            info = BUILD_INFO_PATH.match(path)
            data = BINARY_DATA_PATH.match(path)
            prelude = PRELUDE_PATH.match(path)
            if info:
                config = info.group("config")
                inputs = BUILD_INFO_INPUTS.get(receipt["export_id"])
                if not inputs:
                    raise PlanError(f"no build-info inputs are recorded for export {receipt['export_id']}")
                if "build_info_version" in receipt:
                    inputs = {**inputs, "version": receipt["build_info_version"]}
                template = read_producer(repo, "core/runtime/include/pulp/runtime/build_info.hpp.in")
                normalized = render_build_info(template, receipt, inputs["version"], config, BUILD_TIMESTAMP_PLACEHOLDER,
                                               dirty=receipt["pulp_sha"] in STAGED_PIN_EXPORTS)
                if (row.get("normalization") or {}).get("build_timestamp") != BUILD_TIMESTAMP_PLACEHOLDER:
                    raise PlanError(f"{path} is not timestamp-normalized")
                if not generated_matches(repo, normalized.encode("utf-8"), digest):
                    raise PlanError(f"{path} rendered from the mirrored template does not match the closure digest")
                # The export time stands in for the configure time, so two
                # builds of one receipt carry the same bytes. The pin files are
                # not part of the mirror, so the header Vellum builds is clean.
                rendered = render_build_info(template, receipt, inputs["version"], config, receipt["created_at"])
                target = build_info_dir / ("vellum" if transferred(repo) else "pulp") / "runtime/build_info.hpp"
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.is_file() or target.read_text(encoding="utf-8") != rendered:
                    write_utf8_lf(target, rendered)
            elif prelude:
                producer = mirrored(repo, "core/view/cmake/PulpViewJsPreludes.cmake")
                cmake = read_producer(repo, "core/view/cmake/PulpViewJsPreludes.cmake")
                js_paths = re.findall(r"\$\{CMAKE_CURRENT_SOURCE_DIR\}/(js/[^\s)]+)", cmake)
                js_paths = [js for js in js_paths if js != "js/embed_js.py"]
                embedder = mirrored(repo, "core/view/js/embed_js.py")
                js_files = [mirrored(repo, "core/view/" + js) for js in js_paths]
                if transferred(repo):
                    # Every prelude input is a file of the framework's file
                    # set: the producer cannot name a path that climbs out of
                    # framework/ or that neither the transfer record nor the
                    # ports ledger lists.
                    listed, _, _ = framework_file_set(repo)
                    for js in ["js/embed_js.py", *js_paths]:
                        if f"{FRAMEWORK_DIR}/core/view/{js}" not in listed:
                            raise PlanError(f"{path}: prelude input {js} is not a file of the framework's file set")
                prelude_dir.mkdir(parents=True, exist_ok=True)
                suffix = prelude.group("suffix")
                out = prelude_dir / f"web_compat_preludes_gen.{suffix}"

                def generate(destination: Path) -> bytes:
                    if suffix == "hpp":
                        write_utf8_lf(destination, render_prelude_header(cmake, js_paths))
                    else:
                        completed = subprocess.run([sys.executable, str(embedder), str(destination),
                                                    *(str(js) for js in js_files)],
                                                   capture_output=True, text=True, check=False)
                        if completed.returncode:
                            raise PlanError(f"{unit}: prelude generator failed: {completed.stderr.strip()}")
                    return destination.read_bytes()

                produced = generate(out)
                if not transferred(repo) or prelude_inputs_transferred(repo, [producer, embedder, *js_files]):
                    if not generated_matches(repo, produced, digest):
                        raise PlanError(f"{path} generated by the mirrored producer does not match the closure digest")
                else:
                    # The framework's own prelude sources: no Pulp digest
                    # describes them, so the generator must at least give the
                    # same bytes for the same inputs.
                    with tempfile.TemporaryDirectory(prefix="vellum-preludes-") as temporary:
                        if generate(Path(temporary) / out.name) != produced:
                            raise PlanError(f"{path} is not deterministic: two runs of the framework's prelude "
                                            "generator over the same sources differ")
                    native_preludes[out.name] = sha256_bytes(produced)
            elif data:
                name = data.group("target")
                if name not in binary_targets:
                    raise PlanError(f"{path} names binary-data target {name}, which the mirrored canvas CMake does not declare")
                spec = used_binary.setdefault(name, {**binary_targets[name], "header_sha256": None, "sources_sha256": {}})
                if data.group("var") is None:
                    spec["header_sha256"] = digest
                else:
                    font = next((s for s in spec["sources"] if c_identifier(Path(s).name) == data.group("var")), None)
                    if font is None:
                        raise PlanError(f"{path} has no matching binary-data source")
                    encoder = mirrored(repo, "tools/cmake/scripts/encode_binary_data.py")
                    with tempfile.TemporaryDirectory(prefix="vellum-binary-data-") as temporary:
                        out = Path(temporary) / "out.cpp"
                        completed = subprocess.run([
                            sys.executable, str(encoder), "--src", str(mirrored(repo, font)),
                            "--out", str(out), "--namespace", spec["namespace"], "--var", data.group("var"),
                        ], capture_output=True, text=True, check=False)
                        if completed.returncode:
                            raise PlanError(f"mirrored encoder failed for {font}: {completed.stderr.strip()}")
                        if not generated_matches(repo, out.read_bytes(), digest):
                            raise PlanError(f"{path} encoded by the mirrored producer does not match the closure digest")
                    spec["sources_sha256"][data.group("var")] = digest
            else:
                raise PlanError(f"{unit}: generated input {path} has no Vellum producer")
    for name, spec in used_binary.items():
        if spec["header_sha256"] is None:
            raise PlanError(f"binary-data target {name} has no recorded header digest")
        if set(spec["sources_sha256"]) != {c_identifier(Path(s).name) for s in spec["sources"]}:
            raise PlanError(f"binary-data target {name}'s closure rows do not cover its declared sources")
    return {"build_info_dir": build_info_dir, "prelude_dir": prelude_dir, "binary_data": used_binary,
            "native_preludes": native_preludes}


def in_tree_include_dependency(path: str) -> tuple[str, str, str | None] | None:
    """The in-tree dependency an include path names: (name, repository-relative dir, root segment).

    The root segment is None for a `build_include_dirs` spelling, which names
    no commit; map_include binds every other spelling to the closure's pin.
    """
    for name, recipe in DEPENDENCIES.items():
        if recipe["kind"] != "in-tree":
            continue
        if path in recipe.get("build_include_dirs", {}):
            return name, recipe["build_include_dirs"][path], None
        match = re.match(rf"@external/{re.escape(name)}/(?P<root>[^/]+)(?:/(?P<rel>.*))?\Z", path)
        if match:
            return name, match.group("rel") or "", match.group("root")
    return None


def confined_relative(path: str, relative: str) -> str:
    """Refuse a dependency-relative directory that could leave its dependency on any platform."""
    if relative and not platform_closures.safe_relative_path(relative):
        raise PlanError(f"include directory {path} is not confined to its dependency")
    return relative


# A Linux closure names a header directory the build host's package manager
# installed as @system/<package>/<version>/<path under /usr/include>, the
# spelling Pulp's exporter writes from the dpkg database.
SYSTEM_INCLUDE = re.compile(
    r"@system/(?P<package>[a-z0-9][a-z0-9._-]*)/(?P<version>[A-Za-z0-9.+~_-]+)(?:/(?P<rel>.*))?\Z")
SYSTEM_INCLUDE_ROOTS = ("/usr/include", "/usr/local/include")


def run_dpkg_query(*args: str) -> str:
    try:
        done = subprocess.run(["dpkg-query", *args], capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def dpkg_owner(path: str, query=run_dpkg_query) -> tuple[str, str] | None:
    """The one dpkg package that owns path, and its installed version, or None."""
    lines = [line for line in query("-S", path).splitlines()
             if line.endswith(": " + path) and not line.startswith("diversion by ")]
    if len(lines) != 1:
        return None
    packages = [name.strip() for name in lines[0].rsplit(": ", 1)[0].split(",")]
    if len(packages) != 1 or not packages[0]:
        return None
    version = query("-W", "-f", "${Version}", packages[0])
    return (packages[0].split(":", 1)[0], version) if version else None


def system_include(path: str, *, system: str | None = None, query=run_dpkg_query,
                   is_dir=os.path.isdir, resolve=os.path.realpath) -> str:
    """The host directory a @system include names, after proving the host installed it.

    The directory must exist under /usr/include (or /usr/local/include), and
    the dpkg database must name the recorded package as its one owner at the
    recorded version, compared whole (epoch, upstream version and Debian
    revision, as dpkg reports it). Native packages may contain hyphens in
    their upstream version, so no part of the version is stripped. Any
    other version, another owner, or a host with no dpkg database is refused.
    Every approved root is searched before a mismatch is reported. A
    candidate is resolved through its symlinks first: the resolved directory
    must stay inside one of the fixed approved roots (never a resolved
    spelling of them), and dpkg must name the recorded package
    as the owner of the resolved path, so a package-owned symlink cannot
    redirect the compiler outside the approved roots.
    """
    match = SYSTEM_INCLUDE.match(path)
    if not match:
        raise PlanError(f"include directory {path} is not a @system/<package>/<version>/<path> spelling")
    if (system or ("Linux" if sys.platform.startswith("linux") else sys.platform)) != "Linux":
        raise PlanError(f"include directory {path} names a Linux system package, but this host is not Linux")
    relative = match.group("rel") or ""
    if relative and not platform_closures.safe_relative_path(relative):
        raise PlanError(f"include directory {path} is not confined to the system include directory")
    package, version = match.group("package"), match.group("version")
    mismatch: str | None = None
    for base in SYSTEM_INCLUDE_ROOTS:
        candidate = f"{base}/{relative}" if relative else base
        if not is_dir(candidate):
            continue
        real = resolve(candidate)
        # Compare with the fixed roots, not their resolved spelling: a root (or
        # an ancestor of one) that is itself a symlink would otherwise move
        # the boundary with it.
        if not any(real == root or real.startswith(root + "/") for root in SYSTEM_INCLUDE_ROOTS):
            mismatch = mismatch or (f"include directory {path}: {candidate} resolves to {real}, "
                                    f"outside {' and '.join(SYSTEM_INCLUDE_ROOTS)}")
            continue
        owner = dpkg_owner(real, query)
        if owner is None:
            continue
        installed = re.sub(r"[^A-Za-z0-9.+~_-]", "_", owner[1])
        if owner[0] != package:
            mismatch = mismatch or f"include directory {path}: {candidate} belongs to {owner[0]}, not {package}"
            continue
        if installed != version:
            mismatch = mismatch or (f"include directory {path}: the host has {package} {owner[1]}, not {version}; "
                                    "install that version or re-export the platform record")
            continue
        return real
    if mismatch:
        raise PlanError(mismatch)
    raise PlanError(f"include directory {path} is not installed: no package owns "
                    f"{relative or '.'} under {' or '.join(SYSTEM_INCLUDE_ROOTS)}")


def map_include(path: str, repo: Path, roots: dict[str, Path], generated: dict[str, Any],
                generated_binary_dir: str, deps: dict[str, dict[str, Any]] | None = None) -> str:
    deps = deps or {}
    if path in BUILD_INCLUDE_DIRS:
        kind = BUILD_INCLUDE_DIRS[path]
        if kind == "choc":
            return str(roots["choc"])
        if kind == "build-info":
            return str(generated["build_info_dir"])
        if kind == "preludes":
            return str(generated["prelude_dir"])
        return generated_binary_dir
    in_tree = in_tree_include_dependency(path)
    if in_tree is not None:
        name, relative, root = in_tree
        if name not in roots or name not in deps:
            raise PlanError(f"include directory {path} names {name}, but no closure pins it")
        if root is not None and root != deps[name]["pin"]:
            raise PlanError(f"include directory {path} names {name} at {root}, not its pin {deps[name]['pin']}")
        relative = confined_relative(path, relative)
        abi_tree = DEPENDENCIES[name]["abi_tree"]
        if relative != abi_tree and not relative.startswith(abi_tree + "/"):
            # The ABI tree is the only part of this repository bound to the pin.
            raise PlanError(f"include directory {path} is outside {name}'s interface tree {abi_tree}")
        joined = roots[name] / relative
        if not platform_closures.contained_under(roots[name], joined):
            raise PlanError(f"include directory {path} is not confined to its dependency")
        return str(joined)
    if path.startswith("@build/"):
        raise PlanError(f"closure names an unmapped build-tree include directory: {path}")
    if path.startswith("@system/"):
        return system_include(path)
    match = re.match(r"@external/(?P<name>[A-Za-z0-9_.-]+)/(?P<root>[^/]+)(?:/(?P<rel>.*))?\Z", path)
    if match:
        root = roots.get(match.group("name"))
        if root is None:
            raise PlanError(f"include directory {path} names a dependency with no prepared source")
        entry = deps.get(match.group("name"))
        if entry is None or match.group("root") != entry["root"]:
            raise PlanError(f"include directory {path} is not at the root the closures pin")
        joined = root / confined_relative(path, match.group("rel") or "")
        if not platform_closures.contained_under(root, joined):
            raise PlanError(f"include directory {path} is not confined to its dependency")
        return str(joined)
    if path.startswith("@") or not platform_closures.safe_relative_path(path):
        raise PlanError(f"include directory is not a mirror-relative path: {path}")
    candidate = mirrored(repo, path, confined=True)
    if not candidate.is_dir():
        raise PlanError(f"include directory {path} is not in the landed mirror")
    return str(candidate)


def in_tree_abi_violations(name: str, target: str, closure_definitions: list[str],
                           in_tree_definitions: list[str] | None) -> str | None:
    """Why a target's exported ABI configuration differs from the in-tree build."""
    prefix = DEPENDENCIES[name]["abi_definition_prefix"]
    if in_tree_definitions is None:
        return (f"{target} links {name}, but the build passed no in-tree interface definitions "
                f"to compare its {prefix}* configuration with")
    exported = sorted(d for d in closure_definitions if d.startswith(prefix))
    built = sorted(d for d in in_tree_definitions if d.startswith(prefix))
    if exported != built:
        return (f"{target} was exported with {prefix}* definitions {exported}, "
                f"but the in-tree {name} carries {built}")
    return None


def declared_dependencies(declared: list[dict[str, Any]], units: list[tuple[str, dict[str, Any]]],
                          closure_pinned: set[str]) -> dict[str, dict[str, Any]]:
    """The pinned dependencies declared targets link that no closure pins.

    A declared target (provenance/framework/units.json) may link a third-party
    target only through a `cmake` recipe. When a closure pins that dependency
    the closure's pin is used; otherwise the recipe must carry its own `pin`
    (a full commit) and `source`, and the checkout is fetched at exactly that
    commit. A link to a target no recipe provides is refused by
    plan_declared_targets.
    """
    closure_targets = {target["name"] for _, closure in units for target in closure.get("targets", [])}
    declared_names = {target["name"] for target in declared}
    provided = {target: name for name, recipe in DEPENDENCIES.items() for target in recipe.get("provides", [])}
    found: dict[str, dict[str, Any]] = {}
    for target in declared:
        for link in target["link_targets"]:
            if link in closure_targets or link in declared_names or link not in provided:
                continue
            name = provided[link]
            recipe = DEPENDENCIES[name]
            if recipe["kind"] != "cmake":
                raise PlanError(f"{framework_ports.UNITS}: {target['name']} links {link}, but a declared target "
                                f"links third-party code only through a cmake recipe, and {name} is {recipe['kind']}")
            if name in closure_pinned or name in found:
                continue
            pin, source = recipe.get("pin"), recipe.get("source")
            if not SHA40.match(str(pin)) or not isinstance(source, str) or not source:
                raise PlanError(f"{framework_ports.UNITS}: {target['name']} links {link}, but no closure pins "
                                f"{name} and its recipe names no pinned commit and source")
            found[name] = {"pin": pin, "source": source, "asset_sha256": None, "root": pin, "files": {}}
    return found


def plan_declared_targets(repo: Path, declared: list[dict[str, Any]], units: list[tuple[str, dict[str, Any]]],
                          planned: dict[str, tuple[str, dict[str, Any]]], unit_definitions: dict[str, list[str]],
                          provided: dict[str, str], closure_pinned: set[str],
                          declared_deps: dict[str, dict[str, Any]], source_options: dict[str, list[str]],
                          unit_rows: list[dict[str, Any]], attached: set[str],
                          compiled_paths: set[str]) -> list[dict[str, Any]]:
    """Plan the targets provenance/framework/units.json declares; returns the executables.

    Static libraries are appended to `unit_rows` as new units, after the
    closures' units and in declaration order, so each links only units built
    before it. A declared target compiles exactly its declared sources, each
    of which its ledger row adds to it (framework_ports.units_errors). It
    compiles with its declared include directories and definitions plus, for
    every mirrored library target it links, that target's include directories
    and its unit's interface definitions: what an installed consumer of that
    unit is given. Nothing about it is read from the sources.
    """
    closure_units = {unit for unit, _ in units}
    declared_units: dict[str, list[dict[str, Any]]] = {}
    executables: list[dict[str, Any]] = []
    where = framework_ports.UNITS
    last_unit = None
    for target in declared:
        name, kind = target["name"], target["type"]
        if name in planned:
            raise PlanError(f"{where}: {name} is already a mirrored target of unit {planned[name][0]}")
        if name in provided:
            raise PlanError(f"{where}: {name} is a target the {provided[name]} recipe provides")
        if kind == "STATIC_LIBRARY" and target["unit"] in closure_units:
            raise PlanError(f"{where}: {name} declares unit {target['unit']}, which a closure describes; "
                            "a declared library builds in a new unit, and a source joins a closure target "
                            "through its ledger row")
        if kind == "STATIC_LIBRARY" and target["unit"] in declared_units and target["unit"] != last_unit:
            # Units link in declaration order; a unit split around another
            # could link it both ways.
            raise PlanError(f"{where}: the targets of unit {target['unit']} are not declared together")
        last_unit = target["unit"] if kind == "STATIC_LIBRARY" else last_unit
        include_dirs = [str(repo / FRAMEWORK_DIR / include) for include in target["include_dirs"]]
        definitions = set(target["compile_definitions"])
        internal, external, interfaces = [], [], []
        for link in target["link_targets"]:
            if link in planned:
                # Executables are never linked: framework_ports.units_errors refuses it.
                linked_unit, linked = planned[link]
                internal.append(link)
                include_dirs += [d for d in linked["include_dirs"] if d not in include_dirs]
                definitions.update(unit_definitions[linked_unit])
                interfaces += [i for i in linked["in_tree_interfaces"] if i not in interfaces]
            elif link in provided and (provided[link] in closure_pinned or provided[link] in declared_deps):
                # declared_dependencies has refused every recipe that is not a cmake build.
                external.append(link)
            else:
                raise PlanError(f"{where}: {name} links {link}, which is neither a mirrored target, a target "
                                "declared before it, nor a pinned recipe target")
        option_sources = []
        for path in target["sources"]:
            compiled_paths.add(path)
            source = path.removeprefix(f"{FRAMEWORK_DIR}/")
            if source in source_options:
                option_sources.append({"source": str(repo / path), "options": source_options[source]})
                attached.add(source)
        row = {
            "name": name,
            "type": kind,
            "declared": True,
            "sources": [str(repo / path) for path in target["sources"]],
            "source_compile_options": option_sources,
            "include_dirs": include_dirs,
            "compile_definitions": sorted(definitions),
            "internal_links": internal,
            "external_links": external,
            "skia": False,
            "skia_asset_sha256": None,
            "in_tree_interfaces": interfaces,
        }
        if kind == "EXECUTABLE":
            executables.append(row)
            planned[name] = ("", row)
        else:
            declared_units.setdefault(target["unit"], []).append(row)
            planned[name] = (target["unit"], row)
            unit_definitions[target["unit"]] = sorted(
                set(unit_definitions.get(target["unit"], [])) | definitions)
    for unit, targets in declared_units.items():
        unit_rows.append({"name": unit, "targets": targets, "declared": True,
                          "compile_definitions": unit_definitions[unit]})
    return executables


def platform_build_receipt(receipt: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """Render from a record whose Pulp commit has a ``PLATFORM_BUILD_INFO_VERSIONS`` entry.

    Publishing an indexed platform record requires that version-table entry. A
    missing entry intentionally keeps the historical receipt SDK version.
    """
    build_receipt = {**receipt, "pulp_sha": record["pulp_sha"]}
    version = PLATFORM_BUILD_INFO_VERSIONS.get(record["pulp_sha"])
    if version is not None:
        build_receipt["build_info_version"] = version
    return build_receipt


def select_popup_sources(repo: Path, target: str, platform: str, sources: list[str]) -> list[str]:
    """Select the native Windows popup when both backends are in the closure."""
    native = str(repo / FRAMEWORK_DIR / "core/platform/platform/win/popup_window_win.cpp")
    fallback = str(repo / FRAMEWORK_DIR / "core/platform/src/popup_window_stub.cpp")
    if target == "pulp-platform" and platform.startswith("windows-") and native in sources:
        return [source for source in sources if source != fallback]
    return sources


def plan(repo: Path, deps_dir: Path, generated_dir: Path, skia_dir: Path | None,
         skia_asset_sha256: str | None = None,
         in_tree_definitions: dict[str, list[str]] | None = None,
         platform: str = RECEIPT_PLATFORM) -> dict[str, Any]:
    repo = repo.resolve()
    if platform not in framework_ports.PLATFORMS:
        raise PlanError(f"unknown platform {platform!r}; known: {list(framework_ports.PLATFORMS)}")
    try:
        listed = platform_closures.index(repo)
    except platform_closures.RecordError as error:
        raise PlanError(str(error)) from error
    if platform != RECEIPT_PLATFORM and platform not in listed:
        raise PlanError(f"no verified closure for platform {platform}: the landed closures describe "
                        f"{RECEIPT_PLATFORM}, and {platform_closures.INDEX} lists no record for it")
    if platform == RECEIPT_PLATFORM and platform not in listed \
            and platform_closures.record_present(repo, platform):
        raise PlanError(f"{platform_closures.ROOT}/{platform}/record.json exists but "
                        f"{platform_closures.INDEX} lists no record for it")
    receipt_path, receipt = newest_receipt(repo)
    file_count = (verify_framework_identity(repo, receipt_path, receipt) if transferred(repo)
                  else verify_mirror_identity(repo, receipt))
    _, ports_added, ports_removed, scopes = (framework_file_set_scoped(repo) if transferred(repo)
                                             else (set(), {}, set(), {}))
    declared, declared_errors = (framework_ports.declared_units(repo, ports_added, scopes) if transferred(repo)
                                 else ([], []))
    if declared_errors:
        raise PlanError(declared_errors[0])
    # The ledger replayed without errors above, so these rows are well formed.
    target_overrides = (framework_ports.platform_targets(framework_ports.load(repo)[0]) if transferred(repo) else {})
    adding_rows = ports_added
    ports_added = {path: {**row, "target": framework_ports.target_on(target_overrides, path, row, platform)}
                   for path, row in ports_added.items()}
    def units_for(target_platform: str) -> tuple[dict[str, Any] | None, list[tuple[str, dict[str, Any]]]]:
        """Select an indexed closure, or the receipt fallback when no record exists."""
        if target_platform == RECEIPT_PLATFORM and target_platform not in listed:
            if platform_closures.record_present(repo, target_platform):
                raise PlanError(f"{platform_closures.ROOT}/{target_platform}/record.json exists but "
                                f"{platform_closures.INDEX} lists no record for it")
            return None, load_closures(repo, receipt)
        try:
            record, target_units = platform_closures.load_record(repo, target_platform)
        except platform_closures.RecordError as error:
            raise PlanError(str(error)) from error
        return record, dependency_order(target_units)

    selected_record, units = units_for(platform)
    if selected_record is None:
        build_receipt = receipt
    else:
        if skia_asset_sha256 is not None and selected_record["renderer_asset"]["sha256"] != skia_asset_sha256:
            raise PlanError(f"the {platform} record links renderer asset {selected_record['renderer_asset']['sha256']}, "
                            f"but Vellum locks {skia_asset_sha256}")
        # The build-info header Pulp generated names the commit the platform was exported at.
        build_receipt = platform_build_receipt(receipt, selected_record)
    # Every compiled row names a target some closure builds or units.json
    # declares, whatever its scope: a row scoped away from this platform is
    # still checked here, since no other lane builds it yet.
    known_targets = ({target["name"] for _, closure in units for target in closure.get("targets", [])}
                     | {target["name"] for target in declared})
    unknown_rows = {path: row["target"] for path, row in ports_added.items()
                    if row["target"] is not None and row["target"] not in known_targets}
    other_targets: dict[str, set[str]] = {}
    if unknown_rows:
        try:
            indexed = platform_closures.index(repo)
            other_platforms = set().union(*(scopes[path] for path in unknown_rows)) - {platform}
            for other in sorted(other_platforms):
                if other not in indexed and other != RECEIPT_PLATFORM:
                    continue
                _, other_units = units_for(other)
                other_targets[other] = {target["name"] for _, closure in other_units
                                        for target in closure.get("targets", [])
                                        if target.get("type") == "STATIC_LIBRARY"}
        except platform_closures.RecordError as error:
            raise PlanError(str(error)) from error
    unknown = sorted(f"{path} (target {target})" for path, target in unknown_rows.items()
                     if platform in scopes[path]
                     or not (recorded := scopes[path] - {platform})
                     or not recorded.issubset(other_targets)
                     or not all(framework_ports.target_on(target_overrides, path, adding_rows[path], other)
                                in other_targets[other] for other in recorded))
    if unknown:
        raise PlanError("the ports ledger adds sources to targets no closure builds and "
                        f"{framework_ports.UNITS} does not declare: {unknown[:5]}")
    ledger = (ports_added, scopes)
    all_ledger_added = set(ports_added)
    # A ledger-added source or declared target is planned only on its platforms.
    ports_added = {path: row for path, row in ports_added.items()
                   if not framework_ports.compiled(path) or framework_ports.compiled_on(scopes, path, platform)}
    declared = [target for target in declared if platform in framework_ports.platforms_of(target)]
    source_options = source_compile_options_for(repo, receipt, units, platform, ledger,
                                                selected_record=selected_record)
    attached: set[str] = set()
    ported_targets: set[str] = set()
    deps = external_dependencies(units)
    closure_pinned = set(deps)
    declared_deps = declared_dependencies(declared, units, closure_pinned)
    content_equivalence: list[dict[str, Any]] = []
    roots = prepare_dependencies({**deps, **declared_deps}, deps_dir, skia_dir, skia_asset_sha256, repo,
                                 content_equivalence)
    binding = skia_include_binding(repo, {**deps, **declared_deps}, skia_asset_sha256)
    if binding is not None and skia_dir is not None:
        check_skia_include_roots(skia_dir, binding[0], binding[1], emitted_skia_include_roots(
            [closure.get("targets", []) for _, closure in units] + [declared]))
    generated = prepare_generated(repo, build_receipt, units, generated_dir)
    # GPU device types are not part of the installed surface: the installed
    # copy of each choke header carries an #error guard (gpu_surface_guard.py).
    try:
        gpu_guard = gpu_surface_guard.write_guard(repo, generated_dir / "gpu-surface-guard")
    except gpu_surface_guard.GuardError as error:
        raise PlanError(str(error)) from error
    if "vellum-gpu-runtime" in deps and not gpu_guard["headers"]:
        raise PlanError("the closures pin vellum-gpu-runtime, but no mirrored header was found to guard")
    binary_dir_token = "@VELLUM_MIRROR_BINARY_DATA_DIR@"

    provided = {target: name for name, recipe in DEPENDENCIES.items() for target in recipe.get("provides", [])}
    unit_rows = []
    planned: dict[str, tuple[str, dict[str, Any]]] = {}
    all_targets: dict[str, str] = {}
    for unit, closure in units:
        for target in closure.get("targets", []):
            if target["name"] in all_targets:
                raise PlanError(f"target {target['name']} appears in two units")
            all_targets[target["name"]] = unit
    for unit, closure in units:
        targets = []
        static_in_tree = False
        for target in closure.get("targets", []):
            name = target["name"]
            if target.get("type") != "STATIC_LIBRARY":
                raise PlanError(f"{unit}/{name}: only static mirrored targets are packaged")
            sources = []
            for source in target.get("sources", []):
                candidate = mirrored(repo, source, confined=selected_record is not None)
                generated_source = None
                if source == "@build/core/view/web_compat_preludes_gen.cpp":
                    generated_source = generated["prelude_dir"] / "web_compat_preludes_gen.cpp"
                if generated_source is not None:
                    if not generated_source.is_file():
                        raise PlanError(f"{unit}/{name}: generated source {source} was not produced")
                    sources.append(str(generated_source))
                    continue
                if ledger_removed(repo, source, ports_removed):
                    continue
                if not candidate.is_file():
                    raise PlanError(f"{unit}/{name}: source {source} is not in the landed mirror; "
                                    "port it through the ledger first")
                ledger_path = candidate.relative_to(repo).as_posix() if transferred(repo) else None
                if ledger_path in all_ledger_added and ledger_path not in ports_added:
                    raise PlanError(f"{unit}/{name}: {platform}'s closure compiles {ledger_path}, whose ledger "
                                    f"scope leaves out {platform}; scope it to {platform}")
                if ledger_path in ports_added:
                    if ports_added[ledger_path]["target"] not in (name, None):
                        raise PlanError(f"{unit}/{name}: {platform}'s closure compiles {ledger_path} in {name}, "
                                        f"but its ledger row adds it to {ports_added[ledger_path]['target']}")
                    continue  # the ledger row adds it to this target below
                if candidate.suffix in SOURCE_SUFFIXES:
                    sources.append(str(candidate))
            # Sources the ports ledger added to this target: the closures do
            # not know them, so the ledger row is what gets them compiled.
            ported = sorted(path for path, row in ports_added.items() if row["target"] == name)
            sources.extend(str(repo / path) for path in ported)
            ported_targets.update(ported)
            if name == "pulp-platform" and platform.startswith("macos-"):
                # Older closures need the ledger fallbacks. Native macOS
                # implementations in the selected closure own the same symbols.
                platform_dir = repo / FRAMEWORK_DIR / "core/platform"
                for native, fallback in (
                    ("platform/mac/file_drag_mac.mm", "src/file_drag_stub.cpp"),
                    ("platform/mac/popup_window_mac.mm", "src/popup_window_stub.cpp"),
                ):
                    native_source = str(platform_dir / native)
                    fallback_source = str(platform_dir / fallback)
                    if native_source in sources and fallback_source in sources:
                        sources.remove(fallback_source)
            sources = select_popup_sources(repo, name, platform, sources)
            include_dirs = [map_include(p, repo, roots, generated, binary_dir_token, deps) for p in target.get("include_dirs", [])]
            # Compilable inputs the closure attributes to a dependency whose
            # headers only this target reads are compiled into it.
            dep_names = {
                m.group(1) for p in target.get("include_dirs", [])
                if (m := re.match(r"@external/([A-Za-z0-9_.-]+)/", p))
            }
            for dep in sorted(dep_names):
                if DEPENDENCIES[dep]["kind"] != "sources":
                    continue
                for relative in sorted(deps[dep]["files"]):
                    if Path(relative).suffix in SOURCE_SUFFIXES:
                        sources.append(str(roots[dep] / relative))
            internal, external = [], []
            for link in target.get("link_targets", []):
                if link in GENERATOR_UTILITY_TARGETS:
                    continue
                if link in all_targets:
                    internal.append(link)
                elif link in provided:
                    if provided[link] not in closure_pinned:
                        # A dependency built from source still has to be fetched.
                        raise PlanError(f"{unit}/{name} links {link}, but no closure pins {provided[link]}")
                    external.append(link)
                else:
                    raise PlanError(f"{unit}/{name} links {link}, which is neither mirrored nor a recipe target")
            skia = [row for row in target.get("external_link_inputs", []) if row.get("dependency") == "skia"]
            for row in skia:
                # The target links the archive Vellum locks: exactly, or an
                # attested one its closure's pinned files were proven against.
                check_skia_link(row, f"{unit}/{name}", skia_asset_sha256, content_equivalence)
            others = [row for row in target.get("external_link_inputs", []) if row.get("dependency") != "skia"]
            if others:
                raise PlanError(f"{unit}/{name} has external link inputs with no recipe: {others}")
            in_tree_interfaces = []
            static_deps = {provided[link] for link in external if DEPENDENCIES[provided[link]]["kind"] == "in-tree"}
            static_in_tree = static_in_tree or bool(static_deps)
            header_deps = {found[0] for p in target.get("include_dirs", [])
                           if (found := in_tree_include_dependency(p)) is not None}
            for dep in sorted(static_deps | header_deps):
                problem = in_tree_abi_violations(
                    dep, f"{unit}/{name}", target.get("compile_definitions", []),
                    (in_tree_definitions or {}).get(dep))
                if problem:
                    raise PlanError(problem)
                in_tree_interfaces.append(DEPENDENCIES[dep]["interface_target"])
            option_sources = []
            for source in target.get("sources", []):
                if source in source_options:
                    if not ledger_removed(repo, source, ports_removed):
                        option_sources.append({"source": str(mirrored(repo, source, confined=selected_record is not None)),
                                               "options": source_options[source]})
                    attached.add(source)
            for path in ported:
                source = path.removeprefix(f"{FRAMEWORK_DIR}/")
                if source in source_options:
                    option_sources.append({"source": str(repo / path), "options": source_options[source]})
                    attached.add(source)
            targets.append({
                "name": name,
                "sources": sources,
                "source_compile_options": option_sources,
                "include_dirs": include_dirs,
                "compile_definitions": with_respelled_definitions(target.get("compile_definitions", [])),
                "internal_links": internal,
                "external_links": external,
                "skia": bool(skia),
                # The archive actually linked: the locked one, which check_skia_link
                # proved is the closure's own or content-equivalent to it.
                "skia_asset_sha256": skia_asset_sha256 if skia else None,
                "in_tree_interfaces": in_tree_interfaces,
            })
            planned[name] = (unit, targets[-1])
        # VellumMirror.cmake links a unit's third-party targets into
        # vellum-skia-dawn-provider when any of its targets uses Skia, and into
        # the unit's own dylib otherwise. An in-tree static target linked into
        # a unit dylib would be a second copy beside the provider's; header-only
        # use carries no objects, so it is exempt.
        if static_in_tree and not any(t["skia"] for t in targets):
            raise PlanError(
                f"{unit} links an in-tree dependency but does not route into "
                "vellum-skia-dawn-provider; its own dylib would carry a second copy")
        unit_rows.append({
            "name": unit,
            "targets": targets,
            "compile_definitions": with_respelled_definitions(closure.get("compile_definitions", [])),
        })
    unit_definitions = {row["name"]: row["compile_definitions"] for row in unit_rows}
    executables = plan_declared_targets(repo, declared, units, planned, unit_definitions, provided,
                                        closure_pinned, declared_deps, source_options, unit_rows, attached,
                                        ported_targets)
    uncompiled = sorted(f"{path} (target {row['target']})" for path, row in ports_added.items()
                        if row["target"] is not None and path not in ported_targets)
    if uncompiled:
        raise PlanError("the ports ledger adds sources to targets no closure builds and "
                        f"{framework_ports.UNITS} does not declare: {uncompiled[:5]}")
    unattached = sorted(set(source_options) - attached)
    if unattached:
        raise PlanError(f"per-source compile options name sources no mirrored target compiles: {unattached}")
    cmake_deps = {
        name: {"dir": str(dependency_source_dir(name, roots[name])),
               "options": DEPENDENCIES[name].get("options", {}),
               "provides": DEPENDENCIES[name].get("provides", []),
               "cxx_options": DEPENDENCIES[name].get("cxx_options", [])}
        for name in sorted(roots) if DEPENDENCIES[name]["kind"] == "cmake"
    }
    choc_headers = sorted(rel for rel in deps.get("choc", {}).get("files", {}))
    # Every fetched dependency ships compiled into or alongside the package,
    # so its license travels with it.
    licenses = {}
    for name in sorted(roots):
        # The archive's notices ship with it; an in-tree project is this
        # repository's own code under its license.
        if DEPENDENCIES[name]["kind"] in ("archive", "in-tree"):
            continue
        found = sorted(
            str(path) for path in roots[name].iterdir()
            if path.is_file() and re.match(r"(?i)(license|copying|notice)", path.name)
        )
        if not found:
            raise PlanError(f"{name}@{({**deps, **declared_deps})[name]['pin'][:12]} carries no license file")
        licenses[name] = found
    return {
        "schema": PLAN_SCHEMA,
        "receipt": receipt_path,
        "export_id": receipt["export_id"],
        "pulp_sha": receipt["pulp_sha"],
        "mirror_sha": receipt["mirror_sha"],
        "mirror_tree": receipt["mirror_tree"],
        "mirror_files_verified": file_count,
        "framework_native_edits": framework_native_edits(repo) if transferred(repo) else [],
        "framework_ports": {"added": sorted(ports_added), "removed": sorted(ports_removed)},
        "framework_units": [target["name"] for target in declared],
        "native_preludes": generated["native_preludes"],
        "closures": ([unit["closure_manifest"] for unit in receipt["units"]] if selected_record is None
                     else [unit["closure_manifest"] for unit in selected_record["units"]]),
        "dependencies": {name: {"pin": entry["pin"], "source": entry["source"],
                                 "files_verified": len(entry["files"])}
                          for name, entry in sorted({**deps, **declared_deps}.items())},
        # Present only when a closure was accepted by content, so plans for an
        # exactly matching archive are unchanged.
        **({"renderer_content_equivalence": content_equivalence} if content_equivalence else {}),
        "cmake_dependencies": cmake_deps,
        "licenses": licenses,
        "choc_root": str(roots["choc"]) if "choc" in roots else None,
        "choc_headers": choc_headers,
        "source_dir": str(repo / (FRAMEWORK_DIR if transferred(repo) else MIRROR_DIR)),
        "root_namespace": "vellum" if transferred(repo) else "pulp",
        "build_info_dir": str(generated["build_info_dir"]),
        "binary_data": generated["binary_data"],
        "source_compile_options": source_options,
        "units": unit_rows,
        "executables": executables,
        "gpu_guard": gpu_guard,
        # Only a platform with its own record names it, so the receipt platform's plan is unchanged.
        **({} if selected_record is None else {"platform": platform,
                                      "platform_record": f"{platform_closures.ROOT}/{platform}/record.json",
                                      "platform_pulp_sha": selected_record["pulp_sha"]}),
    }


def cmake_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$") + '"'


# Whether the filesystem that supplied the plan's paths separates them with a
# backslash. A test sets it to model the other host.
HOST_IS_WINDOWS = os.name == "nt"


def cmake_path(value: str) -> str:
    """A filesystem path as a quoted CMake string, with forward slashes.

    CMake reads a backslash in an unquoted list element as an escape, and a
    Windows host's paths (drive, UNC or relative) reach add_library() that way,
    so every path the plan writes goes through here and not cmake_quote.

    The separator is converted by the filesystem that supplied the path. On a
    POSIX host a backslash is a filename character, and CMake cannot write it
    in a path, so the plan is refused instead of naming a different directory.
    """
    if "\\" in value:
        if not HOST_IS_WINDOWS:
            raise PlanError(f"a path with a backslash cannot be written to the CMake plan: {value!r}")
        value = value.replace("\\", "/")
    return cmake_quote(value)


def cmake_path_list(name: str, values: list[str]) -> list[str]:
    return [f"set({name}"] + [f"    {cmake_path(v)}" for v in values] + [")"]


def cmake_path_suffix_regex(relative: str) -> str:
    """A CMake regular expression matching a path that ends in `/<relative>`."""
    return "/" + re.sub(r"([][.+*?^$()|\\])", r"\\\1", relative) + "$"


def cmake_list(name: str, values: list[str]) -> list[str]:
    return [f"set({name}"] + [f"    {cmake_quote(v)}" for v in values] + [")"]


def write_cmake(build_plan: dict[str, Any], output: Path) -> None:
    lines = ["# GENERATED by tools/mirror/mirror_package.py from the landed receipt; do not edit."]
    lines.append(f"set(VELLUM_MIRROR_EXPORT_ID {cmake_quote(build_plan['export_id'])})")
    # The build-info header names the commit the platform was exported at.
    origin = build_plan.get("platform_pulp_sha", build_plan["pulp_sha"])
    lines.append(f"set(VELLUM_MIRROR_ORIGIN_SHA {cmake_quote(origin)})")
    lines.append(f"set(VELLUM_MIRROR_SHA {cmake_quote(build_plan['mirror_sha'])})")
    lines.append(f"set(VELLUM_MIRROR_RECEIPT {cmake_path(build_plan['receipt'])})")
    lines.append(f"set(VELLUM_MIRROR_PLATFORM_RECORD {cmake_path(build_plan.get('platform_record', ''))})")
    lines += cmake_list("VELLUM_MIRROR_CLOSURES", build_plan["closures"])
    # The packaged units' source root: framework/ after the 8b transfer.
    lines.append(f"set(VELLUM_MIRROR_SOURCE_DIR {cmake_path(build_plan['source_dir'])})")
    lines.append(f"set(VELLUM_MIRROR_ROOT_NAMESPACE {cmake_quote(build_plan['root_namespace'])})")
    lines.append(f"set(VELLUM_MIRROR_BUILD_INFO_DIR {cmake_path(build_plan['build_info_dir'])})")
    lines.append(f"set(VELLUM_MIRROR_CHOC_ROOT {cmake_path(build_plan['choc_root'] or '')})")
    lines += cmake_path_list("VELLUM_MIRROR_CHOC_HEADERS", build_plan["choc_headers"])
    lines += cmake_list("VELLUM_MIRROR_LICENSED_DEPENDENCIES", list(build_plan["licenses"]))
    for name, files in build_plan["licenses"].items():
        key = re.sub(r"[^A-Za-z0-9]", "_", name).upper()
        lines += cmake_path_list(f"VELLUM_MIRROR_LICENSE_{key}_FILES", files)
    lines += cmake_list("VELLUM_MIRROR_DEPENDENCIES", list(build_plan["cmake_dependencies"]))
    for name, dep in build_plan["cmake_dependencies"].items():
        key = re.sub(r"[^A-Za-z0-9]", "_", name).upper()
        lines.append(f"set(VELLUM_MIRROR_DEP_{key}_DIR {cmake_path(dep['dir'])})")
        lines += cmake_list(f"VELLUM_MIRROR_DEP_{key}_OPTIONS", [f"{k}={v}" for k, v in sorted(dep["options"].items())])
        lines += cmake_list(f"VELLUM_MIRROR_DEP_{key}_PROVIDES", dep["provides"])
        lines += cmake_list(f"VELLUM_MIRROR_DEP_{key}_CXX_OPTIONS", dep["cxx_options"])
    lines += cmake_list("VELLUM_MIRROR_BINARY_DATA_TARGETS", sorted(build_plan["binary_data"]))
    for name, spec in sorted(build_plan["binary_data"].items()):
        key = re.sub(r"[^A-Za-z0-9]", "_", name).upper()
        lines.append(f"set(VELLUM_MIRROR_BINARY_{key}_NAMESPACE {cmake_quote(spec['namespace'])})")
        lines += cmake_path_list(f"VELLUM_MIRROR_BINARY_{key}_SOURCES", spec["sources"])
        lines.append(f"set(VELLUM_MIRROR_BINARY_{key}_HEADER_SHA256 {cmake_quote(spec['header_sha256'])})")
        for var, digest in sorted(spec["sources_sha256"].items()):
            lines.append(f"set(VELLUM_MIRROR_BINARY_{key}_{var}_SHA256 {cmake_quote(digest)})")
    guard = build_plan["gpu_guard"]
    lines.append(f"set(VELLUM_MIRROR_GPU_GUARD_CONFIG_DIR {cmake_path(guard['config_dir'])})")
    lines.append(f"set(VELLUM_MIRROR_GPU_GUARD_MANIFEST {cmake_path(guard['manifest'])})")
    lines.append(f"set(VELLUM_MIRROR_GPU_GUARD_COUNT {len(guard['headers'])})")
    for index, header in enumerate(guard["headers"]):
        lines.append(f"set(VELLUM_MIRROR_GPU_GUARD_{index}_INCLUDE_DIR {cmake_path(header['include_dir'])})")
        lines.append(f"set(VELLUM_MIRROR_GPU_GUARD_{index}_RELATIVE {cmake_path(header['relative'])})")
        lines.append(f"set(VELLUM_MIRROR_GPU_GUARD_{index}_COPY {cmake_path(header['copy'])})")
        lines.append(f"set(VELLUM_MIRROR_GPU_GUARD_{index}_EXCLUDE "
                     f"{cmake_quote(cmake_path_suffix_regex(header['relative']))})")
    lines += cmake_list("VELLUM_MIRROR_UNITS", [unit["name"] for unit in build_plan["units"]])
    # Executables declared in provenance/framework/units.json: built against
    # the unit libraries, never installed.
    lines += cmake_list("VELLUM_MIRROR_EXECUTABLES", [t["name"] for t in build_plan.get("executables", [])])
    groups = [(unit["name"], unit) for unit in build_plan["units"]]
    groups.append(("", {"targets": build_plan.get("executables", [])}))
    for unit_name, unit in groups:
        if unit_name:
            ukey = re.sub(r"[^A-Za-z0-9]", "_", unit_name).upper()
            lines += cmake_list(f"VELLUM_MIRROR_UNIT_{ukey}_TARGETS", [t["name"] for t in unit["targets"]])
            lines += cmake_list(f"VELLUM_MIRROR_UNIT_{ukey}_DEFINITIONS", unit["compile_definitions"])
        for target in unit["targets"]:
            tkey = re.sub(r"[^A-Za-z0-9]", "_", target["name"]).upper()
            lines += cmake_path_list(f"VELLUM_MIRROR_TARGET_{tkey}_SOURCES", target["sources"])
            includes = [
                i.replace("@VELLUM_MIRROR_BINARY_DATA_DIR@", "${VELLUM_MIRROR_BINARY_DATA_DIR}")
                for i in target["include_dirs"]
            ]
            lines.append(f"set(VELLUM_MIRROR_TARGET_{tkey}_INCLUDE_DIRS")
            for include in includes:
                if "${VELLUM_MIRROR_BINARY_DATA_DIR}" in include:
                    lines.append("    \"${VELLUM_MIRROR_BINARY_DATA_DIR}\"")
                else:
                    lines.append(f"    {cmake_path(include)}")
            lines.append(")")
            lines += cmake_list(f"VELLUM_MIRROR_TARGET_{tkey}_DEFINITIONS", target["compile_definitions"])
            lines += cmake_list(f"VELLUM_MIRROR_TARGET_{tkey}_INTERNAL_LINKS", target["internal_links"])
            lines += cmake_list(f"VELLUM_MIRROR_TARGET_{tkey}_EXTERNAL_LINKS", target["external_links"])
            lines.append(f"set(VELLUM_MIRROR_TARGET_{tkey}_SKIA {'ON' if target['skia'] else 'OFF'})")
            lines += cmake_list(f"VELLUM_MIRROR_TARGET_{tkey}_IN_TREE_INTERFACES",
                                target.get("in_tree_interfaces", []))
            option_sources = target.get("source_compile_options", [])
            lines.append(f"set(VELLUM_MIRROR_TARGET_{tkey}_OPTION_SOURCE_COUNT {len(option_sources)})")
            for index, entry in enumerate(option_sources):
                lines.append(f"set(VELLUM_MIRROR_TARGET_{tkey}_OPTION_SOURCE_{index} {cmake_path(entry['source'])})")
                lines += cmake_list(f"VELLUM_MIRROR_TARGET_{tkey}_OPTION_SOURCE_{index}_OPTIONS", entry["options"])
            lines.append(f"set(VELLUM_MIRROR_TARGET_{tkey}_UNIT {cmake_quote(unit_name)})")
            lines.append(f"set(VELLUM_MIRROR_TARGET_{tkey}_TYPE {cmake_quote(target.get('type', 'STATIC_LIBRARY'))})")
            lines.append(f"set(VELLUM_MIRROR_TARGET_{tkey}_DECLARED {'ON' if target.get('declared') else 'OFF'})")
    output.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(lines) + "\n"
    if not output.is_file() or output.read_text(encoding="utf-8") != text:
        write_utf8_lf(output, text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--deps-dir", type=Path, required=True)
    parser.add_argument("--generated-dir", type=Path, required=True)
    parser.add_argument("--skia-dir", type=Path)
    parser.add_argument("--skia-asset-sha256", help="digest of the Skia/Dawn archive Vellum locks")
    parser.add_argument("--cmake-output", type=Path, required=True)
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--platform", help="the platform key to plan for (default: from --system and "
                        "--processor, else macos-arm64); it needs a verified closure")
    parser.add_argument("--system", help="the target's CMAKE_SYSTEM_NAME")
    parser.add_argument("--processor", help="the target's CMAKE_SYSTEM_PROCESSOR")
    parser.add_argument("--apple-sdk", default="", help="the target's CMAKE_OSX_SYSROOT, for iOS")
    parser.add_argument(
        "--in-tree-definitions", action="append", default=[], metavar="NAME=DEF|DEF",
        help="an in-tree dependency's INTERFACE_COMPILE_DEFINITIONS, from the configured targets")
    args = parser.parse_args(argv)
    platform = args.platform
    if platform is None and args.system:
        try:
            platform = platform_closures.platform_of(args.system, args.processor or "", args.apple_sdk)
        except platform_closures.RecordError as error:
            print(f"vellum-mirror-package: {error}", file=sys.stderr)
            return 1
    platform = platform or RECEIPT_PLATFORM
    in_tree_definitions: dict[str, list[str]] = {}
    for item in args.in_tree_definitions:
        name, _, values = item.partition("=")
        in_tree_definitions[name] = [v for v in values.split("|") if v]
    try:
        build_plan = plan(args.repo, args.deps_dir.resolve(), args.generated_dir.resolve(),
                          args.skia_dir.resolve() if args.skia_dir else None,
                          args.skia_asset_sha256, in_tree_definitions, platform)
    except PlanError as error:
        print(f"vellum-mirror-package: {error}", file=sys.stderr)
        return 1
    write_cmake(build_plan, args.cmake_output)
    if args.json_output:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(json.dumps(build_plan, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"vellum-mirror-package: planned export {build_plan['export_id']} "
          f"({build_plan['mirror_files_verified']} mirrored files, "
          f"{sum(d['files_verified'] for d in build_plan['dependencies'].values())} pinned inputs verified)")
    for proof in build_plan.get("renderer_content_equivalence", []):
        print(f"vellum-mirror-package: {proof['dependency']} closure exported against archive "
              f"{proof['closure_asset_sha256']} validated by content against locked archive "
              f"{proof['locked_asset_sha256']} ({proof['files_verified']} pinned files identical, "
              f"{proof['header_root']} tree {proof['header_tree_sha256']} of {proof['header_file_count']} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
