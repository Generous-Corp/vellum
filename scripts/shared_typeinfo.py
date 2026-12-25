#!/usr/bin/env python3
"""The type descriptors an Intel provider shares with other Vellum versions.

    shared_typeinfo.py record LIB   add LIB's new types to the committed list

An Intel provider has to export the typeinfo of header-only classes weakly
(scripts/provider_exports.py says why), so in a process with several plug-ins
one version's descriptor stands in for another's. That is safe while both say
the same. A descriptor holds a class's name, its bases and where they sit, so
the committed list records the bases of every shared type, and a release whose
bases differ is refused.

To change the bases of a listed class, give the changed class a new name.
Editing its line would hide the difference from the check, but not from plug-ins
already released.

The list also names what older releases export weakly beside typeinfo. They
search the whole process for those names, so a later provider in that search
may not export one, weak or strong.
"""

from __future__ import annotations

import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from macho_proof import InspectionError, architectures, dyld_table

LIST = Path(__file__).resolve().parent.parent / "cmake" / "intel-shared-typeinfo.txt"
RESERVED = "reserved"
KINDS = {"17__class_type_info": "none", "20__si_class_type_info": "single",
         "21__vmi_class_type_info": "multiple"}


def run(command: list[str]) -> str:
    done = subprocess.run(command, capture_output=True, text=True, errors="replace", check=False)
    if done.returncode:
        raise InspectionError(f"{' '.join(command[:3])}: {done.stderr.strip()[:200]}")
    return done.stdout


class _Image:
    """One architecture of a library: its bytes by address, and its fixups."""

    def __init__(self, library: Path, arch: str) -> None:
        self.library = library
        with tempfile.TemporaryDirectory() as temporary:
            if len(architectures(run, library)) > 1:
                thin = Path(temporary) / "thin"
                run(["lipo", str(library), "-thin", arch, "-output", str(thin)])
                self.data = thin.read_bytes()
            else:
                self.data = library.read_bytes()
        self.segments = []
        for command in run(["otool", "-arch", arch, "-l", str(library)]).split("Load command")[1:]:
            fields = dict(re.findall(r"^ *(cmd|vmaddr|vmsize|fileoff) (\S+)", command, re.MULTILINE)[:4])
            if fields.get("cmd") == "LC_SEGMENT_64":
                self.segments.append((int(fields["vmaddr"], 16), int(fields["vmsize"], 16), int(fields["fileoff"])))
        self.fixups = {int(f[2], 16): f[4] for f in map(str.split, dyld_table(run, library, "-fixups", arch)[1:])
                       if len(f) >= 5 and f[2].startswith("0x")}

    def read(self, address: int, layout: str) -> tuple:
        for start, size, offset in self.segments:
            if start <= address < start + size:
                return struct.unpack_from(layout, self.data, offset + address - start)
        raise InspectionError(f"{self.library}: no segment holds {address:#x}")

    def pointer(self, address: int) -> str | int:
        """The symbol bound at an address, or the address it points to."""
        target = self.fixups.get(address)
        if target is None:
            raise InspectionError(f"{self.library}: no pointer at {address:#x}")
        return int(target, 16) if target.startswith("0x") else target.split("/", 1)[1]

    def type_name(self, address: int) -> str:
        """The mangled name of the type whose descriptor a pointer names."""
        target = self.pointer(address)
        if isinstance(target, str):
            return target.removeprefix("__ZTI")
        name = self.pointer(target + 8)
        if isinstance(name, str):
            return name.removeprefix("__ZTS")
        text = b""
        while (byte := self.read(name + len(text), "<c")[0]) != b"\0":
            text += byte
        return text.decode("ascii")

    def bases(self, address: int) -> str:
        kind = next((v for k, v in KINDS.items() if k in str(self.pointer(address))), None)
        if kind == "single":
            return f"single {self.type_name(address + 16)}"
        if kind == "multiple":
            flags, count = self.read(address + 16, "<II")
            return " ".join([f"multiple {flags}"] + [
                f"{self.type_name(address + 24 + 16 * i)}@{self.read(address + 32 + 16 * i, '<q')[0]}"
                for i in range(count)])
        if kind is None:
            raise InspectionError(f"{self.library}: unrecognised type descriptor at {address:#x}")
        return kind


def described(library: Path, arch: str, wanted: set[str]) -> dict[str, str]:
    """The bases each of the `wanted` typeinfo symbols records in `library`."""
    found = {f[2]: int(f[0], 16) for f in map(str.split, run(["nm", "-arch", arch, "-gU", str(library)]).splitlines())
             if len(f) == 3 and f[2] in wanted}
    image = _Image(library, arch)
    return {symbol: image.bases(address) for symbol, address in found.items()}


def read_list(path: Path) -> dict[str, str]:
    rows = [line.split(None, 1) for line in path.read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")]
    if any(len(row) != 2 for row in rows) or len({row[0] for row in rows}) != len(rows):
        raise InspectionError(f"{path}: a line is malformed or repeated")
    return dict(rows)


def problems(library: Path, arch: str, weak: list[str], exports: set[str], path: Path | None = None) -> list[str]:
    """Why sharing `weak`, all typeinfo or typeinfo names, is not safe."""
    path = path or LIST
    listed = read_list(path)
    found = []
    types = {"__ZTI" + s[5:] for s in weak}
    if new := sorted(types - listed.keys()):
        found.append(f"shares {len(new)} type(s) not in {path.name}, such as {new[0]}; check that the class must be "
                     f"public, then run `scripts/shared_typeinfo.py record {library.name}`")
    known = {s for s, what in listed.items() if what != RESERVED}
    for symbol, bases in sorted(described(library, arch, known & exports).items()):
        if bases != listed[symbol]:
            found.append(f"changes the bases of {symbol} from '{listed[symbol]}' to '{bases}', which older plug-ins "
                         "in the same process would share; give the changed class a new name")
    if taken := sorted(s for s in exports if listed.get(s) == RESERVED):
        found.append(f"exports {len(taken)} name(s) older releases look up process-wide, such as {taken[0]}")
    return found


def record(library: Path, path: Path) -> int:
    """Append the Intel types `library` shares that the list does not have."""
    weak = {f[-1] for f in map(str.split, run(["nm", "-arch", "x86_64", "-m", "-gU", str(library)]).splitlines())
            if " weak external " in " ".join(f) and f[-1].startswith("__ZTI")}
    new = described(library, "x86_64", weak - read_list(path).keys())
    with path.open("a", encoding="utf-8") as out:
        out.writelines(f"{symbol} {new[symbol]}\n" for symbol in sorted(new))
    return len(new)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "record":
        print("usage: shared_typeinfo.py record LIB", file=sys.stderr)
        return 2
    print(f"shared_typeinfo: {record(Path(argv[1]), LIST)} type(s) added to {LIST.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
