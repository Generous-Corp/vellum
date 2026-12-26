#!/usr/bin/env python3
"""Build and check the standalone WebAssembly SDK archive."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_web_payload as payload  # noqa: E402
from build_sdk_artifact import ArtifactError, FRAMEWORK_VERSION, write_archive  # noqa: E402
from fetch_pinned_renderer import locked_artifact  # noqa: E402
from sdk_release_matrix import safe_archive_members, web_release_table  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_FILES = ("CMakeLists.txt", "editor.cpp", "index.html")
TOOLCHAIN_LICENSES = {
    "emscripten.txt": "LICENSE",
    "musl.txt": "system/lib/libc/musl/COPYRIGHT",
    "libcxx.txt": "system/lib/libcxx/LICENSE.TXT",
    "libcxxabi.txt": "system/lib/libcxxabi/LICENSE.TXT",
    "compiler-rt.txt": "system/lib/compiler-rt/LICENSE.TXT",
}


def stage_licenses(staging: Path, build_dir: Path) -> None:
    for name in ("LICENSE.md", "NOTICE.md", "DEPENDENCIES.md"):
        shutil.copyfile(ROOT / name, staging / name)
    licenses = staging / "licenses"
    licenses.mkdir()
    compiler = shutil.which("emcc")
    if not compiler:
        raise ValueError("activate Emscripten before building the SDK")
    emscripten = Path(compiler).resolve().parent
    sources = {name: emscripten / path for name, path in TOOLCHAIN_LICENSES.items()}
    sources.update({
        "choc.txt": build_dir / "_deps/choc-src/LICENSE.md",
        "yoga.txt": build_dir / "_deps/yoga-src/LICENSE",
    })
    for name, source in sources.items():
        if not source.is_file() or not source.stat().st_size:
            raise ValueError(f"missing licence for {name}: {source}")
        shutil.copyfile(source, licenses / name)
    for name in ("nanosvg", "nanosvgrast"):
        header = (ROOT / f"framework/external/nanosvg/{name}.h").read_text(encoding="utf-8")
        notice, end, _ = header.partition("*/")
        if not end or not notice.startswith("/*") or "Copyright" not in notice:
            raise ValueError(f"missing licence in {name}.h")
        (licenses / f"{name}.txt").write_text(notice + end + "\n", encoding="utf-8")


def build(source: str, skia: Path, output: Path) -> None:
    table = web_release_table((ROOT / "scripts/sdk_target_profile.py").read_text(encoding="utf-8"),
                              required=True)
    if set(table) != {"web-wasm32"}:
        raise ValueError("the release table must declare web-wasm32")
    commit = payload.run(["git", "rev-parse", "HEAD"], cwd=ROOT)
    if source != commit or payload.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT):
        raise ValueError("the build requires a clean checkout of --source-commit")
    if output.is_relative_to(ROOT) or output.exists():
        raise ValueError("the output must be a new directory outside the checkout")
    renderer = locked_artifact("wasm32")
    if payload.sha256(skia) != renderer["sha256"]:
        raise ValueError("the renderer archive does not match the wasm32 lock")

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".web-sdk-", dir=output.parent) as scratch:
        work = Path(scratch)
        stage = work / "sdk"
        stage.mkdir()
        build_dir = work / "build"
        results = work / "release"
        results.mkdir()
        # Keep source and generated paths out of object bytes even if logs name the build.
        maps = [f"-ffile-prefix-map={path}=/{name}" for path, name in ((ROOT, "source"), (work, "build"))]
        flags = shlex.join(maps)
        epoch = payload.run(["git", "show", "-s", "--format=%ct", commit], cwd=ROOT)
        env = dict(os.environ, CFLAGS=flags, CXXFLAGS=flags, SOURCE_DATE_EPOCH=epoch)
        subprocess.run([
            sys.executable, "-I", str(ROOT / "scripts/build_web_payload.py"),
            "--source-commit", source, "--skia-archive", str(skia),
            "--output", str(stage / "web"), "--build-dir", str(build_dir),
        ], env=env, check=True)
        stage_licenses(stage, build_dir)
        example = stage / "example"
        example.mkdir()
        for name in EXAMPLE_FILES:
            shutil.copyfile(ROOT / "web/host/examples/sdk" / name, example / name)
        shutil.copyfile(ROOT / "docs/web/web-release-design.md", stage / "README.md")

        archive = results / f"vellum-sdk-{FRAMEWORK_VERSION}-web-wasm32.tar.gz"
        write_archive(stage, archive)
        digest = payload.sha256(archive)
        (results / "SHA256SUMS").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
        receipt = {
            "source_commit": source,
            "renderer_sha256": renderer["sha256"],
            "archive": archive.name,
            "archive_sha256": digest,
            "archive_bytes": archive.stat().st_size,
            "content_bytes": sum(path.stat().st_size for path in stage.rglob("*") if path.is_file()),
            "core_wasm_bytes": (stage / "web/vellum_web_core.wasm").stat().st_size,
        }
        (results / "web-sdk-build.json").write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        results.rename(output)
    print(json.dumps(receipt, sort_keys=True))


def unpack(archive: Path, destination: Path) -> None:
    with tarfile.open(archive, "r:gz") as package:
        members = package.getmembers()
        safe_archive_members([member.name for member in members])
        if any(not (member.isfile() or member.isdir()) for member in members):
            raise ValueError("web SDK archive must contain only regular files and directories")
        destination.mkdir()
        package.extractall(destination, members=members, filter="data")


def validate(archive: Path, work: Path) -> None:
    expected = (archive.parent / "SHA256SUMS").read_text(encoding="utf-8")
    if expected != f"{payload.sha256(archive)}  {archive.name}\n":
        raise ValueError("web SDK archive checksum mismatch")
    if work.is_relative_to(ROOT) or work.exists():
        raise ValueError("the consumer needs a new work directory outside the checkout")
    work.mkdir(parents=True)
    installed = work / "sdk"
    unpack(archive, installed)
    page = work / "page"
    payload.run(["emcmake", "cmake", "-S", str(installed / "example"), "-B", str(page),
                 "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
                 f"-DVellumWebView_ROOT={installed / 'web/view'}"], cwd=work)
    payload.run(["cmake", "--build", str(page)], cwd=work)
    for name in ("index.html", "editor.js", "editor.wasm"):
        if not (page / name).stat().st_size:
            raise ValueError(f"the consumer did not generate {name}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    producer = actions.add_parser("build")
    producer.add_argument("--source-commit", required=True)
    producer.add_argument("--skia-archive", type=Path, required=True)
    producer.add_argument("--output-dir", type=Path, required=True)
    consumer = actions.add_parser("validate-installed")
    consumer.add_argument("--archive", type=Path, required=True)
    consumer.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "build":
            build(args.source_commit, args.skia_archive.resolve(), args.output_dir.resolve())
        else:
            validate(args.archive.resolve(), args.work_dir.resolve())
    except (OSError, ValueError, ArtifactError, payload.WebPayloadError, tarfile.TarError) as error:
        parser.exit(1, f"web-sdk: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
