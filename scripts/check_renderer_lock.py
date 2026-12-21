#!/usr/bin/env python3
"""Fail when any copy of the Skia/Dawn pin disagrees with gpu-runtime's lock.

gpu-runtime/renderer-lock.json is the one place the chrome/mNNN milestone and
the skia-builder digests are written. Everything else either reads it or is a
record that must agree with it:

  read      cmake/VellumSkiaDawn.cmake and .github/workflows/gpu-macos.yml load
            the lock; neither may carry a digest or milestone of its own.
  agree     the macOS row's own `release` and `builder_commit`, when it has them
            (otherwise the lock's milestone and builder.commit), are the release
            and builder every record below must name.
            provenance/third-party-lock.json (the release-eligibility lock),
            provenance/renderer-attestation.json (the builder's records) and
            the documents that quote the pin must name exactly the lock's
            milestone, asset, digests and source commits.
  evidence  every row other than macos-arm64 must agree, field by field, with
            provenance/renderer-platform-evidence.json, the pinned record of what
            skia-builder published for the row's release (see
            scripts/renderer_platform_evidence.py).
  nowhere   no other tracked file may contain a locked digest, so a new hand
            copy cannot appear unnoticed. Mirror export closures and verifier
            test data are recorded evidence, checked by their own verifiers.

Usage: check_renderer_lock.py [--root <vellum-checkout>]
Exit 0 when every copy agrees, 1 with one line per disagreement otherwise.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(Path(__file__).resolve().parent))
import renderer_platform_evidence as evidence  # noqa: E402
from collect_release_tag_rulesets import strict_object  # noqa: E402

sys.path.append(str(ROOT / "tools/mirror"))
import platform_closures  # noqa: E402

LOCK = "gpu-runtime/renderer-lock.json"
WORKAROUNDS = "gpu-runtime/workarounds.json"
WORKAROUND_SCHEMA = "gpu-runtime.workarounds.v1"
SCHEMA = "gpu-runtime.renderer-lock.v1"
PLATFORM = "macos-arm64"
HEX_64 = re.compile(r"\b[0-9a-f]{64}\b")
# Any-case digests in other files: an UPPERCASE hand copy is still a copy.
ANY_HEX_64 = re.compile(r"\b[0-9a-fA-F]{64}\b")
WORKAROUND_MARKER = re.compile(r"workaround\(([a-z0-9][a-z0-9_.-]*)\)")
WORKAROUND_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")


def digests_in(text: str) -> set[str]:
    return {match.lower() for match in ANY_HEX_64.findall(text)}
HEX_40 = re.compile(r"^([0-9a-f]{64}|[0-9a-f]{40})$")
MILESTONE = re.compile(r"\bchrome/m[0-9]+\b")
# A platform row's release: the lock's milestone, or an attested release of it.
RELEASE = re.compile(r"chrome/m([0-9]+)(-attested\.[0-9]+)?")
# The libraries cmake/VellumSkiaDawn.cmake links, by stem.
REQUIRED_LIBRARIES = ("skia", "dawn_combined", "svg", "skresources", "skshaper",
                      "skparagraph", "skunicode_core", "skunicode_icu")

# Build inputs that must read the lock rather than restate it.
READERS = {
    "cmake/VellumSkiaDawn.cmake": "gpu_runtime_read_renderer_lock(",
    ".github/workflows/gpu-macos.yml": LOCK,
}
# Records checked field by field below.
RECORDS = ("provenance/third-party-lock.json", "provenance/renderer-attestation.json")
# Documents that quote the pin for readers; each must quote the lock exactly.
DOCUMENTS = ("README.md", "DEPENDENCIES.md", "NOTICE.md", "docs/getting-started.md",
             "docs/provenance/renderer-release-attestation.md")
# Documents that give the asset's digest next to its name for a reader to check.
DOCUMENTS_WITH_DIGEST = ("DEPENDENCIES.md", "docs/getting-started.md")
# Recorded evidence that legitimately holds a digest and has its own verifier.
# The mirror-receipt verifier holds the one superseded renderer pin by design
# (PRIOR_RENDERER_PIN), so it is not a hand copy of the current lock.
PRIOR_PIN_HOLDER = "tools/provenance/verify_extraction.py"
EVIDENCE = ("provenance/mirror/closures/*", "tools/provenance/testdata/*",
            "scripts/testdata/renderer_platform/*",
            # The header tree of the archive the closures were exported
            # against, keyed by that archive's digest; tools/mirror/mirror_package.py
            # checks it.
            "tools/mirror/closure_renderer_headers.json")


def load_lock(root: Path, problems: list[str]) -> dict | None:
    try:
        lock = json.loads((root / LOCK).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        problems.append(f"{LOCK}: cannot be read: {error}")
        return None
    if lock.get("schema") != SCHEMA:
        problems.append(f"{LOCK}: schema is {lock.get('schema')!r}, expected {SCHEMA}")
    if not isinstance(lock.get("milestone"), str) or not MILESTONE.fullmatch(lock["milestone"]):
        problems.append(f"{LOCK}: milestone is not chrome/mNNN")
    builder = lock.get("builder") or {}
    sources = lock.get("sources") or {}
    for label, value in (("builder.commit", builder.get("commit")),
                         ("sources.skia", sources.get("skia")),
                         ("sources.dawn", sources.get("dawn"))):
        if not isinstance(value, str) or not HEX_40.fullmatch(value):
            problems.append(f"{LOCK}: {label} is not a 40-character commit")
    platforms = lock.get("platforms") or {}
    if not isinstance(platforms.get(PLATFORM), dict):
        problems.append(f"{LOCK}: platform {PLATFORM} is missing")
        return None
    seen: dict[str, str] = {}
    seen_assets: dict[str, str] = {}
    for key, platform in platforms.items():
        if not isinstance(platform, dict):
            problems.append(f"{LOCK}: platform {key} is not an object")
            continue
        check_platform_row(key, platform, lock.get("milestone"), seen, seen_assets, problems)
    return None if problems else lock


def workaround_source_text(root: Path) -> str:
    """Read source trees where pin-bound workaround markers are allowed."""
    chunks: list[str] = []
    for directory in (root / "framework", root / "gpu-runtime"):
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*")):
            if not path.is_file() or path == root / WORKAROUNDS:
                continue
            try:
                chunks.append(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
    return "\n".join(chunks)


def check_workarounds(root: Path, lock: dict, problems: list[str]) -> None:
    path = root / WORKAROUNDS
    try:
        ledger = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        problems.append(f"{WORKAROUNDS}: cannot be read: {error}")
        return
    if not isinstance(ledger, dict) or ledger.get("schema") != WORKAROUND_SCHEMA:
        problems.append(f"{WORKAROUNDS}: schema is not {WORKAROUND_SCHEMA}")
        return
    entries = ledger.get("entries")
    if not isinstance(entries, list):
        problems.append(f"{WORKAROUNDS}: entries is not an array")
        return

    source_text = workaround_source_text(root)
    source_markers = set(WORKAROUND_MARKER.findall(source_text))
    entry_markers: set[str] = set()
    entry_ids: set[str] = set()
    identities = {
        "skia": lock["sources"]["skia"],
        "dawn": lock["sources"]["dawn"],
        "builder": effective_builder_commit(lock),
    }
    stale: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            problems.append(f"{WORKAROUNDS}: entry is not an object")
            continue
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not WORKAROUND_ID.fullmatch(entry_id):
            problems.append(f"{WORKAROUNDS}: entry has an invalid id {entry_id!r}")
            continue
        if entry_id in entry_ids:
            problems.append(f"{WORKAROUNDS}: duplicate entry id {entry_id}")
        entry_ids.add(entry_id)
        kind = entry.get("kind")
        marker = entry.get("marker")
        patch_id = entry.get("patch_id")
        if kind == "source":
            if not isinstance(marker, str) or marker != entry_id:
                problems.append(f"{WORKAROUNDS}: {entry_id} source marker must equal id")
            else:
                entry_markers.add(marker)
                if marker not in source_markers:
                    problems.append(f"{WORKAROUNDS}: orphaned entry {entry_id}; marker is missing")
        elif kind == "builder":
            if not isinstance(patch_id, str) or not patch_id:
                problems.append(f"{WORKAROUNDS}: {entry_id} builder entry has no patch_id")
            else:
                entry_markers.add(patch_id)
                if patch_id not in source_text:
                    problems.append(f"{WORKAROUNDS}: orphaned entry {entry_id}; patch {patch_id} is missing")
        else:
            problems.append(f"{WORKAROUNDS}: {entry_id} has invalid kind {kind!r}")
        validated = entry.get("validated")
        if not isinstance(validated, dict):
            problems.append(f"{WORKAROUNDS}: {entry_id} has no validated identities")
            continue
        for name in ("skia", "dawn", "builder"):
            if not isinstance(validated.get(name), str) or not HEX_40.fullmatch(validated[name]):
                problems.append(f"{WORKAROUNDS}: {entry_id} has an invalid validated {name} identity")
        changed = [name for name in ("skia", "dawn") if validated.get(name) != identities[name]]
        if changed:
            stale.append(entry_id)

    unrecorded = sorted(source_markers - entry_markers)
    for marker in unrecorded:
        problems.append(f"{WORKAROUNDS}: source marker {marker} has no ledger entry")
    if stale:
        problems.append(f"{WORKAROUNDS}: stale entries after pin change: {', '.join(sorted(set(stale)))}")


def effective_release(lock: dict, key: str = PLATFORM) -> str:
    """The release a row's asset is downloaded from: its own, else the milestone."""
    release = (lock["platforms"][key] or {}).get("release")
    return release if isinstance(release, str) else lock["milestone"]


