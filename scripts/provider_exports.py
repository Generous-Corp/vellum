#!/usr/bin/env python3
"""Keep the Skia/Dawn provider's Mach-O export list to what its consumers use.

    provider_exports.py collect --provider LIB [--provider-map MAP] [--out FILE] PATH...
    provider_exports.py write [--manifests DIR] [--out FILE] [--check]
    provider_exports.py check [--manifests DIR] [--exports FILE]
                              [--build-dir DIR --provider LIB --provider-map MAP]
    provider_exports.py public (--prefix SDK | --install-build DIR) [--out FILE]
                               [--provider LIB --provider-map MAP]

The provider exports only the symbols some consumer binds, plus the public C
entry points. Every export costs dyld time when a plug-in loads, and every
export is a dead-strip root, so a namespace-wide list both slows loading and
keeps code nobody calls in the library.

A consumer needs two kinds of provider symbols:

  bound       the consumer binds the symbol from the provider directly; a
              missing one fails the consumer's link
  coalesced   the consumer has its own weak copy of a Vellum-owned symbol (an
              inline function's static, a guard variable, a typeinfo or
              vtable) that the provider also defines, and dyld coalesces the
              two; a missing one links and loads, and then the consumer and the
              provider each keep their own instance

The second kind fails silently, which is why the list is derived from what the
consumers bind rather than written by hand.

collect   writes the symbols the given Mach-O files (or every Mach-O under the
          given directories that links the provider) need from LIB, one per
          line. Which coalesced symbols the provider defines comes from MAP
          (the provider's link map) when given, otherwise from LIB itself, which
          is only right for a provider not trimmed by a list under review.
write     regenerates the export list from the committed consumer manifests
          (cmake/provider-consumers/*.symbols); --check fails instead of
          writing when the list differs from what the manifests give.
check     with manifests: fails when one names a symbol the list does not
          export, or when the list is not exactly what they generate. With
          --build-dir: collects every consumer of the built provider in that
          build and fails when one needs a symbol the built provider does not
          export, taking the provider's definitions from its link map (kept
          and dead-stripped), so a definition the list let the linker strip
          still counts. It also fails when the built provider exports more
          than MAX_WEAK_EXPORTS weak definitions: dyld coalesces each one
          across every loaded image when a plug-in loads.

public    lists the out-of-line functions, constructors, destructors and data
          that the installed public headers declare in Vellum's namespaces, from
          clang's AST of each header on its own (cmake/provider-consumers/
          public-api.symbols is this list). With --provider it instead fails
          when one the provider's link map defines is not exported: public API
          stays exported whether or not a known consumer calls it yet. A header
          that does not compile alone is an error, except those the mirror
          refuses as outside its supported surface.

Where it runs: the vellum.provider-exports CTest runs this file's unit tests
(fixtures, and on macOS a provider and consumer it links itself). On a macOS
build with tests, vellum.provider-exports-in-tree runs `check --build-dir`
over that build. Consumers outside Vellum's build are covered only through
their committed manifests.

Exit status: 0 when everything is covered, 1 when a symbol is missing or the
list is stale, 2 on a usage error or when a file could not be inspected.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EXPORTS = ROOT / "cmake" / "skia_dawn_provider.exports"
DEFAULT_MANIFESTS = ROOT / "cmake" / "provider-consumers"
PROVIDER_PREFIX = "libvellum-skia-dawn-provider"

# Namespaces whose symbols Vellum owns: its own and its in-tree GPU runtime.
# Only these are coalesced with the provider's copy; other weak symbols belong
# to the C++ runtime or the system.
OWNED_SCOPES = ("6vellum", "11gpu_runtime")

# Public C entry points, exported whole whether or not a known consumer calls
# them: they are the stable ABI for hosts outside this list.
PUBLIC_PATTERNS = ("_vellum_*", "_wgpu[A-Z]*")

# Type metadata of Vellum's classes (typeinfo, its name, and the vtable), so a
# consumer can derive from, catch or dynamic_cast to a public class whatever its
# manifest says. Templates and local types never match these.
TYPE_METADATA_PATTERNS = ("__ZTIN6vellum*", "__ZTSN6vellum*", "__ZTVN6vellum*",
                          "__ZTIN11gpu_runtime*", "__ZTSN11gpu_runtime*", "__ZTVN11gpu_runtime*")

HEADER = """\
# GENERATED by scripts/provider_exports.py write; do not edit by hand.
#
# The provider exports what its consumers use (cmake/provider-consumers) and the
# public C entry points. Each symbol is written as a pattern matching exactly
# that name, so a provider built from a version without it still links. To add
# a consumer or a symbol, collect its manifest:
#   scripts/provider_exports.py collect --provider <its provider dylib> \\
#       --provider-map <that provider's link map> \\
#       --out cmake/provider-consumers/<name>.symbols <its build dir or binaries>
# then run `scripts/provider_exports.py write`. A provider linked with this
# list has dead-stripped the weak definitions the list leaves out, so its
# image alone cannot show what a consumer coalesces: pass the link map ld wrote
# for it (vellum-skia-dawn-provider-<config>.map in its build directory).
# Collecting from the image alone is valid only for a provider linked with
# the namespace-wide rules.
"""


class InspectionError(Exception):
    """A Mach-O file that should have been read could not be, or read as
    something this tool does not understand. The check cannot vouch for it."""


class UsageError(Exception):
    """The command was given inputs it cannot work with."""


def run(cmd: list[str]) -> str:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True)
    except OSError as error:
        raise InspectionError(f"{cmd[0]}: {error}") from error
    if result.returncode != 0:
        raise InspectionError(f"{' '.join(cmd[:3])} failed: {result.stderr.strip()[:400]}")
    return result.stdout


def _number(text: str) -> str | None:
    """Skip a mangled <number> (an optional n, then digits); None if absent."""
    i = 1 if text.startswith("n") else 0
    j = i
    while j < len(text) and text[j].isdigit():
        j += 1
    return text[j:] if j > i else None


def _call_offset(text: str) -> str | None:
    """Skip a <call-offset>: h <number> _ | v <number> _ <number> _."""
    if text.startswith("h"):
        rest = _number(text[1:])
        return rest[1:] if rest is not None and rest.startswith("_") else None
    if text.startswith("v"):
        rest = _number(text[1:])
        if rest is None or not rest.startswith("_"):
            return None
        rest = _number(rest[1:])
        return rest[1:] if rest is not None and rest.startswith("_") else None
    return None


def _name_owned(text: str) -> bool:
    """Whether the <name> or <encoding> at the start of `text` lies in an owned
    namespace: a nested name N [r][V][K][R|O] <scope>..., or a local name
    Z <encoding> E ... whose enclosing function is one."""
    if text.startswith("N"):
        text = text[1:]
        for qualifier in "rVK":
            if text.startswith(qualifier):
                text = text[1:]
        if text[:1] in ("R", "O"):
            text = text[1:]
        return text.startswith(OWNED_SCOPES)
    if text.startswith("Z"):
        return _name_owned(text[1:])
    return False


def owned(symbol: str) -> bool:
    """Whether a mangled Mach-O symbol names an entity Vellum owns: a member,
    a function's local static or its guard, a thread-local wrapper, RTTI, a
    vtable or VTT, or a thunk to one of those."""
    if not symbol.startswith("__Z"):
        return False
    text = symbol[3:]
    if text.startswith(("GV", "TH", "TW")):
        return _name_owned(text[2:])
    if text.startswith(("TI", "TV", "TS", "TT")):
        return _name_owned(text[2:])
    if text.startswith("Tc"):
        rest = _call_offset(text[2:])
        rest = _call_offset(rest) if rest is not None else None
        return rest is not None and _name_owned(rest)
    if text.startswith("T"):
        rest = _call_offset(text[1:])
        return rest is not None and _name_owned(rest)
    return _name_owned(text)


def defined_symbols(provider: Path) -> set[str]:
    """Every symbol the provider defines, exported or not."""
    return set(run(["nm", "-U", "-j", str(provider)]).split())


FIXUP_TYPES = ("bind", "rebase")


def _bind_suffix_ok(kind: str, suffix: list[str]) -> bool:
    """What may follow a fixup's target: for a bind, an addend ("+ 0x10")
    and then a weak-import marker, each optional; for a rebase, nothing."""
    if kind != "bind":
        return not suffix
    if suffix[:1] == ["+"]:
        if len(suffix) < 2 or not suffix[1].startswith("0x"):
            return False
        suffix = suffix[2:]
    return suffix in ([], ["[weak-import]"])


def provider_binds(binary: Path) -> tuple[set[str], set[str]]:
    """(bound from the provider, weak-coalesced) symbols of one Mach-O file.

    The output must be one arm64 image's fixup table: a second slice, another
    architecture or a line this parser does not recognise is an
    InspectionError, never "no binds"."""
    bound: set[str] = set()
    coalesced: set[str] = set()
    headers = 0
    table = False
    columns = False
    for line in run(["xcrun", "dyld_info", "-fixups", str(binary)]).splitlines():
        fields = line.split()
        if not fields:
            continue
        if line.endswith("]:") and "[" in line:
            headers += 1
            if not line.endswith("[arm64]:"):
                raise InspectionError(f"{binary}: not an arm64-only image ({line.strip()})")
            continue
        if fields == ["-fixups:"]:
            if headers != 1 or table:
                raise InspectionError(f"{binary}: fixup table outside one arm64 image")
            table = True
            continue
        if fields == ["segment", "section", "address", "type", "target"]:
            if not table or columns:
                raise InspectionError(f"{binary}: misplaced fixup column header")
            columns = True
            continue
        if columns and len(fields) >= 5 and fields[2].startswith("0x") \
                and fields[3] in FIXUP_TYPES and _bind_suffix_ok(fields[3], fields[5:]):
            if fields[3] == "bind":
                library, separator, symbol = fields[4].partition("/")
                if not separator or not library or not symbol:
                    raise InspectionError(f"{binary}: malformed bind target: {line.strip()[:200]}")
                if library.startswith(PROVIDER_PREFIX):
                    bound.add(symbol)
                elif library == "<weak-def-coalesce>":
                    coalesced.add(symbol)
            continue
        raise InspectionError(f"{binary}: unrecognised fixup line: {line.strip()[:200]}")
    # A table with its column header and no records is an image without
    # fixups; one without the header is output this parser does not know.
    if headers != 1 or not table or not columns:
        raise InspectionError(f"{binary}: expected one arm64 fixup table, found {headers} image(s)")
    return bound, coalesced


# Mach-O file types dyld loads: an executable, a dylib, a bundle. Objects,
# dSYM companions and the like cannot bind anything at load time.
LOADABLE_FILETYPES = (0x2, 0x6, 0x8)


def macho_filetype(path: Path) -> int | None:
    """The Mach-O file type of a thin 64-bit file, or of the first slice of a
    universal one; None for anything else."""
    try:
        with path.open("rb") as handle:
            header = handle.read(32)
            if header[:4] == b"\xca\xfe\xba\xbe" and len(header) >= 24:
                # A universal file: the first slice's header is at its offset.
                # Java class files share the magic and give an implausible count.
                if not 0 < int.from_bytes(header[4:8], "big") <= 16:
                    return None
                handle.seek(int.from_bytes(header[16:20], "big"))
                header = handle.read(32)
    except OSError as error:
        raise InspectionError(f"{path}: cannot be read: {error}") from error
    if header[:4] != b"\xcf\xfa\xed\xfe" or len(header) < 16:
        return None
    return int.from_bytes(header[12:16], "little")


def links_provider(path: Path) -> bool:
    if path.is_symlink() or not path.is_file() or \
            path.suffix in {".o", ".a", ".py", ".json", ".txt", ".cmake", ".sh"}:
        return False
    if macho_filetype(path) not in LOADABLE_FILETYPES:
        return False
    # The provider, or a copy of it (a test fixture can rename one), is not
    # its own consumer: it coalesces its own weak definitions.
    if PROVIDER_PREFIX in path.name:
        return False
    # The SDK's other libraries can hold weak copies of Vellum-owned symbols
    # that coalesce with the provider's even where they do not link it.
    if path.name.startswith("libvellum-") and path.suffix == ".dylib":
        return True
    return any(Path(library).name.startswith(PROVIDER_PREFIX)
               for library in linked_libraries(path))


_OTOOL_LIBRARY = re.compile(r"^\t(\S.*?) \(compatibility version [^)]*\)$")


def linked_libraries(path: Path) -> list[str]:
    """The install names a Mach-O file loads, from `otool -L`. Output that is
    not one or more slice headers each followed by its library lines, or that
    names no library at all, is an InspectionError: a blank or unrecognised
    listing is not proof the file does not link the provider."""
    libraries: list[str] = []
    slice_open = False
    for line in run(["otool", "-L", str(path)]).splitlines():
        if not line.strip():
            continue
        match = _OTOOL_LIBRARY.match(line)
        if match and slice_open:
            libraries.append(match.group(1))
        elif not line.startswith("\t") and line.endswith(":"):
            slice_open = True
        else:
            raise InspectionError(f"{path}: unrecognised otool -L line: {line.strip()[:200]}")
    if not libraries:
        raise InspectionError(f"{path}: otool -L listed no libraries")
    return libraries


def consumers(paths: list[Path]) -> list[Path]:
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found.extend(p for p in sorted(path.rglob("*")) if links_provider(p))
        elif links_provider(path):
            found.append(path)
    return found


_MAP_RECORD = re.compile(r"^(0x[0-9A-F]+|<<dead>>)\t0x[0-9A-F]+\t\[ *(\d+)\] (\S.*)$")
_MAP_OBJECT = re.compile(r"^\[ *(\d+)\] (\S.*)$")
_ARCHIVE_MEMBER = re.compile(r"^(.+\.a)\((.+)\)$")


class LinkMap(NamedTuple):
    output: str                   # the image the map was written for
    kept: dict[str, set[int]]     # kept symbols and their addresses
    dead: set[str]                # dead-stripped symbols
    objects: dict[int, str]       # the link's input files, by index


def read_link_map(link_map: Path) -> LinkMap:
    """The map ld writes with -map. Every input-file line and every record in
    the symbol sections must parse, and each record must name a listed input;
    a malformed or truncated map is an InspectionError.

    Records end at a newline and nowhere else. A string literal's symbol name
    can hold a carriage return, form feed, vertical tab, group separator or
    U+2028, all of which universal-newline reading or str.splitlines() would
    treat as line breaks."""
    try:
        text = link_map.read_bytes().decode("utf-8", errors="replace")
    except OSError as error:
        raise UsageError(f"{link_map}: cannot be read: {error}") from error
    if not text.endswith("\n"):
        raise InspectionError(f"{link_map}: truncated (no final newline)")
    lines = text[:-1].split("\n")
    if not lines or not lines[0].startswith("# Path: "):
        raise InspectionError(f"{link_map}: not a linker map (no # Path: line)")
    output = lines[0][len("# Path: "):].strip()
    if "# Arch: arm64" not in lines[1:3]:
        raise InspectionError(f"{link_map}: not an arm64-only link map")
    kept: dict[str, set[int]] = {}
    dead: set[str] = set()
    objects: dict[int, str] = {}
    section = None
    for line in lines:
        if line == "# Object files:":
            section = "objects"
            continue
        if line == "# Sections:":
            section = "sections"
            continue
        if section == "objects":
            match = _MAP_OBJECT.match(line)
            if not match or int(match.group(1)) in objects:
                raise InspectionError(f"{link_map}: malformed input-file line: {line[:200]}")
            objects[int(match.group(1))] = match.group(2)
            continue
        # ld writes a dead-stripped section only when it stripped something.
        if line == "# Symbols:":
            section = "kept"
            continue
        if line == "# Dead Stripped Symbols:":
            if section != "kept":
                raise InspectionError(f"{link_map}: dead-stripped section before the symbols")
            section = "dead"
            continue
        if section not in ("kept", "dead") or not line or line.startswith("#"):
            continue
        match = _MAP_RECORD.match(line)
        if not match or (match.group(1) == "<<dead>>") != (section == "dead") \
                or int(match.group(2)) not in objects:
            raise InspectionError(f"{link_map}: malformed symbol record: {line[:200]}")
        if section == "kept":
            kept.setdefault(match.group(3), set()).add(int(match.group(1), 16))
        else:
            dead.add(match.group(3))
    if not kept:
        raise InspectionError(f"{link_map}: no kept symbols read")
    if not objects:
        raise InspectionError(f"{link_map}: lists no input files")
    return LinkMap(output, kept, dead, objects)


class Definitions(set):
    """Vellum-owned symbols a link defines. `hidden` holds those compiled with
    hidden visibility (private externs in the inputs): no export list can
    export them, so each image that uses one keeps its own copy by the
    compiler's choice, not by the list's."""

    def __init__(self, symbols=(), hidden=(), weak=()) -> None:
        super().__init__(symbols)
        self.hidden = set(hidden)
        self.weak = set(weak)

    @property
    def strong(self) -> set[str]:
        """Default-visibility, non-weak definitions: the provider's link
        exports each of these whatever the committed list says (link-list)."""
        return set(self) - self.hidden - self.weak


# `nm -m` record of a defined global: "<addr> (<seg>,<sect>) [weak ][private ]external <name>".
# nm marks some definitions before the name ("[cold func]", "[no dead strip]").
_NM_GLOBAL = re.compile(r"^[0-9a-f]+ \([^)]*\) (weak )?(private )?external (?:\[[^\]]*\] )*(\S.*)$")


def _nm_globals(output: str, members: set[str] | None, skip: frozenset[str] = frozenset()) -> Definitions:
    """Owned globals from `nm -m -U` output, with the private externs in
    `.hidden` and the weak ones in `.weak`. For an archive, only the listed
    `members` count; with `members` None, every member not in `skip` does."""
    found = Definitions()
    current = None
    previous_blank = True
    for line in output.split("\n"):
        if not line:
            previous_blank = True
            continue
        if previous_blank and line.endswith(":"):
            current = line[:-1]
        elif (members is None and current not in skip) or (members is not None and current in members):
            match = _NM_GLOBAL.match(line)
            if match and owned(match.group(3)):
                found.add(match.group(3))
                if match.group(2):
                    found.hidden.add(match.group(3))
                if match.group(1):
                    found.weak.add(match.group(3))
        previous_blank = False
    return found


def input_definitions(link_map: Path, objects: dict[int, str]) -> Definitions:
    """The Vellum-owned global symbols the link's input files define, read from
    the files themselves with nm: the object files, and of each archive the
    members the map lists as loaded. Those compiled hidden are also in
    `.hidden`. System stubs (.tbd), dylibs and the
    linker's own synthesized input define nothing the image can drop. A
    relative path is relative to the directory the map was written in. An
    input that is missing or unreadable is an InspectionError."""
    archives: dict[Path, set[str]] = {}
    plain: list[Path] = []
    for entry in objects.values():
        if entry == "linker synthesized":
            continue
        member = _ARCHIVE_MEMBER.match(entry)
        name = member.group(1) if member else entry
        if name.endswith((".tbd", ".dylib", ".so")) or ".framework/" in name:
            continue
        path = Path(name) if Path(name).is_absolute() else link_map.parent / name
        if not path.is_file():
            raise InspectionError(f"{link_map}: input {name} is missing; the map cannot be "
                                  "checked against its inputs")
        if member:
            archives.setdefault(path, set()).add(member.group(2))
        else:
            plain.append(path)
    found = Definitions()
    for path, members in [*((p, None) for p in plain), *archives.items()]:
        part = _nm_globals(run(["nm", "-m", "-U", str(path)]), members)
        found |= part
        found.hidden |= part.hidden
        found.weak |= part.weak
    return found


def export_offsets(library: Path) -> dict[str, int]:
    """The symbols a built image defines and exports, with their offsets.
    Re-exports are left out: another image defines them."""
    found: dict[str, int] = {}
    for line in run(["xcrun", "dyld_info", "-exports", str(library)]).splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0].startswith("0x"):
            found[fields[1]] = int(fields[0], 16)
    return found


def map_definitions(link_map: Path, provider: Path) -> set[str]:
    """Every symbol the provider's link defined, kept or dead-stripped, from
    the linker map ld writes with -map. Coalescing is decided by what the
    provider's inputs define, not by what survived the export list under test:
    a weak definition the list leaves out can be stripped from the provider
    while a consumer still carries its own copy.

    The map must be the one written for `provider`: it names the provider's
    file, and every symbol the image exports is a kept record at the address
    the image exports it from. A map from another link (a stale build, another
    identity, a partial write) fails that and is an InspectionError.

    The map must also be complete: every Vellum-owned global symbol the link's
    input files define (read from those files, input_definitions) is a kept
    or a dead-stripped record. A map that kept every export but lost a
    dead-stripped record would hide a weak definition a consumer coalesces."""
    output, kept, dead, objects = read_link_map(link_map)
    if Path(output).name != provider.name:
        raise InspectionError(f"{link_map}: map of {Path(output).name}, not of {provider.name}")
    exports = export_offsets(provider)
    if not exports:
        raise InspectionError(f"{provider}: exports nothing")
    stray = sorted(s for s, offset in exports.items() if offset not in kept.get(s, ()))
    if stray:
        raise InspectionError(f"{link_map}: does not match {provider.name}: {len(stray)} export(s) "
                              f"absent or at another address, e.g. {stray[0]}")
    inputs = input_definitions(link_map, objects)
    omitted = sorted(inputs - set(kept) - dead)
    if omitted:
        raise InspectionError(f"{link_map}: omits {len(omitted)} Vellum-owned definition(s) its "
                              f"inputs define, e.g. {omitted[0]}")
    return Definitions(set(kept) | dead, inputs.hidden, inputs.weak)


def needed(binaries: list[Path], provider: Path, definitions: set[str] | None = None) -> set[str]:
    """What `binaries` need from the provider: every symbol they bind from it,
    and every Vellum-owned weak symbol they coalesce that the provider also
    defines. `definitions` is that definition set; without it, the symbols the
    provider image itself defines (right for an untrimmed provider only).

    A symbol the provider compiles hidden (`Definitions.hidden`) is not
    needed: no list can export it, and the consumer's own copy is what the
    compiler chose (see hidden_coalesced())."""
    defined = definitions if definitions is not None else defined_symbols(provider)
    hidden = getattr(defined, "hidden", set())
    symbols: set[str] = set()
    for binary in binaries:
        bound, coalesced = provider_binds(binary)
        symbols |= bound
        symbols |= {s for s in coalesced if owned(s) and s in defined and s not in hidden}
    return symbols


def hidden_coalesced(binaries: list[Path], definitions: Definitions) -> set[str]:
    """The Vellum-owned weak symbols `binaries` coalesce that the provider
    compiles hidden: each image keeps its own copy. Reported, not failed: it
    follows from how the symbol was compiled, which an export list cannot
    change."""
    found: set[str] = set()
    for binary in binaries:
        _, coalesced = provider_binds(binary)
        found |= {s for s in coalesced if owned(s) and s in definitions.hidden}
    return found


def image_exports(library: Path) -> set[str]:
    """The symbols a built image exports, re-exports included."""
    found: set[str] = set()
    for line in run(["xcrun", "dyld_info", "-exports", str(library)]).splitlines():
        fields = line.split()
        if len(fields) >= 2 and (fields[0].startswith("0x") or fields[0] == "[re-export]"):
            found.add(fields[1])
    return found


# How many weak definitions the provider may export. Each one makes dyld search
# every loaded image to coalesce it when a plug-in loads: a namespace-wide list
# exported about 2,000 and took a plug-in's load from about 3.7 ms to 9 ms,
# while the consumer-derived list exports under 60.
MAX_WEAK_EXPORTS = 150


def weak_exports(library: Path) -> list[str]:
    """The Vellum-owned weak definitions a built image exports. Perfetto's,
    exported in a tracing build only, are its own."""
    return sorted(fields[1] for fields in (line.split() for line in
                  run(["xcrun", "dyld_info", "-exports", str(library)]).splitlines())
                  if len(fields) >= 3 and fields[0].startswith("0x") and "[weak-def]" in fields[2:]
                  and owned(fields[1]))


def read_symbols(path: Path) -> set[str]:
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")}


def manifest_union(manifests: Path) -> set[str]:
    files = sorted(manifests.glob("*.symbols"))
    if not files:
        raise UsageError(f"no consumer manifests in {manifests}")
    union: set[str] = set()
    for file in files:
        union |= read_symbols(file)
    return union


def export_rules(exports: Path) -> list[str]:
    try:
        text = exports.read_text(encoding="utf-8")
    except OSError as error:
        raise UsageError(f"{exports}: cannot be read: {error}") from error
    return [line.strip() for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


def exported(symbol: str, exact: set[str], patterns: list[str]) -> bool:
    return symbol in exact or any(fnmatch.fnmatchcase(symbol, p) for p in patterns)


def missing(symbols: set[str], exports: Path) -> list[str]:
    rules = export_rules(exports)
    exact = {r for r in rules if not any(c in r for c in "*?[")}
    patterns = [r for r in rules if r not in exact]
    return sorted(s for s in symbols if not exported(s, exact, patterns))


def render(symbols: set[str]) -> str:
    patterns = (*PUBLIC_PATTERNS, *TYPE_METADATA_PATTERNS)
    lines = [HEADER, "# Public C entry points.", *PUBLIC_PATTERNS, "",
             "# Type metadata of Vellum classes.", *TYPE_METADATA_PATTERNS, "",
             "# The public API the installed headers declare, and the symbols the",
             "# consumers bind or coalesce."]
    lines += sorted(literal_pattern(s) for s in symbols
                    if not any(fnmatch.fnmatchcase(s, p) for p in patterns))
    return "\n".join(lines) + "\n"


def literal_pattern(symbol: str) -> str:
    """A pattern matching exactly `symbol`.

    ld fails on an exported name the library does not define but not on a
    pattern that matches nothing, and a manifest can name a symbol another
    version of the provider defines (one that moved to another SDK library).
    Bracketing the first character keeps the entry an exact match that a build
    without the symbol skips; `check` still fails when a consumer of this build
    needs a symbol its provider does not export. A symbol spelled with a
    character the export-list syntax treats as a wildcard, or with
    whitespace, cannot be written exactly and is refused."""
    if not symbol or any(c in symbol for c in "*?[]\\") or any(c.isspace() for c in symbol):
        raise UsageError(f"cannot write an exact export pattern for {symbol!r}")
    return f"[{symbol[0]}]{symbol[1:]}"


def cmd_collect(args: argparse.Namespace) -> int:
    binaries = consumers(args.paths)
    if not binaries:
        raise UsageError("no Mach-O file here links the provider")
    definitions = map_definitions(args.provider_map, args.provider) if args.provider_map else None
    need = needed(binaries, args.provider, definitions)
    # The link exports every strong definition of its own inputs (link-list),
    # so a manifest names only what that leaves out.
    if definitions is not None:
        need -= definitions.strong
    text = "".join(f"{s}\n" for s in sorted(need))
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    print(f"provider_exports: {len(binaries)} consumer(s), {text.count(chr(10))} symbol(s)", file=sys.stderr)
    return 0


# Installed public headers: the mirror's view, canvas, runtime and other units,
# and Vellum's own trees under include/vellum. The skia and dawn trees there are
# the vendored renderer headers, not Vellum API.
VENDORED_HEADER_DIRS = ("skia", "dawn")
HEADER_SUFFIXES = (".h", ".hpp")
UNSUPPORTED_SURFACE = "vellum/mirror/gpu_surface_unsupported.hpp"
FUNCTION_KINDS = ("FunctionDecl", "CXXMethodDecl", "CXXConstructorDecl",
                  "CXXDestructorDecl", "CXXConversionDecl")


def public_headers(prefix: Path) -> list[Path]:
    headers: list[Path] = []
    mirror = prefix / "mirror" / "include" / "vellum"
    if mirror.is_dir():
        headers += [p for p in mirror.rglob("*") if p.suffix in HEADER_SUFFIXES]
    own = prefix / "include" / "vellum"
    if own.is_dir():
        for child in sorted(own.iterdir()):
            if child.is_dir() and child.name in VENDORED_HEADER_DIRS:
                continue
            headers += [p for p in ([child] if child.is_file() else child.rglob("*"))
                        if p.suffix in HEADER_SUFFIXES]
    if not headers:
        raise UsageError(f"no installed Vellum headers under {prefix}")
    return sorted(set(headers))


def _out_of_line(decl: dict) -> bool:
    """A declaration whose definition is not in the header: no body, not
    inline, defaulted, deleted, pure or compiler-made. A pure virtual
    destructor still has a definition every derived destructor calls, so it
    counts."""
    if decl.get("inline") or decl.get("isImplicit"):
        return False
    if decl.get("pure") and decl.get("kind") != "CXXDestructorDecl":
        return False
    if decl.get("explicitlyDeleted") or decl.get("explicitlyDefaulted"):
        return False
    return not any(isinstance(c, dict) and c.get("kind") == "CompoundStmt"
                   for c in decl.get("inner", ()))


def _out_of_line_variable(decl: dict) -> bool:
    if decl.get("inline") or decl.get("constexpr") or decl.get("init"):
        return False
    return decl.get("storageClass") in ("extern", "static")


def _decl_symbols(node: object, found: set[str]) -> None:
    if isinstance(node, dict):
        kind = node.get("kind")
        name = node.get("mangledName")
        if kind in ("FunctionTemplateDecl", "ClassTemplateDecl",
                    "ClassTemplatePartialSpecializationDecl"):
            return  # instantiated where used, not exported by name
        if name and owned(name):
            if kind in FUNCTION_KINDS and _out_of_line(node):
                found.add(name)
                # A consumer can need every constructor and destructor
                # variant: complete, base (a subclass) and deleting.
                if kind == "CXXConstructorDecl" and "C1E" in name:
                    found.add(name.replace("C1E", "C2E", 1))
                if kind == "CXXDestructorDecl" and "D1E" in name:
                    found.add(name.replace("D1E", "D2E", 1))
                    found.add(name.replace("D1E", "D0E", 1))
            elif kind == "VarDecl" and _out_of_line_variable(node):
                found.add(name)
        for value in node.values():
            if isinstance(value, (dict, list)):
                _decl_symbols(value, found)
    elif isinstance(node, list):
        for item in node:
            _decl_symbols(item, found)


def _json_values(text: str):
    decoder = json.JSONDecoder()
    i = 0
    while True:
        i = text.find("{", i)
        if i < 0:
            return
        try:
            value, i = decoder.raw_decode(text, i)
        except json.JSONDecodeError:
            i += 1
            continue
        yield value


def header_symbols(header: Path, prefix: Path, compiler: list[str]) -> set[str]:
    """Out-of-line public symbols one header declares, from clang's AST."""
    found: set[str] = set()
    mirror = prefix / "mirror" / "include"
    root = mirror if header.is_relative_to(mirror) else prefix / "include"
    include = f"#include <{header.relative_to(root).as_posix()}>\n"
    for scope in ("vellum::", "gpu_runtime::"):
        cmd = [*compiler, "-std=c++20", "-x", "objective-c++", "-fsyntax-only",
               "-DVELLUM_RUNTIME_LOG_SHARED_STATE=1",
               f"-I{prefix / 'mirror' / 'include'}", f"-I{prefix / 'include'}",
               f"-I{prefix / 'include' / 'vellum' / 'skia'}",
               f"-I{prefix / 'include' / 'vellum' / 'dawn'}",
               "-Xclang", "-ast-dump=json", "-Xclang", f"-ast-dump-filter={scope}", "-"]
        result = subprocess.run(cmd, input=include, capture_output=True, text=True)
        if result.returncode != 0 and UNSUPPORTED_SURFACE in result.stderr:
            # The mirror refuses this header on purpose: it is outside the
            # installed surface (vellum/mirror/gpu_surface_unsupported.hpp).
            return set()
        if result.returncode != 0:
            first = next((l for l in result.stderr.splitlines() if "error:" in l), result.stderr[:200])
            raise InspectionError(f"{header}: does not compile on its own: {first.strip()}")
        for value in _json_values(result.stdout):
            _decl_symbols(value, found)
    return found


