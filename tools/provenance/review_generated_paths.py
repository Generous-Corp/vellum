"""Derive review-size exemptions from verified exact-origin framework imports.

The Shipyard reviewer consumes exact paths from ``[review].generated_paths``.
This module supplies the fail-closed inventory used to keep that declaration
aligned with the ports ledger. A path is eligible only when its active ledger
row names a Pulp commit and recorded framework blob, and the checked-out file
has that blob. Native rows, removed rows, malformed rows and byte mismatches
stay in the ordinary review budget.
"""

from __future__ import annotations

import json
import hashlib
import sys
from pathlib import Path, PurePosixPath

try:
    from tools.mirror import framework_ports
except ModuleNotFoundError:  # Direct execution from tools/provenance.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mirror"))
    import framework_ports


TRANSFER = "provenance/framework/transfer.json"
PORTS_MANIFEST = "provenance/framework/ports.d-manifest.json"
PORTS_ROW_DIR = "provenance/framework/ports.d"
CONFIG = ".shipyard/config.toml"
PLATFORM_PREFIX = "provenance/framework/platforms/"
FRAMEWORK_PREFIX = "framework/"
PROOF_CHECK = "forbidden-deps"
PROOF_STEP = "Verify active-source quarantine and forbidden dependencies"
REVIEW_SCRIPT = "tools/provenance/review_generated_paths.py"


def git_blob_sha(data: bytes) -> str:
    """Return the Git blob object id for ``data``."""
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()  # noqa: S324 - Git object identity


