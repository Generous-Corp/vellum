#!/usr/bin/env python3
"""Installed exact-pin static web application backend for Vellum projects."""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import html
from html.parser import HTMLParser
import io
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from typing import Any, Iterable, Iterator, Mapping
from urllib.parse import parse_qs, quote, unquote_to_bytes

from vellum_dev import build_input_digest, staleness, write_source_digest
from vellum_manifest import (
    LOCK_NAME, LOCK_SCHEMA, ManifestError, imported_materialized_design,
    load_app_manifest, load_components_manifest,
)
from vellum_scenario import (
    ScenarioValidationError,
    unproven_commands,
    validate_scenario_document as validate_shared_scenario_document,
)
from vellum_cdp import CdpAdmission
from vellum_cdp_client import CAPTURE_STYLE_NAMES, CdpClient, CdpClientError
from vellum_interaction import InteractionPlanError, validate_interaction_plan
from vellum_browser import (
    BrowserProvenanceError, browser_version, configured_provenance, headless_mode_arguments,
    prefer_headless_shell,
)


RESULT_SCHEMA = "vellum.backend.result.v1"
SUPPORTED_TARGET = "web"
WEB_COMMANDS = {"build", "run", "test", "capture", "package"}
PRIVATE_VELLUM_INCLUDE = re.compile(
    r'^\s*#\s*include\s*[<"](vellum/[^>"]+)[>"]', re.MULTILINE,
)
DATA_URL_RE = re.compile(r"data:[^)\s\"'<>]+,[^)\s\"'<>]+", re.IGNORECASE)
DATA_URL_MIME_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/"
    r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
)
DATA_URL_EXTENSIONS = {
    "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
    "image/svg+xml": "svg", "image/webp": "webp", "font/ttf": "ttf",
    "font/otf": "otf",
}
MAX_CAPTURE_NODES = 8192
MAX_CAPTURE_ASSETS = 128
MAX_CAPTURE_ASSET_BYTES = 8 * 1024 * 1024
MAX_CAPTURE_ATTRIBUTE_BYTES = 64 * 1024
MAX_CAPTURE_GRADIENTS = 8
# The complete computed row stays in the snapshot. Only nondefault mask
# geometry and text transforms affect the imported node.
_CAPTURE_DEFAULT_STYLES = {
    "mask": "none", "clip-path": "none", "transform": "none",
    "rotate": "none", "scale": "none", "zoom": "1", "text-transform": "none",
    "text-align": "start", "align-items": "normal", "justify-content": "normal",
    "justify-items": "normal", "flex-direction": "row", "white-space": "normal",
    "padding-left": "0px", "padding-right": "0px",
}



class BackendFailure(RuntimeError):
    def __init__(self, message: str, *, status: str = "backend_error", exit_code: int = 1):
        super().__init__(message)
        self.status = status
        self.exit_code = exit_code


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise BackendFailure(message, status="invalid_arguments", exit_code=2)


