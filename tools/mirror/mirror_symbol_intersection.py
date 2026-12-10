#!/usr/bin/env python3
"""Measure the defined-symbol intersection of renamed mirror archives and native ones.

Reads every symbol each archive DEFINES (external, private external and local:
`nm -U -P`, with `nm -m` counting the private externs separately),
demangles it (`c++filt`), respells the mirror's root namespace through the
rename (`OLD::` -> `NEW::`), and reports the names both sides would define
under the shared namespaces.

A zero intersection proves nothing unless both sides are seen, so the run fails
(exit 3) when either side has no symbol under `--namespace`, and `--plant`
copies one mirror name into the native set to show the intersection becomes
non-zero.

  mirror_symbol_intersection.py --old pulp --new vellum --namespace vellum::runtime \\
      --mirror libpulp-runtime.a ... --native libvellum-runtime.a ...

Objective-C classes come from class metadata (`otool -oV`, the
`__objc_classlist` names), not from symbol names, because a class is one per
process whatever its symbols' visibility. `--expect-objc-classes N` is the
control that the reader sees them: on a pre-rename mirror build it must report
all N declared classes.

When the mirror's units are linked into one image with other code (the macOS
provider), `--mirror-image IMAGE --mirror-map MAP` takes the mirror side from
that image instead: the symbols it exports whose definition the link map
attributes to a mirror archive (`--mirror-inputs`, a regex over the map's
input-file lines). Exported is the measure there because an unexported copy is
private to the image and cannot meet a native definition at run time; native
code linked into the same image is not mirror code and is left out.

Exit: 0 no intersection, 1 intersection found or the class control failed,
3 a side is blind.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from macho_proof import (InspectionError, MAP_RECORD, architectures, export_rows,
                         map_header, maps_by_arch, match_map)

DEFINED = set("TtDdBbSsCcGgRrVvWwIiUu") - set("Uu")


def run(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True, errors="replace")
    if result.returncode:
        raise InspectionError(f"{' '.join(command)} failed: {result.stderr.strip()[:400]}")
    return result.stdout


def arch_flag(arch: str | None) -> list[str]:
    return ["-arch", arch] if arch else []


def defined_symbols(archive: str, arch: str | None = None) -> set[str]:
    out = run(["nm", *arch_flag(arch), "-U", "-P", archive])
    names = set()
    for line in out.splitlines():
        fields = line.split()
        if len(fields) >= 2 and len(fields[1]) == 1 and fields[1] in DEFINED:
            names.add(fields[0])
    return names


def private_externs(archive: str, arch: str | None = None) -> int:
    out = run(["nm", *arch_flag(arch), "-m", archive])
    return sum(1 for line in out.splitlines() if "private external" in line and "(undefined)" not in line)


# An `__objc_classlist` entry: "<address> <target> _OBJC_CLASS_$_<Name>". The
# class's own `name` line is not used: its label carries a per-object suffix
# (`l_OBJC_CLASS_NAME_.60`) that a fixed pattern silently misses.
OBJC_CLASS_NAME = re.compile(r"^[0-9a-f]+\s+0x[0-9a-f]+\s+_OBJC_CLASS_\$_(\S+)$")


def objc_classes(archive: str, arch: str | None = None) -> set[str]:
    """Class names from `otool -oV`'s `__objc_classlist` metadata (metaclasses share the name)."""
    out = run(["otool", *arch_flag(arch), "-oV", archive])
    names = set()
    in_classlist = False
    for line in out.splitlines():
        if line.startswith("Contents of"):
            in_classlist = "__objc_classlist" in line
        elif in_classlist:
            m = OBJC_CLASS_NAME.match(line)
            if m:
                names.add(m.group(1))
    return names


MAP_OBJECT = re.compile(r"^\[ *(\d+)\] (\S.*)$")
MAP_SECTION = re.compile(r"^0x[0-9A-Fa-f]+\t0x[0-9A-Fa-f]+\t\S+\t\S+$")


def map_output(link_map: str) -> str:
    """The image a link map was written for: its "# Path:" line, which ld
    writes relative or absolute depending on how the link named its output."""
    with open(link_map, "rb") as handle:
        first = handle.readline().decode("utf-8", errors="replace").rstrip("\n")
    if not first.startswith("# Path: "):
        raise SystemExit(f"error: {link_map} is not a linker map")
    return first[len("# Path: "):].strip()


def find_link_map(image: str, directory: str) -> str:
    """The one link map in `directory` written for `image`, matched by file
    name. None or more than one is an error, never a skipped measurement."""
    name = Path(image).name
    found = [str(path) for path in sorted(Path(directory).glob("vellum-skia-dawn-provider*.map"))
             if Path(map_output(str(path))).name == name]
    if len(found) != 1:
        raise SystemExit(f"error: expected one link map of {name} in {directory}, found {found}")
    return found[0]


