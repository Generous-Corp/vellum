#!/usr/bin/env python3
"""Vellum's dependency-free project CLI and backend protocol adapter."""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Iterable

import vellum_dev
from vellum_browser import configured_provenance
from vellum_image_compare import Crop, compare_paths
from vellum_png import PngError, read_png

from vellum_manifest import (
    APP_MANIFEST_NAME, LOCK_NAME, LOCK_SCHEMA, ManifestError,
    load_app_manifest, load_components_manifest,
)
from vellum_interaction import InteractionPlanError, validate_interaction_plan


FRAMEWORK_VERSION = "0.2.12"
CLI_VERSION = FRAMEWORK_VERSION
UI_VERSION = "0.1.0-experimental.0"
CLI_API_VERSION = 1
RESULT_SCHEMA = "vellum.cli.result.v1"
SDK_METADATA_SCHEMA = "vellum.sdk-artifact.v1"
INSTALL_MANIFEST_SCHEMA = "vellum.sdk-install.v1"
BACKEND_NAMES = ("vellum-backend.cmd", "vellum-backend.exe") if os.name == "nt" else ("vellum-backend",)
BACKEND_COMMANDS = ("import", "reimport", "build", "run", "test", "capture", "package")
EXIT_USAGE = 2
EXIT_PROJECT = 3
EXIT_UNAVAILABLE = 4
EXIT_BACKEND = 5
SHA256_RE = re.compile(r"[0-9a-f]{64}")
COMMIT_RE = re.compile(r"(?:[0-9a-f]{64}|[0-9a-f]{40})")
PUBLIC_TEMPLATES = ("blank", "imported-app", "cpp-component")
TEMPLATE_LAYERS = {
    "basic": ("basic",),  # Compatibility alias retained for existing projects.
    "blank": ("basic", "blank"),
    "imported-app": ("basic", "imported-app"),
    "cpp-component": ("basic", "cpp-component"),
}
TEMPLATE_REQUIRED_FILES = {
    "app.toml.template",
    "framework.lock.template",
    "package.json.template",
    "package-lock.json.template",
    "src/App.tsx.template",
    "src/main.tsx.template",
    "tests/scenarios/smoke.json.template",
    "native/components.toml.template",
}
TEMPLATE_VARIANT_REQUIRED_FILES = {
    "cpp-component": {
        "native/level-meter.cpp.template",
        "native/components.toml.template",
    },
}
TEMPLATE_TOKENS = {
    "PROJECT_NAME", "PROJECT_NAME_JSON", "PROJECT_SLUG", "PROJECT_ID",
    "CLI_VERSION", "FRAMEWORK_VERSION", "UI_VERSION",
    "ARTIFACT_IDENTITY_JSON", "TEMPLATE_NAME",
}
TEMPLATE_TOKEN_RE = re.compile(r"{{([A-Z][A-Z0-9_]*)}}")


def rmlui_renderer_catalog() -> dict[str, Any]:
    catalog_path = Path(__file__).resolve().parent.parent / "rmlui" / "renderers.json"
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CliFailure(
            f"Could not read the RmlUi renderer catalog: {error}",
            status="renderer_catalog_unavailable", exit_code=EXIT_UNAVAILABLE,
        ) from error
    if not isinstance(catalog, dict) or not isinstance(catalog.get("renderers"), list):
        raise CliFailure(
            "The RmlUi renderer catalog is invalid.",
            status="renderer_catalog_invalid", exit_code=EXIT_PROJECT,
        )
    return catalog


def rmlui_renderers_command() -> dict[str, Any]:
    catalog = rmlui_renderer_catalog()
    rows = catalog["renderers"]
    lines = ["ID       KIND         API              PLATFORMS                 STATUS"]
    lines.append("-" * len(lines[0]))
    for renderer in rows:
        statuses = ", ".join(
            f"{platform}:{status}" for platform, status in renderer["status"].items()
        )
        lines.append(
            f"{renderer['id']:<8} {renderer['kind']:<12} {renderer['graphics_api']:<16} "
            f"{', '.join(renderer['platforms']):<25} {statuses}"
        )
    lines.append(f"Community: {catalog['community']['url']}")
    lines.append(catalog["community"]["note"])
    return result(
        "rmlui.renderers", ok=True, status="ok", message="\n".join(lines),
        data=catalog,
    )


class CliFailure(RuntimeError):
    def __init__(self, message: str, *, status: str, exit_code: int, diagnostics: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.status = status
        self.exit_code = exit_code
        self.diagnostics = diagnostics or []


class CliArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliFailure(message, status="invalid_arguments", exit_code=EXIT_USAGE)


def result(command: str, *, ok: bool, status: str, message: str, data: dict[str, Any] | None = None,
           diagnostics: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "schema": RESULT_SCHEMA,
        "cli_version": CLI_VERSION,
        "command": command,
        "ok": ok,
        "status": status,
        "message": message,
        "data": data or {},
        "diagnostics": diagnostics or [],
    }


def emit(payload: dict[str, Any], *, json_output: bool) -> None:
    if json_output:
        print(json.dumps(payload, sort_keys=True, separators=(",", ":")))
        return
    stream = sys.stdout if payload["ok"] else sys.stderr
    print(payload["message"], file=stream)
    for diagnostic in payload["diagnostics"]:
        label = diagnostic.get("level", "info").upper()
        print(f"{label}: {diagnostic.get('message', '')}", file=stream)


def slugify(name: str) -> str:
    normalized = name.strip()
    if not normalized or len(normalized) > 100 or any(character in normalized for character in "\r\n\0"):
        raise CliFailure(
            "Project name must be 1-100 characters on one line.",
            status="invalid_project_name",
            exit_code=EXIT_USAGE,
        )
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    if not slug:
        raise CliFailure("Project name must contain a letter or number.", status="invalid_project_name", exit_code=EXIT_USAGE)
    return slug


def template_root() -> Path:
    override = os.environ.get("VELLUM_TEMPLATE_DIR")
    candidates = [
        Path(override).expanduser() if override else None,
        Path(__file__).resolve().parent.parent / "templates",
        Path(__file__).resolve().parent / "templates",
    ]
    for candidate in candidates:
        if candidate and candidate.is_dir():
            return candidate
    raise CliFailure(
        "Vellum templates are not installed. Set VELLUM_TEMPLATE_DIR to the templates directory.",
        status="templates_unavailable",
        exit_code=EXIT_UNAVAILABLE,
    )


def render_template(source: Path, destination: Path, replacements: dict[str, str]) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    content = source.read_text(encoding="utf-8")
    for token, value in replacements.items():
        content = content.replace("{{" + token + "}}", value)
    destination.write_text(content, encoding="utf-8")
    destination.chmod(source.stat().st_mode & 0o777)


def selected_template(requested: str | None, has_import: bool) -> str:
    if requested == "basic":
        return "basic"
    if requested is None:
        return "imported-app" if has_import else "blank"
    if requested == "imported-app" and not has_import:
        raise CliFailure(
            "The imported-app template requires --from figma/design-ir/html/claude-design/fig FILE.",
            status="template_requires_source",
            exit_code=EXIT_USAGE,
        )
    if requested != "imported-app" and has_import:
        raise CliFailure(
            "create --from selects the imported-app template; omit --template or use --template imported-app.",
            status="template_source_mismatch",
            exit_code=EXIT_USAGE,
        )
    return requested


def is_finder_metadata(path: Path) -> bool:
    """A macOS Finder file (.DS_Store, AppleDouble ._*)."""
    return path.name == ".DS_Store" or path.name.startswith("._")


def inside_git_checkout(path: Path) -> bool:
    """True when path sits under a .git entry; an installed template copy does not."""
    return any((parent / ".git").exists() for parent in (path.resolve(), *path.resolve().parents))


def tracked_paths(root: Path) -> set[str] | None:
    """Paths git tracks under root, relative to it, or None when git cannot say for this exact tree.

    An installed copy outside any checkout tracks nothing (empty set).

    Bound to root with -C, with every inherited GIT_* variable (GIT_DIR, GIT_INDEX_FILE,
    GIT_WORK_TREE, ...) removed so the index read is root's own, and refused when root is
    not inside the worktree git reports.
    """
    if not inside_git_checkout(root):
        return set()
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                             capture_output=True, check=False, env=env)
        done = subprocess.run(["git", "-C", str(root), "ls-files", "-z"],
                              capture_output=True, check=False, env=env)
    except OSError:
        return None
    if top.returncode or done.returncode:
        return None
    toplevel = Path(os.fsdecode(top.stdout).strip())
    try:
        Path(root).resolve().relative_to(toplevel.resolve())
    except ValueError:
        return None
    return set(os.fsdecode(done.stdout).split("\0")) - {""}


def template_files(root: Path, template_name: str) -> dict[str, Path]:
    layers = TEMPLATE_LAYERS.get(template_name)
    if layers is None:
        raise CliFailure(
            f"Unknown template: {template_name}",
            status="unknown_template",
            exit_code=EXIT_USAGE,
        )
    files: dict[str, Path] = {}
    tracked: set[str] | None = None
    looked_up = False
    for layer in layers:
        source = root / layer
        if not source.is_dir():
            raise CliFailure(
                f"Template layer is not installed: {layer}",
                status="templates_unavailable",
                exit_code=EXIT_UNAVAILABLE,
            )
        for path in sorted(source.rglob("*")):
            if path.is_symlink():
                raise CliFailure(
                    f"Template contains a symbolic link: {path.relative_to(root)}",
                    status="invalid_template",
                    exit_code=EXIT_PROJECT,
                )
            if not path.is_file():
                continue
            if is_finder_metadata(path):
                # Finder litter is not template content; a tracked one still fails below.
                if not looked_up:
                    tracked, looked_up = tracked_paths(root), True
                if tracked is not None and path.relative_to(root).as_posix() not in tracked:
                    continue
                # Tracked, or git could not say: fail closed.
                raise CliFailure(
                    f"Template contains tracked or unverifiable Finder metadata: {layer}/{path.relative_to(source).as_posix()}",
                    status="invalid_template",
                    exit_code=EXIT_PROJECT,
                )
            relative = path.relative_to(source).as_posix()
            if not relative.endswith(".template"):
                raise CliFailure(
                    f"Template file lacks the .template suffix: {layer}/{relative}",
                    status="invalid_template",
                    exit_code=EXIT_PROJECT,
                )
            files[relative] = path
    required = TEMPLATE_REQUIRED_FILES | TEMPLATE_VARIANT_REQUIRED_FILES.get(
        template_name, set()
    )
    missing = sorted(required - set(files))
    if missing:
        raise CliFailure(
            f"Template {template_name} is missing required files: {', '.join(missing)}",
            status="invalid_template",
            exit_code=EXIT_PROJECT,
        )
    for relative, path in files.items():
        unknown = sorted(set(TEMPLATE_TOKEN_RE.findall(
            path.read_text(encoding="utf-8")
        )) - TEMPLATE_TOKENS)
        if unknown:
            raise CliFailure(
                f"Template {template_name}/{relative} has unknown placeholders: {', '.join(unknown)}",
                status="invalid_template",
                exit_code=EXIT_PROJECT,
            )
    return files


def unverified_artifact_identity() -> dict[str, Any]:
    return {
        "verified": False,
        "sha256": None,
        "target": "local-development",
        "sourceCommit": None,
    }


def artifact_identity(install_manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        "verified": install_manifest["verified"],
        "sha256": install_manifest["artifact_sha256"],
        "target": install_manifest["target"],
        "sourceCommit": install_manifest["source_commit"],
    }


