#!/usr/bin/env python3
"""Prove the macOS skia-dawn provider is dead-stripped and keeps what clients reach.

The provider links the locked Skia, Dawn and ICU archives whole, then
dead-strips against its export list. Code that no export, static initializer or
Objective-C class reaches is dropped. This checks both sides of that:

- Families no Vellum path can reach are gone. Vellum renders through Graphite
  on Dawn, so Skia's Ganesh backend, SkSL's SPIR-V generator and ICU's regex
  engine are unreachable; without -dead_strip each is in the image in full.
- What clients rely on survives: the Vellum and gpu_runtime exports, the WebGPU
  C API, the Dawn bootstrap entry points, static initializers and the
  Objective-C classes, which are dead-strip roots.

Usage: test_provider_dead_strip.py <provider.dylib>
"""

from __future__ import annotations

import subprocess
import sys
import argparse
import re
from pathlib import Path

# Symbol families that must be stripped, by demangled prefix. Each is present
# in full (hundreds of functions) in a provider linked without -dead_strip.
UNREACHABLE_FAMILIES = ("skgpu::ganesh::", "SkSL::SPIRVCodeGenerator", "icu::RegexMatcher")

# Exported entry points downstream consumers bind to, by demangled prefix.
REQUIRED_EXPORTS = (
    "gpu_runtime::register_native_dawn_bootstrap(",
    "gpu_runtime::native_dawn_revision(",
    "vellum::graphics::dawn_bootstrap_is_registered(",
)
MIN_WGPU_EXPORTS = 100


def run(*args: str) -> str:
    return subprocess.run(list(args), check=True, capture_output=True, text=True).stdout


def demangled_text_symbols(path: Path, *, exported: bool) -> list[str]:
    output = run("nm", "-gU" if exported else "-U", str(path))
    names = [f[2] for f in (line.split() for line in output.splitlines())
             if len(f) >= 3 and f[1] in ("T", "t")]
    demangled = subprocess.run(["c++filt"], input="\n".join(names), check=True,
                               capture_output=True, text=True).stdout.splitlines()
    return list(zip(names, demangled))


def has_section(path: Path, segment: str, section: str) -> bool:
    output = run("otool", "-l", str(path))
    lines = output.splitlines()
    for i, line in enumerate(lines):
        if line.split() == ["sectname", section] and i + 1 < len(lines) \
                and lines[i + 1].split() == ["segname", segment]:
            return True
    return False


def map_kept_text_symbols(paths: list[Path]) -> list[str]:
    names: list[str] = []
    for path in paths:
        start = len(names)
        in_kept = False
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line == "# Symbols:":
                in_kept = True
                continue
            if line == "# Dead Stripped Symbols:":
                in_kept = False
                continue
            if not in_kept or line.startswith("#"):
                continue
            match = re.match(
                r"^(?:0x[0-9A-Fa-f]+)\s+0x[0-9A-Fa-f]+\s+\[\s*\d+\]\s+(\S.*)$",
                line,
            )
            if match:
                names.append(match.group(1))
        if len(names) == start:
            raise RuntimeError(f"provider link map has no kept symbols: {path.name}")
    return subprocess.run(
        ["c++filt"], input="\n".join(names), check=True,
        capture_output=True, text=True,
    ).stdout.splitlines()


def check(path: Path, provider_maps: list[Path] | None = None) -> list[str]:
    problems: list[str] = []
    if provider_maps:
        expected = set(run("lipo", "-archs", str(path)).split())
        actual = []
        for provider_map in provider_maps:
            matches = re.findall(
                r"(?m)^# Arch: (\S+)\s*$",
                provider_map.read_text(encoding="utf-8", errors="replace"),
            )
            if len(matches) != 1:
                raise RuntimeError("provider link map has no unique architecture")
            actual.extend(matches)
        if not expected or set(actual) != expected or len(actual) != len(expected):
            raise RuntimeError("provider link maps do not cover every architecture")
    every = demangled_text_symbols(path, exported=False) if not provider_maps else [
        ("", name) for name in map_kept_text_symbols(provider_maps)
    ]
    for family in UNREACHABLE_FAMILIES:
        kept = [d for _, d in every if d.startswith(family)]
        if kept:
            problems.append(f"{len(kept)} {family} function(s) kept, e.g. {kept[0]}: "
                            "the provider was not dead-stripped")

    exported = demangled_text_symbols(path, exported=True)
    for entry in REQUIRED_EXPORTS:
        if not any(d.startswith(entry) for _, d in exported):
            problems.append(f"export {entry}...) is missing")
    wgpu = sum(1 for name, _ in exported if name.startswith("_wgpu"))
    if wgpu < MIN_WGPU_EXPORTS:
        problems.append(f"only {wgpu} WebGPU C API exports (expected at least {MIN_WGPU_EXPORTS})")
    if not any(d.startswith("vellum::") for _, d in exported):
        problems.append("no vellum:: exports")

    # Static initializers and Objective-C classes are roots: they must survive.
    if not (has_section(path, "__TEXT", "__init_offsets")
            or has_section(path, "__DATA_CONST", "__mod_init_func")
            or has_section(path, "__DATA", "__mod_init_func")):
        problems.append("no static initializer section")
    if not (has_section(path, "__DATA_CONST", "__objc_classlist")
            or has_section(path, "__DATA", "__objc_classlist")):
        problems.append("no Objective-C class list")
    return problems


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", type=Path)
    parser.add_argument("--provider-map", type=Path, action="append", default=[])
    args = parser.parse_args(argv[1:])
    problems = check(args.provider, args.provider_map)
    for problem in problems:
        print(f"provider dead-strip: {problem}", file=sys.stderr)
    if not problems:
        print("provider dead-strip: unreachable families stripped; exports, initializers and "
              "Objective-C classes kept")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