def public_symbols(prefix: Path, jobs: int, compiler: list[str]) -> tuple[set[str], list[str]]:
    headers = public_headers(prefix)
    symbols: set[str] = set()
    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for header, result in zip(headers, pool.map(
                lambda h: _try(header_symbols, h, prefix, compiler), headers)):
            if isinstance(result, Exception):
                failures.append(str(result))
            else:
                symbols |= result
    return symbols, failures


def _try(function, *args):
    try:
        return function(*args)
    except InspectionError as error:
        return error


def cmd_public(args: argparse.Namespace) -> int:
    compiler = ["xcrun", "clang++"] if sys.platform == "darwin" else ["clang++"]
    if args.install_build:
        # Read the headers this build installs: install it to a scratch prefix.
        import tempfile
        with tempfile.TemporaryDirectory() as scratch:
            run(["cmake", "--install", str(args.install_build), "--prefix", scratch])
            args.prefix = Path(scratch)
            return _public(args, compiler)
    if not args.prefix:
        raise UsageError("public needs --prefix or --install-build")
    return _public(args, compiler)


def _public(args: argparse.Namespace, compiler: list[str]) -> int:
    symbols, failures = public_symbols(args.prefix, args.jobs, compiler)
    for failure in failures:
        print(f"provider_exports: {failure}", file=sys.stderr)
    if failures:
        raise InspectionError(f"{len(failures)} public header(s) could not be read")
    if args.provider and not args.out:
        if not args.provider_map:
            raise UsageError("--provider needs --provider-map")
        defined = map_definitions(args.provider_map, args.provider)
        # A declaration the provider compiles hidden (an inline definition
        # under -fvisibility-inlines-hidden) cannot be exported; each image
        # that uses it keeps its own copy.
        hidden = sorted((symbols & defined) & getattr(defined, "hidden", set()))
        if hidden:
            print(f"provider_exports: {len(hidden)} public symbol(s) the provider compiles hidden; "
                  "each image keeps its own copy:", file=sys.stderr)
            for symbol in hidden[:20]:
                print(f"  {symbol}", file=sys.stderr)
        exported = image_exports(args.provider)
        for image in args.also_exported_by:
            exported |= image_exports(image)
        absent = sorted((symbols & defined) - set(hidden) - exported)
        if absent:
            report("the installed public headers declare", absent)
            return 1
        print(f"provider_exports: {len(symbols & defined)} public symbol(s) the provider defines "
              "are all exported", file=sys.stderr)
        return 0
    if args.provider_map:
        # The provider's link exports every strong definition of its inputs
        # (link-list): the manifest keeps only what that leaves out.
        if not args.provider:
            raise UsageError("--provider-map needs --provider")
        symbols -= map_definitions(args.provider_map, args.provider).strong
    text = HEADER_PUBLIC + "".join(f"{s}\n" for s in sorted(symbols))
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    print(f"provider_exports: {len(symbols)} public symbol(s)", file=sys.stderr)
    return 0