def _load_json_file(path: Path, status: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CliFailure(f"Cannot read {path}: {error}", status=status, exit_code=EXIT_PROJECT) from error
    if not isinstance(value, dict):
        raise CliFailure(f"Expected a JSON object in {path}.", status=status, exit_code=EXIT_PROJECT)
    return value


def validate_js_dependency_lock(root: Path, lock: dict[str, Any]) -> None:
    package_path = root / "package.json"
    package_lock_path = root / "package-lock.json"
    package = _load_json_file(package_path, "invalid_package_manifest")
    package_lock = _load_json_file(package_lock_path, "invalid_package_lock")
    pinned = lock.get("framework", {}).get("jsPackages")
    if pinned != {"@vellum/ui": UI_VERSION}:
        raise CliFailure(
            f"{LOCK_NAME} must pin exactly @vellum/ui {UI_VERSION}.",
            status="invalid_project_lock", exit_code=EXIT_PROJECT,
        )
    dependency = "file:.vellum/packages/vellum-ui"
    packages = package_lock.get("packages")
    dependencies = package.get("dependencies")
    root_lock = packages.get("") if isinstance(packages, dict) else None
    if (
        not isinstance(dependencies, dict)
        or dependencies.get("@vellum/ui") != dependency
        or any(not isinstance(name, str) or not name or not isinstance(version, str) or not version
               for name, version in dependencies.items())
        or package_lock.get("lockfileVersion") != 3
        or not isinstance(packages, dict)
        or not isinstance(root_lock, dict)
        or root_lock.get("name") != package.get("name")
        or root_lock.get("version") != package.get("version")
        or root_lock.get("dependencies") != dependencies
        or packages.get(".vellum/packages/vellum-ui", {}).get("version") != pinned["@vellum/ui"]
        or packages.get("node_modules/@vellum/ui") != {
            "resolved": ".vellum/packages/vellum-ui", "link": True,
        }
    ):
        raise CliFailure(
            "package.json and package-lock.json must agree and retain the exact project-locked @vellum/ui SDK package.",
            status="invalid_package_lock", exit_code=EXIT_PROJECT,
        )


def project_ui_package(root: Path) -> Path:
    return root / ".vellum/packages/vellum-ui"


def _project_ui_payload(source: Path) -> dict[str, bytes]:
    package = _load_json_file(source / "package.json", "invalid_sdk_artifact")
    if package.get("name") != "@vellum/ui" or package.get("version") != UI_VERSION:
        raise CliFailure(
            "installed SDK @vellum/ui identity does not match the project lock",
            status="invalid_sdk_artifact", exit_code=EXIT_PROJECT,
        )
    runtime_package = {
        key: package[key]
        for key in ("name", "version", "description", "type", "license", "engines", "exports")
        if key in package
    }
    payload = {
        "package.json": (json.dumps(runtime_package, indent=2, sort_keys=True) + "\n").encode(),
    }
    for relative in (Path("LICENSE.md"), Path("README.md")):
        path = source / relative
        if path.is_file():
            payload[relative.as_posix()] = path.read_bytes()
    for path in sorted((source / "src").rglob("*")):
        if path.is_file():
            payload[path.relative_to(source).as_posix()] = path.read_bytes()
    if not any(name.startswith("src/") for name in payload):
        raise CliFailure("installed SDK @vellum/ui has no runtime sources", status="invalid_sdk_artifact", exit_code=EXIT_PROJECT)
    return payload


def ensure_project_ui_package(
    root: Path, sdk: tuple[Path, dict[str, Any], dict[str, Any]] | None, *, fix: bool,
) -> tuple[bool, str, bool]:
    destination = project_ui_package(root)
    source = sdk[0] / "ui" if sdk else None
    expected = _project_ui_payload(source) if source is not None and (source / "package.json").is_file() else None
    if destination.is_dir():
        actual_names = {
            path.relative_to(destination).as_posix()
            for path in destination.rglob("*") if path.is_file()
        }
        available = expected is not None and actual_names == set(expected) and all(
            (destination / name).read_bytes() == content for name, content in expected.items()
        )
        return available, str(destination) if available else "project-local @vellum/ui differs from the exact installed SDK projection", False
    if not fix:
        return False, "run vellum doctor --fix to materialize the project-locked UI package", False
    if source is None or not (source / "package.json").is_file():
        return False, "installed SDK does not contain @vellum/ui", False
    if expected is None:
        return False, "installed SDK does not contain a valid @vellum/ui runtime package", False
    destination.mkdir(parents=True)
    for name, content in expected.items():
        output = destination / name
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(content)
    return True, str(destination), True


def install_project_js_dependencies(root: Path) -> tuple[bool, str]:
    source = project_ui_package(root)
    if not source.is_dir():
        return False, "the exact project-local @vellum/ui package is missing"
    destination = root / "node_modules/@vellum/ui"
    try:
        if (root / "node_modules").exists():
            shutil.rmtree(root / "node_modules")
        destination.parent.mkdir(parents=True)
        shutil.copytree(source, destination)
    except OSError as error:
        return False, f"could not materialize exact project JavaScript dependencies: {error}"
    return True, "materialized exact project-locked @vellum/ui without external npm"


def adapt_smoke_scenario_for_imported_design(root: Path) -> None:
    """Keep the initial proof honest when a design replaces the basic UI.

    The basic template owns an interactive ``increment`` control. An imported
    design does not inherit that application behavior, so its initial smoke
    scenario proves boot and rendering without inventing semantics for buttons
    that came from the design source.
    """
    scenario_path = root / "tests/scenarios/smoke.json"
    scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
    scenario["steps"] = [
        {"action": "wait-for-idle"},
        {"action": "capture", "name": "imported-design"},
    ]
    try:
        design = json.loads(
            (root / "design/ir/app.designir.json").read_text(encoding="utf-8")
        )
        layout = design["root"]["properties"]["layout"]
        dimensions = {
            field: int(layout[field])
            for field in ("width", "height")
            if (
                isinstance(layout.get(field), (int, float))
                and not isinstance(layout.get(field), bool)
                and math.isfinite(layout[field])
                and 1 <= int(layout[field]) <= 16384
            )
        }
        if set(dimensions) == {"width", "height"}:
            scenario["viewport"] = dimensions
    except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
        # The backend owns DesignIR validation. Retaining the template viewport
        # here makes the subsequent native test fail honestly if a backend ever
        # claims success without materializing a usable root layout.
        pass
    scenario_path.write_text(
        json.dumps(scenario, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def default_html_interaction_plan() -> dict[str, Any]:
    return {
        "schema": "vellum.browser-interaction-plan.v1",
        "name": "html-import",
        "steps": [{
            "action": "snapshot",
            "name": "initial-document",
            "computedStyles": ["display", "visibility", "color", "font-size", "background-image"],
        }],
    }


def load_html_interaction_plan(path: str | None) -> dict[str, Any]:
    if path is None:
        return default_html_interaction_plan()
    try:
        value = json.loads(Path(path).expanduser().resolve().read_text(encoding="utf-8"))
        return validate_interaction_plan(value)
    except (OSError, json.JSONDecodeError, InteractionPlanError) as error:
        raise CliFailure(
            f"Cannot read HTML interaction plan: {error}",
            status="invalid_interaction_plan", exit_code=EXIT_USAGE,
        ) from error


def write_localized_capture_assets(staging: Path, envelope: dict[str, Any]) -> None:
    evidence = envelope.get("root", {}).get("properties", {}).get("captureEvidence", {})
    localized = evidence.get("localizedAssets", [])
    if not isinstance(localized, list):
        raise CliFailure(
            "Browser capture localized-assets evidence is malformed.",
            status="invalid_capture", exit_code=EXIT_PROJECT,
        )
    for item in localized:
        if not isinstance(item, dict) or not isinstance(item.get("uri"), str) or not isinstance(item.get("data"), str):
            raise CliFailure(
                "Browser capture localized asset is malformed.",
                status="invalid_capture", exit_code=EXIT_PROJECT,
            )
        relative = Path(item["uri"])
        if relative.is_absolute() or not relative.parts or ".." in relative.parts or "" in relative.parts:
            raise CliFailure(
                "Browser capture localized asset escapes the staged source.",
                status="invalid_capture", exit_code=EXIT_PROJECT,
            )
        try:
            payload = base64.b64decode(item["data"], validate=True)
        except (ValueError, base64.binascii.Error) as error:
            raise CliFailure(
                "Browser capture localized asset is not valid base64.",
                status="invalid_capture", exit_code=EXIT_PROJECT,
            ) from error
        destination = (staging / relative).resolve()
        try:
            destination.relative_to(staging.resolve())
        except ValueError as error:
            raise CliFailure(
                "Browser capture localized asset escapes the staged source.",
                status="invalid_capture", exit_code=EXIT_PROJECT,
            ) from error
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(payload)


# Sources that `vellum import NAME FILE` accepts as a leading name. Illustrator
# is a separate converter route and is matched on its own.
IMPORT_SHORTHAND_SOURCES = frozenset({"pencil", "designmd", "v0", "stitch", "jsx", "preconverted-svg"})
IMPORT_CONVERTER_SOURCES = frozenset({"illustrator"})


# Adapters that parse an HTML file natively. A reimport of their source stays on the
# adapter recorded in the import lock instead of the browser capture route.
NATIVE_HTML_ADAPTERS = frozenset({"stitch"})


def locked_import_adapter(root: Path, source_key: str) -> str | None:
    """Return the adapter the import lock records for a source key, if readable."""
    try:
        lock = json.loads((root / "design/import.lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    sources = lock.get("sources") if isinstance(lock, dict) else None
    source = sources.get(source_key) if isinstance(sources, dict) else None
    adapter = source.get("adapter") if isinstance(source, dict) else None
    return adapter if isinstance(adapter, str) else None


def invoke_import_backend(
    root: Path,
    lock: dict[str, Any],
    source_type: str,
    source_path: Path,
    source_key: str,
    interaction_plan_path: str | None,
    invoke: Any,
    command: str = "import",
    fail_on_unbound_buttons: bool = False,
    fail_on_unbound_interactions: bool = False,
    fail_on_unresolved_svg: bool = False,
) -> tuple[dict[str, Any], int]:
    """Capture HTML once, then hand the immutable staged source to the backend."""
    if source_type not in {"html", "claude-design"}:
        if command == "reimport":
            arguments = ["--source", str(source_path), "--as", source_key]
        else:
            arguments = [str(source_path), "--source-type", source_type, "--as", source_key]
        return invoke(command, root, lock, arguments)
    try:
        from vellum_html_source import HTMLSourceError, stage_html_source
        from vellum_web_backend import BackendFailure, run_chrome_interaction_capture
    except ImportError as error:
        # An SDK built without the browser payload ships neither module, yet still
        # advertises the import capability, so reaching here is a supported
        # configuration rather than a broken install. Report it the way every
        # other missing capability is reported: a structured result the --json
        # caller can read, not an unhandled traceback on empty stdout.
        raise CliFailure(
            f"--source-type {source_type} requires an installed SDK built with the "
            "browser capture payload; this SDK does not provide it.",
            status="capability_unavailable", exit_code=EXIT_UNAVAILABLE,
        ) from error
    plan = load_html_interaction_plan(interaction_plan_path)
    try:
        with tempfile.TemporaryDirectory(prefix="vellum-html-import-") as temporary:
            staging = Path(temporary) / "source"
            receipt = stage_html_source(source_path, staging)
            capture_type = "claude-design" if receipt["producer"] == "claude-design" else "html"
            if source_type == "claude-design" and capture_type != "claude-design":
                raise CliFailure(
                    "The requested Claude Design source did not satisfy the Claude fingerprint contract.",
                    status="source_fingerprint_mismatch", exit_code=EXIT_PROJECT,
                )
            envelope = run_chrome_interaction_capture(
                staging, plan, entry=str(receipt["entry"]), source_metadata={
                "producer": receipt["producer"],
                "fingerprint": receipt["fingerprint"],
                "preflightSchema": receipt["schema"],
                "dependencies": receipt["dependencies"],
                "entry": receipt["entry"],
                },
            )
            write_localized_capture_assets(staging, envelope)
            envelope_path = Path(temporary) / "capture-envelope.json"
            envelope_path.write_text(
                json.dumps(envelope, sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            if command == "reimport":
                arguments = ["--source", str(staging / str(receipt["entry"])),
                             "--capture-envelope", str(envelope_path), "--as", source_key]
            else:
                arguments = [str(staging / str(receipt["entry"])), "--source-type", capture_type,
                             "--capture-envelope", str(envelope_path), "--as", source_key]
            if fail_on_unbound_buttons:
                arguments.append("--fail-on-unbound-buttons")
            if fail_on_unbound_interactions:
                arguments.append("--fail-on-unbound-interactions")
            if fail_on_unresolved_svg:
                arguments.append("--fail-on-unresolved-svg")
            return invoke(command, root, lock, arguments)
    except (HTMLSourceError, BackendFailure, OSError, ValueError) as error:
        raise CliFailure(str(error), status="invalid_html_source", exit_code=EXIT_PROJECT) from error


def create_project(args: argparse.Namespace) -> dict[str, Any]:
    if args.run and args.no_verify:
        raise CliFailure("--run cannot be combined with --no-verify.", status="invalid_arguments", exit_code=EXIT_USAGE)
    slug = slugify(args.name)
    destination = Path(args.directory or slug).expanduser().resolve()
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise CliFailure(
            f"Destination is not empty: {destination}",
            status="destination_not_empty",
            exit_code=EXIT_PROJECT,
        )
    template_name = selected_template(args.template, args.import_source is not None)
    sources = template_files(template_root(), template_name)
    sdk = load_sdk_metadata()
    import_request: tuple[str, Path, str] | None = None
    if args.import_source:
        source_type, source_value = args.import_source
        if source_type not in {"fig", "figma", "design-ir", "html", "claude-design"}:
            raise CliFailure(
                f"Unsupported create source type: {source_type}",
                status="unsupported_source_type", exit_code=EXIT_USAGE,
            )
        source_path = Path(source_value).expanduser().resolve()
        if not source_path.is_file():
            raise CliFailure(
                f"Import source does not exist: {source_path}",
                status="source_not_found", exit_code=EXIT_PROJECT,
            )
        if sdk is None or sdk[1]["capabilities"]["commands"].get("import") is not True:
            raise CliFailure(
                "create --from requires an installed SDK with the import capability.",
                status="capability_unavailable", exit_code=EXIT_UNAVAILABLE,
            )
        import_request = (source_type, source_path, args.source_key)
    target_capabilities = sdk[1]["capabilities"].get("targets", {}) if sdk else {}
    runnable_target = next((target for target in ("macos", "web") if all(
        target_capabilities.get(target, {}).get("commands", {}).get(name)
        for name in ("build", "run", "test")
    )), None)
    if args.run and runnable_target is None:
        raise CliFailure(
            "--run requires one installed target with build, test, and run capabilities.",
            status="capability_unavailable",
            exit_code=EXIT_UNAVAILABLE,
        )

    sdk = load_sdk_metadata()
    framework_version = sdk[1]["framework_version"] if sdk else FRAMEWORK_VERSION
    installed_identity = artifact_identity(sdk[2]) if sdk else unverified_artifact_identity()
    project_id = hashlib.sha256(f"vellum-project-v1:{slug}".encode()).hexdigest()[:24]
    replacements = {
        "PROJECT_NAME": args.name.strip(),
        "PROJECT_NAME_JSON": json.dumps(args.name.strip(), ensure_ascii=False)[1:-1],
        "PROJECT_SLUG": slug,
        "PROJECT_ID": project_id,
        "CLI_VERSION": CLI_VERSION,
        "FRAMEWORK_VERSION": framework_version,
        "UI_VERSION": UI_VERSION,
        "ARTIFACT_IDENTITY_JSON": json.dumps(
            installed_identity, sort_keys=True, separators=(",", ":")
        ),
        "TEMPLATE_NAME": template_name,
    }
    destination.mkdir(parents=True, exist_ok=True)
    created: list[str] = []
    for relative_name, template in sorted(sources.items()):
        relative = Path(relative_name)
        output_relative = Path(str(relative).removesuffix(".template"))
        render_template(template, destination / output_relative, replacements)
        created.append(output_relative.as_posix())

    # The exact JS package is a project-local view of immutable installed SDK
    # bytes. It is generated state, never an editable framework copy.
    setup_commands: list[dict[str, Any]] = []
    if sdk is not None and (sdk[0] / "ui/package.json").is_file():
        available, detail, _ = ensure_project_ui_package(destination, sdk, fix=True)
        if not available:
            raise CliFailure(detail, status="invalid_sdk_artifact", exit_code=EXIT_PROJECT)
        npm_ok, npm_detail = install_project_js_dependencies(destination)
        setup_commands.append({"command": "js-dependencies", "status": "passed" if npm_ok else "failed"})
        if not npm_ok:
            return result(
                "create", ok=False, status="create_validation_failed",
                message="Created the project, but exact JavaScript dependency installation failed.",
                data={
                    "project_root": str(destination), "project_id": project_id,
                    "files": created, "validation": {"status": "failed", "commands": setup_commands},
                },
                diagnostics=[{
                    "level": "error",
                    "code": "js_dependency_materialization_failed",
                    "message": npm_detail,
                }],
            )

    lock = json.loads((destination / LOCK_NAME).read_text(encoding="utf-8"))
    if sdk is not None:
        validate_project_sdk(lock, sdk)
    if import_request is not None:
        source_type, source_path, source_key = import_request
        backend_payload, return_code = invoke_import_backend(
            destination, lock, source_type, source_path, source_key,
            args.interaction_plan, invoke_backend,
        )
        setup_commands.append({"command": "import", "status": backend_payload.get("status")})
        if return_code != 0 or not backend_payload.get("ok"):
            return result(
                "create", ok=False, status="create_import_failed",
                message="Created the project, but initial design import failed.",
                data={
                    "project_root": str(destination), "project_id": project_id,
                    "files": created, "validation": {"status": "failed", "commands": setup_commands},
                    "backend": backend_payload,
                },
                diagnostics=backend_payload.get("diagnostics", []),
            )
        adapt_smoke_scenario_for_imported_design(destination)

    validation: dict[str, Any] = {
        "status": "not_available",
        "commands": setup_commands,
        "detail": "No installed application target capability was available; scaffold only.",
    }
    if not args.no_verify and sdk is not None:
        validation_target = runnable_target
        if validation_target is not None:
            completed_commands: list[dict[str, Any]] = list(setup_commands)
            for command, forwarded in (
                ("build", ["--target", validation_target]),
                ("test", ["--scenario", "smoke", "--target", validation_target]),
            ):
                backend_payload, return_code = invoke_backend(
                    command, destination, lock, forwarded
                )
                completed_commands.append({"command": command, "status": backend_payload.get("status")})
                if return_code != 0 or not backend_payload.get("ok"):
                    return result(
                        "create",
                        ok=False,
                        status="create_validation_failed",
                        message=f"Created the project, but {validation_target} '{command}' validation failed.",
                        data={
                            "project_root": str(destination),
                            "project_id": project_id,
                            "files": created,
                            "validation": {"status": "failed", "commands": completed_commands},
                            "backend": backend_payload,
                        },
                        diagnostics=backend_payload.get("diagnostics", []),
                    )
            validation = {"status": "passed", "commands": completed_commands}
            if args.run:
                backend_payload, return_code = invoke_backend(
                    "run", destination, lock,
                    ["--target", validation_target, "--no-build"],
                )
                validation["commands"].append({"command": "run", "status": backend_payload.get("status")})
                if return_code != 0 or not backend_payload.get("ok"):
                    return result(
                        "create", ok=False, status="create_run_failed",
                        message="Created and validated the project, but launch failed.",
                        data={"project_root": str(destination), "validation": validation, "backend": backend_payload},
                        diagnostics=backend_payload.get("diagnostics", []),
                    )
        elif args.run:
            raise CliFailure(
                "--run requires an installed target with build and run capabilities.",
                status="capability_unavailable",
                exit_code=EXIT_UNAVAILABLE,
            )
    return result(
        "create",
        ok=True,
        status="created",
        message=f"Created {args.name.strip()} at {destination}",
        data={
            "project_root": str(destination),
            "project_id": project_id,
            "template": template_name,
            "template_requested": args.template,
            "artifact": installed_identity,
            "files": created,
            "validation": validation,
            "next_steps": [
                f"cd {destination}", "vellum doctor",
                f"vellum build --target {runnable_target}" if runnable_target else "vellum build",
            ],
        },
    )


def find_project(start: Path) -> Path:
    current = start.expanduser().resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if (candidate / LOCK_NAME).is_file():
            return candidate
    raise CliFailure(
        f"No {LOCK_NAME} found at or above {current}.",
        status="project_not_found",
        exit_code=EXIT_PROJECT,
    )


def load_project(path: str | None) -> tuple[Path, dict[str, Any]]:
    root = find_project(Path(path or os.getcwd()))
    lock_path = root / LOCK_NAME
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CliFailure(f"Cannot read {lock_path}: {error}", status="invalid_project_lock", exit_code=EXIT_PROJECT) from error
    if not isinstance(lock, dict) or lock.get("schema") != LOCK_SCHEMA:
        raise CliFailure(f"Unsupported project lock schema in {lock_path}.", status="invalid_project_lock", exit_code=EXIT_PROJECT)
    framework_version = lock.get("framework", {}).get("version")
    if not isinstance(framework_version, str) or not framework_version.strip():
        raise CliFailure(
            f"Project lock has no valid framework version in {lock_path}.",
            status="invalid_project_lock",
            exit_code=EXIT_PROJECT,
        )
    artifact = lock.get("framework", {}).get("artifact")
    if not isinstance(artifact, dict) or set(artifact) != {
        "verified", "sha256", "target", "sourceCommit",
    }:
        raise CliFailure(
            f"Project lock has no valid artifact identity in {lock_path}.",
            status="invalid_project_lock",
            exit_code=EXIT_PROJECT,
        )
    verified = artifact.get("verified")
    sha = artifact.get("sha256")
    target = artifact.get("target")
    source_commit = artifact.get("sourceCommit")
    if (
        not isinstance(verified, bool) or not isinstance(target, str) or not target or
        (verified and (
            not isinstance(sha, str) or not SHA256_RE.fullmatch(sha) or
            not isinstance(source_commit, str) or not COMMIT_RE.fullmatch(source_commit)
        )) or
        (not verified and (sha is not None or source_commit is not None))
    ):
        raise CliFailure(
            f"Project lock artifact identity is malformed in {lock_path}.",
            status="invalid_project_lock",
            exit_code=EXIT_PROJECT,
        )
    if lock.get("cli", {}).get("api") != CLI_API_VERSION:
        raise CliFailure(
            f"Project requires CLI API {lock.get('cli', {}).get('api')}; this CLI supports API {CLI_API_VERSION}.",
            status="cli_api_mismatch",
            exit_code=EXIT_PROJECT,
        )
    project_id = lock.get("project", {}).get("id")
    if not isinstance(project_id, str) or not re.fullmatch(r"[0-9a-f]{24}", project_id):
        raise CliFailure(f"Invalid project id in {lock_path}.", status="invalid_project_lock", exit_code=EXIT_PROJECT)
    try:
        load_app_manifest(root)
    except ManifestError as error:
        raise CliFailure(str(error), status="invalid_app_manifest", exit_code=EXIT_PROJECT) from error
    validate_js_dependency_lock(root, lock)
    return root, lock


def runs_from_unpacked_archive() -> bool:
    """Whether VELLUM_SDK_ROOT names the unpacked SDK archive this CLI runs from.

    An archive that was never installed has no install manifest and no `bin/`
    launchers, so there is no installed identity to read and the dispatcher
    beside this file serves it, as it does when the variable is unset.
    """
    configured = os.environ.get("VELLUM_SDK_ROOT")
    if not configured:
        return False
    root = Path(__file__).resolve().parent
    return (Path(configured).expanduser().resolve() == root
            and (root / "metadata.json").is_file() and (root / "vellum_backend.py").is_file()
            and not any(os.path.lexists(root / name) for name in ("install-manifest.json", "bin")))


def locate_backend() -> Path | None:
    override = os.environ.get("VELLUM_BACKEND")
    if override:
        candidate = Path(override).expanduser()
        return candidate.resolve() if candidate.is_file() and os.access(candidate, os.X_OK) else None
    sdk_root = os.environ.get("VELLUM_SDK_ROOT")
    if sdk_root and not runs_from_unpacked_archive():
        for name in BACKEND_NAMES:
            candidate = Path(sdk_root).expanduser() / "bin" / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate.resolve()
    else:
        root = Path(__file__).resolve().parent
        dispatcher = root / "vellum_backend.py"
        if (root / "metadata.json").is_file() and dispatcher.is_file():
            return dispatcher
    for name in BACKEND_NAMES:
        located = shutil.which(name)
        if located:
            return Path(located).resolve()
    return None


def load_install_manifest(sdk_root: Path) -> dict[str, Any]:
    path = sdk_root / "install-manifest.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CliFailure(
            f"Cannot read SDK install manifest at {path}: {error}",
            status="invalid_sdk_artifact",
            exit_code=EXIT_PROJECT,
        ) from error
    if not isinstance(manifest, dict) or set(manifest) != {
        "schema", "verified", "artifact", "artifact_sha256", "framework_version",
        "target", "source_commit",
    } or manifest.get("schema") != INSTALL_MANIFEST_SCHEMA:
        raise CliFailure(
            f"SDK install manifest is incompatible: {path}",
            status="invalid_sdk_artifact",
            exit_code=EXIT_PROJECT,
        )
    verified = manifest.get("verified")
    if (
        not isinstance(verified, bool) or
        not isinstance(manifest.get("framework_version"), str) or
        not isinstance(manifest.get("target"), str) or not manifest["target"] or
        (verified and (
            not isinstance(manifest.get("artifact"), str) or not manifest["artifact"] or
            not isinstance(manifest.get("artifact_sha256"), str) or
            not SHA256_RE.fullmatch(manifest["artifact_sha256"]) or
            not isinstance(manifest.get("source_commit"), str) or
            not COMMIT_RE.fullmatch(manifest["source_commit"])
        )) or
        (not verified and any(manifest.get(name) is not None for name in (
            "artifact", "artifact_sha256", "source_commit",
        )))
    ):
        raise CliFailure(
            f"SDK install manifest identity is malformed: {path}",
            status="invalid_sdk_artifact",
            exit_code=EXIT_PROJECT,
        )
    return manifest


def load_sdk_metadata() -> tuple[Path, dict[str, Any], dict[str, Any]] | None:
    sdk_root_value = os.environ.get("VELLUM_SDK_ROOT")
    if not sdk_root_value or runs_from_unpacked_archive():
        return None
    sdk_root = Path(sdk_root_value).expanduser().resolve()
    metadata_path = sdk_root / "metadata.json"
    if not metadata_path.is_file():
        raise CliFailure(
            f"VELLUM_SDK_ROOT has no artifact metadata: {metadata_path}",
            status="invalid_sdk_artifact",
            exit_code=EXIT_PROJECT,
        )
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CliFailure(
            f"Cannot read SDK artifact metadata at {metadata_path}: {error}",
            status="invalid_sdk_artifact",
            exit_code=EXIT_PROJECT,
        ) from error
    if (
        not isinstance(metadata, dict)
        or metadata.get("schema") != SDK_METADATA_SCHEMA
        or not isinstance(metadata.get("framework_version"), str)
        or metadata.get("cli_api") != CLI_API_VERSION
        or not isinstance(metadata.get("capabilities"), dict)
        or not isinstance(metadata.get("capabilities", {}).get("custom_components"), bool)
        or not isinstance(metadata.get("capabilities", {}).get("commands"), dict)
        or set(metadata["capabilities"]["commands"]) != set(BACKEND_COMMANDS)
        or not all(isinstance(value, bool) for value in metadata["capabilities"]["commands"].values())
    ):
        raise CliFailure(
            f"SDK artifact metadata is incompatible: {metadata_path}",
            status="invalid_sdk_artifact",
            exit_code=EXIT_PROJECT,
        )
    install_manifest = load_install_manifest(sdk_root)
    if (
        install_manifest["framework_version"] != metadata["framework_version"] or
        install_manifest["target"] != metadata.get("target") or
        install_manifest["source_commit"] != metadata.get("source_commit")
    ):
        raise CliFailure(
            f"SDK metadata and install identity disagree at {sdk_root}.",
            status="invalid_sdk_artifact",
            exit_code=EXIT_PROJECT,
        )
    return sdk_root, metadata, install_manifest


def validate_project_sdk(
    lock: dict[str, Any], sdk: tuple[Path, dict[str, Any], dict[str, Any]] | None,
) -> None:
    if sdk is None:
        if runs_from_unpacked_archive() and lock["framework"]["artifact"]["verified"]:
            raise CliFailure(
                "Project pins a verified Vellum SDK artifact, but this SDK was unpacked and never installed, "
                "so its artifact cannot be compared.",
                status="sdk_artifact_mismatch",
                exit_code=EXIT_PROJECT,
                diagnostics=[{
                    "level": "error",
                    "code": "artifact_pin_mismatch",
                    "message": f"Install the exact artifact SHA pinned by {LOCK_NAME} and use that SDK.",
                }],
            )
        return
    sdk_root, metadata, install_manifest = sdk
    locked_version = lock["framework"]["version"]
    installed_version = metadata["framework_version"]
    if locked_version != installed_version:
        raise CliFailure(
            f"Project requires Vellum {locked_version}, but SDK {installed_version} is installed at {sdk_root}.",
            status="sdk_version_mismatch",
            exit_code=EXIT_PROJECT,
            diagnostics=[{
                "level": "error",
                "code": "framework_pin_mismatch",
                "message": f"Install the exact framework version pinned by {LOCK_NAME}; do not edit the lock to bypass compatibility.",
            }],
        )
    locked_artifact = lock["framework"]["artifact"]
    installed_artifact = artifact_identity(install_manifest)
    if locked_artifact != installed_artifact:
        raise CliFailure(
            "Project artifact pin does not match the installed Vellum SDK artifact.",
            status="sdk_artifact_mismatch",
            exit_code=EXIT_PROJECT,
            diagnostics=[{
                "level": "error",
                "code": "artifact_pin_mismatch",
                "message": f"Install the exact artifact SHA pinned by {LOCK_NAME}; local-development locks remain explicitly unverified.",
            }],
        )


def check_item(name: str, *, required: bool, available: bool, detail: str, fix: str | None = None) -> dict[str, Any]:
    return {"name": name, "required": required, "available": available, "detail": detail, "fix": fix}


def node_version(executable: str | None = None) -> tuple[bool, str]:
    executable = executable or shutil.which("node")
    if not executable:
        return False, "not found"
    try:
        completed = subprocess.run([executable, "--version"], text=True, capture_output=True, check=False)
    except OSError as error:
        return False, str(error)
    rendered = completed.stdout.strip() or completed.stderr.strip() or "unknown"
    match = re.fullmatch(r"v?(\d+)(?:\.\d+){0,2}", rendered)
    return bool(completed.returncode == 0 and match and int(match.group(1)) >= 20), rendered


def component_compiler_status() -> tuple[bool, str]:
    xcrun = shutil.which("xcrun")
    if not xcrun:
        return False, "xcrun not found"
    try:
        compiler_result = subprocess.run(
            [xcrun, "--sdk", "macosx", "--find", "clang++"],
            text=True,
            capture_output=True,
            check=False,
        )
        sdk_result = subprocess.run(
            [xcrun, "--sdk", "macosx", "--show-sdk-path"],
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError as error:
        return False, str(error)
    compiler = compiler_result.stdout.strip()
    sdk = sdk_result.stdout.strip()
    if (
        compiler_result.returncode == 0 and
        sdk_result.returncode == 0 and
        compiler and Path(compiler).is_file() and
        sdk and Path(sdk).is_dir()
    ):
        return True, f"{compiler} (macOS SDK {sdk})"
    detail = (
        compiler_result.stderr.strip() or sdk_result.stderr.strip() or
        compiler_result.stdout.strip() or sdk_result.stdout.strip()
    )
    return False, detail or "xcrun could not locate clang++ and the macOS SDK"


def doctor(args: argparse.Namespace) -> dict[str, Any]:
    diagnostics: list[dict[str, Any]] = []
    project_root: Path | None = None
    project_lock: dict[str, Any] | None = None
    lock_valid = False
    try:
        project_root, project_lock = load_project(args.project)
        lock_valid = True
    except CliFailure as error:
        if args.project:
            diagnostics.append({"level": "error", "code": error.status, "message": str(error)})
        else:
            diagnostics.append({"level": "info", "code": error.status, "message": str(error)})

    created: list[str] = []
    if args.fix and project_root:
        for relative in (".vellum/cache", ".vellum/state"):
            target = project_root / relative
            target.mkdir(parents=True, exist_ok=True)
            created.append(relative)

    backend = locate_backend()
    sdk_configured = bool(os.environ.get("VELLUM_SDK_ROOT"))
    sdk: tuple[Path, dict[str, Any], dict[str, Any]] | None = None
    sdk_error: CliFailure | None = None
    try:
        sdk = load_sdk_metadata()
        if project_lock:
            validate_project_sdk(project_lock, sdk)
    except CliFailure as error:
        sdk_error = error
        diagnostics.append({"level": "error", "code": error.status, "message": str(error)})
    sdk_detail = "not installed"
    if sdk:
        sdk_detail = f"{sdk[1]['framework_version']} at {sdk[0]}"
    elif sdk_error:
        sdk_detail = str(sdk_error)
    command_capabilities = sdk[1]["capabilities"]["commands"] if sdk else {}
    component_count = 0
    components_valid = True
    component_detail = "not in a Vellum project"
    if project_root:
        try:
            app_manifest = load_app_manifest(project_root)
            components = load_components_manifest(
                project_root, app_manifest["native"]["components_manifest"]
            )
            component_count = len(components)
            component_detail = f"{component_count} declared"
        except ManifestError as error:
            components_valid = False
            component_detail = str(error)
            diagnostics.append({
                "level": "error", "code": "invalid_component_manifest",
                "message": str(error),
            })
    ui_available = False
    ui_detail = "not in a Vellum project"
    if project_root:
        try:
            ui_available, ui_detail, ui_created = ensure_project_ui_package(
                project_root, sdk, fix=bool(args.fix and sdk)
            )
            if ui_created:
                created.append(".vellum/packages/vellum-ui")
        except CliFailure as error:
            ui_detail = str(error)
            diagnostics.append({"level": "error", "code": error.status, "message": str(error)})
    embedded_node_path = next((path for path in (
        sdk[0] / "node/bin/node", sdk[0] / "node/bin/node.exe",
    ) if path.is_file()), None) if sdk else None
    embedded_node = str(embedded_node_path) if embedded_node_path else None
    node_available, node_detail = node_version(embedded_node)
    if embedded_node:
        node_detail = f"{node_detail} (SDK-local {embedded_node})"
    import_required = bool(command_capabilities.get("import") or command_capabilities.get("reimport"))
    required_target = args.require_target
    web_required = required_target == "web"
    required_target_commands = ("build", "run", "test", "capture", "package")
    selected_target_commands = (
        sdk[1]["capabilities"].get("targets", {}).get(required_target, {}).get("commands", {})
        if sdk and required_target else {}
    )
    target_available = bool(
        required_target and
        all(selected_target_commands.get(name) is True for name in required_target_commands)
    )
    target_detail = (
        f"{required_target} commands available: {', '.join(required_target_commands)}"
        if target_available
        else (
            f"{required_target} requires: {', '.join(required_target_commands)}"
            if required_target else "no target required"
        )
    )
    compiler_available, compiler_detail = component_compiler_status()
    # Mirror the web backend's browser discovery so doctor never contradicts
    # what a web scenario would actually run.
    chrome_pinned = os.environ.get("VELLUM_CHROME_PATH") or None
    chrome_application = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if chrome_pinned is not None:
        chrome_available = Path(chrome_pinned).is_file() and os.access(chrome_pinned, os.X_OK)
        chrome_detail = chrome_pinned
    else:
        chrome_available = bool(shutil.which("google-chrome") or chrome_application.is_file())
        chrome_detail = (
            shutil.which("google-chrome")
            or (str(chrome_application) if chrome_application.is_file() else "not found")
        )
    chrome_provenance_available = False
    chrome_provenance_detail = "browser unavailable"
    if chrome_available:
        chrome_provenance_available, chrome_provenance_detail = configured_provenance(Path(chrome_detail))
    checks = [
        check_item("python", required=True, available=sys.version_info >= (3, 9), detail=sys.version.split()[0]),
        check_item("project-lock", required=bool(args.project), available=lock_valid, detail=str(project_root) if project_root else "not in a Vellum project"),
        check_item("git", required=False, available=bool(shutil.which("git")), detail=shutil.which("git") or "not found"),
        check_item("cmake", required=False, available=bool(shutil.which("cmake")), detail=shutil.which("cmake") or "not found", fix="Install CMake for native builds."),
        check_item("ninja", required=False, available=bool(shutil.which("ninja")), detail=shutil.which("ninja") or "not found", fix="Install Ninja for native builds."),
        check_item("node", required=import_required or web_required, available=node_available, detail=node_detail, fix="Install an SDK with its exact Node runtime or provide Node.js 20+."),
        check_item("chrome", required=web_required, available=chrome_available, detail=chrome_detail, fix="Install Chrome to execute web scenarios, or point VELLUM_CHROME_PATH at an exact browser build."),
        check_item("chrome-provenance", required=web_required, available=chrome_provenance_available, detail=chrome_provenance_detail, fix="Create VELLUM_CHROME_PROVENANCE with scripts/create_browser_provenance.py for the exact browser executable."),
        check_item("sdk-artifact", required=sdk_configured, available=sdk is not None, detail=sdk_detail, fix="Install a checksummed SDK artifact for native CMake consumption."),
        check_item(
            f"target-{required_target}" if required_target else "target",
            required=required_target is not None,
            available=target_available,
            detail=target_detail,
            fix=(
                f"Install an exact SDK artifact providing the complete {required_target} application lane."
                if required_target else None
            ),
        ),
        check_item("project-sdk-compatibility", required=sdk_configured and project_lock is not None, available=sdk_error is None and (sdk is not None or not sdk_configured), detail="exact framework pin matched" if sdk and not sdk_error and project_lock else sdk_detail),
        check_item("project-ui-package", required=bool(project_root and sdk and (sdk[0] / "ui/package.json").is_file()), available=ui_available, detail=ui_detail, fix="Run vellum doctor --fix with the exact project-locked SDK installed."),
        check_item("backend-dispatcher", required=bool(command_capabilities), available=backend is not None, detail=str(backend) if backend else "not installed in this extraction milestone", fix="Set VELLUM_SDK_ROOT or VELLUM_BACKEND when a backend artifact is available."),
        check_item("import-backend", required=import_required, available=bool(backend and command_capabilities.get("import") and command_capabilities.get("reimport")), detail="import and reimport available" if command_capabilities.get("import") and command_capabilities.get("reimport") else "unavailable"),
        check_item(
            "custom-components", required=component_count > 0 or not components_valid,
            available=components_valid and bool(
                component_count == 0 or
                (sdk and sdk[1]["capabilities"].get("custom_components") is True)
            ),
            detail=component_detail if component_count == 0 else (
                f"{component_count} declared; installed ABI available"
                if sdk and sdk[1]["capabilities"].get("custom_components") is True
                else f"{component_count} declared; installed ABI unavailable"
            ),
            fix="Install the exact GPU SDK artifact that provides the component ABI.",
        ),
        check_item(
            "custom-component-compiler",
            required=component_count > 0,
            available=compiler_available,
            detail=compiler_detail,
            fix=(
                "Install the Xcode Command Line Tools with "
                "`xcode-select --install`, then accept any required Xcode license."
            ),
        ),
    ]
    required_ok = all(item["available"] for item in checks if item["required"])
    status = "ready" if required_ok else "needs_attention"
    return result(
        "doctor",
        ok=required_ok,
        status=status,
        message="Vellum authoring prerequisites are ready." if required_ok else "Vellum prerequisites need attention.",
        data={"checks": checks, "project_root": str(project_root) if project_root else None, "fixed": created},
        diagnostics=diagnostics,
    )


def dev_project(args: argparse.Namespace) -> dict[str, Any]:
    root, lock = load_project(args.project)
    sdk = load_sdk_metadata()
    validate_project_sdk(lock, sdk)
    try:
        return vellum_dev.run(
            args, root, lock, sdk, invoke_backend, result,
            unavailable_exit=EXIT_UNAVAILABLE,
        )
    except vellum_dev.DevError as error:
        raise CliFailure(
            str(error), status=error.status, exit_code=error.exit_code
        ) from error


def backend_command(args: argparse.Namespace, forwarded: list[str]) -> dict[str, Any]:
    root, lock = load_project(args.project)
    sdk = load_sdk_metadata()
    validate_project_sdk(lock, sdk)
    target = getattr(args, "target", None)
    available = sdk[1]["capabilities"]["commands"].get(args.command) if sdk is not None else None
    if sdk is not None and target is not None:
        available = sdk[1]["capabilities"].get("targets", {}).get(target, {}).get(
            "commands", {}
        ).get(args.command)
    if sdk is not None and available is not True:
        raise CliFailure(
            f"The installed SDK does not provide '{args.command}' for target '{target or 'default'}'.",
            status="capability_unavailable",
            exit_code=EXIT_UNAVAILABLE,
        )
    if args.command == "import" and args.source_type in {"html", "claude-design"}:
        source_path = Path(args.source).expanduser().resolve()
        if not source_path.is_file():
            raise CliFailure(
                f"Import source does not exist: {source_path}",
                status="source_not_found", exit_code=EXIT_PROJECT,
            )
        backend_payload, return_code = invoke_import_backend(
            root, lock, args.source_type, source_path, args.source_key,
            args.interaction_plan, invoke_backend,
            fail_on_unbound_buttons=args.fail_on_unbound_buttons,
            fail_on_unbound_interactions=args.fail_on_unbound_interactions,
            fail_on_unresolved_svg=args.fail_on_unresolved_svg,
        )
    elif args.command == "reimport":
        source_path = Path(args.source).expanduser().resolve()
        if not source_path.is_file():
            raise CliFailure(
                f"Reimport source does not exist: {source_path}",
                status="source_not_found", exit_code=EXIT_PROJECT,
            )
        if args.file and source_path.suffix.casefold() in {".html", ".htm"}:
            raise CliFailure(
                "--file requires Figma plugin JSON inputs.",
                status="invalid_arguments", exit_code=EXIT_USAGE,
            )
        if (source_path.suffix.casefold() in {".html", ".htm"} and
                locked_import_adapter(root, args.source_key) not in NATIVE_HTML_ADAPTERS):
            backend_payload, return_code = invoke_import_backend(
                root, lock, "html", source_path, args.source_key,
                args.interaction_plan, invoke_backend, command="reimport",
                fail_on_unbound_buttons=args.fail_on_unbound_buttons,
                fail_on_unbound_interactions=args.fail_on_unbound_interactions,
                fail_on_unresolved_svg=args.fail_on_unresolved_svg,
            )
        else:
            backend_payload, return_code = invoke_backend(args.command, root, lock, forwarded)
    else:
        backend_payload, return_code = invoke_backend(args.command, root, lock, forwarded)
    return result(
        args.command,
        ok=return_code == 0 and bool(backend_payload.get("ok")),
        status=str(backend_payload.get("status", "backend_failed")),
        message=str(backend_payload.get("message", f"Backend completed '{args.command}'.")),
        data={"project_root": str(root), "project_id": lock["project"]["id"], "backend": backend_payload},
        diagnostics=backend_payload.get("diagnostics", []),
    )

def design_command(args: argparse.Namespace) -> dict[str, Any]:
    root, lock = load_project(args.project)
    sdk = load_sdk_metadata()
    validate_project_sdk(lock, sdk)
    available = sdk[1]["capabilities"]["commands"].get("import") if sdk is not None else None
    if sdk is not None and available is not True:
        raise CliFailure(
            "The installed SDK does not provide deterministic design inspection.",
            status="capability_unavailable",
            exit_code=EXIT_UNAVAILABLE,
        )
    backend_name = f"design-{args.design_command}"
    backend_payload, return_code = invoke_backend(
        backend_name,
        root,
        lock,
        ["--as", args.source_key],
    )
    return result(
        "design",
        ok=return_code == 0 and bool(backend_payload.get("ok")),
        status=str(backend_payload.get("status", "backend_failed")),
        message=str(backend_payload.get("message", "Design inspection completed.")),
        data={
            "operation": args.design_command,
            "project_root": str(root),
            "project_id": lock["project"]["id"],
            "backend": backend_payload,
        },
        diagnostics=backend_payload.get("diagnostics", []),
    )


def compare_command(args: argparse.Namespace) -> dict[str, Any]:
    try:
        crop = None
        crop_values = (args.crop_x, args.crop_y, args.crop_width, args.crop_height)
        if any(value is not None for value in crop_values):
            if any(value is None for value in crop_values):
                raise CliFailure(
                    "--crop-x, --crop-y, --crop-width, and --crop-height must be supplied together.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            crop = Crop(*crop_values)
        report = compare_paths(
            Path(args.reference).expanduser().resolve(),
            Path(args.actual).expanduser().resolve(),
            threshold=args.threshold, crop=crop,
            diff_path=Path(args.diff).expanduser().resolve() if args.diff else None,
        )
    except (OSError, ValueError) as error:
        raise CliFailure(str(error), status="comparison_failed", exit_code=EXIT_PROJECT) from error
    return result(
        "compare", ok=bool(report["passed"]),
        status="match" if report["passed"] else "different",
        message="Images match exactly." if report["passed"] else "Images differ.",
        data=report,
    )


def illustrator_command(args: argparse.Namespace) -> dict[str, Any]:
    """Convert a PDF-compatible Illustrator file without requiring the SDK backend."""
    if args.source != "illustrator" or not getattr(args, "illustrator_input", None):
        raise CliFailure(
            "import illustrator requires an .ai or .pdf input.",
            status="invalid_arguments", exit_code=EXIT_USAGE,
        )
    from vellum_illustrator import ConversionError, convert

    try:
        page = int(args.page) if args.page is not None else 1
    except ValueError as error:
        raise CliFailure(
            "Illustrator --page must be an integer.",
            status="invalid_arguments", exit_code=EXIT_USAGE,
        ) from error
    try:
        receipt = convert(
            Path(args.illustrator_input),
            Path(args.output) if args.output else None,
            Path(args.provenance) if args.provenance else None,
            page=page,
            timeout=args.timeout,
        )
    except ConversionError as error:
        raise CliFailure(
            f"illustrator import refused: {error}",
            status="illustrator_import_refused", exit_code=EXIT_PROJECT,
        ) from error
    output = receipt["output"]["path"]
    provenance = str(
        Path(args.provenance).expanduser().resolve()
        if args.provenance
        else Path(output + ".provenance.json")
    )
    return result(
        "import illustrator", ok=True, status="converted",
        message=f"SVG: {output}\nProvenance: {provenance}",
        data={"svg": output, "provenance": provenance, "receipt": receipt},
    )


def source_adapter_path() -> Path | None:
    override = os.environ.get("VELLUM_SOURCE_ADAPTER")
    if override:
        return Path(override).expanduser()
    sdk_root = os.environ.get("VELLUM_SDK_ROOT")
    if sdk_root:
        candidate = Path(sdk_root).expanduser() / "sdk/bin/vellum-source-adapter"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def detect_command(args: argparse.Namespace) -> dict[str, Any]:
    """Report the source of an export without importing it."""
    adapter = source_adapter_path()
    if adapter is None:
        raise CliFailure(
            "--detect-only requires the native SDK source adapter.",
            status="capability_unavailable", exit_code=EXIT_UNAVAILABLE,
        )
    source = Path(args.source).expanduser()
    arguments = [str(adapter), "detect"]
    if args.compat:
        arguments += ["--compat", str(Path(args.compat).expanduser())]
    sdk_root = os.environ.get("VELLUM_SDK_ROOT")
    if sdk_root:
        default = Path(sdk_root).expanduser() / "sdk/share/vellum/source-detection.json"
        if default.is_file():
            arguments += ["--default-compat", str(default)]
    if args.report_new_format:
        arguments.append("--report-new-format")
    elif args.json:
        arguments.append("--json")
    arguments.append(str(source))
    try:
        completed = subprocess.run(arguments, text=True, capture_output=True, check=False)
    except OSError as error:
        raise CliFailure(
            f"The source adapter could not start: {error}",
            status="capability_unavailable", exit_code=EXIT_UNAVAILABLE,
        ) from error
    if completed.returncode not in (0, 2):
        raise CliFailure(
            completed.stderr.strip() or "Source detection failed.",
            status="detect_failed", exit_code=EXIT_PROJECT,
        )
    text = completed.stdout
    if args.report_new_format:
        try:
            report = json.loads(text)
        except json.JSONDecodeError as error:
            raise CliFailure("The source adapter wrote a malformed report.",
                             status="detect_failed", exit_code=EXIT_PROJECT) from error
        return result("import", ok=True, status="new_format_report", message=text.rstrip(),
                      data=report)
    detected = completed.returncode == 0
    data: dict[str, Any] = {}
    message = text.rstrip()
    if args.json:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as error:
            raise CliFailure("The source adapter wrote a malformed detection result.",
                             status="detect_failed", exit_code=EXIT_PROJECT) from error
        if not isinstance(payload, dict) or not isinstance(payload.get("source"), str):
            raise CliFailure("The source adapter wrote a malformed detection result.",
                             status="detect_failed", exit_code=EXIT_PROJECT)
        data = payload
        message = (f"detected source: {data['source']}" if detected
                   else f"no detected source for {source}")
    return result("import", ok=detected,
                  status="detected" if detected else "no_detected_source",
                  message=message, data=data)

BAKED_EMITS = ("cpp", "swiftui")
BAKED_EMIT_SOURCES = ("design-ir", "figma", "figma-plugin", "pencil", "v0", "designmd", "fig", "claude-design", "html")
# These exports are normally solved in a browser. The baked emitter only has
# the bounded static parser, so it runs them only when --offline asks for it.
BAKED_EMIT_OFFLINE_SOURCES = ("claude-design", "html")
DESIGN_EMIT_NAME = "vellum-design-emit.exe" if os.name == "nt" else "vellum-design-emit"


def design_emit_path() -> Path | None:
    """The native baked emitter: $VELLUM_DESIGN_EMIT, else the installed SDK's."""
    explicit = os.environ.get("VELLUM_DESIGN_EMIT")
    if explicit:
        path = Path(explicit).expanduser()
        return path.resolve() if path.is_file() else None
    sdk_root = os.environ.get("VELLUM_SDK_ROOT")
    if not sdk_root:
        return None
    path = Path(sdk_root).expanduser() / "sdk" / "bin" / DESIGN_EMIT_NAME
    return path.resolve() if path.is_file() else None


def validate_baked_emit(args: argparse.Namespace) -> None:
    """Refuse a baked C++ or SwiftUI emit the native emitter cannot serve."""
    if args.mode != "baked":
        raise CliFailure(
            f"--emit {args.emit} requires --mode baked.",
            status="invalid_arguments", exit_code=EXIT_USAGE,
        )
    if args.source == "illustrator" or args.source_type not in BAKED_EMIT_SOURCES:
        hint = ""
        if args.source_type == "jsx":
            hint = (" A JSX source is not lowered by the baked emitter: its --emit ir-json"
                    " output is a source wrapper, not a DesignIR document.")
        raise CliFailure(
            f"--emit {args.emit} supports --source-type {', '.join(BAKED_EMIT_SOURCES)}.{hint}",
            status="invalid_arguments", exit_code=EXIT_USAGE,
        )
    if args.source_type in BAKED_EMIT_OFFLINE_SOURCES and not args.offline:
        raise CliFailure(
            f"--source-type {args.source_type} is solved in a browser by default, which --emit {args.emit}"
            " does not run. Pass --offline for the bounded static parser (CSS layout and"
            " runtime DOM are not evaluated), or import it to design-ir first.",
            status="invalid_arguments", exit_code=EXIT_USAGE,
        )
    if args.offline and args.source_type not in BAKED_EMIT_OFFLINE_SOURCES:
        raise CliFailure(
            f"--offline applies only to --source-type {', '.join(BAKED_EMIT_OFFLINE_SOURCES)}.",
            status="invalid_arguments", exit_code=EXIT_USAGE,
        )
    is_fig = is_local_fig(args)
    if is_fig and args.frame is None:
        raise CliFailure(
            f"--emit {args.emit} from a local .fig file needs --frame <guid|name>"
            " (list them with `vellum import --outline`); --page narrows a name.",
            status="invalid_fig_frame", exit_code=EXIT_USAGE,
        )
    if not is_fig and args.page is not None:
        raise CliFailure(
            "--page applies only to a local .fig file.",
            status="invalid_arguments", exit_code=EXIT_USAGE,
        )
    if args.strict_fidelity and args.emit != "swiftui":
        raise CliFailure(
            "--strict-fidelity gates only --emit swiftui; the baked C++ lane reports losses without failing.",
            status="invalid_arguments", exit_code=EXIT_USAGE,
        )
    inapplicable = [
        flag for flag, used in (
            ("--file", bool(args.file)), ("--frame", args.frame is not None and not is_fig),
            ("--outline", args.outline),
            ("--manifest", args.manifest is not None), ("--source-out", args.source_out is not None),
            ("--validate-only", args.validate_only), ("--provenance", args.provenance is not None),
            ("--project", args.project is not None), ("--interaction-plan", args.interaction_plan is not None),
        ) if used
    ]
    if inapplicable:
        raise CliFailure(
            f"{', '.join(inapplicable)} do not apply to --emit {args.emit}.",
            status="invalid_arguments", exit_code=EXIT_USAGE,
        )


def require_design_ir_document(source: Path) -> None:
    """Refuse a JSON file that is not a DesignIR, which would bake an empty view."""
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise CliFailure(
            f"{source} is not a DesignIR document: {error}",
            status="invalid_design_ir", exit_code=EXIT_USAGE,
        ) from error
    if not isinstance(document, dict) or not isinstance(document.get("root"), dict):
        wrapper = document.get("schema") if isinstance(document, dict) else None
        detail = f" (it is a {wrapper} document)" if isinstance(wrapper, str) else ""
        raise CliFailure(
            f"{source} is not a DesignIR document: it has no root node{detail}.",
            status="invalid_design_ir", exit_code=EXIT_USAGE,
        )


def is_local_fig(args: argparse.Namespace) -> bool:
    return args.source_type == "fig" or (
        args.source_type == "figma" and Path(args.source).suffix.casefold() == ".fig")


def fig_decoder() -> tuple[str, Path]:
    """The Node runtime and fig_decode.mjs: the installed SDK's, else this checkout's."""
    sdk_root = os.environ.get("VELLUM_SDK_ROOT")
    roots = ([Path(sdk_root).expanduser()] if sdk_root else [])
    script = next((root / "design-ir/src/fig-file/fig_decode.mjs" for root in roots
                   if (root / "design-ir/src/fig-file/fig_decode.mjs").is_file()), None)
    if script is None:
        checkout = Path(__file__).resolve().parents[1] / "packages/vellum-design-ir/src/fig-file/fig_decode.mjs"
        script = checkout if checkout.is_file() else None
    node = next((str(root / "node/bin/node") for root in roots if (root / "node/bin/node").is_file()),
                shutil.which("node"))
    if script is None or node is None:
        raise CliFailure(
            "This SDK does not provide the .fig decoder." if script is None else
            "Decoding a local .fig file needs Node.js 20 or newer on PATH; this SDK carries no Node runtime.",
            status="capability_unavailable", exit_code=EXIT_UNAVAILABLE,
        )
    return node, script


def decode_fig_frame(source: Path, args: argparse.Namespace, scratch: Path) -> Path:
    """Decode one .fig frame into a figma-plugin envelope; returns the envelope path."""
    node, script = fig_decoder()
    command = [node, str(script), "emit", str(source), "--frame", args.frame, "--out", str(scratch)]
    if args.page is not None:
        command.extend(["--page", args.page])
    completed = subprocess.run(command, check=False, text=True, capture_output=True)
    if completed.returncode != 0:
        raise CliFailure(
            f"Cannot decode {source.name}: {completed.stderr.strip()}",
            status="fig_decode_failed",
            exit_code=EXIT_USAGE if completed.returncode == 2 else EXIT_BACKEND,
        )
    return scratch / "scene.vellum.json"


def baked_emit_import(args: argparse.Namespace) -> dict[str, Any]:
    """Lower a design to a baked C++ or SwiftUI view without a project."""
    tool = design_emit_path()
    if tool is None:
        raise CliFailure(
            f"This SDK does not provide 'import --emit {args.emit}'.",
            status="capability_unavailable", exit_code=EXIT_UNAVAILABLE,
        )
    source = Path(args.source).expanduser().resolve()
    if not source.is_file():
        raise CliFailure(
            f"Import source does not exist: {source}",
            status="source_not_found", exit_code=EXIT_PROJECT,
        )
    with tempfile.TemporaryDirectory(prefix="vellum-fig-") as scratch:
        if is_local_fig(args):
            emit_source_type = "figma-plugin"
            emit_input = decode_fig_frame(source, args, Path(scratch))
        else:
            if args.source_type == "design-ir":
                require_design_ir_document(source)
            emit_source_type, emit_input = args.source_type, source
        return run_baked_emitter(args, tool, emit_source_type, emit_input)


def run_baked_emitter(args: argparse.Namespace, tool: Path, source_type: str, source: Path) -> dict[str, Any]:
    command = [str(tool), "--source-type", source_type, "--input", str(source),
               "--emit", args.emit, "--json"]
    if args.output:
        command.extend(["--output", args.output])
    if args.dry_run:
        command.append("--dry-run")
    if args.strict_fidelity:
        command.append("--strict-fidelity")
    try:
        completed = subprocess.run(command, check=False, text=True, capture_output=True)
    except OSError as error:
        raise CliFailure(
            f"The baked emitter could not execute: {error}",
            status="emit_failed", exit_code=EXIT_BACKEND,
        ) from error
    try:
        receipt = json.loads(completed.stdout)
    except json.JSONDecodeError:
        receipt = None
    if not isinstance(receipt, dict):
        raise CliFailure(
            f"The baked emitter returned no result (exit {completed.returncode}): {completed.stderr.strip()}",
            status="emit_failed", exit_code=EXIT_BACKEND,
        )
    diagnostics = [
        {"level": "warning", "code": "fidelity" if line.startswith("fidelity:") else "emitter",
         "message": line}
        for line in completed.stderr.splitlines() if line.strip()
    ]
    code = baked_emit_exit_code(completed.returncode)
    if code == EXIT_USAGE:
        raise CliFailure(str(receipt.get("message")), status=str(receipt.get("status")),
                         exit_code=EXIT_USAGE, diagnostics=diagnostics)
    message = str(receipt.get("message", ""))
    files = receipt.get("files", [])
    if args.dry_run and not args.json and code == 0:
        message = "\n".join(
            f"=== {item.get('role')} ({item.get('path')}) ===\n\n{item.get('content', '')}"
            for item in files
        )
    # A failed emit returns ok=false; main() reports it with the backend exit.
    return result(
        f"import {args.emit}", ok=code == 0,
        status=str(receipt.get("status", "emitted" if code == 0 else "emit_failed")),
        message=message or f"The baked emitter failed (exit {completed.returncode}).",
        data={"files": files, "losses": receipt.get("losses", [])},
        diagnostics=diagnostics,
    )


def baked_emit_exit_code(tool_exit: int) -> int:
    """Map a vellum-design-emit exit status onto the CLI contract.

    The tool exits 0 (written or printed), 1 (input, asset or write failure),
    2 (usage or refused source) or 4 (strict fidelity failed). The CLI's 4 means
    an unavailable capability, so a fidelity failure, like any other failed
    emit, is a backend failure (5); only usage keeps its own status. main()
    applies the 5 to any result that is not ok.
    """
    if tool_exit == 0:
        return 0
    if tool_exit == EXIT_USAGE:
        return EXIT_USAGE
    return EXIT_BACKEND


def standalone_asset_import(args: argparse.Namespace) -> dict[str, Any]:
    from vellum_import_assets import AssetImportError, import_jsx, validate_preconverted_svg

    source = Path(args.source).expanduser()
    try:
        if args.source_type == "preconverted-svg":
            if not args.validate_only:
                raise AssetImportError("preconverted-svg requires --validate-only")
            if not args.manifest:
                raise AssetImportError("preconverted-svg requires --manifest <control-map.json>")
            data = validate_preconverted_svg(source, Path(args.manifest).expanduser())
            return result("import preconverted-svg", ok=True, status="validated",
                          message="validated preconverted SVG + control-map sidecar (no files generated)", data=data)
        if args.validate_only:
            raise AssetImportError("--validate-only is not supported for jsx imports; it would generate files")
        data = import_jsx(
            source, emit=args.emit, mode=args.mode,
            output=Path(args.output).expanduser() if args.output else None,
            source_out=Path(args.source_out).expanduser() if args.source_out else None,
        )
        return result("import jsx", ok=True, status="imported",
                      message=f"Imported JSX ({args.mode}, {args.emit})", data=data)
    except AssetImportError as error:
        raise CliFailure(str(error), status="asset_import_refused", exit_code=EXIT_PROJECT) from error


def invoke_backend(
    command: str, root: Path | None, lock: dict[str, Any], forwarded: list[str]
) -> tuple[dict[str, Any], int]:
    backend = locate_backend()
    if backend is None:
        raise CliFailure(
            f"'{command}' needs the Vellum SDK backend, which is not installed in this extraction milestone.",
            status="capability_unavailable",
            exit_code=EXIT_UNAVAILABLE,
            diagnostics=[{
                "level": "info",
                "code": "backend_missing",
                "message": "Set VELLUM_SDK_ROOT or VELLUM_BACKEND after installing a compatible SDK artifact.",
            }],
        )
    invocation = [
        *([sys.executable] if backend.suffix == ".py" else []), str(backend), command,
        *(["--project", str(root)] if root is not None else []),
        "--json",
        "--framework-version", lock["framework"]["version"],
        "--cli-api", str(CLI_API_VERSION),
        *forwarded,
    ]
    try:
        completed = subprocess.run(invocation, text=True, capture_output=True, check=False)
    except OSError as error:
        raise CliFailure(
            f"Could not execute Vellum backend: {error}",
            status="backend_execution_error",
            exit_code=EXIT_BACKEND,
        ) from error
    try:
        backend_payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise CliFailure(
            f"Backend returned invalid JSON for '{command}'.",
            status="backend_protocol_error",
            exit_code=EXIT_BACKEND,
            diagnostics=[{"level": "error", "code": "invalid_backend_json", "message": completed.stderr.strip() or str(error)}],
        ) from error
    if not isinstance(backend_payload, dict):
        raise CliFailure("Backend response must be a JSON object.", status="backend_protocol_error", exit_code=EXIT_BACKEND)
    backend_diagnostics = backend_payload.get("diagnostics", [])
    if not isinstance(backend_diagnostics, list) or not all(isinstance(item, dict) for item in backend_diagnostics):
        raise CliFailure("Backend diagnostics must be an array of objects.", status="backend_protocol_error", exit_code=EXIT_BACKEND)
    if backend_payload.get("schema") not in {None, "vellum.backend.result.v1"}:
        raise CliFailure("Backend response has an unsupported schema.", status="backend_protocol_error", exit_code=EXIT_BACKEND)
    return backend_payload, completed.returncode


def parser() -> argparse.ArgumentParser:
    root = CliArgumentParser(prog="vellum", description="Build GPU-rendered applications without a browser UI runtime.")
    root.add_argument("--json", action="store_true", help="emit one stable JSON result object")
    root.add_argument("--version", action="version", version=f"vellum {CLI_VERSION}")
    commands = root.add_subparsers(dest="command", required=True)

    create = commands.add_parser("create", help="create a deterministic Vellum project")
    create.add_argument("name")
    create.add_argument("--directory", "-d")
    create.add_argument(
        "--template",
        choices=(*PUBLIC_TEMPLATES, "basic"),
        help=(
            "project shape: blank (default), imported-app (requires --from), "
            "or cpp-component; basic is a compatibility alias"
        ),
    )
    create.add_argument(
        "--from", dest="import_source", nargs=2, metavar=("SOURCE_TYPE", "SOURCE"),
        choices=None,
        help="create from an initial source: --from figma/design-ir/html/claude-design/fig FILE",
    )
    create.add_argument("--as", dest="source_key", default="main", help="permanent source key for --from")
    create.add_argument("--interaction-plan", help="bounded browser interaction plan for an HTML import")
    create.add_argument("--no-verify", action="store_true", help="scaffold without installed native build/test proof")
    create.add_argument("--run", action="store_true", help="launch after the default build/test proof")

    doctor_parser = commands.add_parser("doctor", help="inspect authoring and SDK prerequisites")
    doctor_parser.add_argument("--fix", action="store_true", help="create safe project-local cache/state directories")
    doctor_parser.add_argument("--project")
    doctor_parser.add_argument(
        "--require-target", choices=["macos", "web"],
        help="fail unless the installed SDK provides the complete requested application lane",
    )

    rmlui = commands.add_parser("rmlui", help="inspect the RmlUi integration")
    rmlui_actions = rmlui.add_subparsers(dest="rmlui_command", required=True)
    rmlui_actions.add_parser("renderers", help="list supported RmlUi renderers")

    dev = commands.add_parser("dev", help="watch portable app sources and reload a native or web app")
    dev.add_argument("--project")
    dev.add_argument("--target", choices=["macos", "web"], default="macos")
    dev.add_argument("--transcript", help="write the versioned JSONL dev-loop transcript here")
    dev.add_argument("--poll-interval", type=float, default=0.2, help=argparse.SUPPRESS)
    dev.add_argument("--debounce", type=float, default=0.1, help=argparse.SUPPRESS)
    dev.add_argument("--port", type=int, default=0, help="web dev-server port; 0 chooses a free port")
    dev.add_argument("--no-open", action="store_true", help="do not open the browser for a web session")
    dev.add_argument(
        "--test-mode", action="store_true",
        help="verify each rebuild through the finite no-window runtime adapter",
    )
    dev.add_argument(
        "--max-reloads", type=int,
        help="stop after this many successful reloads (required in test mode)",
    )
    dev.add_argument(
        "--timeout", type=float,
        help="stop with an error after this many seconds (required in test mode)",
    )

    design = commands.add_parser(
        "design",
        help="inspect imported design output without modifying the project",
    )
    design_actions = design.add_subparsers(dest="design_command", required=True)
    for name in ("check", "diff"):
        action = design_actions.add_parser(
            name,
            help=(
                "fail when generated design differs from deterministic regeneration"
                if name == "check"
                else "report deterministic generated-design differences"
            ),
        )
        action.add_argument("--project")
        action.add_argument("--as", dest="source_key", default="main")
    for name, summary in DESIGN_TOOL_VERBS.items():
        action = design_actions.add_parser(name, help=summary, add_help=False)
        action.add_argument("tool_arguments", nargs=argparse.REMAINDER)

    ui = commands.add_parser(
        "ui",
        help="build, check, or lint a deterministic owned UI source snapshot",
        description=(
            "build: emit source files and ui-build-manifest.json; "
            "check: verify source and output bytes against the manifest; "
            "lint: check semantic source and a captured corpus"
        ),
    )
    ui.add_argument(
        "ui_arguments", nargs=argparse.REMAINDER,
        help="build|check|lint [--source DIR] [--out DIR] [--manifest FILE] [--enforce-size]",
    )

    compare = commands.add_parser(
        "compare", help="compare two PNG captures with deterministic pixel metrics",
    )
    compare.add_argument("reference")
    compare.add_argument("actual")
    compare.add_argument("--diff", help="write a deterministic diff PNG")
    compare.add_argument("--threshold", type=int, default=0)
    compare.add_argument("--crop-x", type=int)
    compare.add_argument("--crop-y", type=int)
    compare.add_argument("--crop-width", type=int)
    compare.add_argument("--crop-height", type=int)

    diagnose = commands.add_parser(
        "diagnose-gpu", help="probe the GPU adapter and verify it renders real pixels",
    )
    diagnose.add_argument("--probe", help="adapter probe executable (default: $VELLUM_GPU_ADAPTER_PROBE or the SDK's)")
    diagnose.add_argument("--simulate-empty-adapter", action="store_true",
                          help="negative control: drop the adapter name, which must fail")
    diagnose.add_argument("--timeout", type=float, default=HOST_TIMEOUT_SECONDS)

    screenshot = commands.add_parser(
        "screenshot", help="render a bundle offscreen to a PNG through the app host (no window)",
    )
    screenshot.add_argument("--bundle", required=True)
    screenshot.add_argument("--output", required=True, metavar="PNG")
    screenshot.add_argument("--scale", type=int, choices=(1, 2), default=1)
    screenshot.add_argument("--dump-tree", metavar="JSON", help="also write the rendered node tree")
    screenshot.add_argument("--timeout", type=float, default=HOST_TIMEOUT_SECONDS)

    backend_specs = {
        "import": [
            ("source", {"nargs": "*"}),
            ("--file", {"action": "append", "help": "add an ordered Figma plugin JSON export"}),
            ("--detect-only", {"action": "store_true", "help": "report the detected source without importing"}),
            ("--report-new-format", {"action": "store_true", "help": "print a draft detection entry for an unrecognized export"}),
            ("--compat", {"help": "detection manifest for --detect-only"}),
            ("--fail-on-unbound-buttons", {"action": "store_true",
                "help": "refuse a browser import with button targets lacking resolved press bindings"}),
            ("--fail-on-unbound-interactions", {"action": "store_true",
                "help": "refuse a browser import with authored gestures lacking resolved native bindings"}),
            ("--source-type", {"choices": ["fig", "figma", "figma-plugin", "design-ir", "html", "claude-design", "pencil", "designmd", "v0", "stitch", "jsx", "preconverted-svg"]}),
            ("--as", {"dest": "source_key", "default": "main"}),
            ("--interaction-plan", {}),
            ("--fail-on-unresolved-svg", {"action": "store_true",
                "help": "refuse a browser import with unresolved SVG paint, filters or label order"}),
            ("--frame", {"help": "select a Figma frame by GUID or name"}),
            ("--outline", {"action": "store_true", "help": "list pages and frames in a local .fig file"}),
            ("--out", {"dest": "output", "metavar": "SVG"}),
            ("--provenance", {}),
            ("--manifest", {"help": "control-map sidecar for preconverted SVG"}),
            ("--validate-only", {"action": "store_true", "help": "validate an import without generating files"}),
            ("--emit", {"choices": ["js", "ir-json", "materialized-runtime", *BAKED_EMITS], "default": "js"}),
            ("--dry-run", {"action": "store_true", "help": "print a baked emit instead of writing it"}),
            ("--offline", {"action": "store_true", "help": "run an HTML export through the static parser for a baked emit"}),
            ("--strict-fidelity", {"action": "store_true", "help": "fail a baked SwiftUI emit that reports fidelity losses"}),
            ("--mode", {"choices": ["live", "baked"], "default": "live"}),
            ("--source-out", {"help": "output directory for materialized runtime source"}),
            ("--page", {"help": "Figma page name for frame lookup, or Illustrator page number"}),
            ("--timeout", {"type": int, "default": 60}),
        ],
        "reimport": [
            ("--source", {"required": True}),
            ("--file", {"action": "append", "help": "add an ordered Figma plugin JSON export"}),
            ("--as", {"dest": "source_key", "default": "main"}),
            ("--interaction-plan", {}),
            ("--fail-on-unbound-buttons", {"action": "store_true",
                "help": "refuse a browser import with button targets lacking resolved press bindings"}),
            ("--fail-on-unbound-interactions", {"action": "store_true",
                "help": "refuse a browser import with authored gestures lacking resolved native bindings"}),
            ("--fail-on-unresolved-svg", {"action": "store_true",
                "help": "refuse a browser import with unresolved SVG paint, filters or label order"}),
        ],
        "build": [("--target", {"default": "macos"})],
        "run": [
            ("--target", {"default": "macos"}),
            ("--no-build", {"action": "store_true"}),
            ("--self-test", {"action": "store_true"}),
            ("--no-window", {"action": "store_true"}),
        ],
        "test": [
            ("--scenario", {}), ("--interaction-plan", {}),
            ("--target", {"default": "macos"}),
        ],
        "capture": [
            ("--scenario", {}), ("--matrix", {}), ("--montage", {"action": "store_true"}),
            ("--interaction-plan", {}),
            ("--output", {}), ("--target", {"default": "macos"}),
        ],
        "package": [("--target", {"default": "macos"}), ("--output", {})],
    }
    for name, arguments in backend_specs.items():
        command = commands.add_parser(name, help=f"{name} through the installed Vellum SDK backend")
        command.add_argument("--project")
        for argument, options in arguments:
            command.add_argument(argument, **options)
    return root


UI_ACTIONS = ("build", "check", "lint")
DESIGN_TOOL_NAME = "vellum-design-tool.exe" if os.name == "nt" else "vellum-design-tool"
DESIGN_TOOL_VERBS = {
    "md-lint": "lint a DESIGN.md file",
    "md-diff": "diff the tokens of two DESIGN.md files",
    "compile": "compile the design manifest and binding prompt",
    "lint-adherence": "lint UI JS against the design contract",
    "record": "maintain the project design ledger",
    "gallery": "inventory @dsCard-tagged sources",
    "handoff": "read a design project's handoff contract",
    "variants": "collapse variant names into a component contract",
    "tweak": "read or update an artifact's EDITMODE parameters",
    "export-tokens": "export a theme as design tokens",
    "scene": "draw a DesignIR document to a PNG",
}


def design_tool_path() -> Path | None:
    """The native design tool: $VELLUM_DESIGN_TOOL, else the installed SDK's."""
    explicit = os.environ.get("VELLUM_DESIGN_TOOL")
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None
    sdk_root = os.environ.get("VELLUM_SDK_ROOT")
    if not sdk_root:
        return None
    path = Path(sdk_root).expanduser() / "sdk" / "bin" / DESIGN_TOOL_NAME
    return path if path.is_file() else None


def design_tool_command(verb: str, arguments: list[str], *, global_json: bool = False) -> int:
    """Run one offline design verb in the native tool and return its exit code.

    Arguments pass through unchanged: native --json can select artifacts
    rather than the output format. Global --json captures every verb's streams
    in one CLI result object without changing those native options.
    """
    tool = design_tool_path()
    if tool is None:
        emit(result(
            "design", ok=False, status="capability_unavailable",
            message=f"This SDK does not provide 'design {verb}'.",
        ), json_output="--json" in arguments or global_json)
        return EXIT_UNAVAILABLE
    try:
        completed = subprocess.run([str(tool), verb, *arguments], check=False,
                                   capture_output=global_json, text=True, encoding="utf-8",
                                   errors="replace")
        if not global_json:
            return completed.returncode
        ok = completed.returncode == 0
        emit(result(
            f"design {verb}", ok=ok, status="ok" if ok else "backend_failed",
            message=f"design {verb} completed." if ok else f"design {verb} failed.",
            data={"stdout": completed.stdout, "stderr": completed.stderr,
                  "exit_code": completed.returncode},
        ), json_output=True)
        return completed.returncode
    except OSError as error:
        emit(result(
            "design", ok=False, status="capability_unavailable",
            message=f"Cannot run the design tool for 'design {verb}': {error}.",
        ), json_output="--json" in arguments or global_json)
        return EXIT_UNAVAILABLE


def ui_command(arguments: list[str], *, json_output: bool) -> int:
    """Run the owned UI source snapshot tool and return its exit code.

    The tool prints its own receipt. With --json the receipt becomes the
    data of one CLI result object, so callers parse one schema.
    """
    if not arguments or arguments[0] not in UI_ACTIONS:
        raise CliFailure(
            "ui requires one of: " + ", ".join(UI_ACTIONS) + ".",
            status="invalid_arguments", exit_code=EXIT_USAGE,
        )
    try:
        import vellum_ui_build
    except ImportError as error:
        raise CliFailure(
            "This SDK does not provide the UI source snapshot tool.",
            status="capability_unavailable", exit_code=EXIT_UNAVAILABLE,
        ) from error
    if not json_output:
        try:
            return vellum_ui_build.main(arguments)
        except SystemExit as error:
            return error.code if isinstance(error.code, int) else EXIT_USAGE
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = vellum_ui_build.main([*arguments, "--json"])
        except SystemExit as error:
            code = error.code if isinstance(error.code, int) else EXIT_USAGE
    try:
        receipt = json.loads(stdout.getvalue())
    except json.JSONDecodeError:
        receipt = None
    action = arguments[0]
    message = stderr.getvalue().strip() or f"ui {action} completed."
    emit(result(
        "ui", ok=code == 0,
        status=f"ui_{action}_ok" if code == 0 else f"ui_{action}_failed",
        message=message, data=receipt if isinstance(receipt, dict) else None,
    ), json_output=True)
    return code


def forwarded_arguments(args: argparse.Namespace) -> list[str]:
    ignored = {"json", "command", "project"}
    if args.command == "import":
        ignored.update({"output", "provenance", "timeout", "illustrator_input", "manifest",
                        "validate_only", "emit", "mode", "source_out", "dry_run",
                        "strict_fidelity", "offline", "detect_only", "report_new_format", "compat"})
    forwarded: list[str] = []
    for key, value in vars(args).items():
        if key in ignored or value is None or value is False:
            continue
        option = "--" + key.replace("_", "-")
        if isinstance(value, bool):
            forwarded.append(option)
        elif key == "file":
            for path in value:
                forwarded.extend([option, path])
        elif key == "source" and args.command == "import":
            forwarded.append(str(value))
        else:
            forwarded.extend([option, str(value)])
    return forwarded


GPU_PROBE_NAME = "vellum-gpu-adapter-probe.exe" if os.name == "nt" else "vellum-gpu-adapter-probe"
GPU_PROBE_SCHEMA = "pulp.gpu-adapter-probe.v1"
GPU_PROBE_EXIT = {"pass": 0, "fail": 1, "unavailable": 2}
GPU_PROBE_BOOLS = ("available", "native_surface", "fallback")
GPU_PROBE_STRINGS = ("renderer", "backend", "adapter", "texture_format")
APP_HOST_NAME = "vellum-app-host.exe" if os.name == "nt" else "vellum-app-host"
HOST_TIMEOUT_SECONDS = 60.0


def executable_file(path: Path) -> Path | None:
    return path.resolve() if path.is_file() and os.access(path, os.X_OK) else None


def gpu_probe_path(explicit: str | None) -> Path | None:
    """--probe, else $VELLUM_GPU_ADAPTER_PROBE, else the installed SDK's. Never PATH."""
    named = explicit or os.environ.get("VELLUM_GPU_ADAPTER_PROBE")
    if named:
        return executable_file(Path(named).expanduser())
    sdk_root = os.environ.get("VELLUM_SDK_ROOT")
    # The SDK installs it beside the app host, in sdk/bin.
    return executable_file(Path(sdk_root).expanduser() / "sdk" / "bin" / GPU_PROBE_NAME) if sdk_root else None


def app_host_path() -> Path | None:
    """$VELLUM_APP_HOST, else the installed SDK's app host. Never PATH."""
    named = os.environ.get("VELLUM_APP_HOST")
    if named:
        return executable_file(Path(named).expanduser())
    sdk_root = os.environ.get("VELLUM_SDK_ROOT")
    return executable_file(Path(sdk_root).expanduser() / "sdk" / "bin" / APP_HOST_NAME) if sdk_root else None


def parse_gpu_probe_report(stdout: str) -> dict[str, Any]:
    """The probe prints one JSON line; every field the verdict rests on must be present."""
    lines = [line for line in stdout.splitlines() if line.strip()]
    try:
        report = json.loads(lines[-1])
    except (IndexError, json.JSONDecodeError) as error:
        raise ValueError("probe did not print a JSON report") from error
    evidence = report.get("evidence") if isinstance(report, dict) else None
    if (
        not isinstance(report, dict) or report.get("schema") != GPU_PROBE_SCHEMA
        or not isinstance(report.get("verdict"), str) or report["verdict"] not in GPU_PROBE_EXIT
        or not isinstance(report.get("reason"), str) or not isinstance(evidence, dict)
        or any(not isinstance(evidence.get(key), bool) for key in GPU_PROBE_BOOLS)
        or any(not isinstance(evidence.get(key), str) for key in GPU_PROBE_STRINGS)
        or any(isinstance(report.get(key), bool) or not isinstance(report.get(key), int)
               for key in ("swatches_checked", "swatches_mismatched"))
    ):
        raise ValueError("probe report is missing or mistypes a required field")
    return report


def diagnose_gpu_command(args: argparse.Namespace) -> dict[str, Any]:
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise CliFailure("--timeout must be positive.", status="invalid_arguments", exit_code=EXIT_USAGE)
    probe = gpu_probe_path(args.probe)
    if probe is None:
        return result("diagnose-gpu", ok=False, status="capability_unavailable",
                      message="This SDK does not provide a GPU adapter probe.")
    command = [str(probe), *(["--simulate-empty-adapter"] if args.simulate_empty_adapter else [])]
    try:
        completed = subprocess.run(command, check=False, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=args.timeout)
    except subprocess.TimeoutExpired:
        return result("diagnose-gpu", ok=False, status="backend_timeout",
                      message=f"GPU adapter probe exceeded {args.timeout:g} seconds.")
    except OSError as error:
        return result("diagnose-gpu", ok=False, status="backend_execution_error",
                      message=f"Could not execute GPU adapter probe: {error}")
    stderr = completed.stderr.strip()

    def probe_failure(why: str) -> dict[str, Any]:
        return result("diagnose-gpu", ok=False, status="invalid_probe_output", message=why,
                      data={"probe": str(probe), "exit_code": completed.returncode, "stderr": stderr})

    try:
        report = parse_gpu_probe_report(completed.stdout)
    except ValueError as error:
        return probe_failure(f"GPU adapter probe output rejected: {error}.")
    verdict = report["verdict"]
    if completed.returncode != GPU_PROBE_EXIT[verdict]:
        return probe_failure(
            f"GPU adapter probe verdict '{verdict}' disagrees with its exit code {completed.returncode}.")
    evidence = report["evidence"]
    reason = report["reason"]
    if verdict == "pass":
        # A pass is believed only when the evidence itself supports it.
        if not evidence["available"] or evidence["fallback"]:
            reason = "software-fallback" if evidence["fallback"] else "gpu-unavailable"
        elif not evidence["adapter"]:
            reason = "empty-adapter"
        elif not evidence["renderer"] or not evidence["backend"]:
            reason = "empty-renderer"
        elif report["swatches_checked"] < 1 or report["swatches_mismatched"] != 0:
            reason = "oracle-mismatch"
        elif args.simulate_empty_adapter:
            # The control forces an empty adapter; a pass that still names one ignored the flag.
            reason = "negative-control-ignored"
        else:
            reason = ""
        if reason:
            verdict = "fail"
    data = {"probe": str(probe), "verdict": verdict, "reason": reason or report["reason"],
            "evidence": evidence, "swatches_checked": report["swatches_checked"],
            "swatches_mismatched": report["swatches_mismatched"]}
    if verdict == "pass":
        return result("diagnose-gpu", ok=True, status="ok",
                      message=f"GPU adapter '{evidence['adapter']}' rendered the probe scene.", data=data)
    diagnostics = [{"level": "error", "message": f"GPU probe {verdict}: {data['reason']}"}]
    if stderr:
        diagnostics.append({"level": "info", "message": stderr})
    if verdict == "unavailable":
        return result("diagnose-gpu", ok=False, status="capability_unavailable",
                      message="No GPU adapter is available to the probe.", data=data, diagnostics=diagnostics)
    return result("diagnose-gpu", ok=False, status="gpu_probe_failed",
                  message=f"GPU adapter probe failed: {data['reason']}.", data=data, diagnostics=diagnostics)


def screenshot_command(args: argparse.Namespace) -> dict[str, Any]:
    """Render a bundle offscreen through the app host (always --no-window) to a PNG."""
    bundle = Path(args.bundle).expanduser().resolve()
    output = Path(args.output).expanduser().resolve()
    if not bundle.exists():
        raise CliFailure(f"Bundle does not exist: {bundle}", status="invalid_arguments", exit_code=EXIT_USAGE)
    if output.suffix.lower() != ".png":
        raise CliFailure("--output must end in .png.", status="invalid_arguments", exit_code=EXIT_USAGE)
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise CliFailure("--timeout must be positive.", status="invalid_arguments", exit_code=EXIT_USAGE)
    if args.dump_tree and Path(args.dump_tree).expanduser().resolve() == output:
        raise CliFailure("--dump-tree must not be the same file as --output.",
                         status="invalid_arguments", exit_code=EXIT_USAGE)
    host = app_host_path()
    if host is None:
        return result("screenshot", ok=False, status="capability_unavailable",
                      message="This SDK does not provide 'vellum-app-host'.")
    output.parent.mkdir(parents=True, exist_ok=True)
    # The host writes into scratch, so a stale file at --output can never pass for a capture.
    with tempfile.TemporaryDirectory(prefix="vellum-screenshot-") as scratch:
        frame = Path(scratch) / "frame.png"
        command = [str(host), "--bundle", str(bundle), "--no-window",
                   "--capture-scale", str(args.scale), "--capture", str(frame)]
        tree = Path(scratch) / "tree.json"
        if args.dump_tree:
            command += ["--dump-tree", str(tree)]
        try:
            completed = subprocess.run(command, check=False, capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=args.timeout)
        except subprocess.TimeoutExpired:
            return result("screenshot", ok=False, status="backend_timeout",
                          message=f"App host exceeded {args.timeout:g} seconds.")
        except OSError as error:
            return result("screenshot", ok=False, status="backend_execution_error",
                          message=f"Could not execute app host: {error}")
        if completed.returncode != 0:
            return result("screenshot", ok=False, status="capture_failed",
                          message="App host refused the capture.",
                          data={"exit_code": completed.returncode, "stderr": completed.stderr},
                          diagnostics=[{"level": "error", "message": completed.stderr.strip() or "no diagnostics"}])
        try:
            image = read_png(frame)
        except (OSError, PngError) as error:
            return result("screenshot", ok=False, status="capture_failed",
                          message=f"App host did not produce a supported PNG: {error}")
        if args.dump_tree and not tree.is_file():
            return result("screenshot", ok=False, status="capture_failed",
                          message="App host did not write the requested tree dump.")
        encoded = frame.read_bytes()
        shutil.copyfile(frame, output)
        tree_path = None
        if args.dump_tree:
            tree_path = Path(args.dump_tree).expanduser().resolve()
            tree_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(tree, tree_path)
    return result("screenshot", ok=True, status="captured", message=f"Captured {output}", data={
        "output": str(output), "bytes": len(encoded), "width": image.width, "height": image.height,
        "scale": args.scale, "sha256": hashlib.sha256(encoded).hexdigest(), "bundle": str(bundle),
        "tree": str(tree_path) if tree_path else None,
    })


DESIGN_DEBUG_NAME = "vellum-design-debug.exe" if os.name == "nt" else "vellum-design-debug"


def design_debug_path() -> Path | None:
    """The native design-debug runner: $VELLUM_DESIGN_DEBUG, else the installed SDK's."""
    explicit = os.environ.get("VELLUM_DESIGN_DEBUG")
    if explicit:
        path = Path(explicit).expanduser()
    else:
        sdk_root = os.environ.get("VELLUM_SDK_ROOT")
        if not sdk_root:
            return None
        path = Path(sdk_root).expanduser() / "bin" / DESIGN_DEBUG_NAME
    return path.resolve() if path.is_file() and os.access(path, os.X_OK) else None


def design_debug_command(arguments: list[str], *, json_output: bool) -> int:
    """Forward native arguments and wrap captured output when JSON is requested."""
    tool = design_debug_path()
    if tool is None:
        emit(result(
            "design-debug", ok=False, status="capability_unavailable",
            message="This SDK does not provide 'design-debug'.",
        ), json_output=json_output)
        return EXIT_UNAVAILABLE
    try:
        completed = subprocess.run(
            [str(tool), *arguments], check=False, capture_output=json_output,
            text=True, encoding="utf-8", errors="replace",
        )
    except OSError as error:
        emit(result(
            "design-debug", ok=False, status="backend_execution_error",
            message=f"Could not execute design-debug runner: {error}",
        ), json_output=json_output)
        return EXIT_BACKEND
    if not json_output:
        return completed.returncode
    ok = completed.returncode == 0
    emit(result(
        "design-debug", ok=ok, status="ok" if ok else "backend_failed",
        message="Design-debug completed." if ok else "Design-debug runner failed.",
        data={"stdout": completed.stdout, "stderr": completed.stderr,
              "exit_code": completed.returncode},
    ), json_output=True)
    return 0 if ok else EXIT_BACKEND


def main(argv: Iterable[str] | None = None) -> int:
    raw = list(argv if argv is not None else sys.argv[1:])
    if len(raw) >= 2 and raw[0] == "design" and raw[1] in DESIGN_TOOL_VERBS:
        return design_tool_command(raw[1], raw[2:])
    if len(raw) >= 3 and raw[:2] == ["--json", "design"] and raw[2] in DESIGN_TOOL_VERBS:
        return design_tool_command(raw[2], raw[3:], global_json=True)
    if raw[:1] == ["design-debug"]:
        return design_debug_command(raw[1:], json_output=False)
    if raw[:2] == ["--json", "design-debug"]:
        return design_debug_command(raw[2:], json_output=True)
    json_output = "--json" in raw
    if json_output:
        raw.remove("--json")
        raw.insert(0, "--json")
    command = next((item for item in raw if not item.startswith("-")), "unknown")
    try:
        args = parser().parse_args(raw)
        if args.command == "import" and isinstance(args.source, list):
            if len(args.source) == 2 and args.source[0] == "illustrator":
                args.source, args.illustrator_input = args.source
            elif len(args.source) == 2 and args.source[0] in IMPORT_SHORTHAND_SOURCES:
                args.source_type, args.source = args.source
            elif len(args.source) == 1:
                args.source = args.source[0]
            elif not args.source and args.file and args.source_type == "figma-plugin":
                args.source, *args.file = args.file
            else:
                raise CliFailure(
                    "import accepts a source path or a source name followed by its file.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
        if args.command == "import":
            if args.source_type is None:
                suffix = Path(args.source).suffix.casefold()
                args.source_type = "html" if suffix in {".html", ".htm"} else "figma"
            detecting = args.detect_only or args.report_new_format
            if args.compat is not None and not detecting:
                raise CliFailure(
                    "--compat applies only to --detect-only or --report-new-format.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            if detecting:
                detection_forbidden = {
                    "--as", "--emit", "--file", "--frame", "--interaction-plan",
                    "--fail-on-unbound-buttons", "--fail-on-unbound-interactions", "--fail-on-unresolved-svg",
                    "--manifest", "--mode", "--out", "--output", "--page",
                    "--project", "--provenance", "--source-out", "--source-type",
                    "--strict-fidelity", "--timeout", "--validate-only", "--dry-run",
                }
                explicit_forbidden = [
                    token for token in raw
                    if token in detection_forbidden or any(
                        token.startswith(option + "=") for option in detection_forbidden
                    )
                ]
                if (not isinstance(args.source, str) or args.file or args.frame
                        or args.outline or args.page is not None or explicit_forbidden
                        or args.project is not None):
                    raise CliFailure(
                        "--detect-only takes one file or directory and no import options.",
                        status="invalid_arguments", exit_code=EXIT_USAGE,
                    )
            elif (args.fail_on_unbound_buttons or args.fail_on_unbound_interactions or
                  args.fail_on_unresolved_svg) and (
                    args.source_type not in {"html", "claude-design"} or args.emit != "js"):
                raise CliFailure(
                    "Strict browser checks require a browser HTML import.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            elif args.emit not in BAKED_EMITS and (args.dry_run or args.strict_fidelity):
                raise CliFailure(
                    "--dry-run and --strict-fidelity apply only to --emit cpp or swiftui.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            elif args.offline and args.emit not in BAKED_EMITS:
                raise CliFailure(
                    "--offline applies only to --emit cpp or swiftui.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            elif args.emit in BAKED_EMITS:
                validate_baked_emit(args)
            elif args.source_type in {"jsx", "preconverted-svg"}:
                if args.source_type == "preconverted-svg" and args.validate_only is False:
                    raise CliFailure(
                        "preconverted-svg requires --validate-only",
                        status="invalid_arguments", exit_code=EXIT_USAGE,
                    )
                inapplicable = [
                    flag for flag, used in (
                        ("--manifest", args.source_type == "jsx" and args.manifest is not None),
                        ("--out", args.source_type == "preconverted-svg" and args.output is not None),
                        ("--source-out", args.source_type == "preconverted-svg" and args.source_out is not None),
                        ("--emit", args.source_type == "preconverted-svg" and args.emit != "js"),
                        ("--mode", args.source_type == "preconverted-svg" and args.mode != "live"),
                    ) if used
                ]
                if inapplicable:
                    raise CliFailure(
                        f"{', '.join(inapplicable)} do not apply to --source-type {args.source_type}.",
                        status="invalid_arguments", exit_code=EXIT_USAGE,
                    )
            else:
                standalone_only = [
                    flag for flag, used in (
                        ("--validate-only", args.validate_only),
                        ("--manifest", args.manifest is not None),
                        ("--source-out", args.source_out is not None),
                        ("--emit", args.emit != "js"),
                        ("--mode", args.mode != "live"),
                    ) if used
                ]
                if standalone_only:
                    raise CliFailure(
                        f"{', '.join(standalone_only)} apply only to --source-type jsx or preconverted-svg.",
                        status="invalid_arguments", exit_code=EXIT_USAGE,
                    )

            is_illustrator = args.source == "illustrator" and (
                hasattr(args, "illustrator_input") or args.source_type not in {"pencil", "designmd", "v0", "stitch"}
            )
            is_fig = args.source_type == "fig" or (
                args.source_type == "figma" and Path(args.source).suffix.lower() == ".fig"
            )
            if args.file and (args.source_type != "figma-plugin" or is_illustrator):
                raise CliFailure(
                    "--file requires --source-type figma-plugin.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            is_plugin = args.source_type in {"figma", "figma-plugin"}
            is_standalone_asset = args.source_type in {"jsx", "preconverted-svg"}
            if args.frame is not None and (is_illustrator or (not is_standalone_asset and not (is_fig or is_plugin))):
                raise CliFailure(
                    "--frame requires a local Figma .fig file or plugin envelope.",
                    status="invalid_fig_frame", exit_code=EXIT_USAGE,
                )
            if args.outline and (not is_fig or is_illustrator or
                                 args.frame is not None or args.page is not None):
                raise CliFailure(
                    "--outline requires a local Figma .fig source and takes no frame or page selector.",
                    status="invalid_fig_outline", exit_code=EXIT_USAGE,
                )
            if args.page is not None and not is_illustrator and not is_standalone_asset and (not is_fig or args.frame is None):
                raise CliFailure(
                    "--page requires a local Figma .fig frame selector or an Illustrator input.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
        if args.command == "ui":
            return ui_command(list(args.ui_arguments), json_output=args.json)
        if args.command == "create":
            payload = create_project(args)
        elif args.command == "doctor":
            payload = doctor(args)
        elif args.command == "rmlui":
            payload = rmlui_renderers_command()
        elif args.command == "dev":
            if args.poll_interval <= 0 or args.debounce < 0:
                raise CliFailure(
                    "dev polling values must be positive.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            if args.max_reloads is not None and args.max_reloads < 1:
                raise CliFailure(
                    "--max-reloads must be at least 1.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            if args.timeout is not None and args.timeout <= 0:
                raise CliFailure(
                    "--timeout must be positive.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            if not 0 <= args.port <= 65535:
                raise CliFailure(
                    "--port must be between 0 and 65535.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            if args.test_mode and (args.max_reloads is None or args.timeout is None):
                raise CliFailure(
                    "--test-mode requires bounded --max-reloads and --timeout.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            payload = dev_project(args)
        elif args.command == "design":
            payload = design_command(args)
        elif args.command == "compare":
            payload = compare_command(args)
        elif args.command == "diagnose-gpu":
            payload = diagnose_gpu_command(args)
        elif args.command == "screenshot":
            payload = screenshot_command(args)
        elif args.command == "import" and (args.detect_only or args.report_new_format):
            payload = detect_command(args)
        elif args.command == "import" and args.emit in BAKED_EMITS:
            payload = baked_emit_import(args)
        elif args.command == "import" and args.source_type in {"jsx", "preconverted-svg"}:
            payload = standalone_asset_import(args)
        elif args.command == "import" and is_illustrator:
            payload = illustrator_command(args)
        elif args.command == "import" and args.outline:
            sdk = load_sdk_metadata()
            if args.project:
                root, lock = load_project(args.project)
                validate_project_sdk(lock, sdk)
            else:
                root = None
                lock = {"framework": {"version": sdk[1]["framework_version"] if sdk else FRAMEWORK_VERSION}}
            backend, return_code = invoke_backend("import", root, lock, forwarded_arguments(args))
            payload = result(
                "import", ok=return_code == 0 and bool(backend.get("ok")),
                status=str(backend.get("status", "backend_failed")),
                message=str(backend.get("message", "Backend completed import outline.")),
                data=backend.get("data"), diagnostics=backend.get("diagnostics"),
            )
        else:
            if args.command == "import" and not args.source:
                raise CliFailure(
                    "import requires a source path.",
                    status="invalid_arguments", exit_code=EXIT_USAGE,
                )
            payload = backend_command(args, forwarded_arguments(args))
        emit(payload, json_output=args.json)
        if payload["ok"]:
            return 0
        if payload["status"] == "capability_unavailable":
            return EXIT_UNAVAILABLE
        if payload["status"] == "no_detected_source":
            return EXIT_PROJECT
        return EXIT_PROJECT if args.command == "doctor" else EXIT_BACKEND
    except CliFailure as error:
        emit(result(command, ok=False, status=error.status, message=str(error), diagnostics=error.diagnostics), json_output=json_output)
        return error.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
