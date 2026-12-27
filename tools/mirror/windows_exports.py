#!/usr/bin/env python3
"""Writes the module-definition (.def) file a Windows mirror unit image links with.

A Windows DLL exports nothing by default, and a mirror unit image holds no
object of its own: its code arrives from whole-archived static libraries, which
CMake's WINDOWS_EXPORT_ALL_SYMBOLS does not scan. This tool lists the external
symbols the archives define (`dumpbin /symbols`) and writes them as exports, so
the image has the import library its dependents link.

  windows_exports.py --dumpbin <dumpbin.exe> --library <name> --budget <count> --output <x.def> <archive>...

Functions are exported by name. Data symbols are exported with DATA, so the
import library carries them; a consumer reads one only through a declaration
marked dllimport. A DLL holds at most 65535 exports; an image over the budget
its build rule passes is refused, not truncated.

With --own-namespace, only Vellum's own names are exported, the rule the Linux
libraries follow: a C++ symbol whose outermost namespace is one of those given,
and the C names vellum_* and wgpu followed by an uppercase letter. A std template instantiated on a Vellum type
belongs to std and is left out; each module instantiates its own.

--check-dll reads a linked DLL's export table and refuses one over the budget,
which also counts what was exported outside the .def.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

EXPORT_LIMIT = 65535

# UnDecorateSymbolName's flag for "the qualified name, nothing else".
UNDNAME_NAME_ONLY = 0x1000

# Vellum's C entry points and Dawn's (wgpuCreateInstance), not other names starting with wgpu.
OWNED_C_NAME = re.compile(r"vellum_|wgpu[A-Z]")

# Scalar and vector deleting destructors: a module emits its own for the vtables it has.
DELETING_DESTRUCTORS = ("??_G", "??_E")

DLL_FUNCTION_COUNT = re.compile(r"^\s*(\d+) number of functions\s*$", re.M)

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


def undecorator():
    """dbghelp's name-only undecoration; only Windows has it."""
    import ctypes

    function = ctypes.WinDLL("dbghelp").UnDecorateSymbolName
    function.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32]
    function.restype = ctypes.c_uint32
    buffer = ctypes.create_string_buffer(65536)

    def undecorate(name: str) -> str:
        if not function(name.encode(), buffer, len(buffer), UNDNAME_NAME_ONLY):
            raise RuntimeError(f"cannot undecorate {name}")
        return buffer.value.decode(errors="replace")

    return undecorate


def owned(name: str, namespaces: set[str], undecorate) -> bool:
    """True when Vellum owns the symbol: its outermost namespace, or its C prefix."""
    if not name.startswith("?"):
        return OWNED_C_NAME.match(name) is not None
    if name.startswith(DELETING_DESTRUCTORS):
        return False
    # A function-local static reads `vellum::f'::`2'::value.
    outermost, separator, _ = undecorate(name).lstrip("`").partition("::")
    return bool(separator) and outermost in namespaces


def refuse_over_budget(library: str, total: int, budget: int, reserved: int = 0) -> None:
    allowed = min(budget, EXPORT_LIMIT - reserved)
    if total > allowed:
        raise ValueError(f"{library}: {total} exports exceed the budget of {allowed}; "
                         f"a DLL holds at most {EXPORT_LIMIT}")


def check_dll(dumpbin: str, dll: str, budget: int) -> int:
    """The number of exports a linked DLL holds, refused when over the budget."""
    result = subprocess.run([dumpbin, "/NOLOGO", "/EXPORTS", dll], capture_output=True, text=True,
                            errors="replace", check=False)
    found = DLL_FUNCTION_COUNT.search(result.stdout)
    if result.returncode != 0 or not found:
        raise RuntimeError(f"dumpbin listed no export count for {dll}: {result.stdout[-400:]}{result.stderr[-400:]}")
    total = int(found.group(1))
    refuse_over_budget(Path(dll).name, total, budget)
    print(f"{Path(dll).name}: {total} exports, budget {budget}")
    return total


def render_def(library: str, functions: set[str], data: set[str], reserved: int = 0, *,
               budget: int) -> str:
    """The .def text: sorted, so the file is a pure function of the symbols.

    `reserved` export slots are held back for symbols the image exports outside
    this list (a unit image's anchor, which unit_anchor.cpp marks dllexport).
    """
    refuse_over_budget(library, len(functions | data), budget, reserved)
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
    parser.add_argument("--library")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check-dll", help="count a linked DLL's exports instead of writing a .def")
    parser.add_argument("--budget", type=int, required=True, help="the most exports this DLL may hold")
    parser.add_argument("--inputs", type=Path, help="a file naming one archive or object per line")
    parser.add_argument("--own-namespace", action="append", default=[],
                        help="export only Vellum's names, this outermost namespace among them (repeatable)")
    parser.add_argument("--report", type=Path, help="write every candidate name and whether it is exported")
    parser.add_argument("--reserve", type=int, default=0, help="export slots held for symbols outside the list")
    parser.add_argument("--c-api-prefix", default="", help="keep only this symbol prefix from --c-api-archive")
    parser.add_argument("--c-api-archive", action="append", default=[],
                        help="an archive scanned only for symbols with --c-api-prefix (repeatable)")
    parser.add_argument("archives", nargs="*")
    args = parser.parse_args(argv)
    if args.check_dll:
        check_dll(args.dumpbin, args.check_dll, args.budget)
        return 0
    if not args.library or not args.output:
        parser.error("--library and --output are required to write a .def")
    if args.inputs:
        args.archives += [line for line in args.inputs.read_text(encoding="utf-8").splitlines() if line]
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
    if args.own_namespace:
        namespaces = set(args.own_namespace)
        undecorate = undecorator()
        kept = {name for name in functions | data if owned(name, namespaces, undecorate)}
        if args.report:
            args.report.write_text("".join(f"{'keep' if name in kept else 'drop'}\t{name}\n"
                                           for name in sorted(functions | data)), encoding="utf-8")
        print(f"{args.library}: {len(kept)} of {len(functions | data)} symbols are Vellum's")
        functions &= kept
        data &= kept
        if not kept:
            raise RuntimeError(f"{args.library}: none of the symbols is in {sorted(namespaces)}")
    text = render_def(args.library, functions, data, args.reserve, budget=args.budget)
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
