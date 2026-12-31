#!/usr/bin/env python3
"""Installed native application backend for Vellum projects on macOS, Linux and Windows."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import Any, Iterable

from vellum_dev import build_input_digest, staleness, write_source_digest
from vellum_manifest import (
    DESKTOP_TARGETS, HOST_TARGET, LOCK_NAME, LOCK_SCHEMA, ManifestError, imported_materialized_design,
    load_app_manifest, load_components_manifest,
)
from vellum_png import PngError, montage, read_png, write_png
from vellum_scenario import (
    SCENARIO_SCHEMAS,
    ScenarioValidationError,
    unproven_commands,
    validate_scenario_document,
)


RESULT_SCHEMA = "vellum.backend.result.v1"
CAPTURE_MATRIX_SCHEMA = "vellum.capture-matrix.v1"
MACOS_MINIMUM_VERSION = "15.0"
PACKAGED_APP_SCHEMA = "vellum.packaged-app.v1"
# What the Linux and Windows host writes once its first picture is in the window.
WINDOW_DRAWN = "vellum window=ok "
LAUNCH_SECONDS = 60.0
CLOSE_SECONDS = 15.0
# CreateProcess takes 32,767 characters.
WINDOWS_COMMAND_CHARACTERS = 32_000
PRIVATE_VELLUM_INCLUDE = re.compile(
    r'^\s*#\s*include\s*[<"](vellum/[^>"]+)[>"]', re.MULTILINE,
)


class BackendFailure(RuntimeError):
    def __init__(self, message: str, *, status: str = "backend_error", exit_code: int = 1):
        super().__init__(message)
        self.status = status
        self.exit_code = exit_code


class BackendArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise BackendFailure(message, status="invalid_arguments", exit_code=2)


def result(command: str, *, ok: bool, status: str, message: str,
           data: dict[str, Any] | None = None,
           diagnostics: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "schema": RESULT_SCHEMA,
        "command": command,
        "ok": ok,
        "status": status,
        "message": message,
        "data": data or {},
        "diagnostics": diagnostics or [],
    }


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
    project = project.resolve()
    if not isinstance(value, str) or not value or "\0" in value:
        raise BackendFailure(f"{label} must be a non-empty project-relative path", status="invalid_project")
    candidate = Path(value)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise BackendFailure(f"{label} must remain inside the project", status="invalid_project")
    resolved = (project / candidate).resolve()
    try:
        resolved.relative_to(project)
    except ValueError as error:
        raise BackendFailure(f"{label} escapes the project", status="invalid_project") from error
    return resolved


def output_path(project: Path, value: str | None, default: str, label: str) -> Path:
    path = safe_relative(project, value or default, label)
    if path == project:
        raise BackendFailure(f"{label} cannot be the project root", status="invalid_arguments", exit_code=2)
    return path


# The SDK targets that carry the application backend, and the slices a native
# component is built for so it loads wherever the packaged app runs.
COMPONENT_ARCHITECTURES = {
    "darwin-arm64": ("arm64",),
    "darwin-universal": ("arm64", "x86_64"),
}


@dataclass(frozen=True)
class AppLayout:
    """Where a built application keeps its parts on one desktop system."""

    executable: Path
    resources: Path
    libraries: Path
    # The fonts and the licence texts.
    assets: Path
    components: Path
    library_suffix: str


def app_layout(target: str, app: Path, slug: str) -> AppLayout:
    if target == "macos":
        contents = app / "Contents"
        return AppLayout(
            contents / "MacOS" / slug, contents / "Resources", contents / "Frameworks",
            contents / "Resources/vellum", contents / "PlugIns/VellumComponents", ".dylib",
        )
    if target == "windows":
        # Windows looks for a program's libraries beside it.
        return AppLayout(app / f"{slug}.exe", app / "resources", app,
                         app / "share/vellum", app / "components", ".dll")
    return AppLayout(app / slug, app / "resources", app / "lib",
                     app / "share/vellum", app / "components", ".so")


def app_directory(context: dict[str, Any]) -> Path:
    name = f"{context['slug']}.app" if context["target"] == "macos" else context["slug"]
    return context["root"] / ".vellum/build" / context["target"] / name


def sdk_root(target: str) -> Path:
    configured = os.environ.get("VELLUM_SDK_ROOT")
    if not configured:
        raise BackendFailure("VELLUM_SDK_ROOT is required", status="invalid_sdk")
    root = Path(configured).expanduser().resolve()
    metadata = load_json(root / "metadata.json", "vellum.sdk-artifact.v1", "sdk_metadata")
    capabilities = metadata.get("capabilities", {})
    provided = str(metadata.get("target")).partition("-")[0].replace("darwin", "macos")
    if provided == "macos":
        application = metadata["target"] in COMPONENT_ARCHITECTURES
    else:
        # Most Linux and Windows SDKs hold only the C++ libraries.
        application = provided in DESKTOP_TARGETS and \
            capabilities.get("targets", {}).get(provided, {}).get("commands", {}).get("build") is True
    if not application or capabilities.get("gpu_renderer") is not True:
        raise BackendFailure(
            "Installed SDK does not provide a GPU application backend",
            status="capability_unavailable",
            exit_code=4,
        )
    if target != provided:
        raise BackendFailure(
            f"Target '{target}' is unavailable; this SDK supports only {provided}",
            status="unsupported_target",
            exit_code=4,
        )
    return root


def project_context(project_argument: str, target: str) -> dict[str, Any]:
    project = Path(project_argument).expanduser().resolve()
    if not project.is_dir():
        raise BackendFailure(f"Project directory does not exist: {project}", status="invalid_project")
    lock = load_json(project / LOCK_NAME, LOCK_SCHEMA, "project_lock")
    try:
        manifest = load_app_manifest(project)
    except ManifestError as error:
        raise BackendFailure(str(error), status="invalid_app_manifest") from error
    identity = lock.get("project", {}).get("id")
    slug = lock.get("project", {}).get("slug")
    if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{24}", identity):
        raise BackendFailure("Project lock has an invalid project id", status="invalid_project_lock")
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        raise BackendFailure("Project lock has an invalid project slug", status="invalid_project_lock")
    entry = safe_relative(project, manifest["app"].get("entry"), "project entry")
    if not entry.is_file() or entry.suffix not in {".js", ".jsx", ".ts", ".tsx"}:
        raise BackendFailure(f"Project entry is missing or unsupported: {entry}", status="invalid_project")
    targets = manifest["targets"]
    if target not in targets.get("desktop", []):
        raise BackendFailure(
            f"Project does not enable the {target} target; add it to [targets].desktop in app.toml",
            status="unsupported_target", exit_code=4)
    application_id = manifest["app"].get("identifier")
    display_name = manifest["app"].get("name")
    if not isinstance(application_id, str) or not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", application_id):
        raise BackendFailure("Package application_id is invalid", status="invalid_package")
    if not isinstance(display_name, str) or not display_name.strip() or len(display_name) > 100:
        raise BackendFailure("Package display_name is invalid", status="invalid_package")
    if target == "linux" and slug in {"components", "lib", "resources", "share"}:
        raise BackendFailure(
            f"A Linux application cannot be called '{slug}': its folder has a directory of that name",
            status="invalid_package")
    try:
        components = load_components_manifest(
            project, manifest["native"]["components_manifest"]
        )
    except ManifestError as error:
        raise BackendFailure(str(error), status="invalid_component_manifest") from error
    return {
        "root": project,
        "target": target,
        "lock": lock,
        "entry": entry,
        "slug": slug,
        "application_id": application_id,
        "display_name": display_name.strip(),
        "version": manifest["app"]["version"],
        "capabilities": manifest["capabilities"],
        "components": components,
    }


def run_checked(arguments: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    # The host and Node write UTF-8 whatever the system's own code page is.
    completed = subprocess.run(arguments, cwd=cwd, text=True, encoding="utf-8", errors="replace",
                               capture_output=True, check=False)
    if completed.returncode:
        detail = (completed.stderr or completed.stdout).strip()
        raise BackendFailure(
            f"Command failed ({completed.returncode}): {' '.join(arguments)}\n{detail}",
            status="tool_failed",
        )
    return completed


def sdk_node(sdk: Path) -> Path:
    for node in (sdk / "node/bin/node", sdk / "node/bin/node.exe"):
        if node.is_file() and os.access(node, os.X_OK):
            return node
    raise BackendFailure("Installed SDK has no exact Node runtime", status="invalid_sdk")


def copy_frameworks(sdk: Path, destination: Path) -> list[str]:
    prefix = (sdk / "sdk").resolve()
    mirror = prefix / "mirror/lib"
    manifest = prefix / "share/vellum/runtime-images.json"
    if manifest.exists():
        try:
            images = json.loads(manifest.read_text(encoding="utf-8"))
            runtime_paths = [
                safe_relative(prefix, images[name], "runtime image")
                for name in ("provider", "foundation", "state-core")
            ]
        except (OSError, ValueError, KeyError, TypeError, BackendFailure) as error:
            raise BackendFailure(f"Invalid SDK runtime image manifest: {error}", status="invalid_sdk") from error
    else:
        # SDKs built before the runtime image manifest used stable filenames.
        runtime_paths = [
            prefix / "lib/libvellum-skia-dawn-provider.dylib",
            *(mirror / f"libvellum-mirror-{unit}.dylib" for unit in ("foundation", "state-core")),
        ]
    required = [
        prefix / "lib/libvellum-authoring.dylib",
        prefix / "lib/libvellum-gpu.dylib",
        *runtime_paths,
    ]
    # The provider links the mirrored units by @rpath.
    paths = required + [path for path in sorted(mirror.glob("libvellum-mirror-*.dylib"))
                        if path not in required]
    files = [(path.name, path) for path in paths]
    destination.mkdir(parents=True)
    for name, candidate in files:
        if not candidate.is_file():
            raise BackendFailure(f"Installed SDK is missing {candidate}", status="invalid_sdk")
        shutil.copy2(candidate, destination / name)
    return [name for name, _ in files]


def copy_desktop_libraries(sdk: Path, target: str, destination: Path) -> list[str]:
    """Copy every shared library of a Linux or Windows SDK beside each other, where they
    find one another. Windows also needs the Unicode data beside the renderer."""
    prefix = sdk / "sdk"
    if target == "windows":
        directories, patterns = (prefix / "bin", prefix / "mirror/bin"), ("*.dll", "icudtl.dat")
    else:
        directories, patterns = (prefix / "lib", prefix / "mirror/lib"), ("*.so", "*.so.*")
    files = {path.name: path for directory in reversed(directories)
             for pattern in patterns for path in directory.glob(pattern)}
    if not any("skia-dawn-provider" in name for name in files):
        raise BackendFailure(f"Installed SDK has no GPU renderer in {directories[0]}", status="invalid_sdk")
    destination.mkdir(parents=True, exist_ok=True)
    for name, path in sorted(files.items()):
        shutil.copy2(path, destination / name)
    return sorted(files)


PACKAGED_FONT_NAMES = (
    "Inter-Regular.ttf",
    "JetBrainsMono-Regular.ttf",
    "Jost-Regular.ttf",
    "Jost-Medium.ttf",
    "Jost-SemiBold.ttf",
    "Jost-Bold.ttf",
    "NotoSansJP[wght].ttf",
    "NotoSansArabic[wdth,wght].ttf",
)
LEGAL_DOCUMENT_NAMES = ("LICENSE.md", "NOTICE.md", "DEPENDENCIES.md")


def copy_runtime_assets(sdk: Path, assets: Path) -> None:
    source = sdk / "sdk/share/vellum/fonts"
    destination = assets / "fonts"
    for name in PACKAGED_FONT_NAMES:
        candidate = source / name
        if not candidate.is_file():
            raise BackendFailure(f"Installed SDK is missing {candidate}", status="invalid_sdk")
    destination.mkdir(parents=True)
    for name in PACKAGED_FONT_NAMES:
        shutil.copy2(source / name, destination / name)
    legal_source = sdk / "sdk/share/doc/Vellum"
    legal_destination = assets / "legal"
    for name in LEGAL_DOCUMENT_NAMES:
        candidate = legal_source / name
        if not candidate.is_file():
            raise BackendFailure(f"Installed SDK is missing {candidate}", status="invalid_sdk")
    legal_destination.mkdir(parents=True)
    for name in LEGAL_DOCUMENT_NAMES:
        shutil.copy2(legal_source / name, legal_destination / name)


def validate_component_source(path: Path) -> None:
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise BackendFailure(
            f"Cannot read custom component source {path}: {error}",
            status="invalid_component_source",
        ) from error
    if len(content.encode("utf-8")) > 4 * 1024 * 1024:
        raise BackendFailure("Custom component source exceeds 4 MiB", status="invalid_component_source")
    framework_includes = PRIVATE_VELLUM_INCLUDE.findall(content)
    forbidden = sorted(set(framework_includes) - {"vellum/components/abi.h"})
    if forbidden:
        raise BackendFailure(
            "Custom components may use only the public vellum/components/abi.h framework header; "
            f"forbidden includes: {forbidden}",
            status="private_component_api",
        )


def component_compiler() -> str:
    xcrun = shutil.which("xcrun")
    if xcrun:
        return run_checked([xcrun, "--find", "clang++"]).stdout.strip()
    compiler = shutil.which("clang++")
    if compiler:
        return compiler
    raise BackendFailure("clang++ is required for native custom components", status="tool_unavailable")


def component_sdk_root() -> Path:
    xcrun = shutil.which("xcrun")
    if not xcrun:
        raise BackendFailure(
            "xcrun is required to locate the macOS SDK for native custom components",
            status="tool_unavailable",
        )
    value = run_checked([xcrun, "--sdk", "macosx", "--show-sdk-path"]).stdout.strip()
    if not value:
        raise BackendFailure(
            "xcrun did not return a macOS SDK path for native custom components",
            status="tool_unavailable",
        )
    root = Path(value).expanduser().resolve()
    if not root.is_dir():
        raise BackendFailure(
            f"xcrun returned a missing macOS SDK path: {root}",
            status="tool_unavailable",
        )
    return root


def macos_component_command(
    sdk_target: str, include: Path, source: Path, output: Path,
) -> list[str]:
    architectures = [flag for arch in COMPONENT_ARCHITECTURES[sdk_target] for flag in ("-arch", arch)]
    return [
        component_compiler(), *architectures, "-std=c++20", "-dynamiclib", "-fvisibility=hidden",
        "-fvisibility-inlines-hidden", "-DVELLUM_COMPONENT_BUILD=1",
        "-isysroot", str(component_sdk_root()),
        f"-mmacosx-version-min={MACOS_MINIMUM_VERSION}",
        "-I", str(include), str(source), "-o", str(output),
        f"-Wl,-install_name,@rpath/{output.name}",
        "-Wl,-undefined,error",
    ]


def desktop_component_command(
    context: dict[str, Any], include: Path, source: Path, output: Path,
) -> list[str]:
    """The compiler command of a Linux or Windows custom component."""
    if context["target"] == "linux":
        compiler = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
        if not compiler:
            raise BackendFailure("A C++ compiler is required for native custom components",
                                 status="tool_unavailable")
        return [compiler, "-std=c++20", "-O2", "-shared", "-fPIC", "-fvisibility=hidden",
                "-fvisibility-inlines-hidden", "-DVELLUM_COMPONENT_BUILD=1", "-I", str(include),
                str(source), "-o", str(output), "-Wl,--no-undefined"]
    compiler = shutil.which("cl")
    if not compiler:
        raise BackendFailure(
            "cl.exe is required for native custom components; run vellum from a "
            "Developer Command Prompt for Visual Studio", status="tool_unavailable")
    # The compiler's own files stay out of the application.
    objects = context["root"] / ".vellum/build/component-objects"
    objects.mkdir(parents=True, exist_ok=True)
    return [compiler, "/nologo", "/std:c++20", "/EHsc", "/O2", "/MD", "/LD", "/utf-8",
            "/DVELLUM_COMPONENT_BUILD=1", "/I", str(include), str(source),
            f"/Fo{objects / output.stem}.obj", f"/Fe{output}",
            "/link", f"/IMPLIB:{objects / output.stem}.lib"]


def build_component_modules(
    context: dict[str, Any], sdk: Path, destination: Path,
) -> list[dict[str, str]]:
    declarations = context["components"]
    if not declarations:
        return []
    metadata = load_json(sdk / "metadata.json", "vellum.sdk-artifact.v1", "sdk_metadata")
    if metadata.get("capabilities", {}).get("custom_components") is not True:
        raise BackendFailure(
            "Installed SDK does not provide the custom component ABI",
            status="capability_unavailable", exit_code=4,
        )
    sdk_include_root = sdk / "sdk/include"
    abi = sdk_include_root / "vellum/components/abi.h"
    if not abi.is_file():
        raise BackendFailure("Installed SDK is missing the custom component ABI header", status="invalid_sdk")
    include_root = context["root"] / ".vellum/build/component-abi/include"
    projected_abi = include_root / "vellum/components/abi.h"
    projected_abi.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(abi, projected_abi)
    destination.mkdir(parents=True)
    modules: list[dict[str, str]] = []
    for declaration in declarations:
        source = safe_relative(
            context["root"], declaration["native_source"],
            f"custom component {declaration['id']} native source",
        )
        validate_component_source(source)
        if context["target"] == "macos":
            output = destination / f"{declaration['id']}.dylib"
            command = macos_component_command(metadata["target"], include_root, source, output)
        else:
            output = destination / (declaration["id"] + (".dll" if context["target"] == "windows" else ".so"))
            command = desktop_component_command(context, include_root, source, output)
        run_checked(command, cwd=context["root"])
        modules.append({"id": declaration["id"], "path": str(output)})
    return modules


def write_app_description(context: dict[str, Any], app: Path, resources: Path) -> None:
    """Write what the application is called and keeps, where the system's host reads it."""
    persistence = context["capabilities"]["persistence"]
    if context["target"] != "macos":
        (resources / "app.json").write_text(json.dumps({
            "schema": PACKAGED_APP_SCHEMA,
            "name": context["display_name"],
            "identifier": context["application_id"],
            "version": context["version"],
            "persistence": persistence,
        }, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        return
    info = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleDisplayName": context["display_name"],
        "CFBundleExecutable": context["slug"],
        "CFBundleIdentifier": context["application_id"],
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": context["display_name"],
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": context["version"],
        "CFBundleVersion": "1",
        "LSMinimumSystemVersion": MACOS_MINIMUM_VERSION,
        "NSHighResolutionCapable": True,
        "VellumPersistence": persistence,
    }
    with (app / "Contents/Info.plist").open("wb") as output:
        plistlib.dump(info, output, sort_keys=True)


def build_app(context: dict[str, Any], sdk: Path, dev_reload: bool = False) -> dict[str, Any]:
    project: Path = context["root"]
    target = context["target"]
    source_digest = build_input_digest(project)
    app = app_directory(context)
    staging = app.with_name(f".{app.name}.staging")
    if staging.exists():
        shutil.rmtree(staging)
    layout = app_layout(target, staging, context["slug"])
    layout.executable.parent.mkdir(parents=True)
    layout.resources.mkdir(parents=True)
    host = sdk / "sdk/bin" / ("vellum-app-host.exe" if target == "windows" else "vellum-app-host")
    bundler = sdk / "ui/scripts/build-project.mjs"
    if not host.is_file() or not os.access(host, os.X_OK):
        raise BackendFailure("Installed SDK has no executable vellum-app-host", status="invalid_sdk")
    if not bundler.is_file():
        raise BackendFailure("Installed SDK has no @vellum/ui project bundler", status="invalid_sdk")
    bundle = layout.resources / "app.js"
    bundle_command = [str(sdk_node(sdk)), str(bundler), str(context["entry"]), str(bundle)]
    try:
        imported_design = imported_materialized_design(project)
    except ManifestError as error:
        raise BackendFailure(str(error), status="invalid_imported_design") from error
    if imported_design is not None:
        bundle_command.append(str(imported_design))
    run_checked(bundle_command, cwd=project)
    source_map = bundle.with_suffix(f"{bundle.suffix}.map")
    if not source_map.is_file():
        raise BackendFailure(
            "Installed UI bundler omitted the required application source map",
            status="tool_failed",
        )
    shutil.copy2(host, layout.executable)
    layout.executable.chmod(0o755)
    if target == "macos":
        library_names = copy_frameworks(sdk, layout.libraries)
    else:
        library_names = copy_desktop_libraries(sdk, target, layout.libraries)
    copy_runtime_assets(sdk, layout.assets)
    build_component_modules(context, sdk, layout.components)
    write_app_description(context, staging, layout.resources)
    if build_input_digest(project) != source_digest:
        raise BackendFailure(
            "Project sources changed during the build; run vellum build again",
            status="source_changed",
        )
    write_source_digest(layout.resources, source_digest)
    if dev_reload and target != "macos":
        close_running_app(context)
    if app.exists():
        retired = app.with_name(f".{app.name}.retired")
        if retired.exists():
            shutil.rmtree(retired)
        try:
            running = built_app(context)["executable"]
            if target == "windows" and running.is_file():
                # A running program's folder can be renamed there but not
                # deleted; its file cannot be opened for writing.
                with running.open("r+b"):
                    pass
            app.rename(retired)
        except PermissionError as error:
            raise BackendFailure(
                f"Cannot replace {app}; close the running application and build again",
                status="app_running",
            ) from error
        shutil.rmtree(retired)
    os.replace(staging, app)
    return {**built_app(context), "libraries": library_names}


def built_app(context: dict[str, Any]) -> dict[str, Any]:
    app = app_directory(context)
    layout = app_layout(context["target"], app, context["slug"])
    return {
        "app": app,
        "bundle": layout.resources / "app.js",
        "source_map": layout.resources / "app.js.map",
        "resources": layout.resources,
        "executable": layout.executable,
        "libraries": [],
        "components": [
            {"id": item["id"], "path": str(layout.components / (item["id"] + layout.library_suffix))}
            for item in context["components"]
        ],
    }


def require_fresh_build(context: dict[str, Any], resources: Path) -> None:
    problem = staleness(resources, context["root"])
    if problem:
        raise BackendFailure(problem, status="build_stale")


def ensure_app(context: dict[str, Any], sdk: Path, no_build: bool = False) -> dict[str, Any]:
    if not no_build:
        return build_app(context, sdk)
    app = built_app(context)
    if not app["executable"].is_file() or not app["bundle"].is_file():
        raise BackendFailure("No built app exists; run vellum build first", status="build_missing")
    if not app["source_map"].is_file():
        raise BackendFailure("Built app is missing its source map", status="build_missing")
    if any(not Path(item["path"]).is_file() for item in app["components"]):
        raise BackendFailure("Built app is missing a declared custom component module", status="build_missing")
    require_fresh_build(context, app["resources"])
    return app


def program_of(process: int, target: str) -> str:
    """The program a Linux or Windows process runs; empty when there is no such process."""
    if target == "windows":
        listing = subprocess.run(["tasklist", "/FI", f"PID eq {process}", "/FO", "CSV", "/NH"],
                                 capture_output=True, check=False).stdout.decode("utf-8", "replace")
        # Without a match it writes a sentence, not a quoted row.
        return listing.split('"')[1] if listing.startswith('"') else ""
    try:
        return os.readlink(f"/proc/{process}/exe").removesuffix(" (deleted)")
    except OSError:
        return ""


def close_running_app(context: dict[str, Any]) -> None:
    """Ask the application that `vellum run` started to close, and wait until it has.

    Closing it as its user would lets it save its state. It is never ended by force.
    """
    record = app_directory(context).parent / "running.json"
    executable = built_app(context)["executable"]
    expected = executable.name if context["target"] == "windows" else str(executable)
    try:
        process = json.loads(record.read_text(encoding="utf-8"))["process"]
    except (OSError, ValueError, KeyError, TypeError):
        return
    # The system may have given the number to another program since.
    if isinstance(process, int) and program_of(process, context["target"]) == expected:
        if context["target"] == "windows":
            subprocess.run(["taskkill", "/PID", str(process)], capture_output=True, check=False)
        else:
            os.kill(process, signal.SIGTERM)
        deadline = time.monotonic() + CLOSE_SECONDS
        while program_of(process, context["target"]) == expected:
            if time.monotonic() >= deadline:
                raise BackendFailure(
                    f"The running application did not close within {CLOSE_SECONDS:.0f} seconds",
                    status="reload_stop_failed")
            time.sleep(0.05)
    record.unlink(missing_ok=True)


def launch_app(context: dict[str, Any], app: dict[str, Any]) -> None:
    """Start a Linux or Windows application and wait until its window shows a picture."""
    directory = app["app"].parent
    log = directory / "run.log"
    # Nothing of this process stays open in the application: a caller that
    # reads this process's output would wait for the application to end.
    with log.open("wb") as output:
        process = subprocess.Popen(
            [str(app["executable"])], cwd=context["root"], stdin=subprocess.DEVNULL,
            stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
    (directory / "running.json").write_text(json.dumps({"process": process.pid}) + "\n", encoding="utf-8")
    deadline = time.monotonic() + LAUNCH_SECONDS
    while True:
        status = process.poll()
        text = log.read_text(encoding="utf-8", errors="replace")
        if WINDOW_DRAWN in text:
            return
        if status is not None:
            raise BackendFailure(f"The application ended with status {status} before it drew its window\n"
                                 + text[-2000:].strip(), status="launch_failed")
        if time.monotonic() >= deadline:
            process.terminate()
            raise BackendFailure(f"The application drew no window within {LAUNCH_SECONDS:.0f} seconds\n"
                                 + text[-2000:].strip(), status="launch_failed")
        time.sleep(0.05)


COMMAND_PROOF = re.compile(r"^command=(?P<target>.+) invoked=1 changed=1$", re.MULTILINE)


def require_command_proof(context: dict[str, Any], scenario_value: str | None, host_output: str) -> None:
    """The host prints one line for each command step whose handler it ran
    and whose rendered tree it saw change. A scenario passes only when those
    lines are its command steps, in order."""
    name = scenario_value or "smoke"
    relative = name if name.endswith(".json") or "/" in name else f"tests/scenarios/{name}.json"
    scenario = json.loads(safe_relative(context["root"], relative, "scenario").read_text(encoding="utf-8"))
    proven = [match["target"] for match in COMMAND_PROOF.finditer(host_output)]
    unproven = unproven_commands(scenario, proven)
    if unproven:
        raise BackendFailure(
            "Native host did not prove its command steps ran and changed the rendered tree: "
            + ", ".join(unproven), status="test_failed")


def scenario_arguments(
    context: dict[str, Any],
    scenario_value: str | None,
    frame_directory: Path | None = None,
) -> tuple[list[str], str]:
    project: Path = context["root"]
    name = scenario_value or "smoke"
    relative = name if name.endswith(".json") or "/" in name else f"tests/scenarios/{name}.json"
    scenario_path = safe_relative(project, relative, "scenario")
    try:
        scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise BackendFailure(
            f"Cannot read scenario at {scenario_path}: {error}",
            status="invalid_scenario",
        ) from error
    if not isinstance(scenario, dict) or scenario.get("schema") not in SCENARIO_SCHEMAS:
        raise BackendFailure(
            f"Unsupported scenario schema at {scenario_path}",
            status="invalid_scenario",
        )
    try:
        validate_scenario_document(scenario)
    except ScenarioValidationError as error:
        status = (
            "unsupported_scenario_action"
            if str(error).startswith("Unsupported scenario action:")
            else "invalid_scenario"
        )
        raise BackendFailure(str(error), status=status) from error

    scenario_name = scenario["name"]
    arguments: list[str] = []
    capabilities = context.get("capabilities")
    if isinstance(capabilities, dict):
        arguments.extend([
            "--service-capabilities",
            json.dumps(
                capabilities, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False,
            ),
        ])
    viewport = scenario.get("viewport")
    if viewport:
        arguments.extend(["--expect-width", str(viewport["width"])])
        arguments.extend(["--expect-height", str(viewport["height"])])

    if any(step["action"] == "advance" for step in scenario["steps"]):
        arguments.append("--manual-clock")

    if frame_directory is not None:
        arguments.extend(["--capture-dir", str(frame_directory)])

    for index, step in enumerate(scenario["steps"]):
        action = step["action"]
        if action == "capture" and frame_directory is not None:
            name = step.get("name") or step.get("value") or f"capture-{index}"
            arguments.extend(["--capture-step", name])
            continue
        if action in {"wait-for-idle", "capture"}:
            continue
        if action in {"press", "click"}:
            target = step.get("target") or step["id"]
            arguments.extend(["--press", target])
            continue
        if action == "focus":
            arguments.extend(["--focus", step["target"]])
            continue
        if action == "input":
            value_key = "value" if "value" in step else "text"
            arguments.extend(["--input", step["target"], step[value_key]])
            continue
        if action == "key":
            value_key = "value" if "value" in step else "key"
            arguments.extend(["--key", step["target"], step[value_key]])
            continue
        if action == "compose":
            value_key = "value" if "value" in step else "text"
            arguments.extend(["--compose", step["target"], step[value_key]])
            continue
        if action == "assert-accessibility":
            arguments.extend([
                "--assert-accessibility", step["target"],
                json.dumps(
                    step["expect"], sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False,
                ),
            ])
            continue
        if action == "assert-text":
            arguments.extend(["--assert-text", step["target"], str(step["expect"])])
            continue
        if action == "touch":
            arguments.extend([
                "--touch", step["target"],
                json.dumps(
                    step["event"].get("payload"),
                    sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                ),
            ])
            continue
        if action == "command":
            arguments.extend(["--command", step["target"]])
            continue
        if action == "service-result":
            arguments.extend([
                "--service-result", step["target"],
                json.dumps(
                    step["service"], sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False,
                ),
            ])
            continue
        if action == "advance":
            arguments.extend(["--advance", str(step["ms"])])
            continue
        if action == "throw":
            arguments.extend([
                "--expected-throw", step["target"], str(step.get("expect", "")),
            ])
            continue
        raise AssertionError(f"validated scenario action was not lowered: {action}")
    return arguments, scenario_name


def parse_hex_color(value: object) -> tuple[int, int, int, int]:
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?", value):
        raise BackendFailure("Capture matrix background must be #RRGGBB or #RRGGBBAA", status="invalid_capture_matrix")
    encoded = value[1:]
    channels = tuple(int(encoded[index:index + 2], 16) for index in range(0, len(encoded), 2))
    return (*channels, 255) if len(channels) == 3 else channels  # type: ignore[return-value]


def capture_matrix(context: dict[str, Any], matrix_value: str) -> dict[str, Any]:
    path = safe_relative(context["root"], matrix_value, "capture matrix")
    matrix = load_json(path, CAPTURE_MATRIX_SCHEMA, "capture_matrix")
    if set(matrix) - {"schema", "captures", "columns", "gap", "background"}:
        raise BackendFailure("Capture matrix contains unknown fields", status="invalid_capture_matrix")
    captures = matrix.get("captures")
    if not isinstance(captures, list) or not 1 <= len(captures) <= 100:
        raise BackendFailure("Capture matrix must contain 1-100 captures", status="invalid_capture_matrix")
    normalized: list[dict[str, str]] = []
    names: set[str] = set()
    for index, item in enumerate(captures):
        if not isinstance(item, dict) or set(item) != {"name", "scenario"}:
            raise BackendFailure(f"Capture matrix item {index} is malformed", status="invalid_capture_matrix")
        name = item.get("name")
        scenario = item.get("scenario")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9_-]{0,63})", name):
            raise BackendFailure(f"Capture matrix item {index} has an invalid name", status="invalid_capture_matrix")
        if name in names:
            raise BackendFailure(f"Capture matrix name is duplicated: {name}", status="invalid_capture_matrix")
        if not isinstance(scenario, str) or not scenario or "\0" in scenario:
            raise BackendFailure(f"Capture matrix item {index} has an invalid scenario", status="invalid_capture_matrix")
        names.add(name)
        normalized.append({"name": name, "scenario": scenario})
    columns = matrix.get("columns")
    gap = matrix.get("gap", 16)
    if columns is not None and (isinstance(columns, bool) or not isinstance(columns, int) or not 1 <= columns <= len(normalized)):
        raise BackendFailure("Capture matrix columns are invalid", status="invalid_capture_matrix")
    if isinstance(gap, bool) or not isinstance(gap, int) or not 0 <= gap <= 1024:
        raise BackendFailure("Capture matrix gap is invalid", status="invalid_capture_matrix")
    background = parse_hex_color(matrix.get("background", "#181A20"))
    return {
        "path": path, "captures": normalized, "columns": columns,
        "gap": gap, "background": background,
    }


