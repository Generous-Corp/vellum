#!/usr/bin/env python3
"""Build and check the static archives of an iOS Vellum SDK.

    ios_static_provider.py prelink --output OBJECT --exports RULES --sdk SDK --minimum-os VERSION
                                   --whole ARCHIVE... --archive ARCHIVE... --beside ARCHIVE...
    ios_static_provider.py check --prefix SDK_PREFIX

prelink  links every object of the --whole archives, and what they need from
         the --archive ones, into one relocatable object. Symbols that no rule
         names become local, so an app's own copy of a library the provider
         contains (zlib, yoga, libpng) neither collides with it nor replaces
         part of it. This does not cover Objective-C classes: the runtime
         registers each one for the whole process by name, even when its symbol
         is local. The build has to rename those. Fails when the object needs a symbol of ours that neither
         it nor a --beside archive (one a consumer links next to it) defines,
         or when an input was built for a newer iOS than the SDK supports.

check    reads an installed SDK. Exactly one archive, the provider, may define
         Skia or Dawn symbols, visible or local; no two archives may define the
         same symbol; an Objective-C class that is not Vellum's own (SDL's, or
         one shared with Pulp) must end in the identity tag in the provider's
         file name, or an app's own copy would clash with it at run time; and
         an object outside the provider that only registers
         itself (a static initializer or an Objective-C class) must be in an
         archive whose CMake target forces it in, because the linker otherwise
         drops it.

Exit status: 0 on success, 1 when a check fails, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import struct
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

PROVIDER_STEM = "libvellum-skia-dawn-provider"
OBJC_CLASS = "_OBJC_CLASS_$_"
# Classes only Vellum defines. The mirror's names are Pulp's, renamed.
OWN_CLASS = re.compile(r"Vellum(?!Mirror)")
# Archives outside the provider with self-registering objects, and the symbol
# their CMake target names with -u so the linker always loads that object.
ANCHORS = {"libvellum-ios-auv3.a": "_vellum_ios_auv3_anchor"}
# The ICU data object holds one table and no code, so its newer minimum has no
# effect, and it was assembled without .subsections_via_symbols.
DATA_OBJECT = "icudtl_dat.o"
MACHO_64 = 0xFEEDFACF
SUBSECTIONS_VIA_SYMBOLS = 0x2000
LC_SYMTAB = 2
N_STAB, N_PEXT, N_TYPE = 0xE0, 0x10, 0x0E
SCOPE = re.compile(r"^__Z(?:GV|T[VISTW]|[ZNKLRVO])*(\d+)(.*)$")
RENDERER_SCOPES = re.compile(r"(Sk[A-Z]\w*|skgpu|skia|skcms\w*|dawn|wgpu|tint)\Z")
SYSTEM_SCOPES = ("std", "__cxxabiv1")
OUR_C_PREFIXES = ("_vellum_", "_wgpu", "_SDL_", "_mbedtls_", "_YG", "_SB", "_pulp_")


class ProviderError(Exception):
    """The archives cannot make, or do not form, a usable iOS SDK."""


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, errors="replace", check=False)


def output(command: list[str]) -> str:
    result = run(command)
    if result.returncode:
        raise ProviderError(f"{' '.join(command[:3])} failed:\n{result.stderr[-4000:]}")
    return result.stdout


def scope(symbol: str) -> str:
    """The outermost name of a mangled C++ symbol, or an empty string."""
    match = SCOPE.match(symbol)
    return match[2][:int(match[1])] if match else ""


def renderer_symbol(symbol: str) -> bool:
    return bool(re.match(r"_wgpu[A-Z]", symbol) or RENDERER_SCOPES.match(scope(symbol)))


def parse_symbols(listing: str) -> list[tuple[str, str]]:
    """(kind, name) of every symbol in `nm -m` output: undefined, weak, strong or local."""
    found = []
    for line in listing.splitlines():
        match = re.match(r"^(?:[0-9a-f]{16}| {16}) (\(.*?\)) (.*?)(\S+)(?: \(from .*\))?$", line)
        if not match:
            continue
        section, words, name = match.groups()
        if section.startswith("(undefined"):
            kind = "undefined"
        elif "non-external" in words:
            kind = "local"
        elif "weak" in words:
            kind = "weak"
        else:
            kind = "strong"
        found.append((kind, name))
    return found


def symbols(path: Path) -> list[tuple[str, str]]:
    return parse_symbols(output(["xcrun", "nm", "-m", str(path)]))


def archive_path(text: str) -> Path:
    """An archive argument. The Xcode generator leaves this build setting in a target's path."""
    setting = "${EFFECTIVE_PLATFORM_NAME}"
    if setting not in text:
        return Path(text)
    if "EFFECTIVE_PLATFORM_NAME" not in os.environ:
        raise argparse.ArgumentTypeError(f"{text} needs Xcode's EFFECTIVE_PLATFORM_NAME")
    return Path(text.replace(setting, os.environ["EFFECTIVE_PLATFORM_NAME"]))