HEADER_PUBLIC = """\
# GENERATED by scripts/provider_exports.py public; do not edit by hand.
# Out-of-line functions, constructors, destructors and data that Vellum's
# installed public headers declare, less the strong definitions the provider's
# link exports on its own (link-list). The provider exports the ones it
# defines, whether or not a known consumer calls them yet.
"""


def input_strong(paths: list[Path], skip: frozenset[str] = frozenset()) -> set[str]:
    """The Vellum-owned, default-visibility, non-weak definitions in object
    files and archives (every archive member not named in `skip`)."""
    strong: set[str] = set()
    for path in paths:
        if not path.is_file():
            raise InspectionError(f"{path}: link input is missing")
        strong |= _nm_globals(run(["nm", "-m", "-U", str(path)]), None, skip).strong
    return strong


def cmd_link_list(args: argparse.Namespace) -> int:
    """The list the provider links with: the committed rules, then every strong
    Vellum-owned definition its own inputs carry. A function or method a
    consumer starts calling is exported without a list edit; weak definitions
    stay as the committed list names them, because each one exported costs a
    coalescing search at load. An archive member named with --skip-member is
    left out: what it defines is not exported, so the link dead-strips it."""
    try:
        rules = args.rules.read_text(encoding="utf-8")
    except OSError as error:
        raise UsageError(f"{args.rules}: cannot be read: {error}") from error
    # The provider always links static libraries (its device and graphics
    # archives at least); none means the build passed the wrong inputs, and a
    # list built from them would export nothing the consumers need.
    archives = [path for path in args.inputs if path.is_file() and path.read_bytes()[:8] == b"!<arch>\n"]
    if not archives:
        raise InspectionError(f"none of the {len(args.inputs)} link input(s) is a static library")
    strong = sorted(input_strong(args.inputs, frozenset(args.skip_member)))
    if not strong:
        raise InspectionError(f"the {len(args.inputs)} link input(s) define no strong Vellum-owned symbol")
    # An export list cannot name a symbol with a pattern character or
    # whitespace literally; such a definition is reported, not exported.
    listable = [s for s in strong if not any(c in s for c in "*?[]\\") and not any(c.isspace() for c in s)]
    unlisted = sorted(set(strong) - set(listable))
    if unlisted:
        print(f"provider_exports: {len(unlisted)} strong definition(s) not exported, because an export "
              f"list cannot name them literally:", file=sys.stderr)
        for symbol in unlisted[:20]:
            print(f"  {symbol}", file=sys.stderr)
    text = rules.rstrip("\n") + "\n\n# Strong definitions of the provider's own inputs (link-list).\n" + \
        "".join(literal_pattern(s) + "\n" for s in listable)
    if not args.out.is_file() or args.out.read_text(encoding="utf-8") != text:
        args.out.write_text(text, encoding="utf-8")
    print(f"provider_exports: {len(listable)} strong definition(s) exported from {len(args.inputs)} input(s)",
          file=sys.stderr)
    return 0


