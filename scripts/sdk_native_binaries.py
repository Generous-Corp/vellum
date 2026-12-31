#!/usr/bin/env python3
"""Validate and normalize the native binaries of an SDK install tree.

Linux and Android install trees carry ELF images, Windows ones PE images.
Each one must be built for the target's format and machine; Vellum's own
images are given an identity derived from their install path, the source
commit and the target, so two builds of one commit produce the same bytes. A signed vendor image is
kept verbatim once it passes the same format and machine checks and matches
its pinned digest. The payload copy follows symlinks, so a link must resolve
to a file the scan reads, inside the install tree.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import platform
import re
import struct
from typing import Iterable, Iterator

from sdk_target_profile import ArtifactError

# Keep replacements the same length so paths can be canonicalized in place.
# Python versions use either six or eight random characters for a temporary
# directory name, so accept both forms at the installation boundary.
MACHO_TEMP_ROOT = b"vellum-sdk-artifact-00000000"
MACHO_TEMP_ROOT_SHORT = b"vellum-sdk-artifact-000000"
MACHO_TEMP_ROOT_TOKEN = re.compile(rb"vellum-sdk-artifact-[A-Za-z0-9_]{8}(?=$|[/\\\0])")
MACHO_TEMP_ROOT_SHORT_TOKEN = re.compile(rb"vellum-sdk-artifact-[A-Za-z0-9_]{6}(?=$|[/\\\0])")


def canonicalize_macho_temp_root(path: Path) -> None:
    """Replace random SDK build-root suffixes without changing Mach-O size."""

    original = path.read_bytes()
    matches = [
        (match, MACHO_TEMP_ROOT)
        for match in MACHO_TEMP_ROOT_TOKEN.finditer(original)
    ] + [
        (match, MACHO_TEMP_ROOT_SHORT)
        for match in MACHO_TEMP_ROOT_SHORT_TOKEN.finditer(original)
    ]
    if not matches:
        return
    data = bytearray(original)
    for match, replacement in sorted(matches, key=lambda item: item[0].start(), reverse=True):
        if len(replacement) != match.end() - match.start():
            raise ArtifactError(
                f"canonical Mach-O temporary-root token does not fit: {path}"
            )
        data[match.start():match.end()] = replacement
    if len(data) != len(original):
        raise ArtifactError(f"canonical Mach-O temporary-root rewrite changed size: {path}")
    path.write_bytes(data)


def clear_macho_signature_padding(path: Path) -> None:
    """Zero the unused bytes between a Mach-O signature and the end of its slot.

    LC_CODE_SIGNATURE reserves more space than the signature blob uses. When
    codesign replaces a signature it leaves the old bytes in that padding,
    including page hashes of paths that differ between builds. No page hash
    covers the padding, so clearing it keeps the signature valid.
    """

    data = bytearray(path.read_bytes())
    if len(data) < 32 or data[:4] != b"\xcf\xfa\xed\xfe":
        raise ArtifactError(f"signed binary is not a thin little-endian Mach-O 64 file: {path}")
    command_count, command_bytes = struct.unpack_from("<II", data, 16)
    command_end = 32 + command_bytes
    if command_end > len(data):
        raise ArtifactError(f"signed binary has malformed Mach-O load commands: {path}")
    offset = 32
    slots: list[tuple[int, int]] = []
    for _ in range(command_count):
        if offset + 8 > command_end:
            raise ArtifactError(f"signed binary has a truncated Mach-O command: {path}")
        command, size = struct.unpack_from("<II", data, offset)
        if size < 8 or offset + size > command_end:
            raise ArtifactError(f"signed binary has an invalid Mach-O command size: {path}")
        if command == 0x1D:
            if size != 16:
                raise ArtifactError(f"signed binary has a malformed LC_CODE_SIGNATURE: {path}")
            slots.append(struct.unpack_from("<II", data, offset + 8))
        offset += size
    if len(slots) != 1:
        raise ArtifactError(f"signed binary must contain exactly one LC_CODE_SIGNATURE: {path}")
    start, reserved = slots[0]
    if reserved < 12 or start + reserved > len(data):
        raise ArtifactError(f"signed binary has an out-of-range signature: {path}")
    magic, used = struct.unpack_from(">II", data, start)
    if magic != 0xFADE0CC0 or not 12 <= used <= reserved:
        raise ArtifactError(f"signed binary has a malformed signature blob: {path}")
    padding = reserved - used
    data[start + used:start + reserved] = bytes(padding)
    path.write_bytes(data)


# What a shipped Windows binary names instead of a builder directory.
NEUTRAL_ROOT = "V:\\vellum-root"
# The files a compiler or linker writes. A builder path anywhere else is a
# mistake in what the build installs, to be fixed there and not rewritten.
COMPILED_SUFFIXES = (".lib", ".dll", ".exe", ".obj", ".pyd", ".node")


def windows_path_forms(path: str) -> list[str]:
    """`path` with its long and its short (8.3) spelling, where Windows gives them."""
    forms = [path]
    if os.name == "nt":
        import ctypes

        buffer = ctypes.create_unicode_buffer(32768)
        for convert in (ctypes.windll.kernel32.GetLongPathNameW, ctypes.windll.kernel32.GetShortPathNameW):
            if convert(path, buffer, len(buffer)):
                forms.append(buffer.value)
    return list(dict.fromkeys(forms))


# D:\ab and anything shorter could turn up by chance in a large binary.
SHORTEST_BUILDER_ROOT = 6


def builder_root_patterns(forms: list[str]) -> list[tuple[re.Pattern[bytes], re.Pattern[bytes], str]]:
    """(replace, detect, encoding) for one directory, given its spellings.

    A build writes it with either separator, doubled when escaped, in any case,
    in UTF-8 or UTF-16, and each component long or short. `replace` matches only
    a whole directory prefix: a separator or the end of a string follows.
    `detect` is wider, any occurrence that does not run on into a longer name,
    so a spelling `replace` passes over is refused rather than shipped.
    """
    split = [[part for part in re.split(r"[\\/]+", form) if part] for form in forms]
    if any(len(parts) != len(split[0]) for parts in split):
        raise ArtifactError(f"the spellings of a builder directory disagree: {forms!r}")
    if len(split[0]) < 2 or min(len("\\".join(parts)) for parts in split) < SHORTEST_BUILDER_ROOT:
        raise ArtifactError(
            f"builder directory {forms[0]!r} is too short to find safely in a binary: "
            f"use a folder whose path has at least {SHORTEST_BUILDER_ROOT} characters")
    patterns = []
    for encoding in ("utf-8", "utf-16-le"):
        def one_of(texts):
            return b"(?:" + b"|".join(re.escape(text.encode(encoding)) for text in texts) + b")"

        separator = one_of(("\\", "/")) + b"+"
        body = separator.join(one_of(sorted(set(component), key=len, reverse=True)) for component in zip(*split))
        end = b"(?=" + one_of(("\\", "/", "\0", '"', "'", ";", "\r", "\n")) + b"|\\Z)"
        runs_on = b"(?!" + one_of("abcdefghijklmnopqrstuvwxyz0123456789_-") + b")"
        patterns.append((re.compile(body + end, re.IGNORECASE), re.compile(body + runs_on, re.IGNORECASE),
                         encoding))
    return patterns


def check_builder_roots(roots: Iterable[str]) -> None:
    """Refuse a directory `rewrite_builder_roots` could not handle, before the build starts."""
    for root in roots:
        builder_root_patterns(windows_path_forms(root))


def rewrite_builder_roots(install_tree: Path, roots: Iterable[str], keep: Iterable[str] = (),
                          forms=windows_path_forms) -> dict[str, int]:
    """Replace builder directories in compiled files, then refuse any file naming one.

    cl.exe writes each object's full path into the object (and lib.exe into the
    member names), and __FILE__ expands to the full source path; MSVC has no
    supported prefix map for either, third-party sources included. The
    replacement has the match's length, so no offset or size moves. Runs before
    anything derives a checksum, identity or digest from the files. `keep` names
    signed vendor files, which are not ours to change (and are still checked).
    Returns the replacements per file.
    """
    patterns = [pattern for root in sorted(set(roots), key=len, reverse=True)
                for pattern in builder_root_patterns(forms(root))]
    kept = set(keep)
    replaced: dict[str, int] = {}
    left = []
    for path in sorted(install_tree.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(install_tree).as_posix()
        data = original = path.read_bytes()
        if relative not in kept and path.suffix.lower() in COMPILED_SUFFIXES:
            count = 0
            for replace, _, encoding in patterns:
                unit = len("a".encode(encoding))
                data, found = replace.subn(lambda match: (NEUTRAL_ROOT + "_" * len(match.group()))[
                    :len(match.group()) // unit].encode(encoding), data)
                count += found
            if data != original:
                path.write_bytes(data)
                replaced[relative] = count
                print(f"{relative}: {count} builder paths replaced")
        if any(detect.search(data) for _, detect, _ in patterns):
            left.append(relative)
    if left:
        raise ArtifactError(f"shipped files still name a builder directory: {', '.join(left)}")
    return replaced


def native_identity(kind: str, relative: str, commit: str, target: str) -> bytes:
    """A stable 32-byte identity for one installed binary of one SDK build."""

    return hashlib.sha256(f"{kind}\0{relative}\0{commit}\0{target}".encode("utf-8")).digest()


# The machine each artifact architecture names, as ELF e_machine and PE
# Machine values. A binary built for another machine is refused, so a
# mislabelled archive cannot be produced.
ELF_MACHINES = {"x64": 62, "arm64": 183}
PE_MACHINES = {"x64": 0x8664, "arm64": 0xAA64}
ELF_NT_GNU_BUILD_ID = 3


def target_architecture(target: str) -> str:
    architecture = target.partition("-")[2]
    architecture = {"arm64-v8a": "arm64", "x86_64": "x64"}.get(architecture, architecture)
    if architecture not in ELF_MACHINES:
        raise ArtifactError(f"unsupported artifact architecture in target {target!r}")
    return architecture


def require_native_windows(target: str) -> None:
    machine = {"windows-x64": "AMD64", "windows-arm64": "ARM64"}[target]
    if platform.system() != "Windows" or platform.machine().upper() != machine:
        raise ValueError(f"{target} needs a native Windows {machine} host")


def require_windows_object(data: bytes, name: str, target: str) -> None:
    """Accept a COFF object or bigobj, excluding short import records."""
    expected = PE_MACHINES[target_architecture(target)]
    big = data.startswith(b"\0\0\xff\xff")
    header = 56 if big else 20
    if len(data) < header or struct.unpack_from("<H", data, 6 if big else 0)[0] != expected:
        raise ValueError(f"{name} is not a COFF object for {target}")
    if big:
        if data[4:6] != b"\x02\0" or data[12:28] != bytes.fromhex("c7a1bad1eebaa94baf20faf66aa4dcb8"):
            raise ValueError(f"{name} is not a COFF bigobj")
        count, = struct.unpack_from("<I", data, 44)
    else:
        if data[16:18] != b"\0\0":
            raise ValueError(f"{name} has an unexpected COFF optional header")
        count, = struct.unpack_from("<H", data, 2)
    if not count or header + count * 40 > len(data):
        raise ValueError(f"{name} has a malformed COFF section table")
    for offset in range(header, header + count * 40, 40):
        size, start = struct.unpack_from("<II", data, offset + 16)
        if start and start + size > len(data):
            raise ValueError(f"{name} has a truncated COFF section")
        if data[offset:offset + 8] == b".drectve":
            directives = data[start:start + size].upper()
            if re.search(rb'/DEFAULTLIB:"?(?:MSVCRT|MSVCPRT|LIBCMTD|LIBCPMTD)|RUNTIMELIBRARY=MD', directives):
                raise ValueError(f"{name} requires a different runtime than /MT")


def require_windows_library(data: bytes, name: str, target: str) -> None:
    count = 0
    try:
        for obj in archive_members(data, Path(name)):
            require_windows_object(obj, name, target)
            count += 1
    except ArtifactError as error:
        raise ValueError(str(error)) from error
    if not count:
        raise ValueError(f"{name} contains no COFF objects")


def require_native_linux(target: str) -> None:
    machine = {"x64": "x86_64", "arm64": "aarch64"}[target_architecture(target)]
    if platform.system() != "Linux" or platform.machine() != machine:
        raise ValueError(f"{target} needs a native Linux {machine} host")


def require_linux_archive(data: bytes, name: str, target: str) -> None:
    """Require every object in a GNU ar archive to match the Linux target."""
    elf_machine = ELF_MACHINES[target_architecture(target)]
    magic = b"!<arch>\n"
    if not data.startswith(magic):
        raise ValueError(f"{name} is not a static ar archive")
    offset = len(magic)
    objects = 0
    while offset < len(data):
        header = data[offset:offset + 60]
        size = header[48:58].rstrip(b" ")
        if header[58:60] != b"`\n" or not size.isdigit():
            raise ValueError(f"{name} has a malformed ar member header")
        start = offset + 60
        end = start + int(size)
        offset = end + end % 2
        if offset > len(data):
            raise ValueError(f"{name} has a truncated ar member")
        member = header[:16].rstrip(b" ")
        if member in (b"/", b"//", b"/SYM64/"):
            continue
        if (end - start < 64 or data[start:start + 7] != b"\x7fELF\x02\x01\x01"
                or struct.unpack_from("<HH", data, start + 16) != (1, elf_machine)):
            raise ValueError(f"{name} contains a member that is not an ELF object for {target}")
        version, = struct.unpack_from("<I", data, start + 0x14)
        section_offset, = struct.unpack_from("<Q", data, start + 0x28)
        header_size, = struct.unpack_from("<H", data, start + 0x34)
        _, section_count, names_index = struct.unpack_from("<HHH", data, start + 0x3A)
        if (version != 1 or header_size != 64 or section_offset < header_size
                or names_index >= section_count):
            raise ValueError(f"{name} contains a malformed ELF object header")
        try:
            check_elf_image(data[start:end], Path(f"{name}:{member.decode('ascii', 'replace')}"), target)
        except ArtifactError as error:
            raise ValueError(f"{name} contains a malformed ELF object: {error}") from error
        objects += 1
    if not objects:
        raise ValueError(f"{name} contains no ELF objects")


def elf_sections(data: bytes, path: Path) -> list[tuple[int, int, int, int]]:
    """(type, offset, size, link) of every section of a little-endian ELF64 file."""

    if len(data) < 64 or data[4] != 2 or data[5] != 1:
        raise ArtifactError(f"installed ELF file is not little-endian ELF64: {path}")
    section_offset, = struct.unpack_from("<Q", data, 0x28)
    entry_size, count = struct.unpack_from("<HH", data, 0x3A)
    if count == 0 or entry_size != 64 or section_offset + count * 64 > len(data):
        raise ArtifactError(f"installed ELF file has a malformed section table: {path}")
    sections = []
    for index in range(count):
        base = section_offset + index * 64
        kind, = struct.unpack_from("<I", data, base + 4)
        offset, size = struct.unpack_from("<QQ", data, base + 24)
        link, = struct.unpack_from("<I", data, base + 40)
        if kind != 8 and offset + size > len(data):  # SHT_NOBITS occupies no file bytes
            raise ArtifactError(f"installed ELF file has a section past its end: {path}")
        sections.append((kind, offset, size, link))
    return sections


def elf_build_id_offsets(data: bytes, sections: list[tuple[int, int, int, int]],
                         path: Path) -> list[tuple[int, int]]:
    """(offset, size) of the descriptor of every GNU build-id note."""

    found = []
    for kind, offset, size, _ in sections:
        if kind != 7:  # SHT_NOTE
            continue
        cursor, end = offset, offset + size
        while cursor + 12 <= end:
            name_size, descriptor_size, note_type = struct.unpack_from("<III", data, cursor)
            name_start = cursor + 12
            descriptor_start = name_start + ((name_size + 3) & ~3)
            cursor = descriptor_start + ((descriptor_size + 3) & ~3)
            if cursor > end:
                raise ArtifactError(f"installed ELF file has a truncated note: {path}")
            if note_type == ELF_NT_GNU_BUILD_ID and data[name_start:name_start + name_size] == b"GNU\0":
                found.append((descriptor_start, descriptor_size))
    return found


def elf_search_paths(data: bytes, sections: list[tuple[int, int, int, int]],
                     path: Path) -> list[str]:
    """Every DT_RPATH and DT_RUNPATH entry of the file's dynamic section."""

    entries = []
    for kind, offset, size, link in sections:
        if kind != 6:  # SHT_DYNAMIC
            continue
        if link >= len(sections):
            raise ArtifactError(f"installed ELF file has a dynamic section without strings: {path}")
        strings_offset, strings_size = sections[link][1], sections[link][2]
        for base in range(offset, offset + size - 15, 16):
            tag, value = struct.unpack_from("<qQ", data, base)
            if tag == 0:
                break
            if tag in (15, 29):  # DT_RPATH, DT_RUNPATH
                if value >= strings_size:
                    raise ArtifactError(f"installed ELF file has a malformed search path: {path}")
                start = strings_offset + value
                end = data.find(b"\0", start, strings_offset + strings_size)
                if end < 0:
                    raise ArtifactError(f"installed ELF file has an unterminated search path: {path}")
                text = data[start:end].decode("utf-8", "replace")
                # Empty components make the dynamic loader search its working
                # directory and are therefore unsafe, just like absolute paths.
                entries.extend(text.split(":"))
    return entries


