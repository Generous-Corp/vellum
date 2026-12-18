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
from pathlib import Path

try:
    from tools.mirror import framework_ports
except ModuleNotFoundError:  # Direct execution from tools/provenance.
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mirror"))
    import framework_ports


TRANSFER = "provenance/framework/transfer.json"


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
