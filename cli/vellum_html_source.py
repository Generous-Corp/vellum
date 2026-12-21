"""Fail-closed preflight and contained staging for HTML design sources.

This module does not execute JavaScript or fetch the network. It is the
admission boundary before an HTML/Claude source enters isolated Chromium.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
import os
import posixpath
import re
import shutil
from urllib.parse import urlsplit

SCHEMA = "vellum.html-source-preflight.v1"
MAX_HTML_BYTES = 16 * 1024 * 1024
MAX_DEPENDENCIES = 2048
MAX_DEPENDENCY_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_ATTRIBUTE_BYTES = 64 * 1024
CLAUDE_MARKER_RE = re.compile(r"(?:^|[-_:])claude(?:$|[-_:])", re.IGNORECASE)
CLAUDE_GENERATOR_RE = re.compile(r"\bclaude\b|anthropic", re.IGNORECASE)
# The script types a Claude Design export injects: the `html-script-type`
# fingerprint values for `claude` in product/source-detection.json, which
# cli/tests/test_html_source.py keeps equal to this set.
CLAUDE_SCRIPT_TYPES = frozenset({"__bundler/template"})
# The whitespace the native detector trims from a script type before it
# lowercases and compares it.
SCRIPT_TYPE_WHITESPACE = " \t\r\n"
LOCAL_ATTRIBUTES = {"audio", "cite", "data", "href", "poster", "src", "srcset"}
HTML_EXTENSIONS = {".html", ".htm"}
CSS_URL_RE = re.compile(r"url\(\s*[\"']?([^\)\"'\s]+)", re.IGNORECASE)
# A Claude project export can bind a design system whose files are assembled
# into URLs at runtime (`base + "/" + tokenPath`). Only the base declaration is
# visible to the static graph, so its directory is staged as a whole.
MAX_DESIGN_SYSTEM_DIRECTORIES = 512
MAX_DESIGN_SYSTEM_DEPTH = 16
MAX_SCAN_BYTES = MAX_HTML_BYTES
DESIGN_SYSTEM_BASE_RE = re.compile(
    r"""(?:const|let|var)\s+\w*base\w*\s*=\s*["']([^"']*_ds/[^"']+)["']""",
    re.IGNORECASE)
# A Claude project export can reference sibling components by name
# (`<dc-import name="...">`); the runtime resolves them from the project
# bundle, so no src/href leads to them.
COMPONENT_IMPORT_RE = re.compile(
    r"""<dc-import\b[^>]*\bname\s*=\s*["'][^"']+["']""", re.IGNORECASE)
COMPONENT_SUFFIX = ".dc.html"
COMPONENT_RUNTIME_DIRECTORY = "_runtime"
MAX_COMPONENT_WALK_ENTRIES = 16384


class HTMLSourceError(ValueError):
    """Raised when an HTML source cannot be admitted safely."""


@dataclass(frozen=True)
class Dependency:
    path: str
    kind: str
    bytes: int
    sha256: str

    def as_dict(self) -> dict[str, object]:
        return {"path": self.path, "kind": self.kind, "bytes": self.bytes,
                "sha256": f"sha256:{self.sha256}"}


class _ReferenceParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.references: list[tuple[str, str]] = []
        self.markers: set[str] = set()
        self.generators: list[str] = []
        self.inline_styles: list[str] = []
        self._in_style = False
        self.has_component_root = False
        self.has_component_content = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.casefold()
        if tag == "style":
            self._in_style = True
        values = {key.casefold(): value for key, value in attrs if value is not None}
        if tag == "x-dc":
            self.has_component_root = True
        if tag == "dc-import" and values.get("name", "").strip():
            self.has_component_content = True
        for key, value in values.items():
            if len(value.encode("utf-8")) > MAX_ATTRIBUTE_BYTES:
                raise HTMLSourceError(f"HTML attribute '{key}' exceeds the bounded size")
            if key.startswith("data-claude") or CLAUDE_MARKER_RE.search(key):
                self.markers.add(f"attribute:{key}")
            if key in {"name", "content"} and CLAUDE_GENERATOR_RE.search(value):
                self.generators.append(value)
            if key == "style":
                self.inline_styles.append(value)
            if key in LOCAL_ATTRIBUTES:
                for reference in _split_references(value, key):
                    self.references.append((tag, reference))
        if tag == "meta" and values.get("name", "").casefold() == "generator":
            content = values.get("content", "")
            if content:
                self.generators.append(content)
        for value in values.values():
            if value and CLAUDE_GENERATOR_RE.search(value):
                self.markers.add("value:claude")
        if tag == "script":
            # HTML keeps the first of duplicate attributes, and so does the
            # native detector; `values` would keep the last.
            script_type = next((value for key, value in attrs
                                if key.casefold() == "type" and value is not None), "")
            script_type = script_type.strip(SCRIPT_TYPE_WHITESPACE).casefold()
            if script_type == "text/x-dc" and any(
                    key.casefold() == "data-dc-script" for key, _ in attrs
            ):
                self.has_component_content = True
            if script_type in CLAUDE_SCRIPT_TYPES:
                self.markers.add(f"script-type:{script_type}")

    def handle_comment(self, data: str) -> None:
        if CLAUDE_GENERATOR_RE.search(data):
            self.markers.add("comment:claude")

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self.inline_styles.append(data)