def check_elf_image(data: bytes, path: Path, target: str) -> list[tuple[int, int, int, int]]:
    """The sections of an image that is little-endian ELF64 for the target's machine."""

    sections = elf_sections(data, path)
    machine, = struct.unpack_from("<H", data, 18)
    if machine != ELF_MACHINES[target_architecture(target)]:
        raise ArtifactError(f"installed ELF file is not built for {target}: {path}")
    return sections


def normalize_elf_binary(path: Path, relative: str, commit: str, target: str) -> None:
    """Give one installed ELF executable or shared object a stable identity.

    The file must be ELF64 for the target's machine, carry exactly one GNU
    build-id (the ELF counterpart of a Mach-O LC_UUID), and search for its
    libraries only relative to itself: an absolute RPATH would point into the
    machine that built it. The build-id is replaced by one derived from the
    file's install path, the source commit and the target, without changing
    the file's layout.
    """

    canonicalize_macho_temp_root(path)
    data = bytearray(path.read_bytes())
    sections = check_elf_image(data, path, target)
    absolute = [
        entry for entry in elf_search_paths(data, sections, path)
        if entry not in ("$ORIGIN", "${ORIGIN}")
        and not entry.startswith(("$ORIGIN/", "${ORIGIN}/"))
    ]
    if absolute:
        raise ArtifactError(
            f"installed ELF file searches absolute library paths {absolute}: {path}"
        )
    build_ids = elf_build_id_offsets(data, sections, path)
    if len(build_ids) != 1:
        raise ArtifactError(f"installed ELF file must contain exactly one GNU build-id: {path}")
    offset, size = build_ids[0]
    if not 8 <= size <= 32:
        raise ArtifactError(f"installed ELF file has a malformed GNU build-id: {path}")
    data[offset:offset + size] = native_identity("vellum-elf", relative, commit, target)[:size]
    path.write_bytes(data)