def read_rules(path: Path) -> list[str]:
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def kept(names: set[str], rules: list[str]) -> set[str]:
    pattern = re.compile("|".join(fnmatch.translate(rule) for rule in rules))
    return {name for name in names if pattern.match(name)}


def unresolved(undefined: set[str], available: set[str]) -> list[str]:
    """Undefined symbols of our own code or of a library the provider carries."""
    ours = {name for name in undefined
            if name.startswith(OUR_C_PREFIXES) or (scope(name) and scope(name) not in SYSTEM_SCOPES)}
    return sorted(ours - available)


def relink(sdk: str, minimum_os: str, arguments: list[str], destination: Path) -> None:
    platform = "ios-simulator" if "simulator" in sdk.lower() else "ios"
    version = output(["xcrun", "--sdk", sdk, "--show-sdk-version"]).strip()
    result = run(["xcrun", "ld", "-r", "-arch", "arm64", "-platform_version", platform, minimum_os, version,
                  "-keep_private_externs", "-S", "-o", str(destination), *arguments])
    if result.returncode:
        raise ProviderError(f"the provider's inputs do not link into one object:\n{result.stderr[-8000:]}")
    newer = [line for line in result.stderr.splitlines()
             if "built for newer" in line and DATA_OBJECT not in line]
    if newer:
        raise ProviderError(f"inputs need a newer iOS than {minimum_os}:\n" + "\n".join(newer[:20]))


def symbol_table(image: bytes | bytearray, base: int = 0) -> list[tuple[int, str]]:
    """(offset of its nlist_64, name) of every symbol of the Mach-O object at base."""
    found = []
    command = base + 32
    for _ in range(struct.unpack_from("<I", image, base + 16)[0]):
        kind, size = struct.unpack_from("<II", image, command)
        if kind == LC_SYMTAB:
            table, count, strings = struct.unpack_from("<III", image, command + 8)
            for entry in range(base + table, base + table + 16 * count, 16):
                name = base + strings + struct.unpack_from("<I", image, entry)[0]
                found.append((entry, image[name:image.index(b"\0", name)].decode()))
        command += size
    return found


def make_external(path: Path, names: set[str]) -> None:
    """Make these private external symbols external.

    The linker merges a private external definition into another object's
    external one without a word, and only two external ones collide. No Apple
    tool changes this for a symbol compiled with hidden visibility.
    """
    image = bytearray(path.read_bytes())
    changed = set()
    for entry, name in symbol_table(image):
        if name in names:
            image[entry + 4] &= ~N_PEXT & 0xFF
            changed.add(name)
    if changed != names:
        raise ProviderError(f"the provider object lacks {sorted(names - changed)}")
    path.write_bytes(image)


