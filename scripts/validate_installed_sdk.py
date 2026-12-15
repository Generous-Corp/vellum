#!/usr/bin/env python3
"""Validate a checksummed SDK through an installed, sterile CMake consumer."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Iterable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from install_core import InstallError, RUNTIME_IMAGES_MANIFEST, runtime_images
from sdk_release_matrix import assess_sdk, read_json, reject_duplicates, RECEIPTS
from verify_sdk_artifact import (
    payload_contamination_findings,
    should_scan_payload_content,
)


REPO = SCRIPT_DIR.parents[0]
SUPPORT_ROOT = (
    SCRIPT_DIR / "sterile-support"
    if (SCRIPT_DIR / "sterile-support").is_dir()
    else REPO
)


class ValidationError(RuntimeError):
    pass


INSTALLED_PAYLOAD_ROOT = "lib/vellum-installs/"
ACTIVE_PAYLOAD_LINK = "lib/vellum/"


def validate_installed_source_imports(prefix: Path, root: Path, env: dict[str, str], *, only: str | None = None) -> None:
    vellum = str(prefix / "bin/vellum")

    def command(project: Path, *args: str, status: str, diagnostic: str = "") -> dict:
        result = subprocess.run(
            [vellum, *args, "--json"], cwd=project, env=env,
            text=True, capture_output=True, check=False,
        )
        payload = json.loads(result.stdout)
        if payload.get("status") != status or (result.returncode == 0) != payload.get("ok"):
            raise ValidationError(f"Expected {status}, got {result.stdout}{result.stderr}")
        if diagnostic and diagnostic not in {item["code"] for item in payload["diagnostics"]}:
            raise ValidationError(f"Expected diagnostic {diagnostic}, got {result.stdout}")
        return payload

    for lane, filename, fixture, malformed in (
        ("pencil", "panel.pen", json.dumps({
            "version": "2.1",
            "children": [{
                "type": "frame", "id": "panel", "name": "Sample Panel",
                "width": 160, "height": 100, "fill": "#123456",
                "children": [{"type": "text", "id": "caption", "content": "Sample Label"}],
            }],
        }), "{"),
        ("designmd", "DESIGN.md", """---
colors:
  primary: '#123456'
  accent: '{colors.primary}'
  highlight: '{colors.accent}'
typography:
  body:
    fontFamily: 'Sample Sans'
    fontSize: '14px'
components:
  panel:
    typography: '{typography.body}'
---
# Sample System
""", "---\ncolors: [\n---\n"),
    ):
        if only is not None and lane != only:
            continue
        project = root / f"{lane}-project"
        command(root, "create", f"{lane} sample", "--directory", str(project), status="created")
        source = root / filename
        initial = fixture
        diagnostic = ""
        if lane == "designmd":
            initial = fixture.replace("colors:", "unknown-setting: true\ncolors:")
            diagnostic = "designmd.unknown-key"
        source.write_text(initial, encoding="utf-8")
        command(project, "import", lane, str(source), status="imported", diagnostic=diagnostic)
        materialized = project / "ui/generated/main.materialized.json"
        tokens = project / "tokens/imported/main.tokens.json"
        lock = project / "design/import.lock.json"
        if lane == "pencil":
            document = json.loads(materialized.read_text(encoding="utf-8"))
            panel = document["root"]["children"][0]
            if (
                panel["name"] != "Sample Panel"
                or panel["children"][0]["text"] != "Sample Label"
                or panel["properties"]["layout"]["width"] != 160
                or panel["properties"]["paint"]["backgroundColor"] != "#123456"
            ):
                raise ValidationError("Pencil import did not preserve the frame and its label")
        else:
            values = json.loads(tokens.read_text(encoding="utf-8"))
            if (materialized.exists() or values["main.primary"]["$value"] != "#123456"
                    or "main.unknown-setting" in values):
                raise ValidationError("DESIGN.md import did not produce token-only output")
            layers = json.loads((project / "tokens/generated/main.layers.json").read_text(encoding="utf-8"))
            primitive = layers["layers"]["primitive"]
            if (primitive["main.highlight"] != "#123456"
                    or primitive["main.components.panel.typography"]["fontSize"] != "14px"):
                raise ValidationError("DESIGN.md did not resolve the color and typography references")
            run([
                sys.executable, "-B", "-c",
                "from pathlib import Path; import sys; sys.path.insert(0, sys.argv[1]); "
                "from vellum_manifest import imported_materialized_design; "
                "assert imported_materialized_design(Path(sys.argv[2])) is None",
                str(prefix / "lib/vellum"), str(project),
            ], cwd=project, env=env)
        command(project, "design", "check", status="design_clean")
        command(project, "reimport", "--source", str(source), status="reimport_unchanged")
        before = lock.read_bytes()
        source.write_text(malformed, encoding="utf-8")
        command(project, "reimport", "--source", str(source), status=f"invalid_{lane}")
        if lock.read_bytes() != before:
            raise ValidationError(f"Malformed {lane} input advanced the import lock")
        if lane == "designmd":
            source.write_text(initial.replace("{colors.accent}", "{colors.missing}"), encoding="utf-8")
            command(project, "reimport", "--source", str(source), status="invalid_designmd",
                    diagnostic="designmd.broken-ref")
            if lock.read_bytes() != before:
                raise ValidationError("An unresolved DESIGN.md token advanced the import lock")
        source.write_text(fixture.replace("#123456", "#654321"), encoding="utf-8")
        command(project, "reimport", "--source", str(source), status="reimported")
        command(project, "design", "check", status="design_clean")
        if lock.read_bytes() == before:
            raise ValidationError(f"Changed {lane} input did not advance the import lock")



def validate_installed_source_detection(prefix: Path, root: Path, env: dict[str, str]) -> None:
    """Detect a Stitch export and an unknown page with the installed manifest."""

    def command(*args: str, status: str, code: int) -> dict:
        result = subprocess.run(
            [str(prefix / "bin/vellum"), "import", *args, "--json"], cwd=root, env=env,
            text=True, capture_output=True, check=False,
        )
        payload = json.loads(result.stdout)
        if payload.get("status") != status or result.returncode != code:
            raise ValidationError(f"Expected {status} ({code}), got {result.returncode} "
                                  f"{result.stdout}{result.stderr}")
        return payload

    export = root / "stitch-export"
    export.mkdir()
    (export / "code.html").write_text(
        '<html><head><script src="https://cdn.tailwindcss.com?plugins=forms,container-queries">'
        '</script><script>tailwind.config = {theme: {extend: {colors: '
        '{"surface-container": "#f3edf7", "on-primary": "#ffffff"}}}}</script></head>'
        '<body><div>Sample</div></body></html>', encoding="utf-8")
    (export / "DESIGN.md").write_text("# Sample\n", encoding="utf-8")
    (export / "screen.png").write_text("placeholder", encoding="utf-8")
    detected = command("--detect-only", str(export), status="detected", code=0)["data"]
    if (detected["source"], detected["format_version"], detected["confidence_pct"]) != (
            "stitch", "2025.04", 100):
        raise ValidationError(f"Stitch export was not detected: {detected}")
    if not detected["compat"].endswith("share/vellum/source-detection.json"):
        raise ValidationError(f"Detection did not use the installed manifest: {detected}")

    unknown = root / "page.html"
    unknown.write_text("<html><body><h1>Sample</h1></body></html>", encoding="utf-8")
    command("--detect-only", str(unknown), status="no_detected_source", code=3)

    newer = root / "stitch-newer"
    newer.mkdir()
    for name in ("code.html", "DESIGN.md", "screen.png"):
        (newer / name).write_bytes((export / name).read_bytes())
    (newer / "code.html").write_text(
        (export / "code.html").read_text(encoding="utf-8").replace(
            '"on-primary": "#ffffff"', '"on-primary": "#ffffff", "sample-glow": "#000000"'),
        encoding="utf-8")
    report = command("--report-new-format", str(newer), status="new_format_report", code=0)["data"]
    added = [token for clause in report.get("fingerprint-additions", [])
             for token in clause.get("any-of", [])]
    if report.get("candidate-source") != "stitch" or "sample-glow" not in added:
        raise ValidationError(f"New-format report did not name the new token: {report}")


def validate_installed_stitch_import(prefix: Path, root: Path, env: dict[str, str]) -> None:
    """Import a recorded Stitch screen payload and a Stitch HTML export, then reimport both."""

    def command(project: Path, *args: str, status: str, diagnostic: str = "") -> dict:
        result = subprocess.run(
            [str(prefix / "bin/vellum"), *args, "--json"], cwd=project, env=env,
            text=True, capture_output=True, check=False,
        )
        payload = json.loads(result.stdout)
        if payload.get("status") != status or (result.returncode == 0) != payload.get("ok"):
            raise ValidationError(f"Expected {status}, got {result.stdout}{result.stderr}")
        if diagnostic and diagnostic not in {item["code"] for item in payload["diagnostics"]}:
            raise ValidationError(f"Expected diagnostic {diagnostic}, got {result.stdout}")
        return payload

    screen = {
        "type": "frame", "name": "Sample Panel",
        "style": {"width": 160, "height": 100, "backgroundColor": "#123456"},
        "children": [{"type": "text", "name": "Caption", "content": "Sample Label"}],
    }
    project = root / "stitch-project"
    command(root, "create", "stitch sample", "--directory", str(project), status="created")
    source = root / "stitch-screen.json"
    source.write_text(json.dumps(screen), encoding="utf-8")
    command(project, "import", "stitch", str(source), status="imported")
    lock = project / "design/import.lock.json"
    materialized = project / "ui/generated/main.materialized.json"
    frame = json.loads(materialized.read_text(encoding="utf-8"))["root"]
    if (frame["name"] != "Sample Panel"
            or frame["properties"]["layout"]["width"] != 160
            or frame["properties"]["paint"]["backgroundColor"] != "#123456"
            or frame["children"][0]["text"] != "Sample Label"):
        raise ValidationError("Stitch screen import did not preserve the frame and its label")
    command(project, "design", "check", status="design_clean")
    command(project, "reimport", "--source", str(source), status="reimport_unchanged")
    before = lock.read_bytes()
    source.write_text(json.dumps({**screen, "name": "Renamed Panel"}), encoding="utf-8")
    command(project, "reimport", "--source", str(source), status="reimported")
    command(project, "design", "check", status="design_clean")
    if lock.read_bytes() == before:
        raise ValidationError("Changed Stitch screen did not advance the import lock")

    html_project = root / "stitch-html-project"
    command(root, "create", "stitch html sample", "--directory", str(html_project), status="created")
    html = root / "code.html"
    page = ("<!DOCTYPE html><html><head><title>Sample Screen</title>"
            "<script>tailwind.config = {}</script></head>"
            "<body><main><h1>Sample Title</h1><button>Sample Action</button></main></body></html>")
    html.write_text(page, encoding="utf-8")
    command(html_project, "import", "--source-type", "stitch", str(html), status="imported",
            diagnostic="ir.fallback-used")
    root_node = json.loads(
        (html_project / "ui/generated/main.materialized.json").read_text(encoding="utf-8")
    )["root"]
    if [child.get("text") for child in root_node["children"]] != ["Sample Title", "Sample Action"]:
        raise ValidationError("Stitch HTML import did not keep visible text and drop script and title")
    html_lock = html_project / "design/import.lock.json"
    command(html_project, "reimport", "--source", str(html), status="reimport_unchanged")
    before = html_lock.read_bytes()
    html.write_text(page.replace("Sample Title", "Changed Title"), encoding="utf-8")
    command(html_project, "reimport", "--source", str(html), status="reimported")
    if html_lock.read_bytes() == before:
        raise ValidationError("Changed Stitch HTML did not advance the import lock")


BAKED_EMIT_JOURNEYS = (
    ("design-ir", "fixtures/emitter-conformance/keyed-list-18.ir.json", "cpp", "ui.cpp",
     ("ui.cpp", "ui.hpp", "ui.bindings.json")),
    ("figma-plugin", "fixtures/emitter-conformance/fidelity-scene-no-display.pulp.json", "swiftui",
     "Mixer.swift", ("Mixer.swift", "MixerTheme.swift", "Mixer.bindings.json")),
)


def validate_installed_baked_emit(prefix: Path, root: Path, env: dict[str, str]) -> None:
    """Emit baked C++ and SwiftUI through the installed CLI, with no emitter override.

    The installed `vellum` must find the SDK's own vellum-design-emit. When
    VELLUM_DESIGN_EMIT_REFERENCE names an emitter built from the same tree, the
    checkout CLI runs it on the same inputs and every written file must match
    the installed result byte for byte.
    """
    installed_env = {key: value for key, value in env.items() if key != "VELLUM_DESIGN_EMIT"}
    reference_emitter = os.environ.get("VELLUM_DESIGN_EMIT_REFERENCE")
    for source_type, fixture, emit, name, files in BAKED_EMIT_JOURNEYS:
        def emit_with(label: str, argv: list[str], run_env: dict[str, str]) -> Path:
            out = root / "baked-emit" / label / source_type
            result = subprocess.run(
                [*argv, "--json", "import", "--source-type", source_type, str(SUPPORT_ROOT / fixture),
                 "--mode", "baked", "--emit", emit, "--out", str(out / name)],
                cwd=root, env=run_env, text=True, capture_output=True, check=False,
            )
            payload = json.loads(result.stdout)
            if result.returncode != 0 or payload.get("status") != "emitted":
                raise ValidationError(f"{label} baked {emit} emit of {source_type} failed: {result.stdout}{result.stderr}")
            return out

        installed = emit_with("installed", [str(prefix / "bin/vellum")], installed_env)
        for written in files:
            path = installed / written
            if not path.is_file() or not path.read_text(encoding="utf-8").strip():
                raise ValidationError(f"The installed baked {emit} emit of {source_type} did not write {written}")
            if str(root) in path.read_text(encoding="utf-8"):
                raise ValidationError(f"{written} embeds the build directory of the installed emit")
        if reference_emitter:
            reference = emit_with(
                "reference", [sys.executable, str(REPO / "cli/vellum_cli.py")],
                {**installed_env, "VELLUM_DESIGN_EMIT": reference_emitter},
            )
            for written in files:
                if (installed / written).read_bytes() != (reference / written).read_bytes():
                    raise ValidationError(
                        f"{written} from the installed {source_type} {emit} emit differs from the in-tree result")


def installed_command(prefix: Path, env: dict[str, str]):
    """Return a runner that checks one installed CLI result's status and exit code."""

    def command(cwd: Path, *args: str, status: str) -> dict:
        result = subprocess.run(
            [str(prefix / "bin/vellum"), *args, "--json"], cwd=cwd, env=env,
            text=True, capture_output=True, check=False,
        )
        payload = json.loads(result.stdout)
        if payload.get("status") != status or (result.returncode == 0) != payload.get("ok"):
            raise ValidationError(f"Expected {status}, got {result.stdout}{result.stderr}")
        return payload

    return command


