#!/usr/bin/env python3
"""Validate importer receipts against exact Pulp file bytes."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IMPORTERS = ROOT / "provenance/importers"
SHA256 = re.compile(r"[0-9a-f]{64}")


class ReceiptError(ValueError):
    pass


def _rows(record: dict) -> list[tuple[str, str, str]]:
    if record.get("schema") == "vellum.importer-origin.v1":
        sections = [(record.get("origin_commit"), record.get("files"), None)]
        test_port = record.get("test_port")
        if test_port is not None:
            if not isinstance(test_port, dict):
                raise ReceiptError("test_port must be an object")
            sections.append((test_port.get("origin_commit"), test_port.get("files"), None))
    elif record.get("schema") == "vellum.importer-provenance.v1":
        sections = [(record.get("pulp_commit"), record.get("files"), record.get("pulp_paths"))]
    else:
        raise ReceiptError("unsupported importer schema")

    rows: list[tuple[str, str, str]] = []
    for commit, entries, declared_paths in sections:
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40,64}", commit):
            raise ReceiptError("each importer section needs a full hexadecimal commit")
        if not isinstance(entries, list) or not entries:
            raise ReceiptError("each importer section needs a nonempty files list")
        if declared_paths is not None:
            if not isinstance(declared_paths, list) or not declared_paths:
                raise ReceiptError("pulp_paths must be a nonempty list")
            if any(not isinstance(path, str) for path in declared_paths):
                raise ReceiptError("pulp_paths must contain strings")
            entry_paths = [entry.get("pulp_path") if isinstance(entry, dict) else None for entry in entries]
            if len(entry_paths) != len(set(entry_paths)) or set(entry_paths) != set(declared_paths):
                raise ReceiptError("files must cover pulp_paths exactly once")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("pulp_path"), str):
                raise ReceiptError("each importer file needs pulp_path")
            source_commit = entry.get("source_commit", commit)
            if not isinstance(source_commit, str) or not re.fullmatch(r"[0-9a-f]{40,64}", source_commit):
                raise ReceiptError(f"{entry['pulp_path']}: source_commit must be full hexadecimal commit")
            digest = entry.get("pulp_sha256")
            if not isinstance(digest, str) or SHA256.fullmatch(digest) is None:
                raise ReceiptError(f"{entry['pulp_path']}: pulp_sha256 must be 64 lowercase hex characters")
            rows.append((source_commit, entry["pulp_path"], digest))
    return rows


def validate_format(importers: Path = IMPORTERS) -> None:
    for path in sorted(importers.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            _rows(record)
        except (OSError, json.JSONDecodeError, ReceiptError) as exc:
            raise ReceiptError(f"{path}: {exc}") from exc


def _git_env() -> dict[str, str]:
    try:
        from git_test_environment import hermetic_git_env
    except ImportError:
        env = {key: value for key, value in __import__("os").environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        return env
    return hermetic_git_env()


def _blob(repo: Path, commit: str, path: str) -> bytes:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), "cat-file", "blob", f"{commit}:{path}"],
            check=True, capture_output=True, env=_git_env(),
        ).stdout
    except subprocess.CalledProcessError as exc:
        raise ReceiptError(f"{commit}:{path}: Pulp path is missing") from exc


def validate_history(importers: Path = IMPORTERS, pulp_repo: Path | None = None) -> None:
    validate_format(importers)
    if pulp_repo is None:
        raise ReceiptError("Pulp history is required for importer receipt verification")
    for path in sorted(importers.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        for commit, source_path, expected in _rows(record):
            actual = hashlib.sha256(_blob(pulp_repo, commit, source_path)).hexdigest()
            if actual != expected:
                raise ReceiptError(
                    f"{path}: {commit}:{source_path} has {actual}, receipt says {expected}"
                )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pulp-root", type=Path)
    parser.add_argument("--importers", type=Path, default=IMPORTERS)
    args = parser.parse_args()
    try:
        validate_history(args.importers, args.pulp_root)
    except ReceiptError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
