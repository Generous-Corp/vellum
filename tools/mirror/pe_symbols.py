"""Read the symbol evidence used by the Windows mirror proof."""

from __future__ import annotations

import ctypes
from functools import lru_cache
from pathlib import Path
import re
import struct
import subprocess


class WindowsSymbolError(ValueError):
    pass


# The COFF machine of each Windows SDK target.
MACHINES = {"windows-x64": 0x8664, "windows-arm64": 0xAA64}


# Windows import libraries name these functions by number only. The numbers are
# part of the DLL's published interface and the same on every architecture.
SYSTEM_ORDINALS = {
    b"oleaut32.dll": {
        2: b"SysAllocString", 3: b"SysReAllocString", 4: b"SysAllocStringLen",
        5: b"SysReAllocStringLen", 6: b"SysFreeString", 7: b"SysStringLen",
        8: b"VariantInit", 9: b"VariantClear", 10: b"VariantCopy",
        11: b"VariantCopyInd", 12: b"VariantChangeType",
        16: b"SafeArrayDestroy", 26: b"SafeArrayPutElement", 411: b"SafeArrayCreateVector",
    },
    b"comctl32.dll": {
        410: b"SetWindowSubclass", 411: b"GetWindowSubclass",
        412: b"RemoveWindowSubclass", 413: b"DefSubclassProc",
    },
    b"shell32.dll": {74: b"SHCreateStdEnumFmtEtc"},
    b"ws2_32.dll": {
        1: b"accept", 2: b"bind", 3: b"closesocket", 4: b"connect", 5: b"getpeername",
        6: b"getsockname", 7: b"getsockopt", 9: b"htons", 10: b"ioctlsocket", 13: b"listen",
        15: b"ntohs", 16: b"recv", 17: b"recvfrom", 18: b"select", 19: b"send", 20: b"sendto",
        21: b"setsockopt", 22: b"shutdown", 23: b"socket", 57: b"gethostname",
        111: b"WSAGetLastError", 112: b"WSASetLastError", 115: b"WSAStartup", 116: b"WSACleanup",
        151: b"__WSAFDIsSet",
    },
}