def validate_installed_design_ir_import(prefix: Path, root: Path, env: dict[str, str]) -> None:
    """Import canonical DesignIR that the installed SDK itself produced, then reimport it."""
    command = installed_command(prefix, env)
    producer = root / "design-ir-producer"
    command(root, "create", "design ir producer", "--directory", str(producer), status="created")
    command(producer, "import", str(SUPPORT_ROOT / "fixtures/design-ir/revision-a.source.json"),
            "--source-type", "figma", status="imported")
    canonical = json.loads(
        (producer / "design/ir/sources/main.designir.json").read_text(encoding="utf-8")
    )
    if canonical.get("$schema") != "https://vellum.dev/schemas/design-ir/v1":
        raise ValidationError("The installed SDK did not write canonical DesignIR v1")
    source = root / "canonical.designir.json"
    source.write_text(json.dumps(canonical), encoding="utf-8")

    refused = root / "design-ir-refused"
    command(root, "create", "design ir refused", "--directory", str(refused), status="created")
    command(refused, "import", str(source), "--source-type", "design-ir", "--as", "other",
            status="source_key_mismatch")
    if (refused / "design/import.lock.json").exists():
        raise ValidationError("A mismatched DesignIR source key created an import lock")

    project = root / "design-ir-project"
    command(root, "create", "design ir sample", "--directory", str(project), status="created")
    command(project, "import", str(source), "--source-type", "design-ir", status="imported")
    lock = project / "design/import.lock.json"
    materialized = json.loads(
        (project / "ui/generated/main.materialized.json").read_text(encoding="utf-8")
    )
    if materialized["root"]["name"] != canonical["root"]["name"]:
        raise ValidationError("Canonical DesignIR import did not keep the root node")
    command(project, "design", "check", status="design_clean")
    command(project, "reimport", "--source", str(source), status="reimport_unchanged")
    before = lock.read_bytes()
    changed = json.loads(json.dumps(canonical))
    changed["root"]["name"] = "Renamed Root"
    changed["source"]["revision"] = f"{canonical['source']['revision']}-renamed"
    source.write_text(json.dumps(changed), encoding="utf-8")
    command(project, "reimport", "--source", str(source), status="reimported")
    command(project, "design", "check", status="design_clean")
    if lock.read_bytes() == before:
        raise ValidationError("Changed canonical DesignIR did not advance the import lock")


