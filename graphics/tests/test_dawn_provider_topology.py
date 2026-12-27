#!/usr/bin/env python3
"""Prove one provider group owns both Vellum frontends' GPU definitions."""

from __future__ import annotations

import subprocess
import sys
from collections import Counter
from pathlib import Path


def provider_map_symbols(provider: Path, paths: list[Path]) -> dict[str, set[str]]:
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    sys.path.insert(0, str(scripts))
    import provider_exports as proof  # noqa: E402

    architectures = proof.architectures(proof.run, provider)
    maps = proof.maps_by_arch(paths, architectures)
    symbols: dict[str, set[str]] = {}
    for arch, link_map in maps.items():
        output, kept, _, _ = proof.read_link_map(link_map, arch)
        proof.match_map(link_map, output, provider, arch, len(architectures) > 1,
                        proof.export_offsets(provider, arch), kept)
        symbols[arch] = set(kept)
    return symbols


def architectures(path: Path) -> list[str]:
    """Every slice of an image; each is a separate link and is judged alone."""

    found = subprocess.run(
        ["lipo", "-archs", str(path)], check=True, capture_output=True, text=True
    ).stdout.split()
    require(bool(found), f"{path.name} reports no architecture")
    return found


def defined_symbols(path: Path, arch: str, *, exported: bool = False) -> set[str]:
    # Include private definitions: an export list must not hide a second copy.
    output = subprocess.run(
        ["nm", "-arch", arch, "-gU" if exported else "-U", str(path)], check=True, capture_output=True, text=True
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


def import_owners(path: Path, arch: str) -> dict[str, str]:
    """Map each two-level-namespace import to the dylib it is bound to."""

    output = subprocess.run(
        ["nm", "-arch", arch, "-m", "-u", str(path)], check=True, capture_output=True, text=True
    ).stdout
    owners: dict[str, str] = {}
    for line in output.splitlines():
        fields = line.split()
        if "(from" in fields:
            index = fields.index("(from")
            owners[fields[index - 1]] = fields[index + 1].rstrip(")")
    return owners


def duplicate_got_binds(path: Path, arch: str) -> list[str]:
    """Imports bound by more than one GOT slot.

    The linker orders duplicate slots for one import differently from link to
    link, so an image that has them does not link to the same bytes twice.
    """

    output = subprocess.run(
        ["dyld_info", "-arch", arch, "-fixups", str(path)], check=True, capture_output=True, text=True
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


def run_text(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def has_symbol_table(path: Path) -> bool:
    return " .symtab " in run_text("readelf", "-SW", str(path))


def elf_defined_symbols(path: Path, *, exported: bool = False) -> set[str]:
    # A stripped image keeps only its dynamic symbols.
    table = ["-D"] if exported or not has_symbol_table(path) else []
    output = run_text("nm", *table, "--defined-only", str(path))
    return {line.split()[-1].split("@")[0] for line in output.splitlines() if line.split()}


def elf_imports(path: Path) -> list[str]:
    """Each name an ELF image imports, once for every symbol version it wants."""

    imports = {line.split()[-1] for line in run_text("nm", "-D", "-u", str(path)).splitlines()}
    return [name.split("@")[0] for name in imports]


ELF_DAWN_NATIVE_GET_PROCS = "_ZN4dawn6native8GetProcsEv"
# bool vellum::graphics::register_dawn_bootstrap(const DawnBootstrap&, std::string_view, std::string*)
ELF_DAWN_BOOTSTRAP = (
    "_ZN6vellum8graphics23register_dawn_bootstrapERKNS0_13DawnBootstrap"
    "ESt17basic_string_viewIcSt11char_traitsIcEEPNSt7__cxx1112basic_stringIcS6_SaIcEEE"
)


def elf_duplicate_got_binds(path: Path) -> list[str]:
    """Imports bound by more than one GOT slot of the same kind.

    One slot of each kind is normal: JUMP_SLOT serves calls and GLOB_DAT an
    address the code takes. ARM64 linkers keep both, x64 linkers often merge
    them, and the loader gives both the same definition. Two versions of one
    name are elf_main's own check, so the version is dropped here.
    """

    imported = set(elf_imports(path))
    slots = Counter(
        (fields[2], symbol) for fields in
        (line.split() for line in run_text("readelf", "-rW", str(path)).splitlines())
        if len(fields) > 4 and fields[2].endswith(("_GLOB_DAT", "_JUMP_SLOT", "_JUMP_SLO"))
        and (symbol := fields[4].split("@", 1)[0]) in imported)
    require(bool(slots), f"{path.name} reports no GOT slots")
    return sorted(f"{kind} {name}" for (kind, name), count in slots.items() if count > 1)


def require_distinct_images(paths: list[Path]) -> None:
    """One file in two roles, by path, symlink or hard link, would be judged in only one."""

    seen: dict[tuple[int, int], Path] = {}
    for path in paths:
        status = path.stat()
        first = seen.setdefault((status.st_dev, status.st_ino), path)
        require(first is path, f"one image is given in several roles: {first} and {path}")


def elf_main(host: Path, gpu: Path, provider: Path, mirror: list[Path]) -> int:
    """The same proof for ELF, which has one architecture per file and no link map.

    A provider that is not stripped names its private definitions, so its symbol
    table gives the full proof. A stripped one, as in an installed SDK, is judged
    by its public symbols, like an installed Mac provider.
    """

    images = (host, gpu, *mirror)
    full = has_symbol_table(provider)
    for path in images:
        require(has_symbol_table(path), f"{path.name} has no full symbol table")
    symbols = {path: elf_defined_symbols(path) for path in images}
    symbols[provider] = elf_defined_symbols(provider, exported=not full)
    for path, definitions in symbols.items():
        for symbol in ("dawnProcSetProcs", "dawnProcGetVersion", "_ZN6SkFont7setSizeEf"):
            if path == provider:
                if full:
                    require(symbol in definitions, f"provider does not own {symbol}")
            else:
                require(symbol not in definitions, f"{path.name} defines a second {symbol}")
        owns_native = ELF_DAWN_NATIVE_GET_PROCS in definitions
        owns_bootstrap = ELF_DAWN_BOOTSTRAP in definitions
        if full or path != provider:
            require(owns_native == (path == provider),
                    f"{path.name} has incorrect dawn::native::GetProcs ownership")
        # Public, so a stripped provider still has to show it.
        require(owns_bootstrap == (path == provider),
                f"{path.name} has incorrect Dawn bootstrap coordinator ownership")
    # An ELF image records a version, not an owner, for each import. Two versions
    # of one name are the same fault: which one it gets is not fixed.
    imports = elf_imports(provider)
    require(bool(imports), f"{provider.name} reports no imports")
    twice = sorted(name for name, count in Counter(imports).items() if count > 1)
    require(not twice, f"{provider.name} imports two versions of: " + ", ".join(twice))
    duplicates = elf_duplicate_got_binds(provider)
    require(not duplicates,
            f"{provider.name} binds one import from several GOT slots: " + ", ".join(duplicates))
    return 0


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
    if sys.platform == "linux":
        require(not map_paths, "a provider link map is a Mach-O proof")
        require_distinct_images([host, gpu, provider, *mirror])
        return elf_main(host, gpu, provider, mirror)
    slices = {path: architectures(path) for path in (host, gpu, provider, *mirror)}
    symbols = {(path, arch): defined_symbols(path, arch)
               for path in (host, gpu, *mirror) for arch in slices[path]}
    # Distributed Darwin SDKs do not carry the private provider link maps. The
    # provider's export list intentionally hides these definitions, so use its
    # public image only for the installed check and keep duplicate-owner checks
    # on every consumer image. In-tree runs supply maps and retain full proof.
    mapped = provider_map_symbols(provider, map_paths) if map_paths else {}
    for arch in slices[provider]:
        symbols[provider, arch] = defined_symbols(provider, arch, exported=not map_paths)
        if map_paths:
            symbols[provider, arch].update(mapped[arch])
    # Concrete non-inline entry points from both declaration families. The
    # definitions may remain private to the provider dylib; they must not be
    # required to cross a frontend dylib boundary.
    for (path, arch), definitions in symbols.items():
        image = f"{path.name} ({arch})"
        if map_paths:
            for symbol in ("_dawnProcSetProcs", "_dawnProcGetVersion", "__ZN6SkFont7setSizeEf"):
                if path == provider:
                    require(symbol in definitions, f"provider ({arch}) does not own {symbol}")
                else:
                    require(symbol not in definitions, f"{image} defines a second {symbol}")
        owns_native = any("GetProcs" in symbol for symbol in definitions)
        owns_bootstrap = any("register_dawn_bootstrap" in symbol for symbol in definitions)
        if map_paths or path != provider:
            require(owns_native == (path == provider),
                    f"{image} has incorrect dawn::native::GetProcs ownership")
            require(owns_bootstrap == (path == provider),
                    f"{image} has incorrect Dawn bootstrap coordinator ownership")
    for arch in slices[provider]:
        image = f"{provider.name} ({arch})"
        owners = import_owners(provider, arch)
        require(bool(owners), f"{image} reports no bound imports")
        for symbol, owner in sorted(owners.items()):
            if symbol in CORESERVICES_LIBM_REEXPORTS:
                require(owner == "libSystem",
                        f"{image} binds {symbol} to {owner}, not libSystem")
        duplicates = duplicate_got_binds(provider, arch)
        require(not duplicates,
                f"{image} binds one import from several GOT slots: " + ", ".join(duplicates))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