def _transferred(root: Path) -> set[str]:
    try:
        document = json.loads((root / TRANSFER).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return set()
    records = document.get("records") if isinstance(document, dict) else None
    if not isinstance(records, list):
        return set()
    return {row["framework_path"] for row in records
            if isinstance(row, dict) and isinstance(row.get("framework_path"), str)}


def exact_origin_paths(root: Path) -> tuple[set[str], list[str]]:
    """Return active Pulp-origin framework paths whose bytes match their rows."""
    entries, errors = framework_ports.load_entries(root)
    if errors:
        return set(), errors
    added, _, replay_errors = framework_ports.replay(
        [row for _, row in entries], _transferred(root))
    if replay_errors:
        return set(), replay_errors
    eligible: set[str] = set()
    for path, row in sorted(added.items()):
        if row.get("origin") != "pulp" or not row.get("pulp_commits") or not row.get("framework_blob"):
            continue
        file = root / path
        if not file.is_file() or file.is_symlink():
            continue
        if git_blob_sha(file.read_bytes()) == row["framework_blob"]:
            eligible.add(path)
    return eligible, []


def _unique_members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A JSON object whose members are all distinct; a parser keeps only the last of two."""
    document = dict(pairs)
    if len(document) != len(pairs):
        raise ValueError("an object names one member twice")
    return document


def ports_manifest_errors(root: Path) -> list[str]:
    """Fail closed when the manifest no longer covers every active ports.d row."""
    manifest = root / PORTS_MANIFEST
    try:
        document = json.loads(manifest.read_text(encoding="utf-8"), object_pairs_hook=_unique_members)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return [f"{PORTS_MANIFEST}: cannot read manifest: {exc}"]
    rows = document.get("rows") if isinstance(document, dict) else None
    schema = document.get("schema") if isinstance(document, dict) else None
    if schema != "vellum.framework-ports-d-manifest.v2" or not isinstance(rows, dict):
        return [f"{PORTS_MANIFEST}: invalid manifest schema"]

    row_dir = root / PORTS_ROW_DIR
    if not row_dir.exists():
        expected = []
    elif not row_dir.is_dir() or row_dir.is_symlink():
        return [f"{PORTS_ROW_DIR}: manifest inventory is not a regular directory"]
    else:
        expected = sorted(
            path.relative_to(root).as_posix()
            for path in row_dir.iterdir()
            if path.is_file() and not path.is_symlink()
        )
    listed: list[str] = []
    errors: list[str] = []
    for file, digest in rows.items():
        parsed = PurePosixPath(file)
        if (parsed.is_absolute() or any(part in ("", ".", "..") for part in parsed.parts)
                or not file.startswith(f"{PORTS_ROW_DIR}/")):
            errors.append(f"{PORTS_MANIFEST}: unsafe row path: {file}")
            continue
        listed.append(file)
        path = root / file
        if not path.is_file() or path.is_symlink():
            errors.append(f"{file}: manifest row is missing or not a regular file")
            continue
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != actual:
            errors.append(f"{file}: manifest sha256 does not match the active row")
    if listed != sorted(listed):
        errors.append(f"{PORTS_MANIFEST}: rows must be sorted")
    if listed != expected:
        errors.append(f"{PORTS_MANIFEST}: rows do not match the active ports.d inventory")
    return errors


def declared_generated_entries(root: Path) -> tuple[list[dict], list[str]]:
    """Read and validate every generated-path exemption table."""
    try:
        import tomllib
        document = tomllib.loads((root / CONFIG).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return [], [f"{CONFIG}: cannot read TOML: {exc}"]
    rows = document.get("review", {}).get("generated_paths", [])
    if not isinstance(rows, list):
        return [], [f"{CONFIG}: review.generated_paths must be an array"]
    entries: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            return [], [f"{CONFIG}: generated path entry must be a table"]
        directory = row.get("dir")
        if isinstance(directory, str):
            parsed = PurePosixPath(directory)
            if (parsed.is_absolute() or parsed == PurePosixPath(".") or
                    any(part in ("", ".", "..") for part in parsed.parts) or
                    str(parsed) != directory):
                return [], [f"{CONFIG}: unsafe generated review directory: {directory}"]
            # A ledger row stays counted and reviewed. Its directory is declared
            # only so that Shipyard does not take a new row for a planted file.
            if directory == PORTS_ROW_DIR:
                if row.get("exclude") != ["*"]:
                    return [], [f"{CONFIG}: {PORTS_ROW_DIR} must exclude every file from the exemption"]
            elif not directory.startswith(PLATFORM_PREFIX):
                return [], [f"{CONFIG}: generated review directory has no verifier: {directory}"]
        path = row.get("path")
        if isinstance(path, str):
            parsed = PurePosixPath(path)
            if (parsed.is_absolute() or parsed == PurePosixPath(".") or
                    any(part in ("", ".", "..") for part in parsed.parts) or
                    str(parsed) != path):
                return [], [f"{CONFIG}: unsafe generated review path: {path}"]
        entries.append(row)
    return entries, []


def declared_generated_paths(root: Path) -> tuple[set[str], list[str]]:
    """Read every path exemption from the Shipyard review configuration."""
    entries, errors = declared_generated_entries(root)
    if errors:
        return set(), errors
    return {row["path"] for row in entries if isinstance(row.get("path"), str)}, []


def pending_declared_paths(root: Path) -> tuple[set[str], list[str]]:
    """Return declared framework paths whose source is not present yet."""
    entries, errors = declared_generated_entries(root)
    if errors:
        return set(), errors
    pending = set()
    for row in entries:
        path = row.get("path")
        if not isinstance(path, str) or not path.startswith(FRAMEWORK_PREFIX):
            continue
        source = root / path
        if not source.exists() and not source.is_symlink():
            pending.add(path)
    return pending, []


def verify_declared_paths(root: Path) -> list[str]:
    """Fail closed when a declared exemption is not an exact-origin import."""
    manifest_errors = ports_manifest_errors(root)
    if manifest_errors:
        return manifest_errors
    entries, errors = declared_generated_entries(root)
    if errors:
        return errors
    declared = {row["path"] for row in entries if isinstance(row.get("path"), str)}
    framework = {path for path in declared if path.startswith("framework/")}
    unsupported = sorted(path for path in declared
                         if not path.startswith(("framework/", PLATFORM_PREFIX)))
    if unsupported:
        return [f"{path}: generated review path has no verifier" for path in unsupported]
    for row in entries:
        path = row.get("path")
        if not isinstance(path, str) or not path.startswith(FRAMEWORK_PREFIX):
            continue
        if row.get("proof_check") != PROOF_CHECK:
            return [f"{path}: framework exemption must use proof_check={PROOF_CHECK}"]
        if row.get("proof_step") != PROOF_STEP:
            return [f"{path}: framework exemption must use proof_step={PROOF_STEP}"]
        inputs = row.get("proof_inputs")
        if not isinstance(inputs, list) or REVIEW_SCRIPT not in inputs:
            return [f"{path}: framework exemption must list {REVIEW_SCRIPT} in proof_inputs"]
    exact, errors = exact_origin_paths(root)
    if errors:
        return errors
    pending, errors = pending_declared_paths(root)
    if errors:
        return errors
    missing = sorted(framework - exact - pending)
    if missing:
        return [f"{path}: declared review exemption is not an exact Pulp-origin import"
                for path in missing]
    return []


def main() -> int:
    root = Path.cwd()
    errors = verify_declared_paths(root)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    pending, errors = pending_declared_paths(root)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    for path in sorted(pending):
        print(f"pending: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