def validate_installed_asset_imports(prefix: Path, root: Path, env: dict[str, str]) -> None:
    """Emit a standalone JSX import both ways and validate a preconverted SVG sidecar."""
    command = installed_command(prefix, env)
    jsx = root / "panel.jsx"
    jsx.write_text("export default function Panel() { return <div>Sample</div>; }\n", encoding="utf-8")
    live = root / "panel.live.js"
    baked = root / "panel.baked.json"
    command(root, "import", "jsx", str(jsx), "--mode", "live", "--emit", "js",
            "--out", str(live), status="imported")
    command(root, "import", "jsx", str(jsx), "--mode", "baked", "--emit", "ir-json",
            "--out", str(baked), status="imported")
    if not live.is_file() or not live.read_text(encoding="utf-8").strip():
        raise ValidationError("JSX live import did not write JavaScript")
    json.loads(baked.read_text(encoding="utf-8"))
    command(root, "import", "jsx", str(jsx), "--validate-only", status="asset_import_refused")

    svg = root / "panel.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="80">'
        '<rect id="mix" x="10" y="10" width="20" height="20"/></svg>', encoding="utf-8",
    )
    controls = root / "controls.json"

    def sidecar(digest: str) -> None:
        controls.write_text(json.dumps({
            "provenance": {"source": "synthetic"},
            "svg_sha256": digest,
            "canvas": {"width": 100, "height": 80},
            "elements": [{"selector": "#mix", "kind": "knob",
                          "geometry": {"cx": 20, "cy": 20, "hit_radius": 10}}],
        }), encoding="utf-8")

    sidecar(hashlib.sha256(svg.read_bytes()).hexdigest())
    command(root, "import", "preconverted-svg", str(svg), "--validate-only",
            "--manifest", str(controls), status="validated")
    sidecar(hashlib.sha256(b"different").hexdigest())
    command(root, "import", "preconverted-svg", str(svg), "--validate-only",
            "--manifest", str(controls), status="asset_import_refused")


def validate_installed_frame_import(prefix: Path, root: Path, env: dict[str, str], lane: str) -> None:
    def command(project: Path, *args: str, status: str) -> None:
        result = subprocess.run(
            [str(prefix / "bin/vellum"), *args, "--json"], cwd=project, env=env,
            text=True, capture_output=True, check=False,
        )
        payload = json.loads(result.stdout)
        if payload.get("status") != status or (result.returncode == 0) != payload.get("ok"):
            raise ValidationError(f"Expected {status}, got {result.stdout}{result.stderr}")

    def node(kind: str, name: str, node_id: str, **fields: object) -> dict:
        return {"type": kind, "name": name, "figma_node_id": node_id, **fields}

    def envelope(frame: dict, **fields: object) -> str:
        return json.dumps({
            "$schema": "https://pulp.dev/schemas/figma-plugin-export-v1.json",
            "format_version": "2026.05-figma-plugin-v1",
            "parser_version": "0.1.0",
            "compat_schema_version": "0.3",
            "provenance": {
                "adapter": "figma-plugin", "version": "0.2.0", "source_uri": "figma://sample/1:1",
            },
            "root": frame,
            **fields,
        })

    project = root / f"{lane}-project"
    command(root, "create", f"{lane} sample", "--directory", str(project), status="created")
    lock = project / "design/import.lock.json"
    materialized = project / "ui/generated/main.materialized.json"

    if lane == "v0":
        source = root / "sample.tsx"
        tsx = ('export default function Sample() { return ('
               '<div className="flex-row overflow-hidden" '
               'style={{ width: 160, backgroundColor: "#123456" }}>'
               '<span>Sample Label</span></div>); }')
        source.write_text(tsx, encoding="utf-8")
        command(project, "import", "v0", str(source), status="imported")
        frame = json.loads(materialized.read_text(encoding="utf-8"))["root"]
        if (frame["properties"]["layout"]["direction"] != "row"
                or frame["properties"]["layout"]["width"] != 160
                or frame["extensions"]["native"]["attributes"]["className"] != "flex-row overflow-hidden"
                or frame["properties"]["paint"]["backgroundColor"] != "#123456"
                or frame["children"][0]["text"] != "Sample Label"):
            raise ValidationError("v0 import did not retain Tailwind layout, paint and JSX text")
        reimport = ("reimport", "--source", str(source))
        broken = "export default function Sample() { return null; }"
        changed = tsx.replace("#123456", "#654321")
        invalid = "invalid_v0"
    elif lane == "figma-plugin":
        source = root / "selection.pulp.json"
        selected = node("frame", "Selected", "1:3", children=[
            node("text", "Caption", "1:4", content="Selected label"),
        ])
        wrapper = node("frame", "Container", "1:1", children=[
            node("frame", "Other", "1:2"), selected,
        ])
        source.write_text(envelope(wrapper), encoding="utf-8")
        args = ("import", "--source-type", "figma-plugin", str(source))
        command(project, *args, "--frame", "Missing", status="invalid_fig_frame")
        if lock.exists():
            raise ValidationError("Missing Figma frame created an import lock")
        command(project, *args, "--frame", "Selected", status="imported")
        frame = json.loads(materialized.read_text(encoding="utf-8"))["root"]
        if frame["name"] != "Selected" or frame["children"][0]["text"] != "Selected label":
            raise ValidationError("Figma frame selector did not replace the exported root")
        reimport = ("reimport", "--source", str(source))
        broken = envelope({**wrapper, "children": []})
        changed = envelope({**wrapper, "children": [{**selected, "name": "Renamed"}]})
        invalid = "invalid_fig_frame"
    else:
        primary = root / "primary.pulp.json"
        intermediate = root / "intermediate.pulp.json"
        last = root / "last"
        last.mkdir()
        source = last / "state.pulp.json"
        asset = b"sample asset"
        (last / "assets").mkdir()
        (last / "assets/sample.txt").write_bytes(asset)
        manifest = {"version": 1, "assets": [{
            "asset_id": "sample-asset", "local_path": "assets/sample.txt", "mime": "text/plain",
            "content_hash": hashlib.sha256(asset).hexdigest(),
        }]}
        primary.write_text(envelope(node("frame", "First", "1:1")), encoding="utf-8")
        intermediate.write_text(envelope(node("frame", "Second", "1:1")), encoding="utf-8")
        third = envelope(node("frame", "Third", "1:1", children=[
            node("text", "Caption", "1:2", content="Third label"),
        ]), asset_manifest=manifest)
        source.write_text(third, encoding="utf-8")
        files = ("--file", str(intermediate), "--file", str(source))
        command(project, "import", "--source-type", "figma-plugin", "--file", str(primary),
                *files, status="imported")
        frame = json.loads(materialized.read_text(encoding="utf-8"))["root"]
        alternates = frame["extensions"]["dev.vellum.figma-plugin.states.v1"]["alternateFrames"]
        if (frame["name"] != "First" or [item["name"] for item in alternates] != ["Second", "Third"]
                or alternates[-1]["children"][0]["text"] != "Third label"):
            raise ValidationError("Figma state import did not preserve the ordered frame trees")
        reimport = ("reimport", "--source", str(primary), *files)
        if (project / "assets/generated/main/files/assets/sample.txt").read_bytes() != asset:
            raise ValidationError("Figma state import did not copy the asset beside the alternate envelope")
        before = lock.read_bytes()
        collision = {"version": 1, "assets": [{
            **manifest["assets"][0], "content_hash": hashlib.sha256(b"different").hexdigest(),
        }]}
        intermediate.write_text(
            envelope(node("frame", "Second", "1:1"), asset_manifest=collision), encoding="utf-8",
        )
        command(project, *reimport, status="invalid_figma_plugin")
        if lock.read_bytes() != before:
            raise ValidationError("Colliding Figma assets advanced the import lock")
        intermediate.write_text(envelope(node("frame", "Second", "1:1")), encoding="utf-8")
        broken = envelope(node("knob", "Invalid", "1:1"))
        changed = third.replace("Third label", "Changed label")
        invalid = "invalid_figma_plugin"

    command(project, "design", "check", status="design_clean")
    command(project, *reimport, status="reimport_unchanged")
    before = lock.read_bytes()
    source.write_text(broken, encoding="utf-8")
    command(project, *reimport, status=invalid)
    if lock.read_bytes() != before:
        raise ValidationError(f"Invalid {lane} input advanced the import lock")
    source.write_text(changed, encoding="utf-8")
    command(project, *reimport, status="reimported")
    command(project, "design", "check", status="design_clean")
    if lock.read_bytes() == before:
        raise ValidationError(f"Changed {lane} input did not advance the import lock")


def validate_installed_v0_import(prefix: Path, root: Path, env: dict[str, str]) -> None:
    """Run the installed SDK's dedicated v0 frame-import journey."""
    validate_installed_frame_import(prefix, root, env, "v0")


def installed_payload_name(relative: str) -> str:
    """The archive-payload name of an installed file.

    The installer unpacks each verified archive under
    `lib/vellum-installs/<install id>/` and points `lib/vellum` at it, so a
    file there is judged by the same payload rules as its archive member:
    `sdk/mirror/...` keeps the mirror scope. Every other prefix file is judged
    by its prefix-relative path.
    """
    if relative.startswith(INSTALLED_PAYLOAD_ROOT):
        _, separator, payload = relative[len(INSTALLED_PAYLOAD_ROOT):].partition("/")
        if separator and payload:
            return payload
    if relative.startswith(ACTIVE_PAYLOAD_LINK):
        return relative[len(ACTIVE_PAYLOAD_LINK):]
    return relative