def pe_checksum(data: bytes, checksum_offset: int) -> int:
    """The PE image checksum, computed with its own field read as zero."""

    padded = bytes(data[:checksum_offset]) + b"\0\0\0\0" + bytes(data[checksum_offset + 4:])
    if len(padded) % 2:
        padded += b"\0"
    total = 0
    for (word,) in struct.iter_unpack("<H", padded):
        total += word
        total = (total & 0xFFFF) + (total >> 16)
    total = (total & 0xFFFF) + (total >> 16)
    return (total + len(data)) & 0xFFFFFFFF


def pe_file_offset(data: bytes, path: Path, sections: list[tuple[int, int, int, int]],
                   rva: int, size: int) -> int:
    """The file offset of size bytes at an image address, which one section must hold."""

    for virtual_size, address, raw_size, raw_offset in sections:
        if address <= rva and rva + size <= address + max(virtual_size, raw_size):
            offset = raw_offset + rva - address
            if offset + size <= raw_offset + raw_size and offset + size <= len(data):
                return offset
    raise ArtifactError(f"installed PE file has a directory outside its sections: {path}")


# CHPEMetadataPointer in IMAGE_LOAD_CONFIG_DIRECTORY64. The linker sets it only
# in an image that holds ARM64EC code.
PE_LOAD_CONFIG_DIRECTORY = 10
PE_CHPE_METADATA_OFFSET = 0xC8