def cmd_prune(args: argparse.Namespace) -> int:
    """Drop from the committed manifests every symbol the provider's inputs
    define strong: link-list exports those."""
    strong = map_definitions(args.provider_map, args.provider).strong
    if not args.manifests.is_dir():
        raise UsageError(f"{args.manifests}: not a directory of consumer manifests")
    for file in sorted(args.manifests.glob("*.symbols")):
        lines = file.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = [line for line in lines if line.startswith("#") or line.strip() not in strong]
        if len(kept) != len(lines):
            file.write_text("".join(kept), encoding="utf-8")
        print(f"provider_exports: {file.name}: {len(lines) - len(kept)} strong symbol(s) dropped, "
              f"{len(kept)} line(s) kept", file=sys.stderr)
    return 0


def cmd_write(args: argparse.Namespace) -> int:
    text = render(manifest_union(args.manifests))
    if args.check:
        if export_rules(args.out) is not None and args.out.read_text(encoding="utf-8") != text:
            print(f"provider_exports: {args.out} is stale; run `scripts/provider_exports.py write`",
                  file=sys.stderr)
            return 1
        return 0
    args.out.write_text(text, encoding="utf-8")
    return 0


def report(label: str, absent: list[str]) -> None:
    print(f"provider_exports: {len(absent)} symbol(s) {label} are not exported by the provider:",
          file=sys.stderr)
    for symbol in absent[:40]:
        print(f"  {symbol}", file=sys.stderr)
    if len(absent) > 40:
        print(f"  ... and {len(absent) - 40} more", file=sys.stderr)


