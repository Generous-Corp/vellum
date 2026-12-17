#!/usr/bin/env python3
"""Writes the module-definition (.def) file a Windows mirror unit image links with.

A Windows DLL exports nothing by default, and a mirror unit image holds no
object of its own: its code arrives from whole-archived static libraries, which
CMake's WINDOWS_EXPORT_ALL_SYMBOLS does not scan. This tool lists the external
symbols the archives define (`dumpbin /symbols`) and writes them as exports, so
the image has the import library its dependents link.

  windows_exports.py --dumpbin <dumpbin.exe> --library <name> --output <x.def> <archive>...

Functions are exported by name. Data symbols are exported with DATA, so the
import library carries them; a consumer reads one only through a declaration
marked dllimport. A DLL holds at most 65535 exports; a unit over the limit is
refused, not truncated.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

EXPORT_LIMIT = 65535

# A defined external symbol: `007 00000000 SECT3  notype ()    External     | name (demangled)`.
SYMBOL = re.compile(
    r"^\s*[0-9A-F]+\s+[0-9A-F]{8}\s+SECT[0-9A-F]+\s+notype\s*(?P<function>\(\))?\s+External\s+\|\s+(?P<name>\S+)",
    re.M)

# Compiler- and linker-internal names that are not part of a unit's interface.
INTERNAL_PREFIXES = (
    "__imp_", "??_C@", "__real@", "__xmm@", "__ymm@", "__zmm@", "_RTC_", "__local_stdio",
    "_fltused", "??_R", "??_S", "_TI", "_CT", "__ehvec", "__sse2", "__GSHandler", "__security",
    "__chkstk", "$", "?__", "__vcrt", "__acrt",
)
INTERNAL_NAMES = {"main", "wmain", "WinMain", "wWinMain", "DllMain", "_DllMainCRTStartup"}


def parse_symbols(dump: str, only_prefix: str = "") -> tuple[set[str], set[str]]:
    """The exportable (functions, data) a `dumpbin /symbols` listing defines.

    With `only_prefix`, only names starting with it are kept: a C API archive
    (Dawn's wgpu* entry points) is scanned for its public prefix, not for every
    internal C++ symbol the archive defines.
    """
    functions: set[str] = set()
    data: set[str] = set()
    for match in SYMBOL.finditer(dump):
        name = match.group("name")
        if name in INTERNAL_NAMES or name.startswith(INTERNAL_PREFIXES):
            continue
        if only_prefix and not name.startswith(only_prefix):
            continue
        (functions if match.group("function") else data).add(name)
    return functions, data


def render_def(library: str, functions: set[str], data: set[str], reserved: int = 0) -> str:
    """The .def text: sorted, so the file is a pure function of the symbols.

    `reserved` export slots are held back for symbols the image exports outside
    this list (a unit image's anchor, which unit_anchor.cpp marks dllexport).
    """
    total = len(functions | data)
    if total > EXPORT_LIMIT - reserved:
        raise ValueError(f"{library}: {total} exports exceed the {EXPORT_LIMIT - reserved} "
                         f"a DLL can hold beside its {reserved} separate export(s)")
    lines = [f"LIBRARY {library}", "EXPORTS"]
    lines += [f"    {name}" for name in sorted(functions)]
    lines += [f"    {name} DATA" for name in sorted(data - functions)]
    return "\n".join(lines) + "\n"


def dump(dumpbin: str, archive: str) -> str:
    result = subprocess.run([dumpbin, "/NOLOGO", "/SYMBOLS", archive], capture_output=True, text=True,
                            errors="replace", check=False)
    if result.returncode != 0:
        raise RuntimeError(f"dumpbin failed on {archive}: {result.stdout[-400:]}{result.stderr[-400:]}")
    return result.stdout


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dumpbin", required=True)
    parser.add_argument("--library", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--reserve", type=int, default=0, help="export slots held for symbols outside the list")
    parser.add_argument("--c-api-prefix", default="", help="keep only this symbol prefix from --c-api-archive")
    parser.add_argument("--c-api-archive", action="append", default=[],
                        help="an archive scanned only for symbols with --c-api-prefix (repeatable)")
    parser.add_argument("archives", nargs="*")
    args = parser.parse_args(argv)
    functions: set[str] = set()
    data: set[str] = set()
    for archive in args.archives:
        found_functions, found_data = parse_symbols(dump(args.dumpbin, archive))
        functions |= found_functions
        data |= found_data
    if args.c_api_archive and not args.c_api_prefix:
        raise ValueError("--c-api-archive needs --c-api-prefix, or it would export every internal symbol")
    for archive in args.c_api_archive:
        found_functions, found_data = parse_symbols(dump(args.dumpbin, archive), args.c_api_prefix)
        functions |= found_functions
        data |= found_data
    scanned = [*args.archives, *args.c_api_archive]
    if not scanned:
        raise ValueError("no archive to scan")
    if not (functions | data):
        # The archives define code, so an empty set means dumpbin printed nothing this
        # tool recognises. A .def with no exports would still link, through the anchor
        # alone, and dependents would silently get no symbols.
        raise RuntimeError(f"{args.library}: no exportable symbols found in {len(scanned)} archive(s) "
                           f"({', '.join(scanned)}); dumpbin succeeded but its output listed no defined "
                           f"external symbols, so no .def was written")
    text = render_def(args.library, functions, data, args.reserve)
    with args.output.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    print(f"{args.library}: {len(functions)} functions, {len(data - functions)} data exports")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (ValueError, RuntimeError) as error:
        print(f"windows_exports: {error}", file=sys.stderr)
        sys.exit(1)
