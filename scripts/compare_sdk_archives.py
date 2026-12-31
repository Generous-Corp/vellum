#!/usr/bin/env python3
"""Name every difference between two SDK archives that should be identical.

The SDK release job builds the archive twice and requires byte equality. When
the two differ, this prints where: the gzip header, the member order, and each
member whose tar header or content differs. It always exits 1 when it finds a
difference, and says so explicitly when the archives differ only in bytes it
cannot attribute (for example the deflate stream itself).
"""

from __future__ import annotations

import gzip
import hashlib
import struct
import sys
import tarfile
import zipfile
import zlib
from pathlib import Path

# Every tar header field a reproducible build must pin, plus the content digest.
MEMBER_FIELDS = ("type", "mode", "uid", "gid", "uname", "gname", "mtime", "size", "linkname")
MAX_ZIP_MEMBERS = 256
MAX_ZIP_MEMBER_SIZE = 512 * 1024 * 1024


def member_rows(path: Path) -> list[tuple[str, dict[str, object]]]:
    rows = []
    with tarfile.open(path) as handle:
        for member in handle.getmembers():
            row: dict[str, object] = {field: getattr(member, field) for field in MEMBER_FIELDS}
            if member.isfile():
                stream = handle.extractfile(member)
                row["sha256"] = hashlib.sha256(stream.read() if stream else b"").hexdigest()
            rows.append((member.name, row))
    return rows


def gzip_header(path: Path) -> dict[str, object]:
    data = path.read_bytes()[:10]
    if len(data) < 10 or data[:2] != b"\x1f\x8b":
        return {"magic": data[:2].hex()}
    return {
        "method": data[2],
        "flags": data[3],
        "mtime": int.from_bytes(data[4:8], "little"),
        "xfl": data[8],
        "os": data[9],
    }


def _macho_location(data: bytes, offset: int) -> str:
    """Name the first changed Mach-O load command or section, if present."""
    if len(data) < 32 or data[:4] != b"\xcf\xfa\xed\xfe":
        return "Mach-O byte"
    command_count, command_bytes = struct.unpack_from("<II", data, 16)
    command_end = min(len(data), 32 + command_bytes)
    cursor = 32
    for index in range(command_count):
        if cursor + 8 > command_end:
            break
        command, size = struct.unpack_from("<II", data, cursor)
        if size < 8 or cursor + size > command_end:
            break
        if cursor <= offset < cursor + size:
            return f"load command {index} (0x{command:x}) at offset {cursor}"
        if command == 0x19 and size >= 72:
            segment = data[cursor + 8:cursor + 24].split(b"\0", 1)[0].decode("ascii", "replace")
            section_cursor = cursor + 72
            for section in range(struct.unpack_from("<I", data, cursor + 64)[0]):
                if section_cursor + 80 > cursor + size:
                    break
                name = data[section_cursor:section_cursor + 16].split(b"\0", 1)[0].decode("ascii", "replace")
                section_offset = struct.unpack_from("<I", data, section_cursor + 48)[0]
                section_size = struct.unpack_from("<Q", data, section_cursor + 40)[0]
                if section_offset <= offset < section_offset + section_size:
                    return f"section {segment},{name} at offset {section_offset}"
                section_cursor += 80
        cursor += size
    return "Mach-O byte"


def _hex_excerpt(data: bytes, offset: int) -> str:
    start = max(0, offset - 8)
    return f"{start}: {data[start:start + 16].hex()}"


def _zip_rows(path: Path) -> dict[str, bytes | None]:
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_MEMBERS:
            raise ValueError("ZIP has too many members")
        rows: dict[str, bytes | None] = {}
        for info in infos:
            name = info.filename
            parts = name.rstrip("/").split("/")
            if (not name or name.startswith(("/", "\\")) or "\\" in name
                    or any(part in ("", ".", "..") for part in parts)):
                raise ValueError(f"unsafe ZIP member {name!r}")
            if info.external_attr >> 16 & 0o170000 == 0o120000:
                raise ValueError(f"ZIP contains symlink {name!r}")
            if info.file_size > MAX_ZIP_MEMBER_SIZE:
                raise ValueError(f"ZIP member is too large {name!r}")
            if name in rows:
                raise ValueError(f"ZIP contains duplicate member {name!r}")
            rows[name] = None if info.is_dir() else archive.read(info)
        return rows


def zip_differences(first: Path, second: Path) -> list[str]:
    try:
        rows_a, rows_b = _zip_rows(first), _zip_rows(second)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        return [f"cannot read both provider dSYM ZIPs: {error}"]
    found: list[str] = []
    for name in sorted(set(rows_a) | set(rows_b)):
        if name not in rows_a or name not in rows_b:
            found.append(f"{name}: only in {'second' if name not in rows_a else 'first'}")
            continue
        one, two = rows_a[name], rows_b[name]
        if one == two:
            continue
        if one is None or two is None:
            found.append(f"{name}: member type differs")
            continue
        offset = next((index for index, (a, b) in enumerate(zip(one, two)) if a != b), min(len(one), len(two)))
        location = _macho_location(one, offset)
        found.append(
            f"{name}: {location}; offset {offset}; first {_hex_excerpt(one, offset)}; "
            f"second {_hex_excerpt(two, offset)}"
        )
    return found or ["provider dSYM ZIP members are byte-identical"]


def differences(first: Path, second: Path) -> list[str]:
    if first.suffix == ".zip" or second.suffix == ".zip":
        return zip_differences(first, second)
    found: list[str] = []
    header_a, header_b = gzip_header(first), gzip_header(second)
    if header_a != header_b:
        found.append(f"gzip header: {header_a} != {header_b}")
    try:
        rows_a, rows_b = member_rows(first), member_rows(second)
    except (tarfile.TarError, OSError, EOFError, zlib.error) as error:
        found.append(f"cannot read both archives as gzip tar: {error}")
        return found
    names_a, names_b = [name for name, _ in rows_a], [name for name, _ in rows_b]
    if names_a != names_b and sorted(names_a) == sorted(names_b):
        found.append("member order differs")
    a, b = dict(rows_a), dict(rows_b)
    for name in sorted(set(a) | set(b)):
        if name not in a or name not in b:
            found.append(f"{name}: only in {'second' if name not in a else 'first'}")
            continue
        changed = [field for field in a[name] if a[name].get(field) != b[name].get(field)]
        changed += [field for field in b[name] if field not in a[name]]
        if changed:
            detail = ", ".join(f"{field} {a[name].get(field)!r} != {b[name].get(field)!r}" for field in changed)
            found.append(f"{name}: {detail}")
    if not found:
        try:
            with gzip.open(first) as one, gzip.open(second) as two:
                tar_equal = one.read() == two.read()
        except (OSError, EOFError, zlib.error) as error:
            return [f"cannot decompress both archives: {error}"]
        found.append(
            "every tar header and member is equal; the uncompressed tar streams differ"
            if not tar_equal
            else "the tar streams are equal; only the compressed bytes differ"
        )
    return found


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: compare_sdk_archives.py FIRST SECOND", file=sys.stderr)
        return 2
    first, second = Path(argv[1]), Path(argv[2])
    if first.read_bytes() == second.read_bytes():
        print("SDK archives are byte-identical")
        return 0
    print("SDK archives differ:", file=sys.stderr)
    for line in differences(first, second):
        print(f"  {line}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
