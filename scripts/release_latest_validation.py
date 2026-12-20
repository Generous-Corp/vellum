#!/usr/bin/env python3
"""Fail-closed validation for SDK release latest promotion metadata."""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\Z")
CANONICAL = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON member: {key}")
        result[key] = value
    return result


def read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)


def release_id(row: dict[str, object]) -> int:
    value = row.get("id")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("GitHub release has a malformed numeric id")
    return value


def timestamp(value: object) -> None:
    if not isinstance(value, str) or not TIMESTAMP.fullmatch(value):
        raise ValueError("GitHub release has malformed publication metadata")
    try:
        datetime.fromisoformat(value.removesuffix("Z"))
    except ValueError as error:
        raise ValueError("GitHub release has malformed publication metadata") from error


def rows(path: Path) -> list[dict[str, object]]:
    payload = read_json(path)
    if not isinstance(payload, list):
        raise ValueError("GitHub releases response is not a list")
    if all(isinstance(row, dict) for row in payload):
        result = payload
    elif all(isinstance(page, list) for page in payload):
        result = [row for page in payload for row in page]
        if not all(isinstance(row, dict) for row in result):
            raise ValueError("GitHub releases response has a malformed row")
    else:
        raise ValueError("GitHub releases response has malformed pages")
    ids: list[int] = []
    tags: list[str] = []
    for release in result:
        rid = release_id(release)
        tag = release.get("tag_name")
        if not isinstance(tag, str) or not tag:
            raise ValueError("GitHub release has a malformed tag name")
        if not isinstance(release.get("draft"), bool) or not isinstance(release.get("prerelease"), bool):
            raise ValueError("GitHub release has malformed eligibility flags")
        published_at = release.get("published_at")
        if release["draft"]:
            if published_at is not None:
                raise ValueError("GitHub draft release has malformed publication metadata")
        else:
            timestamp(published_at)
        ids.append(rid)
        tags.append(tag)
    if len(ids) != len(set(ids)) or len(tags) != len(set(tags)):
        raise ValueError("GitHub releases response has non-unique IDs or tags")
    return result


def validate_scan(path: Path, expected_tag: str, expected_id: int, published_path: Path, output: Path | None) -> int:
    releases = rows(path)
    published = read_json(published_path)
    if not isinstance(published, dict) or release_id(published) != expected_id \
            or published.get("tag_name") != expected_tag or published.get("draft") is not False:
        raise ValueError("published release record does not match the verified release")
    matches = [row for row in releases if row.get("tag_name") == expected_tag]
    if len(matches) != 1 or release_id(matches[0]) != expected_id:
        raise ValueError("GitHub releases response changed the verified release ID")
    versions = []
    for release in releases:
        match = CANONICAL.fullmatch(release["tag_name"])
        if match and release["draft"] is False and release["prerelease"] is False:
            versions.append((tuple(int(part) for part in match.groups()), release["tag_name"], release_id(release)))
    if not versions or max(versions)[1] != expected_tag:
        return 2
    if max(versions)[2] != expected_id:
        raise ValueError("GitHub releases response selected a different release ID")
    if output is not None:
        output.write_text(str(expected_id), encoding="utf-8")
    return 0


def validate_recovery(path: Path, expected_id: int, expected_tag: str, retired: Path | None) -> None:
    release = read_json(path)
    if not isinstance(release, dict) or release_id(release) != expected_id:
        raise ValueError("latest recovery selected the wrong release ID")
    if release.get("tag_name") != expected_tag:
        raise ValueError("latest recovery selected the wrong release tag")
    if release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError("latest recovery selected an ineligible release")
    timestamp(release.get("published_at"))
    if retired is not None:
        retired_payload = read_json(retired)
        if (not isinstance(retired_payload, dict)
                or retired_payload.get("schema") != "vellum.retired-release-tags.v1"
                or not isinstance(retired_payload.get("tags"), list)
                or not all(isinstance(row, dict) and isinstance(row.get("tag"), str)
                           and row["tag"] for row in retired_payload["tags"])):
            raise ValueError("retired release tags are malformed")
        if expected_tag in {row["tag"] for row in retired_payload["tags"]}:
            raise ValueError(f"release tag {expected_tag!r} is retired")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("scan", "recovery"))
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--expected-id", type=int, required=True)
    parser.add_argument("--expected-tag", required=True)
    parser.add_argument("--published", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--retired", type=Path)
    args = parser.parse_args()
    if args.mode == "scan":
        if args.published is None:
            parser.error("scan requires --published")
        return validate_scan(args.input, args.expected_tag, args.expected_id, args.published, args.output)
    validate_recovery(args.input, args.expected_id, args.expected_tag, args.retired)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, json.JSONDecodeError) as error:
        raise SystemExit(str(error)) from error