def effective_builder_commit(lock: dict) -> str:
    """The builder commit the macOS asset was built at: the row's own, else the lock's."""
    commit = (lock["platforms"][PLATFORM] or {}).get("builder_commit")
    return commit if isinstance(commit, str) else lock["builder"]["commit"]


def check_release(key: str, platform: dict, milestone: object, problems: list[str]) -> None:
    """The release rules gpu-runtime/cmake/GpuRuntimeRendererLock.cmake enforces too.

    A row's release is of the lock's milestone. macos-arm64 may omit it (the
    milestone's own release) or name any release of the milestone; every other
    platform must name an attested release, never a mutable chrome/mNNN tag.
    """
    release = platform.get("release")
    # Absent is fine for macos-arm64; an explicit null (or any non-string) is
    # malformed, as in the CMake reader.
    if key == PLATFORM and "release" not in platform:
        return
    found = RELEASE.fullmatch(release) if isinstance(release, str) else None
    if not found or (key != PLATFORM and not found.group(2)):
        expected = "chrome/mNNN[-attested.N]" if key == PLATFORM else "chrome/mNNN-attested.N"
        problems.append(f"{LOCK}: {key} release is not {expected}")
    elif isinstance(milestone, str) and f"chrome/m{found.group(1)}" != milestone:
        problems.append(f"{LOCK}: {key} release {release} is not of milestone {milestone}")