def _split_references(value: str, attribute: str) -> list[str]:
    if attribute == "srcset":
        # A data URL contains a comma of its own. Join its payload before
        # treating the next comma as a srcset candidate separator.
        candidates: list[str] = []
        current = ""
        for part in value.split(","):
            if current and current.lstrip().casefold().startswith("data:") and " " not in current:
                current += "," + part
                continue
            if current.strip():
                candidates.append(current.strip().split(None, 1)[0])
            current = part
        if current.strip():
            candidates.append(current.strip().split(None, 1)[0])
        return candidates
    return [value.strip()] if value.strip() else []


def _relative_reference(reference: str, base: str = "") -> str | None:
    """Return a canonical local path, or None for non-file references."""
    parsed = urlsplit(reference)
    if parsed.scheme or parsed.netloc or reference.startswith(("/", "\\")):
        return None
    path = parsed.path
    if not path or path.startswith("#"):
        return None
    if "\\" in path:
        raise HTMLSourceError(f"HTML dependency uses a backslash: {reference!r}")
    normalized = posixpath.normpath(posixpath.join(base, path))
    if normalized in {"", "."} or normalized == ".." or normalized.startswith("../"):
        raise HTMLSourceError(f"HTML dependency escapes the source: {reference!r}")
    candidate = PurePosixPath(normalized)
    if any(part in {"", ".", ".."} for part in candidate.parts):
        raise HTMLSourceError(f"HTML dependency is not canonical: {reference!r}")
    return candidate.as_posix()


def _dependency_kind(tag: str, path: str) -> str:
    suffix = Path(path).suffix.casefold()
    if tag == "script" or suffix in {".js", ".mjs", ".cjs"}:
        return "script"
    if tag == "link" or suffix == ".css":
        return "stylesheet"
    if suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif"}:
        return "image"
    if suffix in {".woff", ".woff2", ".ttf", ".otf"}:
        return "font"
    return "resource"


