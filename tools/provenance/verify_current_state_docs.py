#!/usr/bin/env python3
"""Verify current-state documentation against active provenance artifacts."""

from __future__ import annotations

import argparse
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from unicodedata import category
from urllib.parse import urlsplit

import mistune
from mistune.util import unescape


ROOT = Path(__file__).resolve().parents[2]
SHA = re.compile(r"[0-9a-f]{40}\Z")
ACTIVE_REQUIRED = {
    "README.md": (
        "Vellum was extracted from Pulp",
    ),
    "docs/ownership.md": (
        "Source authority for the selected mapped framework slices is active",
        "Pulp dependency-adoption gate",
    ),
    "provenance/authority/README.md": (
        "Source authority is active.",
        "complete two-repository handshake",
    ),
    "provenance/authority/expansions/README.md": (
        "This proposal is deliberately not a source-change authorization mechanism.",
        "exact-path handshake",
    ),
    "provenance/pulp-observatory/README.md": (
        "The active cursor's",
        "Authority is active",
    ),
    "packages/vellum-ui/README.md": (
        "The installed web lane runs",
        "IME composition",
    ),
    "docs/cli/install-artifact.md": (
        "published, immutable `v0.1.6`",
        "name `v0.1.7` is retired",
        "`v0.1.8` and `v0.1.9` are retired too",
        "Tagged-release installation",
    ),
}
# The README links to the documents that carry the authority and release-tag
# claims. A path only in prose, or only in a link's label, does not count.
README_LINKS = ("docs/ownership.md", "docs/cli/install-artifact.md")
ACTIVE_FORBIDDEN = (
    "authority handoff is prepared, not activated",
    "No authority-transfer handshake is active",
    "Authority is not active",
    "no source authority is active",
    "Browser JavaScript driving the shared Wasm core remains a\nplanned validation lane",
    "The renderer is intentionally not yet connected",
    "not installed in this extraction milestone",
    "published, immutable `v0.1.7`",
    "temporarily hosted in the private",
    "--repo danielraffel/vellum",
    "identifies as `0.1.8`",
    "Once `v0.1.8` is published",
    "install.sh --version 0.1.8",
    "identifies as `0.1.9`",
    "Once `v0.1.9` is published",
    "install.sh --version 0.1.9",
)


class VerificationError(ValueError):
    pass