def check_platform_row(key: str, platform: dict, milestone: object, seen: dict[str, str],
                       seen_assets: dict[str, str], problems: list[str]) -> None:
    archives = platform.get("archives")
    if not isinstance(archives, dict) or not archives:
        problems.append(f"{LOCK}: {key} lists no archives")
        archives = {}
    labelled = [(f"{key} asset", platform.get("sha256")),
                *((f"{key} {name}", value) for name, value in archives.items())]
    for label, value in labelled:
        if not isinstance(value, str) or not HEX_64.fullmatch(value):
            problems.append(f"{LOCK}: {label} digest is missing or malformed")
        elif not value.strip("0"):
            problems.append(f"{LOCK}: {label} digest is an all-zero placeholder")
        elif value in seen:
            problems.append(f"{LOCK}: {label} digest repeats {seen[value]}")
        else:
            seen[value] = label
    check_release(key, platform, milestone, problems)
    if platform.get("configuration") != "Release":
        problems.append(f"{LOCK}: {key} configuration is {platform.get('configuration')!r}, "
                        "expected 'Release'")
    if key != PLATFORM or "builder_commit" in platform:
        if not isinstance(platform.get("builder_commit"), str) or \
                not HEX_40.fullmatch(platform["builder_commit"]):
            problems.append(f"{LOCK}: {key} builder_commit is not a 40-character commit")
    asset = platform.get("asset")
    if not isinstance(asset, str) or not re.fullmatch(
            r"skia-build-[a-z0-9_.-]+-gpu(?:-simd)?-release\.zip", asset):
        problems.append(f"{LOCK}: {key} asset name is not a skia-builder GPU release zip")
    elif asset in seen_assets:
        problems.append(f"{LOCK}: {key} asset {asset} repeats {seen_assets[asset]}")
    else:
        seen_assets[asset] = key
    root = platform.get("archive_root")
    if not isinstance(root, str) or not re.fullmatch(r"build/[A-Za-z0-9_./-]+", root) or ".." in root:
        problems.append(f"{LOCK}: {key} archive_root is not a build/ relative path")
    suffix = ".lib" if key.startswith("windows-") else ".a"
    libraries = tuple(name for name in REQUIRED_LIBRARIES
                      if not (key.startswith("wasm") and name == "dawn_combined"))
    for library in libraries:
        name = f"{library}.lib" if suffix == ".lib" else f"lib{library}.a"
        if archives and name not in archives:
            problems.append(f"{LOCK}: {key} does not lock {name}")