def read_map(link_map: str, arch: str) -> tuple[str, dict[int, str], list[tuple[int, str, int]]]:
    """Output path, indexed inputs and kept symbols from one ld -map file.
    Every input-file, section and symbol record must parse, each symbol must
    name a listed input, and the map must end with a newline: a malformed or
    truncated map is an error, not a smaller measurement."""
    text = Path(link_map).read_bytes().decode("utf-8", errors="replace")
    if not text.endswith("\n"):
        raise SystemExit(f"error: {link_map} is truncated")
    lines = text[:-1].split("\n")
    output, found = map_header(link_map, lines[0], lines[1] if len(lines) > 1 else "")
    if found != arch:
        raise InspectionError(f"{link_map}: expected {arch}, found {found}")
    objects: dict[int, str] = {}
    kept: list[tuple[int, str, int]] = []
    section = None
    for number, line in enumerate(lines, 1):
        if line in ("# Object files:", "# Sections:", "# Symbols:", "# Dead Stripped Symbols:"):
            section = line
            continue
        if not line or line.startswith("#"):
            continue
        if section == "# Object files:":
            m = MAP_OBJECT.match(line)
            if not m or int(m.group(1)) in objects:
                raise SystemExit(f"error: {link_map}:{number}: malformed input-file record")
            objects[int(m.group(1))] = m.group(2)
        elif section == "# Sections:":
            if not MAP_SECTION.match(line):
                raise SystemExit(f"error: {link_map}:{number}: malformed section record")
        elif section in ("# Symbols:", "# Dead Stripped Symbols:"):
            m = MAP_RECORD.match(line)
            if not m or m.group(1).startswith("<<dead>>") != (section == "# Dead Stripped Symbols:") \
                    or int(m.group(2)) not in objects:
                raise SystemExit(f"error: {link_map}:{number}: malformed symbol record")
            if section == "# Symbols:":
                kept.append((int(m.group(2)), m.group(3), int(m.group(1), 16)))
        else:
            raise SystemExit(f"error: {link_map}:{number}: record outside any section")
    if not objects or not kept:
        raise SystemExit(f"error: {link_map} lists no inputs or no symbols")
    return output, objects, kept


def image_mirror_symbols(image: str, link_map: str, inputs: str, arch: str, universal: bool) -> set[str]:
    """The symbols `image` exports whose kept definition in `link_map` comes
    from an input file matching `inputs`. The map must be the image's own."""
    output, objects, kept = read_map(link_map, arch)
    exports = {name: offset for name, offset, _ in export_rows(run, image, arch) if offset is not None}
    locations: dict[str, set[int]] = {}
    for _, name, offset in kept:
        locations.setdefault(name, set()).add(offset)
    match_map(link_map, output, image, arch, universal, exports, locations)
    pattern = re.compile(inputs)
    mirror_inputs = {index for index, path in objects.items() if pattern.search(path)}
    if not mirror_inputs:
        raise SystemExit(f"error: no input of {link_map} matches {inputs!r}; the measurement is blind")
    return {name for index, name, offset in kept if index in mirror_inputs and exports.get(name) == offset}