def load_object(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise VerificationError(f"cannot read {path}: {error}") from error
    if not isinstance(value, dict):
        raise VerificationError(f"{path} must contain an object")
    return value


def active_coordinates(root: Path) -> tuple[str, str]:
    lock = load_object(root / "provenance/pulp-observatory/provenance.lock")
    extraction = load_object(root / "provenance/pulp-extraction.json")
    authority = extraction.get("authority")
    if (
        lock.get("state") != "active"
        or extraction.get("status") != "active"
        or not isinstance(authority, dict)
        or authority.get("state") != "active"
    ):
        raise VerificationError("current provenance artifacts are not uniformly active")
    record = lock.get("vellum_authority_record_commit")
    pulp = lock.get("pulp_activation_commit")
    if (
        not isinstance(record, str)
        or not SHA.fullmatch(record)
        or not isinstance(pulp, str)
        or not SHA.fullmatch(pulp)
        or authority.get("authority_record_commit") != record
        or authority.get("pulp_activation_commit") != pulp
    ):
        raise VerificationError("active provenance coordinates disagree")
    ownership = (root / "provenance/ownership-map.yaml").read_text(encoding="utf-8")
    for field, value in (
        ("vellum_authority_record_commit", record),
        ("pulp_activation_commit", pulp),
    ):
        if re.search(rf"^  {field}: {value}$", ownership, re.MULTILINE) is None:
            raise VerificationError(f"ownership map disagrees at {field}")
    return record, pulp


def visible_text(text: str) -> bool:
    # Hangul fillers and Braille Pattern Blank fall outside the filtered categories.
    return any(
        category(character)[0] not in "CMZ" and character not in "\u115f\u1160\u2800\u3164\uffa0"
        for character in text
    )


def visible_image_source(source: str) -> bool:
    try:
        parsed = urlsplit(source.strip())
    except ValueError:
        return False
    if parsed.scheme:
        return parsed.scheme in {"https", "http"} and bool(parsed.netloc)
    return bool(parsed.path or parsed.netloc)


class InlineImage(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.visible = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "img":
            return
        attributes = dict(attrs)
        supported = {"src", "alt", "title", "width", "height"}
        if len(attributes) != len(attrs) or attributes.keys() - supported:
            return
        for dimension in attributes.keys() & {"width", "height"}:
            value = (attributes[dimension] or "").strip(" \t\n\r\f")
            if re.fullmatch(r"0*[1-9][0-9]*", value) is None:
                return
        self.visible = visible_image_source(attributes.get("src") or "")


def visible_label(tokens: list[dict]) -> bool:
    for token in tokens:
        kind = token["type"]
        if kind in {"text", "codespan"}:
            raw = token.get("raw", "")
            if visible_text(unescape(raw) if kind == "text" else raw):
                return True
        if kind == "image" and visible_image_source(token.get("attrs", {}).get("url", "")):
            return True
        if kind == "inline_html":
            # Mistune emits each inline tag or comment as its own token.
            image = InlineImage()
            image.feed(token["raw"])
            if image.visible:
                return True
        if kind in {"emphasis", "strong", "strikethrough"} and visible_label(token.get("children", [])):
            return True
    return False


def markdown_destinations(text: str) -> set[str]:
    # The syntax tree distinguishes links from code, HTML comments and plain text.
    parse = mistune.create_markdown(renderer="ast", plugins=["table", "strikethrough"])
    pending = list(parse(text))
    destinations = set()
    while pending:
        token = pending.pop()
        if token["type"] == "link" and visible_label(token.get("children", [])):
            destinations.add(token["attrs"]["url"].split("#", 1)[0])
        if token["type"] == "image":
            continue
        pending.extend(token.get("children", []))
    return destinations


def verify_documents(root: Path) -> None:
    record, pulp = active_coordinates(root)
    documents: dict[str, str] = {}
    for relative in ACTIVE_REQUIRED:
        try:
            documents[relative] = (root / relative).read_text(encoding="utf-8")
        except OSError as error:
            raise VerificationError(f"cannot read {relative}: {error}") from error
    documents["provenance/ownership-map.yaml"] = (
        root / "provenance/ownership-map.yaml"
    ).read_text(encoding="utf-8")
    documents["docs/architecture/gpu-boundary.md"] = (
        root / "docs/architecture/gpu-boundary.md"
    ).read_text(encoding="utf-8")
    documents["docs/cli/contract.md"] = (
        root / "docs/cli/contract.md"
    ).read_text(encoding="utf-8")
    combined = " ".join("\n".join(documents.values()).split())
    for phrase in ACTIVE_FORBIDDEN:
        if " ".join(phrase.split()) in combined:
            raise VerificationError(f"active documentation retains stale claim: {phrase!r}")
    for relative, phrases in ACTIVE_REQUIRED.items():
        normalized = " ".join(documents[relative].split())
        for phrase in phrases:
            if " ".join(phrase.split()) not in normalized:
                raise VerificationError(
                    f"{relative} is missing active-state claim: {phrase!r}"
                )
    destinations = markdown_destinations(documents["README.md"])
    for target in README_LINKS:
        if target not in destinations:
            raise VerificationError(f"README.md does not link to {target}")
    for relative in (
        "docs/ownership.md",
        "provenance/authority/README.md",
    ):
        if record not in documents[relative] or pulp not in documents[relative]:
            raise VerificationError(f"{relative} is missing active coordinates")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        verify_documents(args.root.resolve())
    except (OSError, VerificationError) as error:
        print(f"current-state-docs: FAIL: {error}", file=sys.stderr)
        return 1
    print("current-state-docs: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
