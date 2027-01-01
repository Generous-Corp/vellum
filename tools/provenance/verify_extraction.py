#!/usr/bin/env python3
"""Verify immutable extraction history and the active-source boundary.

The historical cut manifest and filter maps describe the original projection.
They are verified against the preserved seed commit, not against HEAD. HEAD is
checked independently in two scopes (Decision 0010):

- Vellum-native roots must contain no Pulp namespace, Pulp package or target
  name, audio/plug-in SDK reference, or byte copy of any Pulp-origin blob.
- The mirror root holds Pulp framework source exported by automation. Every
  mirrored file must match an append-only blob-origin record, and no mirrored
  file may carry an audio, plug-in, host, or product edge. The Pulp namespace
  is permitted there because mirrored bytes stay identical to their origin.
"""

from __future__ import annotations

import argparse
import tempfile
import contextlib
import hashlib
import importlib.util
import itertools
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable


FILTERED_SEED = "e4f8c96fcfd19bac433252c36fdf5bfa681e6d25"
EXPECTED_SOURCE = "2ccff748f0d59da34b01ce1fbceabcf19f452731"
EXPECTED_HASHES = {
    "cut-manifest.json": "c2b392afa4c6a05d3079e31e24e21275b9a72e058adb4036539c7f5634e2d78d",
    "cut-paths.txt": "efe6dbb8d517bdee801dcc37ab4dd4a9a08868618e870acd9101a195d6caa753",
    "filter-repo-commit-map.txt": "c2bfb2665fbecfdab2407c02143bea0f8bf9d18cc779abb12293ff29b7f909c7",
    "filter-repo-ref-map.txt": "ef7546204c7bcbdffbd7bee4d234a2956a201bf51a287de1385afe9a15b01582",
}
EXPECTED_ACTIVE_ROOTS = (
    "CMakeLists.txt",
    "apps",
    "authoring",
    "bindings",
    "cli",
    "cmake",
    "foundation",
    "gpu-runtime",
    "graphics",
    "packages/vellum-design-ir",
    "packages/vellum-swift",
    "packages/vellum-ui",
    "rmlui",
    "runtime",
    "scripts",
    "templates",
)
MIRROR_ROOT = "mirror/"
# Decision 0010 option (a), M2 8b: the renamed, formerly mirrored units live in
# this native root. Its content is proved once, at the transfer commit, by the
# transfer record; from then on it is ordinary editable Vellum source under its
# own content regime (verify_framework below).
FRAMEWORK_ROOT = "framework/"
FRAMEWORK_TRANSFER_RECORD = "provenance/framework/transfer.json"
# framework/external/ is third-party source: the census and the name-debt
# ratchet skip it, so its bytes are pinned instead. A file there must hold its
# transfer-record blob, or the to_blob of the last entry for it in this
# append-only list, which is how a third-party update lands.
FRAMEWORK_EXTERNAL_UPDATES = "provenance/framework/external-updates.json"
FRAMEWORK_EXTERNAL_UPDATE_KEYS = {"path", "from_blob", "to_blob", "reason", "dependency", "version"}
# The file set of framework/ is the transfer record's paths, minus the removed
# rows of this append-only ledger, plus its added rows. Each row names where
# the file came from: a Pulp path and commits, proved against a Pulp checkout,
# or `native` for a file Vellum wrote. tools/mirror/framework_ports.py reads
# and replays it for this verifier and for the mirror build plan.
FRAMEWORK_PORTS_TOOL = Path(__file__).resolve().parents[1] / "mirror" / "framework_ports.py"
# The port respell table (provenance/framework/respell.json): Pulp names a
# framework/ file carries under a Vellum spelling. tools/mirror/port_respell.py
# reads and recognises it; this module proves it.
PORT_RESPELL_TOOL = Path(__file__).resolve().parents[1] / "mirror" / "port_respell.py"
FRAMEWORK_VELLUM_DECLARATION = re.compile(r"namespace\s+vellum(?![A-Za-z0-9_])|(?<![A-Za-z0-9_])vellum\s*::")
# The rules the framework transfer is judged by. A change that introduces the
# transfer record may touch none of them, so the rename tool and checks that
# judge it are the ones already landed.
FRAMEWORK_RULE_PATHS = (
    # Whole directories: a file added beside a rule (a tools/provenance/
    # module that shadows a standard one, a new workflow) changes the rules.
    "tools/mirror/",
    "tools/provenance/",
    ".github/workflows/",
    "provenance/active-source-boundary.json",
    "scripts/install_core.py",
)
FRAMEWORK_TRANSFER_DECISION = "Decision 0010, option (a): the renamed units move from mirror/ to framework/ (M2 8b)"
FRAMEWORK_TRANSFER_SCHEMA = "vellum.framework-transfer.v1"
FRAMEWORK_NAME_DEBT = "provenance/framework-name-debt.json"
# The native name rules framework/ carries as a counted debt until 8c respells
# its kept PULP_* macros, pulp-* targets and plug-in-host prose.
FRAMEWORK_RATCHETED_RULES = ("pulp-package-or-target", "audio-plugin-sdk", "pulp-public-namespace")
MIRROR_ORIGIN_RECORDS = "provenance/mirror/blob-origins.json"
MIRROR_ORIGIN_SCHEMA = "vellum.mirror-blob-origins.v1"
MIRROR_DECISION = "decisions/0010-mirror-extracted-pulp-framework-source.md"
MIRROR_RECORD_KEYS = {
    "mirror_path",
    "git_blob_sha",
    "pulp_commit",
    "pulp_path",
    "export_receipt",
}
EXPECTED_RULES = {
    "retired_paths_at_active_tip": 0,
    "native_files_matching_pulp_origin_blobs": 0,
    "mirror_files_without_matching_origin_record": 0,
    "mirror_files_without_pulp_identity_proof": 0,
    "mirror_origin_records_naming_unlanded_receipts": 0,
    "native_forbidden_namespace_or_product_references": 0,
    "mirror_audio_plugin_host_or_product_edges": 0,
    "open_extraction_debts": 0,
}
EXPECTED_RETIRED_PREFIXES = (
    "core/",
    "external/fonts/",
    "external/nanosvg/",
    "packages/pulp-import-ir/",
    "tools/figma-plugin/",
)
# Which files are text, and the Pulp names native source refuses, are shared
# with the SDK installer's payload scan (content_scan_policy.py).
CONTENT_SCAN_POLICY_PATH = Path(__file__).with_name("content_scan_policy.py")
_POLICY_SPEC = importlib.util.spec_from_file_location("content_scan_policy", CONTENT_SCAN_POLICY_PATH)
assert _POLICY_SPEC and _POLICY_SPEC.loader
content_scan_policy = importlib.util.module_from_spec(_POLICY_SPEC)
_POLICY_SPEC.loader.exec_module(content_scan_policy)
RENAMED_MIRROR_RULE = "renamed-mirror-namespace"
_ALL_NATIVE_PATTERNS = content_scan_policy.compiled_text_patterns()
# The renamed-mirror rule has its own, wider scope (scan_renamed_mirror below).
FORBIDDEN_ACTIVE_PATTERNS = {n: p for n, p in _ALL_NATIVE_PATTERNS.items() if n != RENAMED_MIRROR_RULE}
RENAMED_MIRROR_PATTERN = _ALL_NATIVE_PATTERNS[RENAMED_MIRROR_RULE]
# Where a copied, renamed mirror file must not land: every native root, plus
# the trees outside the active inventory that still hold Vellum source.
RENAMED_MIRROR_SCAN_ROOTS = EXPECTED_ACTIVE_ROOTS + ("components", "product", "tools", "web")
# Paths that must spell the forbidden names: the consumer built against the
# installed mirror, and the policy, its installer copy and their tests.
RENAMED_MIRROR_EXEMPT_PREFIXES: tuple[str, ...] = (
    # The design-import entry point wraps the mirrored design-import unit, so it
    # names that unit's headers and namespace. Each prefix ends in "/", so it
    # matches the folder and everything below it, never a sibling whose name
    # merely starts the same way.
    "authoring/design_pipeline/",
    # The RmlUi PluginView entry point wraps the mirrored view unit, so it
    # names that unit's headers and namespace.
    "rmlui/plugin_view/",
    # The browser host implements framework classes (the frame loop, the
    # clipboard), so it opens their namespaces.
    "web/host/",
)
# The framework units' behavior tests include and call the units by their
# names, so the renamed-mirror rule does not read them. A test only consumes:
# it may hold flat files of the shapes below and may not open a `vellum`
# namespace, so no framework source can be kept here under a test's name. The
# native name rules, the normalized-copy quarantine and the collision census
# still read this tree.
FRAMEWORK_TEST_ROOT = "tools/framework-tests/"
FRAMEWORK_TEST_FILE = re.compile(r"(?:[a-z0-9_]+_test\.(?:cpp|mm)|[a-z0-9_]+\.hpp|CMakeLists\.txt|README\.md)")
FRAMEWORK_TEST_NAMESPACE = re.compile(r"\bnamespace\s+vellum\b")


def _strip_cxx_comments(text: str) -> str:
    """Blank C/C++ comments while preserving newlines and string literals."""
    chars = list(text)
    i = 0
    state = "code"
    while i < len(chars):
        if state == "code":
            if chars[i] == '"':
                state = "string"
                i += 1
                continue
            if chars[i] == "'":
                state = "char"
                i += 1
                continue
            if chars[i:i + 2] == ["/", "/"]:
                chars[i:i + 2] = [" ", " "]
                i += 2
                while i < len(chars) and chars[i] != "\n":
                    chars[i] = " "
                    i += 1
                continue
            if chars[i:i + 2] == ["/", "*"]:
                chars[i:i + 2] = [" ", " "]
                i += 2
                state = "block_comment"
                continue
            i += 1
            continue
        if state == "block_comment":
            if chars[i:i + 2] == ["*", "/"]:
                chars[i:i + 2] = [" ", " "]
                i += 2
                state = "code"
                continue
            if chars[i] != "\n":
                chars[i] = " "
            i += 1
            continue
        if chars[i] == "\\":
            i += 2
        elif (state == "string" and chars[i] == '"') or (state == "char" and chars[i] == "'"):
            state = "code"
            i += 1
        else:
            i += 1
    return "".join(chars)


# CMake commands the test directory may not invoke: a library could be linked
# into something that ships, and the others reach code this check cannot read.
FRAMEWORK_TEST_CMAKE_REFUSED = {
    "add_library": "framework-test-library",
    "cmake_language": "framework-test-cmake-indirection",
    "include": "framework-test-cmake-indirection",
    "add_subdirectory": "framework-test-cmake-indirection",
    "export": "framework-test-cmake-indirection",
}
# A qualified out-of-line function definition (`void vellum::view::X::f() {`,
# or the same through a namespace alias): a test defines its own functions
# unqualified, so any qualified definition is refused.
FRAMEWORK_TEST_QUALIFIED_DEFINITION = re.compile(
    r"(?ms)^[ \t]*(?:[\w:<>,*&\t ]+[\s*&])?(?:::)?\w+(?:[ \t]*::[ \t]*~?\w+)+[ \t]*"
    r"\([^;{}]*\)[^;{}]*\{")
RENAMED_MIRROR_EXEMPT_PATHS = {
    # The consumer built against the installed mirror, file by file: a new
    # file under tools/mirror/consumer/ is scanned like any other.
    "tools/mirror/consumer/android-installed/app.cpp",
    "tools/mirror/consumer/android-installed/window_host.cpp",
    "tools/mirror/consumer/cross_image_main.cpp",
    "tools/mirror/consumer/direct_gpu_main.cpp",
    "tools/mirror/consumer/direct_main.cpp",
    "tools/mirror/consumer/ios-installed-runtime/app.mm",
    "tools/mirror/consumer/main.cpp",
    "tools/mirror/consumer/plugin_view_host_headless_main.cpp",
    "tools/mirror/consumer/plugin_view_host_main.mm",
    "tools/mirror/consumer/native-gpu-editor/editor.cpp",
    "tools/mirror/consumer/native-gpu-editor/gpu_runtime.cpp",
    "tools/mirror/consumer/native-gpu-editor/negative_editor.cpp",
    "tools/mirror/consumer/runtime_image_census_main.cpp",
    "tools/mirror/consumer/threejs_v8_main.cpp",
    "tools/mirror/consumer/v8_main.cpp",
    # The mirror package's own build glue: the provider anchor compiled into
    # the canvas unit, and the GPU guard whose #error names the guarded header.
    "tools/mirror/canvas_provider_anchor.cpp",
    # The bytecode generator, built against the view-script unit and shipped in the
    # SDK's mirror scope, and the consumer that proves its blobs.
    "cmake/vellum_js_bytecode_main.cpp",
    "tools/mirror/js-bytecode-consumer/main.cpp",
    "tools/mirror/gpu_surface_guard.py",
    # The rule itself, its installer copy and its tests.
    "scripts/install_core.py",
    "tools/provenance/content_scan_policy.py",
    "tools/provenance/test_verify_extraction.py",
    "tools/provenance/verify_extraction.py",
    # The vendored mirror-edge table and the inertness checker spell the
    # renamed namespaces to refuse them, with planted controls in its tests.
    "tools/provenance/mirror_edge_patterns.json",
    "tools/mirror/verify_mirror_inertness.py",
    "tools/mirror/test_verify_mirror_inertness.py",
    # The 8b rename tool's tests plant the renamed spellings they check for.
    "tools/mirror/test_rename_mirror_namespace.py",
    # Compiles a small program against the public proc-installer header.
    "tools/mirror/test_gpu_proc_installer_port.py",
}


def scans_active_content(relative: str) -> bool:
    """Whether the native scan reads this checkout path as text."""
    suffix = Path(relative).suffix.lower()
    if suffix in content_scan_policy.NATIVE_SOURCE_EXCLUDED_SUFFIXES:
        return False
    return content_scan_policy.should_scan_content(relative, extensionless=True)


# Forbidden mirror edges (Decision 0010 / D3): audio, DSP, MIDI, music theory,
# plug-in formats, plug-in hosting, GPU audio and product content stay
# Pulp-owned, and so do the Pulp-kept view and state files. The table is
# vendored byte-for-byte from Pulp's tools/scripts/vellum_mirror_edge_patterns.json,
# which Pulp's closure gate applies before export. mirror_edge_patterns.pin.json
# records the Pulp commit and git blob it was vendored from: every run checks
# the vendored bytes against that blob, --mirror-edge-pulp-root proves the blob
# against a Pulp checkout of the pinned commit, and --pulp-root additionally
# compares it with the Pulp commit of the last export.
MIRROR_EDGE_TABLE = Path(__file__).with_name("mirror_edge_patterns.json")
MIRROR_EDGE_TABLE_PIN = Path(__file__).with_name("mirror_edge_patterns.pin.json")
PULP_MIRROR_EDGE_TABLE = "tools/scripts/vellum_mirror_edge_patterns.json"
_MIRROR_EDGE_TABLE = json.loads(MIRROR_EDGE_TABLE.read_text(encoding="utf-8"))
FORBIDDEN_MIRROR_EDGE_PATTERNS = {
    name: re.compile(pattern) for name, pattern in _MIRROR_EDGE_TABLE["content_patterns"].items()
}
# Path rules are relative to the mirror root.
MIRROR_EDGE_PATH_PATTERNS = {
    name: re.compile(pattern) for name, pattern in _MIRROR_EDGE_TABLE["path_patterns"].items()
}
PULP_KEPT_MIRROR_PATH = MIRROR_EDGE_PATH_PATTERNS["mirror-pulp-kept-file"]
MIRROR_EDGE_SUFFIXES = set(_MIRROR_EDGE_TABLE["suffixes"])
MIRROR_EDGE_BINARY_SUFFIXES = set(_MIRROR_EDGE_TABLE["binary_suffixes"])
# One exact line of one Pulp path may be exempt from one content rule, each
# tied to a recorded Pulp view-audio seam debt (Pulp generates these rows).
MIRROR_EDGE_EXCEPTIONS = {
    (row["rule"], row["path"], row["line"]) for row in _MIRROR_EDGE_TABLE.get("approved_exceptions", [])
}