def strippable(archive: Path, destination: Path) -> Path:
    """The archive's arm64 code, or a copy of it whose data object lets the linker drop unused code.

    One input without the subsections flag clears it on the whole provider, and
    then every app would carry every function. Only an object with a single
    symbol, besides the assembler's section labels (ltmp0), is safe to mark.
    """
    image = bytearray(archive.read_bytes())
    if image.startswith(b"\xca\xfe\xba\xbe"):
        output(["xcrun", "lipo", str(archive), "-thin", "arm64", "-output", str(destination)])
        archive = destination
        image = bytearray(archive.read_bytes())
    if not image.startswith(b"!<arch>\n"):
        raise ProviderError(f"{archive} is not a static archive")
    offset, patched = 8, False
    while offset + 60 <= len(image):
        name = image[offset:offset + 16].decode("latin-1").rstrip()
        size, start = int(image[offset + 48:offset + 58]), offset + 60
        body = start
        if name.startswith("#1/"):
            body += int(name[3:])
            name = image[start:body].rstrip(b"\0").decode()
        if body + 32 <= start + size and struct.unpack_from("<I", image, body)[0] == MACHO_64:
            flags = struct.unpack_from("<I", image, body + 24)[0]
            if not flags & SUBSECTIONS_VIA_SYMBOLS:
                defined = [symbol for entry, symbol in symbol_table(image, body)
                           if not image[entry + 4] & N_STAB and image[entry + 4] & N_TYPE
                           and not re.fullmatch(r"ltmp\d+", symbol)]
                if not name.endswith(DATA_OBJECT) or len(defined) != 1:
                    raise ProviderError(f"{archive.name}({name}) was built without .subsections_via_symbols")
                struct.pack_into("<I", image, body + 24, flags | SUBSECTIONS_VIA_SYMBOLS)
                patched = True
        offset = start + size + size % 2
    if not patched:
        return archive
    destination.write_bytes(image)
    return destination


def define_commons(commons: list[str], directory: Path, sdk: str, minimum_os: str) -> Path:
    """An object defining each common symbol: `ld -r` cannot, and a common one cannot be made local."""
    source, compiled = directory / "commons.s", directory / "commons.o"
    source.write_text(".subsections_via_symbols\n" + "".join(f".globl {name}\n.zerofill __DATA,__bss,{name},{size},4\n"
                              for name, size in commons), encoding="utf-8")
    suffix = "-simulator" if "simulator" in sdk.lower() else ""
    output(["xcrun", "clang", "-c", "-target", f"arm64-apple-ios{minimum_os}{suffix}",
            "-o", str(compiled), str(source)])
    return compiled


def prelink(args: argparse.Namespace) -> None:
    rules = read_rules(args.exports)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temporary:
        work = Path(temporary)
        arguments = []
        for index, archive in enumerate((*args.whole, *args.archive)):
            copy = strippable(archive, work / f"{index}-{archive.name}")
            arguments += ["-force_load", str(copy)] if index < len(args.whole) else [str(copy)]
        linked = work / "linked.o"
        relink(args.sdk, args.minimum_os, arguments, linked)
        commons = sorted((match[2], int(match[1], 16)) for line in output(["xcrun", "nm", str(linked)]).splitlines()
                         if (match := re.match(r"^([0-9a-f]{16}) C (.+)$", line)))
        if commons:
            defined = define_commons(commons, work, args.sdk, args.minimum_os)
            joined = work / "joined.o"
            relink(args.sdk, args.minimum_os, [str(linked), str(defined)], joined)
            linked = joined
        found = symbols(linked)
        available = {name for archive in args.beside for kind, name in symbols(archive)
                     if kind in ("strong", "weak")}
        if missing := unresolved({name for kind, name in found if kind == "undefined"}, available):
            raise ProviderError("nothing in the SDK defines these symbols the provider needs:\n  "
                                + "\n  ".join(missing[:60]))
        visible = kept({name for kind, name in found if kind in ("strong", "weak")}, rules)
        keep = work / "keep"
        keep.write_text("".join(f"{name}\n" for name in sorted(visible)), encoding="utf-8")
        finished = work / "finished.o"
        output(["xcrun", "nmedit", "-s", str(keep), "-o", str(finished), str(linked)])
        make_external(finished, {name for name in visible if renderer_symbol(name)})
        if not struct.unpack_from("<I", finished.read_bytes(), 24)[0] & SUBSECTIONS_VIA_SYMBOLS:
            raise ProviderError("the linker cannot drop unused code from the provider object")
        finished.replace(args.output)