def _regular_file(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as error:
        raise HTMLSourceError(f"HTML dependency escapes the source: {relative!r}") from error
    current = root.resolve()
    for segment in PurePosixPath(relative).parts:
        current /= segment
        if current.is_symlink():
            raise HTMLSourceError(f"HTML dependency contains a symbolic link: {relative!r}")
    if not candidate.is_file() or candidate.is_symlink():
        raise HTMLSourceError(f"HTML dependency is missing or not a regular file: {relative!r}")
    return candidate


def fingerprint_html(source: Path) -> dict[str, object]:
    """Inspect a local HTML entrypoint without executing it."""
    source = Path(source).expanduser()
    if source.is_symlink():
        raise HTMLSourceError("HTML source must not be a symbolic link")
    source = source.resolve()
    if source.suffix.casefold() not in HTML_EXTENSIONS:
        raise HTMLSourceError("HTML source must end in .html or .htm")
    if not source.is_file() or source.is_symlink():
        raise HTMLSourceError("HTML source must be a regular file")
    if source.stat().st_size > MAX_HTML_BYTES:
        raise HTMLSourceError(f"HTML source exceeds {MAX_HTML_BYTES} bytes")
    try:
        parser = _ReferenceParser()
        parser.feed(source.read_bytes().decode("utf-8"))
        parser.close()
    except UnicodeDecodeError as error:
        raise HTMLSourceError("HTML source must be valid UTF-8") from error
    if (source.name.casefold().endswith(COMPONENT_SUFFIX)
            and parser.has_component_root and parser.has_component_content):
        parser.markers.add("claude-component-document")
    claude = bool(parser.markers or any(CLAUDE_GENERATOR_RE.search(value) for value in parser.generators))
    sidecars = {name for name in ("claude.json", "claude-design.json", "design.json")
                if (source.parent / name).is_file()}
    claude = claude or bool({"claude.json", "claude-design.json"} & sidecars) or "claude" in source.stem.casefold()
    return {
        "schema": SCHEMA,
        "source": source.name,
        "producer": "claude-design" if claude else "generic-html",
        "fingerprint": "claude-design-v1" if claude else "generic-html-v1",
        "confidence": "strong" if claude else "baseline",
        "markers": sorted(parser.markers),
        "generators": sorted(set(parser.generators)),
        "sidecars": sorted(sidecars),
        "inlineStyles": parser.inline_styles,
        "references": [{"tag": tag, "reference": reference}
                       for tag, reference in parser.references],
    }


def discover_dependencies(source: Path, fingerprint: dict[str, object]) -> list[Dependency]:
    root = source.resolve().parent
    references = fingerprint.get("references", [])
    if not isinstance(references, list):
        raise HTMLSourceError("HTML fingerprint references are malformed")
    dependencies: dict[str, Dependency] = {}
    total = source.stat().st_size

    def add_dependency(relative: str, kind: str) -> None:
        nonlocal total
        if relative in dependencies:
            return
        path = _regular_file(root, relative)
        size = path.stat().st_size
        if size > MAX_DEPENDENCY_BYTES:
            raise HTMLSourceError(f"HTML dependency exceeds {MAX_DEPENDENCY_BYTES} bytes: {relative!r}")
        data = path.read_bytes()
        if len(data) > MAX_DEPENDENCY_BYTES:
            raise HTMLSourceError(f"HTML dependency exceeds {MAX_DEPENDENCY_BYTES} bytes: {relative!r}")
        dependencies[relative] = Dependency(
            path=relative, kind=kind, bytes=len(data), sha256=sha256(data).hexdigest())
        total += len(data)
        if len(dependencies) > MAX_DEPENDENCIES:
            raise HTMLSourceError(f"HTML source exceeds {MAX_DEPENDENCIES} dependencies")
        if total > MAX_TOTAL_BYTES:
            raise HTMLSourceError(f"HTML source tree exceeds {MAX_TOTAL_BYTES} bytes")

    for item in references:
        if not isinstance(item, dict) or not isinstance(item.get("reference"), str):
            raise HTMLSourceError("HTML fingerprint contains a malformed reference")
        relative = _relative_reference(item["reference"])
        if relative is None:
            continue
        add_dependency(relative, _dependency_kind(str(item.get("tag", "")), relative))

    def add_design_system_root(declared: str) -> None:
        # Runtime fetch() and <link> URLs resolve against the document, not the
        # script that built them, so a base declared in js/boot.js still names
        # a directory relative to the entry document. (Pulp resolves it against
        # the declaring file; the browser does not, so Vellum follows the browser.)
        if declared.startswith("//"):
            raise HTMLSourceError(f"HTML design-system base is not local: {declared!r}")
        relative_root = _relative_reference(declared.lstrip("/"), "")
        if relative_root is None or "_ds" not in PurePosixPath(relative_root).parts:
            raise HTMLSourceError(
                f"HTML design-system base does not resolve inside _ds/: {declared!r}")
        current = root.resolve()
        for segment in PurePosixPath(relative_root).parts:
            current /= segment
            if current.is_symlink():
                raise HTMLSourceError(
                    f"HTML dependency contains a symbolic link: {relative_root!r}")
        directory = root / relative_root
        if not directory.is_dir():
            return

        def unreadable(error: OSError) -> None:
            raise HTMLSourceError(f"HTML design-system directory is unreadable: {error}")

        directory_count = 0
        for folder, directories, files in os.walk(directory, followlinks=False, onerror=unreadable):
            folder_path = Path(folder)
            depth = len(folder_path.relative_to(directory).parts)
            directories[:] = sorted(name for name in directories if not name.startswith("."))
            directory_count += 1
            if directory_count > MAX_DESIGN_SYSTEM_DIRECTORIES or depth > MAX_DESIGN_SYSTEM_DEPTH:
                raise HTMLSourceError("HTML design-system directory exceeds the bounded tree size")
            for name in directories:
                if (folder_path / name).is_symlink():
                    raise HTMLSourceError(
                        "HTML dependency contains a symbolic link: "
                        f"{(folder_path / name).relative_to(root).as_posix()!r}")
            for name in sorted(files):
                if name.startswith("."):
                    continue
                relative = (folder_path / name).relative_to(root).as_posix()
                if "\\" in relative or any(ord(char) < 32 for char in relative):
                    raise HTMLSourceError(f"HTML dependency name is not canonical: {relative!r}")
                # A design system is styles, scripts, fonts and images. Only a
                # `.dc.html` component file is an HTML page worth staging.
                if name.casefold().endswith(tuple(HTML_EXTENSIONS)) and not name.endswith(".dc.html"):
                    continue
                add_dependency(relative, _dependency_kind("", relative))

    def add_component_bundle() -> None:
        # Only `.dc.html` components and the `_runtime/` support files join the
        # bundle; other pages and project files stay out of the staged tree.
        def refuse(error: OSError) -> None:
            raise HTMLSourceError(f"HTML component bundle is not readable: {error}")

        seen = 0
        for folder, directories, files in os.walk(root, followlinks=False, onerror=refuse):
            directories.sort()
            for name in directories:
                if (Path(folder) / name).is_symlink():
                    raise HTMLSourceError(
                        "HTML dependency contains a symbolic link: "
                        f"{(Path(folder) / name).relative_to(root).as_posix()!r}")
            directories[:] = [name for name in directories if not name.startswith(".")]
            for name in sorted(files):
                seen += 1
                if seen > MAX_COMPONENT_WALK_ENTRIES:
                    raise HTMLSourceError(
                        f"HTML component bundle exceeds {MAX_COMPONENT_WALK_ENTRIES} files")
                relative = (Path(folder) / name).relative_to(root).as_posix()
                component = name.endswith(COMPONENT_SUFFIX) and len(name) > len(COMPONENT_SUFFIX)
                runtime = PurePosixPath(relative).parts[0] == COMPONENT_RUNTIME_DIRECTORY
                if (component or runtime) and not name.startswith(".") \
                        and (Path(folder) / name) != source.resolve():
                    add_dependency(relative, _dependency_kind("", relative))
                    if component:
                        # Component markup renders in the entry document, so image URLs
                        # are relative to the entry even for components in subdirectories.
                        child = fingerprint_html(root / relative)
                        for item in child["references"]:
                            ref = item["reference"]
                            if item["tag"] not in {"img", "source"} or "{{" in ref:
                                continue
                            image = _relative_reference(ref)
                            if image and _dependency_kind(item["tag"], image) == "image":
                                add_dependency(image, "image")

    scanned = [source]
    for dependency in list(dependencies.values()):
        if dependency.kind == "script":
            scanned.append(root / dependency.path)
    component_bundle_added = False
    for text_path in scanned:
        if text_path.stat().st_size > MAX_SCAN_BYTES:
            raise HTMLSourceError(f"HTML script is too large to scan for design systems: {text_path.name!r}")
        text = text_path.read_text(encoding="utf-8", errors="ignore")
        for declared in DESIGN_SYSTEM_BASE_RE.findall(text):
            add_design_system_root(declared)
        if not component_bundle_added and COMPONENT_IMPORT_RE.search(text):
            component_bundle_added = True
            add_component_bundle()
    # CSS is part of the contained source graph. Discover local url() assets
    # without evaluating CSS or resolving remote URLs.
    for dependency in list(dependencies.values()):
        if dependency.kind != "stylesheet":
            continue
        css_path = root / dependency.path
        try:
            css = css_path.read_text(encoding="utf-8", errors="strict")
        except UnicodeDecodeError as error:
            raise HTMLSourceError(
                f"HTML stylesheet is not valid UTF-8: {dependency.path!r}") from error
        css_base = PurePosixPath(dependency.path).parent.as_posix()
        if css_base == ".":
            css_base = ""
        for reference in CSS_URL_RE.findall(css):
            relative = _relative_reference(reference, css_base)
            if relative is None:
                continue
            add_dependency(relative, _dependency_kind("", relative))
    inline_styles = fingerprint.get("inlineStyles", [])
    if not isinstance(inline_styles, list) or any(not isinstance(style, str) for style in inline_styles):
        raise HTMLSourceError("HTML fingerprint inline styles are malformed")
    for style in inline_styles:
        for reference in CSS_URL_RE.findall(style):
            relative = _relative_reference(reference)
            if relative is not None:
                add_dependency(relative, _dependency_kind("", relative))
    return [dependencies[key] for key in sorted(dependencies)]


def stage_html_source(source: Path, destination: Path) -> dict[str, object]:
    """Copy an admitted HTML source and local dependencies to a fresh tree."""
    source = Path(source).expanduser()
    if source.is_symlink():
        raise HTMLSourceError("HTML source must not be a symbolic link")
    source = source.resolve()
    fingerprint = fingerprint_html(source)
    dependencies = discover_dependencies(source, fingerprint)
    destination = destination.resolve()
    if destination == source.parent or source.parent in destination.parents:
        raise HTMLSourceError("HTML staging destination cannot be inside the source tree")
    if destination.exists():
        raise HTMLSourceError(f"HTML staging destination already exists: {destination}")
    destination.mkdir(parents=True)
    try:
        shutil.copy2(source, destination / source.name)
        for dependency in dependencies:
            target = destination / dependency.path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source.parent / dependency.path, target)
    except OSError as error:
        shutil.rmtree(destination, ignore_errors=True)
        raise HTMLSourceError(f"Could not stage HTML source: {error}") from error
    return {
        "schema": SCHEMA, "entry": source.name,
        "producer": fingerprint["producer"], "fingerprint": fingerprint["fingerprint"],
        "dependencies": [item.as_dict() for item in dependencies],
        "stagingRoot": str(destination),
    }