def mirror_edge_exempt(
    rule: str, path_in_mirror: str, text: str, start: int, exceptions: set | None = None
) -> bool:
    """Whether the match at `start` sits on an approved exception line."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", start)
    line = text[line_start:] if line_end < 0 else text[line_start:line_end]
    return (rule, path_in_mirror, line) in (MIRROR_EDGE_EXCEPTIONS if exceptions is None else exceptions)
POLICY_IMPLEMENTATION_PATHS = {
    "scripts/verify_sdk_artifact.py",
}
SHA_RE = re.compile(r"(?:[0-9a-f]{64}|[0-9a-f]{40})")
# An empty file is identical everywhere and proves no copying.
EMPTY_BLOB_SHA = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
UTC_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def load_mirror_export_verifier():
    path = Path(__file__).with_name("verify_mirror_export.py")
    spec = importlib.util.spec_from_file_location("verify_mirror_export", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_blob_sha(content: bytes) -> str:
    header = f"blob {len(content)}\0".encode("ascii")
    return hashlib.sha1(header + content).hexdigest()  # noqa: S324 - Git object identity


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", *args], cwd=root, text=True, stderr=subprocess.STDOUT
    ).strip()


def seed_blobs(root: Path) -> dict[str, str]:
    output = git(root, "ls-tree", "-r", FILTERED_SEED)
    blobs: dict[str, str] = {}
    for line in output.splitlines():
        metadata, path = line.split("\t", 1)
        _mode, object_type, object_id = metadata.split(" ")
        if object_type == "blob":
            blobs[path] = object_id
    return blobs


def top_level_scalar(path: Path, key: str) -> str | None:
    prefix = f"{key}:"
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(prefix):
            return line.removeprefix(prefix).strip()
    return None


def configured_boundary(root: Path) -> dict[str, object]:
    return json.loads((root / "provenance/active-source-boundary.json").read_text())


def is_finder_metadata(path: Path) -> bool:
    """A macOS Finder file (.DS_Store, AppleDouble ._*); only an untracked one is outside the file set."""
    return path.name == ".DS_Store" or path.name.startswith("._")


def tracked_paths(root: Path) -> set[str]:
    """Paths git tracks under root; empty when root is not a git checkout."""
    done = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=False)
    if done.returncode:
        return set()
    return set(done.stdout.decode("utf-8", errors="surrogateescape").split("\0"))


def active_files(root: Path, roots: Iterable[str]) -> Iterable[Path]:
    seen: set[Path] = set()
    tracked: set[str] | None = None
    for relative in roots:
        candidate = root / relative
        if candidate.is_file():
            files = [candidate]
        elif candidate.is_dir():
            files = [path for path in candidate.rglob("*") if path.is_file()]
        else:
            continue
        for path in files:
            if path in seen:
                continue
            if any(part in {"node_modules", "__pycache__", ".git"} for part in path.parts):
                continue
            if is_finder_metadata(path):
                tracked = tracked_paths(root) if tracked is None else tracked
                if path.relative_to(root).as_posix() not in tracked:
                    continue
            seen.add(path)
            yield path


def scan_active_surface(root: Path, roots: Iterable[str] = EXPECTED_ACTIVE_ROOTS) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    for path in active_files(root, roots):
        relative = path.relative_to(root).as_posix()
        if relative in POLICY_IMPLEMENTATION_PATHS or not scans_active_content(relative):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            # Fail closed: a text-class file the scan cannot read is not proof
            # that it holds nothing forbidden.
            findings.append({"rule": "undecodable-native-text", "path": relative, "line": 0, "match": ""})
            continue
        for name, pattern in FORBIDDEN_ACTIVE_PATTERNS.items():
            for match in pattern.finditer(text):
                findings.append(
                    {
                        "rule": name,
                        "path": path.relative_to(root).as_posix(),
                        "line": text.count("\n", 0, match.start()) + 1,
                        "match": match.group(0)[:120],
                    }
                )
    return findings


def scan_renamed_mirror(root: Path, roots: Iterable[str] = RENAMED_MIRROR_SCAN_ROOTS) -> list[dict[str, object]]:
    """The renamed-mirror rule over every native tree, Python included.

    Python is read here, unlike the main native scan: a respelled copy of a
    mirrored generator (core/view/js/embed_js.py) emits `namespace
    vellum::view::...` from Python.
    """
    findings: list[dict[str, object]] = []
    for path in active_files(root, roots):
        relative = path.relative_to(root).as_posix()
        if relative.startswith(FRAMEWORK_TEST_ROOT):
            findings.extend(framework_test_findings(relative, path))
            continue
        if (relative.startswith(MIRROR_ROOT) or relative in RENAMED_MIRROR_EXEMPT_PATHS
                or relative.startswith(RENAMED_MIRROR_EXEMPT_PREFIXES)
                or not content_scan_policy.should_scan_content(relative, extensionless=True)):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            findings.append({"rule": "undecodable-native-text", "path": relative, "line": 0, "match": ""})
            continue
        for match in RENAMED_MIRROR_PATTERN.finditer(text):
            findings.append({"rule": RENAMED_MIRROR_RULE, "path": relative,
                             "line": text.count("\n", 0, match.start()) + 1, "match": match.group(0)[:120]})
    return findings


def framework_test_findings(relative: str, path: Path) -> list[dict[str, object]]:
    """A framework test file that is not a flat test-shaped file, or that opens a vellum namespace."""
    name = relative[len(FRAMEWORK_TEST_ROOT):]
    if not FRAMEWORK_TEST_FILE.fullmatch(name):
        return [{"rule": "framework-test-file-shape", "path": relative, "line": 0, "match": name[:120]}]
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [{"rule": "undecodable-native-text", "path": relative, "line": 0, "match": ""}]
    scan_text = _strip_cxx_comments(text)
    # The native name rules apply too, so a Pulp file cannot land here unrenamed.
    patterns = {"framework-test-defines-vellum": FRAMEWORK_TEST_NAMESPACE,
                "framework-test-qualified-definition": FRAMEWORK_TEST_QUALIFIED_DEFINITION,
                **FORBIDDEN_ACTIVE_PATTERNS}
    findings = []
    if name == "CMakeLists.txt":
        findings += [{"rule": FRAMEWORK_TEST_CMAKE_REFUSED[command], "path": relative, "line": line,
                      "match": f"{command}({' '.join(args.split())[:100]})"}
                     for command, args, line in cmake_invocations(text) if command in FRAMEWORK_TEST_CMAKE_REFUSED]
    for rule, pattern in patterns.items():
        for match in pattern.finditer(scan_text):
            if rule == "framework-test-defines-vellum":
                line_start = scan_text.rfind("\n", 0, match.start()) + 1
                if re.search(r"\busing\s*$", scan_text[line_start:match.start()]):
                    continue
            findings.append({"rule": rule, "path": relative,
                             "line": text.count("\n", 0, match.start()) + 1,
                             "match": match.group(0).strip()[:120]})
    return findings


def framework_test_blob_findings(root: Path, recorded: set[str],
                                 pulp_root: Path | None) -> tuple[list[dict[str, str]], bool]:
    """Framework test files whose exact bytes are a Pulp-origin blob.

    The recorded set (the historical seed, the mirror's origin records and both
    sides of the transfer record) is always read. With a Pulp checkout, every
    blob of its checked-out tree is too, so a Pulp test pasted verbatim fails
    even though no record names it. Returns the findings and whether the Pulp
    tree was read.
    """
    blobs = set(recorded)
    transfer = root / FRAMEWORK_TRANSFER_RECORD
    if transfer.is_file():
        for record in json.loads(transfer.read_text(encoding="utf-8")).get("records", []):
            blobs.update(record.get(key, "") for key in ("pulp_git_blob_sha", "framework_git_blob_sha"))
    pulp_tree_checked = False
    if pulp_root is not None:
        listing = subprocess.run(["git", "-C", str(pulp_root), "ls-tree", "-r", "HEAD"],
                                 capture_output=True, text=True, check=False)
        if listing.returncode == 0:
            blobs.update(line.split()[2] for line in listing.stdout.splitlines() if " blob " in line)
            pulp_tree_checked = True
    blobs.discard(EMPTY_BLOB_SHA)
    blobs.discard("")
    findings = []
    if pulp_root is not None and not pulp_tree_checked:
        # Asked to compare against Pulp and unable to: refuse rather than pass unchecked.
        findings.append({"path": f"{pulp_root} (unreadable Pulp tree)", "git_blob_sha": ""})
    for path in active_files(root, (FRAMEWORK_TEST_ROOT.rstrip("/"),)):
        blob = git_blob_sha(path.read_bytes())
        if blob in blobs:
            findings.append({"path": path.relative_to(root).as_posix(), "git_blob_sha": blob})
    return findings, pulp_tree_checked


# CMake source read as commands, not lines (CMake language reference): a
# command is `identifier (args)`, case-insensitive, anywhere a line may hold
# several and a block may nest them. Comments (`#...` and `#[[...]]`), quoted
# arguments and bracket arguments are removed before commands are found, so a
# command name inside them is not an invocation; their text is kept as the
# argument it is.
_CMAKE_BRACKET_OPEN = re.compile(r"\[(=*)\[")
_CMAKE_COMMAND = re.compile(r"(?<![\w])([A-Za-z_][A-Za-z0-9_]*)[ \t\r\n]*\(")
_CMAKE_LITERAL = re.compile(r"\x00(\d+)\x00")


def _cmake_strip(text: str) -> tuple[str, list[str]]:
    """Text with comments blanked and each quoted or bracket argument replaced by a numbered token."""
    text = text.replace("\x00", " ")
    out: list[str] = []
    literals: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        bracket = _CMAKE_BRACKET_OPEN.match(text, i + 1 if c == "#" else i) if c in "#[" else None
        if bracket:
            close = "]" + bracket.group(1) + "]"
            end = text.find(close, bracket.end())
            stop = n if end < 0 else end + len(close)
            body = text[bracket.end():n if end < 0 else end]
            if c == "[":
                literals.append(body)
                out.append(f"\x00{len(literals) - 1}\x00")
            out.append("\n" * text.count("\n", i, stop))
            i = stop
        elif c == "#":
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            literals.append(text[i + 1:j])
            out.append(f"\x00{len(literals) - 1}\x00" + "\n" * text.count("\n", i, j))
            i = j + 1
        elif c == "\\":
            # An escaped character (`\(`) is an argument character, never syntax.
            out.append(" ")
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out), literals


def cmake_invocations(text: str) -> list[tuple[str, str, int]]:
    """Every `identifier(...)` in CMake source as (lowercase name, argument text, line)."""
    stripped, literals = _cmake_strip(text)
    invocations = []
    for match in _CMAKE_COMMAND.finditer(stripped):
        depth, j = 1, match.end()
        while j < len(stripped) and depth:
            depth += {"(": 1, ")": -1}.get(stripped[j], 0)
            j += 1
        args = stripped[match.end():j - 1 if depth == 0 else j]
        args = _CMAKE_LITERAL.sub(lambda m: f" {literals[int(m.group(1))]} ", args)
        invocations.append((match.group(1).lower(), args, stripped.count("\n", 0, match.start()) + 1))
    return invocations


def _cmake_installs(text: str) -> list[tuple[str, int]]:
    """The install rules in CMake source, including `cmake_language(CALL install ...)` and EVAL code."""
    found = []
    for command, args, line in cmake_invocations(text):
        words = args.split()
        if command == "install":
            found.append((args, line))
        elif command == "cmake_language" and words[:2] and words[0].upper() == "CALL" and words[1].lower() == "install":
            found.append((args, line))
        elif command == "cmake_language" and words[:1] and words[0].upper() == "EVAL":
            found += [(nested, line) for name, nested, _ in cmake_invocations(args) if name == "install"]
    return found


def framework_test_install_findings(root: Path) -> list[dict[str, object]]:
    """Install rules that would ship framework test content into a package.

    Any install() in the test directory is refused, and so is one anywhere
    else whose arguments name the directory. A rule that reaches a test
    target through a variable is not seen; the SDK builder also configures
    with tests off, so the directory is never added there.
    """
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", "*CMakeLists.txt", "*.cmake"],
                            capture_output=True, check=False)
    if listed.returncode == 0:
        names = [name for name in listed.stdout.decode("utf-8", errors="surrogateescape").split("\0") if name]
    else:
        names = [path.relative_to(root).as_posix() for path in root.rglob("*")
                 if path.is_file() and (path.name == "CMakeLists.txt" or path.suffix == ".cmake")]
    findings: list[dict[str, object]] = []
    for name in sorted(names):
        if name.startswith(MIRROR_ROOT):
            continue
        path = root / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        inside = name.startswith(FRAMEWORK_TEST_ROOT)
        for args, line in _cmake_installs(text):
            if inside or "framework-tests" in args:
                findings.append({"path": name, "line": line, "match": f"install({' '.join(args.split())[:110]})"})
    return findings


# A mirror file copied into a native root and edited only in comments,
# whitespace or line endings keeps the same normalized content. Normalizing
# also respells pulp -> vellum, so the raw and the renamed spelling of a mirror
# file are one fingerprint. Files whose normalized form is shorter than this
# carry too little to fingerprint (`#pragma once`, empty initializers).
NORMALIZED_MIN_BYTES = 64
NORMALIZED_SUFFIXES = {".h", ".hh", ".hpp", ".hxx", ".inl", ".inc", ".ipp", ".in", ".c", ".cc", ".cpp", ".cxx",
                       ".m", ".mm", ".cmake", ".py", ".js", ".mjs", ".ts"}
# String and character literals are matched first and kept, so a `/*` or
# `//` inside one ("include/*.hpp") cannot swallow the code after it.
_COMMENTS = re.compile(
    rb'("(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\')'
    rb"|//[^\n]*|/\*.*?\*/"
    rb"|(?m:^\s*#(?!\s*(?:include|import|define|if|ifdef|ifndef|else|elif|endif|pragma|undef))[^\n]*)", re.S)


def _strip_comments(data: bytes) -> bytes:
    return _COMMENTS.sub(lambda m: m.group(1) or b"", data)
_SPACE = re.compile(rb"\s+")


def normalized_fingerprint(data: bytes) -> str | None:
    text = _SPACE.sub(b"", _strip_comments(data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")))
    text = text.replace(b"namespacepulp", b"namespacevellum").replace(b"pulp::", b"vellum::")
    text = text.replace(b"pulp/", b"vellum/")
    if len(text) < NORMALIZED_MIN_BYTES:
        return None
    return hashlib.sha256(text).hexdigest()


def framework_or_mirror_files(root: Path) -> tuple[str, list[Path]]:
    """The renamed units' files: framework/ once transferred, mirror/ before."""
    if (root / FRAMEWORK_ROOT.rstrip("/")).is_dir():
        return FRAMEWORK_ROOT, list(active_files(root, (FRAMEWORK_ROOT.rstrip("/"),)))
    return MIRROR_ROOT, list(mirror_files(root))


def normalized_copy_findings(root: Path, roots: Iterable[str] = RENAMED_MIRROR_SCAN_ROOTS) -> list[dict[str, str]]:
    """Native files whose normalized content equals a renamed unit's (a second copy).

    The units are framework/ after the 8b transfer and mirror/ before it.
    Normalizing respells pulp -> vellum, so a copy of Pulp's frozen source is
    the same fingerprint as a copy of the renamed unit.
    """
    mirror: dict[str, str] = {}
    prefix, units = framework_or_mirror_files(root)
    for path in units:
        relative = path.relative_to(root).as_posix()
        if relative.startswith(prefix + "external/") or path.suffix.lower() not in NORMALIZED_SUFFIXES:
            continue
        fingerprint = normalized_fingerprint(path.read_bytes())
        if fingerprint:
            mirror.setdefault(fingerprint, relative)
    findings: list[dict[str, str]] = []
    for path in active_files(root, roots):
        relative = path.relative_to(root).as_posix()
        if relative.startswith((MIRROR_ROOT, FRAMEWORK_ROOT)) or path.suffix.lower() not in NORMALIZED_SUFFIXES:
            continue
        fingerprint = normalized_fingerprint(path.read_bytes())
        if fingerprint and fingerprint in mirror:
            findings.append({"path": relative, "mirror": mirror[fingerprint]})
    return findings


def symlink_findings(root: Path, roots: Iterable[str] = RENAMED_MIRROR_SCAN_ROOTS) -> list[str]:
    """Symlinks in the scanned native trees, tracked or on disk.

    The scans walk with rglob, which does not descend into a symlinked
    directory, so `graphics/linkdir -> ../mirror/core/view/src` would hide its
    files from every native check. None is allowed.
    """
    found: set[str] = set()
    for relative in roots:
        top = root / relative
        if top.is_symlink():
            found.add(relative)
            continue
        if not top.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
            # Installed dependencies (`npm ci` leaves node_modules/.bin links)
            # are gitignored, so never part of the verified tree. Tracked
            # symlinks anywhere are still caught by the ls-files pass below.
            dirnames[:] = [name for name in dirnames if name != "node_modules" or (Path(dirpath) / name).is_symlink()]
            for name in dirnames + filenames:
                path = Path(dirpath) / name
                if path.is_symlink():
                    found.add(path.relative_to(root).as_posix())
    try:
        staged = git(root, "ls-files", "-s", "--", *roots)
    except (subprocess.CalledProcessError, FileNotFoundError):
        staged = ""
    for line in staged.splitlines():
        if line.startswith("120000 "):
            found.add(line.split("\t", 1)[1])
    return sorted(found)


def retired_path_findings(root: Path, prefixes: Iterable[str]) -> list[str]:
    tracked = set(git(root, "ls-files").splitlines())
    findings: set[str] = set()
    for prefix in prefixes:
        findings.update(path for path in tracked if path.startswith(prefix))
        candidate = root / prefix.rstrip("/")
        if candidate.is_file():
            findings.add(candidate.relative_to(root).as_posix())
        elif candidate.is_dir():
            findings.update(
                path.relative_to(root).as_posix()
                for path in candidate.rglob("*")
                if path.is_file()
            )
    return sorted(findings)


def copied_seed_findings(
    root: Path, roots: Iterable[str], historical_blob_ids: set[str]
) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    for path in active_files(root, roots):
        blob = git_blob_sha(path.read_bytes())
        if blob in historical_blob_ids:
            findings.append({"path": path.relative_to(root).as_posix(), "git_blob_sha": blob})
    return findings