def asset_url(lock: dict) -> str:
    platform = lock["platforms"][PLATFORM]
    return "/".join((lock["builder"]["repository"], "releases/download",
                     effective_release(lock), platform["asset"]))


def locked_digests(lock: dict) -> set[str]:
    return {digest for platform in lock["platforms"].values()
            for digest in (platform["sha256"], *platform["archives"].values())}


def check_readers(root: Path, lock: dict, problems: list[str]) -> None:
    for relative, marker in READERS.items():
        text = (root / relative).read_text(encoding="utf-8")
        if marker not in text:
            problems.append(f"{relative}: does not read {LOCK}")
        for digest in sorted(digests_in(text) & locked_digests(lock)):
            problems.append(f"{relative}: restates locked digest {digest}; read it from {LOCK}")
        for milestone in sorted(set(MILESTONE.findall(text))):
            problems.append(f"{relative}: restates milestone {milestone}; read it from {LOCK}")


def check_cmake_names(root: Path, lock: dict, problems: list[str]) -> None:
    text = (root / "cmake/VellumSkiaDawn.cmake").read_text(encoding="utf-8")
    archives = {name for row in lock["platforms"].values() for name in row["archives"]}
    # Libraries are named directly (_vellum_renderer_SHA256_libfoo.a) or through a
    # per-library name variable (set(_vellum_foo_name "libfoo.a")); read both.
    direct = re.findall(r"_vellum_renderer_SHA256_(lib[A-Za-z0-9_]+\.a)", text)
    named = re.findall(r'set\(_vellum_[a-z0-9_]+_name\s+"(lib[A-Za-z0-9_]+\.a)"\)', text)
    # Windows names are the stem plus the archive suffix variable
    # (set(_vellum_foo_name "foo${_vellum_archive_suffix}")) or a literal foo.lib.
    stems = re.findall(r'set\(_vellum_[a-z0-9_]+_name\s+"([A-Za-z0-9_]+)\$\{_vellum_archive_suffix\}"\)', text)
    windows = [f"{stem}.lib" for stem in stems] + re.findall(r'"([A-Za-z0-9_]+\.lib)"', text)
    # Until the lock holds a Windows row there is nothing to compare them with.
    if not any(key.startswith("windows-") for key in lock["platforms"]):
        windows = []
    for name in sorted(set(direct) | set(named) | set(windows)):
        if name not in archives:
            problems.append(f"cmake/VellumSkiaDawn.cmake: reads {name}, which the lock does not lock")