def cmd_check(args: argparse.Namespace) -> int:
    status = 0
    # Committed manifests: every symbol they name is exported, and the export
    # list is exactly what they generate, so a list that kept extra exports
    # after a consumer stopped needing them is stale too. The build scan
    # cannot see consumers outside the build, so the manifests are required
    # whenever the list is generated from them or a manifest path is given.
    # Only a build check of a hand-written list, before any manifest exists,
    # stands alone.
    explicit = args.manifests is not None
    manifests = args.manifests if explicit else DEFAULT_MANIFESTS
    generated = export_rules(args.exports) is not None and \
        args.exports.read_text(encoding="utf-8").startswith(HEADER.splitlines()[0])
    if explicit or generated or not args.build_dir:
        union = manifest_union(manifests)
        absent = missing(union, args.exports)
        if absent:
            report("the consumer manifests need", absent)
            status = 1
        if args.exports.read_text(encoding="utf-8") != render(union):
            print(f"provider_exports: {args.exports} is not what the manifests generate; "
                  "run `scripts/provider_exports.py write`", file=sys.stderr)
            status = 1
    if args.build_dir:
        if not args.provider or not args.provider_map:
            raise UsageError("--build-dir needs --provider and --provider-map")
        binaries = consumers([args.build_dir])
        if not binaries:
            raise UsageError(f"no consumer of the provider in {args.build_dir}")
        # Checked against what the built provider actually exports, with the
        # provider's definitions taken from its link map, before dead-stripping.
        definitions = map_definitions(args.provider_map, args.provider)
        need = needed(binaries, args.provider, definitions)
        private = sorted(hidden_coalesced(binaries, definitions)) if getattr(definitions, "hidden", None) else []
        if private:
            print(f"provider_exports: {len(private)} coalesced symbol(s) the provider compiles hidden; "
                  "each image keeps its own copy:", file=sys.stderr)
            for symbol in private[:20]:
                print(f"  {symbol}", file=sys.stderr)
        absent = sorted(need - image_exports(args.provider))
        if absent:
            report(f"the {len(binaries)} in-tree consumer(s) need", absent)
            print("provider_exports: collect them into cmake/provider-consumers/vellum-in-tree.symbols "
                  "and run `scripts/provider_exports.py write`", file=sys.stderr)
            status = 1
        else:
            print(f"provider_exports: {len(binaries)} in-tree consumer(s) covered", file=sys.stderr)
        weak = weak_exports(args.provider)
        # A second reader for the same count: nm's view of the image. A
        # changed dyld_info listing would read as no weak exports and pass.
        # dyld_info marks a thread-local variable [per-thread] and not
        # [weak-def], so nm's thread-local entries stay out of the comparison.
        # A weak private extern is defined but not exported, so dyld_info does
        # not list it; only nm's exported weak definitions are compared.
        nm_listing = "\n".join(line for line in run(["nm", "-m", "-gU", str(args.provider)]).split("\n")
                               if "(__DATA,__thread_" not in line)
        nm_globals = _nm_globals(nm_listing, None)
        nm_weak = sorted(nm_globals.weak - nm_globals.hidden)
        if weak != nm_weak:
            raise InspectionError(f"{args.provider}: dyld_info reads {len(weak)} weak export(s), "
                                  f"nm reads {len(nm_weak)}; one listing was not understood")
        if len(weak) > args.max_weak_exports:
            print(f"provider_exports: the provider exports {len(weak)} weak definitions, more than "
                  f"{args.max_weak_exports}; each costs dyld a search of every loaded image at load. "
                  f"A namespace-wide export rule is the usual cause. For example:", file=sys.stderr)
            for symbol in weak[:10]:
                print(f"  {symbol}", file=sys.stderr)
            status = 1
        else:
            print(f"provider_exports: {len(weak)} weak definition(s) exported "
                  f"(ceiling {args.max_weak_exports})", file=sys.stderr)
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    collect = sub.add_parser("collect")
    collect.add_argument("--provider", required=True, type=Path)
    collect.add_argument("--provider-map", type=Path)
    collect.add_argument("--out", type=Path)
    collect.add_argument("paths", nargs="+", type=Path)
    write = sub.add_parser("write")
    write.add_argument("--manifests", type=Path, default=DEFAULT_MANIFESTS)
    write.add_argument("--out", type=Path, default=DEFAULT_EXPORTS)
    write.add_argument("--check", action="store_true")
    check = sub.add_parser("check")
    check.add_argument("--manifests", type=Path)
    check.add_argument("--exports", type=Path, default=DEFAULT_EXPORTS)
    check.add_argument("--build-dir", type=Path)
    check.add_argument("--provider", type=Path)
    check.add_argument("--provider-map", type=Path)
    check.add_argument("--max-weak-exports", type=int, default=MAX_WEAK_EXPORTS)
    public = sub.add_parser("public")
    public.add_argument("--prefix", type=Path, help="an installed Vellum SDK prefix (its headers)")
    public.add_argument("--install-build", type=Path,
                        help="a build tree to install to a scratch prefix and read instead")
    public.add_argument("--out", type=Path)
    public.add_argument("--provider", type=Path)
    public.add_argument("--provider-map", type=Path)
    public.add_argument("--also-exported-by", action="append", default=[], type=Path,
                        help="another installed image that exports part of the public API")
    public.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 4))
    link_list = sub.add_parser("link-list")
    link_list.add_argument("--rules", required=True, type=Path)
    link_list.add_argument("--out", required=True, type=Path)
    link_list.add_argument("--skip-member", action="append", default=[],
                           help="an archive member (e.g. service_discovery.cpp.o) whose definitions stay unexported")
    link_list.add_argument("inputs", nargs="*", type=Path)
    prune = sub.add_parser("prune")
    prune.add_argument("--provider", required=True, type=Path)
    prune.add_argument("--provider-map", required=True, type=Path)
    prune.add_argument("--manifests", type=Path, default=DEFAULT_MANIFESTS)
    # A CMake generator expression that selects nothing passes an empty
    # argument; it means no option, not an empty value.
    args = parser.parse_args([a for a in (sys.argv[1:] if argv is None else argv) if a != ""])
    command = {"collect": cmd_collect, "write": cmd_write, "check": cmd_check,
               "public": cmd_public, "link-list": cmd_link_list, "prune": cmd_prune}[args.command]
    try:
        return command(args)
    except UsageError as error:
        print(f"provider_exports: {error}", file=sys.stderr)
        return 2
    except InspectionError as error:
        print(f"provider_exports: cannot inspect: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