def self_registering(path: Path) -> bool:
    return bool(re.search(r"sectname __(?:mod_init_func|init_offsets|objc_classlist|objc_catlist)\b",
                          output(["xcrun", "otool", "-l", str(path)])))


def untagged_classes(archives: dict[str, list[tuple[str, str]]], provider: str) -> list[str]:
    """Objective-C classes that another copy of SDL or Pulp in the same app would also define."""
    tag = provider.removeprefix(PROVIDER_STEM).removesuffix(".a").lstrip("-")
    return [f"{archive}: the Objective-C class {name} lacks the SDK's identity tag"
            for archive, table in sorted(archives.items())
            for name in sorted({symbol.removeprefix(OBJC_CLASS) for kind, symbol in table
                                if kind != "undefined" and symbol.startswith(OBJC_CLASS)})
            if not OWN_CLASS.match(name) and not (tag and name.endswith(f"_{tag}"))]


def check_archives(archives: dict[str, list[tuple[str, str]]], registering: set[str]) -> list[str]:
    """What is wrong with these archives, given each one's symbols."""
    errors = []
    providers = sorted(name for name in archives if name.startswith(PROVIDER_STEM))
    if len(providers) != 1:
        errors.append(f"expected one provider archive, found {providers or 'none'}")
    owners = {}
    strong = defaultdict(list)
    for name, table in sorted(archives.items()):
        if owned := sorted(symbol for kind, symbol in table if kind != "undefined" and renderer_symbol(symbol)):
            owners[name] = owned
        for symbol in {symbol for kind, symbol in table if kind == "strong"}:
            strong[symbol].append(name)
    if providers and providers[0] not in owners:
        errors.append(f"{providers[0]} defines no Skia or Dawn symbol")
    errors += [f"{name} defines a Skia or Dawn symbol the provider owns: {found[0]}"
               for name, found in sorted(owners.items()) if name not in providers]
    errors += [f"{symbol} is defined by {', '.join(names)}"
               for symbol, names in sorted(strong.items()) if len(names) > 1]
    if providers:
        errors += untagged_classes(archives, providers[0])
    for name in sorted(registering - set(providers)):
        anchor = ANCHORS.get(name)
        if anchor is None:
            errors.append(f"{name} has an object that registers itself, and nothing makes the linker load it")
        elif ("strong", anchor) not in archives[name]:
            errors.append(f"{name} does not define its anchor {anchor}")
    return errors


def check(prefix: Path) -> list[str]:
    paths = sorted(path for path in prefix.rglob("*.a") if not path.is_symlink())
    if len({path.name for path in paths}) != len(paths):
        return ["two installed archives share a file name"]
    errors = [f"{path.name} is a shared library; an iOS SDK installs archives"
              for path in sorted(prefix.rglob("*.dylib"))]
    return errors + check_archives({path.name: symbols(path) for path in paths},
                                   {path.name for path in paths if self_registering(path)})


def argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("prelink")
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--exports", type=Path, required=True)
    build.add_argument("--sdk", required=True)
    build.add_argument("--minimum-os", required=True)
    for name in ("--whole", "--archive", "--beside"):
        build.add_argument(name, type=archive_path, action="append", default=[])
    installed = commands.add_parser("check")
    installed.add_argument("--prefix", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = argument_parser().parse_args(argv)
    try:
        if args.command == "prelink":
            prelink(args)
            return 0
        errors = check(args.prefix)
    except (ProviderError, OSError) as error:
        errors = [str(error)]
    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
