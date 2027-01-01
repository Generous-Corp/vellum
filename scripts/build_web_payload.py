#!/usr/bin/env python3
"""Build the exact, checkout-independent Vellum browser runtime payload."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from install_core import (  # noqa: E402
    WEB_VIEW_INVENTORY, WEB_VIEW_SKIA_ARCHIVES, payload_contamination_findings, web_view_problem,
)


SCHEMA = "vellum.web-payload.v1"
REPO = Path(__file__).resolve().parents[1]


# The framework headers web/view/ leaves out.
EXCLUDED_HEADERS = frozenset(f"vellum/{name}" for name in (
    # The script engine and the JSON helpers: nothing in the library implements
    # them, and their choc headers do not compile for browsers.
    "dataplane/value_channel_json.hpp", "state/param_json.hpp", "view/hot_reload.hpp", "view/js_engine.hpp",
    "view/js_engine_recommend.hpp", "view/parameter_binding.hpp", "view/script_engine.hpp",
    "view/scripted_ui.hpp", "view/value_channel_json.hpp", "view/widget_bridge.hpp",
    # The Dawn device, and what includes it. The mirror's copies refuse to
    # compile for a consumer too.
    "render/bench/perf_counters.hpp", "render/gpu_compute.hpp", "render/gpu_diagnostics.hpp", "render/gpu_pass.hpp",
    "render/gpu_proc_installer.hpp", "render/gpu_render_time.hpp", "render/gpu_start.hpp",
    "render/gpu_startup_report.hpp", "render/gpu_surface.hpp", "render/headless_surface.hpp", "render/skia_surface.hpp",
    # Other platforms.
    "platform/android/motion_bridge.h", "view/platform/ios_au_editor_controller.h",
))

# headers_digest() of the Skia and choc headers web/view/include/ holds. A new
# renderer lock or choc commit changes it, and the build then names the new one.
THIRD_PARTY_HEADERS_SHA256 = "7773e0566e8d9667cd398ebdee8ad8e9e8ef0f6a7ff237c14d670221f831b020"


class WebPayloadError(RuntimeError):
    pass


# Skia's build names an object after its library: libpng.pngread.o. These are Skia's own.
SKIA_LIBRARIES = {"libskcms", "libskia", "libskparagraph", "libskresources", "libskshaper", "libskunicode_core",
                  "libskunicode_icu", "libsvg"}
# The NOTICE.md section of each library Skia's archives contain.
SKIA_BUNDLED_NOTICES = {
    "libbrotli": "Brotli in Skia for browsers", "libexpat": "Expat", "libfreetype2": "FreeType in Skia for browsers",
    "libharfbuzz": "HarfBuzz", "libicu": "ICU", "libjpeg": "libjpeg-turbo", "libjpeg12": "libjpeg-turbo",
    "libjpeg16": "libjpeg-turbo", "libpng": "libpng", "libwebp": "libwebp", "libwebp_sse41": "libwebp",
    "libwuffs": "Wuffs", "libzlib": "Chromium zlib",
}
# What the View library always contains. Wuffs refers to the Apache text.
VIEW_NOTICES = ("Skia and skcms", "CHOC", "Yoga", "NanoSVG", "Inter", "Jost", "JetBrains Mono", "Noto Sans JP",
                "Noto Sans Arabic", "Emscripten", "musl", "Apache License, Version 2.0")


def notice_section(text: str, heading: str) -> str:
    """The section of NOTICE.md under a heading, up to the next one that is not deeper."""

    lines, level, fenced = [], 0, False
    for line in text.splitlines():
        fenced ^= line.startswith("```")
        found = None if fenced else re.match(r"(#+) (.+)", line)
        if level and found and len(found[1]) <= level:
            break
        if not level and found and found[2].strip() == heading:
            level = len(found[1])
        if level:
            lines.append(line)
    if not any(line.strip() for line in lines[1:]):
        raise WebPayloadError(f"NOTICE.md has no text for {heading}, which the View library contains")
    return "\n".join(lines).rstrip(" \n-") + "\n"


def view_notice(notices: str, skia_members: Iterable[str]) -> str:
    """The license texts of what web/view/ contains. A library in Skia's archives that has none is refused."""

    libraries = {name.split(".")[0] for name in skia_members if name.startswith("lib")} - SKIA_LIBRARIES
    if unknown := sorted(libraries - SKIA_BUNDLED_NOTICES.keys()):
        raise WebPayloadError(f"Skia's archives contain {unknown[0]}, which has no notice")
    headings = {*VIEW_NOTICES, *(SKIA_BUNDLED_NOTICES[name] for name in libraries)}
    sections = [notice_section(notices, heading) for heading in sorted(headings, key=str.lower)]
    return "\n".join(["# Third-party notices of the View library for browsers\n", *sections])