def installed_contamination_findings(prefix: Path) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    for path in sorted(item for item in prefix.rglob("*") if item.is_file()):
        relative = path.relative_to(prefix).as_posix()
        name = installed_payload_name(relative)
        content = path.read_bytes() if should_scan_payload_content(name) else b""
        for finding in payload_contamination_findings(name, content):
            findings.append({**finding, "path": relative})
    return findings


def checkout_contamination_findings(search_roots: Iterable[Path]) -> list[str]:
    """Find source-checkout markers in the bounded roots supplied by CI.

    A sterile runner can still have an empty GitHub workspace directory. What
    it may not have is a Vellum checkout or cache that could satisfy an
    accidental relative/source dependency.
    """
    findings: list[str] = []
    markers = (
        Path(".git"),
        Path("provenance/pulp-extraction.json"),
        Path("scripts/build_sdk_artifact.py"),
    )
    for raw_root in search_roots:
        root = raw_root.expanduser().resolve()
        if not root.exists():
            continue
        candidates = [root]
        if root.is_dir():
            candidates.extend(
                path for path in root.iterdir()
                if path.is_dir() and not path.is_symlink()
            )
        for candidate in candidates:
            present = [
                marker.as_posix()
                for marker in markers
                if (candidate / marker).exists()
            ]
            if (
                ".git" in present
                and (
                    "provenance/pulp-extraction.json" in present
                    or "scripts/build_sdk_artifact.py" in present
                )
            ):
                findings.append(str(candidate))
    return sorted(set(findings))


def run(arguments: list[str], *, cwd: Path | None = None,
        env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(arguments, cwd=cwd, text=True, capture_output=True, check=False,
                               env=env)
    if completed.returncode:
        raise ValidationError(
            f"command failed ({completed.returncode}): {' '.join(arguments)}\n"
            f"{completed.stdout}{completed.stderr}"
        )
    return completed


def validate_installed_diagnose_gpu(prefix: Path, env: dict[str, str]) -> bool:
    """`vellum diagnose-gpu` runs the probe the SDK installed, and its control fails.

    The installed probe must be the one found, and it must give a typed verdict:
    `pass` on a host with an adapter, `unavailable` (exit 4) on one without.
    "This SDK does not provide a GPU adapter probe" is a packaging failure.
    """
    expected = (prefix / "lib/vellum/sdk/bin/vellum-gpu-adapter-probe").resolve()
    if not expected.is_file():
        raise ValidationError("the installed SDK has no sdk/bin/vellum-gpu-adapter-probe")

    def diagnose(*extra: str) -> dict:
        completed = subprocess.run(
            [str(prefix / "bin/vellum"), "--json", "diagnose-gpu", *extra],
            text=True, capture_output=True, check=False, env=env)
        try:
            return json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise ValidationError(
                f"vellum diagnose-gpu printed no JSON: {completed.stdout}{completed.stderr}") from error

    payload = diagnose()
    data = payload.get("data") or {}
    if data.get("probe") is None or Path(data["probe"]).resolve() != expected:
        raise ValidationError(f"vellum diagnose-gpu did not run the installed probe: {payload}")
    if payload.get("status") == "ok":
        control = diagnose("--simulate-empty-adapter")
        if control.get("ok") is not False or control.get("status") != "gpu_probe_failed":
            raise ValidationError(f"the diagnose-gpu negative control did not fail: {control}")
        return True
    if payload.get("status") == "capability_unavailable" and data.get("verdict") == "unavailable":
        return True
    raise ValidationError(f"vellum diagnose-gpu failed on the installed probe: {payload}")


def load_installed_native_backend(library: Path) -> object:
    """Inspect the installed adapter without mutating the immutable SDK tree."""
    backend_path = library / "vellum_native_backend.py"
    previous_dont_write_bytecode = sys.dont_write_bytecode
    sys.path.insert(0, str(library))
    try:
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location(
            "vellum_installed_native_backend", backend_path
        )
        if spec is None or spec.loader is None:
            raise ValidationError("cannot load installed native scenario adapter")
        backend = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backend)
        return backend
    finally:
        sys.dont_write_bytecode = previous_dont_write_bytecode
        sys.path.remove(str(library))


def validate_installed_phase3(prefix: Path, root: Path,
                              env: dict[str, str]) -> bool:
    """Run the unchanged scenario using only installed SDK/runtime bytes."""
    fixture = root / "phase3-installed"
    shutil.copytree(
        SUPPORT_ROOT / "fixtures/authoring-phase3",
        fixture,
    )
    modules = fixture / "node_modules/@vellum"
    modules.mkdir(parents=True)
    for name in ("pure-esm-root", "pure-esm-leaf"):
        shutil.copytree(
            fixture / f"vendor/{name}",
            modules / f"fixture-{name}",
        )

    library = prefix / "lib/vellum"
    node = library / "node/bin/node"
    build_script = library / "ui/scripts/build-project.mjs"
    bundle = fixture / "build/app.js"
    run(
        [str(node), str(build_script), str(fixture / "src/App.tsx"), str(bundle)],
        cwd=fixture,
        env={
            **env,
            "VELLUM_BUILD_FORMAT": "iife",
            "VELLUM_PROJECT_ROOT": str(fixture),
        },
    )

    backend = load_installed_native_backend(library)
    capabilities = {
        "commands": "v1",
        "files": "denied",
        "clipboard": "text-v1",
        "open_url": "external-v1",
        "network": False,
        "persistence": "state-v1",
    }
    arguments, scenario_name = backend.scenario_arguments(
        {"root": fixture, "capabilities": capabilities},
        "scenarios/phase3.json",
    )

    if scenario_name != "unchanged authoring fixture on native and browser":
        raise ValidationError("installed Phase 3 scenario identity drifted")
    host = library / "sdk/bin/vellum-app-host"
    completed = run(
        [str(host), "--bundle", str(bundle), "--self-test", *arguments],
        cwd=fixture,
        env=env,
    )
    if (
        "renderer=Skia Graphite backend=Metal fallback=false"
        not in completed.stdout
        or "text_inputs=1" not in completed.stdout
    ):
        raise ValidationError(
            "installed Phase 3 scenario did not use the native GPU/text host"
        )

    capability_json = json.dumps(
        capabilities, sort_keys=True, separators=(",", ":")
    )
    for label, negative in {
        "unknown-command": ["--command", "missing.command"],
        "wrong-text": ["--assert-text", "item-list", "not present"],
        "unchanged-touch": [
            "--touch", "open", '{"pointerType":"touch"}',
        ],
        "wrong-throw": [
            "--expected-throw", "mapped-error", "vellum://wrong.tsx",
        ],
    }.items():
        rejected = subprocess.run(
            [
                str(host), "--bundle", str(bundle), "--self-test",
                "--service-capabilities", capability_json, *negative,
            ],
            cwd=fixture,
            text=True,
            capture_output=True,
            check=False,
            env=env,
        )
        if rejected.returncode == 0:
            raise ValidationError(
                f"installed Phase 3 negative control passed: {label}"
            )
    return True


def validate_installed_phase3_browser(prefix: Path, root: Path,
                                      env: dict[str, str]) -> bool:
    """Run the exact browser scenario using only installed SDK/runtime bytes."""
    library = prefix / "lib/vellum"
    phase3_browser = run([
        sys.executable,
        str(SUPPORT_ROOT / "web/tests/run_text_semantics_browser.py"),
        "--core-root", str(library / "web"),
        "--source-root", str(SUPPORT_ROOT),
        "--fixture", "phase3",
        "--node", str(library / "node/bin/node"),
        "--build-script", str(library / "ui/scripts/build-project.mjs"),
    ], cwd=root, env=env)
    complete = (
        '"changed":true' in phase3_browser.stdout
        and '"target":"mapped-error"' in phase3_browser.stdout
        and '"target":"title-input"' in phase3_browser.stdout
    )
    if not complete:
        raise ValidationError(
            "installed exact Phase 3 browser scenario evidence is incomplete"
        )
    return True