def execute_host(app: dict[str, Any], arguments: list[str]) -> subprocess.CompletedProcess[str]:
    components = [
        argument
        for item in app.get("components", [])
        for argument in ("--component", f"{item['id']}={item['path']}")
    ]
    command = [str(app["executable"]), "--self-test", *components, *arguments]
    if app["executable"].suffix == ".exe" and len(subprocess.list2cmdline(command)) > WINDOWS_COMMAND_CHARACTERS:
        raise BackendFailure(
            f"This scenario needs more than the {WINDOWS_COMMAND_CHARACTERS} characters a Windows "
            "command holds; split it into several scenarios", status="invalid_scenario")
    return run_checked(command)


def command_result(command: str, args: argparse.Namespace, context: dict[str, Any], sdk: Path) -> dict[str, Any]:
    target = context["target"]
    if command == "build":
        app = build_app(context, sdk, args.dev_reload)
        return result(command, ok=True, status="built", message=f"Built {app['app']}", data={
            "target": target,
            "app": str(app["app"]),
            "bundle": str(app["bundle"]),
            "source_map": str(app["source_map"]),
            "frameworks": app["libraries"],
            "components": [item["id"] for item in app["components"]],
        })
    if command == "run":
        app = ensure_app(context, sdk, args.no_build)
        if args.self_test or args.no_window:
            completed = execute_host(app, [])
            return result(command, ok=True, status="self_test_passed", message="Native app self-test passed", data={
                "target": target, "app": str(app["app"]), "host_output": completed.stdout.strip(),
            })
        if target != "macos":
            if args.dev_reload:
                close_running_app(context)
            launch_app(context, app)
        elif args.dev_reload:
            script = f'tell application id {json.dumps(context["application_id"])} to quit'
            stopped = subprocess.run(
                ["osascript", "-e", script], text=True, capture_output=True, check=False
            )
            if stopped.returncode != 0:
                raise BackendFailure(
                    "Could not stop the running native app before hot reload: "
                    + (stopped.stderr.strip() or stopped.stdout.strip() or "unknown osascript error"),
                    status="reload_stop_failed",
                )
        if target == "macos":
            run_checked(["open", str(app["app"])])
        status = "reloaded" if args.dev_reload else "launched"
        return result(command, ok=True, status=status, message=f"{status.title()} {app['app']}", data={
            "target": target, "app": str(app["app"]),
            "continuity": (
                "persisted-state-v1"
                if args.dev_reload and context["capabilities"]["persistence"] == "state-v1"
                else "none"
            ),
        })
    if command == "test":
        app = ensure_app(context, sdk)
        scenario_args, scenario_name = scenario_arguments(context, args.scenario)
        completed = execute_host(app, scenario_args)
        require_command_proof(context, args.scenario, completed.stdout)
        return result(command, ok=True, status="tests_passed", message=f"Scenario '{scenario_name}' passed", data={
            "target": target, "scenario": scenario_name,
            "app": str(app["app"]), "host_output": completed.stdout.strip(),
        })
    if command == "capture":
        app = ensure_app(context, sdk)
        if args.matrix:
            if args.scenario:
                raise BackendFailure("--matrix cannot be combined with --scenario", status="invalid_arguments", exit_code=2)
            matrix = capture_matrix(context, args.matrix)
            if args.montage:
                montage_output = output_path(
                    context["root"], args.output, "artifacts/montage.png", "montage output"
                )
                if montage_output.suffix.lower() != ".png":
                    raise BackendFailure("Montage output must end in .png", status="invalid_arguments", exit_code=2)
                capture_directory = montage_output.parent / f"{montage_output.stem}-captures"
            else:
                capture_directory = output_path(
                    context["root"], args.output, "artifacts/captures", "capture output"
                )
                if capture_directory.suffix.lower() == ".png":
                    raise BackendFailure("Matrix output without --montage must be a directory", status="invalid_arguments", exit_code=2)
                montage_output = None
            results: list[dict[str, Any]] = []
            images = []
            capture_directory.mkdir(parents=True, exist_ok=True)
            for item in matrix["captures"]:
                scenario_args, scenario_name = scenario_arguments(context, item["scenario"])
                output = capture_directory / f"{item['name']}.png"
                output.unlink(missing_ok=True)
                completed = execute_host(app, [*scenario_args, "--capture", str(output)])
                if not output.is_file():
                    raise BackendFailure("Native host did not produce a matrix capture", status="capture_failed")
                try:
                    image = read_png(output)
                except PngError as error:
                    raise BackendFailure(f"Matrix capture is not a supported PNG: {error}", status="capture_failed") from error
                images.append(image)
                results.append({
                    "name": item["name"], "scenario": scenario_name,
                    "output": str(output), "width": image.width, "height": image.height,
                    "bytes": output.stat().st_size, "host_output": completed.stdout.strip(),
                })
            montage_data = None
            if montage_output is not None:
                try:
                    composed = montage(
                        images, columns=matrix["columns"], gap=matrix["gap"],
                        background=matrix["background"],
                    )
                    write_png(montage_output, composed)
                except PngError as error:
                    raise BackendFailure(f"Could not compose capture montage: {error}", status="capture_failed") from error
                montage_data = {
                    "output": str(montage_output), "width": composed.width,
                    "height": composed.height, "bytes": montage_output.stat().st_size,
                }
            return result(command, ok=True, status="captured", message=f"Captured {len(results)} matrix views", data={
                "target": target, "matrix": str(matrix["path"]),
                "captures": results, "montage": montage_data,
            })
        if args.montage:
            raise BackendFailure("--montage requires --matrix", status="invalid_arguments", exit_code=2)
        scenario_name = scenario_arguments(context, args.scenario)[1]
        output = output_path(context["root"], args.output, f"artifacts/{scenario_name}.png", "capture output")
        if output.suffix.lower() != ".png":
            raise BackendFailure("Capture output must end in .png", status="invalid_arguments", exit_code=2)
        # Named capture steps write one frame each beside the final capture.
        scenario_args, _ = scenario_arguments(
            context, args.scenario, output.parent / f"{output.stem}-frames"
        )
        completed = execute_host(app, [*scenario_args, "--capture", str(output)])
        if not output.is_file():
            raise BackendFailure("Native host did not produce the requested capture", status="capture_failed")
        return result(command, ok=True, status="captured", message=f"Captured {output}", data={
            "target": target, "scenario": scenario_name,
            "output": str(output), "bytes": output.stat().st_size,
            "host_output": completed.stdout.strip(),
        })
    if command == "package":
        app = ensure_app(context, sdk)
        output_dir = output_path(context["root"], args.output, "dist", "package output")
        output_dir.mkdir(parents=True, exist_ok=True)
        packaged = output_dir / app["app"].name
        if packaged.exists():
            raise BackendFailure(f"Package destination already exists: {packaged}", status="destination_not_empty")
        shutil.copytree(app["app"], packaged)
        if target == "macos" and shutil.which("codesign"):
            run_checked(["codesign", "--force", "--deep", "--sign", "-", str(packaged)])
        return result(command, ok=True, status="packaged", message=f"Packaged {packaged}", data={
            "target": target, "format": "app" if target == "macos" else "folder", "output": str(packaged),
        })
    raise BackendFailure(f"Unsupported native command: {command}", status="unsupported_command", exit_code=2)


