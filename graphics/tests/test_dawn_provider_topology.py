#!/usr/bin/env python3
"""Prove one provider group owns both Vellum frontends' GPU definitions."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def provider_map_symbols(provider: Path, paths: list[Path]) -> set[str]:
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    sys.path.insert(0, str(scripts))
    import provider_exports as proof  # noqa: E402

    architectures = proof.architectures(proof.run, provider)
    maps = proof.maps_by_arch(paths, architectures)
    symbols: set[str] = set()
    for arch, link_map in maps.items():
        output, kept, _, _ = proof.read_link_map(link_map, arch)
        proof.match_map(link_map, output, provider, arch, len(architectures) > 1,
                        proof.export_offsets(provider, arch), kept)
        symbols.update(kept)
    return symbols


def defined_symbols(path: Path, *, exported: bool = False) -> set[str]:
    # Include private definitions: an export list must not hide a second copy.
    output = subprocess.run(
        ["nm", "-gU" if exported else "-U", str(path)], check=True, capture_output=True, text=True
    ).stdout
    return {line.split()[-1] for line in output.splitlines() if line.split()}


# libm entry points that the macOS 15 SDK's CoreServices umbrella re-exports
# beside libSystem. Two owners for one name let the linker bind either, which
# made the provider's bytes differ between identical builds; the provider is
# linked so that libSystem always owns them.
CORESERVICES_LIBM_REEXPORTS = frozenset({
    "__FE_DFL_ENV", "_exp2", "_fdim", "_feclearexcept", "_fegetenv", "_fegetround",
    "_feholdexcept", "_feraiseexcept", "_fesetenv", "_fesetround", "_fetestexcept",
    "_feupdateenv", "_fmax", "_fmin", "_log2", "_modff", "_nan", "_nanf",
    "_nextafterf", "_remquo",
})


def import_owners(path: Path) -> dict[str, str]:
    """Map each two-level-namespace import to the dylib it is bound to."""

    output = subprocess.run(
        ["nm", "-m", "-u", str(path)], check=True, capture_output=True, text=True
    ).stdout
    owners: dict[str, str] = {}
    for line in output.splitlines():
        fields = line.split()
        if "(from" in fields:
            index = fields.index("(from")
            owners[fields[index - 1]] = fields[index + 1].rstrip(")")
    return owners


def duplicate_got_binds(path: Path) -> list[str]:
    """Imports bound by more than one GOT slot.

    The linker orders duplicate slots for one import differently from link to
    link, so an image that has them does not link to the same bytes twice.
    """

    output = subprocess.run(
        ["dyld_info", "-fixups", str(path)], check=True, capture_output=True, text=True
    ).stdout
    seen: set[str] = set()
    duplicates: set[str] = set()
    for line in output.splitlines():
        fields = line.split()
        if len(fields) == 5 and fields[1].endswith("got") and fields[3] == "bind":
            key = f"{fields[1]} {fields[4]}"
            if key in seen:
                duplicates.add(key)
            seen.add(key)
    return sorted(duplicates)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def main() -> int:
    if len(sys.argv) < 4:
        raise SystemExit(
            "usage: test_dawn_provider_topology.py <host> <gpu> <provider> [<image> ...] "
            "[--provider-map MAP ...]"
        )
    arguments = sys.argv[1:]
    positional: list[str] = []
    map_paths: list[Path] = []
    index = 0
    while index < len(arguments):
        value = arguments[index]
        if value == "--provider-map":
            if index + 1 >= len(arguments):
                raise SystemExit("--provider-map requires a path")
            map_paths.append(Path(arguments[index + 1]))
            index += 2
        elif value.startswith("--provider-map="):
            map_paths.append(Path(value.split("=", 1)[1]))
            index += 1
        else:
            positional.append(value)
            index += 1
    arguments = positional
    host, gpu, provider, *mirror = map(Path, arguments)
    symbols = {path: defined_symbols(path) for path in (host, gpu, *mirror)}
    # Distributed Darwin SDKs do not carry the private provider link maps. The
    # provider's export list intentionally hides these definitions, so use its
    # public image only for the installed check and keep duplicate-owner checks
    # on every consumer image. In-tree runs supply maps and retain full proof.
    symbols[provider] = defined_symbols(provider, exported=not bool(map_paths))
    if map_paths:
        symbols[provider].update(provider_map_symbols(provider, map_paths))
    # Concrete non-inline entry points from both declaration families. The
    # definitions may remain private to the provider dylib; they must not be
    # required to cross a frontend dylib boundary.
    if map_paths:
        for symbol in ("_dawnProcSetProcs", "_dawnProcGetVersion", "__ZN6SkFont7setSizeEf"):
            require(symbol in symbols[provider], f"provider does not own {symbol}")
            for path in (host, gpu, *mirror):
                require(symbol not in symbols[path], f"{path.name} defines a second {symbol}")
    else:
        for path in (host, gpu, *mirror):
            require(not any("GetProcs" in symbol for symbol in symbols[path]),
                    f"{path.name} defines a second Dawn proc table")
            require(not any("register_dawn_bootstrap" in symbol for symbol in symbols[path]),
                    f"{path.name} defines a second Dawn bootstrap coordinator")
    for path, definitions in symbols.items():
        owns_native = any("GetProcs" in symbol for symbol in definitions)
        owns_bootstrap = any("register_dawn_bootstrap" in symbol for symbol in definitions)
        if map_paths or path != provider:
            require(owns_native == (path == provider),
                    f"{path.name} has incorrect dawn::native::GetProcs ownership")
            require(owns_bootstrap == (path == provider),
                    f"{path.name} has incorrect Dawn bootstrap coordinator ownership")
    owners = import_owners(provider)
    require(bool(owners), f"{provider.name} reports no bound imports")
    for symbol, owner in sorted(owners.items()):
        if symbol in CORESERVICES_LIBM_REEXPORTS:
            require(owner == "libSystem",
                    f"{provider.name} binds {symbol} to {owner}, not libSystem")
    duplicates = duplicate_got_binds(provider)
    require(not duplicates,
            f"{provider.name} binds one import from several GOT slots: " + ", ".join(duplicates))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