def refuse_arm64ec_image(data: bytes, path: Path, target: str, optional: int, directory_count: int,
                         sections: list[tuple[int, int, int, int]]) -> None:
    """Refuse an ARM64EC or ARM64X image, which the COFF machine alone does not reveal.

    An ARM64EC image names the x64 machine and an ARM64X image the ARM64 one.
    """

    if directory_count <= PE_LOAD_CONFIG_DIRECTORY:
        return
    rva, size = struct.unpack_from("<II", data, optional + 112 + PE_LOAD_CONFIG_DIRECTORY * 8)
    if not rva and not size:
        return
    # The structure states its own size, which older linkers did not repeat in
    # the directory entry.
    base = pe_file_offset(data, path, sections, rva, 4)
    declared, = struct.unpack_from("<I", data, base)
    if declared < PE_CHPE_METADATA_OFFSET + 8:
        return
    base = pe_file_offset(data, path, sections, rva, PE_CHPE_METADATA_OFFSET + 8)
    if struct.unpack_from("<Q", data, base + PE_CHPE_METADATA_OFFSET)[0]:
        raise ArtifactError(f"installed PE file holds ARM64EC code and is not built for {target}: {path}")


def archive_members(data: bytes, path: Path) -> Iterator[bytes]:
    """The objects of a static or import library, without the linker's tables."""

    if not data.startswith(b"!<arch>\n"):
        raise ArtifactError(f"installed library is not an archive: {path}")
    offset = 8
    while offset < len(data):
        header = data[offset:offset + 60]
        if len(header) < 60 or header[58:] != b"`\n" or not header[48:58].strip().isdigit():
            raise ArtifactError(f"installed library has a malformed member header: {path}")
        name = header[:16].decode("ascii", "replace").rstrip()
        size = int(header[48:58])
        member = data[offset + 60:offset + 60 + size]
        if len(member) != size:
            raise ArtifactError(f"installed library has a truncated member: {path}")
        offset += 60 + size + size % 2
        # "/", "//" and "/<...>/" are the linker's tables; "/123" is an object
        # whose long name lives in one of them.
        if name.startswith("/") and not name[1:].isdigit():
            continue
        yield member