def check_third_party_lock(root: Path, lock: dict, problems: list[str]) -> None:
    relative = RECORDS[0]
    data = json.loads((root / relative).read_text(encoding="utf-8"))
    renderer = data["runtime_toolchain_dependencies"]["renderer"]
    artifact = renderer["artifact"]
    platform = lock["platforms"][PLATFORM]
    expected = {
        "repository": lock["builder"]["repository"],
        "release_tag": effective_release(lock),
        "name": platform["asset"],
        "url": asset_url(lock),
        "sha256": platform["sha256"],
        "builder_commit": effective_builder_commit(lock),
        "target": PLATFORM,
        "configuration": platform["configuration"],
        "archive_root": platform["archive_root"],
    }
    for field, value in expected.items():
        if artifact.get(field) != value:
            problems.append(f"{relative}: renderer artifact {field} is {artifact.get(field)!r}, "
                            f"the lock says {value!r}")
    archives = {row["name"]: row["sha256"] for row in renderer["archives"]}
    if archives != platform["archives"]:
        names = sorted(set(archives) ^ set(platform["archives"]) |
                       {name for name in archives if archives[name] != platform["archives"].get(name)})
        problems.append(f"{relative}: renderer archives differ from the lock: {', '.join(names)}")
    identities = renderer["source_identities"]
    for name, commit in (("skia", lock["sources"]["skia"]), ("dawn", lock["sources"]["dawn"]),
                         ("builder", effective_builder_commit(lock))):
        if identities.get(name, {}).get("commit") != commit:
            problems.append(f"{relative}: {name} source commit differs from the lock")
    if identities.get("skia", {}).get("ref") != f"refs/heads/{lock['milestone']}":
        problems.append(f"{relative}: skia source ref is not refs/heads/{lock['milestone']}")
    rows = [row for row in data["dependencies"]
            if row.get("name") == "Skia Graphite and Dawn renderer toolchain"]
    if len(rows) != 1 or rows[0].get("version") != lock["milestone"] \
            or rows[0].get("sha256") != platform["sha256"]:
        problems.append(f"{relative}: the renderer dependency row differs from the lock")


def check_attestation(root: Path, lock: dict, problems: list[str]) -> None:
    relative = RECORDS[1]
    record = json.loads((root / relative).read_text(encoding="utf-8"))
    artifact = record.get("artifact") or {}
    platform = lock["platforms"][PLATFORM]
    for field, value in (("repository", lock["builder"]["repository"]),
                         ("release_tag", effective_release(lock)),
                         ("name", platform["asset"]),
                         ("sha256", platform["sha256"])):
        if artifact.get(field) != value:
            problems.append(f"{relative}: artifact {field} is {artifact.get(field)!r}, "
                            f"the lock says {value!r}")
    identities = record.get("source_identities") or {}
    for name, commit in (("skia", lock["sources"]["skia"]), ("dawn", lock["sources"]["dawn"]),
                         ("builder", effective_builder_commit(lock))):
        if (identities.get(name) or {}).get("commit") != commit:
            problems.append(f"{relative}: {name} source commit differs from the lock")
    if record.get("build_identity", {}).get("target") != PLATFORM:
        problems.append(f"{relative}: build target is not {PLATFORM}")
    release = "/".join((lock["builder"]["repository"], "releases/download",
                        effective_release(lock), ""))
    for url in re.findall(r'"url":\s*"([^"]+)"', json.dumps(record)):
        if not url.startswith(release):
            problems.append(f"{relative}: record {url} is not an asset of the locked release")


def check_documents(root: Path, lock: dict, problems: list[str]) -> None:
    platform = lock["platforms"][PLATFORM]
    for relative in DOCUMENTS:
        path = root / relative
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for milestone in sorted(set(MILESTONE.findall(text)) - {lock["milestone"]}):
            problems.append(f"{relative}: names {milestone}; the lock is {lock['milestone']}")
        if relative in DOCUMENTS_WITH_DIGEST and platform["sha256"] not in text:
            problems.append(f"{relative}: quotes {platform['asset']} without the lock's digest")
        for digest in sorted(digests_in(text)):
            if digest in locked_digests(lock):
                continue
            # A stale renderer digest next to the asset name is the drift this
            # catches; other digests in these documents pin other inputs.
            for line in text.splitlines():
                if digest in line and platform["asset"] in line:
                    problems.append(f"{relative}: quotes {platform['asset']} with stale digest {digest}")