def run(arguments: list[str], *, cwd: Path | None = None) -> str:
    completed = subprocess.run(arguments, cwd=cwd, text=True, capture_output=True, check=False)
    if completed.returncode:
        raise WebPayloadError(
            f"command failed ({completed.returncode}): {' '.join(arguments)}\n"
            f"{completed.stdout}{completed.stderr}"
        )
    return completed.stdout.strip()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_records(root: Path, paths: Iterable[Path]) -> dict[str, dict[str, object]]:
    return {path.relative_to(root).as_posix(): {"sha256": sha256(path), "size": path.stat().st_size}
            for path in sorted(paths) if path.is_file()}


def expected_headers(repo: Path) -> set[str]:
    """Every Vellum header web/view/include/ must hold, from the source tree."""

    roots = [repo / f"framework/core/{unit}/include" for unit in (
        "platform", "runtime", "events", "simd", "state", "dataplane", "canvas", "render", "view")]
    headers = {path.relative_to(root).as_posix() for root in [*roots, repo / "web/host/include"]
               for path in (root / "vellum").rglob("*.h*") if path.suffix in (".h", ".hpp")}
    if stale := sorted(EXCLUDED_HEADERS - headers):
        raise WebPayloadError(f"an excluded header does not exist: {stale[0]}")
    value = repo / "foundation/include"
    return headers - EXCLUDED_HEADERS | {
        path.relative_to(value).as_posix() for path in (value / "vellum/value").rglob("*.hpp")}


def headers_digest(include: Path) -> str:
    """One digest over the path and bytes of every Skia and choc header under an include folder."""

    lines = sorted(f"{path.relative_to(include).as_posix()} {sha256(path)}\n"
                   for folder in ("choc", "skia") for path in (include / folder).rglob("*") if path.is_file())
    return hashlib.sha256("".join(lines).encode()).hexdigest()


def header_problem(repo: Path, include: Path) -> str | None:
    """How the headers under an include folder differ from the source tree's and the pinned dependencies'."""

    shipped = {path.relative_to(include).as_posix() for path in (include / "vellum").rglob("*") if path.is_file()}
    if differing := sorted(shipped ^ expected_headers(repo)):
        state = "extra" if differing[0] in shipped else "missing"
        return f"{len(differing)} wrong headers; {state}: {differing[0]}"
    if (digest := headers_digest(include)) != THIRD_PARTY_HEADERS_SHA256:
        return f"Skia or choc headers other than the pinned ones; THIRD_PARTY_HEADERS_SHA256 would be {digest}"
    return None


def stage_view(repo: Path, build_dir: Path, staging: Path, consumer_build: Path) -> None:
    """Install the View library as staging/view, and run an editor built from that folder alone."""

    view = staging / "view"
    run(["cmake", "--install", str(build_dir), "--component", "web-view", "--prefix", str(view)])
    members = [name for archive in sorted(WEB_VIEW_SKIA_ARCHIVES)
               for name in run(["emar", "t", str(view / "lib" / archive)]).splitlines()]
    (view / "NOTICE.md").write_text(view_notice((repo / "NOTICE.md").read_text(encoding="utf-8"), members),
                                    encoding="utf-8")
    include = view / "include"
    inventory = "".join(f"{path.relative_to(include).as_posix()}\n" for path in sorted(include.rglob("*"))
                        if path.suffix in (".h", ".hpp")).encode()
    (staging / WEB_VIEW_INVENTORY).write_bytes(inventory)
    paths = [path for path in view.rglob("*") if path.is_file()]
    local = [str(repo).encode(), str(build_dir).encode()]
    if leaking := sorted(path.relative_to(view).as_posix() for path in paths
                         if any(place in path.read_bytes() for place in local)):
        raise WebPayloadError(f"the View library names a folder of this build: {leaking[0]}")
    if problem := web_view_problem({path.relative_to(staging).as_posix() for path in paths}, inventory):
        raise WebPayloadError(f"the View library has the wrong files: {problem}")
    for path in sorted(view.rglob("*.cmake")):
        for found in payload_contamination_findings(f"web/{path.relative_to(staging).as_posix()}", path.read_bytes()):
            raise WebPayloadError(f"the installer would refuse {path.name}: {found['rule']} ({found['match']})")
    if problem := header_problem(repo, include):
        raise WebPayloadError(f"the View library has {problem}")
    run(["emcmake", "cmake", "-S", str(repo / "web/host/tests/consumer"), "-B", str(consumer_build),
         "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release", f"-DVellumWebView_ROOT={view}"])
    run(["cmake", "--build", str(consumer_build)])