def check_coff_archive(data: bytes, path: Path, target: str) -> None:
    """Refuse a static or import library with a member built for another machine.

    A short import and an extended object start with 0x0000 0xFFFF and carry
    the machine at offset 6; a plain object starts with it.
    """

    expected = PE_MACHINES[target_architecture(target)]
    for member in archive_members(data, path):
        at = 6 if member[:4] == b"\0\0\xff\xff" else 0
        if len(member) < at + 2 or struct.unpack_from("<H", member, at)[0] != expected:
            raise ArtifactError(f"installed library has a member not built for {target}: {path}")


def check_pe_image(data: bytes, path: Path,
                   target: str) -> tuple[int, int, int, int, list[tuple[int, int, int, int]]]:
    """The headers of an image that is PE32+ for the target's machine, without ARM64EC code.

    Returns the PE header offset, the optional header's offset and size, the
    data directory count and each section's (virtual size, address, raw
    size, raw offset).
    """

    if len(data) < 64 or data[:2] != b"MZ":
        raise ArtifactError(f"installed PE file has no DOS header: {path}")
    header, = struct.unpack_from("<I", data, 0x3C)
    if header + 24 > len(data) or data[header:header + 4] != b"PE\0\0":
        raise ArtifactError(f"installed PE file has no PE signature: {path}")
    machine, section_count = struct.unpack_from("<HH", data, header + 4)
    if machine != PE_MACHINES[target_architecture(target)]:
        raise ArtifactError(f"installed PE file is not built for {target}: {path}")
    optional_size, = struct.unpack_from("<H", data, header + 20)
    optional = header + 24
    if optional + optional_size > len(data) or optional_size < 112 or \
            struct.unpack_from("<H", data, optional)[0] != 0x20B:
        raise ArtifactError(f"installed PE file is not PE32+: {path}")
    directory_count, = struct.unpack_from("<I", data, optional + 108)
    if 112 + directory_count * 8 > optional_size:
        raise ArtifactError(f"installed PE file has a malformed data directory: {path}")
    section_table = optional + optional_size
    if section_table + section_count * 40 > len(data):
        raise ArtifactError(f"installed PE file has a malformed section table: {path}")
    sections = [struct.unpack_from("<IIII", data, section_table + index * 40 + 8)
                for index in range(section_count)]
    refuse_arm64ec_image(data, path, target, optional, directory_count, sections)
    return header, optional, optional_size, directory_count, sections


