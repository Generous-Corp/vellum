#!/usr/bin/env python3
"""Build reproducible companion archives and their source verification records."""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_gpu_runtime_artifact import vellum_version
from sdk_release_matrix import GPU_RUNTIME_TARGETS, checksum_line, companion_kinds, gpu_runtime_available


def build(repo: Path, output: Path, renderer: Path, target: str, commit: str, jobs: int) -> None:
    if target not in GPU_RUNTIME_TARGETS:
        raise ValueError(f"no companion build for {target}")
    version = vellum_version(repo)
    packages = companion_kinds(target)
    if target.startswith(("linux-", "windows-")):
        packages = ("vellum-gpu-runtime",) if gpu_runtime_available(version, target) else ()
    if not packages:
        raise ValueError(f"no companion build for {target} at Vellum {version}")
    output.mkdir(parents=True, exist_ok=True)
    kinds = [kind.removeprefix("vellum-") for kind in packages]
    for kind in kinds:
        script = kind.replace("-", "_")
        name = f"vellum-{kind}-{version}-{target}.tar.gz"
        with tempfile.TemporaryDirectory(prefix="vellum-companion-repeat-") as temporary:
            for directory in (output, Path(temporary)):
                command = [sys.executable, str(repo / f"scripts/build_{script}_artifact.py"),
                           "--repo", str(repo), "--target", target, "--source-commit", commit,
                           "--output-dir", str(directory), "--jobs", str(jobs)]
                if kind == "gpu-runtime":
                    command += ["--renderer-archive", str(renderer)]
                subprocess.run(command, check=True)
            if (output / name).read_bytes() != (Path(temporary) / name).read_bytes():
                raise ValueError(f"repeated builds differ: {name}")
        command = [sys.executable, str(repo / f"scripts/verify_{script}_artifact.py"),
                   "--archive", str(output / name), "--output", str(output / f"{kind}-verification.json")]
        if kind == "gpu-runtime":
            command += ["--repo", str(repo), "--renderer-archive", str(renderer),
                        "--consumer", "--require-adapter"]
        else:
            command += ["--source-commit", commit, "--version", version, "--check-architectures"]
        subprocess.run(command, check=True)
        (output / f"vellum-{kind}.sha256").write_text(checksum_line(output / name))
    subprocess.run([sys.executable, str(repo / "scripts/scan_sdk_builder_paths.py"),
                    *[arg for kind in kinds for arg in
                      ("--archive", str(output / f"vellum-{kind}-{version}-{target}.tar.gz"))],
                    "--builder-roots-from-env", "--output", str(output / "companion-builder-paths.json")], check=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--renderer-archive", type=Path, required=True)
    parser.add_argument("--target", choices=sorted(GPU_RUNTIME_TARGETS), required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--if-available", action="store_true",
                        help="skip targets whose runtime starts in a later release")
    args = parser.parse_args(argv)
    if args.if_available:
        import sdk_release_matrix as release

        version = vellum_version(args.repo.resolve())
        if not release.gpu_runtime_available(version, args.target):
            print(f"No GPU runtime for {args.target} at Vellum {version}")
            return
    build(args.repo.resolve(), args.output_dir.resolve(), args.renderer_archive.resolve(),
          args.target, args.source_commit, args.jobs)


if __name__ == "__main__":
    main()