class PEImage:
    """The named exports, forwarders, and ordinary and delay imports of a PE32+ image."""

    def __init__(self, data: bytes, target: str = "windows-x64"):
        self.data = data
        if len(data) < 64 or data[:2] != b"MZ":
            raise WindowsSymbolError("missing DOS header")
        pe, = self.unpack("<I", 60)
        if data[pe:pe + 4] != b"PE\0\0":
            raise WindowsSymbolError("missing PE header")
        machine, count, _, _, _, size, flags = self.unpack("<HHIIIHH", pe + 4)
        optional = pe + 24
        magic, = self.unpack("<H", optional)
        if machine != MACHINES[target] or magic != 0x20B or size < 112:
            raise WindowsSymbolError(f"expected a {target} PE32+ image")
        self.dll = bool(flags & 0x2000)
        directories, = self.unpack("<I", optional + 108)
        if directories > (size - 112) // 8:
            raise WindowsSymbolError("truncated PE data directories")
        self.directories = [self.unpack("<II", optional + 112 + i * 8) for i in range(directories)]
        self.sections = []
        for i in range(count):
            section = optional + size + 40 * i
            virtual_size, rva, raw_size, start = self.unpack("<IIII", section + 8)
            if raw_size and (start == 0 or start + raw_size > len(data)):
                raise WindowsSymbolError("truncated PE section")
            if raw_size:
                self.sections.append((rva, start, min(virtual_size or raw_size, raw_size)))
        self.exports, self.forwarders = self.read_exports()
        self.imports = self.read_imports(1) | self.read_imports(13)
        # MSVC leaves type descriptors in the image even when the linker
        # strips the COFF symbol table and the DLL does not export RTTI.
        self.type_descriptors = {
            b"??_R0" + name + b"@8"
            for _, start, size in self.sections
            for name in re.findall(rb"\.([?]A[UVW][!-~]+?@@)\x00", data[start:start + size])
        }

    def unpack(self, fmt: str, offset: int) -> tuple:
        if offset < 0 or offset + struct.calcsize(fmt) > len(self.data):
            raise WindowsSymbolError("truncated PE structure")
        return struct.unpack_from(fmt, self.data, offset)

    def locate(self, rva: int, length: int) -> tuple[int, int]:
        for address, start, size in self.sections:
            relative = rva - address
            if 0 <= relative < size and relative + length <= size:
                return start + relative, start + size
        raise WindowsSymbolError(f"PE RVA {rva:#x} does not map to file data")

    def at(self, fmt: str, rva: int) -> tuple:
        offset, _ = self.locate(rva, struct.calcsize(fmt))
        return self.unpack(fmt, offset)

    def string(self, rva: int, limit: int | None = None) -> bytes:
        start, end = self.locate(rva, 1)
        if limit is not None:
            end = min(end, start + limit)
        stop = self.data.find(b"\0", start, end)
        result = self.data[start:stop] if stop >= 0 else b""
        if not result or not all(32 <= byte < 127 for byte in result):
            raise WindowsSymbolError(f"invalid PE name at RVA {rva:#x}")
        return result

    def directory(self, index: int) -> tuple[int, int]:
        rva, size = self.directories[index] if index < len(self.directories) else (0, 0)
        if rva or size:
            if not rva or not size:
                raise WindowsSymbolError("incomplete PE data directory")
            self.locate(rva, size)
        return rva, size

    def read_exports(self) -> tuple[dict[int, set[bytes]], dict[int, tuple[bytes, bytes | int]]]:
        rva, size = self.directory(0)
        if not rva:
            return {}, {}
        if size < 40:
            raise WindowsSymbolError("truncated PE export directory")
        base, count, names, addresses, pointers, ordinals = self.at("<6I", rva + 16)
        functions, labels = {}, {}
        if count:
            self.locate(addresses, count * 4)
        if names:
            self.locate(pointers, names * 4)
            self.locate(ordinals, names * 2)
        for index in range(count):
            address, = self.at("<I", addresses + index * 4)
            if address:
                functions[base + index] = address
        for index in range(names):
            ordinal, = self.at("<H", ordinals + index * 2)
            pointer, = self.at("<I", pointers + index * 4)
            if base + ordinal not in functions:
                raise WindowsSymbolError("PE export name has no export address")
            labels.setdefault(base + ordinal, set()).add(self.string(pointer))
        forwarded = {}
        for ordinal, address in functions.items():
            if rva <= address < rva + size:
                dll, dot, target = self.string(address, rva + size - address).rpartition(b".")
                if not dll or not dot or not target or (target.startswith(b"#") and not target[1:].isdigit()):
                    raise WindowsSymbolError("invalid PE forwarded export")
                forwarded[ordinal] = (dll.lower().removesuffix(b".dll") + b".dll",
                                      int(target[1:]) if target.startswith(b"#") else target)
            if ordinal not in labels:
                raise WindowsSymbolError("PE exports a symbol without a name")
        return labels, forwarded

    def read_imports(self, index: int) -> set[tuple[bytes, bytes | int]]:
        rva, size = self.directory(index)
        if not rva:
            return set()
        delay = index == 13
        fmt = "<8I" if delay else "<5I"
        step = struct.calcsize(fmt)
        imports = set()
        for offset in range(0, size - step + 1, step):
            fields = self.at(fmt, rva + offset)
            if not any(fields):
                return imports
            if delay:
                attrs, name, _, iat, lookup, *_ = fields
                if attrs != 1:
                    raise WindowsSymbolError("delay imports must use RVAs")
            else:
                lookup, _, _, name, iat = fields
            library = self.string(name).lower()
            if not (lookup or iat):
                raise WindowsSymbolError("PE import descriptor has no thunk table")
            table = lookup or iat
            while True:
                value, = self.at("<Q", table)
                if not value:
                    break
                ordinal = 1 << 63
                if value & ordinal:
                    if value & 0x7fff_ffff_ffff_0000:
                        raise WindowsSymbolError("ordinal import thunk has nonzero reserved bits")
                    target = value & 0xffff
                else:
                    target = self.string(value + 2)
                imports.add((library, target))
                table += 8
        raise WindowsSymbolError("PE import directory has no terminator")

    @property
    def definitions(self) -> set[bytes]:
        return {name for ordinal, names in self.exports.items() if ordinal not in self.forwarders
                for name in names}

    def references(self, images: dict[bytes, PEImage]) -> set[bytes]:
        names = set()
        unresolved = []
        for library, target in self.imports | set(self.forwarders.values()):
            if isinstance(target, bytes):
                names.add(target)
                continue
            if library in images:
                resolved = images[library].exports.get(target)
            else:
                name = SYSTEM_ORDINALS.get(library, {}).get(target)
                resolved = {name} if name else None
            if not resolved:
                unresolved.append((library, target))
            else:
                names.update(resolved)
        if unresolved:
            details = ", ".join(
                f"ordinal {ordinal} in {library.decode('ascii')}"
                for library, ordinal in sorted(unresolved))
            raise WindowsSymbolError(f"unresolved ordinals: {details}")
        return names