def normalize_pe_binary(path: Path, relative: str, commit: str, target: str) -> None:
    """Give one installed PE32+ executable or DLL a stable identity.

    The linker stamps the COFF header, the export directory and each debug
    directory entry with a time, and a CodeView record with a random GUID.
    Each is replaced by a value derived from the file's install path, the
    source commit and the target, and the image checksum is recomputed. The
    file must be PE32+ for the target's machine.
    """

    canonicalize_macho_temp_root(path)
    data = bytearray(path.read_bytes())
    header, optional, optional_size, directory_count, sections = check_pe_image(data, path, target)
    if directory_count > 4 and any(struct.unpack_from("<II", data, optional + 112 + 4 * 8)):
        # A signed image is someone else's binary; rewriting it would break
        # its Authenticode signature.
        raise ArtifactError(f"installed PE file carries a signature and is not Vellum's to rewrite: {path}")

    def directory(index: int) -> tuple[int, int]:
        if index >= directory_count:
            return 0, 0
        return struct.unpack_from("<II", data, optional + 112 + index * 8)

    identity = native_identity("vellum-pe", relative, commit, target)
    stamp = identity[:4]
    data[header + 8:header + 12] = stamp
    export_rva, export_size = directory(0)
    if export_rva and export_size:
        offset = pe_file_offset(data, path, sections, export_rva, 40)
        data[offset + 4:offset + 8] = stamp
    debug_rva, debug_size = directory(6)
    if debug_rva and debug_size:
        if debug_size % 28:
            raise ArtifactError(f"installed PE file has a malformed debug directory: {path}")
        base = pe_file_offset(data, path, sections, debug_rva, debug_size)
        for entry in range(base, base + debug_size, 28):
            data[entry + 4:entry + 8] = stamp
            kind, size, _, pointer = struct.unpack_from("<IIII", data, entry + 12)
            if kind == 2:  # IMAGE_DEBUG_TYPE_CODEVIEW
                if size < 24 or pointer + size > len(data) or data[pointer:pointer + 4] != b"RSDS":
                    raise ArtifactError(f"installed PE file has a malformed CodeView record: {path}")
                data[pointer + 4:pointer + 20] = identity[4:20]
                # The record ends in the program database's full path; no
                # database ships, so only its name stays, in the same space.
                path_end = data.find(b"\0", pointer + 24, pointer + size)
                if path_end >= 0:
                    database = bytes(data[pointer + 24:path_end])
                    name = database[max(database.rfind(b"\\"), database.rfind(b"/")) + 1:]
                    data[pointer + 24:pointer + size] = name.ljust(size - 24, b"\0")
    checksum_offset = optional + 64
    struct.pack_into("<I", data, checksum_offset, pe_checksum(data, checksum_offset))
    path.write_bytes(data)