def tracked_files(root: Path) -> list[str]:
    result = subprocess.run(["git", "-C", str(root), "ls-files", "-z"],
                            capture_output=True, check=False)
    if result.returncode != 0:
        return sorted(path.relative_to(root).as_posix()
                      for path in root.rglob("*") if path.is_file() and ".git" not in path.parts)
    return sorted(name for name in result.stdout.decode("utf-8").split("\0") if name)


def without_bound_renderer_digest(root: Path, text: str, key: str, lock: dict,
                                  problems: list[str]) -> str:
    """Blank only the indexed closure's own renderer_asset.sha256 value.

    The record must pass the full platform-closure validator (schema, configure
    identity, export and manifest bindings) and name the lock row's asset, or no
    digest is excluded. The rest of the text is scanned exactly as written: it is
    never re-serialized, so JSON escaping cannot move a word boundary.
    """
    row = lock["platforms"].get(key)
    if not row:
        return text
    try:
        # The loader keeps the last of a repeated key; refuse text where the
        # field it validated and the field blanked below could differ.
        json.loads(text, object_pairs_hook=strict_object)
    except ValueError:
        return text
    try:
        record, _ = platform_closures.load_record(root, key)
    except platform_closures.RecordError as error:
        problems.append(str(error))
        return text
    if record.get("renderer_asset") != {"name": row["asset"], "sha256": row["sha256"]}:
        return text
    span = json_value_span(text, ("renderer_asset", "sha256"))
    if span is None or json.loads(text[span[0]:span[1]]) != row["sha256"]:
        return text
    return text[:span[0] + 1] + "." * (span[1] - span[0] - 2) + text[span[1] - 1:]


def json_value_span(text: str, path: tuple[str, ...]) -> tuple[int, int] | None:
    """Offsets of the string value at `path` from the top-level object, by decoded member names.

    The text was already loaded without repeated keys, so each decoded name
    occurs once per object. Escaped member names resolve to their decoded form,
    and a same-named member of a nested object is never the top-level one.
    """
    space = re.compile(r"\s*")
    scalar = re.compile(r"[^,\]}\s]+")

    def skip(index: int) -> int:
        return space.match(text, index).end()

    def end_of(index: int) -> int:
        index = skip(index)
        if text[index] == '"':
            return json.decoder.scanstring(text, index + 1)[1]
        if text[index] in "{[":
            close = "}" if text[index] == "{" else "]"
            index = skip(index + 1)
            if text[index] == close:
                return index + 1
            while True:
                if close == "}":
                    index = skip(json.decoder.scanstring(text, skip(index) + 1)[1])
                    index = skip(index + 1)  # the colon
                index = skip(end_of(index))
                if text[index] == close:
                    return index + 1
                index = skip(index + 1)  # the comma
        return scalar.match(text, index).end()

    def member(index: int, name: str) -> tuple[int, int] | None:
        index = skip(index)
        if text[index] != "{":
            return None
        index = skip(index + 1)
        while text[index] != "}":
            key, index = json.decoder.scanstring(text, index + 1)
            start = skip(skip(index) + 1)
            stop = end_of(start)
            if key == name:
                return start, stop
            index = skip(stop)
            index = skip(index + 1) if text[index] == "," else index
        return None

    try:
        start = 0
        for name in path:
            found = member(start, name)
            if found is None:
                return None
            start = found[0]
        return found if text[start] == '"' else None
    except (IndexError, ValueError, AttributeError):
        return None


def bound_manifest_rows(root: Path, records: dict[str, str], lock: dict) -> dict[str, dict]:
    """Closure manifest path -> the lock row its verified record links.

    A manifest is bound only when its platform's record is indexed, passes the
    full platform-closure validator (which binds each manifest's bytes to the
    record) and links the lock row's asset.
    """
    bound: dict[str, dict] = {}
    for key in sorted(set(records.values())):
        row = lock["platforms"].get(key)
        if not row:
            continue
        try:
            record, _ = platform_closures.load_record(root, key)
        except platform_closures.RecordError:
            continue  # without_bound_renderer_digest reports the error
        if record.get("renderer_asset") != {"name": row["asset"], "sha256": row["sha256"]}:
            continue
        for unit in record["units"]:
            bound[unit["closure_manifest"]] = row
    return bound