def validate_installed_mirror(
    sdk_prefix: Path, root: Path, target: str, view_audio_archive: Path | None = None
) -> dict[str, object]:
    """Build and run a consumer of the landed mirror's units from the package alone.

    The package carries the export receipt it was built from. The consumer
    must report that receipt's origin commit, the Phase-6 view-audio debts
    must be inert in it, both frontends must use the shared provider, and an
    alternate Skia/Dawn provider must be rejected.
    """
    mirror = sdk_prefix / "mirror"
    receipts = sorted((mirror / "share/provenance").glob("*.json"))
    if len(receipts) != 1 or not (mirror / "lib/cmake/VellumMirror").is_dir():
        raise ValidationError("GPU artifact does not carry the landed mirror's units and receipt")
    receipt = read_json(receipts[0])
    origin = receipt.get("pulp_sha")
    if not isinstance(origin, str) or len(origin) != 40:
        raise ValidationError("installed mirror receipt names no origin commit")

    cmake_common = [
        f"-DCMAKE_PREFIX_PATH={sdk_prefix}",
        "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE",
        "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=FALSE",
        "-DCMAKE_BUILD_TYPE=Release",
    ]
    if shutil.which("ninja"):
        cmake_common.extend(["-G", "Ninja"])
    inertness_tool = SUPPORT_ROOT / "tools/mirror/verify_mirror_inertness.py"
    source = root / "mirror-consumer-source"
    shutil.copytree(SUPPORT_ROOT / "tools/mirror/consumer", source)
    # One generated translation unit compiles every debt header the package
    # ships, so the inertness proof reads the shims instead of passing beside them.
    debt_probe = root / "mirror-debt-probe.cpp"
    debt_probe_includes = json.loads(run([
        sys.executable, str(inertness_tool), "--prefix", str(sdk_prefix),
        *(('--view-audio-archive', str(view_audio_archive))
          if view_audio_archive is not None else ()),
        "--write-debt-probe", str(debt_probe),
    ], cwd=root).stdout)["includes"]
    build = root / "mirror-consumer-build"
    run(["cmake", "-S", str(source), "-B", str(build), *cmake_common,
         f"-DVELLUM_MIRROR_DEBT_PROBE={debt_probe}"], cwd=root)
    run(["cmake", "--build", str(build)], cwd=root)
    consumer = build / "vellum-mirror-consumer"
    consumer_output = run([str(consumer), origin], cwd=root).stdout.strip()

    manifest = sdk_prefix / RUNTIME_IMAGES_MANIFEST
    images = runtime_images(manifest.read_bytes() if manifest.exists() else None, target)
    run([
        sys.executable, str(SUPPORT_ROOT / "graphics/tests/test_dawn_provider_topology.py"),
        str(consumer), str(sdk_prefix / "lib/libvellum-gpu.dylib"),
        str(sdk_prefix / images["provider"]),
        str(sdk_prefix / images["canvas"]),
    ], cwd=root)

    inertness_path = root / "mirror-inertness.json"
    completed = subprocess.run([
        sys.executable, str(inertness_tool),
        "--prefix", str(sdk_prefix), "--consumer-build", str(build),
        "--image", str(consumer), "--output", str(inertness_path),
        *(('--view-audio-archive', str(view_audio_archive))
          if view_audio_archive is not None else ()),
    ], text=True, capture_output=True, check=False)
    if completed.returncode not in (0, 1) or not inertness_path.is_file():
        raise ValidationError(
            f"mirror inertness evidence is unusable:\n{completed.stdout}{completed.stderr}"
        )
    inertness = read_json(inertness_path)

    conflict_source = root / "mirror-provider-conflict"
    shutil.copytree(SUPPORT_ROOT / "tools/mirror/provider-conflict", conflict_source)
    conflict = subprocess.run([
        "cmake", "-S", str(conflict_source), "-B", str(root / "mirror-provider-conflict-build"),
        *cmake_common,
    ], cwd=root, text=True, capture_output=True, check=False)
    two_providers_refused = (
        conflict.returncode != 0 and "VELLUM_SKIA_DAWN_PROVIDER" in conflict.stderr
    )
    return {
        "export_id": receipt.get("export_id"),
        "origin_commit": origin,
        "mirror_sha": receipt.get("mirror_sha"),
        "consumer_ran": consumer_output.startswith("mirror consumer: ok"),
        "consumer_output": consumer_output,
        "debt_probe_includes": debt_probe_includes,
        "inertness": inertness,
        "two_providers_refused": two_providers_refused,
    }


def prefix_without_rmlui_package(sdk_prefix: Path, destination: Path) -> Path:
    """A symlinked view of the SDK prefix whose lib/cmake/VellumRmlUi is absent."""
    package = Path("lib/cmake/VellumRmlUi")
    spine = {Path("."), Path("lib"), Path("lib/cmake")}

    def mirror(relative: Path) -> None:
        (destination / relative).mkdir(parents=True, exist_ok=True)
        for entry in sorted((sdk_prefix / relative).iterdir()):
            child = relative / entry.name if relative != Path(".") else Path(entry.name)
            if child == package:
                continue
            if child in spine:
                mirror(child)
            else:
                (destination / child).symlink_to(entry)

    mirror(Path("."))
    return destination


def validate_installed_rmlui(sdk_prefix: Path, root: Path) -> dict[str, object]:
    """Build and run a consumer of the installed VellumRmlUi package alone.

    The consumer asks for the VellumRenderer component and links the CPU and
    Vellum renderers. The same configure against a prefix without the package
    must fail, so a green result cannot come from a consumer that never reached
    the package.
    """
    if not (sdk_prefix / "lib/cmake/VellumRmlUi").is_dir():
        raise ValidationError("GPU artifact does not carry the VellumRmlUi package")
    cmake_common = [
        "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE",
        "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=FALSE",
        "-DCMAKE_BUILD_TYPE=Release",
    ]
    if shutil.which("ninja"):
        cmake_common.extend(["-G", "Ninja"])
    source = root / "rmlui-consumer-source"
    shutil.copytree(SUPPORT_ROOT / "tools/rmlui/sterile-consumer", source)
    build = root / "rmlui-consumer-build"
    run(["cmake", "-S", str(source), "-B", str(build),
         f"-DCMAKE_PREFIX_PATH={sdk_prefix}", *cmake_common], cwd=root)
    run(["cmake", "--build", str(build)], cwd=root)
    output = run([str(build / "vellum-rmlui-sterile-consumer")], cwd=root).stdout.strip()

    stripped = prefix_without_rmlui_package(sdk_prefix, root / "rmlui-prefix-without-package")
    refused = subprocess.run([
        "cmake", "-S", str(source), "-B", str(root / "rmlui-consumer-refused-build"),
        f"-DCMAKE_PREFIX_PATH={stripped}", *cmake_common,
    ], cwd=root, text=True, capture_output=True, check=False)
    return {
        "consumer_ran": output.startswith("installed VellumRmlUi soft render ok"),
        "consumer_output": output,
        "missing_package_refused": refused.returncode != 0 and "VellumRmlUi" in refused.stderr,
    }


RELEASE_NATIVE_COMMANDS = ("build", "run", "test", "capture", "package")


def missing_release_claims(claims: object) -> list[str]:
    """Release claims a darwin-arm64 GPU artifact must make, but does not.

    Every mirror, inertness and native-journey check is skipped when the
    artifact does not claim the capability it covers, and the claims come
    from the artifact itself. A release path therefore asserts the claims
    instead of reading them, so an artifact that claims no GPU renderer or no
    native commands cannot skip the checks those claims gate.
    """
    if not isinstance(claims, dict):
        return ["claims"]
    missing = []
    if claims.get("gpu_renderer") is not True:
        missing.append("gpu_renderer")
    targets = claims.get("targets")
    macos = targets.get("macos") if isinstance(targets, dict) else None
    commands = macos.get("commands") if isinstance(macos, dict) else None
    for command in RELEASE_NATIVE_COMMANDS:
        if not isinstance(commands, dict) or commands.get(command) is not True:
            missing.append(f"targets.macos.commands.{command}")
    return missing