WEBASSEMBLY_MODULE = b"\0asm\x01\0\0\0"
# ELF, PE, ar, thin and universal Mach-O.
NATIVE_LEADING_BYTES = (
    b"\x7fELF", b"MZ", b"!<arch>\n", b"!<thin>\n", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf",
)


def check_web_payload_file(path: Path, *, archive: bool = False) -> None:
    """Refuse a native image or library in the browser payload, and a .wasm file that is no module.

    With `archive`, the file is a declared static library, and each member must
    be a WebAssembly object.
    """

    if archive:
        members = list(archive_members(path.read_bytes(), path))
        if not members or any(not member.startswith(WEBASSEMBLY_MODULE) for member in members):
            raise ArtifactError(f"web payload library has a member that is not WebAssembly: {path.name}")
        return
    with path.open("rb") as handle:
        leading = handle.read(8)
    if leading.startswith(NATIVE_LEADING_BYTES):
        raise ArtifactError(f"web payload carries a native binary: {path.name}")
    if path.suffix == ".wasm" and leading != WEBASSEMBLY_MODULE:
        raise ArtifactError(f"web payload file is not a WebAssembly module: {path.name}")


# The image format each operating system's install tree carries: its name,
# its leading bytes, the check of its format and machine, and its normalizer.
NATIVE_FORMATS = {
    "linux": ("an ELF", b"\x7fELF", check_elf_image, normalize_elf_binary),
    "android": ("an ELF", b"\x7fELF", check_elf_image, normalize_elf_binary),
    "windows": ("a PE", b"MZ", check_pe_image, normalize_pe_binary),
}