def renderer_input_digests(text: str, row: dict) -> list[str]:
    """The row digests a manifest holds in the fields that name its renderer archive.

    Pulp's exporter writes them only in a renderer input: an entry of
    `external_inputs`, or of a target's `external_link_inputs`, whose
    `asset_sha256` is the row's asset digest. Such an entry may hold that
    asset digest there and, as its `sha256` or `archive.sha256`, one of the
    row's own archive digests. A digest anywhere else, any other row's digest,
    and a unit that declares no renderer input are all reported by the caller.
    """
    try:
        manifest = json.loads(text, object_pairs_hook=strict_object)
    except ValueError:
        return []
    if not isinstance(manifest, dict):
        return []
    archives = set(row["archives"].values())
    entries: list[tuple[dict, str]] = []
    for entry in manifest.get("external_inputs") or []:
        entries.append((entry, "sha256"))
    for target in manifest.get("targets") or []:
        if isinstance(target, dict):
            for entry in target.get("external_link_inputs") or []:
                entries.append((entry, "archive"))
    held: list[str] = []
    for entry, where in entries:
        if not isinstance(entry, dict) or entry.get("asset_sha256") != row["sha256"]:
            continue
        held.append(row["sha256"])
        archive = entry.get("archive") if where == "archive" else entry
        value = archive.get("sha256") if isinstance(archive, dict) else None
        if isinstance(value, str) and value in archives:
            held.append(value)
    return held


def check_no_other_copies(root: Path, lock: dict, problems: list[str]) -> None:
    allowed = {LOCK, evidence.EVIDENCE, PRIOR_PIN_HOLDER, *READERS, *RECORDS, *DOCUMENTS}
    digests = locked_digests(lock)
    tracked = tracked_files(root)
    records = {}
    if platform_closures.INDEX in tracked:
        try:
            records = {path: key for key, path in platform_closures.index(root).items()}
        except platform_closures.RecordError as error:
            problems.append(str(error))
    manifests = bound_manifest_rows(root, records, lock)
    for relative in tracked:
        if relative in allowed or any(fnmatch.fnmatch(relative, pattern) for pattern in EVIDENCE):
            continue
        if relative.startswith(("mirror/", "framework/")):
            # The mirror, and framework/ that it became, are Pulp's source,
            # verified byte for byte by the export receipts and the transfer
            # record; they pin no renderer digest of their own.
            continue
        path = root / relative
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if relative in records and not path.is_symlink():
            text = without_bound_renderer_digest(root, text, records[relative], lock, problems)
        counts = {digest: len([m for m in ANY_HEX_64.findall(text) if m.lower() == digest])
                  for digest in digests_in(text) & digests}
        if relative in manifests and not path.is_symlink():
            for digest in renderer_input_digests(text, manifests[relative]):
                if digest in counts:
                    counts[digest] -= 1
        for digest in sorted(d for d, count in counts.items() if count > 0):
            problems.append(f"{relative}: holds locked digest {digest}; read it from {LOCK}")


def check_platform_evidence(root: Path, lock: dict, problems: list[str]) -> None:
    """Every non-macOS row must agree with the pinned release evidence."""
    path = root / evidence.EVIDENCE
    text = path.read_text(encoding="utf-8") if path.is_file() else None
    evidence.check_rows(lock, text, evidence.platform_keys(root), LOCK, problems)


def check(root: Path) -> list[str]:
    problems: list[str] = []
    lock = load_lock(root, problems)
    if lock is None:
        return problems
    check_workarounds(root, lock, problems)
    check_platform_evidence(root, lock, problems)
    check_readers(root, lock, problems)
    check_cmake_names(root, lock, problems)
    check_third_party_lock(root, lock, problems)
    check_attestation(root, lock, problems)
    check_documents(root, lock, problems)
    check_no_other_copies(root, lock, problems)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    problems = check(args.root.resolve())
    for problem in problems:
        print(f"renderer lock drift: {problem}", file=sys.stderr)
    if not problems:
        print(f"renderer lock: every copy agrees with {LOCK}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