def load_mirror_origin_records(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    """Load the append-only blob-origin records for the mirror root."""
    if not path.is_file():
        return [], [f"{MIRROR_ORIGIN_RECORDS} is missing"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return [], [f"{MIRROR_ORIGIN_RECORDS} is unreadable: {exc}"]
    if not isinstance(data, dict) or set(data) != {"schema", "pulp_repository", "records"}:
        return [], [f"{MIRROR_ORIGIN_RECORDS} has unexpected top-level keys"]
    errors: list[str] = []
    if data["schema"] != MIRROR_ORIGIN_SCHEMA:
        errors.append(f"{MIRROR_ORIGIN_RECORDS} schema must be {MIRROR_ORIGIN_SCHEMA}")
    if data["pulp_repository"] != "Generous-Corp/pulp":
        errors.append(f"{MIRROR_ORIGIN_RECORDS} must name Generous-Corp/pulp")
    records = data["records"]
    if not isinstance(records, list):
        return [], errors + [f"{MIRROR_ORIGIN_RECORDS} records must be a list"]
    valid: list[dict[str, str]] = []
    seen: set[tuple[str, ...]] = set()
    for index, record in enumerate(records):
        label = f"{MIRROR_ORIGIN_RECORDS} record {index}"
        if not isinstance(record, dict) or set(record) != MIRROR_RECORD_KEYS:
            errors.append(f"{label} has unexpected keys")
            continue
        if not all(isinstance(record[key], str) for key in MIRROR_RECORD_KEYS):
            errors.append(f"{label} has a non-string field")
            continue
        if not SHA_RE.fullmatch(record["git_blob_sha"]):
            errors.append(f"{label} git_blob_sha is not a full object ID")
        if not SHA_RE.fullmatch(record["pulp_commit"]):
            errors.append(f"{label} pulp_commit is not a full commit SHA")
        mirror_path = record["mirror_path"]
        if not mirror_path.startswith(MIRROR_ROOT) or ".." in mirror_path.split("/"):
            errors.append(f"{label} mirror_path is outside {MIRROR_ROOT}")
        pulp_path = record["pulp_path"]
        if not pulp_path or pulp_path.startswith("/") or ".." in pulp_path.split("/"):
            errors.append(f"{label} pulp_path is not a repository-relative path")
        if not record["export_receipt"]:
            errors.append(f"{label} names no export receipt")
        identity = tuple(record[key] for key in sorted(MIRROR_RECORD_KEYS))
        if identity in seen:
            errors.append(f"{label} duplicates an earlier record")
        seen.add(identity)
        valid.append(record)
    return valid, errors


def mirror_files(root: Path) -> Iterable[Path]:
    return active_files(root, (MIRROR_ROOT.rstrip("/"),))


def mirror_origin_findings(
    root: Path, records: Iterable[dict[str, str]]
) -> list[dict[str, str]]:
    """Every mirrored file must equal a recorded Pulp-origin blob at its path.

    Records are append-only, so an earlier export's record may remain after a
    later export replaced or removed the file; only the reverse is a failure.
    """
    recorded: dict[str, set[str]] = {}
    for record in records:
        recorded.setdefault(record["mirror_path"], set()).add(record["git_blob_sha"])
    findings: list[dict[str, str]] = []
    for path in mirror_files(root):
        relative = path.relative_to(root).as_posix()
        blob = git_blob_sha(path.read_bytes())
        if relative not in recorded:
            rule = "mirror-file-without-origin-record"
        elif blob not in recorded[relative]:
            rule = "mirror-blob-differs-from-origin-record"
        else:
            continue
        findings.append({"rule": rule, "path": relative, "git_blob_sha": blob})
    return findings


def mirror_edge_table_drift(
    pulp_root: Path, table: Path = MIRROR_EDGE_TABLE, pin_path: Path = MIRROR_EDGE_TABLE_PIN
) -> list[str]:
    """The vendored edge table is Pulp's copy at this checkout, or a later one.

    The checkout is the Pulp commit of the last export. The table may advance
    on Pulp main between exports (a stricter rule lands before the next
    export), so a different copy passes only when the pinned commit is on
    Pulp main (refs/remotes/origin/main), descends from this checkout and
    holds the vendored blob. verify() then scans the mirror under both the
    vendored table and this checkout's table.
    """
    pulp_table = pulp_root / PULP_MIRROR_EDGE_TABLE
    if not pulp_table.is_file():
        return [f"Pulp checkout {pulp_root} has no {PULP_MIRROR_EDGE_TABLE}"]
    vendored = table.read_bytes()
    if pulp_table.read_bytes() == vendored:
        return []
    differs = f"{table.name} differs from Pulp's {PULP_MIRROR_EDGE_TABLE}"
    try:
        pin = json.loads(pin_path.read_text(encoding="utf-8"))
        pinned = str(pin["pulp_commit"])
        head = git(pulp_root, "rev-parse", "HEAD")
        descends = subprocess.run(
            ["git", "merge-base", "--is-ancestor", head, pinned],
            cwd=pulp_root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        ).returncode == 0
        blob = git(pulp_root, "rev-parse", f"{pinned}:{PULP_MIRROR_EDGE_TABLE}")
    except (OSError, KeyError, json.JSONDecodeError, subprocess.CalledProcessError):
        return [f"{differs}, and the pinned commit cannot be resolved in {pulp_root}"]
    # A descendant on a side branch is unreviewed: only Pulp main may advance the table.
    main = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"],
        cwd=pulp_root, capture_output=True, text=True, check=False,
    )
    if main.returncode != 0 or not main.stdout.strip():
        return [f"{differs}, and {pulp_root} has no refs/remotes/origin/main to prove the pin is on Pulp main"]
    on_main = subprocess.run(
        ["git", "merge-base", "--is-ancestor", pinned, main.stdout.strip()],
        cwd=pulp_root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    ).returncode == 0
    if not on_main:
        return [f"{differs}, and the pinned commit {pinned} is not on Pulp main"]
    if not descends:
        return [f"{differs}, and the pinned commit {pinned} does not descend from {head}"]
    if blob != git_blob_sha(vendored) or blob != pin.get("git_blob"):
        return [f"{differs}, and the pinned commit {pinned} does not hold the vendored table"]
    return []


def mirror_edge_table_pin_errors(
    pulp_root: Path | None = None, table: Path = MIRROR_EDGE_TABLE, pin_path: Path = MIRROR_EDGE_TABLE_PIN
) -> list[str]:
    """The vendored table is the exact blob its pin names, and, given a Pulp
    checkout of the pinned commit, that blob is Pulp's table there."""
    try:
        pin = json.loads(pin_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"{pin_path.name} is unreadable: {exc}"]
    if pin.get("schema") != "vellum.mirror-edge-table-pin.v1" \
            or pin.get("pulp_repository") != "Generous-Corp/pulp" \
            or pin.get("pulp_path") != PULP_MIRROR_EDGE_TABLE \
            or not re.fullmatch(r"(?:[0-9a-f]{64}|[0-9a-f]{40})", str(pin.get("pulp_commit", ""))) \
            or not re.fullmatch(r"(?:[0-9a-f]{64}|[0-9a-f]{40})", str(pin.get("git_blob", ""))):
        return [f"{pin_path.name} must name Generous-Corp/pulp, {PULP_MIRROR_EDGE_TABLE}, a commit and a git blob"]
    errors: list[str] = []
    if git_blob_sha(table.read_bytes()) != pin["git_blob"]:
        errors.append(f"{table.name} is not the git blob {pin['git_blob']} its pin names")
    if pulp_root is not None:
        try:
            head = git(pulp_root, "rev-parse", "HEAD")
            blob = git(pulp_root, "rev-parse", f"HEAD:{PULP_MIRROR_EDGE_TABLE}")
        except (OSError, subprocess.CalledProcessError) as exc:
            return errors + [f"Pulp checkout {pulp_root} cannot resolve the pinned table: {exc}"]
        if head != pin["pulp_commit"]:
            errors.append(f"Pulp checkout {pulp_root} is at {head}, not the pinned {pin['pulp_commit']}")
        if blob != pin["git_blob"]:
            errors.append(f"Pulp's {PULP_MIRROR_EDGE_TABLE} at {head} is blob {blob}, not the pinned {pin['git_blob']}")
    return errors


def compile_mirror_edge_table(table: dict) -> dict[str, object]:
    return {
        "content": {name: re.compile(pattern) for name, pattern in table["content_patterns"].items()},
        "path": {name: re.compile(pattern) for name, pattern in table["path_patterns"].items()},
        "suffixes": set(table["suffixes"]),
        "binary_suffixes": set(table.get("binary_suffixes", [])),
        "exceptions": {(row["rule"], row["path"], row["line"]) for row in table.get("approved_exceptions", [])},
    }


def mirror_edge_findings(root: Path, table: dict | None = None, prefix: str = MIRROR_ROOT) -> list[dict[str, object]]:
    """Mirror edges under the vendored table, or under another table's rules.

    `prefix` is the root scanned: mirror/, or framework/ after the transfer,
    whose paths keep the export's layout below it.
    """
    if table is not None:
        rules = compile_mirror_edge_table(table)
        content_rules, path_rules = rules["content"], rules["path"]
        suffixes, binary, exceptions = rules["suffixes"], rules["binary_suffixes"], rules["exceptions"]
    else:
        content_rules, path_rules = FORBIDDEN_MIRROR_EDGE_PATTERNS, MIRROR_EDGE_PATH_PATTERNS
        suffixes, binary, exceptions = MIRROR_EDGE_SUFFIXES, MIRROR_EDGE_BINARY_SUFFIXES, MIRROR_EDGE_EXCEPTIONS
    findings: list[dict[str, object]] = []
    for path in active_files(root, (prefix.rstrip("/"),)):
        relative = path.relative_to(root).as_posix()
        in_mirror = relative.removeprefix(prefix)
        for name, pattern in path_rules.items():
            if pattern.search(in_mirror):
                findings.append({"rule": name, "path": relative, "line": 0, "match": relative})
        suffix = path.suffix.lower()
        if suffix in binary:
            continue
        if suffix not in suffixes:
            findings.append({"rule": "mirror-unclassified-suffix", "path": relative, "line": 0, "match": suffix})
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for name, pattern in content_rules.items():
            for match in pattern.finditer(text):
                if mirror_edge_exempt(name, in_mirror, text, match.start(), exceptions):
                    continue
                findings.append(
                    {
                        "rule": name,
                        "path": path.relative_to(root).as_posix(),
                        "line": text.count("\n", 0, match.start()) + 1,
                        "match": match.group(0)[:120],
                    }
                )
    return findings


PULP_DEPENDENCY_MANIFEST = "tools/deps/manifest.json"
RENDERER_ASSET_KEY = "mac-universal"
# The one renderer pin a Pulp export receipt may still carry after Vellum's lock
# moved to the attested release of the same milestone: Pulp's own determinism
# pin names the bare chrome/m158 asset and its builder. The source tuple must
# still match the lock.
PRIOR_RENDERER_PIN = {
    "archive_sha256": "dca73c0eee5b0f6d129fe357d0754f7165c6b436051e0de947aeedd3e1bde250",
    "archive_url": "https://github.com/danielraffel/skia-builder/releases/download/chrome/m158/"
                   "skia-build-mac-universal-gpu-release.zip",
    "skia_builder_ref": "312f05e24a5d5a45d4a3e70ca70ff3ccff1b4d97",
}
# The immutable framework transfer retains its M158 export receipt. Only
# those receipt bytes may pair that pin with the attested M161 renderer.
M161_TRANSFER_RECEIPT_SHA256 = "b503df9293c01c4d85d63eea6b7b04ca13e1b08f0a8ed1146897d5c29e770342"
M158_TRANSFER_PIN = {
    **PRIOR_RENDERER_PIN,
    "skia_branch": "chrome/m158",
    "skia_commit": "be7d7c3e996e567eda7dc9774274f7a0103cdb8c",
    "built_dawn": "1716e88cc9e58398fab5d4473f7f2e858667b677",
}
M161_TRANSFER_PIN = {
    "skia_branch": "chrome/m161",
    "skia_commit": "140960a2cd66c39054175e602f777a818bc24432",
    "built_dawn": "34b40be8613254ef6e726db2c1f856707f9fbfb5",
    "skia_builder_ref": "df27b46b562fa60f758735ab9296f15c0045e056",
    "archive_url": "https://github.com/danielraffel/skia-builder/releases/download/chrome/m161-attested.3/"
                   "skia-build-mac-universal-gpu-release.zip",
    "archive_sha256": "e9ea44a53827884fea838ff6603e6a7203b4c9002855f5729f99d3b9fbbc92dc",
}
RENDERER_LOCK = "gpu-runtime/renderer-lock.json"
# The one record that binds Vellum's renderer lock to Pulp's own statement of
# the mirror renderer: {"upstream_commit": <40 hex>} under this key of the lock.
# Neither name starts with pulp_: the lock is native surface, and the native
# name scan refuses any PULP_-prefixed token there.
RENDERER_BINDING_KEY = "upstream_binding"
RENDERER_BINDING_COMMIT_KEY = "upstream_commit"
# The binding's earlier name. A lock carrying it is refused rather than read
# as unbound, which would quietly fall back to the exported commit's pin.
LEGACY_RENDERER_BINDING_KEY = "pulp_binding"


def current_mirror_receipts(
    root: Path, receipts: Iterable[str]
) -> tuple[list[str], list[str], list[str]]:
    """Split landed receipts into the current one and the older ones.

    The current receipt is the one whose mirror_tree is HEAD:mirror: the
    mirror Vellum builds today. Returns (current, older, errors); exactly one
    receipt may be current.
    """
    receipts = list(receipts)
    if not receipts:
        return [], [], []
    try:
        head_tree = git(root, "rev-parse", "HEAD:mirror")
    except subprocess.CalledProcessError:
        head_tree = None
    if head_tree is None and not (root / FRAMEWORK_ROOT.rstrip("/")).is_dir():
        return [], [], ["HEAD has neither mirror/ nor framework/ to name the current export receipt"]
    if head_tree is None:
        # After the 8b transfer the receipt Vellum builds from is the one the
        # transfer record names, and its mirror_tree is the record's.
        try:
            transfer = json.loads((root / FRAMEWORK_TRANSFER_RECORD).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return [], [], ["HEAD has no mirror/ tree to name the current export receipt"]
        named = transfer.get("export_receipt") if isinstance(transfer, dict) else None
        if named not in receipts:
            return [], receipts, [f"{FRAMEWORK_TRANSFER_RECORD} names {named!r}, which is not a landed receipt"]
        head_tree = transfer.get("mirror_tree")
    current: list[str] = []
    older: list[str] = []
    for receipt_path in receipts:
        try:
            receipt = json.loads((root / receipt_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            receipt = {}
        tree = receipt.get("mirror_tree") if isinstance(receipt, dict) else None
        (current if tree == head_tree else older).append(receipt_path)
    if len(current) != 1:
        return current, older, [
            f"{len(current)} landed receipts name HEAD:mirror ({head_tree}); exactly one must"]
    return current, older, []


def renderer_pin_errors(
    root: Path, pulp_root: Path, receipts: Iterable[str]
) -> tuple[list[str], list[dict[str, object]]]:
    """The current mirror export must come from a Pulp commit pinning the locked renderer.

    A mirror export copies Pulp sources that compile against Pulp's Skia/Dawn
    pin. If that pin is not the archive and source tuple Vellum's lock names,
    the export and the renderer it links disagree, and the dependency checksums
    alone would not notice. Callers pass the current receipt only (see
    current_mirror_receipts): the pin is a property of the mirror Vellum builds
    today, so an older receipt is never judged against a lock it was not
    exported under; it keeps its identity, origin and blob checks.
    """
    lock = json.loads((root / "provenance/third-party-lock.json").read_text(encoding="utf-8"))
    try:
        renderer_lock = json.loads((root / RENDERER_LOCK).read_text(encoding="utf-8"))
        milestone = renderer_lock["milestone"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [f"cannot read the milestone from {RENDERER_LOCK}: {exc}"], []
    renderer = lock["runtime_toolchain_dependencies"]["renderer"]
    artifact = renderer["artifact"]
    identities = renderer["source_identities"]
    expected = {
        "skia_branch": milestone,
        "skia_commit": identities["skia"]["commit"],
        "built_dawn": identities["dawn"]["commit"],
        "skia_builder_ref": identities["builder"]["commit"],
        "archive_url": artifact["url"],
        "archive_sha256": artifact["sha256"],
    }
    errors: list[str] = []
    rows: list[dict[str, object]] = []
    # With a binding record, the builder and archive of the lock are proved
    # against Pulp's vellum_mirror_renderer block at the bound commit instead
    # of against the exported commit's own pin, which predates them.
    if LEGACY_RENDERER_BINDING_KEY in renderer_lock:
        return [f"{RENDERER_LOCK} {LEGACY_RENDERER_BINDING_KEY} is renamed {RENDERER_BINDING_KEY} "
                f"with {RENDERER_BINDING_COMMIT_KEY}"], []
    binding = renderer_lock.get(RENDERER_BINDING_KEY)
    bound_keys: tuple[str, ...] = ()
    if binding is not None:
        binding_errors = renderer_binding_errors(pulp_root, binding, renderer)
        if binding_errors:
            return binding_errors, []
        bound_keys = ("skia_builder_ref", "archive_url", "archive_sha256")
    for receipt_path in receipts:
        receipt_bytes = (root / receipt_path).read_bytes()
        receipt = json.loads(receipt_bytes.decode("utf-8"))
        pulp_sha = receipt.get("pulp_sha")
        label = f"{receipt_path} (Pulp {pulp_sha})"
        try:
            manifest = json.loads(git(pulp_root, "show", f"{pulp_sha}:{PULP_DEPENDENCY_MANIFEST}"))
        except (subprocess.CalledProcessError, ValueError) as exc:
            errors.append(f"{label}: cannot read Pulp's {PULP_DEPENDENCY_MANIFEST}: {exc}")
            continue
        pins = [d.get("determinism") for d in manifest.get("dependencies", [])
                if isinstance(d, dict) and isinstance(d.get("determinism"), dict)
                and d["determinism"].get("skia_branch")]
        if len(pins) != 1:
            errors.append(f"{label}: expected one Skia determinism pin, found {len(pins)}")
            continue
        pin = pins[0]
        asset = (pin.get("release_assets") or {}).get(RENDERER_ASSET_KEY) or {}
        actual = {key: pin.get(key) for key in ("skia_branch", "skia_commit", "built_dawn", "skia_builder_ref")}
        actual.update(archive_url=asset.get("url"), archive_sha256=asset.get("sha256"))
        mismatched = sorted(key for key in expected if key not in bound_keys and actual[key] != expected[key])
        if (all(actual[key] == value for key, value in PRIOR_RENDERER_PIN.items())
                and set(mismatched) <= set(PRIOR_RENDERER_PIN)):
            mismatched = []
        elif (bound_keys and actual == M158_TRANSFER_PIN and expected == M161_TRANSFER_PIN
              and hashlib.sha256(receipt_bytes).hexdigest() == M161_TRANSFER_RECEIPT_SHA256):
            mismatched = []
        rows.append({"receipt": receipt_path, "pulp_sha": pulp_sha, "matches_lock": not mismatched})
        if mismatched:
            errors.append(
                f"{label}: Pulp's renderer pin differs from third-party-lock.json in "
                + ", ".join(f"{key} ({actual[key]} != {expected[key]})" for key in mismatched))
    return errors, rows


def renderer_binding_errors(
    pulp_root: Path, binding: object, renderer: dict
) -> list[str]:
    """Prove Vellum's renderer lock against Pulp's vellum_mirror_renderer block.

    The binding names one Pulp commit. It must be on the checked-out Pulp main,
    and the block Pulp records there must equal what Vellum's lock names: the
    archive URL and digest, libdawn's digest, the builder and Dawn commits.
    The block is read from the Pulp checkout, never from text in Vellum.
    """
    where = f"{RENDERER_LOCK} {RENDERER_BINDING_KEY}"
    commit = binding.get(RENDERER_BINDING_COMMIT_KEY) if isinstance(binding, dict) else None
    if (not isinstance(binding, dict) or set(binding) != {RENDERER_BINDING_COMMIT_KEY}
            or not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{64}|[0-9a-f]{40})", commit)):
        return [f"{where} must be exactly {{\"{RENDERER_BINDING_COMMIT_KEY}\": <40 lowercase hex>}}"]
    try:
        main = git(pulp_root, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main")
    except subprocess.CalledProcessError:
        return [f"{where}: Pulp checkout {pulp_root} has no refs/remotes/origin/main"]
    if subprocess.run(["git", "merge-base", "--is-ancestor", commit, main], cwd=pulp_root,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
        return [f"{where}: Pulp commit {commit} is not on the checked-out Pulp main"]
    try:
        manifest = json.loads(git(pulp_root, "show", f"{commit}:{PULP_DEPENDENCY_MANIFEST}"))
        dependencies = manifest.get("dependencies") if isinstance(manifest, dict) else None
        if not isinstance(dependencies, list):
            raise ValueError("dependencies is not a list")
        blocks = [d["vellum_mirror_renderer"] for d in dependencies
                  if isinstance(d, dict) and isinstance(d.get("vellum_mirror_renderer"), dict)]
    except (subprocess.CalledProcessError, ValueError, AttributeError, TypeError) as exc:
        return [f"{where}: cannot read Pulp's {PULP_DEPENDENCY_MANIFEST} at {commit}: {exc}"]
    if len(blocks) != 1:
        return [f"{where}: expected one vellum_mirror_renderer block at {commit}, found {len(blocks)}"]
    block = blocks[0]
    artifact, identities = renderer["artifact"], renderer["source_identities"]
    libdawn = next((a.get("sha256") for a in renderer.get("archives", [])
                    if isinstance(a, dict) and a.get("name") == "libdawn_combined.a"), None)
    wanted = {
        "url": artifact["url"],
        "sha256": artifact["sha256"],
        "libdawn_combined_sha256": libdawn,
        "skia_builder_ref": identities["builder"]["commit"],
        "built_dawn": identities["dawn"]["commit"],
    }
    differing = sorted(key for key in wanted if block.get(key) != wanted[key])
    return [f"{where}: Pulp's vellum_mirror_renderer at {commit} differs from the lock in "
            + ", ".join(f"{key} ({block.get(key)} != {wanted[key]})" for key in differing)] if differing else []


def mirror_renderer_pin_check(
    root: Path, pulp_root: Path, receipts: Iterable[str]
) -> tuple[list[str], list[dict[str, object]]]:
    """Check the current receipt's renderer pin; report older receipts as unchecked."""
    current, older, errors = current_mirror_receipts(root, receipts)
    pin_errors, rows = renderer_pin_errors(root, pulp_root, current) if not errors else ([], [])
    rows += [{"receipt": path, "matches_lock": None, "checked": "older export, not HEAD:mirror"}
             for path in older]
    return errors + pin_errors, rows


def verify_origins_against_pulp(
    pulp_root: Path, records: Iterable[dict[str, str]]
) -> list[str]:
    """Prove each record against the Pulp history it cites (identity oracle)."""
    errors: list[str] = []
    try:
        main = git(pulp_root, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main")
    except subprocess.CalledProcessError:
        return [f"Pulp checkout {pulp_root} has no refs/remotes/origin/main"]
    records = list(records)
    # Both facts are git's, asked once for all records: thousands of them cite a handful of commits.
    on_main: dict[str, bool] = {}
    named = load_rename_identity_verifier().objects_named(
        pulp_root, (f"{record['pulp_commit']}:{record['pulp_path']}" for record in records))
    for record in records:
        commit = record["pulp_commit"]
        if commit not in on_main:
            on_main[commit] = subprocess.run(
                ["git", "merge-base", "--is-ancestor", commit, main],
                cwd=pulp_root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ).returncode == 0
        if not on_main[commit]:
            errors.append(
                f"mirror origin {record['mirror_path']} cites Pulp commit "
                f"{record['pulp_commit']}, which is not on the checked-out Pulp main"
            )
            continue
        spec = f"{record['pulp_commit']}:{record['pulp_path']}"
        actual = named.get(spec)
        if actual is None:
            try:
                actual = git(pulp_root, "rev-parse", "--verify", "--quiet", spec)
            except subprocess.CalledProcessError:
                actual = ""
        if actual != record["git_blob_sha"]:
            errors.append(
                f"mirror origin {record['mirror_path']} is not blob "
                f"{record['git_blob_sha']} at Pulp {spec}"
            )
    return errors


def verify_authority_phase(
    extraction: dict[str, object], lock: dict[str, object]
) -> tuple[bool, list[str]]:
    errors: list[str] = []
    authority = extraction.get("authority")
    if not isinstance(authority, dict):
        return False, ["pulp-extraction.json authority record is malformed"]
    state = authority.get("state")
    if extraction.get("status") == "prepared" and state == "prepared":
        for field in (
            "ownership_start_commit",
            "authority_record_commit",
            "pulp_activation_commit",
            "accepted_by",
            "accepted_at",
        ):
            if authority.get(field) is not None:
                errors.append(f"prepared extraction authority carries {field}")
        if lock.get("state") != "prepared":
            errors.append("prepared extraction authority differs from observatory lock")
        return False, errors
    if extraction.get("status") != "active" or state != "active":
        return False, ["extraction status and authority state must be prepared or active"]
    coordinates = {
        "ownership_start_commit": lock.get("vellum_authority_start_commit"),
        "authority_record_commit": lock.get("vellum_authority_record_commit"),
        "pulp_activation_commit": lock.get("pulp_activation_commit"),
    }
    if lock.get("state") != "active":
        errors.append("active extraction authority differs from observatory lock")
    for field, expected in coordinates.items():
        actual = authority.get(field)
        if (
            not isinstance(actual, str)
            or not SHA_RE.fullmatch(actual)
            or actual != expected
        ):
            errors.append(f"active extraction authority has invalid {field}")
    for field in (
        "authority_record_path",
        "authority_ref",
        "pulp_authority_event_path",
        "pulp_authority_event_id",
        "accepted_by",
    ):
        if not isinstance(authority.get(field), str) or not authority[field]:
            errors.append(f"active extraction authority lacks {field}")
    accepted_at = authority.get("accepted_at")
    if not isinstance(accepted_at, str) or not UTC_RE.fullmatch(accepted_at):
        errors.append("active extraction authority has invalid accepted_at")
    return not errors, errors


def framework_counts_content(relative: str) -> bool:
    """Whether the ratchet reads a framework/ path: the native scan's text, plus the units' Python generators."""
    return scans_active_content(relative) or Path(relative).suffix.lower() == ".py"


def framework_name_debt(root: Path) -> tuple[dict[str, dict[str, int]], list[str]]:
    """Hits of the ratcheted native name rules in framework/, per rule and file (external/ excluded).

    Returns (counts, undecodable): a file the ratchet should read but cannot
    decode is reported rather than skipped, so it cannot leave the count.
    """
    counts: dict[str, dict[str, int]] = {name: {} for name in FRAMEWORK_RATCHETED_RULES}
    undecodable: list[str] = []
    for path in active_files(root, (FRAMEWORK_ROOT.rstrip("/"),)):
        relative = path.relative_to(root).as_posix()
        if relative.startswith(FRAMEWORK_ROOT + "external/") or not framework_counts_content(relative):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            undecodable.append(relative)
            continue
        for name in FRAMEWORK_RATCHETED_RULES:
            hits = len(_ALL_NATIVE_PATTERNS[name].findall(text))
            if hits:
                counts[name][relative] = hits
    return counts, undecodable


def read_at_history_base(root: Path, base: str, path: str) -> tuple[bytes | None, str | None]:
    """(`path`'s bytes at `base`, an error). None with no error only when a successful tree read lists nothing.

    A failed tree or object read is an error, never "absent at the base": an unreadable base must not
    switch off a ratchet or an append-only rule.
    """
    listed = subprocess.run(["git", "-C", str(root), "ls-tree", base, "--", path], capture_output=True, check=False)
    if listed.returncode != 0:
        return None, f"{path}: cannot list the history base {base}"
    if not listed.stdout.strip():
        return None, None
    shown = subprocess.run(["git", "-C", str(root), "show", f"{base}:{path}"], capture_output=True, check=False)
    if shown.returncode != 0:
        return None, f"{path}: cannot read it at the history base {base}"
    return shown.stdout, None


def framework_debt_baseline_at_base(root: Path) -> tuple[dict | None, list[str]]:
    """The committed name-debt baseline at the history base, or None where there is none to compare."""
    base, error = load_mirror_export_verifier().history_base(root)
    if error:
        return None, [f"{FRAMEWORK_NAME_DEBT}: {error}"]
    if base is None:
        return None, []
    data, read_error = read_at_history_base(root, base, FRAMEWORK_NAME_DEBT)
    if read_error:
        return None, [read_error]
    if data is None:
        return None, []  # the change that introduces the baseline
    try:
        return json.loads(data)["rules"], []
    except (ValueError, KeyError) as exc:
        return None, [f"{FRAMEWORK_NAME_DEBT}: unreadable at {base}: {exc}"]


def exact_origin_import_paths(root: Path) -> set[str]:
    """Return active Pulp rows whose files still match the recorded bytes."""
    ports = load_framework_ports()
    entries, row_errors = ports.load_entries(root)
    if row_errors:
        return set()
    rows = [row for _, row in entries]
    active = framework_active_additions(rows)
    exact: set[str] = set()
    for path, index in active.items():
        row = rows[index]
        if row.get("origin") != "pulp" or not row.get("framework_blob"):
            continue
        file = root / path
        if file.is_file() and not file.is_symlink() and git_blob_sha(file.read_bytes()) == row["framework_blob"]:
            exact.add(path)
    return exact


def framework_debt_errors(root: Path, exempt_paths: set[str] | None = None) -> tuple[list[str], dict[str, int]]:
    """The ratchet: no (rule, file) count may rise above the committed baseline,
    and the committed baseline may not rise above its value at the history base."""
    current, undecodable = framework_name_debt(root)
    totals = {rule: sum(files.values()) for rule, files in current.items()}
    errors = [f"framework name debt: {path} is not UTF-8, so the ratchet cannot count it" for path in undecodable]
    exempt_paths = exempt_paths or set()
    try:
        baseline = json.loads((root / FRAMEWORK_NAME_DEBT).read_text(encoding="utf-8"))["rules"]
    except (OSError, ValueError, KeyError) as exc:
        return errors + [f"{FRAMEWORK_NAME_DEBT}: unreadable: {exc}"], totals
    for rule, files in current.items():
        known = baseline.get(rule, {})
        for path, n in sorted(files.items()):
            if path in exempt_paths and rule in ("pulp-package-or-target", "pulp-public-namespace"):
                continue
            if n > known.get(path, 0):
                errors.append(f"framework name debt rose: {rule} in {path} is {n}, baseline {known.get(path, 0)}")
    base_rules, base_errors = framework_debt_baseline_at_base(root)
    errors.extend(base_errors)
    if base_rules is not None:
        for rule, files in sorted(baseline.items()):
            before = base_rules.get(rule, {})
            for path, n in sorted(files.items()):
                if not isinstance(n, int) or n > before.get(path, 0):
                    errors.append(f"{FRAMEWORK_NAME_DEBT} raised {rule} in {path} to {n}, "
                                  f"above {before.get(path, 0)} at the merge base; the baseline may only fall")
    return errors, totals


# Spellings that must be gone from framework/ entirely: the rename made them
# vellum. Case-sensitive and boundary-free over all bytes.
FRAMEWORK_RESIDUAL_PULP = re.compile(rb"pulp::|namespace\s+pulp(?![A-Za-z0-9_])|[<\"]pulp/|include/pulp/")


def framework_external_errors(root: Path, recorded: dict[str, str]) -> tuple[list[str], dict[str, object]]:
    """Pin framework/external/ to its recorded blobs, updated only through FRAMEWORK_EXTERNAL_UPDATES."""
    errors: list[str] = []
    external = FRAMEWORK_ROOT + "external/"
    expected = {path: blob for path, blob in recorded.items() if path.startswith(external)}
    path = root / FRAMEWORK_EXTERNAL_UPDATES
    entries: list = []
    if path.exists():
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return [f"{FRAMEWORK_EXTERNAL_UPDATES}: unreadable: {exc}"], {}
        if not isinstance(entries, list):
            return [f"{FRAMEWORK_EXTERNAL_UPDATES}: must be a JSON list of update entries"], {}
    for index, entry in enumerate(entries):
        where = f"{FRAMEWORK_EXTERNAL_UPDATES}[{index}]"
        if not isinstance(entry, dict) or set(entry) != FRAMEWORK_EXTERNAL_UPDATE_KEYS:
            errors.append(f"{where}: must have exactly {sorted(FRAMEWORK_EXTERNAL_UPDATE_KEYS)}")
            continue
        if not all(isinstance(entry[key], str) and entry[key] for key in FRAMEWORK_EXTERNAL_UPDATE_KEYS):
            errors.append(f"{where}: every field must be a non-empty string")
            continue
        if not SHA_RE.fullmatch(entry["from_blob"]) or not SHA_RE.fullmatch(entry["to_blob"]):
            errors.append(f"{where}: from_blob and to_blob must be git blob ids")
            continue
        if entry["path"] not in expected:
            errors.append(f"{where}: {entry['path']} is not a framework/external/ file the transfer record lists")
            continue
        if entry["from_blob"] != expected[entry["path"]]:
            errors.append(f"{where}: from_blob {entry['from_blob'][:12]} breaks the chain for {entry['path']}, "
                          f"whose expected blob is {expected[entry['path']][:12]}")
            continue
        expected[entry["path"]] = entry["to_blob"]
    # Append-only: the list at the history base must be a prefix of this one.
    base, base_error = load_mirror_export_verifier().history_base(root)
    if base_error:
        errors.append(f"{FRAMEWORK_EXTERNAL_UPDATES}: {base_error}")
    elif base is not None:
        shown, read_error = read_at_history_base(root, base, FRAMEWORK_EXTERNAL_UPDATES)
        if read_error:
            errors.append(read_error)
        elif shown is not None:
            try:
                landed = json.loads(shown)
            except ValueError as exc:
                landed = None
                errors.append(f"{FRAMEWORK_EXTERNAL_UPDATES}: unreadable at {base}: {exc}")
            if isinstance(landed, list) and entries[:len(landed)] != landed:
                errors.append(f"{FRAMEWORK_EXTERNAL_UPDATES}: entries present at the merge base were removed or "
                              "edited; the list is append-only")
    # Any file whose bytes are no longer the transfer record's has lost the
    # third-party exemption: it may not declare the vellum namespace or carry
    # a Pulp, plug-in or audio-SDK name, which a third-party update has no
    # reason to hold, and the collision census reads it as native.
    recorded_external = {path: blob for path, blob in recorded.items() if path.startswith(external)}
    updated: list[str] = []
    for relative, blob in sorted(recorded_external.items()):
        file = root / relative
        if not file.is_file() or file.is_symlink():
            continue
        data = file.read_bytes()
        if git_blob_sha(data) == blob:
            continue
        updated.append(relative)
        text = data.decode("utf-8", errors="replace")
        if FRAMEWORK_VELLUM_DECLARATION.search(text):
            errors.append(f"{relative}: an updated third-party file declares or names the vellum namespace")
        for rule in FRAMEWORK_RATCHETED_RULES:
            if _ALL_NATIVE_PATTERNS[rule].search(text):
                errors.append(f"{relative}: an updated third-party file carries {rule} spellings")
    edited = []
    for relative, blob in sorted(expected.items()):
        file = root / relative
        if file.is_file() and not file.is_symlink() and git_blob_sha(file.read_bytes()) != blob:
            edited.append(relative)
    if edited:
        errors.append(
            f"framework/external/ files differ from their pinned blobs: {edited[:5]}. Third-party bytes change "
            f"only through the dependency process: update the file and append an entry to "
            f"{FRAMEWORK_EXTERNAL_UPDATES} in a reviewed pull request")
    return errors, {"framework_external_edited": edited, "framework_external_updates": len(entries),
                    "framework_external_updated": updated}


def derive_framework_transfer(root: Path, base: str, scratch: Path) -> dict:
    """What the landed rename tool makes of the base's mirror/: the framework tree and its record.

    Runs rename_mirror_namespace.py with the landed edge table over a copy of
    `<base>:mirror` in `scratch`, and derives the transfer record from the
    base's newest export receipt. Returns {"files": {path: (mode, blob)},
    "record": dict, "framework": Path}; raises ValueError when the base cannot
    be renamed. The record's framework_tree is left to the caller, which knows
    the tree it lands.
    """
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)

    rename_tool = load_rename_tool()
    sp = rename_tool.load_spelling(MIRROR_EDGE_TABLE, "vellum")
    archive = git("archive", "--format=tar", base, MIRROR_ROOT.rstrip("/"))
    if archive.returncode != 0:
        raise ValueError(f"the base {base[:12]} has no mirror/ to rename")
    subprocess.run(["tar", "-x", "-C", str(scratch)], input=archive.stdout, check=True)
    report_path = scratch / "rename-report.json"
    with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        code = rename_tool.main([str(scratch / "mirror"), "--to", "vellum", "--edge-table", str(MIRROR_EDGE_TABLE),
                                 "--no-collision-census", "--apply", "--move-to", "framework",
                                 "--output", str(report_path)])
    if code != 0:
        raise ValueError(f"the landed rename tool refuses the base's mirror/ (exit {code})")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    framework = scratch / "framework"
    files: dict[str, tuple[str, str]] = {}
    for path in sorted(framework.rglob("*")):
        if path.is_file() and not path.is_symlink():
            mode = "100755" if os.access(path, os.X_OK) else "100644"
            files[f"framework/{path.relative_to(framework).as_posix()}"] = (mode, git_blob_sha(path.read_bytes()))
    try:
        newest = json.loads(git("show", f"{base}:provenance/mirror/receipts/index.json").stdout)["receipts"][-1]
        receipt = json.loads(git("show", f"{base}:{newest}").stdout)
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"the base's newest export receipt is unreadable: {exc}") from exc
    records = []
    for row in receipt.get("files", []):
        framework_path = f"framework/{rename_tool.renamed_path(sp, Path(row['pulp_path'])).as_posix()}"
        mode, blob = files.get(framework_path, ("", ""))
        records.append({"framework_git_blob_sha": blob, "framework_path": framework_path, "mode": mode,
                        "pulp_commit": receipt.get("pulp_sha"), "pulp_git_blob_sha": row.get("blob"),
                        "pulp_path": row["pulp_path"]})
    tool_dir = Path(rename_tool.__file__).parent
    rename = dict(report.get("receipt") or {})
    rename["tool_git_blob"] = git_blob_sha(Path(rename_tool.__file__).read_bytes())
    rename["helper_git_blobs"] = {name: git_blob_sha((tool_dir / name).read_bytes())
                                  for name in ("mirror_collision_census.py", "verify_mirror_rename_identity.py")}
    record = {
        "schema": FRAMEWORK_TRANSFER_SCHEMA,
        "decision": FRAMEWORK_TRANSFER_DECISION,
        "export_receipt": newest,
        "pulp_repository": receipt.get("pulp_repository"),
        "pulp_sha": receipt.get("pulp_sha"),
        "mirror_tree": git("rev-parse", f"{base}:mirror").stdout.decode().strip(),
        "framework_tree": None,
        "records": sorted(records, key=lambda r: r["framework_path"]),
        "rename": rename,
    }
    return {"files": files, "record": record, "framework": framework}


def load_framework_ports():
    spec = importlib.util.spec_from_file_location("framework_ports", FRAMEWORK_PORTS_TOOL)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PLATFORM_CLOSURES_TOOL = Path(__file__).resolve().parents[1] / "mirror" / "platform_closures.py"


def load_platform_closures():
    spec = importlib.util.spec_from_file_location("platform_closures", PLATFORM_CLOSURES_TOOL)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {PLATFORM_CLOSURES_TOOL}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def gh_api(path: str) -> object:
    """Read one GitHub API resource with the workflow's read-only token."""
    result = subprocess.run(["gh", "api", "--method", "GET", path],
                            capture_output=True, check=True, text=True)
    return json.loads(result.stdout)


def gh_download(path: str, limit: int) -> bytes:
    """Download one GitHub API binary resource with the workflow's read-only token.

    Stops the transfer once the response passes ``limit`` bytes.
    """
    command = ["gh", "api", "--method", "GET", path]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        data = process.stdout.read(limit + 1)
        if len(data) > limit:
            process.kill()
            raise OSError(f"download of {path} exceeds {limit} bytes")
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command)
    return data


def verify_platform_export_artifact(root: Path, records, key: str, record: dict) -> None:
    """Download and verify the exact successful Pulp closure artifact for a record."""
    match = re.fullmatch(records.EXPORT_RUN, record["export"]["run_url"])
    if match is None:
        raise records.RecordError(f"{records.ROOT}/{key}/record.json: malformed export run URL")
    run_id = record["export"]["run_url"].rsplit("/", 1)[-1]
    run = gh_api(f"repos/{records.PULP_REPOSITORY}/actions/runs/{run_id}")
    if not isinstance(run, dict) or run.get("id") != int(run_id) or run.get("head_sha") != record["pulp_sha"] \
            or run.get("status") != "completed" or run.get("conclusion") != "success" \
            or (run.get("repository") or {}).get("full_name") != records.PULP_REPOSITORY \
            or (run.get("head_repository") or {}).get("full_name") != records.PULP_REPOSITORY \
            or run.get("path") != ".github/workflows/vellum-platform-closure.yml":
        raise records.RecordError(f"{records.ROOT}/{key}/record.json: export run is not the successful "
                                  "Pulp closure workflow at the pinned commit")
    # The REST endpoint is paginated; a valid closure artifact can be beyond the
    # first 100 artifacts uploaded by a busy run. Read every page, bounded by the
    # server-reported total, before applying the exact-name/run filters.
    artifacts_listing: list[object] = []
    page = 1
    total_count: int | None = None
    while True:
        suffix = "?per_page=100" if page == 1 else f"?per_page=100&page={page}"
        listing = gh_api(f"repos/{records.PULP_REPOSITORY}/actions/runs/{run_id}/artifacts{suffix}")
        if not isinstance(listing, dict) or not isinstance(listing.get("artifacts"), list):
            raise records.RecordError(f"{records.ROOT}/{key}/record.json: Pulp artifact listing is malformed")
        if total_count is None:
            total_count = listing.get("total_count", len(listing["artifacts"]))
            if not isinstance(total_count, int) or total_count < 0:
                raise records.RecordError(f"{records.ROOT}/{key}/record.json: Pulp artifact listing is malformed")
        artifacts_listing.extend(listing["artifacts"])
        if len(artifacts_listing) >= total_count or len(listing["artifacts"]) == 0:
            break
        page += 1
    expected_name = f"vellum-closure-{key}"
    artifacts = [artifact for artifact in artifacts_listing
                 if isinstance(artifact, dict) and artifact.get("name") == expected_name
                 and artifact.get("expired") is False
                 and (artifact.get("workflow_run") or {}).get("id") == int(run_id)
                 and isinstance(artifact.get("id"), int)]
    if len(artifacts) != 1:
        raise records.RecordError(f"{records.ROOT}/{key}/record.json: Pulp run has {len(artifacts)} "
                                  f"unexpired {expected_name} artifacts")
    # gh_download holds the whole response, so refuse an oversized artifact first.
    size = artifacts[0].get("size_in_bytes")
    if not isinstance(size, int) or not 0 <= size <= records.MAX_ARCHIVE_BYTES:
        raise records.RecordError(f"{records.ROOT}/{key}/record.json: Pulp artifact size is missing or "
                                  "exceeds the limit")
    try:
        archive = gh_download(f"repos/{records.PULP_REPOSITORY}/actions/artifacts/{artifacts[0]['id']}/zip",
                              records.MAX_ARCHIVE_BYTES)
    except OSError as error:
        raise records.RecordError(f"{records.ROOT}/{key}/record.json: {error}") from error
    records.verify_export_artifact(root, key, record, archive)


def load_port_respell():
    spec = importlib.util.spec_from_file_location("port_respell", PORT_RESPELL_TOOL)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {PORT_RESPELL_TOOL}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def platform_directory_unchanged(root: Path, directory: str, base: str | None) -> bool:
    """Compare working files, including untracked files, to the base's blobs."""
    if base is None:
        return False

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)

    tree = git("ls-tree", "-r", "-z", base, "--", f"{directory}/")
    if tree.returncode != 0:
        return False
    at_base = {}
    for entry in tree.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
        if entry:
            meta, path = entry.split("\t", 1)
            at_base[path] = meta.split()[2]
    here = {}
    for path in sorted((root / directory).rglob("*")):
        if path.is_symlink() or not path.is_dir():
            relative = path.relative_to(root).as_posix()
            hashed = git("hash-object", "--no-filters", "--", relative)
            if hashed.returncode != 0:
                return False
            here[relative] = hashed.stdout.decode().strip()
    return bool(at_base) and here == at_base


def platform_index_at_base(root: Path, records, base: str | None) -> dict[str, str]:
    if base is None:
        return {}
    data, error = read_at_history_base(root, base, records.INDEX)
    if error:
        raise records.RecordError(error)
    try:
        return records.parse_index(json.loads(data)) if data is not None else {}
    except (UnicodeError, ValueError) as exc:
        raise records.RecordError(f"{records.INDEX}: invalid index at {base}: {exc}") from exc


def platform_manifest_coverage_errors(root: Path, records, indexed: dict[str, dict],
                                      base: str | None) -> list[str]:
    errors = []
    for key in sorted(records.IDENTITIES.keys() - {records.RECEIPT_PLATFORM}):
        directory = f"{records.ROOT}/{key}"
        if not (root / directory).is_dir():
            continue
        record = indexed.get(key)
        allowed = {f"{directory}/record.json"}
        if key == "windows-x64":
            allowed.add(f"{directory}/export.json")
        if record:
            allowed.update(unit["closure_manifest"] for unit in record["units"])
        elif platform_directory_unchanged(root, directory, base):
            allowed.update(path.relative_to(root).as_posix() for path in (root / directory).iterdir())
        for path in sorted((root / directory).iterdir()):
            relative = path.relative_to(root).as_posix()
            if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o111:
                errors.append(f"{relative}: platform files must be non-executable regular files")
            elif relative not in allowed:
                errors.append(f"{relative}: no indexed Pulp export covers this manifest")
    return errors


def framework_platform_errors(root: Path, pulp_root: Path | None, pulp_main_ref: str,
                              defer_identity: bool) -> tuple[list[str], dict[str, object]]:
    """Every platform closure record (tools/mirror/platform_closures.py), and its Pulp claims.

    The record's pins and shape need no Pulp checkout. Its Pulp commit must be
    a commit on Pulp main, and the exporter blob it names must be Pulp's
    tools/scripts/vellum_closure.py at that commit; that part fails closed
    without a checkout unless the lane defers to the required provenance lane.

    A record that is new or changed since the history base must also prove its
    manifests are the bytes Pulp's export run uploaded
    (verify_platform_export_artifact). Without GitHub access that proof is
    refused, or deferred in a lane that defers, and the records are never
    reported proved. A record unchanged since the base was proved when it
    landed, so the artifact's expiry does not fail it later.
    """
    records = load_platform_closures()
    errors = list(records.errors(root))
    try:
        listed = records.index(root)
    except records.RecordError:
        listed = {}
    checks: dict[str, object] = {"framework_platform_records": sorted(listed)}
    if not errors:
        base, base_error = load_mirror_export_verifier().history_base(root)
        try:
            if base_error:
                raise records.RecordError(base_error)
            landed = platform_index_at_base(root, records, base)
            if landed.items() - listed.items():
                raise records.RecordError(f"{records.INDEX}: existing platform entries must be preserved")
            indexed = {key: records.load_record(root, key)[0] for key in listed}
            errors.extend(platform_manifest_coverage_errors(root, records, indexed, base))
        except (OSError, records.RecordError) as exc:
            errors.append(str(exc))
    if errors or not listed:
        checks["framework_platform_records_proved"] = not errors
        return errors, checks
    if pulp_root is None:
        checks["framework_platform_records_proved"] = "deferred: no Pulp checkout"
        if not defer_identity:
            errors.append(f"{records.INDEX}: no Pulp checkout proved the records' Pulp commits; pass --pulp-root")
        return errors, checks

    def pulp(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(pulp_root), *args], capture_output=True, check=False)

    main = pulp("rev-parse", "--verify", "--quiet", f"{pulp_main_ref}^{{commit}}")
    if main.returncode != 0:
        return [f"{records.INDEX}: Pulp checkout {pulp_root} has no {pulp_main_ref}"], checks
    can_fetch = bool(os.environ.get("GH_TOKEN") or os.environ.get("VELLUM_REQUIRE_PLATFORM_EXPORT_ARTIFACT"))
    exports: dict[str, str] = {}
    deferred = False
    for key in listed:
        record = indexed[key]
        sha, blob = record["pulp_sha"], record["tool"]["pulp_blob"]
        if pulp("merge-base", "--is-ancestor", sha, main.stdout.decode().strip()).returncode != 0:
            errors.append(f"{listed[key]}: Pulp commit {sha} is not a commit on Pulp {pulp_main_ref}")
            continue
        tool = pulp("rev-parse", "--verify", "--quiet", f"{sha}:{records.EXPORTER}")
        if tool.returncode != 0 or tool.stdout.decode().strip() != blob:
            errors.append(f"{listed[key]}: tool.pulp_blob {blob[:12]} is not Pulp {sha[:12]}:{records.EXPORTER}")
            continue
        if key in landed and platform_directory_unchanged(root, f"{records.ROOT}/{key}", base):
            exports[key] = f"unchanged since {base}"
            continue
        if not can_fetch:
            exports[key] = "deferred: no fetched Pulp export"
            deferred = True
            if not defer_identity:
                errors.append(f"{listed[key]}: no fetched Pulp export proved the record's manifests; "
                              "set GH_TOKEN or VELLUM_REQUIRE_PLATFORM_EXPORT_ARTIFACT")
            continue
        try:
            verify_platform_export_artifact(root, records, key, record)
            exports[key] = "proved"
        except (OSError, ValueError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
            exports[key] = "refused"
            errors.append(f"{listed[key]}: could not verify the Pulp export artifact: {exc}")
        except records.RecordError as exc:
            exports[key] = "refused"
            errors.append(str(exc))
    checks["framework_platform_exports"] = exports
    if deferred and not errors:
        checks["framework_platform_artifact_proved"] = "deferred: no fetched Pulp export"
        checks["framework_platform_records_proved"] = "deferred: no fetched Pulp export"
    else:
        checks["framework_platform_artifact_proved"] = not errors
        checks["framework_platform_records_proved"] = not errors
    return errors, checks


FRAMEWORK_PORTS = load_framework_ports().LEDGER
FRAMEWORK_UNITS = load_framework_ports().UNITS
FRAMEWORK_PORT_ROWS = load_framework_ports().ROW_DIR
# The files that only exist together with framework/, and the ports ledger's row-file directory.
FRAMEWORK_RESPELL = load_port_respell().TABLE
FRAMEWORK_DATA_FILES = (FRAMEWORK_TRANSFER_RECORD, FRAMEWORK_NAME_DEBT, FRAMEWORK_EXTERNAL_UPDATES, FRAMEWORK_PORTS,
                        FRAMEWORK_PORT_ROWS, FRAMEWORK_UNITS, FRAMEWORK_RESPELL)


def framework_ports_history_errors(root: Path, ports) -> list[str]:
    """Append-only: the ledger at the history base must be a prefix of this one."""
    base, base_error = load_mirror_export_verifier().history_base(root)
    if base_error:
        return [f"{FRAMEWORK_PORTS}: {base_error}"]
    if base is None:
        return []
    shown, read_error = read_at_history_base(root, base, FRAMEWORK_PORTS)
    if read_error:
        return [read_error]
    if shown is None:
        return []  # the change that adds the ledger
    if not (root / FRAMEWORK_PORTS).exists():
        return [f"{FRAMEWORK_PORTS}: present at the merge base and removed; the ledger is append-only"]
    landed, landed_errors = ports.parse(shown.decode("utf-8", errors="replace"))
    if landed_errors:
        return [f"{FRAMEWORK_PORTS}: unreadable at {base}: {landed_errors[0]}"]
    try:
        rows = json.loads((root / FRAMEWORK_PORTS).read_text(encoding="utf-8"))["rows"]
    except (OSError, ValueError, KeyError, TypeError):
        return []  # reported by the ledger's own reading
    if not isinstance(rows, list) or rows[:len(landed)] != landed:
        return [f"{FRAMEWORK_PORTS}: rows present at the merge base were removed, reordered or edited; "
                "the ledger is append-only"]
    return []


def framework_indexed_link_errors(root: Path, ports) -> list[str]:
    """A tracked symlink or gitlink at the ledger or under ports.d/, which the checkout can disguise.

    A gitlink checks out as an empty directory, so the row reader sees "no row files", and a tracked
    symlink can be materialized as a regular file. The index says what is tracked. An unreadable index is
    no evidence either way: the checkout reader still judges what it can see.
    """
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-s", "-z", "--", FRAMEWORK_PORTS, ports.ROW_DIR],
                            capture_output=True, check=False)
    if listed.returncode != 0:
        return []
    errors = []
    for record in listed.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
        if not record:
            continue
        meta, name = record.split("\t", 1)
        mode = meta.split(" ")[0]
        if mode == "160000":
            errors.append(f"{name}: is a gitlink; the ports ledger's files are regular files")
        elif mode == "120000":
            errors.append(f"{name}: is a tracked symlink; the ports ledger's files are regular files")
    return errors


def framework_row_files_at_base(root: Path, base: str, ports) -> tuple[dict[str, bytes], list[str]]:
    """{file name: bytes} for ports.d/ at the history base; a failed read is an error, never "no files"."""
    listed = subprocess.run(["git", "-C", str(root), "ls-tree", "-z", f"{base}:{ports.ROW_DIR}"],
                            capture_output=True, check=False)
    if listed.returncode != 0:
        present = subprocess.run(["git", "-C", str(root), "ls-tree", base, "--", ports.ROW_DIR],
                                 capture_output=True, check=False)
        if present.returncode == 0 and not present.stdout.strip():
            return {}, []  # no row files at the base
        return {}, [f"{ports.ROW_DIR}: cannot list it at the history base {base}"]
    files: dict[str, bytes] = {}
    rows = [record.split("\t", 1) for record in listed.stdout.decode("utf-8", errors="surrogateescape").split("\0")
            if record]
    blobs = load_rename_identity_verifier().read_blobs(root, (meta.split(" ")[2] for meta, _ in rows))
    for meta, name in rows:
        mode, kind, blob = meta.split(" ")
        if kind != "blob" or mode not in ("100644", "100755"):
            return {}, [f"{ports.ROW_DIR}/{name}: not a regular file at the history base {base}"]
        if blob in blobs:
            files[name] = blobs[blob]
            continue
        shown = subprocess.run(["git", "-C", str(root), "show", f"{base}:{ports.ROW_DIR}/{name}"],
                               capture_output=True, check=False)
        if shown.returncode != 0:
            return {}, [f"{ports.ROW_DIR}/{name}: cannot read it at the history base {base}"]
        files[name] = shown.stdout
    return files, []


def framework_row_files_history_errors(root: Path, ports) -> list[str]:
    """Append-only for ports.d/: every row file at the history base is still here, byte for byte."""
    base, base_error = load_mirror_export_verifier().history_base(root)
    if base_error or base is None:
        return []  # the ledger's history check reports an unavailable base
    landed, read_errors = framework_row_files_at_base(root, base, ports)
    if read_errors:
        return read_errors
    head, _ = ports.read_row_files(root)  # head errors are the loader's, reported with the file set
    gone = sorted(name for name in landed if name not in head)
    edited = sorted(name for name in landed if name in head and head[name] != landed[name])
    errors = [f"{ports.ROW_DIR}/{name}: present at the merge base and removed or renamed; row files are "
              "append-only" for name in gone]
    errors += [f"{ports.ROW_DIR}/{name}: edited after it landed; row files are append-only" for name in edited]
    return errors


def framework_ports_base_entries(root: Path, ports) -> tuple[list[tuple[str, dict]], list[str]]:
    """Every row the history base holds, with its id, in the base's replay order; none without a base."""
    base, base_error = load_mirror_export_verifier().history_base(root)
    if base_error or base is None:
        return [], []
    shown, read_error = read_at_history_base(root, base, FRAMEWORK_PORTS)
    if read_error:
        return [], [read_error]
    ledger = ports.parse(shown.decode("utf-8", errors="replace"))[0] if shown is not None else []
    files, file_errors = framework_row_files_at_base(root, base, ports)
    if file_errors:
        return [], file_errors
    row_files, _ = ports.parse_row_files(files)
    return ports.entries_of(ledger, row_files), []


def framework_ports_ordered(root: Path, ports, entries: list[tuple[str, dict]]) -> tuple[list[dict], set[int]]:
    """(rows, landed): this checkout's rows in replay order, and the indexes of the ones the history base holds.

    The rows keep the order replay applies them in (the ledger's rows, then the row files), so the proof
    judges the same addition replay leaves active for a path. An entry is landed by its id, never by its
    contents, and landed and appended entries may interleave: a row file a later change adds can sort before
    one that already landed, and a legacy ledger row appended after a landed row file replays before it.
    """
    # An unreadable base is the history check's to report.
    base_ids = {ident for ident, _ in framework_ports_base_entries(root, ports)[0]}
    return [row for _, row in entries], {index for index, (ident, _) in enumerate(entries) if ident in base_ids}


def framework_landed(index: int, landed: int | set[int]) -> bool:
    """Whether rows[index] is one the history base holds: `landed` is a set of indexes, or a leading count."""
    return index in landed if isinstance(landed, set) else index < landed


def framework_active_additions(rows: list[dict]) -> dict[str, int]:
    """{framework_path: index of the row whose addition is active after replay}; a removed path has none."""
    active: dict[str, int] = {}
    for index, row in enumerate(rows):
        if row["change"] == "added":
            active[row["framework_path"]] = index
        elif row["change"] == "removed":
            active.pop(row["framework_path"], None)
    return active


# A change that gives a Pulp-origin file another origin fails on every event, judged against the event's base
# (VELLUM_GIT_BASE: a pull request's base, a merge group's base_sha). There is no waiver label: a genuine
# owner-approved change goes through an owner decision with a ruleset bypass. The one exception is the push
# that lands such a change on main itself, which this check already judged as a pull request and a merge group.
def landing_on_main() -> bool:
    return os.environ.get("GITHUB_EVENT_NAME") == "push" and os.environ.get("GITHUB_REF") == "refs/heads/main"


def framework_ports_origin_errors(root: Path, ports, transferred: set[str]) -> list[str]:
    """A file of Pulp origin stays Pulp's: no row this change adds or edits may give it another origin.

    A Pulp-origin path is one the transfer record carries or a row at the history base gives origin `pulp`. A
    row this change adds or edits that names such a path with origin `native` moves it.
    """
    if landing_on_main():
        return []
    base, base_error = load_mirror_export_verifier().history_base(root)
    if base_error or base is None:
        return []  # the history check reports an unavailable base
    entries, row_errors = ports.load_entries(root)
    if row_errors:
        return []  # reported by the ledger's own reading
    base_entries, read_errors = framework_ports_base_entries(root, ports)
    if read_errors:
        return read_errors  # an unreadable base names no landed origins to hold rows to
    landed = dict(base_entries)  # entry id -> row: the ledger index or the row file's name identifies an entry
    pulp_paths = set(transferred) | {row["framework_path"] for row in landed.values() if row.get("origin") == "pulp"}
    # Only an entry this change adds or edits can move a file; a removal row
    # changes the file set while leaving the removed file's origin intact. An entry is new by its id, never
    # by its contents: a fresh row equal to a historical one is still a separate entry to judge.
    moved = sorted({row["framework_path"] for ident, row in entries if isinstance(row, dict)
                    and (ident not in landed or landed[ident] != row)
                    and row.get("change") != "removed"
                    and row.get("origin") != "pulp" and isinstance(row.get("framework_path"), str)
                    and row["framework_path"] in pulp_paths})
    if not moved:
        return []
    return [f"{FRAMEWORK_PORTS}: origin is not `pulp` for {len(moved)} path(s) that came from Pulp ({moved[:5]}); "
            "a Pulp-origin file stays Pulp's and is changed in Pulp; an owner-approved exception needs an owner "
            "decision with a ruleset bypass"]


def framework_ports_joining_errors(root: Path, rows: list[dict], added: dict[str, dict], landed: int | set[int]) -> list[str]:
    """A file of Pulp origin joins framework/ with exactly the blob its row records.

    Judged for the rows this change appends, and needing no Pulp checkout: the
    Pulp proof ties the recorded blob to Pulp, and this ties the file to the
    recorded blob. Once the row has landed the file is ordinary framework
    source and its bytes may change by a reviewed edit.
    """
    errors: list[str] = []
    for index, row in enumerate(rows):
        path = row["framework_path"]
        if (framework_landed(index, landed) or row["change"] != "added" or row["origin"] != "pulp"
                or added.get(path) != row):
            continue
        file = root / path
        if not file.is_file() or file.is_symlink():
            continue  # reported as a missing file
        blob = git_blob_sha(file.read_bytes())
        if blob != row["framework_blob"]:
            errors.append(f"{FRAMEWORK_PORTS} rows[{index}]: {path} is blob {blob[:12]}, not the recorded "
                          f"{row['framework_blob'][:12]}; a file of Pulp origin joins as Pulp's renamed bytes, "
                          "and a port that differs from Pulp is a native row")
    return errors


def framework_ports_pulp_errors(pulp_root: Path, pulp_main_ref: str, rows: list[dict],
                                rename: dict | None = None, respell: list[dict] | None = None,
                                collect: dict[str, str] | None = None, landed: int | set[int] = 0,
                                landed_respell: list[dict] | None = None) -> list[str]:
    """Prove every Pulp claim a row makes against the Pulp checkout, never from the row's text.

    Each commit must be a commit object in the checkout and an ancestor of
    `pulp_main_ref`. For an added row, pulp_path must be a regular file at the
    last named commit; framework_path must be the path the transfer's rename
    gives it, after a path Pulp has since moved is mapped back to where
    framework/ keeps it (framework_ports.PULP_RELOCATIONS, the mirror build's
    map); and framework_blob must be the blob of that file's bytes put
    through the transfer's rename (verify_mirror_rename_identity.forward_bytes
    with the transfer record's rename table, the transform the transfer proof
    itself applies), then through the port respell table
    (port_respell.apply_bytes) when one is given. A removed row's pulp_path is
    not looked up: the file may be gone from every commit it names.

    `landed` marks the rows the history base already holds (a set of indexes, or a leading count). Each
    was proved through the table in force when it landed, and a later table
    entry respells its file by a reviewed edit the respell edit check judges,
    never by rewriting the append-only row. The table at landing is the base
    table less the entries added since, so a landed row's blob may be the
    renamed bytes respelled by any subset of `landed_respell` (the base
    table). Deleting an entry after a port it respelled has landed leaves
    that row unprovable; restore the entry instead.

    `collect`, when given, receives each added row's Pulp bytes after the
    rename and before the respell, by framework path: the evidence the
    respell table is derived from.
    """
    identity = load_rename_identity_verifier()
    ports = load_framework_ports()
    rename = rename or {}
    table_ok = all(key in rename for key in ("from", "to", "include_units", "objc_classes", "objc_class_prefix",
                                             "literal_exclusions", "edge_table"))
    def pulp(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(pulp_root), *args], capture_output=True, check=False)

    main = pulp("rev-parse", "--verify", "--quiet", f"{pulp_main_ref}^{{commit}}")
    if main.returncode != 0:
        return [f"{FRAMEWORK_PORTS}: Pulp checkout {pulp_root} has no {pulp_main_ref}"]
    main_sha = main.stdout.decode().strip()
    errors: list[str] = []
    proved: dict[str, bool] = {}
    active = framework_active_additions(rows)
    for index, row in enumerate(rows):
        if row["origin"] != "pulp":
            continue
        where = f"{FRAMEWORK_PORTS} rows[{index}]"
        real = True
        for commit in row["pulp_commits"]:
            if commit not in proved:
                resolved = pulp("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
                proved[commit] = (resolved.returncode == 0 and resolved.stdout.decode().strip() == commit
                                  and pulp("merge-base", "--is-ancestor", commit, main_sha).returncode == 0)
            if not proved[commit]:
                real = False
                errors.append(f"{where}: Pulp commit {commit} is not a commit on Pulp {pulp_main_ref}")
        # A scoped row repeats its adding row's path and commits
        # (framework_ports.replay_scoped), so the adding row's proof covers it.
        if not real or row["change"] != "added":
            continue
        commit, pulp_path = row["pulp_commits"][-1], row["pulp_path"]
        listing = pulp("--literal-pathspecs", "ls-tree", "-z", commit, "--", pulp_path).stdout
        entries = [entry for entry in listing.split(b"\0") if entry]
        # A regular file: a symlink or a tree at the path is not the content.
        meta = entries[0].split(b"\t", 1)[0].split() if len(entries) == 1 else []
        if not meta or meta[0] not in (b"100644", b"100755"):
            errors.append(f"{where}: the last named Pulp commit {commit[:12]} holds no file at {pulp_path}")
            continue
        if not table_ok:
            errors.append(f"{where}: {FRAMEWORK_TRANSFER_RECORD} carries no rename table to put {pulp_path} through")
            continue
        # A file Pulp moved since the transfer is ported to where framework/ keeps it,
        # through the mirror build's own table (framework_ports.relocated).
        expected_path = FRAMEWORK_ROOT + identity.renamed_path(ports.relocated(pulp_path), rename["from"],
                                                               rename["to"])
        if row["framework_path"] != expected_path:
            errors.append(f"{where}: Pulp {pulp_path} renames to {expected_path}, not {row['framework_path']}")
            continue
        content = pulp("cat-file", "blob", meta[2].decode())
        if content.returncode != 0:
            errors.append(f"{where}: cannot read Pulp {commit[:12]}:{pulp_path}")
            continue
        data = content.stdout
        edge = rename["edge_table"]
        if identity.is_text(pulp_path, data, {x.lower() for x in edge.get("suffixes", [])},
                            {x.lower() for x in edge.get("binary_suffixes", [])}):
            protected = [x["literal"].encode() for x in rename["literal_exclusions"] if x.get("path") == pulp_path]
            data, _ = identity.forward_bytes(data, rename, protected)
        respeller = load_port_respell()
        # Evidence is the active addition's: a path replay leaves added by another row, or removed, keeps none
        # from this one.
        if (collect is not None and active.get(row["framework_path"]) == index
                and respeller.respells(row["framework_path"])):
            collect[row["framework_path"]] = data.decode("utf-8", errors="replace")
        renamed = data
        try:
            if framework_landed(index, landed):
                data = framework_landed_respell(data, landed_respell or [], row["framework_path"],
                                                row["framework_blob"])
            elif respell:
                data = respeller.apply_bytes(data, respell, row["framework_path"])
        except ValueError as error:  # RespellError, or bytes that are not UTF-8
            errors.append(f"{where}: Pulp {commit[:12]}:{pulp_path} cannot be respelled: {error}")
            continue
        through = "the transfer's rename" + (" and the port respell" if data != renamed else "")
        renamed_blob = git_blob_sha(data)
        if renamed_blob != row["framework_blob"]:
            errors.append(f"{where}: framework_blob {row['framework_blob'][:12]} is not Pulp {commit[:12]}:{pulp_path} "
                          f"put through {through} ({renamed_blob[:12]}); a port that differs from Pulp is a native "
                          "row")
    return errors


def framework_landed_respell(data: bytes, entries: list[dict], path: str, blob: str) -> bytes:
    """A landed row's renamed Pulp bytes respelled by the subset of `entries` that gives `blob`.

    The empty subset is tried first. When none gives it, the bytes respelled
    by every applicable entry are returned, so the caller reports a mismatch.

    Accepting a subset is safe only because the row's blob is not the file:
    framework_respell_errors' stale-spelling check (port_respell.
    consistency_errors) still requires the file itself to carry every table
    entry's respell, so a landed port left partly respelled fails there.
    Raises ValueError (RespellError included) for bytes that cannot be read
    or too many candidate names.
    """
    respeller = load_port_respell()
    mapping = respeller.mapping_for(list({entry["old"]: entry for entry in entries}.values()), path)
    if not mapping:
        return data
    text = data.decode("utf-8")
    names = sorted(old for old in mapping if old in respeller.pulp_tokens(text))
    if len(names) > 8:
        raise respeller.RespellError(f"{len(names)} table names to try in {path}; at most 8")
    full = data
    for size in range(len(names) + 1):
        for subset in itertools.combinations(names, size):
            out = respeller.apply(text, {name: mapping[name] for name in subset}).encode("utf-8")
            if git_blob_sha(out) == blob:
                return out
            full = out
    return full


def git_cat_file_batch(root: Path, option: str, requests: bytes) -> subprocess.CompletedProcess[bytes]:
    # Git can fill stdout before it finishes reading stdin.
    with tempfile.TemporaryFile() as source:
        source.write(requests)
        source.seek(0)
        return subprocess.run(["git", "-C", str(root), "cat-file", option],
                              stdin=source, capture_output=True, check=False)


def mirror_base_origin_records(root: Path) -> tuple[list[dict[str, str]], str | None]:
    """(the blob-origin records at the history base, an error). A base without the ledger holds none."""
    base, base_error = load_mirror_export_verifier().history_base(root)
    if base_error:
        return [], f"{FRAMEWORK_PORTS}: {base_error}"
    if base is None:
        return [], None
    data, read_error = read_at_history_base(root, base, MIRROR_ORIGIN_RECORDS)
    if read_error:
        return [], read_error
    if data is None:
        return [], None
    with tempfile.TemporaryDirectory() as scratch:
        base_ledger = Path(scratch) / "blob-origins.json"
        base_ledger.write_bytes(data)
        records, errors = load_mirror_origin_records(base_ledger)
    if errors:
        return [], f"{MIRROR_ORIGIN_RECORDS}: unreadable at {base}: {errors[0]}"
    return records, None


def mirror_origin_ledger_history_errors(root: Path) -> list[str]:
    """Append-only, judged on its own: every blob-origin record at the history base survives unedited.

    This holds whatever else the change does, with or without native rows to clear.
    """
    base_records, base_error = mirror_base_origin_records(root)
    if base_error:
        return [base_error]
    head = root / MIRROR_ORIGIN_RECORDS
    if not base_records and not (head.exists() or head.is_symlink()):
        return []
    # The head ledger is validated whole: a parse that still returns the base's records does not
    # excuse a changed schema or an invalid appended row.
    records, ledger_errors = load_mirror_origin_records(head)
    if ledger_errors:
        return [f"{MIRROR_ORIGIN_RECORDS}: invalid at the head: {error}" for error in ledger_errors]
    if any(record not in records for record in base_records):
        return [f"{MIRROR_ORIGIN_RECORDS}: a record present at the history base was removed or edited; "
                "the ledger is append-only"]
    return []


def framework_ports_native_errors(root: Path, added: dict[str, dict], pulp_root: Path | None) -> list[str]:
    """A `native` row may not carry Pulp's bytes past the Pulp proof.

    The file a native row adds is refused when its blob is one the mirror's
    origin records list, or, with a Pulp checkout, one Pulp's object store
    holds. This is the native roots' exact-blob rule: it catches Pulp content
    copied as it is, not content respelled on the way.
    """
    native = {}
    for path, row in sorted(added.items()):
        file = root / path
        if row["origin"] == "native" and file.is_file() and not file.is_symlink():
            native[path] = git_blob_sha(file.read_bytes())
    if not native:
        return []
    records, ledger_errors = load_mirror_origin_records(root / MIRROR_ORIGIN_RECORDS)
    if ledger_errors and pulp_root is None:
        # Without a Pulp checkout the ledger is the only evidence: a missing or malformed one clears nothing.
        return [f"{FRAMEWORK_PORTS}: the mirror origin ledger cannot be trusted to clear native rows: {error}"
                for error in ledger_errors]
    known = {record["git_blob_sha"] for record in records}
    # The ledger at the trusted history base is the minimum set of known blobs: the PR's copy may add
    # records but may not drop one, or a native row could clear bytes the base ledger named as Pulp's.
    base_records, base_error = mirror_base_origin_records(root)
    if base_error:
        return [base_error]
    if any(record not in records for record in base_records):
        return [f"{MIRROR_ORIGIN_RECORDS}: a record present at the history base was removed or edited; "
                "the ledger is append-only"]
    known |= {record["git_blob_sha"] for record in base_records}
    if pulp_root is not None:
        asked = sorted(set(native.values()))
        batch = git_cat_file_batch(pulp_root, "--batch-check", "".join(f"{blob}\n" for blob in asked).encode())
        # Exact LF-delimited records: splitlines would also accept CR, VT, FF and the like as terminators.
        lines = batch.stdout.decode("utf-8", errors="replace").split("\n")
        unreadable = [f"{FRAMEWORK_PORTS}: Pulp checkout {pulp_root} could not be asked for the native rows' blobs"]
        if batch.returncode != 0 or not batch.stdout.endswith(b"\n") or lines.pop() != "" or len(lines) != len(asked):
            return unreadable
        # Every requested ID needs its own well-formed answer: "<id> missing" or "<id> blob <size>".
        # A mismatched or malformed line proves nothing about whether Pulp holds the blob.
        for blob, line in zip(asked, lines):
            if not (line == f"{blob} missing" or re.fullmatch(re.escape(blob) + r" blob (?:0|[1-9][0-9]*)", line)):
                return unreadable
        known |= {blob for blob, line in zip(asked, lines) if line.split()[1:2] == ["blob"]}
    known.discard(EMPTY_BLOB_SHA)
    return [f"{FRAMEWORK_PORTS}: {path} is added as native, but its bytes are a Pulp blob ({blob[:12]}); "
            "a row for Pulp content names its Pulp path and commits"
            for path, blob in native.items() if blob in known]


def framework_ports_state(root: Path, transferred: set[str], pulp_root: Path | None, pulp_main_ref: str,
                          defer_identity: bool, rename: dict | None = None
                          ) -> tuple[set[str], list[str], dict[str, object]]:
    """The file set framework/ must hold, and what is wrong with the ledger: (expected, errors, checks)."""
    ports = load_framework_ports()
    expected, added, removed, errors = ports.file_set(root, transferred)
    errors = errors + framework_indexed_link_errors(root, ports)
    errors = errors + framework_ports_history_errors(root, ports)
    errors = errors + framework_row_files_history_errors(root, ports)
    errors = errors + framework_ports_origin_errors(root, ports, transferred)
    errors = errors + framework_ports_native_errors(root, added, pulp_root)
    # The origin ledger's own history is judged even when no native row asks it to clear anything.
    errors = errors + [e for e in mirror_origin_ledger_history_errors(root) if e not in errors]
    checks: dict[str, object] = {"framework_ports_added": sorted(added), "framework_ports_removed": sorted(removed)}
    # Targets no closure builds are declared in the unit manifest, each source
    # also accounted for by its ledger row (framework_ports.units_errors).
    scopes, _ = ports.scopes(root, transferred)  # its errors are the file set's, reported above
    declared, unit_errors = ports.declared_units(root, added, scopes)
    errors = errors + unit_errors
    checks["framework_units_declared"] = [target["name"] for target in declared]
    entries, row_errors = ports.load_entries(root)
    rows, landed = framework_ports_ordered(root, ports, entries) if not row_errors else ([], set())
    errors.extend(f"{ports.ROW_DIR}: the newest row for {path} drops {', '.join(lost)}, which an earlier row "
                  "gave it; a scoped row lists every platform the source compiles on"
                  for path, lost in ports.lost_platforms(rows, scopes).items())
    if not row_errors:
        errors.extend(framework_ports_joining_errors(root, rows, added, landed))
        # Rows appended to ports.json still pass while pull requests that append there are open, but a
        # new row belongs in its own ports.d/ file, which a concurrent port cannot conflict with.
        base_ids = {ident for ident, _ in framework_ports_base_entries(root, ports)[0]}
        grown = [ident for ident, _ in entries if ident.startswith(f"{FRAMEWORK_PORTS} ") and ident not in base_ids]
        checks["framework_ports_ledger_appended"] = len(grown)
        if grown:
            print(f"warning: {FRAMEWORK_PORTS}: {len(grown)} row(s) appended; write each new row to its own "
                  f"{ports.ROW_DIR}/ file instead (python3 tools/mirror/framework_ports.py name <framework_path>)",
                  file=sys.stderr)
    pulp_rows = [row for row in rows if row["origin"] == "pulp"] if not row_errors else []
    if not pulp_rows:
        checks["framework_ports_proved"] = not row_errors
    elif pulp_root is None:
        # Fail closed, as the transfer proof does.
        checks["framework_ports_proved"] = "deferred: no Pulp checkout"
        if not defer_identity:
            errors.append(f"{FRAMEWORK_PORTS}: no Pulp checkout proved the Pulp commits it names; pass --pulp-root")
    respeller = load_port_respell()
    table, table_errors = respeller.load(root)
    errors.extend(table_errors)
    base, base_table, base_errors = framework_respell_base_table(root)
    errors.extend(base_errors)
    # The respell exemptions follow each path's active addition (the one replay leaves), not any addition.
    active = framework_active_additions(rows)
    landed_rows = [rows[i] for i in active.values() if framework_landed(i, landed) and rows[i]["origin"] == "pulp"]
    appended_rows = [rows[i] for i in active.values()
                     if not framework_landed(i, landed) and rows[i]["origin"] == "pulp"]
    # Each ported source's Pulp bytes after the rename, when a Pulp checkout
    # proves them; None when there is none, so the respell proof is deferred.
    ported: dict[str, str] | None = None
    if pulp_root is not None:
        ported = {}
        if pulp_rows:
            proof = framework_ports_pulp_errors(pulp_root, pulp_main_ref, rows, rename, table, ported,
                                                landed, base_table)
            checks["framework_ports_proved"] = not proof
            errors.extend(proof)
    # With no table the respell is not in force, so there is nothing to prove
    # and the tree is judged exactly as it was before the rule existed, unless
    # a table was in force and has been removed.
    if (root / respeller.TABLE).exists():
        if not table_errors:
            respell_errors, respell_checks = framework_respell_errors(
                root, table, ported, added, base, base_table,
                landed={row["framework_path"] for row in landed_rows},
                appended={row["framework_path"] for row in appended_rows})
            errors.extend(respell_errors)
            checks.update(respell_checks)
    else:
        errors.extend(framework_respell_removal_errors(root, base_table))
    return expected, errors, checks


def framework_sources(root: Path) -> dict[str, str]:
    """Every framework/ source the port respell reads, as the checkout holds it (external/ excluded)."""
    respeller = load_port_respell()
    out = {}
    for path in active_files(root, (FRAMEWORK_ROOT.rstrip("/"),)):
        relative = path.relative_to(root).as_posix()
        if relative.startswith(FRAMEWORK_ROOT + "external/") or not respeller.respells(relative):
            continue
        out[relative] = path.read_text(encoding="utf-8", errors="replace")
    return out


def framework_transfer_records(root: Path) -> tuple[list[dict], list[str]]:
    """The transfer record's rows, each with a framework_path and framework_git_blob_sha; a bad record is an error."""
    try:
        transfer = json.loads((root / FRAMEWORK_TRANSFER_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], [f"{FRAMEWORK_RESPELL}: cannot read {FRAMEWORK_TRANSFER_RECORD}: {exc}"]
    records = transfer.get("records") if isinstance(transfer, dict) else None
    if not isinstance(records, list) or not all(
            isinstance(row, dict) and isinstance(row.get("framework_path"), str)
            and isinstance(row.get("framework_git_blob_sha"), str) for row in records):
        return [], [f"{FRAMEWORK_RESPELL}: {FRAMEWORK_TRANSFER_RECORD} records must be a list of objects with "
                    "framework_path and framework_git_blob_sha strings"]
    return records, []


def framework_record_texts(root: Path, records: list[dict], paths: set[str]) -> tuple[dict[str, str], list[str]]:
    """The transfer-recorded bytes of each record whose framework_path is in `paths`, read from this repository.

    These are the bytes the transfer proof ties to Pulp, so they are each
    transferred file's origin. A blob this repository does not hold is an
    error, never skipped.
    """
    wanted = sorted((row["framework_path"], row["framework_git_blob_sha"]) for row in records
                    if row["framework_path"] in paths)
    if not wanted:
        return {}, []
    batch = git_cat_file_batch(root, "--batch", "".join(f"{blob}\n" for _, blob in wanted).encode())
    if batch.returncode != 0:
        return {}, [f"{FRAMEWORK_RESPELL}: cannot read the transfer record's blobs"]
    out: dict[str, str] = {}
    errors: list[str] = []
    data, offset = batch.stdout, 0
    malformed = f"{FRAMEWORK_RESPELL}: the transfer record's blob batch is malformed"
    for path, blob in wanted:
        failure = [f"{FRAMEWORK_RESPELL}: {path}'s transfer-record blob {blob[:12]} has an invalid batch response"]
        end = data.find(b"\n", offset)
        header = data[offset:end].split() if end >= 0 else []
        if len(header) == 2 and header[0] == blob.encode() and header[1] == b"missing":
            errors.append(f"{FRAMEWORK_RESPELL}: {path}'s transfer-record blob {blob[:12]} is not in this repository")
            offset = end + 1
            continue
        if (len(header) != 3 or header[0] != blob.encode() or header[1] != b"blob"
                or not re.fullmatch(rb"0|[1-9][0-9]*", header[2]) or len(header[2]) > len(str(len(data)))):
            return {}, [malformed]
        size = int(header[2])
        stop = end + 1 + size
        if stop >= len(data) or data[stop:stop + 1] != b"\n":
            return {}, [malformed]
        payload = data[end + 1:stop]
        digest = hashlib.sha1 if len(blob) == 40 else hashlib.sha256
        if digest(b"blob %d\0" % size + payload).hexdigest() != blob:
            return {}, [malformed]
        out[path] = payload.decode("utf-8", errors="replace")
        offset = stop + 1
    if offset != len(data):
        return {}, [malformed]
    return out, errors


def framework_respell_base_table(root: Path) -> tuple[str | None, list[dict], list[str]]:
    """(history base, the respell table it holds or [], errors)."""
    respeller = load_port_respell()
    base, base_error = load_mirror_export_verifier().history_base(root)
    if base_error:
        return None, [], [f"{FRAMEWORK_RESPELL}: {base_error}"]
    if base is None:
        return None, [], []
    shown, read_error = read_at_history_base(root, base, FRAMEWORK_RESPELL)
    if read_error:
        return base, [], [read_error]
    if shown is None:
        return base, [], []
    entries, errors = respeller.parse(shown.decode("utf-8", errors="replace"))
    return base, entries, [f"{FRAMEWORK_RESPELL}: unreadable at {base}: {error}" for error in errors]


def framework_respell_errors(root: Path, table: list[dict], ported: dict[str, str] | None,
                             added: dict[str, dict], base: str | None = None,
                             base_table: list[dict] | None = None, landed: set[str] | None = None,
                             appended: set[str] | None = None) -> tuple[list[str], dict[str, object]]:
    """Prove the port respell table (tools/mirror/port_respell.py).

    The table must be exactly the extern-c definitions the origin bytes
    imply: each transferred file as its transfer record holds it, each ported
    file as Pulp has it after the rename (`ported`, from a Pulp checkout), and
    each native file as it is now with the table's respell undone. An entry
    nothing implies is refused as hand-written, and a missing one fails. No
    framework/ file may still spell a respelled name the old way or paste a
    Pulp name with ##. A transferred or ported file may spell a Pulp name the
    Vellum way only where the table's respell of its origin bytes does. A
    table entry this change adds edits a transferred or landed ported file
    only by its respell (framework_respell_edit_errors).

    Without a Pulp checkout (`ported` is None), a ported file's evidence is
    its current bytes with the respell undone, and every entry that rests on
    transferred or ported evidence is reported as deferred, never proved.
    """
    respeller = load_port_respell()
    checks: dict[str, object] = {"framework_respell_entries": len(table)}
    errors: list[str] = []
    landed, appended = landed or set(), appended or set()
    current = framework_sources(root)
    records, record_errors = framework_transfer_records(root)
    if record_errors:
        checks["framework_respell_proved"] = False
        return record_errors, checks
    transferred = {row["framework_path"] for row in records} & set(current)
    recorded, blob_errors = framework_record_texts(root, records, transferred)
    errors += blob_errors
    undo = {entry["new"]: entry["old"] for entry in table}

    def undone(path: str) -> str:
        try:
            return respeller.apply(current[path], undo)
        except ValueError as error:
            errors.append(f"{FRAMEWORK_RESPELL}: {path} cannot be read with the respell undone: {error}")
            return current[path]

    evidence = dict(recorded)
    unproved: set[str] = set()  # evidence paths a Pulp checkout would prove
    for path, row in sorted(added.items()):
        if path not in current:
            continue
        if row["origin"] == "native":
            evidence[path] = undone(path)
        elif ported is not None:
            if path in ported:
                evidence[path] = ported[path]
        else:
            evidence[path] = undone(path)
            unproved.add(path)
    try:
        derived = respeller.derive(evidence)
    except ValueError as error:
        errors.append(f"{FRAMEWORK_RESPELL}: the table cannot be derived from the bytes: {error}")
        derived = []

    def key(entry: dict) -> tuple:
        return entry["old"], entry["kind"], entry["evidence"]

    stored, implied = {key(e) for e in table}, {key(e) for e in derived}
    deferred = {k for k in stored ^ implied if k[2] in unproved}
    for extra in sorted(stored - implied - deferred, key=str):
        errors.append(f"{FRAMEWORK_RESPELL}: {extra[0]} ({extra[1]}, {extra[2]}) is not implied by the bytes; "
                      "the table is derived, not written by hand")
    for absent in sorted(implied - stored - deferred, key=str):
        errors.append(f"{FRAMEWORK_RESPELL}: the bytes imply {absent[0]} ({absent[1]}, {absent[2]}), "
                      "which the table does not list")
    errors += respeller.consistency_errors(table, current)
    errors += respeller.paste_errors(table, current)
    origins = {path: ("its transfer record", text) for path, text in recorded.items()}
    if ported is not None:
        origins.update({path: ("Pulp", ported[path]) for path, row in added.items()
                        if row["origin"] == "pulp" and path in ported and path in current})
    for path, (where, origin) in sorted(origins.items()):
        try:
            hand = respeller.hand_respells(origin, current[path], table)
        except ValueError as error:
            errors.append(f"{FRAMEWORK_RESPELL}: {path} as {where} has it cannot be respelled: {error}")
            continue
        if hand:
            errors.append(f"{FRAMEWORK_RESPELL}: {path} spells {hand} the Vellum way, which the table's respell "
                          f"of {where}'s bytes does not give")
    errors += framework_respell_edit_errors(root, table, base, base_table or [], (transferred | landed) - appended)
    rests_on_origin = any(k[2] in transferred or k[2] in unproved for k in stored | implied)
    if errors:
        checks["framework_respell_proved"] = False
    elif ported is None and rests_on_origin:
        checks["framework_respell_proved"] = "deferred: no Pulp checkout proved the transferred and ported evidence"
    else:
        checks["framework_respell_proved"] = True
    return errors, checks


def framework_respell_removal_errors(root: Path, base_table: list[dict]) -> list[str]:
    """The respell rule cannot be switched off by deleting its table.

    Called only when the table is absent. Deleting it is refused while some
    framework/ file still spells a base-table name the Vellum way; once every
    respell is reverted it is allowed. And with no table, a transferred file
    may not spell the Vellum way a Pulp name its transfer record spells the
    Pulp way. Neither can happen on a tree that never had a table.
    """
    respeller = load_port_respell()
    errors: list[str] = []
    current = framework_sources(root)
    names = {entry["new"] for entry in base_table}
    still = sorted(path for path, text in current.items() if names & respeller.tokens(text))
    if still:
        errors.append(f"{FRAMEWORK_RESPELL}: the respell table cannot be removed while {still[:5]} spell its "
                      "names the Vellum way; restore it or revert the respells")
    records, record_errors = framework_transfer_records(root)
    if record_errors:
        return errors + record_errors
    recorded, blob_errors = framework_record_texts(root, records, set(current))
    errors += blob_errors
    for path, origin in sorted(recorded.items()):
        if origin != current[path]:
            hand = respeller.hand_respells(origin, current[path], [])
            if hand:
                errors.append(f"{FRAMEWORK_RESPELL}: {path} spells {hand} the Vellum way but there is no respell "
                              "table; restore it or revert the respells")
    return errors


def framework_respell_edit_errors(root: Path, table: list[dict], base: str | None, base_table: list[dict],
                                  candidates: set[str]) -> list[str]:
    """A table entry this change adds edits a transferred or landed ported file by exactly its respell.

    `candidates` are the transferred files and the ported files whose rows
    the history base already holds (a row this change appends is proved
    against Pulp instead). Each candidate that changed from the base, and
    whose base bytes spell a newly added name, must equal its base bytes
    respelled by the new entries alone. An entry is new when its (old, kind,
    evidence) is not in the base table.
    """
    respeller = load_port_respell()
    if base is None:
        return []
    before = {(e["old"], e["kind"], e["evidence"]) for e in base_table}
    new_entries = [e for e in table if (e["old"], e["kind"], e["evidence"]) not in before]
    if not new_entries:
        return []
    changed = subprocess.run(["git", "-C", str(root), "diff", "--name-only", "-z", base, "--",
                              FRAMEWORK_ROOT.rstrip("/")], capture_output=True, check=False)
    if changed.returncode != 0:
        return [f"{FRAMEWORK_RESPELL}: cannot diff framework/ against {base}"]
    edited = set(changed.stdout.decode("utf-8", errors="surrogateescape").split("\0"))
    mapping = {e["old"]: e["new"] for e in new_entries}
    errors = []
    for path in sorted(candidates & edited):
        head = root / path
        if not respeller.respells(path) or not head.is_file():
            continue
        old_bytes = subprocess.run(["git", "-C", str(root), "show", f"{base}:{path}"],
                                   capture_output=True, check=False)
        if old_bytes.returncode != 0:
            continue
        text = old_bytes.stdout.decode("utf-8", errors="replace")
        if not (set(mapping) & respeller.pulp_tokens(text)):
            continue
        try:
            expected = respeller.apply(text, mapping)
        except respeller.RespellError as error:
            errors.append(f"{FRAMEWORK_RESPELL}: {path} at the history base cannot be respelled: {error}")
            continue
        if head.read_text(encoding="utf-8", errors="replace") != expected:
            errors.append(f"{FRAMEWORK_RESPELL}: {path} changed by more than the respell of {sorted(mapping)}; "
                          "land the respell on its own")
    return errors


def framework_transfer_state(root: Path) -> tuple[dict[str, object], list[str]]:
    """The one reading of where the framework transfer stands, and what is inconsistent about it.

    The transfer is introduced by the change whose HEAD has framework/ while
    its history base does not, whatever else the base holds; that change is
    judged by framework_introduction_errors. A transfer record, debt baseline
    or update list without framework/, framework/ without its record,
    framework/ removed after it landed, and mirror/ beside framework/ are all
    refused. verify_framework, the trusted judge, mirror_package and the
    current-receipt selection read the transfer through this.
    """
    def at_base(base: str, path: str) -> bool:
        return subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{base}:{path}"],
                              capture_output=True, check=False).returncode == 0

    state: dict[str, object] = {
        "head_framework": (root / FRAMEWORK_ROOT.rstrip("/")).is_dir(),
        "head_record": (root / FRAMEWORK_TRANSFER_RECORD).is_file(),
        "head_mirror": (root / MIRROR_ROOT.rstrip("/")).exists(),
        "head_data_without_framework": [],
        "base": None, "base_framework": None, "base_record": None, "introduction": False,
    }
    errors: list[str] = []
    present = [path for path in FRAMEWORK_DATA_FILES if load_framework_ports().path_present(root, path)]
    if present and not state["head_framework"]:
        state["head_data_without_framework"] = present
        errors.append(f"{', '.join(present)} exist without framework/: the transfer's data lands only with "
                      "the transferred tree")
    if state["head_framework"] and not state["head_record"]:
        errors.append(f"framework/ exists without {FRAMEWORK_TRANSFER_RECORD}")
    if state["head_framework"] and state["head_mirror"]:
        errors.append("mirror/ and framework/ both exist: the transfer moves the renamed units out of mirror/")
    base, base_error = load_mirror_export_verifier().history_base(root)
    if base_error:
        errors.append(f"framework transfer: {base_error}")
        return state, errors
    if base is None:
        if state["head_framework"]:
            errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: no history base to judge the transfer against "
                          "(set VELLUM_GIT_BASE, or have main or origin/main)")
        return state, errors
    state.update(base=base, base_framework=at_base(base, FRAMEWORK_ROOT.rstrip("/")),
                 base_record=at_base(base, FRAMEWORK_TRANSFER_RECORD))
    if state["base_framework"] and not state["head_framework"]:
        errors.append("framework/ was transferred at the base and is gone at HEAD; it cannot be removed")
    state["introduction"] = bool(state["head_framework"] and not state["base_framework"])
    return state, errors


def framework_introduction_errors(root: Path, base: str, transfer: dict) -> list[str]:
    """Judge the change that introduces the framework transfer, without trusting its data.

    1. It changes none of FRAMEWORK_RULE_PATHS, so what follows runs the
       landed rename tool and checks.
    2. The landed rename tool, run over the base's mirror/ with the landed edge
       table, produces HEAD's framework/ file for file (path, mode and blob).
    3. The transfer record is the one that run derives (all but the
       interpreter version the tool notes), naming HEAD's framework tree.
    4. The name-debt baseline equals the counts on the transferred tree.
    """
    errors: list[str] = []

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)

    # --no-renames: a rule file moved out of the rule paths is a deletion here.
    changed = git("diff", "--no-renames", "--name-only", base, "HEAD")
    if changed.returncode != 0:
        return [f"cannot list the change against {base}"]
    touched = sorted(name for name in changed.stdout.decode("utf-8", errors="replace").splitlines()
                     if name.startswith(FRAMEWORK_RULE_PATHS))
    if touched:
        errors.append(f"the change also edits the rules that judge it: {touched[:5]}; land rule changes first")
    with tempfile.TemporaryDirectory() as scratch_dir:
        try:
            derived = derive_framework_transfer(root, base, Path(scratch_dir))
        except ValueError as exc:
            return errors + [str(exc)]
    listing = git("ls-tree", "-r", "-z", "HEAD", "--", FRAMEWORK_ROOT.rstrip("/"))
    head: dict[str, tuple[str, str]] = {}
    for entry in listing.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
        if entry:
            meta, name = entry.split("\t", 1)
            mode, _, blob = meta.split()
            head[name] = (mode, blob)
    if head != derived["files"]:
        files = derived["files"]
        differ = sorted(set(head) ^ set(files)) + sorted(n for n in set(head) & set(files) if head[n] != files[n])
        errors.append(f"framework/ is not the landed rename tool's output for the base's mirror/: "
                      f"{len(differ)} paths differ, e.g. {differ[:5]}")
    expected = dict(derived["record"], framework_tree=git("rev-parse", "HEAD:framework").stdout.decode().strip())
    recorded = dict(transfer)
    for record in (expected, recorded):
        record["rename"] = {k: v for k, v in dict(record.get("rename") or {}).items() if k != "python"}
    recorded["records"] = sorted(recorded.get("records", []), key=lambda r: r.get("framework_path", ""))
    for key in sorted(set(expected) | set(recorded)):
        if expected.get(key) != recorded.get(key):
            errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: {key} is not the one the landed rename derives")
    counts, _ = framework_name_debt(root)
    try:
        baseline = json.loads((root / FRAMEWORK_NAME_DEBT).read_text(encoding="utf-8"))["rules"]
    except (OSError, ValueError, KeyError) as exc:
        return errors + [f"{FRAMEWORK_NAME_DEBT}: unreadable: {exc}"]
    if {rule: files for rule, files in baseline.items() if files} != \
            {rule: files for rule, files in counts.items() if files}:
        errors.append(f"{FRAMEWORK_NAME_DEBT} is not the transferred tree's counts; an introduced baseline "
                      "must equal them exactly")
    return errors


def verify_framework(root: Path, pulp_root: Path | None, pulp_main_ref: str,
                     defer_identity: bool = False) -> tuple[list[str], dict[str, object]]:
    """framework/'s content regime and its transfer proof (Decision 0010 option a)."""
    errors: list[str] = []
    checks: dict[str, object] = {}
    framework = root / FRAMEWORK_ROOT.rstrip("/")
    state, state_errors = framework_transfer_state(root)
    checks["framework_transfer_state"] = state
    errors.extend(state_errors)
    if not state["head_framework"]:
        if not errors:
            checks["framework"] = "absent"
        return errors, checks
    # 1. Edges: the mirror-edge table's rules, exactly as mirror/ had them.
    edges = mirror_edge_findings(root, prefix=FRAMEWORK_ROOT)
    checks["framework_edge_findings"] = edges
    if edges:
        errors.append(f"framework/ has {len(edges)} audio, plug-in, host, or product edges")
    # 2. Only byte-identical Pulp imports may retain source spellings.
    exact_imports = exact_origin_import_paths(root)
    residual = []
    for path in active_files(root, (FRAMEWORK_ROOT.rstrip("/"),)):
        relative = path.relative_to(root).as_posix()
        if relative not in exact_imports and FRAMEWORK_RESIDUAL_PULP.search(path.read_bytes()):
            residual.append(relative)
    checks["framework_residual_pulp_spellings"] = residual
    if residual:
        errors.append(f"framework/ still spells pulp::, namespace pulp or <pulp/ in {len(residual)} files")
    # 3. The ratchet on the native name rules.
    debt_errors, totals = framework_debt_errors(root, exact_imports)
    checks["framework_name_debt"] = totals
    errors.extend(debt_errors)
    # 4. The transfer proof: the recorded framework tree is a pure rename of
    # authoritative Pulp at the export receipt's commit.
    try:
        transfer = json.loads((root / FRAMEWORK_TRANSFER_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: unreadable: {exc}")
        return errors, checks
    if not isinstance(transfer, dict) or transfer.get("schema") != FRAMEWORK_TRANSFER_SCHEMA:
        errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: schema must be {FRAMEWORK_TRANSFER_SCHEMA}")
        return errors, checks
    if not isinstance(transfer.get("records", []), list) or not all(isinstance(r, dict)
                                                                    for r in transfer.get("records", [])):
        errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: records must be a list of objects")
        return errors, checks
    transfer_bytes = (root / FRAMEWORK_TRANSFER_RECORD).read_bytes()
    base = state["base"]
    rejected_record = False
    if base is not None:
        checks["framework_transfer_introduced"] = state["introduction"]
        if state["introduction"]:
            # This change introduces framework/: judge it independently, with
            # the rules already landed, whatever the base's record says.
            introduction = framework_introduction_errors(root, base, transfer)
            checks["framework_introduction_errors"] = introduction
            errors.extend(f"framework transfer introduction: {e}" for e in introduction)
            rejected_record = bool(introduction)
        else:
            before = subprocess.run(["git", "-C", str(root), "show", f"{base}:{FRAMEWORK_TRANSFER_RECORD}"],
                                    capture_output=True, check=False)
            if before.returncode != 0:
                errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: framework/ landed without its record")
                rejected_record = True
            elif before.stdout != transfer_bytes:
                errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: changed from the merge base; it is immutable")
                rejected_record = True
    # The file set is the transfer record's paths, minus the ports ledger's
    # removals, plus its additions (mirror_package.verify_framework_identity
    # holds the same set). A file with neither a record nor a row is an
    # extra, and a recorded or added file that is absent is missing.
    # framework/external/, which the ratchet skips, is reported on its own.
    recorded, ports_errors, ports_checks = framework_ports_state(
        root, {r.get("framework_path") for r in transfer.get("records", [])},
        pulp_root, pulp_main_ref, defer_identity, transfer.get("rename"))
    errors.extend(ports_errors)
    checks.update(ports_checks)
    platform_errors, platform_checks = framework_platform_errors(root, pulp_root, pulp_main_ref, defer_identity)
    errors.extend(platform_errors)
    checks.update(platform_checks)
    # What git tracks (every entry, gitlinks included) and what the checkout
    # holds: a submodule or other non-file entry under framework/ is an extra.
    staged = subprocess.run(["git", "-C", str(root), "ls-files", "-s", "-z", "--", FRAMEWORK_ROOT.rstrip("/")],
                            capture_output=True, check=False)
    present = {entry.split("\t", 1)[1] for entry in staged.stdout.decode("utf-8", errors="surrogateescape").split("\0")
               if entry.startswith("160000 ")}
    tracked = {entry.split("\t", 1)[1] for entry in
               staged.stdout.decode("utf-8", errors="surrogateescape").split("\0") if "\t" in entry}
    present |= {p.relative_to(root).as_posix() for p in framework.rglob("*")
                if (p.is_file() or p.is_symlink())
                and (not is_finder_metadata(p) or p.relative_to(root).as_posix() in tracked)}
    unrecorded, missing = sorted(present - recorded), sorted(recorded - present)
    checks["framework_external_unrecorded"] = [p for p in unrecorded if p.startswith(FRAMEWORK_ROOT + "external/")]
    checks["framework_unrecorded_files"] = unrecorded
    checks["framework_missing_files"] = missing
    if checks["framework_external_unrecorded"]:
        errors.append(f"framework/external/ holds {len(checks['framework_external_unrecorded'])} files "
                      "the transfer record does not list")
    if unrecorded:
        errors.append(f"framework/ holds {len(unrecorded)} files its file set (the transfer record and the "
                      f"ports ledger) does not list: {unrecorded[:5]}")
    if missing:
        errors.append(f"framework/ is missing {len(missing)} files its file set (the transfer record and the "
                      f"ports ledger) lists: {missing[:5]}")
    # The runtime collision census, permanent: framework/ now shares the
    # vellum namespace with native code, so a native declaration that collides
    # with a framework/ name fails here. A census that sees no declarations on
    # either side is itself an error (collision_errors), its built-in control.
    external_errors, external_checks = framework_external_errors(
        root, {r.get("framework_path"): r.get("framework_git_blob_sha") for r in transfer.get("records", [])})
    errors.extend(external_errors)
    checks.update(external_checks)
    rename_tool = load_rename_tool()
    census = tracked_collision_census(rename_tool, root, framework, external_checks.get("framework_external_updated", []))
    checks["framework_collision_census"] = {
        key: (len(value) if isinstance(value, (list, dict)) and key != "declarations" else value)
        for key, value in census.items() if key != "native_root"}
    if census.get("status") == "error":
        errors.append(f"framework collision census: {census['reason']}")
    errors.extend(f"framework collision census: {e}" for e in rename_tool.collision_errors(census))
    identity = load_rename_identity_verifier()
    tree = transfer.get("framework_tree", "")
    if not SHA_RE.fullmatch(str(tree)) or subprocess.run(
            ["git", "-C", str(root), "cat-file", "-e", f"{tree}^{{tree}}"], capture_output=True).returncode:
        errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: framework_tree {tree!r} is not a tree in this repository")
        return errors, checks
    if rejected_record:
        # A record already refused names nothing worth reading: its receipt path is the change's own text.
        return errors, checks
    named_receipt = transfer.get("export_receipt")
    # The boundary is the receipt directory's place under the resolved repository root, never wherever
    # that directory resolves to: a redirected receipts directory must not make an outside file contained.
    receipts_dir = root.resolve() / "provenance/mirror/receipts"
    try:
        # strict: a loop or a missing target is refused here on every Python, never followed.
        contained = isinstance(named_receipt, str) and (root / named_receipt).resolve(strict=True).is_relative_to(
            receipts_dir)
    except (OSError, ValueError, RuntimeError):  # an embedded NUL, or a loop (RuntimeError before 3.13)
        contained = False
    if not contained:
        errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: export_receipt must name a file under provenance/mirror/receipts/")
        return errors, checks
    try:
        receipt = json.loads((root / named_receipt).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError) as exc:
        errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: export receipt unreadable: {exc}")
        return errors, checks
    if receipt.get("pulp_sha") != transfer.get("pulp_sha") or receipt.get("mirror_tree") != transfer.get("mirror_tree"):
        errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: pulp_sha or mirror_tree differs from {transfer['export_receipt']}")
    receipt_files = {row["pulp_path"]: row["blob"] for row in receipt.get("files", [])}
    records = transfer.get("records", [])
    if {r.get("pulp_path"): r.get("pulp_git_blob_sha") for r in records} != receipt_files:
        errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: records differ from the export receipt's file list")
    checks["framework_transfer_records"] = len(records)
    if pulp_root is None:
        # Fail closed, as the mirror's origin proof does: only a lane that is
        # not the required provenance lane may defer the proof to it.
        checks["framework_transfer_proved"] = "deferred: no Pulp checkout"
        if not defer_identity:
            errors.append(f"{FRAMEWORK_TRANSFER_RECORD}: no Pulp checkout proved the transfer; pass --pulp-root")
        return errors, checks
    raw, source_errors = identity.raw_from_records(pulp_root, records, transfer.get("pulp_sha", ""), pulp_main_ref)
    proof = source_errors + identity.verify(raw, identity.git_tree(root, tree), transfer.get("rename", {}))
    checks["framework_transfer_proved"] = not proof
    errors.extend(f"framework transfer: {e}" for e in proof)
    return errors, checks


def names_nominmax_plainly(text: str) -> bool:
    """Whether each line of a header that names NOMINMAX is one of the allowed lines.

    They are the block `#ifndef NOMINMAX`, `#define NOMINMAX`, `#endif` on three
    lines in a row, where the last may be `#endif // NOMINMAX`, and a line that
    starts with `//` and holds no `*/`. Nothing else may stand in the block: a
    header with its code there uses NOMINMAX as its include guard.
    Lines are compared whole, as written. Comments and literals are not
    stripped first: a stripper that misreads one could hide a definition. A
    line after a line continuation is refused, and so is a name that a
    continuation splits or extends.
    """
    # Some compilers also continue a line at a backslash with trailing
    # whitespace, or at the trigraph for a backslash.
    continuation = r"(?:\\|\?\?/)[ \t\v\f]*"
    name = r"\bNOMINMAX\b"
    if len(re.findall(name, text)) != len(re.findall(name, re.sub(continuation + "\n", "", text))):
        return False
    blocks = [["#ifndef NOMINMAX", "#define NOMINMAX", end] for end in ("#endif", "#endif // NOMINMAX")]
    lines = ["", *text.split("\n")]
    in_block = {index + offset for index in range(len(lines)) if lines[index:index + 3] in blocks
                for offset in range(3)}
    for index, line in enumerate(lines):
        if not re.search(name, line):
            continue
        if re.search(continuation + r"\Z", lines[index - 1]):
            return False
        if index not in in_block and (not line.startswith("//") or "*/" in line):
            return False
    return True


def only_plain_nominmax(collisions, units: Iterable[Path], vendored: Iterable[Path],
                        other_natives: Iterable[Path]) -> bool:
    """Whether a shared NOMINMAX is only the plain Windows switch.

    NOMINMAX keeps <windows.h> from defining min and max. It belongs to the
    Windows SDK, and each header that includes <windows.h> may set it. The
    census reads two headers that do so behind #ifndef as a shared include
    guard, which would refuse every update of a vendored file that has it.

    True only if every framework/ header and every updated vendored header
    passes names_nominmax_plainly, and no other native header names NOMINMAX
    at all. False if any of these headers cannot be read as UTF-8.
    """
    def headers(paths: Iterable[Path]) -> list[str]:
        return [path.read_text(encoding="utf-8") for path in paths
                if path.suffix.lower() in collisions.HEADER_SUFFIXES]

    try:
        return (all(names_nominmax_plainly(text) for text in headers(units) + headers(vendored))
                and not any("NOMINMAX" in re.sub(r"\\[ \t\v\f]*\n", "", text) for text in headers(other_natives)))
    except (OSError, UnicodeDecodeError):
        return False


def tracked_collision_census(rename_tool, root: Path, framework: Path,
                             updated_external: Iterable[str] = ()) -> dict:
    """The collision census of framework/ against native Vellum, over tracked files.

    The census reads what the commit holds: `git ls-files`, nothing else. The
    tool's own walks read the filesystem and drop any path with a `build*`
    component or a SKIP_DIRS name, which suits a scratch tree before a rename
    but would hide a tracked native second copy (a force-added file under an
    ignored `build*/`, or under `third_party/`) and would read an untracked
    checkout inside this one (CI's .mirror-pulp) as native. So the census is
    assembled here from the pinned helper's scanner (census_tree, compare)
    over the tracked set. The one skipped place is framework/external/: the
    transferred third-party files, which the transfer record binds file for
    file. The tool and helper blobs stay as the transfer record pins them.
    """
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=False)
    if listed.returncode != 0:
        return {"status": "error", "reason": "cannot list tracked files"}
    collisions = rename_tool.collisions
    top = root.resolve()
    tracked = sorted(name for name in listed.stdout.decode("utf-8", errors="surrogateescape").split("\0") if name)
    prefix = framework.resolve().relative_to(top).as_posix() + "/"
    external = prefix + "external/"

    def source(name: str) -> bool:
        return Path(name).suffix.lower() in collisions.SOURCE_SUFFIXES

    units = [name for name in tracked if name.startswith(prefix) and not name.startswith(external)]
    # An updated third-party file (its blob is no longer the transfer
    # record's) has lost the external exemption: it is read as native.
    updated = set(updated_external)
    natives = [name for name in tracked if not name.startswith(prefix) or name in updated]
    mirror = collisions.census_tree(top / prefix.rstrip("/"), [top / n for n in units if source(n)],
                                    ("pulp", "vellum"), ("pulp", "vellum"))
    native = collisions.census_tree(top, [top / n for n in natives if source(n)], None, None)
    result = collisions.compare(mirror, native, "vellum")
    if any(entry["name"] == "NOMINMAX" for entry in result["include_guard_collisions"]):
        sources = [name for name in natives if source(name)]
        if only_plain_nominmax(collisions, [top / n for n in units if source(n)],
                               [top / n for n in sources if n in updated],
                               [top / n for n in sources if n not in updated]):
            result["include_guard_collisions"] = [entry for entry in result["include_guard_collisions"]
                                                  if entry["name"] != "NOMINMAX"]

    # Byte copies: a native file holding a framework/ file's exact blob. No file
    # is exempt: those that may use the units' names still may not copy a file
    # or define its classes. framework/external/ blobs shared natively are
    # third-party, listed rather than refused.
    native_blobs: dict[str, str] = {}
    native_classes: dict[str, str] = {}
    declaration = re.compile(r"@(?:interface|implementation)\s+([A-Za-z_]\w*)")
    objc_suffixes = rename_tool.OBJC_SOURCE_SUFFIXES
    for name in natives:
        path = top / name
        if not path.is_file() or path.is_symlink():
            continue
        data = path.read_bytes()
        native_blobs.setdefault(git_blob_sha(data), name)
        if Path(name).suffix.lower() in objc_suffixes and b"\0" not in data:
            for cls in declaration.findall(data.decode("utf-8", errors="replace")):
                native_classes.setdefault(cls, name)
    empty = git_blob_sha(b"")
    quarantine, third_party, objc = [], [], []
    for name in [n for n in tracked if n.startswith(prefix) and n not in updated]:
        path = top / name
        if not path.is_file() or path.is_symlink():
            continue
        data = path.read_bytes()
        blob = git_blob_sha(data)
        if name.startswith(external):
            if blob in native_blobs:
                third_party.append({"mirror": name, "native": native_blobs[blob]})
            continue
        if blob != empty and blob in native_blobs:
            quarantine.append({"mirror": name, "native": native_blobs[blob], "blob": blob})
        if Path(name).suffix.lower() in objc_suffixes and b"\0" not in data:
            for cls in declaration.findall(data.decode("utf-8", errors="replace")):
                if cls in native_classes:
                    objc.append({"class": cls, "mirror": name, "native": native_classes[cls]})
    result.update({"refused_units": [], "native_refusals": [], "blob_quarantine": quarantine,
                   "third_party_shared_blobs": third_party, "objc_class_collisions": objc,
                   "status": "checked"})
    return result


def load_rename_tool():
    path = Path(__file__).resolve().parents[1] / "mirror/rename_mirror_namespace.py"
    if "rename_mirror_namespace" in sys.modules:
        return sys.modules["rename_mirror_namespace"]
    spec = importlib.util.spec_from_file_location("rename_mirror_namespace", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Its dataclasses resolve their annotations through sys.modules.
    sys.modules["rename_mirror_namespace"] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules["rename_mirror_namespace"]
        raise
    return module


def load_rename_identity_verifier():
    path = Path(__file__).resolve().parents[1] / "mirror/verify_mirror_rename_identity.py"
    spec = importlib.util.spec_from_file_location("verify_mirror_rename_identity", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify(
    root: Path,
    pulp_root: Path | None = None,
    defer_mirror_identity: bool = False,
    mirror_edge_pulp_root: Path | None = None,
    pulp_main_ref: str = "origin/main",
) -> dict[str, object]:
    provenance = root / "provenance"
    errors: list[str] = []
    checks: dict[str, object] = {}

    pin_errors = mirror_edge_table_pin_errors(mirror_edge_pulp_root)
    checks["mirror_edge_table_matches_pin"] = not pin_errors
    checks["mirror_edge_table_proved_against_pulp"] = mirror_edge_pulp_root is not None and not pin_errors
    errors.extend(pin_errors)

    for name, expected in EXPECTED_HASHES.items():
        actual = sha256(provenance / name)
        checks[f"sha256:{name}"] = actual
        if actual != expected:
            errors.append(f"{name}: expected sha256 {expected}, got {actual}")

    extraction = json.loads((provenance / "pulp-extraction.json").read_text())
    lock = json.loads(
        (provenance / "pulp-observatory/provenance.lock").read_text()
    )
    authority_transferred, authority_errors = verify_authority_phase(
        extraction, lock
    )
    errors.extend(authority_errors)
    if extraction["source"]["commit"] != EXPECTED_SOURCE:
        errors.append("pulp-extraction.json source commit drifted")
    declared_hashes = {
        "cut-manifest.json": extraction["cut"]["manifest_sha256"],
        "cut-paths.txt": extraction["cut"]["path_specification_sha256"],
        "filter-repo-commit-map.txt": extraction["history_extraction"]["commit_map_sha256"],
        "filter-repo-ref-map.txt": extraction["history_extraction"]["ref_map_sha256"],
    }
    if declared_hashes != EXPECTED_HASHES:
        errors.append("pulp-extraction.json immutable digest declarations drifted")

    manifest = json.loads((provenance / "cut-manifest.json").read_text())
    entries = manifest.get("entries", [])
    unresolved = [entry for entry in entries if entry["classification"] == "unresolved"]
    checks["historical_manifest_entry_count"] = len(entries)
    checks["historical_unresolved_entry_count"] = len(unresolved)
    if len(entries) != extraction["cut"]["entry_count"] or len(entries) != 235:
        errors.append(f"cut manifest has {len(entries)} entries, expected 235")
    if len(unresolved) != extraction["cut"]["unresolved_entry_count"] or len(unresolved) != 39:
        errors.append(f"cut manifest has {len(unresolved)} unresolved entries, expected 39")
    if len({entry["source_path"] for entry in entries}) != len(entries):
        errors.append("cut manifest contains duplicate source paths")

    blobs = seed_blobs(root)
    blob_mismatches = []
    for entry in entries:
        historical_path = entry["source_path"]
        actual = blobs.get(historical_path)
        if actual != entry["git_blob_sha"]:
            blob_mismatches.append(
                {"path": historical_path, "expected": entry["git_blob_sha"], "actual": actual}
            )
    checks["historical_seed_blob_mismatches"] = blob_mismatches
    if blob_mismatches:
        errors.append(f"{len(blob_mismatches)} filtered-seed blobs differ from the cut manifest")

    source_row = None
    for line in (provenance / "filter-repo-commit-map.txt").read_text().splitlines():
        if line.startswith(EXPECTED_SOURCE + " "):
            source_row = line.split()[1]
            break
    checks["source_commit_map_row"] = source_row
    if source_row != "0" * 40:
        errors.append("expected source tip to map to zero because it touched no selected path")
    ref_map = (provenance / "filter-repo-ref-map.txt").read_text()
    if f"{EXPECTED_SOURCE} {FILTERED_SEED} refs/heads/main" not in ref_map:
        errors.append("filtered main ref mapping is missing or changed")

    boundary = configured_boundary(root)
    active_roots = tuple(boundary.get("active_source_roots", []))
    retired_prefixes = tuple(boundary.get("retired_prefixes", []))
    if active_roots != EXPECTED_ACTIVE_ROOTS:
        errors.append("active source roots differ from the required complete inventory")
    if retired_prefixes != EXPECTED_RETIRED_PREFIXES:
        errors.append("retired prefixes differ from the required extraction boundary")
    expected_mirror = {
        "root": MIRROR_ROOT,
        "origin_records": MIRROR_ORIGIN_RECORDS,
        "decision": MIRROR_DECISION,
    }
    if boundary.get("mirror") != expected_mirror:
        errors.append("mirror scope differs from the Decision 0010 boundary")
    expected_framework = {
        "root": FRAMEWORK_ROOT,
        "transfer_record": FRAMEWORK_TRANSFER_RECORD,
        "name_debt": FRAMEWORK_NAME_DEBT,
        "decision": MIRROR_DECISION,
    }
    if boundary.get("framework") != expected_framework:
        errors.append("framework scope differs from the Decision 0010 option (a) boundary")
    if boundary.get("rules") != EXPECTED_RULES:
        errors.append("declared boundary rules differ from the enforced rules")
    if not (root / MIRROR_DECISION).is_file():
        errors.append(f"{MIRROR_DECISION} is missing")

    inventory = sorted(path.relative_to(root).as_posix() for path in active_files(root, active_roots))
    checks["active_source_file_count"] = len(inventory)
    checks["active_source_files"] = inventory

    retired_findings = retired_path_findings(root, retired_prefixes)
    checks["retired_path_findings"] = retired_findings
    if retired_findings:
        errors.append(f"active tip still contains {len(retired_findings)} retired projection paths")

    records, record_errors = load_mirror_origin_records(root / MIRROR_ORIGIN_RECORDS)
    errors.extend(record_errors)
    checks["mirror_origin_record_count"] = len(records)

    # A Pulp-origin blob is legal only under the mirror root with a matching
    # record. In a native root it would be a second editable copy.
    pulp_origin_blobs = {
        entry["git_blob_sha"]
        for entry in entries
        if entry["source_path"] not in {"DEPENDENCIES.md", "LICENSE.md", "NOTICE.md"}
    } | {record["git_blob_sha"] for record in records}
    pulp_origin_blobs.discard(EMPTY_BLOB_SHA)
    copied_findings = copied_seed_findings(root, active_roots, pulp_origin_blobs)
    checks["active_historical_blob_matches"] = copied_findings
    if copied_findings:
        errors.append(
            f"native source contains {len(copied_findings)} unrecorded Pulp-origin blob copies"
        )
    test_blob_findings, pulp_tree_checked = framework_test_blob_findings(root, pulp_origin_blobs, pulp_root)
    checks["framework_test_pulp_blob_matches"] = test_blob_findings
    checks["framework_test_pulp_tree_checked"] = pulp_tree_checked
    if test_blob_findings:
        errors.append(f"{FRAMEWORK_TEST_ROOT} holds {len(test_blob_findings)} Pulp-origin blob copies")
    test_install_findings = framework_test_install_findings(root)
    checks["framework_test_install_rules"] = test_install_findings
    if test_install_findings:
        errors.append(f"{len(test_install_findings)} install rules would ship {FRAMEWORK_TEST_ROOT} content")

    mirror_inventory = sorted(path.relative_to(root).as_posix() for path in mirror_files(root))
    checks["mirror_file_count"] = len(mirror_inventory)
    origin_findings = mirror_origin_findings(root, records)
    checks["mirror_origin_findings"] = origin_findings
    if origin_findings:
        errors.append(f"mirror root has {len(origin_findings)} files without a matching origin record")
    # Fail closed: a self-consistent record proves nothing about origin, so a
    # mirrored file passes only where a Pulp checkout proved it. Lanes that are
    # not the required provenance lane may defer that proof to it.
    if pulp_root is not None:
        drift = mirror_edge_table_drift(pulp_root)
        checks["mirror_edge_table_matches_pulp"] = not drift
        errors.extend(drift)
        pulp_errors = verify_origins_against_pulp(pulp_root, records)
        checks["mirror_origins_verified_against_pulp"] = not pulp_errors
        errors.extend(pulp_errors)
    elif mirror_inventory and defer_mirror_identity:
        checks["mirror_identity_deferred"] = True
    elif mirror_inventory:
        errors.append(
            f"mirror root has {len(mirror_inventory)} files but no Pulp checkout proved "
            "them; pass --pulp-root"
        )
    export_verifier = load_mirror_export_verifier()
    landed_receipts = set(export_verifier.landed_receipts(root))
    unlanded = sorted(
        {record["export_receipt"] for record in records} - landed_receipts
    )
    checks["mirror_origin_records_naming_unlanded_receipts"] = unlanded
    if unlanded:
        errors.append(
            f"blob-origin records name {len(unlanded)} receipts absent from the receipt index"
        )
    export_report = export_verifier.verify(root, pulp_root)
    checks["mirror_export_receipts"] = export_report["receipts"]
    if pulp_root is not None:
        pin_errors, pin_rows = mirror_renderer_pin_check(
            root, pulp_root, export_verifier.landed_receipts(root))
        checks["mirror_renderer_pin_matches_lock"] = pin_rows
        errors.extend(pin_errors)
    else:
        checks["mirror_renderer_pin_matches_lock"] = "deferred: no Pulp checkout"
    checks["mirror_export_pulp_identity_checked"] = export_report["pulp_identity_checked"]
    errors.extend(f"mirror export: {error}" for error in export_report["errors"])
    edge_findings = mirror_edge_findings(root)
    checks["mirror_edge_findings"] = edge_findings
    if edge_findings:
        errors.append(f"mirror root has {len(edge_findings)} audio, plug-in, host, or product edges")
    # The export commit's own table must pass too, so an advanced table
    # cannot admit an edge the exporting gate refused.
    export_table_path = pulp_root / PULP_MIRROR_EDGE_TABLE if pulp_root is not None else None
    if export_table_path is not None and export_table_path.is_file() \
            and export_table_path.read_bytes() != MIRROR_EDGE_TABLE.read_bytes():
        # After the transfer the export's units are framework/; the export
        # commit's table still applies to them.
        units_prefix = FRAMEWORK_ROOT if (root / FRAMEWORK_ROOT).is_dir() else MIRROR_ROOT
        export_findings = mirror_edge_findings(root, json.loads(export_table_path.read_text(encoding="utf-8")),
                                               prefix=units_prefix)
        checks["mirror_edge_findings_under_export_table"] = export_findings
        if export_findings:
            errors.append(
                f"mirror root has {len(export_findings)} edges under the export commit's mirror-edge table")

    active_findings = scan_active_surface(root, active_roots)
    checks["active_forbidden_findings"] = active_findings
    if active_findings:
        errors.append(f"native build/authoring surface has {len(active_findings)} forbidden references")

    symlinks = symlink_findings(root, RENAMED_MIRROR_SCAN_ROOTS + (FRAMEWORK_ROOT.rstrip("/"),))
    checks["native_tree_symlinks"] = symlinks
    if symlinks:
        errors.append(f"native trees hold {len(symlinks)} symlinks, which the native scans cannot see through")
    renamed_findings = scan_renamed_mirror(root)
    checks["renamed_mirror_findings"] = renamed_findings
    if renamed_findings:
        errors.append(f"native trees use the renamed mirror's namespaces or headers {len(renamed_findings)} times")
    normalized_copies = normalized_copy_findings(root)
    checks["normalized_mirror_copies"] = normalized_copies
    if normalized_copies:
        errors.append(f"native trees hold {len(normalized_copies)} copies of mirror files (normalized content)")
    framework_errors, framework_checks = verify_framework(root, pulp_root, pulp_main_ref, defer_mirror_identity)
    checks.update(framework_checks)
    errors.extend(framework_errors)

    debt = provenance / "extraction-debt/initial.yaml"
    debt_status = top_level_scalar(debt, "status")
    open_debt_count = top_level_scalar(debt, "open_debt_count")
    debt_text = debt.read_text(encoding="utf-8")
    checks["extraction_debt"] = {"status": debt_status, "open_debt_count": open_debt_count}
    if debt_status != "closed" or open_debt_count != "0" or "\ndebts: []\n" not in debt_text:
        errors.append("extraction debt must be closed with zero open rows after seed retirement")

    dependency_lock = json.loads((provenance / "third-party-lock.json").read_text())
    dependencies = dependency_lock.get("dependencies")
    if not isinstance(dependencies, list):
        errors.append("third-party dependency inventory is malformed")
        dependencies = []
    for dependency in dependencies:
        if "path" in dependency and "sha256" in dependency:
            dependency_path = root / dependency["path"]
            if not dependency_path.is_file() or sha256(dependency_path) != dependency["sha256"]:
                errors.append(f"third-party checksum mismatch: {dependency['path']}")
    checks["active_third_party_dependency_count"] = len(dependencies)

    return {
        "schema_version": 3,
        "status": "pass" if not errors else "fail",
        "authority_transferred": authority_transferred,
        "raw_seed_present_at_active_tip": bool(retired_findings or copied_findings),
        "checks": checks,
        "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--pulp-root",
        type=Path,
        help="Pulp checkout used to prove every mirror origin record",
    )
    parser.add_argument(
        "--mirror-edge-pulp-root",
        type=Path,
        help="Pulp checkout of the commit mirror_edge_patterns.pin.json names",
    )
    parser.add_argument(
        "--defer-mirror-identity",
        action="store_true",
        help="leave the Pulp identity proof of mirror/ to the required provenance lane",
    )
    parser.add_argument(
        "--pulp-main-ref",
        default="origin/main",
        help="the ref in --pulp-root that the framework transfer's Pulp commit must descend into",
    )
    args = parser.parse_args()
    report = verify(
        args.root.resolve(),
        args.pulp_root.resolve() if args.pulp_root else None,
        defer_mirror_identity=args.defer_mirror_identity,
        mirror_edge_pulp_root=args.mirror_edge_pulp_root.resolve() if args.mirror_edge_pulp_root else None,
        pulp_main_ref=args.pulp_main_ref,
    )
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