def build(repo: Path, output: Path, source_commit: str | None, skia_archive: Path,
          build_dir: Path | None = None) -> dict[str, object]:
    repo = repo.resolve()
    commit = run(["git", "rev-parse", "HEAD"], cwd=repo)
    if source_commit is not None and source_commit != commit:
        raise WebPayloadError("--source-commit must equal the checked-out Vellum HEAD")
    emcmake = shutil.which("emcmake")
    emcc = shutil.which("emcc")
    if not emcmake or not emcc:
        raise WebPayloadError("an activated Emscripten SDK providing emcmake and emcc is required")
    version = run([emcc, "--version"]).splitlines()[0]
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".vellum-web-payload-", dir=output.parent
    ) as temporary_text:
        temporary = Path(temporary_text)
        build_dir = build_dir or temporary / "build"
        run([
            emcmake, "cmake", "-S", str(repo), "-B", str(build_dir), "-G", "Ninja",
            "-DCMAKE_BUILD_TYPE=Release", "-DVELLUM_ENABLE_WEB=ON",
            "-DVELLUM_ENABLE_WEB_VIEW=ON", f"-DVELLUM_SKIA_ARCHIVE={skia_archive}",
            "-DVELLUM_ENABLE_GPU=OFF", "-DVELLUM_ENABLE_AUTHORING=OFF",
            "-DVELLUM_BUILD_SMOKE_NATIVE=OFF", "-DVELLUM_BUILD_TESTS=OFF",
        ])
        run(["cmake", "--build", str(build_dir), "--target", "vellum-web-core", "vellum-web-view"])
        staging = temporary / "payload"
        staging.mkdir()
        built = build_dir / "web-dist"
        for name in ("vellum_web_core.js", "vellum_web_core.wasm"):
            source = built / name
            if not source.is_file():
                raise WebPayloadError(f"Emscripten build omitted {name}")
            shutil.copy2(source, staging / name)
        for name in ("index.html", "style.css", "vellum_host.js", "text_semantics.js"):
            shutil.copy2(repo / "web/consumer" / name, staging / name)
        shutil.copy2(
            repo / "components/wasm/browser_component_adapter.cpp",
            staging / "browser_component_adapter.cpp",
        )
        shutil.copy2(repo / "web/tests/check_wasm_no_engine.py", staging / "check_wasm_no_engine.py")
        run([sys.executable, str(staging / "check_wasm_no_engine.py"), str(staging / "vellum_web_core.wasm")])
        run([sys.executable, str(staging / "check_wasm_no_engine.py"), "--negative-control"])
        files = file_records(staging, staging.iterdir())
        stage_view(repo, build_dir, staging, temporary / "consumer")
        manifest: dict[str, object] = {
            "schema": SCHEMA,
            "source_commit": commit,
            "compiler": version,
            "backend": "wasm-shared-cpp-core+canvas2d-shell",
            "files": files,
            "view": file_records(staging, (staging / "view").rglob("*")),
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        if output.exists():
            shutil.rmtree(output)
        os.replace(staging, output)
    return {**manifest, "output": str(output)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=REPO)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-commit")
    parser.add_argument("--skia-archive", type=Path, required=True,
                        help="the locked wasm32 archive, from scripts/fetch_pinned_renderer.py --platform wasm32")
    parser.add_argument("--build-dir", type=Path, help="keep the CMake build here, to run its tests")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        result = build(args.repo, args.output.resolve(), args.source_commit, args.skia_archive.resolve(),
                       args.build_dir.resolve() if args.build_dir else None)
    except (OSError, WebPayloadError) as error:
        print(f"vellum-web-payload: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, separators=(",", ":")) if args.json
          else f"Built {result['output']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