def result(command: str, *, ok: bool, status: str, message: str,
           data: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"schema": RESULT_SCHEMA, "command": command, "ok": ok, "status": status,
            "message": message, "data": data or {}, "diagnostics": []}


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def load_json(path: Path, schema: str, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise BackendFailure(f"Cannot read {label} at {path}: {error}", status=f"invalid_{label}") from error
    if not isinstance(value, dict) or value.get("schema") != schema:
        raise BackendFailure(f"Unsupported {label} schema at {path}", status=f"invalid_{label}")
    return value


def safe_relative(project: Path, value: object, label: str) -> Path:
    if not isinstance(value, str) or not value or "\0" in value:
        raise BackendFailure(f"{label} must be a non-empty project-relative path", status="invalid_project")
    candidate = Path(value)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise BackendFailure(f"{label} must remain inside the project", status="invalid_project")
    resolved = (project / candidate).resolve()
    try:
        resolved.relative_to(project.resolve())
    except ValueError as error:
        raise BackendFailure(f"{label} escapes the project", status="invalid_project") from error
    return resolved


def sdk_root() -> Path:
    configured = os.environ.get("VELLUM_SDK_ROOT")
    if not configured:
        raise BackendFailure("VELLUM_SDK_ROOT is required", status="invalid_sdk")
    root = Path(configured).expanduser().resolve()
    metadata = load_json(root / "metadata.json", "vellum.sdk-artifact.v1", "sdk_metadata")
    commands = metadata.get("capabilities", {}).get("targets", {}).get("web", {}).get("commands", {})
    if not all(commands.get(name) is True for name in WEB_COMMANDS):
        raise BackendFailure("Installed SDK does not provide the complete web lane",
                             status="capability_unavailable", exit_code=4)
    return root


def project_context(project_value: str) -> dict[str, Any]:
    project = Path(project_value).expanduser().resolve()
    if not project.is_dir():
        raise BackendFailure(f"Project directory does not exist: {project}", status="invalid_project")
    lock = load_json(project / LOCK_NAME, LOCK_SCHEMA, "project_lock")
    try:
        manifest = load_app_manifest(project)
    except ManifestError as error:
        raise BackendFailure(str(error), status="invalid_app_manifest") from error
    if manifest["targets"].get("web") is not True:
        raise BackendFailure("Project does not enable the web target", status="unsupported_target", exit_code=4)
    entry = safe_relative(project, manifest["app"]["entry"], "project entry")
    if not entry.is_file() or entry.suffix not in {".js", ".jsx", ".ts", ".tsx"}:
        raise BackendFailure(f"Project entry is missing or unsupported: {entry}", status="invalid_project")
    slug = lock.get("project", {}).get("slug")
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        raise BackendFailure("Project lock has an invalid slug", status="invalid_project_lock")
    try:
        components = load_components_manifest(
            project, manifest["native"]["components_manifest"]
        )
    except ManifestError as error:
        raise BackendFailure(str(error), status="invalid_component_manifest") from error
    return {
        "root": project, "lock": lock, "manifest": manifest, "entry": entry,
        "slug": slug, "components": components,
    }


def run_checked(
    arguments: list[str], *, cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        arguments, cwd=cwd, env=env, text=True, capture_output=True, check=False
    )
    if completed.returncode:
        raise BackendFailure(
            f"Command failed ({completed.returncode}): {' '.join(arguments)}\n"
            f"{(completed.stderr or completed.stdout).strip()}", status="tool_failed"
        )
    return completed


def sdk_node(sdk: Path) -> Path:
    for node in (sdk / "node/bin/node", sdk / "node/bin/node.exe"):
        if node.is_file() and os.access(node, os.X_OK):
            return node
    raise BackendFailure("Installed SDK has no exact Node runtime", status="invalid_sdk")


def discover_emxx() -> Path:
    candidates = [
        Path(os.environ["EMSDK"]) / "upstream/emscripten/em++"
        if os.environ.get("EMSDK") else None,
        Path.home() / "emsdk/upstream/emscripten/em++",
        Path(shutil.which("em++")) if shutil.which("em++") else None,
    ]
    for candidate in candidates:
        if candidate and candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    raise BackendFailure(
        "em++ is required for declared web Wasm custom components; activate emsdk",
        status="prerequisite_missing", exit_code=4,
    )


def emxx_command(emxx: Path) -> list[str]:
    driver = emxx.with_name("em++.py")
    if not driver.is_file():
        return [str(emxx)]
    candidates = [
        Path(sys.executable), Path("/opt/homebrew/bin/python3"),
        Path("/usr/local/bin/python3"),
    ]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        completed = subprocess.run(
            [str(candidate), "-c", "import sys; print(int(sys.version_info >= (3, 10)))"],
            text=True, capture_output=True, check=False,
        )
        if completed.returncode == 0 and completed.stdout.strip() == "1":
            return [str(candidate), str(driver)]
    raise BackendFailure(
        "Emscripten requires Python 3.10 or newer",
        status="prerequisite_missing", exit_code=4,
    )


def validate_component_source(path: Path) -> None:
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise BackendFailure(
            f"Cannot read custom component source {path}: {error}",
            status="invalid_component_source",
        ) from error
    if len(content.encode("utf-8")) > 4 * 1024 * 1024:
        raise BackendFailure(
            "Custom component source exceeds 4 MiB",
            status="invalid_component_source",
        )
    framework_includes = PRIVATE_VELLUM_INCLUDE.findall(content)
    forbidden = sorted(set(framework_includes) - {"vellum/components/abi.h"})
    if forbidden:
        raise BackendFailure(
            "Web custom components may use only the public "
            "vellum/components/abi.h framework header; "
            f"forbidden includes: {forbidden}",
            status="private_component_api",
        )


def build_component_modules(
    context: dict[str, Any], sdk: Path, destination: Path,
) -> list[dict[str, str]]:
    declarations = context["components"]
    output: list[dict[str, str]] = []
    wasm_declarations = [item for item in declarations if item["web"] == "wasm"]
    if wasm_declarations:
        metadata = load_json(sdk / "metadata.json", "vellum.sdk-artifact.v1", "sdk_metadata")
        if metadata.get("capabilities", {}).get("custom_components") is not True:
            raise BackendFailure(
                "Installed SDK does not provide the custom component ABI",
                status="capability_unavailable", exit_code=4,
            )
        include_root = sdk / "sdk/include"
        abi = include_root / "vellum/components/abi.h"
        adapter = sdk / "web/browser_component_adapter.cpp"
        if not abi.is_file() or not adapter.is_file():
            raise BackendFailure(
                "Installed SDK is missing browser custom-component support",
                status="invalid_sdk",
            )
        emxx = discover_emxx()
        exported = (
            "['_vellum_component_web_start','_vellum_component_web_render',"
            "'_vellum_component_web_command_count','_vellum_component_web_command_kind',"
            "'_vellum_component_web_command_suffix','_vellum_component_web_command_number',"
            "'_vellum_component_web_command_text','_vellum_component_web_error']"
        )
        for declaration in wasm_declarations:
            source = safe_relative(
                context["root"], declaration["wasm_source"],
                f"custom component {declaration['id']} Wasm source",
            )
            validate_component_source(source)
            javascript_name = f"vellum_component_{declaration['id']}.js"
            javascript = destination / javascript_name
            run_checked([
                *emxx_command(emxx), "-std=c++20", "-O2", "-sWASM=1",
                "-sMODULARIZE=1", "-sEXPORT_ES6=1", "-sENVIRONMENT=web,node",
                "-sFILESYSTEM=0", "-sASSERTIONS=1",
                f"-sEXPORTED_FUNCTIONS={exported}",
                "-sEXPORTED_RUNTIME_METHODS=['cwrap']",
                "-I", str(include_root), str(adapter), str(source),
                "-o", str(javascript),
            ], cwd=context["root"])
            wasm = javascript.with_suffix(".wasm")
            if not javascript.is_file() or not wasm.is_file():
                raise BackendFailure(
                    f"Emscripten omitted the component payload for {declaration['id']}",
                    status="tool_failed",
                )
            output.append({
                "id": declaration["id"], "web": "wasm",
                "module": javascript.name, "wasm": wasm.name,
            })
    for declaration in declarations:
        if declaration["web"] == "fallback":
            output.append({"id": declaration["id"], "web": "fallback"})
    return sorted(output, key=lambda item: item["id"])


def validate_web_payload(sdk: Path) -> dict[str, Any]:
    web = sdk / "web"
    # Checked before anything is read: a link would pass as the file it points to.
    if web.is_symlink() or any(path.is_symlink() for path in web.rglob("*")):
        raise BackendFailure("Installed web payload carries a link, which its manifest cannot describe",
                             status="invalid_sdk")
    manifest = load_json(web / "manifest.json", "vellum.web-payload.v1", "web_payload")
    metadata = load_json(sdk / "metadata.json", "vellum.sdk-artifact.v1", "sdk_metadata")
    if manifest.get("source_commit") != metadata.get("source_commit"):
        raise BackendFailure("Installed web payload provenance differs from the SDK", status="invalid_sdk")
    records = {**manifest.get("files", {}), **manifest.get("view", {})}
    actual_names = {path.relative_to(web).as_posix() for path in web.rglob("*")
                    if not path.is_dir()}
    if actual_names != set(records) | {"manifest.json"}:
        raise BackendFailure("Installed web payload inventory differs from its manifest", status="invalid_sdk")
    import hashlib
    for name, record in records.items():
        path = web / name
        if not path.is_file() or not isinstance(record, dict) or \
                record.get("size") != path.stat().st_size or \
                record.get("sha256") != hashlib.sha256(path.read_bytes()).hexdigest():
            raise BackendFailure(f"Installed web payload does not match its manifest: {name}",
                                 status="invalid_sdk")
    return manifest


def contains_sdk_install_path(payload: bytes, install_prefix: Path) -> bool:
    markers = {
        str(install_prefix).encode(),
        str(install_prefix.resolve()).encode(),
        b"/vellum-installs/",
        b"\\vellum-installs\\",
        # Source maps percent-encode a source that resolves outside both the
        # project and the SDK package, so the separators disappear and the
        # plain markers above cannot see the path.
        b"%2Fvellum-installs%2F",
        b"%2fvellum-installs%2f",
    }
    return any(marker in payload for marker in markers)


def build_app(context: dict[str, Any], sdk: Path) -> dict[str, Any]:
    project: Path = context["root"]
    source_digest = build_input_digest(project)
    destination = project / ".vellum/build/web"
    staging = project / ".vellum/build/.web-staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    validate_web_payload(sdk)
    bundle = staging / "app.js"
    command = [str(sdk_node(sdk)), str(sdk / "ui/scripts/build-project.mjs"),
               str(context["entry"]), str(bundle)]
    try:
        imported = imported_materialized_design(project)
    except ManifestError as error:
        raise BackendFailure(str(error), status="invalid_imported_design") from error
    if imported is not None:
        command.append(str(imported))
    run_checked(
        command, cwd=project,
        env={**os.environ, "VELLUM_BUILD_FORMAT": "esm"},
    )
    source_map = bundle.with_suffix(f"{bundle.suffix}.map")
    if not source_map.is_file():
        raise BackendFailure(
            "Installed UI bundler omitted the required application source map",
            status="tool_failed",
        )
    for name in (
        "vellum_web_core.js", "vellum_web_core.wasm", "vellum_host.js",
        "text_semantics.js", "style.css",
    ):
        shutil.copy2(sdk / "web" / name, staging / name)
    components = build_component_modules(context, sdk, staging)
    (staging / "vellum_components.json").write_text(json.dumps({
        "schema": "vellum.web-components.v1",
        "components": components,
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    index = (sdk / "web/index.html").read_text(encoding="utf-8").replace(
        "{{APP_NAME}}", html.escape(context["manifest"]["app"]["name"], quote=True)
    )
    (staging / "index.html").write_text(index, encoding="utf-8")
    detector = sdk / "web/check_wasm_no_engine.py"
    run_checked([sys.executable, str(detector), str(staging / "vellum_web_core.wasm")])
    run_checked([sys.executable, str(detector), "--negative-control"])
    install_prefix = sdk.parent.parent.parent
    for path in staging.iterdir():
        if path.is_file() and contains_sdk_install_path(
            path.read_bytes(), install_prefix,
        ):
            raise BackendFailure(f"Web output leaked an SDK install path: {path.name}", status="non_relocatable_output")
    if build_input_digest(project) != source_digest:
        raise BackendFailure(
            "Project sources changed during the build; run vellum build again",
            status="source_changed",
        )
    write_source_digest(staging, source_digest)
    import hashlib
    files = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
             for path in sorted(staging.iterdir()) if path.is_file()}
    (staging / "build-manifest.json").write_text(json.dumps({
        "schema": "vellum.web-build.v1", "artifact": context["lock"]["framework"]["artifact"],
        "files": files,
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if destination.exists():
        shutil.rmtree(destination)
    os.replace(staging, destination)
    return {
        "root": destination, "bundle": bundle.name,
        "files": sorted(path.name for path in destination.iterdir()),
        "components": components,
    }


def ensure_build(context: dict[str, Any], sdk: Path, no_build: bool = False) -> dict[str, Any]:
    root = context["root"] / ".vellum/build/web"
    if no_build:
        if not (root / "build-manifest.json").is_file():
            raise BackendFailure("No prior web build exists", status="build_missing")
        component_manifest = load_json(
            root / "vellum_components.json",
            "vellum.web-components.v1",
            "web_components",
        )
        components = component_manifest.get("components")
        if not isinstance(components, list):
            raise BackendFailure(
                "Built web component manifest is malformed",
                status="build_missing",
            )
        problem = staleness(root, context["root"])
        if problem:
            raise BackendFailure(problem, status="build_stale")
        return {
            "root": root, "bundle": "app.js",
            "files": sorted(path.name for path in root.iterdir()),
            "components": components,
        }
    return build_app(context, sdk)


SANDBOX_ENV = "CODEX_SANDBOX"


def sandboxed_without_window_server(environ: Mapping[str, str] | None = None) -> bool:
    """True inside an agent sandbox (Codex seatbelt) that cannot reach the window server."""
    env = os.environ if environ is None else environ
    return bool(env.get(SANDBOX_ENV))


def chrome_path() -> str:
    # A pinned browser is named through the environment, the same way the
    # web/tests harnesses accept it. Reject an override that does not resolve
    # rather than falling back to an installed browser: silently running a
    # different build would defeat the pin the caller asked for.
    override = os.environ.get("VELLUM_CHROME_PATH") or None
    if override is not None:
        candidate = Path(override)
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            raise BackendFailure(
                f"VELLUM_CHROME_PATH does not name an executable browser: {override}",
                status="prerequisite_missing", exit_code=4,
            )
        strict = os.environ.get("VELLUM_REQUIRE_CHROME_PROVENANCE") == "1"
        if strict:
            valid, detail = configured_provenance(candidate)
            if not valid:
                raise BackendFailure(
                    f"Pinned Chrome lacks valid provenance: {detail}",
                    status="prerequisite_missing", exit_code=4,
                )
        # Every web scenario runs headless, so the shell from the pinned
        # release is preferred when it is present.
        try:
            return str(prefer_headless_shell(candidate, strict=strict))
        except BrowserProvenanceError as error:
            raise BackendFailure(
                f"Pinned headless shell refused: {error}",
                status="prerequisite_missing", exit_code=4,
            ) from None
    if os.environ.get("VELLUM_REQUIRE_CHROME_PROVENANCE") == "1":
        # A provenance receipt names one pinned executable, so strict mode
        # never discovers a browser on its own.
        raise BackendFailure(
            "VELLUM_REQUIRE_CHROME_PROVENANCE=1 requires a pinned browser in VELLUM_CHROME_PATH; "
            "an installed Chrome is not used",
            status="prerequisite_missing", exit_code=4,
        )
    chrome = shutil.which("google-chrome")
    application = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if not chrome and application.is_file():
        if sandboxed_without_window_server():
            # The installed app registers with the window server even when
            # headless. A sandbox denies that, so it aborts at launch and
            # macOS files a crash report for the user's own browser.
            raise BackendFailure(
                "The installed Google Chrome cannot start inside a sandbox; name a pinned "
                "headless browser with VELLUM_CHROME_PATH",
                status="prerequisite_missing", exit_code=4,
            )
        chrome = str(application)
    if not chrome:
        raise BackendFailure("Google Chrome is required for web scenarios", status="prerequisite_missing", exit_code=4)
    return chrome


def validate_scenario_evidence(
    evidence: dict[str, Any], *, expected_wasm_ids: list[str] | None = None,
    scenario: dict[str, Any] | None = None,
) -> None:
    """`scenario`, when given, holds the evidence to its command steps: each
    must be reported invoked, with a changed rendered tree, in step order."""
    def valid_frame(value: object) -> bool:
        if not isinstance(value, dict):
            return False
        digest = value.get("digest")
        command_count = value.get("commandCount")
        return (
            isinstance(digest, int)
            and not isinstance(digest, bool)
            and digest >= 0
            and isinstance(command_count, int)
            and not isinstance(command_count, bool)
            and command_count > 0
        )

    presses = evidence.get("presses")
    inputs = evidence.get("inputs")
    keys = evidence.get("keys")
    components = evidence.get("components")
    canvas_bytes = evidence.get("canvasDataBytes")
    if (
        evidence.get("schema") != "vellum.web-proof.v1"
        or evidence.get("bootError")
        or evidence.get("backend") != "wasm-shared-cpp-core+canvas2d-shell"
        or evidence.get("authoringRuntime") != "browser JavaScript"
        or not valid_frame(evidence.get("initial"))
        or not valid_frame(evidence.get("final"))
        or not isinstance(evidence.get("captures"), list)
        or not isinstance(canvas_bytes, int)
        or isinstance(canvas_bytes, bool)
        or canvas_bytes < 1000
        or not isinstance(presses, list)
        or not all(
                isinstance(item, dict) and item.get("changed") is True
                for item in presses
        )
        or not isinstance(inputs, list)
        or not all(isinstance(item, dict) and item.get("executed") is True for item in inputs)
        or not isinstance(keys, list)
        or not all(isinstance(item, dict) and item.get("executed") is True for item in keys)
        or not isinstance(components, list)
    ):
        raise BackendFailure(
            f"Browser scenario proof failed: {evidence}",
            status="test_failed",
        )
    if scenario is not None:
        commands = evidence.get("commands", [])
        proven = [
            item.get("target") for item in commands
            if isinstance(item, dict) and item.get("invoked") is True and item.get("changed") is True
            and isinstance(item.get("invocations"), int) and not isinstance(item.get("invocations"), bool)
            and item["invocations"] >= 1
        ] if isinstance(commands, list) else []
        unproven = unproven_commands(scenario, proven)
        if unproven or (isinstance(commands, list) and len(proven) != len(commands)):
            raise BackendFailure(
                "Browser scenario did not prove its command steps ran and changed the rendered tree: "
                + ", ".join(unproven or ["malformed command evidence"]),
                status="test_failed",
            )
    expected = sorted(expected_wasm_ids or [])
    observed: list[str] = []
    for item in components:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("id"), str)
            or item.get("loaded") is not True
            or not isinstance(item.get("renders"), int)
            or isinstance(item.get("renders"), bool)
            or item["renders"] < 0
            or not isinstance(item.get("commands"), int)
            or isinstance(item.get("commands"), bool)
            or item["commands"] < 0
        ):
            raise BackendFailure(
                f"Browser component proof failed: {components}",
                status="test_failed",
            )
        observed.append(item["id"])
    if sorted(observed) != expected or len(observed) != len(set(observed)):
        raise BackendFailure(
            f"Browser component inventory differs: expected={expected} observed={observed}",
            status="test_failed",
        )


def _snapshot_string(
    snapshot: dict[str, Any], value: object, label: str, *, allow_absent: bool = False
) -> str:
    strings = snapshot.get("strings")
    if not isinstance(strings, list):
        raise BackendFailure("DOMSnapshot omitted its string table", status="test_failed")
    # Chrome encodes an absent or empty string as the -1 sentinel rather than as
    # an index into the string table, so an empty attribute (alt="") and an
    # unresolved computed style both arrive as -1. Since -1 is never a valid
    # index, accepting it only on fields that are legitimately optional costs no
    # validation strength: out-of-range, non-integer, and boolean indices still
    # fail, as does -1 on a required field such as an attribute name.
    if allow_absent and isinstance(value, int) and not isinstance(value, bool) and value == -1:
        return ""
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value < len(strings):
        raise BackendFailure(f"DOMSnapshot {label} has an invalid string index", status="test_failed")
    text = strings[value]
    if not isinstance(text, str) or "\0" in text or len(text.encode("utf-8")) > MAX_CAPTURE_ATTRIBUTE_BYTES:
        raise BackendFailure(f"DOMSnapshot {label} contains an invalid bounded string", status="test_failed")
    return text


def _decode_capture_data_url(value: str) -> tuple[str, bytes]:
    if not value.startswith("data:"):
        raise ValueError("not a data URL")
    header, payload = value[5:].split(",", 1)
    parts = header.split(";")
    mime = parts[0].lower()
    if not DATA_URL_MIME_RE.fullmatch(mime):
        raise ValueError("data URL has an invalid MIME type")
    is_base64 = any(part.lower() == "base64" for part in parts[1:])
    if is_base64:
        try:
            decoded = base64.b64decode(payload, validate=True)
        except (ValueError, base64.binascii.Error) as error:
            raise ValueError("data URL has malformed base64") from error
    else:
        try:
            decoded = unquote_to_bytes(payload)
        except (ValueError, UnicodeError) as error:
            raise ValueError("data URL has malformed percent encoding") from error
    if len(decoded) > MAX_CAPTURE_ASSET_BYTES:
        raise ValueError("data URL payload is oversized")
    return mime, decoded


def _localize_snapshot_data_urls(snapshot: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], int]:
    """Extract only bounded data URLs from the browser-owned string table."""
    strings = snapshot.get("strings")
    if not isinstance(strings, list) or len(strings) > MAX_CAPTURE_NODES * 16:
        raise BackendFailure("DOMSnapshot string table is missing or oversized", status="test_failed")
    records: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    observed_urls = 0
    for text in strings:
        if not isinstance(text, str):
            raise BackendFailure("DOMSnapshot string table contains a non-string", status="test_failed")
        for match in DATA_URL_RE.finditer(text):
            observed_urls += 1
            if observed_urls > MAX_CAPTURE_ASSETS * 4:
                raise BackendFailure("browser capture contains too many data URLs", status="test_failed")
            raw = match.group(0)
            try:
                mime, payload = _decode_capture_data_url(raw)
            except ValueError as error:
                raise BackendFailure(str(error), status="test_failed") from error
            digest = hashlib.sha256(payload).hexdigest()
            content_hash = f"sha256:{digest}"
            if content_hash in records:
                continue
            total_bytes += len(payload)
            if total_bytes > MAX_CAPTURE_ASSET_BYTES:
                raise BackendFailure("localized browser assets exceed the bounded capture budget", status="test_failed")
            extension = DATA_URL_EXTENSIONS.get(mime, "bin")
            uri = f"assets/{digest}.{extension}"
            records[content_hash] = {
                "asset": {
                    "id": f"data-{digest[:12]}",
                    "contentHash": content_hash,
                    "uri": uri,
                    "mimeType": mime,
                    "byteLength": len(payload),
                },
                "bytes": base64.b64encode(payload).decode("ascii"),
                "raw": raw,
            }
    return records, observed_urls


def _localize_canvas_screenshots(
    captures: dict[int, dict[str, Any]] | None,
    records: dict[str, dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """Turn captured canvas PNGs into the same bounded asset records as data URLs."""
    localized: dict[int, dict[str, Any]] = {}
    if captures is None:
        return localized
    if len(captures) > MAX_CAPTURE_ASSETS:
        raise BackendFailure("captured canvas assets exceed the bounded count", status="test_failed")
    for node_index, screenshot in captures.items():
        if not isinstance(node_index, int) or node_index < 0 or not isinstance(screenshot, dict):
            raise BackendFailure("captured canvas asset is malformed", status="test_failed")
        encoded = screenshot.get("data")
        if not isinstance(encoded, str) or screenshot.get("mimeType") != "image/png":
            raise BackendFailure("captured canvas asset is not a PNG", status="test_failed")
        try:
            payload = base64.b64decode(encoded, validate=True)
        except (ValueError, base64.binascii.Error) as error:
            raise BackendFailure("captured canvas asset is not valid base64", status="test_failed") from error
        if not payload.startswith(PNG_SIGNATURE) or len(payload) > MAX_CAPTURE_ASSET_BYTES:
            raise BackendFailure("captured canvas asset is oversized or not a PNG", status="test_failed")
        digest = hashlib.sha256(payload).hexdigest()
        content_hash = f"sha256:{digest}"
        record = records.get(content_hash)
        if record is None:
            uri = f"assets/{digest}.png"
            record = {
                "asset": {
                    "id": f"data-{digest[:12]}", "contentHash": content_hash,
                    "uri": uri, "mimeType": "image/png", "byteLength": len(payload),
                },
                "bytes": encoded, "raw": None,
            }
            records[content_hash] = record
        localized[node_index] = record["asset"]
    return localized


def _pair_canvas_captures(
    canvas_indices: list[int], pixels: list[dict[str, Any] | None],
) -> dict[int, dict[str, Any]]:
    """Pair DOMSnapshot canvas nodes with their pixels, in document order.

    The page query sees only light-DOM canvases, while the snapshot also lists
    canvases inside shadow roots. When the counts differ the pairing is
    ambiguous, so no canvas is captured and each stays a plain view.
    """
    if len(pixels) != len(canvas_indices):
        return {}
    return {index: capture for index, capture in zip(canvas_indices, pixels) if capture is not None}


def _replace_data_urls(value: str, records: dict[str, dict[str, Any]]) -> tuple[str, list[str]]:
    references: list[str] = []

    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            _, payload = _decode_capture_data_url(raw)
        except ValueError as error:
            raise BackendFailure(str(error), status="test_failed") from error
        content_hash = f"sha256:{hashlib.sha256(payload).hexdigest()}"
        record = records.get(content_hash)
        if record is None:
            raise BackendFailure("DOMSnapshot data URL was not localized", status="test_failed")
        uri = record["asset"]["uri"]
        references.append(uri)
        return uri

    return DATA_URL_RE.sub(replace, value), references


def _snapshot_node_value(snapshot: dict[str, Any], nodes: dict[str, Any], key: str, index: int) -> str:
    values = nodes.get(key)
    if not isinstance(values, list) or index >= len(values):
        return ""
    value = values[index]
    if value is None:
        return ""
    return _snapshot_string(snapshot, value, f"{key}[{index}]", allow_absent=True)


def _snapshot_layout_boxes(layout: dict[str, Any], included: set[int]) -> dict[int, tuple[float, ...]]:
    """Chrome's border-box rect for every node it laid out, in page CSS px."""
    indices = layout.get("nodeIndex")
    bounds = layout.get("bounds")
    if bounds is None:
        return {}
    if not isinstance(indices, list) or not isinstance(bounds, list) or len(indices) != len(bounds):
        raise BackendFailure("DOMSnapshot layout bounds are malformed", status="test_failed")
    boxes: dict[int, tuple[float, ...]] = {}
    for node_index, rect in zip(indices, bounds):
        if not isinstance(node_index, int) or node_index not in included:
            raise BackendFailure("DOMSnapshot layout references an invalid node", status="test_failed")
        if (not isinstance(rect, list) or len(rect) != 4 or
                not all(isinstance(value, (int, float)) and not isinstance(value, bool) and
                        math.isfinite(value) for value in rect) or rect[2] < 0 or rect[3] < 0):
            raise BackendFailure("DOMSnapshot layout bounds are malformed", status="test_failed")
        # Chromium can append an empty layout row after a painted pseudo-element.
        previous = boxes.get(node_index)
        if previous and previous[2] > 0 and previous[3] > 0 and (rect[2] == 0 or rect[3] == 0):
            continue
        boxes[node_index] = tuple(float(value) for value in rect)
    return boxes


def _lower_layout_boxes(
    source_nodes: list[dict[str, Any] | None], tree_children: dict[int, list[int]],
    root_index: int, boxes: dict[int, tuple[float, ...]],
) -> None:
    """Carry Chrome's layout into each node as a box relative to its parent.

    Native layout places a child at its parent-relative ``x``/``y`` with the
    given ``width``/``height``, so lowering Chrome's absolute boxes this way
    reproduces them exactly. A text node Chrome gave no area to (collapsed
    whitespace) and an element without a layout object (``display: none``)
    lower to ``display: none`` and are not rendered. A node without a box whose
    descendants have one (``display: contents``, a shadow root) passes its
    parent's box through, so its descendants keep their positions.
    """
    if root_index not in boxes:
        return

    def boxed(index: int) -> bool:
        rect = boxes.get(index)
        if rect is None:
            return False
        if source_nodes[index]["kind"] == "text":  # type: ignore[index]
            return rect[2] > 0 and rect[3] > 0
        return True

    contains_box: dict[int, bool] = {}
    order: list[int] = []
    stack = [root_index]
    while stack:
        index = stack.pop()
        order.append(index)
        stack.extend(tree_children.get(index, []))
    for index in reversed(order):
        contains_box[index] = boxed(index) or any(
            contains_box[child] for child in tree_children.get(index, []))

    def rounded(value: float) -> float | int:
        value = round(value, 4)
        return int(value) if value.is_integer() else value

    # The root carries no size: Chrome's window is not the project's viewport,
    # and a root width/height would override the scenario viewport (800x600 by
    # default). Children are placed by their parent-relative boxes alone.
    root_rect = boxes[root_index]
    pending = [(child, root_rect, False) for child in tree_children.get(root_index, [])]
    while pending:
        index, parent, transformed = pending.pop()
        node = source_nodes[index]
        assert node is not None
        properties = node["properties"]
        styles = properties.get("computedStyles", {})
        transformed = transformed or any(key in styles for key in ("transform", "rotate", "scale", "zoom"))
        if boxed(index):
            rect = boxes[index]
            properties["layout"] = {
                "x": rounded(rect[0] - parent[0]), "y": rounded(rect[1] - parent[1]),
                "width": rounded(rect[2]), "height": rounded(rect[3]),
            }
            # A browser mask only affects paint. A retained clip on an
            # interactive group could also change its descendants' hit area.
            mask = styles.get("mask")
            if (mask and not transformed and node["kind"] == "view" and not node["children"]
                    and not properties.get("authoredEvents")
                    and rect[2] == rect[3] and not styles.get("clip-path") and properties.get("paint")):
                if clip := _radial_mask_clip(mask, rect[2]):
                    properties["paint"]["clipPath"] = clip
        elif contains_box[index]:
            rect = parent
            properties["layout"] = {
                "x": 0, "y": 0, "width": rounded(rect[2]), "height": rounded(rect[3]),
            }
        else:
            properties["layout"] = {"display": "none"}
            continue
        pending.extend((child, rect, transformed) for child in tree_children.get(index, []))


_CSS_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
_CSS_RGB = re.compile(
    rf"rgba?\(\s*({_CSS_NUMBER}),\s*({_CSS_NUMBER}),\s*({_CSS_NUMBER})"
    rf"(?:,\s*({_CSS_NUMBER}))?\s*\)"
)
_CSS_OKLAB = re.compile(
    rf"oklab\(\s*({_CSS_NUMBER})\s+({_CSS_NUMBER})\s+({_CSS_NUMBER})"
    rf"(?:\s*/\s*({_CSS_NUMBER}))?\s*\)"
)
_BOX_CORNERS = (
    ("top-left", "TopLeft"), ("top-right", "TopRight"),
    ("bottom-right", "BottomRight"), ("bottom-left", "BottomLeft"),
)


def _computed_color(value: str) -> str | None:
    match = _CSS_RGB.fullmatch(value)
    if not match:
        return None
    channels = [float(value) for value in match.groups()[:3]]
    alpha = float(match[4]) if match[4] else 1
    channels.append(alpha * 255)
    encoded = "".join(f"{int(min(255, max(0, channel)) + 0.5):02x}" for channel in channels)
    return "#" + (encoded[:6] if encoded.endswith("ff") else encoded)


def _oklab_stop_color(match: re.Match[str]) -> str | None:
    lightness, a, b = (float(value) for value in match.groups()[:3])
    alpha = float(match[4]) if match[4] else 1.0
    if not 0 <= lightness <= 1 or not 0 <= alpha <= 1 or max(abs(a), abs(b)) > 1:
        return None
    # CSS Color 4 OKLab to linear sRGB conversion. The native ramp stores
    # sRGB stops and converts them back to OKLab for interpolation.
    l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    channels = (
        +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
        -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
        -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s,
    )
    # Permit excursions that encode to the same 8-bit endpoint after rounding.
    # Keep wider-gamut stops explicit rather than clipping them silently.
    if any(not -0.00015 <= value <= 1.00446 for value in channels):
        return None
    rgb = [12.92 * value if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055
           for value in channels]
    encoded = "".join(f"{int(min(1, max(0, value)) * 255 + 0.5):02x}" for value in (*rgb, alpha))
    return "#" + (encoded[:6] if encoded.endswith("ff") else encoded)


def _computed_length(value: str, unit: str = "px") -> float | None:
    if not re.fullmatch(_CSS_NUMBER + unit, value):
        return None
    length = float(value[:-len(unit)])
    return length if math.isfinite(length) else None


def _css_components(value: str) -> list[str]:
    """Split Chrome's serialized CSS list at top-level commas."""
    parts = []
    depth = start = 0
    quote_mark = None
    escaped = False
    for index, character in enumerate(value):
        if escaped:
            escaped = False
        elif character == "\\":
            escaped = True
        elif quote_mark:
            if character == quote_mark:
                quote_mark = None
        elif character in {"'", '"'}:
            quote_mark = character
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif character == "," and depth == 0:
            parts.append(value[start:index].strip())
            start = index + 1
    parts.append(value[start:].strip())
    return parts


def _radial_mask_clip(mask: str, size: float) -> str | None:
    """Lower one centered, hard-edged alpha hole in the default CSS mask box."""
    # The shorthand includes nondefault size, mode, origin and position.
    # Accepting only the gradient avoids applying a clip in the wrong space.
    gradient = re.fullmatch(r"radial-gradient\((.*)\)(?: no-repeat)?(?: alpha)?", mask)
    if not gradient or not 1 <= size <= 65536:
        return None
    parts = _css_components(gradient[1])
    if len(parts) != 3 or parts[0] not in {"farthest-side", "circle farthest-side"}:
        return None
    positions = []
    for stop, opacity in zip(parts[1:], (0, 1)):
        color = _CSS_RGB.match(stop)
        if (not color or float(color[4] or 1) != opacity or not stop[color.end():].startswith(" ")
                or not all(0 <= float(channel) <= 255 for channel in color.groups()[:3])):
            return None
        positions.append(stop[color.end():].strip())
    position, second = positions
    if position != second:
        return None
    center = size / 2
    radius = _computed_length(position)
    if (percent := _computed_length(position, "%")) is not None:
        radius = center * percent / 100
    if offset := re.fullmatch(rf"calc\(100% - ({_CSS_NUMBER})px\)", position):
        radius = center - float(offset[1])
    if radius is None or not 0 < radius < center:
        return None
    # Opposite winding leaves the center transparent under a nonzero fill.
    arc = f"A{radius:.12g} {radius:.12g} 0 0 0 "
    return (f"M0 0H{size:.12g}V{size:.12g}H0ZM{center-radius:.12g} {center:.12g}"
            f"{arc}{center+radius:.12g} {center:.12g}{arc}{center-radius:.12g} {center:.12g}Z")


def _computed_gradient(layer: str, box: tuple[float, ...] | None = None) -> dict[str, Any] | None:
    match = re.fullmatch(r"(linear|radial|conic)-gradient\((.*)\)", layer)
    if not match:
        return None
    kind, value = match.groups()
    parts = _css_components(value)
    gradient: dict[str, Any] = {"kind": kind}
    if kind == "conic":
        preamble = re.fullmatch(
            rf"(?:from ({_CSS_NUMBER})deg)?(?:\s*at ({_CSS_NUMBER})% ({_CSS_NUMBER})%)?",
            parts[0],
        )
        if preamble:
            angle, x, y = preamble.groups()
            gradient.update(angle=float(angle or 0) % 360,
                            centerX=float(x or 50) / 100, centerY=float(y or 50) / 100)
            parts.pop(0)
        else:
            gradient["angle"] = 0
    elif kind == "linear":
        directions = {"to top": 0, "to right": 90, "to bottom": 180, "to left": 270}
        if parts[0].startswith("to ") and parts[0] not in directions:
            return None
        angle = directions.get(parts[0], _computed_length(parts[0], "deg"))
        gradient["angle"] = 180 if angle is None else angle % 360
        if angle is not None:
            parts.pop(0)
    else:
        preamble = parts[0]
        shape_part, separator, position_part = preamble.partition(" at ")
        shape_tokens = shape_part.split()
        shape_name = None
        if shape_tokens and shape_tokens[0] in {"circle", "ellipse"}:
            shape_name = shape_tokens.pop(0)
        percent = rf"({_CSS_NUMBER})%"
        looks_like_preamble = bool(shape_name or separator or (
            shape_tokens and all(re.fullmatch(percent, value) for value in shape_tokens)))
        if not looks_like_preamble:
            # No shape preamble: the first component is the first colour stop.
            radii = (math.sqrt(0.5), math.sqrt(0.5))
            center = (0.5, 0.5)
        elif len(shape_tokens) == 0:
            radius_values = None
        elif len(shape_tokens) == 1 and shape_name == "circle":
            radius_values = (shape_tokens[0], shape_tokens[0])
        elif len(shape_tokens) == 2:
            radius_values = (shape_tokens[0], shape_tokens[1])
        else:
            return None
        if not looks_like_preamble:
            pass
        elif radius_values is None:
            # The default centered farthest-corner ellipse.
            radii = (math.sqrt(0.5), math.sqrt(0.5))
        else:
            if not all(re.fullmatch(percent, value) for value in radius_values):
                return None
            radii = tuple(float(value[:-1]) / 100 for value in radius_values)
            if not all(math.isfinite(r) and r > 0 for r in radii):
                return None
        center = (0.5, 0.5)
        if separator:
            position = position_part.split()
            if len(position) != 2 or not all(re.fullmatch(percent, value) for value in position):
                return None
            center = tuple(float(value[:-1]) / 100 for value in position)
        if looks_like_preamble and radius_values is None:
            if shape_name != "circle" or box is None or min(box[2:4]) <= 0:
                return None
            dx = max(abs(center[0]), abs(1 - center[0])) * box[2]
            dy = max(abs(center[1]), abs(1 - center[1])) * box[3]
            radius = math.hypot(dx, dy)
            radii = (radius / box[2], radius / box[3])
        gradient.update(radiusX=radii[0], radiusY=radii[1], centerX=center[0], centerY=center[1])
        if not looks_like_preamble:
            gradient["_defaultRadialRadius"] = True
        if looks_like_preamble:
            parts.pop(0)
    if not 2 <= len(parts) <= 64:
        return None
    stops = []
    positions = []
    for part in parts:
        color_match = _CSS_RGB.match(part)
        if color_match is not None:
            color = _computed_color(color_match[0])
        else:
            color_match = _CSS_OKLAB.match(part)
            if color_match is None:
                return None
            color = _oklab_stop_color(color_match)
            gradient["interpolation"] = "oklab"
        if color is None:
            return None
        suffix = part[color_match.end():].strip()
        position = _computed_length(suffix, "%")
        if position is None and kind == "conic" and (angle := _computed_length(suffix, "deg")) is not None:
            position = angle / 360 * 100
        if position is None and kind == "linear" and box and (length := _computed_length(suffix)) is not None:
            radians = math.radians(gradient["angle"])
            line = abs(math.sin(radians)) * box[2] + abs(math.cos(radians)) * box[3]
            if line > 0:
                position = length / line * 100
        if suffix and (position is None or not 0 <= position <= 100):
            return None
        stops.append({"color": color})
        positions.append(position)
    positions[0] = 0 if positions[0] is None else positions[0]
    positions[-1] = 100 if positions[-1] is None else positions[-1]
    previous = 0
    for index in range(1, len(positions)):
        if positions[index] is None:
            continue
        end = max(positions[previous], positions[index])
        for step in range(previous + 1, index + 1):
            positions[step] = positions[previous] + (end - positions[previous]) * (
                (step - previous) / (index - previous))
        previous = index
    for stop, position in zip(stops, positions):
        stop["position"] = position / 100
    # CSS interpolates alpha-premultiplied colors. For a single-color fade,
    # keep the RGB constant across transparent stops so a straight-alpha
    # shader produces the same ramp instead of darkening toward black.
    visible_rgb = {stop["color"][:7] for stop in stops
                   if len(stop["color"]) == 7 or not stop["color"].endswith("00")}
    if len(visible_rgb) == 1:
        rgb = visible_rgb.pop()
        for stop in stops:
            if len(stop["color"]) == 9 and stop["color"].endswith("00"):
                stop["color"] = rgb + "00"
    gradient["stops"] = stops
    return gradient


def _computed_repeating_linear_gradient(layer: str) -> dict[str, Any] | None:
    """Preserve an explicit pixel-length band using the native repeat shader."""
    match = re.fullmatch(r"repeating-linear-gradient\((.*)\)", layer)
    if not match:
        return None
    parts = _css_components(match[1])
    if not parts:
        return None
    directions = {"to top": 0, "to right": 90, "to bottom": 180, "to left": 270}
    angle = directions.get(parts[0], _computed_length(parts[0], "deg"))
    if angle is not None:
        parts.pop(0)
    if not 2 <= len(parts) <= 64:
        return None
    positions = []
    colors = []
    uses_oklab = False
    for part in parts:
        color_match = _CSS_RGB.match(part)
        if color_match:
            color = _computed_color(color_match[0])
        else:
            color_match = _CSS_OKLAB.match(part)
            if color_match is None:
                return None
            color = _oklab_stop_color(color_match)
            uses_oklab = True
        position = _computed_length(part[color_match.end():].strip())
        if color is None or position is None or position < 0:
            return None
        if positions and position < positions[-1]:
            return None
        positions.append(position)
        colors.append(color)
    period = positions[-1]
    if positions[0] != 0 or period <= 0:
        return None
    return {
        "kind": "linear",
        "angle": 180 if angle is None else angle % 360,
        "repeating": True,
        "repeatLength": period,
        **({"interpolation": "oklab"} if uses_oklab else {}),
        "stops": [{"position": position / period, "color": color}
                  for position, color in zip(positions, colors)],
    }


def _computed_box_shadow(layer: str) -> dict[str, Any] | None:
    layer = layer.strip()
    inset = False
    if layer.startswith("inset "):
        inset, layer = True, layer.removeprefix("inset ").strip()
    elif layer.endswith(" inset"):
        inset, layer = True, layer.removesuffix(" inset").strip()
    match = _CSS_RGB.match(layer)
    if not match:
        return None
    color = _computed_color(match[0])
    lengths = [_computed_length(value) for value in layer[match.end():].split()]
    if color is None or not 2 <= len(lengths) <= 4 or None in lengths:
        return None
    x, y, blur, spread = (lengths + [0, 0])[:4]
    if blur < 0 or spread < 0:
        return None
    shadow = {"color": color, "offsetX": x, "offsetY": y, "blurRadius": blur,
              "spreadRadius": spread}
    if inset:
        shadow["inset"] = True
    return shadow


def _quantized_circle(computed: dict[str, str], box: tuple[float, ...]) -> bool:
    # A rotated square can span one more Blink layout unit on one axis.
    # Limit this to circles at least one CSS pixel across, where a single
    # unit cannot account for a substantial fraction of the diameter.
    unit = 1 / 64
    smaller, larger = sorted(box[2:4])
    return (smaller >= 1 and smaller % unit == 0 and larger - smaller == unit
            and all(_computed_length(computed.get(f"border-{corner}-radius", ""), "%") == 50
                    for corner, _ in _BOX_CORNERS))


def _lower_computed_material(node: dict[str, Any], computed: dict[str, str],
                             box: tuple[float, ...] | None) -> None:
    properties = node["properties"]
    if node["kind"] == "text":
        typography: dict[str, Any] = {}
        if color := _computed_color(computed.get("color", "")):
            typography["color"] = color
        if size := _computed_length(computed.get("font-size", "")):
            typography["fontSize"] = size
        if family := computed.get("font-family"):
            typography["fontFamily"] = family
        weight = computed.get("font-weight", "")
        if re.fullmatch(r"[0-9]{1,4}", weight):
            typography["fontWeight"] = int(weight)
        if computed.get("font-style") == "italic":
            typography["fontStyle"] = "italic"
        spacing = _computed_length(computed.get("letter-spacing", ""))
        if spacing is not None:
            typography["letterSpacing"] = spacing
        if typography:
            properties["text"] = typography
        return
    opacity_text = computed.get("opacity", "")
    if opacity_text:
        try:
            opacity = float(opacity_text)
        except ValueError:
            opacity = None
        if opacity is None or not 0 <= opacity <= 1:
            raise BackendFailure("invalid computed CSS opacity", status="test_failed")
        if opacity < 1:
            node["compositing"] = {"opacity": opacity}
    paint: dict[str, Any] = {}
    background = _computed_color(computed.get("background-color", ""))
    if background and (len(background) == 7 or not background.endswith("00")):
        paint["backgroundColor"] = background
    if box and box[2] > 0 and box[3] > 0:
        shadow_layers = _css_components(computed.get("box-shadow", "none"))
        # CSS lists the front shadow first. The native painter draws back to front.
        shadows = [shadow for layer in reversed(shadow_layers)
                   if (shadow := _computed_box_shadow(layer)) is not None]
        if shadows:
            paint["boxShadow"] = shadows[:8]
        # CSS lists the top layer first. Native paints back to front.
        layers = _css_components(computed.get("background-image", "none"))
        gradients = []
        for layer in reversed(layers):
            gradient = _computed_gradient(layer, box) or _computed_repeating_linear_gradient(layer)
            if gradient is None:
                if re.match(r"(?:repeating-)?(?:linear|radial|conic)-gradient\(", layer):
                    raise BackendFailure(
                        f"unsupported CSS gradient layer: {layer}",
                        status="unsupported_material", exit_code=4,
                    )
                continue
            if gradient.pop("_defaultRadialRadius", False):
                raise BackendFailure(
                    "default radial gradients require an explicit shape or size",
                    status="unsupported_material", exit_code=4,
                )
            gradients.append(gradient)
        if gradients:
            if len(gradients) > MAX_CAPTURE_GRADIENTS:
                raise BackendFailure(
                    f"computed material has more than {MAX_CAPTURE_GRADIENTS} background gradients",
                    status="unsupported_material", exit_code=4,
                )
            paint["backgroundGradients"] = gradients
    for side in ("Top", "Right", "Bottom", "Left"):
        prefix = f"border-{side.lower()}-"
        width = _computed_length(computed.get(prefix + "width", ""))
        color = _computed_color(computed.get(prefix + "color", ""))
        if width and width > 0 and color and computed.get(prefix + "style") == "solid":
            paint[f"border{side}Width"] = width
            paint[f"border{side}Color"] = color
    radii = {}
    for css, retained in _BOX_CORNERS:
        value = computed.get(f"border-{css}-radius", "")
        components = value.split()
        if len(components) > 1:
            raise BackendFailure(
                f"elliptical border radius {css} is not supported by the native materializer",
                status="unsupported_material", exit_code=4,
            )
        radius = _computed_length(value)
        if radius is None and box:
            percent = _computed_length(value, "%")
            if percent is not None:
                if (not math.isclose(box[2], box[3], rel_tol=0.0, abs_tol=1e-6)
                        and not _quantized_circle(computed, box)):
                    raise BackendFailure(
                        f"percentage border radius {css} is elliptical on a non-square box",
                        status="unsupported_material", exit_code=4,
                    )
                radius = min(box[2:]) * percent / 100
        if radius and radius > 0:
            radii[f"border{retained}Radius"] = radius
    if len(radii) == 4 and len(set(radii.values())) == 1:
        paint["borderRadius"] = next(iter(radii.values()))
    else:
        paint.update(radii)
    if paint:
        properties["paint"] = paint


def _promote_page_background(root: dict[str, Any], document_canvas: str | None = None) -> None:
    html_node = next((child for child in root["children"] if child["name"] == "html"), None)
    if html_node is None:
        return
    source = html_node["properties"]
    computed = source.get("computedStyles", {})
    color = _computed_color(computed.get("background-color", ""))
    if (computed.get("background-image", "none") == "none" and
            color and len(color) == 9 and color.endswith("00")):
        body = next((child for child in html_node["children"] if child["name"] == "body"), None)
        if body is not None:
            source = body["properties"]
    paint = source.get("paint", {})
    background = {key: paint.pop(key) for key in ("backgroundColor", "backgroundGradients")
                  if key in paint}
    source_styles = source.get("computedStyles", {})
    source_color = _computed_color(source_styles.get("background-color", ""))
    if (not background and source_color and len(source_color) == 9 and
            source_color.endswith("00") and
            source_styles.get("background-image", "none") == "none"):
        if document_canvas:
            canvas = _computed_color(document_canvas)
            if canvas and len(canvas) == 7:
                background["backgroundColor"] = canvas
        else:
            html_scheme = computed.get("color-scheme", "normal")
            if html_scheme in {"normal", "light", "only light"}:
                background["backgroundColor"] = "#ffffff"
    if background:
        root["properties"]["paint"] = background


def _lower_uniform_dashed_border(node: dict[str, Any]) -> None:
    if node["kind"] != "view" or node["name"] == "svg":
        return
    properties = node["properties"]
    styles = properties.get("computedStyles", {})
    layout = properties.get("layout", {})
    width, height = layout.get("width", 0), layout.get("height", 0)
    sides = ("top", "right", "bottom", "left")
    if not all(styles.get(f"border-{side}-style") == "dashed" for side in sides):
        return
    widths = {_computed_length(styles.get(f"border-{side}-width", "")) for side in sides}
    colors = {_computed_color(styles.get(f"border-{side}-color", "")) for side in sides}
    if len(widths) != 1 or len(colors) != 1:
        return
    stroke, color = next(iter(widths)), next(iter(colors))
    if not stroke or not color or not 0 < stroke < min(width, height):
        return
    paint = properties.get("paint", {})
    if any(f"border{corner}Radius" in paint for _, corner in _BOX_CORNERS):
        return
    inset = stroke / 2
    radius = max(0, min(paint.get("borderRadius", 0), width / 2, height / 2) - inset)
    left, top, right, bottom = inset, inset, width - inset, height - inset
    if radius:
        arc = f"A{radius:g} {radius:g} 0 0 1 "
        path = (f"M{left + radius:g} {top:g}H{right - radius:g}{arc}{right:g} {top + radius:g}"
                f"V{bottom - radius:g}{arc}{right - radius:g} {bottom:g}"
                f"H{left + radius:g}{arc}{left:g} {bottom - radius:g}"
                f"V{top + radius:g}{arc}{left + radius:g} {top:g}Z")
    else:
        path = f"M{left:g} {top:g}H{right:g}V{bottom:g}H{left:g}Z"
    identity = node.get("semanticId") or node["sourceId"]
    node["children"].insert(0, {
        "sourceId": f"browser-dashed-border-{identity}",
        "kind": "path",
        "properties": {
            "layout": {"x": 0, "y": 0, "width": width, "height": height},
            "path": {"d": path, "fill": "none", "stroke": color, "strokeWidth": stroke,
                     "strokeDasharray": [3 * stroke, 2 * stroke]},
        },
        "children": [],
    })


def _lower_native_form_state(snapshot: dict[str, Any], nodes: dict[str, Any],
                             source_nodes: list[dict[str, Any] | None]) -> None:
    """Retain native form values from the settled browser rather than HTML defaults."""
    checks = nodes.get("inputChecked", {})
    values = nodes.get("inputValue", {})
    if not isinstance(checks, dict) or not isinstance(values, dict):
        raise BackendFailure("DOMSnapshot form state is malformed", status="test_failed")
    checked = checks.get("index", [])
    indices, strings = values.get("index", []), values.get("value", [])
    if (not isinstance(checked, list) or not isinstance(indices, list) or
            not isinstance(strings, list) or len(indices) != len(strings) or
            any(type(index) is not int or not 0 <= index < len(source_nodes)
                for index in [*checked, *indices])):
        raise BackendFailure("DOMSnapshot form state is malformed", status="test_failed")
    checked_nodes = set(checked)
    value_by_node = dict(zip(indices, strings))
    forms_by_id = {}
    form_ancestors = []
    for index, node in enumerate(source_nodes):
        parent = nodes["parentIndex"][index]
        form_ancestors.append(
            form_ancestors[parent] if type(parent) is int and 0 <= parent < index else None
        )
        if node is not None and node["name"] == "form":
            form_ancestors[index] = index
            form_id = node["properties"]["attributes"].get("id")
            if form_id:
                forms_by_id.setdefault(form_id, index)
    for index, node in enumerate(source_nodes):
        if node is None:
            continue
        attributes = node["properties"].get("attributes")
        if attributes is None:
            continue
        # These attributes are written by capture, so source markup cannot
        # override the observed state or turn an arbitrary node into a widget.
        for field in (
            "native_theme", "ua_control", "ua_disabled", "ua_accent", "ua_color_scheme",
            "ua_min", "ua_max", "ua_step", "ua_value", "ua_checked", "ua_radio_group",
        ):
            attributes.pop(field, None)
        if node["name"] != "input":
            continue
        kind = attributes.get("type", "").lower()
        if kind not in {"range", "checkbox", "radio"}:
            continue
        styles = node["properties"].get("computedStyles", {})
        if styles.get("appearance", "auto") == "none":
            continue
        attributes.update(native_theme="native", ua_control=kind)
        if "disabled" in attributes:
            attributes["ua_disabled"] = ""
        for css, key in (("accent-color", "ua_accent"), ("color-scheme", "ua_color_scheme")):
            if styles.get(css) and styles[css] != "auto":
                attributes[key] = styles[css]
        if kind == "range":
            for field in ("min", "max", "step"):
                if field in attributes:
                    attributes["ua_" + field] = attributes[field]
            if index in value_by_node:
                attributes["ua_value"] = _snapshot_string(snapshot, value_by_node[index], "range input value")
        else:
            attributes["ua_checked"] = "1" if index in checked_nodes else "0"
            if kind == "radio" and attributes.get("name"):
                owner = (forms_by_id.get(attributes["form"]) if "form" in attributes
                         else form_ancestors[index])
                attributes["ua_radio_group"] = json.dumps(
                    [owner, attributes["name"]], separators=(",", ":")
                )


def lower_dom_snapshot(
    snapshot: dict[str, Any], *, settled_snapshot: dict[str, Any], screenshot: dict[str, Any],
    interaction_evidence: list[dict[str, Any]] | None = None,
    canvas_captures: dict[int, dict[str, Any]] | None = None,
    authored_events: list[list[Any]] | None = None,
    document_canvas: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Lower Chrome's bounded DOMSnapshot into the browser capture source model."""
    documents = snapshot.get("documents")
    if not isinstance(documents, list) or len(documents) != 1 or not isinstance(documents[0], dict):
        raise BackendFailure("DOMSnapshot must contain exactly one document", status="test_failed")
    document = documents[0]
    nodes = document.get("nodes")
    if not isinstance(nodes, dict):
        raise BackendFailure("DOMSnapshot document omitted nodes", status="test_failed")
    node_types = nodes.get("nodeType")
    parents = nodes.get("parentIndex")
    if not isinstance(node_types, list) or not isinstance(parents, list) or len(node_types) != len(parents):
        raise BackendFailure("DOMSnapshot node arrays are malformed", status="test_failed")
    if not node_types or len(node_types) > MAX_CAPTURE_NODES:
        raise BackendFailure("DOMSnapshot node count is outside the bounded range", status="test_failed")
    records, observed_urls = _localize_snapshot_data_urls(snapshot)
    canvas_assets = _localize_canvas_screenshots(canvas_captures, records)
    layout = document.get("layout")
    layout_indices = layout.get("nodeIndex") if isinstance(layout, dict) else None
    laid_out_nodes = (
        {index for index in layout_indices if isinstance(index, int)}
        if isinstance(layout_indices, list) else set()
    )
    event_by_index: dict[int, list[str]] = {}
    authored_event_status = "not-captured"
    if authored_events is not None:
        indices = [index for index, kind in enumerate(node_types) if kind == 1]
        if len(indices) == len(authored_events) and all(
                _snapshot_node_value(snapshot, nodes, "nodeName", index).lower() == row[0].lower()
                for index, row in zip(indices, authored_events)):
            authored_event_status = "captured"
            # Display-contents elements have no layout row but can own gestures.
            event_by_index = {index: row[1] for index, row in zip(indices, authored_events)
                              if row[1]}
        else:
            authored_event_status = "unmatched-dom"
    source_nodes: list[dict[str, Any] | None] = [None] * len(node_types)
    included: set[int] = set()
    for index, node_type in enumerate(node_types):
        if node_type not in {1, 3, 9, 11}:
            continue
        name = _snapshot_node_value(snapshot, nodes, "nodeName", index)
        # Inline source without a layout row belongs in the raw capture evidence,
        # not in the design's text nodes. A displayed script or style still
        # goes through the same validation as other visible text.
        if node_type == 3 and index not in laid_out_nodes:
            parent = parents[index]
            if (type(parent) is int and 0 <= parent < len(node_types) and
                    node_types[parent] == 1 and
                    _snapshot_node_value(snapshot, nodes, "nodeName", parent).lower()
                    in {"script", "style"}):
                continue
        value = _snapshot_node_value(snapshot, nodes, "nodeValue", index)
        properties: dict[str, Any] = {"domNodeIndex": index}
        if node_type == 1:
            properties["tagName"] = name.lower()
            attributes = nodes.get("attributes")
            attr_values = attributes[index] if isinstance(attributes, list) and index < len(attributes) else []
            if not isinstance(attr_values, list) or len(attr_values) % 2:
                raise BackendFailure("DOMSnapshot attributes are malformed", status="test_failed")
            attr_map: dict[str, str] = {}
            refs: list[str] = []
            for pair in range(0, len(attr_values), 2):
                key = _snapshot_string(snapshot, attr_values[pair], f"attribute name[{index}]")
                attr = _snapshot_string(
                    snapshot, attr_values[pair + 1], f"attribute value[{index}]", allow_absent=True
                )
                replaced, found = _replace_data_urls(attr, records)
                attr_map[key] = replaced
                refs.extend(found)
            properties["attributes"] = attr_map
            if index in event_by_index:
                properties["authoredEvents"] = event_by_index[index]
            if refs:
                properties["assetRefs"] = sorted(set(refs))
        elif node_type == 3 and value:
            properties["domNodeIndex"] = index
        canvas_asset = (canvas_assets.get(index)
                        if node_type == 1 and name.lower() in {"canvas", "img", "svg"} else None)
        raw: dict[str, Any] = {
            "sourceId": f"dom-{index}",
            "kind": "image" if canvas_asset else ("text" if node_type == 3 else "view"),
            "name": name.lower() if name else ("Document" if node_type == 9 else "node"),
            "properties": properties,
            "children": [],
        }
        if node_type == 3 and value:
            raw["text"] = value[:MAX_CAPTURE_ATTRIBUTE_BYTES]
        if node_type == 1:
            role = properties["attributes"].get("role") or properties["attributes"].get("aria-role")
            semantic_id = properties["attributes"].get("data-vellum-id")
            if isinstance(role, str) and role:
                raw["role"] = role[:256]
            if isinstance(semantic_id, str) and semantic_id:
                raw["semanticId"] = semantic_id[:256]
                # An explicit application identity is more durable than the
                # transient DOM index and therefore takes the canonical
                # semantic-identity path.
                raw.pop("sourceId", None)
            else:
                raw["sourceId"] = f"dom-{index}"
            if canvas_asset:
                # Native image nodes name their pixels by content hash, the
                # key the bundler and app host use for packaged PNGs.
                properties["assetRefs"] = [canvas_asset["uri"]]
                properties["image"] = {"source": canvas_asset["contentHash"], "fit": "fill"}
        source_nodes[index] = raw
        included.add(index)
    if isinstance(layout, dict):
        boxes = _snapshot_layout_boxes(layout, included)
        layout_styles = layout.get("styles")
        layout_text = layout.get("text")
        transformed_labels: dict[int, str | None] = {}
        if layout_indices is not None or layout_styles is not None:
            if not isinstance(layout_indices, list) or not isinstance(layout_styles, list) or len(layout_indices) != len(layout_styles):
                raise BackendFailure("DOMSnapshot layout arrays are malformed", status="test_failed")
            for row_index, node_index in enumerate(layout_indices):
                if not isinstance(node_index, int) or node_index not in included:
                    raise BackendFailure("DOMSnapshot layout references an invalid node", status="test_failed")
                row = layout_styles[row_index]
                if not isinstance(row, list) or len(row) > len(CAPTURE_STYLE_NAMES):
                    raise BackendFailure("DOMSnapshot computed styles are malformed", status="test_failed")
                computed: dict[str, str] = {}
                refs: list[str] = []
                for style_index, string_index in enumerate(row):
                    value = _snapshot_string(
                        snapshot, string_index, f"computed style[{node_index}]", allow_absent=True
                    )
                    replaced, found = _replace_data_urls(value, records)
                    key = CAPTURE_STYLE_NAMES[style_index]
                    if key in _CAPTURE_DEFAULT_STYLES and replaced in ("", _CAPTURE_DEFAULT_STYLES[key]):
                        continue
                    computed[key] = replaced
                    refs.extend(found)
                node = source_nodes[node_index]
                assert node is not None
                if node["kind"] == "text" and computed.get("text-transform") and layout_text is not None:
                    if not isinstance(layout_text, list) or len(layout_text) != len(layout_indices):
                        raise BackendFailure("DOMSnapshot layout text is malformed", status="test_failed")
                    rendered = _snapshot_string(snapshot, layout_text[row_index], "layout text", allow_absent=True)
                    if rendered and transformed_labels.setdefault(node_index, rendered) != rendered:
                        transformed_labels[node_index] = None
                node["properties"]["computedStyles"] = computed
                _lower_computed_material(node, computed, boxes.get(node_index))
                if refs:
                    existing = source_nodes[node_index]["properties"].get("assetRefs", [])  # type: ignore[index]
                    source_nodes[node_index]["properties"]["assetRefs"] = sorted(set(existing + refs))  # type: ignore[index]
            # Chromium already applied language-specific case mappings. Keep
            # the DOM value for missing or ambiguous layout fragments.
            for index, label in transformed_labels.items():
                if label:
                    source_nodes[index]["text"] = label  # type: ignore[index]
    else:
        boxes = {}
    if not included:
        raise BackendFailure("DOMSnapshot contained no lowerable nodes", status="test_failed")
    root_index = next((index for index in sorted(included) if node_types[index] == 9), min(included))
    tree_children: dict[int, list[int]] = {}
    # A captured canvas paints its own pixels. Its fallback content is never
    # rendered by the browser, and an image node takes no children.
    inside_image: set[int] = set()
    for index in sorted(included):
        if index == root_index:
            continue
        parent = parents[index]
        while isinstance(parent, int) and parent >= 0 and parent not in included:
            parent = parents[parent] if parent < len(parents) else -1
        if not isinstance(parent, int) or parent < 0 or parent == index:
            parent = root_index
        if parent in inside_image or source_nodes[parent]["kind"] == "image":  # type: ignore[index]
            inside_image.add(index)
            continue
        source_nodes[parent]["children"].append(source_nodes[index])  # type: ignore[index]
        tree_children.setdefault(parent, []).append(index)
    _lower_layout_boxes(source_nodes, tree_children, root_index, boxes)
    _lower_native_form_state(snapshot, nodes, source_nodes)
    for index in included - inside_image:
        _lower_uniform_dashed_border(source_nodes[index])
    assets = [record["asset"] for record in records.values()]
    assets.sort(key=lambda item: item["id"])
    evidence = {
        "schema": "vellum.browser-capture-evidence.v1",
        "interactionEvidence": interaction_evidence or [],
        "authoredEventStatus": authored_event_status,
        "authoredEventCandidates": [
            {"domNodeIndex": index, "events": events} for index, events in event_by_index.items()
        ],
        "domNodeCount": len(included),
        "observedDataUrls": observed_urls,
        "localizedAssets": [
            {**record["asset"], "data": record["bytes"]}
            for record in sorted(records.values(), key=lambda item: item["asset"]["id"])
        ],
        "settledSnapshot": settled_snapshot,
        "screenshot": screenshot,
    }
    root = source_nodes[root_index]
    assert root is not None
    anchor_text_alignment(root)
    _promote_page_background(root, document_canvas)
    root["properties"]["captureEvidence"] = evidence
    return root, assets, evidence


# Chrome gives each text node a box exactly as wide as its string, placed where
# the page's layout put it. The alignment lives in an ancestor: the first box
# wider than the text. A label is anchored only when the measured gaps and that
# box's style agree. When they do not, it stays left-aligned and is reported.
# Gaps that differ by no more than this, in CSS pixels, are equal.
TOLERANCE = 2.0
_CENTRE = {"center", "-webkit-center"}
# Chrome 159 computes `flex-end` as `flow-end`.
_END = {"right", "end", "-webkit-right", "flex-end", "flow-end"}


def _styles(node: dict[str, Any]) -> dict[str, str]:
    return node.get("properties", {}).get("computedStyles", {})


def _box(node: dict[str, Any]) -> dict[str, float] | None:
    layout = node.get("properties", {}).get("layout", {})
    return layout if "width" in layout and "x" in layout else None


def _px(styles: dict[str, str], key: str) -> float:
    value = styles.get(key, "")
    try:
        return float(value[:-2]) if value.endswith("px") else 0.0
    except ValueError:
        return 0.0


def _content(node: dict[str, Any]) -> tuple[float, float]:
    """The content box's left inset and width inside the border box."""
    styles = _styles(node)
    left = _px(styles, "padding-left") + _px(styles, "border-left-width")
    right = _px(styles, "padding-right") + _px(styles, "border-right-width")
    return left, max(0.0, _box(node)["width"] - left - right)  # type: ignore[index]


def _rendered(node: dict[str, Any]) -> list[dict[str, Any]]:
    # A child with no area takes no room on its line.
    return [child for child in node.get("children", [])
            if (box := _box(child)) is not None and box["width"] > 0 and box["height"] > 0]


def _stacks_centred(node: dict[str, Any], child: dict[str, Any]) -> bool:
    """Whether `node` centres `child` above or below its other children."""
    mine = _box(child)
    others = [other for other in _rendered(node) if other is not child]
    if any(_box(other)["y"] < mine["y"] + mine["height"] and  # type: ignore[index]
           mine["y"] < _box(other)["y"] + _box(other)["height"] for other in others):  # type: ignore[index]
        return False
    styles = _styles(node)
    if styles.get("display", "block") in {"flex", "inline-flex"}:
        return (styles.get("flex-direction", "row").startswith("column")
                and styles.get("align-items") == "center")
    return styles.get("text-align") in _CENTRE


def _classify(text: dict[str, Any], ancestors: list[dict[str, Any]]) -> tuple[str, float, float] | str | None:
    """(align, x, width) in the text node's parent, a reason, or None for left."""
    box = _box(text)
    styles = _styles(text)
    width = box["width"]  # type: ignore[index]
    size = _px(styles, "font-size") or 16.0
    wrapped = box["height"] > size * 1.8  # type: ignore[index]
    offset = box["x"]  # type: ignore[index]
    child = text
    container = None
    for node_index in range(len(ancestors) - 1, -1, -1):
        node = ancestors[node_index]
        if _box(node) is None:
            break
        inset, content = _content(node)
        alone = len(_rendered(node)) == 1
        # A box only as wide as this label says nothing about its alignment,
        # also when it centres narrower siblings above or below it.
        if abs(content - width) <= 0.75 and (alone or _stacks_centred(node, child)):
            node_styles = _styles(node)
            node_align = node_styles.get("text-align", "start")
            node_display = node_styles.get("display", "block")
            flex_ancestor = any(_styles(part).get("display") in
                                {"flex", "inline-flex", "grid", "inline-grid"}
                                for part in ancestors)
            if (alone and node_align in _CENTRE | _END and child is text and
                    flex_ancestor):
                for outer in reversed(ancestors[:node_index]):
                    outer_child = node
                    outer_box = _box(outer)
                    mine = _box(outer_child)
                    if outer_box is None or mine is None:
                        break
                    if any(_box(other)["y"] < mine["y"] + mine["height"] and
                           mine["y"] < _box(other)["y"] + _box(other)["height"]
                           for other in _rendered(outer) if other is not outer_child):
                        return "it shares its line with other content"
                    outer_child = outer
            if (alone and node_align in _CENTRE | _END and
                    node_display not in {"flex", "inline-flex", "grid", "inline-grid"} and
                    child is text and node_index == len(ancestors) - 1 and
                    not any(_styles(part).get("display") in
                            {"flex", "inline-flex", "grid", "inline-grid"}
                            for part in ancestors)):
                if any(key in _styles(part) for part in [*ancestors, text]
                       for key in ("transform", "rotate", "scale", "zoom")):
                    return "inside a CSS transform"
                # Check the enclosing line before accepting a shrink-wrapped box.
                # Coordinates are relative to each parent, so compare siblings
                # with the immediate child at each level.
                outer_child = node
                for outer in reversed(ancestors[:node_index]):
                    outer_box = _box(outer)
                    mine = _box(outer_child)
                    if outer_box is None or mine is None:
                        break
                    if any(_box(other)["y"] < mine["y"] + mine["height"] and
                           mine["y"] < _box(other)["y"] + _box(other)["height"]
                           for other in _rendered(outer) if other is not outer_child):
                        return "it shares its line with other content"
                    if outer_box["width"] > mine["width"] + 0.75:
                        break
                    outer_child = outer
                return ("center" if node_align in _CENTRE else "end",
                        offset, content)
            offset += _box(node)["x"]  # type: ignore[index]
            child = node
            continue
        container = node
        break
    if container is None:
        return None

    inset, content = _content(container)
    left = offset - inset
    right = content - left - width
    style = _styles(container)
    # Alignment is inherited: a capture that lists no value on the text itself
    # takes the one of its container.
    text_align = styles.get("text-align") or style.get("text-align", "start")
    display = style.get("display", "block")
    flex = display in {"flex", "inline-flex"}
    column = flex and style.get("flex-direction", "row").startswith("column")
    row = flex and not column
    grid = display in {"grid", "inline-grid"}
    justify = style.get("justify-content", "normal")
    align = style.get("align-items", "normal")
    items = style.get("justify-items", "normal")

    centred = ((column and align == "center") or (row and justify == "center")
               or (grid and (items == "center" or justify == "center"))
               or (not flex and not grid and text_align in _CENTRE))
    ended = ((column and align in _END) or (row and justify in _END)
             or (grid and (items in _END or justify in _END))
             or (not flex and not grid and text_align in _END))
    # A flex item that fills its line still aligns its own text.
    if child is not text and abs(content - _box(child)["width"]) <= 0.75:  # type: ignore[index]
        centred = centred or text_align in _CENTRE
        ended = ended or text_align in _END

    mine = _box(child)
    beside = [
        other for other in _rendered(container) if other is not child
        and _box(other)["y"] < mine["y"] + mine["height"]  # type: ignore[index]
        and mine["y"] < _box(other)["y"] + _box(other)["height"]]  # type: ignore[index]
    last = bool(beside) and all(_box(other)["x"] + _box(other)["width"] <= mine["x"] + 0.75  # type: ignore[index]
                                for other in beside)
    if row and justify == "space-between" and last:
        ended = True

    symmetric = left > TOLERANCE / 2 and abs(left - right) <= TOLERANCE
    flush_end = left > TOLERANCE and abs(right) <= TOLERANCE
    transformed = any(key in _styles(node) for node in [*ancestors, text]
                      for key in ("transform", "rotate", "scale", "zoom"))
    if transformed:
        return "inside a CSS transform" if symmetric or flush_end else None
    if beside and (centred or ended or text_align in _CENTRE | _END):
        return "it shares its line with other content"
    if wrapped:
        if centred or text_align in _CENTRE:
            return ("center", box["x"] + width / 2 - content / 2, content)  # type: ignore[index]
        if ended or text_align in _END:
            return ("end", box["x"] + width - content, content)  # type: ignore[index]
        return None

    span = content
    if centred and symmetric and not beside:
        return ("center", box["x"] + width / 2 - span / 2, span)  # type: ignore[index]
    if ended and flush_end and not beside:
        return ("end", box["x"] + width - span, span)  # type: ignore[index]
    if symmetric:
        return "it shares its line with other content" if beside else "the gaps are even but no style centres it"
    if flush_end and not beside:
        return "it touches the right edge but no style right-aligns it"
    return None


def _walk(root: dict[str, Any]) -> Iterator[tuple[dict[str, Any], list[dict[str, Any]]]]:
    pending: list[tuple[dict[str, Any], list[dict[str, Any]]]] = [(root, [])]
    while pending:
        node, ancestors = pending.pop()
        if node.get("kind") == "text":
            if _box(node) is not None and node.get("text", "").strip():
                yield node, ancestors
            continue
        chain = [*ancestors, node]
        pending.extend((child, chain) for child in reversed(node.get("children", [])))


def anchor_text_alignment(root: dict[str, Any]) -> None:
    """Record on each centred or right-aligned label the box it aligns within."""
    for node, ancestors in _walk(root):
        found = _classify(node, ancestors)
        if isinstance(found, tuple):
            align, x, width = found
            # The label's own box is kept so the runtime can tell whether the
            # application has since moved or resized it.
            own = node["properties"]["layout"]
            node["properties"].setdefault("text", {})["anchor"] = {
                "align": align, "x": round(x, 4), "width": round(width, 4), "text": node["text"],
                "boxX": own.get("x", 0), "boxWidth": own.get("width", 0)}


def unclear_alignment(root: dict[str, Any]) -> list[tuple[str, str]]:
    """Labels that look aligned but were left as they are, with the reason."""
    found = []
    for node, ancestors in _walk(root):
        result = _classify(node, ancestors)
        if isinstance(result, str):
            found.append((node["text"].strip()[:40], result))
    return found


def browser_capture_loss_diagnostics(root: dict[str, Any]) -> list[dict[str, Any]]:
    """Report visible browser content that lowered to generic native views."""
    def button_label(node: dict[str, Any]) -> str:
        attributes = node["properties"].get("attributes", {})
        label = attributes.get("aria-label") or attributes.get("title")
        if label:
            return label.strip()[:160]
        text = []
        pending = [node]
        while pending:
            child = pending.pop()
            if child.get("kind") == "text" and child.get("text", "").strip():
                text.append(child["text"].strip())
            pending.extend(reversed(child.get("children", [])))
        return " ".join(text)[:160]

    counts = {"svg": 0, "button": 0}
    lost_masks = 0
    lost_box_shadows = 0
    buttons = []
    controls = []
    pending = [(root, 0, 0)]
    while pending:
        node, parent_x, parent_y = pending.pop()
        properties = node.get("properties", {})
        layout = properties.get("layout", {})
        x, y = parent_x + layout.get("x", 0), parent_y + layout.get("y", 0)
        pending.extend((child, x, y) for child in reversed(node.get("children", [])))
        styles = properties.get("computedStyles", {})
        if (styles.get("mask") and not properties.get("paint", {}).get("clipPath")
                and styles.get("visibility") not in {"hidden", "collapse"}
                and layout.get("width", 0) > 0 and layout.get("height", 0) > 0):
            lost_masks += 1
        if node.get("kind") != "view":
            continue
        name = node.get("name")
        shadow = styles.get("box-shadow", "none")
        if layout.get("width", 0) > 0 and layout.get("height", 0) > 0 and shadow != "none":
            lost_box_shadows += len(_css_components(shadow)) - len(
                properties.get("paint", {}).get("boxShadow", []))
        attributes = properties.get("attributes", {})
        input_type = attributes.get("type", "").lower()
        if (name == "input" and input_type in {"range", "checkbox", "radio"} and
                "disabled" not in attributes and
                styles.get("visibility") not in {"hidden", "collapse"} and
                layout.get("width", 0) > 0 and layout.get("height", 0) > 0):
            controls.append({"type": input_type, "domNodeIndex": properties.get("domNodeIndex")})
        role = attributes.get("role", "").split()
        category = "button" if name == "button" or role[:1] == ["button"] else name
        if category not in counts:
            continue
        if styles and styles.get("visibility") not in {"hidden", "collapse"}:
            counts[category] += 1
            if category == "button" and len(buttons) < 32:
                detail = {"domNodeIndex": properties.get("domNodeIndex")}
                if node.get("semanticId"):
                    detail["semanticId"] = node["semanticId"]
                if layout:
                    detail["bounds"] = {**layout, "x": x, "y": y}
                label = button_label(node)
                if label:
                    detail["label"] = label
                buttons.append(detail)
    losses = []
    if unclear := unclear_alignment(root):
        shown = "; ".join(f'"{label}" ({reason})' for label, reason in unclear[:8])
        losses.append({
            "code": "browser-text-alignment-unclear",
            "severity": "warning",
            "disposition": "unsupported",
            "message": f"{len(unclear)} labels stay left-aligned when their text changes: {shown}.",
        })
    if lost_masks:
        losses.append({
            "code": "browser-mask-unmaterialized",
            "severity": "warning",
            "disposition": "unsupported",
            "message": f"{lost_masks} visible CSS masks have no native clip.",
        })
    if lost_box_shadows:
        losses.append({
            "code": "browser-box-shadow-unmaterialized",
            "severity": "warning",
            "disposition": "unsupported",
            "message": f"{lost_box_shadows} browser box shadow layers have no native paint.",
        })
    if counts["svg"]:
        losses.append({
            "code": "browser-svg-paint-unmaterialized",
            "severity": "warning",
            "disposition": "unsupported",
            "message": f"{counts['svg']} visible inline SVG roots have no native SVG paint.",
        })
    if counts["button"]:
        losses.append({
            "code": "browser-button-behavior-unmaterialized",
            "severity": "warning",
            "disposition": "web-only",
            "message": f"{counts['button']} visible browser buttons have no imported native button behavior.",
            "detail": buttons,
        })
    if controls:
        losses.append({
            "code": "browser-form-control-unmaterialized",
            "severity": "warning",
            "disposition": "unsupported",
            "message": f"{len(controls)} browser form controls have no native control semantics.",
            "detail": controls[:32],
        })
    return losses


def run_chrome_scenario(
    url: str,
    received: Any,
    *,
    chrome: str | None = None,
    profile_factory: Any = tempfile.TemporaryDirectory,
    process_factory: Any = subprocess.Popen,
) -> None:
    browser_executable = chrome or chrome_path()
    with profile_factory(prefix="vellum-web-chrome-") as profile:
        if Path(profile).is_dir():
            os.chmod(profile, 0o700)
        with CdpAdmission(str(Path(profile) / "vellum-cdp.sock")) as cdp:
            process = process_factory([
                browser_executable, *headless_mode_arguments(browser_executable),
                "--disable-gpu-sandbox",
                "--no-first-run", "--disable-background-networking",
                *cdp.chrome_arguments(),
                f"--user-data-dir={profile}", url,
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True,
                start_new_session=os.name == "posix")
            process_group = (
                process.pid
                if os.name == "posix" and isinstance(getattr(process, "pid", None), int)
                else None
            )
            try:
                if not received.wait(20):
                    raise BackendFailure(
                        "Browser scenario proof timed out",
                        status="test_failed",
                    )
            finally:
                stop_browser(process, process_group=process_group)


# Per-response bound for capture commands once the session is connected.
# Sized from fleet timings (VELLUM_CDP_TIMING_LOG); see the GPU proof's HTML
# import step.
CAPTURE_COMMAND_TIMEOUT = 30.0


class _CaptureFontLinks(HTMLParser):
    """Locate real stylesheet links without rewriting scripts or source files."""

    def __init__(self, source: str):
        super().__init__()
        self.offsets = [0, *(match.end() for match in re.finditer("\n", source))]
        self.links: list[tuple[int, int, set[str]]] = []
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        values = dict(attrs)
        href = values.get("href") or ""
        if (values.get("rel") != "stylesheet" or "integrity" in values or
                not href.startswith("https://fonts.googleapis.com/css2?")):
            return
        query = parse_qs(href.partition("?")[2])
        if set(query) - {"family", "display"}:
            return
        families = {value.partition(":")[0] for value in query.get("family", ())}
        line, column = self.getpos()
        start = self.offsets[line - 1] + column
        raw = self.get_starttag_text()
        token = html.escape(href, quote=False) if "&amp;" in raw else href
        if raw.count(token) == 1:
            offset = start + raw.index(token)
            self.links.append((offset, offset + len(token), families))


def _capture_font_resources(entry: Path, font: Path) -> dict[str, bytes]:
    """Serve packaged native faces offline, retaining DOM indices for overlays."""
    if not font.is_file() or entry.stat().st_size > 16 * 1024 * 1024:
        return {}
    data = entry.read_bytes()
    if b"fonts.googleapis.com/css2?" not in data:
        return {}
    source = data.decode("utf-8")
    links = _CaptureFontLinks(source).links
    if not links:
        return {}
    # Only the packaged faces can be selected. No path comes from the document.
    faces = {"Inter": font, "JetBrains Mono": font.with_name("JetBrainsMono-Regular.ttf")}
    resources = {}
    stylesheets = {}
    chunks = []
    cursor = 0
    for start, end, requested in links:
        selected = tuple(family for family, path in faces.items()
                         if family in requested and path.is_file())
        if not selected:
            continue
        if selected not in stylesheets:
            css = b"".join(
                f"@font-face{{font-family:'{family}';font-weight:400;src:url(data:font/ttf;base64,".encode()
                + base64.b64encode(faces[family].read_bytes()) + b") format('truetype')}"
                for family in selected)
            name = "/.vellum-" + hashlib.sha256(css).hexdigest() + ".css"
            resources[name] = css
            stylesheets[selected] = name
        chunks.extend((source[cursor:start], stylesheets[selected]))
        cursor = end
    if resources:
        chunks.append(source[cursor:])
        resources["entry"] = "".join(chunks).encode("utf-8")
    return resources


def run_chrome_interaction_capture(
    build: Path, plan: dict[str, Any], *, chrome: str | None = None,
    profile_factory: Any = tempfile.TemporaryDirectory,
    process_factory: Any = subprocess.Popen, entry: str = "index.html",
    source_metadata: dict[str, Any] | None = None,
    capture_viewport: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """Execute a bounded CDP plan and retain its live capture envelope."""
    if capture_viewport is not None and (
        len(capture_viewport) != 2 or
        any(type(size) is not int or not 1 <= size <= 4096 for size in capture_viewport)
    ):
        raise BackendFailure("Capture viewport must contain two bounded dimensions",
                             status="invalid_project")
    entry_path = safe_relative(build, entry, "capture entry")
    if not entry_path.is_file() or entry_path.is_symlink():
        raise BackendFailure("Capture entry is missing or not a regular file", status="invalid_project")
    entry_name = entry_path.relative_to(build.resolve()).as_posix()
    requested_viewport = plan.get("viewport")
    if capture_viewport is not None:
        width, height = capture_viewport
        explicit_viewport = {"width": width, "height": height}
        if requested_viewport is not None and requested_viewport != explicit_viewport:
            raise BackendFailure("Capture viewport differs from the interaction plan",
                                 status="invalid_project")
        requested_viewport = explicit_viewport
    if source_metadata is not None:
        if not isinstance(source_metadata, dict):
            raise BackendFailure("Capture source metadata must be an object", status="invalid_project")
        unknown_metadata = set(source_metadata) - {
            "producer", "fingerprint", "preflightSchema", "dependencies", "entry",
        }
        if unknown_metadata:
            raise BackendFailure("Capture source metadata contains unknown fields", status="invalid_project")
    browser_executable = chrome or chrome_path()
    exact_browser_version = browser_version(Path(browser_executable))
    resources = {}
    if source_metadata and entry_path.suffix.lower() == ".html":
        root = Path(__file__).resolve().parents[1]
        for folder in ("assets/fonts", "sdk/share/vellum/fonts", "share/vellum/fonts"):
            font = root / folder / "Inter-Regular.ttf"
            if font.is_file():
                resources = _capture_font_resources(entry_path, font)
                break
    if resources:
        resources["/" + quote(entry_name, safe="/")] = resources.pop("entry")

    class CaptureHandler(SimpleHTTPRequestHandler):
        def send_head(self):
            path = self.path.partition("?")[0]
            if path not in resources:
                return super().send_head()
            data = resources[path]
            self.send_response(200)
            self.send_header("Content-Type", self.guess_type(path))
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return io.BytesIO(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0),
                                 lambda *args, **kwargs: CaptureHandler(
                                     *args, directory=str(build), **kwargs))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    entry_url = f"http://127.0.0.1:{server.server_port}/{quote(entry_name, safe='/')}"
    try:
        with profile_factory(prefix="vellum-web-capture-") as profile:
            if Path(profile).is_dir():
                os.chmod(profile, 0o700)
            process = process_factory([
                browser_executable, *headless_mode_arguments(browser_executable),
                "--disable-gpu-sandbox",
                "--no-first-run", "--disable-background-networking",
                *CdpAdmission.chrome_launch_arguments(),
                "--window-size=1280,720",
                f"--user-data-dir={profile}",
                "about:blank" if requested_viewport is not None else entry_url,
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True,
                start_new_session=os.name == "posix")
            process_group = (
                process.pid if os.name == "posix" and isinstance(getattr(process, "pid", None), int)
                else None
            )
            client: CdpClient | None = None
            discovery: dict[str, Any] = {}
            try:
                port = CdpAdmission.wait_for_desktop_port(profile)
                with CdpAdmission(("127.0.0.1", port)) as admission:
                    deadline = time.monotonic() + 20.0
                    last_error: Exception | None = None
                    while time.monotonic() < deadline:
                        candidate = CdpClient(admission.endpoint, timeout=2.0)
                        try:
                            discovery = candidate.discover()
                            candidate.connect()
                            client = candidate
                            break
                        except (CdpClientError, OSError) as error:
                            last_error = error
                            candidate.close()
                            time.sleep(0.05)
                    if client is None:
                        raise BackendFailure(
                            f"Browser CDP did not become ready: {last_error}",
                            status="test_failed",
                    )
                    # The 2 s bound above only paces the readiness poll. A
                    # capture command (DOM snapshot, screenshot) on a loaded
                    # VM can take longer than that with the browser healthy.
                    client.set_timeout(CAPTURE_COMMAND_TIMEOUT)
                    try:
                        if requested_viewport is not None:
                            client.command("Emulation.setDeviceMetricsOverride", {
                                **requested_viewport, "deviceScaleFactor": 1, "mobile": False,
                            })
                            client.navigate(entry_url)
                        else:
                            client.wait_for_document()
                        client.wait_for_dom()
                        if any(step["action"] in {"assert-text", "click", "drag", "focus", "input", "key"}
                               for step in plan["steps"]):
                            client.settle_idle()
                        evidence = client.execute_interaction_plan(plan)
                        settled_snapshot = client.settle_idle()
                        authored_events = client.capture_authored_events()
                        screenshot = client.capture_screenshot()
                        viewport = client.viewport()
                        canvas_captures = {}
                        capture_documents = settled_snapshot.get("documents", [])
                        capture_document = capture_documents[0] if capture_documents else {}
                        capture_nodes = capture_document.get("nodes", {})
                        capture_types = capture_nodes.get("nodeType", [])
                        capture_names = capture_nodes.get("nodeName", [])
                        canvas_indices = []
                        image_indices = []
                        static_svg_indices = []
                        capture_attrs = capture_nodes.get("attributes", [])
                        for node_index, node_type in enumerate(capture_types):
                            if node_type != 1 or node_index >= len(capture_names):
                                continue
                            node_name = _snapshot_string(
                                settled_snapshot, capture_names[node_index],
                                f"nodeName[{node_index}]", allow_absent=True,
                            ).lower()
                            if node_name == "canvas":
                                canvas_indices.append(node_index)
                            elif node_name == "img":
                                image_indices.append(node_index)
                            if node_name.lower() == "svg" and node_index < len(capture_attrs):
                                names = capture_attrs[node_index][::2]
                                if any(_snapshot_string(settled_snapshot, index, "SVG attribute")
                                       == "data-vellum-static-art" for index in names):
                                    static_svg_indices.append(node_index)
                        canvas_captures = _pair_canvas_captures(
                            canvas_indices, client.capture_canvas_data_urls(),
                        )
                        # Browser-painted images share the canvas asset path:
                        # both become hash-named PNG image nodes.
                        canvas_captures.update(_pair_canvas_captures(
                            image_indices, client.capture_image_data_urls(),
                        ))
                        if static_svg_indices:
                            svg_captures = _pair_canvas_captures(
                                static_svg_indices, client.capture_static_svg_data_urls())
                            if len(svg_captures) != len(static_svg_indices):
                                raise CdpClientError("Static SVG artwork capture was incomplete")
                            canvas_captures.update(svg_captures)
                        document_canvas = client.capture_document_canvas()
                    except CdpClientError as error:
                        raise BackendFailure(
                            f"Browser capture failed: {error}", status="test_failed",
                        ) from error
                    root, assets, capture_evidence = lower_dom_snapshot(
                        settled_snapshot,
                        settled_snapshot=settled_snapshot,
                        screenshot=screenshot,
                        interaction_evidence=evidence,
                        canvas_captures=canvas_captures,
                        authored_events=authored_events,
                        document_canvas=document_canvas,
                    )
                    browser = discovery.get("Browser")
                    if not isinstance(browser, str) or not browser:
                        raise BackendFailure("Browser CDP discovery omitted exact browser identity", status="test_failed")
                    capture_id = hashlib.sha256(json.dumps({
                        "plan": plan,
                        "browser": browser,
                        "browserVersion": exact_browser_version,
                        "viewport": viewport,
                        "evidence": evidence,
                        "settledSnapshot": settled_snapshot,
                        "screenshot": screenshot,
                        "root": root,
                        "assets": assets,
                        "sourceMetadata": source_metadata or {},
                    }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:32]
                    root["properties"]["captureEvidence"]["captureId"] = capture_id
                    source = {
                        "url": f"http://127.0.0.1:{server.server_port}/{quote(entry_name, safe='/')}",
                        "browser": browser,
                        "browserVersion": exact_browser_version,
                        "plan": plan["name"],
                    }
                    if source_metadata:
                        source.update(source_metadata)
                    return {
                        "schema": "vellum.browser-capture-envelope.v1",
                        "captureId": capture_id,
                        "source": source,
                        "viewport": viewport,
                        "root": root,
                        "assets": assets, "diagnostics": browser_capture_loss_diagnostics(root),
                    }
            finally:
                if client is not None:
                    client.close()
                stop_browser(process, process_group=process_group)
    finally:
        server.shutdown()
        thread.join(5)
        server.server_close()


def run_html_interaction_capture(
    source: Path, plan: dict[str, Any], *, chrome: str | None = None,
    profile_factory: Any = tempfile.TemporaryDirectory,
    process_factory: Any = subprocess.Popen,
) -> dict[str, Any]:
    """Stage and capture a raw HTML source through the isolated browser lane."""
    from vellum_html_source import stage_html_source

    with tempfile.TemporaryDirectory(prefix="vellum-html-source-") as temporary:
        staging = Path(temporary) / "tree"
        receipt = stage_html_source(source, staging)
        metadata = {
            "producer": receipt["producer"],
            "fingerprint": receipt["fingerprint"],
            "preflightSchema": receipt["schema"],
            "dependencies": receipt["dependencies"],
        }
        return run_chrome_interaction_capture(
            staging, plan, chrome=chrome, profile_factory=profile_factory,
            process_factory=process_factory, entry=str(receipt["entry"]),
            source_metadata=metadata,
        )


def stop_browser(
    process: subprocess.Popen[str], *, process_group: int | None = None,
    timeout: int = 5,
) -> None:
    """Stop the browser launcher and any helper retaining inherited resources."""
    if process_group is None:
        if process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout)
        return

    try:
        os.killpg(process_group, signal.SIGTERM)
    except ProcessLookupError:
        pass
    if process.poll() is None:
        try:
            process.wait(timeout)
        except subprocess.TimeoutExpired:
            pass
    try:
        os.killpg(process_group, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    if process.poll() is None:
        process.wait(timeout)


def run_scenario(
    build: Path, scenario: Path, *, expected_wasm_ids: list[str] | None = None
) -> dict[str, Any]:
    scenario_copy = build / "__vellum_scenario.json"
    shutil.copy2(scenario, scenario_copy)
    received = threading.Event()
    evidence: dict[str, Any] = {}

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, directory=str(build), **kwargs)
        def log_message(self, format: str, *args: object) -> None:
            pass
        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/__vellum_proof":
                self.send_error(404); return
            length = int(self.headers.get("content-length", "0"))
            value = json.loads(self.rfile.read(length))
            if isinstance(value, dict): evidence.update(value)
            self.send_response(204); self.end_headers(); received.set()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        run_chrome_scenario(
            f"http://127.0.0.1:{server.server_port}/index.html"
            "?vellum-scenario=/__vellum_scenario.json",
            received,
        )
    finally:
        server.shutdown(); thread.join(5)
        scenario_copy.unlink(missing_ok=True)
    validate_scenario_evidence(
        evidence, expected_wasm_ids=expected_wasm_ids,
        scenario=json.loads(scenario.read_text(encoding="utf-8")),
    )
    return evidence


def validate_scenario_document(scenario: dict[str, Any]) -> None:
    try:
        validate_shared_scenario_document(scenario)
    except ScenarioValidationError as error:
        status = (
            "unsupported_scenario_action"
            if str(error).startswith("Unsupported scenario action:")
            else "invalid_scenario"
        )
        raise BackendFailure(
            str(error), status=status
        ) from error


def scenario_path(context: dict[str, Any], value: str | None) -> Path:
    relative = value or "tests/scenarios/smoke.json"
    if not relative.endswith(".json") and "/" not in relative:
        relative = f"tests/scenarios/{relative}.json"
    path = safe_relative(context["root"], relative, "scenario")
    try:
        scenario = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise BackendFailure(
            f"Cannot read scenario at {path}: {error}",
            status="invalid_scenario",
        ) from error
    if not isinstance(scenario, dict):
        raise BackendFailure("Scenario must be an object", status="invalid_scenario")
    validate_scenario_document(scenario)
    return path


def interaction_plan_path(context: dict[str, Any], value: str | None) -> dict[str, Any]:
    path = safe_relative(context["root"], value, "interaction plan")
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
        return validate_interaction_plan(plan)
    except (OSError, json.JSONDecodeError, InteractionPlanError) as error:
        raise BackendFailure(f"Cannot read interaction plan at {path}: {error}", status="invalid_interaction_plan") from error


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def write_capture_artifact(envelope: dict[str, Any], output: Path) -> dict[str, Any]:
    """Write a browser capture's screenshot to `output` as a PNG file and
    describe the file written. The envelope carries the screenshot the
    browser returned; this is the only place it leaves the process."""
    try:
        screenshot = envelope["root"]["properties"]["captureEvidence"]["screenshot"]
        if screenshot.get("mimeType") != "image/png":
            raise ValueError("the capture is not a PNG")
        data = base64.b64decode(screenshot["data"], validate=True)
        if len(data) != screenshot.get("byteLength"):
            raise ValueError("the capture length differs from its record")
        if len(data) < 33 or not data.startswith(PNG_SIGNATURE) or data[12:16] != b"IHDR":
            raise ValueError("the capture is not a PNG")
        width, height = struct.unpack(">II", data[16:24])
        if not width or not height:
            raise ValueError("the capture has no pixels")
    except (KeyError, TypeError, AttributeError, ValueError, struct.error) as error:
        raise BackendFailure(f"Browser capture holds no usable screenshot: {error}",
                             status="capture_failed") from error
    output.parent.mkdir(parents=True, exist_ok=True)
    # Written beside the destination and moved into place, so a reader never
    # sees a partial file and a failed capture leaves any earlier one intact.
    partial = output.with_name(f".{output.name}.partial")
    try:
        partial.write_bytes(data)
        os.replace(partial, output)
    finally:
        partial.unlink(missing_ok=True)
    return {
        "output": str(output), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        "width": width, "height": height,
    }


def write_reproducible_archive(source: Path, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                for path in sorted(source.iterdir()):
                    info = tarfile.TarInfo(path.name); info.size = path.stat().st_size
                    info.mode = 0o644; info.mtime = 0; info.uid = info.gid = 0; info.uname = info.gname = ""
                    with path.open("rb") as handle: archive.addfile(info, handle)


def command_result(command: str, args: argparse.Namespace, context: dict[str, Any], sdk: Path) -> dict[str, Any]:
    if args.target != SUPPORTED_TARGET:
        raise BackendFailure(f"Target '{args.target}' is unavailable in the web backend",
                             status="unsupported_target", exit_code=4)
    if command == "build":
        built = build_app(context, sdk)
        return result(command, ok=True, status="built", message=f"Built {built['root']}",
                      data={"target": "web", **{key: str(value) if isinstance(value, Path) else value for key, value in built.items()}})
    if command == "test" or (command == "run" and args.no_window):
        built = ensure_build(context, sdk, getattr(args, "no_build", False))
        if getattr(args, "interaction_plan", None):
            if args.scenario:
                raise BackendFailure("--interaction-plan cannot be combined with --scenario", status="invalid_arguments", exit_code=2)
            envelope = run_chrome_interaction_capture(
                built["root"], interaction_plan_path(context, args.interaction_plan),
            )
            return result(command, ok=True, status="capture_passed", message="Browser interaction capture passed",
                          data={"target": "web", "build": str(built["root"]), "capture": envelope})
        expected_wasm_ids = [
            item["id"] for item in built.get("components", [])
            if isinstance(item, dict) and item.get("web") == "wasm"
        ]
        evidence = run_scenario(
            built["root"], scenario_path(context, args.scenario),
            expected_wasm_ids=expected_wasm_ids,
        )
        return result(command, ok=True, status="tests_passed", message="Web scenario passed in Chrome",
                      data={"target": "web", "build": str(built["root"]), "evidence": evidence})
    if command == "capture":
        if args.scenario or args.matrix or args.montage:
            raise BackendFailure(
                "The web backend captures an interaction plan; --scenario, --matrix and --montage are macOS only",
                status="invalid_arguments", exit_code=2)
        if not args.interaction_plan:
            raise BackendFailure("Web capture requires --interaction-plan", status="invalid_arguments", exit_code=2)
        plan = interaction_plan_path(context, args.interaction_plan)
        default = f"artifacts/{Path(args.interaction_plan).stem}.png"
        output = safe_relative(context["root"], args.output or default, "capture output")
        if output == context["root"] or output.suffix.lower() != ".png":
            raise BackendFailure("Capture output must end in .png", status="invalid_arguments", exit_code=2)
        built = ensure_build(context, sdk)
        envelope = run_chrome_interaction_capture(built["root"], plan)
        artifact = write_capture_artifact(envelope, output)
        return result(command, ok=True, status="captured", message=f"Captured {output}", data={
            "target": "web", "plan": plan["name"], **artifact,
            "captureId": envelope["captureId"], "viewport": envelope["viewport"],
            "browser": envelope["source"]["browser"],
        })
    if command == "run":
        built = ensure_build(context, sdk, args.no_build)
        serve = [sys.executable, "-m", "http.server", "8000", "--directory", str(built["root"])]
        return result(command, ok=True, status="ready_to_serve",
                      message=f"Serve {built['root']} at http://127.0.0.1:8000",
                      data={"target": "web", "root": str(built["root"]), "serve": serve})
    if command == "package":
        built = ensure_build(context, sdk)
        output_dir = safe_relative(context["root"], args.output or "dist", "package output")
        output = output_dir / f"{context['slug']}-web.tar.gz"
        if output.exists():
            raise BackendFailure(f"Package destination already exists: {output}", status="destination_not_empty")
        write_reproducible_archive(built["root"], output)
        return result(command, ok=True, status="packaged", message=f"Packaged {output}",
                      data={"target": "web", "format": "static", "output": str(output)})
    raise BackendFailure(f"Unsupported web command: {command}", status="unsupported_command", exit_code=2)


def parser(command: str) -> argparse.ArgumentParser:
    value = Parser(add_help=False)
    value.add_argument("--project", required=True); value.add_argument("--json", action="store_true", required=True)
    value.add_argument("--target", default="web")
    if command in {"run", "test"}: value.add_argument("--scenario")
    if command == "test": value.add_argument("--interaction-plan")
    if command == "run":
        value.add_argument("--no-build", action="store_true"); value.add_argument("--no-window", action="store_true")
        value.add_argument("--self-test", action="store_true")
    if command == "capture":
        value.add_argument("--interaction-plan"); value.add_argument("--output")
        # Accepted so the refusal names them, not argparse.
        value.add_argument("--scenario"); value.add_argument("--matrix")
        value.add_argument("--montage", action="store_true")
    if command == "package": value.add_argument("--output")
    return value


def main(argv: Iterable[str] | None = None) -> int:
    raw = list(argv if argv is not None else sys.argv[1:]); command = raw.pop(0) if raw else ""
    try:
        if command not in WEB_COMMANDS:
            raise BackendFailure(f"Unsupported web command: {command}", status="unsupported_command", exit_code=2)
        args = parser(command).parse_args(raw)
        emit(command_result(command, args, project_context(args.project), sdk_root())); return 0
    except BackendFailure as error:
        emit(result(command or "unknown", ok=False, status=error.status, message=str(error))); return error.exit_code
    except (OSError, ValueError, json.JSONDecodeError) as error:
        emit(result(command or "unknown", ok=False, status="backend_error", message=str(error))); return 1


if __name__ == "__main__":
    raise SystemExit(main())