def demangle(names: set[str]) -> set[str]:
    if not names:
        return set()
    ordered = sorted(names)
    result = subprocess.run(["c++filt", "-_"], input="\n".join(ordered), capture_output=True, text=True,
                            errors="replace")
    # A failed demangle must not shrink the set: the colliding names could be
    # the ones lost while healthy inputs keep both sides non-empty.
    if result.returncode:
        raise InspectionError(f"c++filt failed: {result.stderr.strip()[:400]}")
    demangled = result.stdout.splitlines()
    if len(demangled) != len(ordered):
        raise InspectionError(f"c++filt returned {len(demangled)} names for {len(ordered)} symbols")
    return set(demangled)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--old", required=True)
    parser.add_argument("--new", required=True)
    parser.add_argument("--namespace", action="append", required=True,
                        help="a shared namespace to compare, spelled with --new (repeatable)")
    parser.add_argument("--mirror", nargs="+", default=[])
    parser.add_argument("--mirror-image", help="one image holding the mirror's units with other code")
    parser.add_argument("--mirror-map", action="append", help="that image's link map (one per architecture)")
    parser.add_argument("--mirror-map-dir",
                        help="or a directory holding it: the one map written for the image is used "
                             "(one map only, so a universal image needs one --mirror-map per architecture)")
    parser.add_argument("--mirror-inputs", default=r"(^|/)libpulp-[^/]*\.a\(",
                        help="regex over the map's input files that marks mirror code")
    parser.add_argument("--native", nargs="+", required=True)
    parser.add_argument("--plant", action="store_true", help="control: plant one mirror name into the native set")
    parser.add_argument("--old-class-prefix", help="Objective-C class prefix before the rename (e.g. Pulp)")
    parser.add_argument("--new-class-prefix", help="and after it (e.g. VellumMirror)")
    parser.add_argument("--list-unrenamed-c", action="store_true",
                        help="also list the external C symbols the mirror archives define: the rename does not touch "
                             "them, so they collide with Pulp's copies in one image (MED-7)")
    parser.add_argument("--expect-objc-classes", type=int,
                        help="control: the mirror archives must define exactly this many Objective-C classes")
    args = parser.parse_args()
    if bool(args.mirror_image) != bool(args.mirror_map or args.mirror_map_dir) or not (args.mirror or args.mirror_image):
        parser.error("give --mirror archives, or --mirror-image with --mirror-map or --mirror-map-dir")
    try:
        if not args.mirror_image:
            return compare(args, None)
        archs = architectures(run, args.mirror_image)
        maps = args.mirror_map or [find_link_map(args.mirror_image, args.mirror_map_dir)]
        by_arch = maps_by_arch(maps, archs)
        results = [compare(args, arch, by_arch[arch], len(archs) > 1) for arch in archs]
        return max(results)
    except (InspectionError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 3


def compare(args, arch, link_map=None, universal=False) -> int:
    old = re.compile(rf"(?<![\w]){re.escape(args.old)}::")
    under = re.compile("|".join(rf"(?<![\w]){re.escape(ns)}::" for ns in args.namespace))
    mirror = {old.sub(f"{args.new}::", s) for a in args.mirror for s in demangle(defined_symbols(a, arch))}
    if args.mirror_image:
        mirror |= {old.sub(f"{args.new}::", s) for s in demangle(
            image_mirror_symbols(args.mirror_image, link_map, args.mirror_inputs, arch, universal))}
    native = {s for a in args.native for s in demangle(defined_symbols(a, arch))}
    mirror = {s for s in mirror if under.search(s)}
    native = {s for s in native if under.search(s)}
    if args.plant and mirror:
        native.add(sorted(mirror)[0])
    shared = sorted(mirror & native)
    mirror_classes = {c for a in args.mirror + ([args.mirror_image] if args.mirror_image else [])
                      for c in objc_classes(a, arch)}
    native_classes = {c for a in args.native for c in objc_classes(a, arch)}
    if args.old_class_prefix and args.new_class_prefix:
        respelled = {args.new_class_prefix + c[len(args.old_class_prefix):] if c.startswith(args.old_class_prefix)
                     else c for c in mirror_classes}
    else:
        respelled = mirror_classes
    shared_classes = sorted(respelled & native_classes)
    report = {"namespaces": args.namespace, "mirror_defined": len(mirror), "native_defined": len(native),
              "intersection": len(shared), "examples": shared[:20], "planted": args.plant,
              "private_externs": {"mirror": sum(private_externs(a, arch) for a in args.mirror
                                                + ([args.mirror_image] if args.mirror_image else [])),
                                  "native": sum(private_externs(a, arch) for a in args.native)},
              "objc_classes": {"mirror": sorted(mirror_classes), "native": sorted(native_classes),
                               "shared_after_rename": shared_classes}}
    if arch:
        report["architecture"] = arch
    if args.list_unrenamed_c:
        c_symbols = set()
        for archive in args.mirror:
            out = run(["nm", *arch_flag(arch), "-gU", "-P", archive])
            for line in out.splitlines():
                fields = line.split()
                if len(fields) >= 2 and len(fields[1]) == 1 and fields[1] in DEFINED:
                    name = fields[0]
                    if not name.startswith(("__Z", "_OBJC_", "__OBJC_", "_objc_", "l_", "L")) and ":" not in name:
                        c_symbols.add(name)
        report["unrenamed_c_symbols"] = {"count": len(c_symbols), "names": sorted(c_symbols)}
    print(json.dumps(report, indent=2))
    if not mirror or not native:
        print("error: a side defines nothing under the namespaces; the measurement is blind", file=sys.stderr)
        return 3
    if args.expect_objc_classes is not None and len(mirror_classes) != args.expect_objc_classes:
        print(f"error: the mirror archives define {len(mirror_classes)} Objective-C classes, "
              f"expected {args.expect_objc_classes}", file=sys.stderr)
        return 1
    return 1 if shared or shared_classes else 0


if __name__ == "__main__":
    sys.exit(main())