def parser(command: str) -> argparse.ArgumentParser:
    value = BackendArgumentParser(add_help=False)
    value.add_argument("--project", required=True)
    value.add_argument("--json", action="store_true", required=True)
    if command in {"build", "run", "test", "capture", "package"}:
        value.add_argument("--target", default=HOST_TARGET)
    if command in {"build", "run"}:
        value.add_argument("--dev-reload", action="store_true")
    if command == "run":
        value.add_argument("--no-build", action="store_true")
        value.add_argument("--self-test", action="store_true")
        value.add_argument("--no-window", action="store_true")
    if command in {"test", "capture"}:
        value.add_argument("--scenario")
    if command in {"capture", "package"}:
        value.add_argument("--output")
    if command == "capture":
        value.add_argument("--matrix")
        value.add_argument("--montage", action="store_true")
    return value


def main(argv: Iterable[str] | None = None) -> int:
    raw = list(argv if argv is not None else sys.argv[1:])
    command = raw.pop(0) if raw else ""
    try:
        if command not in {"build", "run", "test", "capture", "package"}:
            raise BackendFailure(f"Unsupported native command: {command}", status="unsupported_command", exit_code=2)
        args = parser(command).parse_args(raw)
        sdk = sdk_root(args.target)
        payload = command_result(command, args, project_context(args.project, args.target), sdk)
        emit(payload)
        return 0
    except BackendFailure as error:
        emit(result(command or "unknown", ok=False, status=error.status, message=str(error)))
        return error.exit_code
    except (OSError, ValueError) as error:
        emit(result(command or "unknown", ok=False, status="backend_error", message=str(error)))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