def require_link_inside_tree(path: Path, install_tree: Path) -> None:
    """Refuse a symlink the payload copy would follow out of the install tree.

    The copy dereferences every link, so a link may only name a file or
    directory inside the tree, whose bytes the scan reads under its own path.
    """

    relative = path.relative_to(install_tree).as_posix()
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ArtifactError(f"install tree carries a broken symlink: {relative}") from error
    if not resolved.is_relative_to(install_tree.resolve()):
        raise ArtifactError(f"install tree carries a symlink out of the tree: {relative}")


def normalize_native_binaries(install_tree: Path, commit: str, target: str,
                              signed_vendor: dict[str, str]) -> list[str]:
    """Normalize every installed ELF or PE executable and shared library of a target.

    Each real file whose leading bytes mark it as an ELF or PE image must be
    the target's format, built for its machine, and is normalized once under
    its install path. A symlink (a versioned shared-object name) is not
    normalized again, but must resolve inside the tree. A Linux or Android
    tree may carry no PE file and a Windows tree no ELF file. A signed vendor
    binary (install path to SHA-256, from signed_vendor_binaries) passes the same format and
    machine checks and must match its digest; only then is it kept verbatim
    instead of normalized. A windows-arm64 tree's static and import libraries
    must also hold only ARM64 members. Returns the normalized paths.
    """

    operating_system = target.partition("-")[0]
    if operating_system not in NATIVE_FORMATS:
        raise ArtifactError(f"no ELF or PE normalization for target {target!r}")
    target_architecture(target)
    if operating_system == "windows":
        # The CodeView GUID is rewritten, so a shipped PDB would no longer
        # match its image.
        if pdbs := sorted(path.relative_to(install_tree).as_posix()
                          for path in install_tree.rglob("*.pdb")):
            raise ArtifactError(f"{target} install tree carries program databases: {', '.join(pdbs)}")
    expected, _, check, normalize = NATIVE_FORMATS[operating_system]
    normalized = []
    for path in sorted(install_tree.rglob("*"), key=lambda item: item.as_posix()):
        relative = path.relative_to(install_tree).as_posix()
        if path.is_symlink():
            require_link_inside_tree(path, install_tree)
            continue
        if not path.is_file():
            continue
        with path.open("rb") as handle:
            magic = handle.read(8)
        if target == "windows-arm64" and magic == b"!<arch>\n":
            check_coff_archive(path.read_bytes(), path, target)
            continue
        found = next((name for name, leading, _, _ in NATIVE_FORMATS.values()
                      if magic.startswith(leading)), None)
        if found is None:
            if relative in signed_vendor:
                raise ArtifactError(f"listed signed vendor binary is not an ELF or PE image: {relative}")
            continue
        if found != expected:
            raise ArtifactError(f"{target} install tree carries {found} file: {relative}")
        if relative in signed_vendor:
            data = path.read_bytes()
            check(data, path, target)
            if hashlib.sha256(data).hexdigest() != signed_vendor[relative]:
                raise ArtifactError(f"signed vendor binary differs from its listed digest: {relative}")
            continue
        normalize(path, relative, commit, target)
        normalized.append(relative)
    return normalized
