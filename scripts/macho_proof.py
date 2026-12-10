"""Architecture and link-map identity checks for Mach-O proofs."""

import re
from pathlib import Path

ARCHITECTURES = {"arm64", "x86_64"}
DYLD_HEADER = re.compile(r"^\S.* \[([^\]]+)\]:$")
MAP_RECORD = re.compile(r"^(0x[0-9A-Fa-f]+|<<dead>> ?)\t0x[0-9A-Fa-f]+\t\[ *(\d+)\] (\S.*)$")
EXPORT_ROW = re.compile(r"^\s+(0x[0-9A-Fa-f]+)\s+(\S+)(?:\s+\[[^\]]*\])*$")
# Clang links each slice of a universal image to a temporary
# <stem>-<arch>[-<random>].out before lipo combines them.
SLICE_OUTPUT = re.compile(r"^(?P<stem>.+)-(?P<arch>arm64|x86_64)(?:-[A-Za-z0-9]+)?\.out$")
REEXPORT_ROW = re.compile(r"^\s+\[re-export\]\s+(\S+).*$")


class InspectionError(Exception):
    """A proof input could not be read or did not match the image."""


def architectures(run, image):
    found = run(["xcrun", "lipo", "-archs", str(image)]).split()
    if not found or set(found) - ARCHITECTURES or len(found) != len(set(found)):
        raise InspectionError(f"{image}: unexpected architectures {found}")
    return found


def dyld_table(run, image, option, arch):
    lines = [line for line in run(["xcrun", "dyld_info", "-arch", arch, option, str(image)])
             .splitlines() if line.strip()]
    header = DYLD_HEADER.fullmatch(lines[0]) if lines else None
    if not header or header[1] != arch:
        found = header[1] if header else "no architecture header"
        raise InspectionError(f"{image}: {option} expected {arch}, found {found}")
    if len(lines) < 2 or lines[1].strip() != f"{option}:" or any(map(DYLD_HEADER.fullmatch, lines[2:])):
        raise InspectionError(f"{image}: expected one {arch} {option} table")
    return lines[2:]


def export_rows(run, image, arch):
    lines = dyld_table(run, image, "-exports", arch)
    if not lines or lines[0].split() != ["offset", "symbol"]:
        raise InspectionError(f"{image}: missing {arch} export column header")
    for line in lines[1:]:
        match = EXPORT_ROW.fullmatch(line)
        if match:
            yield match[2], int(match[1], 16), line.split()[2:]
        elif match := REEXPORT_ROW.fullmatch(line):
            yield match[1], None, []
        else:
            raise InspectionError(f"{image}: unrecognised {arch} export row: {line.strip()[:200]}")


def map_header(path, path_line, arch_line):
    if not path_line.startswith("# Path: ") or not path_line[8:].strip():
        raise InspectionError(f"{path}: not a linker map (no # Path: line)")
    arch = arch_line.removeprefix("# Arch: ")
    if not arch_line.startswith("# Arch: ") or arch not in ARCHITECTURES:
        raise InspectionError(f"{path}: unknown link map architecture ({arch_line})")
    return path_line[8:].strip(), arch


def slice_output(output):
    """(directory, stem, arch) of a universal link's temporary slice output."""
    match = SLICE_OUTPUT.fullmatch(Path(output).name)
    if not match:
        raise InspectionError(f"{output}: not a temporary slice output of a universal link")
    return str(Path(output).parent), match["stem"], match["arch"]


def maps_by_arch(paths, expected):
    found = {}
    outputs = {}
    for path in paths:
        with Path(path).open("rb") as handle:
            lines = [handle.readline().decode("utf-8", errors="replace").rstrip("\n") for _ in range(2)]
        output, arch = map_header(path, *lines)
        if arch in found:
            raise InspectionError(f"{path}: duplicate {arch} link map")
        found[arch] = path
        outputs[arch] = output
    if set(found) != set(expected):
        raise InspectionError(f"link maps: expected {sorted(expected)}, found {sorted(found)}")
    if len(found) > 1:
        # cmake/VellumSkiaDawn.cmake names each slice's map after the provider
        # target and the slice; another image's map does not carry that name.
        for arch, path in found.items():
            if not re.fullmatch(rf"vellum-skia-dawn-provider.*-{arch}\.map", Path(path).name):
                raise InspectionError(f"{path}: not the provider's {arch} link map (expected "
                                      f"vellum-skia-dawn-provider*-{arch}.map)")
        # The slice maps must come from one link: each names its own slice's
        # temporary output, and those share a directory and stem. Maps of
        # different images that happen to export the same names do not.
        identities = {}
        for arch, output in outputs.items():
            directory, stem, named = slice_output(output)
            if named != arch:
                raise InspectionError(f"{found[arch]}: {arch} map names the {named} slice output {output}")
            identities[arch] = (directory, stem)
        if len(set(identities.values())) != 1:
            raise InspectionError("link maps: the slices were not written by one link: "
                                  + ", ".join(f"{arch} {outputs[arch]}" for arch in sorted(outputs)))
    return found


def match_map(path, output, image, arch, universal, exports, kept):
    # Clang links universal slices to temporary *-<arch>.out files before lipo.
    named = SLICE_OUTPUT.fullmatch(Path(output).name)
    if Path(output).name != Path(image).name and not (universal and named and named["arch"] == arch):
        raise InspectionError(f"{path}: map of {Path(output).name}, not of {Path(image).name}")
    if universal and named and named["stem"] != Path(image).stem:
        # The slice output is named after the image being linked (its exact
        # stem, plus the per-slice suffix), so a self-consistent pair of slice
        # maps from another image names another stem even when its exports and
        # offsets happen to agree.
        raise InspectionError(f"{path}: map of the {named['stem']} link, not of {Path(image).name}")
    if not exports:
        raise InspectionError(f"{image}: {arch} exports nothing")
    stray = sorted(symbol for symbol, offset in exports.items() if offset not in kept.get(symbol, ()))
    if stray:
        raise InspectionError(f"{path}: does not match {Path(image).name} ({arch}): {len(stray)} export(s) "
                              f"absent or at another address, e.g. {stray[0]}")