def _sdk_ordinal_names(path: Path, library: bytes, machine: int) -> dict[int, set[bytes]]:
    """Read ordinal imports from the short COFF objects in an SDK archive."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise WindowsSymbolError(f"cannot read SDK import library {path}: {error}") from error
    if not data.startswith(b"!<arch>\n"):
        raise WindowsSymbolError(f"invalid SDK import library archive: {path}")

    names: dict[int, set[bytes]] = {}
    offset = 8
    while offset < len(data):
        header = data[offset:offset + 60]
        size_field = header[48:58].rstrip(b" ")
        if header[58:] != b"`\n" or not size_field.isdigit():
            raise WindowsSymbolError(f"invalid SDK archive member header in {path} at {offset}")
        size = int(size_field)
        start = offset + 60
        offset = start + size + size % 2
        if offset > len(data):
            raise WindowsSymbolError(f"truncated SDK archive member in {path} at {start}")
        if header[:16].rstrip(b" ") in (b"/", b"//"):
            continue
        member = data[start:start + size]
        if not member.startswith(b"\0\0\xff\xff\0\0"):
            continue
        if len(member) < 20:
            raise WindowsSymbolError(f"truncated SDK short import header in {path} at {start}")

        member_machine, _, payload_size, ordinal, flags = struct.unpack_from("<HIIHH", member, 6)
        # ARM64 SDK archives also contain ARM64EC records for the same exports.
        # A named import stores a hint in the ordinal field.
        if member_machine != machine or flags >> 2 != 0:
            continue
        fields = member[20:].split(b"\0")
        if (flags == 3 or payload_size != len(member) - 20
                or len(fields) != 3 or not all(fields[:2]) or fields[2]):
            raise WindowsSymbolError(f"invalid SDK ordinal import in {path} at {start}")
        symbol, dll, _ = fields
        if dll.lower() == library:
            names.setdefault(ordinal, set()).add(symbol)
    return names


def validate_system_ordinals(libraries: dict[bytes, Path], target: str) -> None:
    """Verify the ordinal-to-symbol mapping against the target Windows SDK."""
    missing = []
    for library, ordinals in sorted(SYSTEM_ORDINALS.items()):
        path = libraries.get(library)
        if path is None:
            missing.append(f"{library.decode('ascii')}: import library path missing")
            continue
        names = _sdk_ordinal_names(path, library, MACHINES[target])
        missing.extend(
            f"{library.decode('ascii')} ordinal {ordinal} ({name.decode('ascii')})"
            for ordinal, name in sorted(ordinals.items())
            if names.get(ordinal) != {name}
        )
    if missing:
        raise WindowsSymbolError("SDK ordinal imports missing or mismatched: " + ", ".join(missing))


# These DbgHelp flags remove MSVC access, return type and calling convention
# annotations so the same checks can read an MSVC or Itanium qualified name.
_UNDNAME_FLAGS = 0x0002 | 0x0004 | 0x0008 | 0x0010 | 0x0080 | 0x0100 | 0x0200


@lru_cache(maxsize=1)
def undecorator():
    try:
        function = ctypes.WinDLL("dbghelp.dll", winmode=0x00000800).UnDecorateSymbolName
    except (AttributeError, OSError) as error:
        raise WindowsSymbolError("DbgHelp UnDecorateSymbolName is required") from error
    function.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint, ctypes.c_uint]
    function.restype = ctypes.c_uint
    return function


def undecorate(name: bytes) -> str:
    buffer = ctypes.create_string_buffer(65536)
    if undecorator()(name, buffer, len(buffer), _UNDNAME_FLAGS):
        return buffer.value.decode("ascii")
    return name.decode("ascii")


def normalize(name: str) -> str:
    name = re.sub(r"\b(?:class|struct|enum|union) ", "", name)
    name = name.replace("(void)", "()")
    name = re.sub(r"\s+([&*])", r"\1", name)
    name = re.sub(r",\s*", ", ", name)
    special = re.fullmatch(r"(.+?)(?:::)?`(vftable|vbtable|RTTI [^']+)'(?:.*)", name)
    if special:
        return f"typeinfo for {special[1].rstrip(': ')}"
    return name


def demangle(names: set[bytes], roots: tuple[str, ...]) -> dict[bytes, str]:
    control = b"?probe@MirrorProof@@YAXXZ"
    if normalize(undecorate(control)) != "MirrorProof::probe()":
        raise WindowsSymbolError("DbgHelp did not demangle the MSVC control symbol")
    result = {}
    for raw in sorted(names):
        name = raw.removeprefix(b"__imp_")
        text = name.decode("ascii")
        if name.startswith(b"?"):
            decoded = undecorate(name)
            if decoded == text and any(f"@{root}@" in text for root in roots):
                raise WindowsSymbolError(f"cannot undecorate mirror symbol {text}")
            text = normalize(decoded)
        result[raw] = text
    return result


_COFF_SYMBOL = re.compile(
    r"^\s*[0-9A-F]+\s+[0-9A-F]+\s+SECT(?P<section>[0-9A-F]+)\s+.*?"
    r"\b(?P<storage>External|Static)\s+\|\s+(?P<name>\S+)", re.M)
# A natively built floor must retain the distinction between an out-of-line
# definition and an inline COMDAT. Build the floor archive with /Gy-.
_COMDAT = re.compile(r"^\s*Section length .*?\bselection\s+(\d+)\b", re.I)


def coff_definitions(listing: str) -> tuple[set[bytes], set[bytes]]:
    defined, strong = set(), set()
    weak_sections: set[str] = set()
    member_symbols: list[tuple[str, bytes, str]] = []

    def flush():
        for section, name, storage in member_symbols:
            defined.add(name)
            if storage == "External" and section not in weak_sections:
                strong.add(name)
        member_symbols.clear()
        weak_sections.clear()

    section = None
    for line in listing.splitlines():
        if line.strip() == "COFF SYMBOL TABLE":
            flush()
        match = _COFF_SYMBOL.match(line)
        if match:
            section = match["section"]
            if match["name"].startswith("?"):
                member_symbols.append((section, match["name"].encode("ascii"), match["storage"]))
        elif section is not None and (selection := _COMDAT.match(line)):
            policy = int(selection[1])
            if policy > 7:
                raise WindowsSymbolError(f"unknown COFF COMDAT selection {policy}")
            if policy > 1:
                weak_sections.add(section)
            section = None
    flush()
    return defined, strong


def coff_symbols(path: Path, dumpbin: str) -> tuple[set[bytes], set[bytes]]:
    result = subprocess.run([dumpbin, "/NOLOGO", "/SYMBOLS", str(path)],
                            capture_output=True, text=True, errors="replace", check=False)
    if result.returncode or "COFF SYMBOL TABLE" not in result.stdout:
        raise WindowsSymbolError(f"dumpbin found no COFF symbol table in {path}: "
                                 f"{result.stderr.strip()} {result.stdout[-400:].strip()}")
    return coff_definitions(result.stdout)