def validate(
    archive: Path,
    checksums: Path,
    forbid_path: Path | None,
    runner_search_roots: Iterable[Path] = (),
    view_audio_archive: Path | None = None,
    require_gpu_claims: bool = False,
) -> dict[str, object]:
    runner_roots = [path.resolve() for path in runner_search_roots]
    checkout_findings = checkout_contamination_findings(runner_roots)
    if checkout_findings:
        raise ValidationError(
            "sterile runner contains a Vellum source checkout: "
            + ", ".join(checkout_findings)
        )
    verification = json.loads(
        run([
            sys.executable, str(SCRIPT_DIR / "verify_sdk_artifact.py"),
            "--archive", str(archive), "--checksums", str(checksums), "--json",
        ]).stdout, object_pairs_hook=reject_duplicates
    )
    if require_gpu_claims:
        missing = missing_release_claims(verification.get("claims"))
        if missing:
            raise ValidationError(
                "release artifact does not claim the GPU renderer and native "
                f"commands its checks require: {missing}"
            )
        assess_sdk(verification, RECEIPTS[0][1], verification["sha256"], verification["framework_version"],
                   verification["target"], verification["source_commit"])
    with tempfile.TemporaryDirectory(prefix="vellum-sterile-consumer-") as temporary_text:
        root = Path(temporary_text)
        prefix = root / "prefix"
        no_external_node = {**os.environ, "PATH": "/usr/bin:/bin"}
        journey_env = (
            no_external_node if verification["claims"].get("node_runtime") else os.environ
        )
        installed = run([
            "sh", str(SCRIPT_DIR / "install.sh"),
            "--archive", str(archive), "--checksums", str(checksums),
            "--install-dir", str(prefix),
        ], cwd=root)
        reinstalled = run([
            "sh", str(SCRIPT_DIR / "install.sh"),
            "--archive", str(archive), "--checksums", str(checksums),
            "--install-dir", str(prefix),
        ], cwd=root)
        verified_install = run([
            "sh", str(SCRIPT_DIR / "install.sh"),
            "--verify-installed", "--install-dir", str(prefix),
        ], cwd=root)
        if (
            "Vellum installer: installed" not in installed.stdout
            or "Vellum installer: already_installed" not in reinstalled.stdout
            or "Vellum installer: verified" not in verified_install.stdout
        ):
            raise ValidationError(
                "transactional install, exact reinstall, or verification did not complete"
            )

        install_manifest_path = prefix / "lib/vellum/install-manifest.json"
        try:
            install_manifest = json.loads(install_manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValidationError(f"installed SDK has no valid install manifest: {error}") from error
        expected_manifest = {
            "schema": "vellum.sdk-install.v1",
            "verified": True,
            "artifact": verification["artifact"],
            "artifact_sha256": verification["sha256"],
            "framework_version": verification["framework_version"],
            "target": verification["target"],
            "source_commit": verification["source_commit"],
        }
        if install_manifest != expected_manifest:
            raise ValidationError("installed SDK identity does not match the verified archive")

        installed_cli_version = run(
            [str(prefix / "bin/vellum"), "--version"], cwd=root
        ).stdout.strip()
        expected_cli_version = f"vellum {verification['cli_version']}"
        if installed_cli_version != expected_cli_version:
            raise ValidationError(
                "installed CLI identity does not match the verified archive"
            )

        contamination = installed_contamination_findings(prefix)
        if contamination:
            first = contamination[0]
            raise ValidationError(
                f"installed SDK contamination: {first['rule']} in {first['path']}"
            )

        consumer_source = root / "consumer-source"
        shutil.copytree(
            SUPPORT_ROOT / "apps/minimal-scene",
            consumer_source,
        )
        consumer_build = root / "consumer-build"
        sdk_prefix = prefix / "lib/vellum/sdk"
        run([
            "cmake", "-S", str(consumer_source), "-B", str(consumer_build),
            f"-DCMAKE_PREFIX_PATH={sdk_prefix}",
            "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE",
            "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=FALSE",
            "-DCMAKE_BUILD_TYPE=Release",
        ], cwd=root)
        run(["cmake", "--build", str(consumer_build), "--parallel"], cwd=root)
        run(["ctest", "--test-dir", str(consumer_build), "--output-on-failure"], cwd=root)

        package_dir = sdk_prefix / "lib/cmake/Vellum"
        package_files = sorted(package_dir.glob("*.cmake"))
        if not package_files:
            raise ValidationError("installed SDK has no CMake package files")
        package_text = "\n".join(path.read_text(encoding="utf-8") for path in package_files)
        if forbid_path and str(forbid_path.resolve()) in package_text:
            raise ValidationError("installed CMake package refers to the forbidden source checkout")
        gpu_claimed = verification["claims"]["gpu_renderer"] is True
        native_claimed = any(
            verification["claims"]["targets"]["macos"]["commands"][command]
            for command in ("build", "run", "test", "capture", "package")
        )
        ui_present = (prefix / "lib/vellum/ui/package.json").is_file()
        native_present = (
            (prefix / "lib/vellum/vellum_native_backend.py").is_file() and
            (prefix / "lib/vellum/vellum_scenario.py").is_file() and
            (prefix / "lib/vellum/bin/vellum-native-backend").is_file()
        )
        component_abi_present = (
            (sdk_prefix / "include/vellum/components/abi.h").is_file() and
            "Vellum::ComponentAbi" in package_text
        )
        if gpu_claimed and (
            "Vellum::Gpu" not in package_text or
            "Vellum::Authoring" not in package_text or
            not ui_present
        ):
            raise ValidationError("GPU artifact is missing its installed GPU/authoring/UI payload")
        if native_claimed and not native_present:
            raise ValidationError("native command claims have no installed native backend")
        mirror_evidence = (
            validate_installed_mirror(sdk_prefix, root, verification["target"], view_audio_archive)
            if gpu_claimed else None
        )
        rmlui_evidence = (
            validate_installed_rmlui(sdk_prefix, root) if gpu_claimed else None
        )
        installed_phase3_scenario = (
            validate_installed_phase3(prefix, root, journey_env)
            if native_claimed else True
        )
        installed_diagnose_gpu = (
            validate_installed_diagnose_gpu(prefix, journey_env)
            if native_claimed else True
        )
        web_claimed = all(
            verification["claims"]["targets"]["web"]["commands"][command]
            for command in ("build", "run", "test", "capture", "package")
        )
        web_present = all((prefix / "lib/vellum" / path).is_file() for path in (
            "vellum_web_backend.py", "bin/vellum-web-backend",
            "vellum_scenario.py",
            "web/manifest.json", "web/vellum_web_core.js", "web/vellum_web_core.wasm",
            "web/vellum_host.js",
            "web/browser_component_adapter.cpp",
            "web/text_semantics.js",
        )) and any((prefix / "lib/vellum" / path).is_file() for path in (
            "node/bin/node", "node/bin/node.exe",
        ))
        if web_claimed and not web_present:
            raise ValidationError("web command claims have no complete installed runtime/backend")
        installed_phase3_browser_scenario = True
        if web_claimed:
            installed_phase3_browser_scenario = validate_installed_phase3_browser(
                prefix, root, journey_env
            )
        custom_claimed = verification["claims"].get("custom_components") is True
        if custom_claimed and not component_abi_present:
            raise ValidationError("custom component claim has no installed ABI target/header")

        project = root / "application"
        created = json.loads(run([
            str(prefix / "bin/vellum"), "create", "Sterile Artifact App",
            "--directory", str(project), "--json",
        ], cwd=root, env=journey_env).stdout)
        doctor = json.loads(run([
            str(prefix / "bin/vellum"), "doctor", "--json",
        ], cwd=project, env=journey_env).stdout)
        imported = json.loads(run([
            str(prefix / "bin/vellum"), "import",
            str(SUPPORT_ROOT / "fixtures/design-ir/revision-a.source.json"),
            "--source-type", "figma", "--as", "main", "--json",
        ], cwd=project, env=journey_env).stdout)
        authored_source = project / "src/App.tsx"
        authored_source.write_text(
            '''import { importedBindings, importedDesign } from "@vellum/imported";\n'''
            '''import { Design, Stack, Text, useState } from "@vellum/ui";\n\n'''
            '''export function App() {\n'''
            '''  const [boards, setBoards] = useState(0);\n'''
            '''  if (!importedDesign) throw new Error("imported design is required");\n'''
            '''  return (\n'''
            '''    <Stack id="app-shell" style={{ width: 640, height: 400, gap: 8, backgroundColor: "#111827" }}>\n'''
            '''      <Text id="board-count" style={{ height: 28, fontSize: 18, color: "#ffffff" }}>Boards created: {boards}</Text>\n'''
            '''      <Design document={importedDesign} bindings={importedBindings}\n'''
            '''        actions={{ "boards.create": () => setBoards((count) => count + 1) }} />\n'''
            '''    </Stack>\n'''
            '''  );\n'''
            '''}\n''',
            encoding="utf-8",
        )
        authored_source_before = authored_source.read_bytes()
        authored_overlay = project / "design/overlays/main.authored.json"
        overlay = json.loads(authored_overlay.read_text(encoding="utf-8"))
        overlay["aliases"] = {
            "main/create-button-v1": "main/create-button-v2",
        }
        overlay["bindings"] = [{
            "action": "boards.create",
            "event": "press",
            "nodeId": "main/create-button-v1",
        }]
        authored_overlay.write_text(
            json.dumps(overlay, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        reimported = json.loads(run([
            str(prefix / "bin/vellum"), "reimport",
            "--source", str(SUPPORT_ROOT / "fixtures/design-ir/revision-b.source.json"),
            "--as", "main", "--json",
        ], cwd=project, env=journey_env).stdout)
        active_revision = json.loads(
            (project / "design/import.lock.json").read_text(encoding="utf-8")
        )["sources"]["main"]["activeRevision"]
        lock = json.loads((project / "framework.lock").read_text(encoding="utf-8"))
        if lock["framework"]["version"] != verification["framework_version"]:
            raise ValidationError("created project lock does not match the installed SDK artifact")
        expected_lock_identity = {
            "verified": True,
            "sha256": verification["sha256"],
            "target": verification["target"],
            "sourceCommit": verification["source_commit"],
        }
        if lock["framework"].get("artifact") != expected_lock_identity:
            raise ValidationError("created project lock does not pin the installed artifact SHA")
        if created.get("status") != "created" or doctor.get("status") != "ready":
            raise ValidationError("installed CLI create/doctor journey did not become ready")
        if imported.get("status") != "imported" or reimported.get("status") != "reimported":
            raise ValidationError("installed CLI import/reimport journey did not complete")
        if active_revision != "palette-board-b":
            raise ValidationError("installed CLI reimport did not advance the active revision")
        if authored_source.read_bytes() != authored_source_before:
            raise ValidationError("installed CLI reimport overwrote developer-owned application code")
        resolved_bindings = json.loads(
            (project / "ui/generated/main.bindings.json").read_text(encoding="utf-8")
        )["bindings"]
        if (
            len(resolved_bindings) != 1
            or resolved_bindings[0].get("action") != "boards.create"
            or resolved_bindings[0].get("resolvedNodeId") != "main/create-button-v2"
        ):
            raise ValidationError("installed CLI reimport did not preserve authored behavior")
        imported_scenario = project / "tests/scenarios/smoke.json"
        imported_scenario.write_text(json.dumps({
            "schema": "vellum.scenario.v1",
            "name": "imported-smoke",
            "viewport": {"width": 640, "height": 400},
            "steps": [
                {"action": "wait-for-idle"},
                {"action": "capture", "name": "before"},
                {"action": "press", "target": "main/create-button-v2"},
                {"action": "wait-for-idle"},
                {"action": "capture", "name": "after"},
            ],
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        zip_project = root / "zip-application"
        zip_created = json.loads(run([
            str(prefix / "bin/vellum"), "create", "Sterile ZIP App",
            "--directory", str(zip_project),
            "--from", "figma",
            str(SUPPORT_ROOT / "fixtures/design-ir/pulp-emitter-generic.pulp.zip"),
            "--json",
        ], cwd=root, env=journey_env).stdout)
        zip_lock = json.loads(
            (zip_project / "design/import.lock.json").read_text(encoding="utf-8")
        )["sources"]["main"]
        zip_snapshot = (
            zip_project / "sources/imported/main" /
            zip_lock["activeRevision"] / "source.pulp.zip"
        )
        zip_snapshot_verified = (
            zip_created.get("status") == "created"
            and zip_lock.get("sourceArtifactKind") == "pulp-zip"
            and zip_snapshot.read_bytes()
            == (
                SUPPORT_ROOT
                / "fixtures/design-ir/pulp-emitter-generic.pulp.zip"
            ).read_bytes()
        )
        if not zip_snapshot_verified:
            raise ValidationError("installed CLI create --from figma ZIP journey did not complete")

        for lane in ("figma-plugin", "figma-states"):
            validate_installed_frame_import(prefix, root, journey_env, lane)
        validate_installed_design_ir_import(prefix, root, journey_env)
        validate_installed_asset_imports(prefix, root, journey_env)

        native_enabled = all(
            verification["claims"]["targets"]["macos"]["commands"][name]
            for name in ("build", "run", "test", "capture", "package")
        )
        native_results: dict[str, dict[str, object]] = {}
        native_capture = project / "artifacts/installed-proof.png"
        native_montage = project / "artifacts/installed-montage.png"
        native_matrix_capture = project / "artifacts/installed-montage-captures/home.png"
        native_package = project / "dist/sterile-artifact-app.app"
        imported_bundle_contains_design = False
        native_capture_produced = False
        native_montage_produced = False
        native_package_produced = False
        custom_component_produced = False
        if native_enabled:
            validate_installed_source_imports(prefix, root, journey_env)
            validate_installed_v0_import(prefix, root, journey_env)
            validate_installed_source_detection(prefix, root, journey_env)
            validate_installed_stitch_import(prefix, root, journey_env)
            validate_installed_baked_emit(prefix, root, journey_env)
            for name, arguments in {
                "build": ["build"],
                "run": ["run", "--self-test", "--no-build"],
                "test": ["test", "--scenario", "smoke"],
                "capture": [
                    "capture", "--scenario", "smoke", "--output",
                    "artifacts/installed-proof.png",
                ],
                "montage": [
                    "capture", "--matrix", "tests/capture-matrix.json", "--montage",
                    "--output", "artifacts/installed-montage.png",
                ],
                "package": ["package", "--output", "dist"],
            }.items():
                native_results[name] = json.loads(run([
                    str(prefix / "bin/vellum"), *arguments, "--json",
                ], cwd=project, env=journey_env).stdout)
            if any(not value.get("ok") for value in native_results.values()):
                raise ValidationError("installed native CLI journey did not complete")
            native_bundle = project / ".vellum/build/macos/sterile-artifact-app.app/Contents/Resources/app.js"
            imported_bundle_contains_design = (
                native_bundle.is_file()
                and "Palette Board" in native_bundle.read_text(encoding="utf-8")
                and "main/app-root" in native_bundle.read_text(encoding="utf-8")
            )
            if not imported_bundle_contains_design:
                raise ValidationError("installed native app did not embed the imported DesignIR")
            if (not native_capture.is_file() or native_capture.read_bytes()[:4] != b"\x89PNG"):
                raise ValidationError("installed native capture did not produce a PNG")
            if (
                not native_montage.is_file() or native_montage.read_bytes()[:4] != b"\x89PNG"
                or not native_matrix_capture.is_file()
                or native_results["montage"].get("data", {}).get("backend", {}).get("data", {}).get("montage") is None
            ):
                raise ValidationError("installed capture matrix did not produce a PNG montage and source capture")
            if not (native_package / "Contents/MacOS/sterile-artifact-app").is_file():
                raise ValidationError("installed native package did not produce a runnable .app")
            native_capture_produced = True
            native_montage_produced = True
            native_package_produced = True

        web_results: dict[str, dict[str, object]] = {}
        web_reproducible = False
        web_runtime_exact = False
        web_node_self_contained = False
        web_same_source_imported_behavior = False
        if web_claimed:
            web_project = project
            for name, arguments in {
                "build": ["build", "--target", "web"],
                "test": ["test", "--target", "web", "--scenario", "smoke"],
                "run": ["run", "--target", "web", "--no-build"],
                "package_a": ["package", "--target", "web", "--output", "dist-a"],
                "package_b": ["package", "--target", "web", "--output", "dist-b"],
            }.items():
                web_results[name] = json.loads(run([
                    str(prefix / "bin/vellum"), *arguments, "--json",
                ], cwd=web_project, env=no_external_node).stdout)
            if any(not value.get("ok") for value in web_results.values()):
                raise ValidationError("installed web CLI journey did not complete")
            archives = [
                web_project / "dist-a/sterile-artifact-app-web.tar.gz",
                web_project / "dist-b/sterile-artifact-app-web.tar.gz",
            ]
            web_reproducible = (
                all(path.is_file() for path in archives) and
                hashlib.sha256(archives[0].read_bytes()).digest()
                == hashlib.sha256(archives[1].read_bytes()).digest()
            )
            built_wasm = web_project / ".vellum/build/web/vellum_web_core.wasm"
            installed_wasm = prefix / "lib/vellum/web/vellum_web_core.wasm"
            web_runtime_exact = built_wasm.read_bytes() == installed_wasm.read_bytes()
            web_doctor = json.loads(run([
                str(prefix / "bin/vellum"), "doctor", "--json",
            ], cwd=web_project, env=no_external_node).stdout)
            node_check = next(item for item in web_doctor["data"]["checks"] if item["name"] == "node")
            web_node_self_contained = "SDK-local" in node_check["detail"]
            web_bundle = web_project / ".vellum/build/web/app.js"
            web_same_source_imported_behavior = (
                web_bundle.is_file()
                and "main/create-button-v2" in web_bundle.read_text(encoding="utf-8")
                and "boards.create" in web_bundle.read_text(encoding="utf-8")
            )
            if (
                not web_reproducible or not web_runtime_exact
                or not web_node_self_contained or not web_same_source_imported_behavior
            ):
                raise ValidationError("installed web reproducibility/runtime/Node proof failed")
        if custom_claimed:
            custom_project = root / "custom-component-application"
            custom_created = json.loads(run([
                str(prefix / "bin/vellum"), "create", "Custom Component App",
                "--directory", str(custom_project), "--template", "cpp-component",
                "--no-verify", "--json",
            ], cwd=root, env=journey_env).stdout)
            if (
                custom_created.get("status") != "created"
                or custom_created.get("data", {}).get("template") != "cpp-component"
            ):
                raise ValidationError("installed CLI did not create the custom component app")
            custom_capture = custom_project / "artifacts/custom-component.png"
            custom_results = {
                "build": json.loads(run([
                    str(prefix / "bin/vellum"), "build", "--json",
                ], cwd=custom_project, env=journey_env).stdout),
                "test": json.loads(run([
                    str(prefix / "bin/vellum"), "test", "--scenario", "smoke",
                    "--json",
                ], cwd=custom_project, env=journey_env).stdout),
                "capture": json.loads(run([
                    str(prefix / "bin/vellum"), "capture", "--scenario", "smoke",
                    "--output", "artifacts/custom-component.png", "--json",
                ], cwd=custom_project, env=journey_env).stdout),
                "package": json.loads(run([
                    str(prefix / "bin/vellum"), "package", "--output", "dist", "--json",
                ], cwd=custom_project, env=journey_env).stdout),
            }
            custom_app = custom_project / ".vellum/build/macos/custom-component-app.app"
            custom_module = custom_app / "Contents/PlugIns/VellumComponents/level-meter.dylib"
            custom_package_module = (
                custom_project / "dist/custom-component-app.app/Contents/PlugIns/"
                "VellumComponents/level-meter.dylib"
            )
            custom_component_produced = (
                all(value.get("ok") for value in custom_results.values())
                and custom_results["build"].get("data", {}).get("backend", {}).get("data", {}).get("components") == ["level-meter"]
                and "components=1" in custom_results["capture"].get("data", {}).get("backend", {}).get("data", {}).get("host_output", "")
                and custom_module.is_file() and custom_package_module.is_file()
                and custom_capture.is_file() and custom_capture.read_bytes()[:4] == b"\x89PNG"
            )
            if not custom_component_produced:
                raise ValidationError("installed app-owned custom C++ component journey did not complete")

        unrelated = prefix / "share/unrelated/keep.txt"
        unrelated.parent.mkdir(parents=True)
        unrelated.write_text("not owned by Vellum\n", encoding="utf-8")
        uninstalled = run([
            "sh", str(SCRIPT_DIR / "install.sh"),
            "--uninstall", "--install-dir", str(prefix),
        ], cwd=root)
        uninstalled_again = run([
            "sh", str(SCRIPT_DIR / "install.sh"),
            "--uninstall", "--install-dir", str(prefix),
        ], cwd=root)
        uninstall_preserved_unrelated = (
            "Vellum installer: uninstalled" in uninstalled.stdout
            and "Vellum installer: already_absent" in uninstalled_again.stdout
            and unrelated.read_text(encoding="utf-8") == "not owned by Vellum\n"
            and not (prefix / "lib/vellum").exists()
            and not (prefix / "bin/vellum").exists()
        )
        if not uninstall_preserved_unrelated:
            raise ValidationError(
                "transactional uninstall was not idempotent or removed unrelated prefix data"
            )

    checks = {
        "checksum_and_payload_manifest": True,
        "runner_has_no_framework_checkout": not checkout_findings,
        "artifact_contamination_scan": verification["contamination_free"],
        "clean_prefix_install": True,
        "transactional_exact_reinstall": True,
        "transactional_install_verification": True,
        "transactional_uninstall_preserves_unrelated": uninstall_preserved_unrelated,
        "installed_artifact_identity": install_manifest == expected_manifest,
        "installed_cli_identity": installed_cli_version == expected_cli_version,
        "installed_tree_contamination_scan": not contamination,
        "relocatable_cmake_package": True,
        "gpu_authoring_ui_payload": not gpu_claimed or ui_present,
        "native_backend_payload": not native_claimed or native_present,
        "installed_diagnose_gpu": installed_diagnose_gpu,
        "custom_component_abi": not verification["claims"].get("custom_components") or component_abi_present,
        "installed_mirror_units": not gpu_claimed or mirror_evidence is not None,
        "installed_mirror_consumer": not gpu_claimed or mirror_evidence["consumer_ran"],
        "installed_mirror_phase6_debts_inert": not gpu_claimed or mirror_evidence["inertness"]["inert"],
        "installed_mirror_single_skia_provider": (
            not gpu_claimed or mirror_evidence["two_providers_refused"]
        ),
        "installed_rmlui_consumer": not gpu_claimed or rmlui_evidence["consumer_ran"],
        "installed_rmlui_missing_package_refused": (
            not gpu_claimed or rmlui_evidence["missing_package_refused"]
        ),
        "sterile_consumer_configure": True,
        "sterile_consumer_build": True,
        "sterile_consumer_test": True,
        "project_created_by_installed_cli": created.get("status") == "created",
        "installed_blank_template_selected": (
            created.get("data", {}).get("template") == "blank"
        ),
        "project_lock_matches_sdk": True,
        "project_lock_pins_artifact_sha": lock["framework"].get("artifact") == expected_lock_identity,
        "installed_cli_doctor": doctor.get("status") == "ready",
        "installed_cli_import": imported.get("status") == "imported",
        "installed_cli_reimport": reimported.get("status") == "reimported",
        "active_reimport_revision": active_revision == "palette-board-b",
        "authored_behavior_survives_reimport": (
            len(resolved_bindings) == 1
            and resolved_bindings[0].get("resolvedNodeId") == "main/create-button-v2"
        ),
        "installed_cli_pulp_zip_create_from": zip_created.get("status") == "created",
        "installed_imported_template_selected": (
            zip_created.get("data", {}).get("template") == "imported-app"
        ),
        "installed_pulp_zip_snapshot": zip_snapshot_verified,
        "native_capability_claim_consistent": all(
            verification["claims"]["targets"]["macos"]["commands"][name] is native_enabled
            for name in ("build", "run", "test", "capture", "package")
        ),
        "installed_native_build": not native_enabled or native_results["build"]["status"] == "built",
        "installed_native_finite_run": not native_enabled or native_results["run"]["status"] == "self_test_passed",
        "installed_native_scenario": not native_enabled or native_results["test"]["status"] == "tests_passed",
        "installed_phase3_unchanged_scenario": installed_phase3_scenario,
        "installed_imported_design_bundle": not native_enabled or imported_bundle_contains_design,
        "installed_native_capture": not native_enabled or native_capture_produced,
        "installed_native_montage": not native_enabled or native_montage_produced,
        "installed_native_package": not native_enabled or native_package_produced,
        "web_backend_payload": not web_claimed or web_present,
        "installed_web_build": not web_claimed or web_results["build"]["status"] == "built",
        "installed_web_real_chrome_scenario": not web_claimed or web_results["test"]["status"] == "tests_passed",
        "installed_web_run_instructions": not web_claimed or web_results["run"]["status"] == "ready_to_serve",
        "installed_web_reproducible_package": not web_claimed or web_reproducible,
        "installed_web_exact_wasm": not web_claimed or web_runtime_exact,
        "installed_sdk_local_node": not web_claimed or web_node_self_contained,
        "installed_web_same_source_imported_behavior": (
            not web_claimed or web_same_source_imported_behavior
        ),
        "installed_phase3_browser_scenario": installed_phase3_browser_scenario,
        "installed_custom_cpp_component": not custom_claimed or custom_component_produced,
        "installed_cpp_component_template_selected": (
            not custom_claimed
            or custom_created.get("data", {}).get("template") == "cpp-component"
        ),
    }
    if not all(passed is True for passed in checks.values()):
        failed = sorted(name for name, passed in checks.items() if passed is not True)
        raise ValidationError(f"installed SDK validation checks failed: {failed}")

    evidence = {
        "schema": "vellum.installed-sdk-validation.v1",
        "ok": True,
        "artifact": verification["artifact"],
        "artifact_sha256": verification["sha256"],
        "framework_version": verification["framework_version"],
        "cli_version": verification["cli_version"],
        "source_commit": verification["source_commit"],
        "source_tree_clean": verification["source_tree_clean"],
        "target": verification["target"],
        "claims": verification["claims"],
        "gpu_claims_required": require_gpu_claims,
        "checks": checks,
        "mirror": mirror_evidence,
        "rmlui": rmlui_evidence,
    }
    if require_gpu_claims:
        assess_sdk(evidence, RECEIPTS[1][1], verification["sha256"], verification["framework_version"],
                   verification["target"], verification["source_commit"], verification)
    return evidence


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--checksums", type=Path, required=True)
    parser.add_argument(
        "--view-audio-archive", type=Path,
        help="provenance-pinned Pulp libpulp-view-audio.a for mirror inertness proof",
    )
    parser.add_argument(
        "--require-gpu-claims", action="store_true",
        help="fail unless the artifact claims the GPU renderer and every native "
        "macOS command, so the checks those claims gate cannot be skipped",
    )
    parser.add_argument("--forbid-path", type=Path, default=REPO)
    parser.add_argument(
        "--runner-search-root",
        action="append",
        default=[],
        type=Path,
        help="bounded root that must not contain a Vellum source checkout",
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        evidence = validate(
            args.archive.resolve(),
            args.checksums.resolve(),
            args.forbid_path,
            args.runner_search_root,
            args.view_audio_archive.resolve() if args.view_audio_archive else None,
            require_gpu_claims=args.require_gpu_claims,
        )
    except (OSError, ValueError, InstallError, ValidationError) as error:
        print(f"vellum-installed-sdk-validation: {error}", file=sys.stderr)
        return 1
    rendered = json.dumps(evidence, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    if args.json:
        print(json.dumps(evidence, sort_keys=True, separators=(",", ":")))
    else:
        print(f"Validated installed SDK artifact: {evidence['artifact']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
