#!/usr/bin/env python3
"""Android SDK libraries: split debug symbols and the checks on what ships.

The NDK toolchain compiles everything with debug information. The SDK ships
libraries without it, and a symbols archive beside the SDK holds one debug
file per library, under the library's install path and with its GNU build-id,
so a crash report from a shipped library can be symbolicated.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import tarfile
from typing import Callable, Iterable
import zipfile

from sdk_native_binaries import check_elf_image, elf_build_id_offsets
from sdk_target_profile import ArtifactError

SHT_PROGBITS, SHT_SYMTAB, SHT_DYNAMIC, SHT_DYNSYM = 1, 2, 6, 11
DT_NEEDED = 1
STB_LOCAL, STB_WEAK = 0, 2

# No Android library may export these. The runtime looks JNI_OnLoad up through
# a loaded library's dependencies, so an app library without its own would run
# the one an SDK library exports (SDL's).
JNI_ENTRY = re.compile(r"JNI_On(?:Load|Unload)(?:_.*)?")
# Android has no accessibility provider, so its SDL window host registers none.
# Either name in a library means a stub or another platform's provider was
# linked in, or that the host calls one that does not exist.
ACCESSIBILITY_ENTRY = re.compile(
    r"_ZN6vellum4view(?:18init_accessibility|22shutdown_accessibility)E")
# An SDK that installs this header has the Android window host, and must export
# everything below. Without it, WindowHost::create is only the stub.
WINDOW_HOST_HEADER = "mirror/include/vellum/view/android_window_host.hpp"
WINDOW_HOST_INSTALL = ("_ZN6vellum4view27install_android_window_hostEPNSt6__ndk112basic_string"
                       "IcNS1_11char_traitsIcEENS1_9allocatorIcEEEE")
# Android has no plug-in editor host, so PluginViewHost::create logs an error and
# returns null. The SDK must still export both overloads, or a caller gets a link
# error instead of the refusal.
WINDOW_HOST_CREATE = "_ZN6vellum4view10WindowHost6createERNS0_4ViewERKNS0_13WindowOptionsE"
EDITOR_HOST_CREATE = ("_ZN6vellum4view14PluginViewHost6createERNS0_4ViewENS1_4SizeE",
                      "_ZN6vellum4view14PluginViewHost6createERNS0_4ViewERKNS1_7OptionsE")
# The Java names the SDK's libraries bind. Every one stays once released. The com.pulp
# names are for Pulp's own app and are not documented.
JAVA_METHODS = frozenset({
    "Java_com_pulp_PulpActivity_nativeOnPermissionResult",
    "Java_com_pulp_PulpFileProvider_nativeInitAssets",
    "Java_com_pulp_PulpFileProvider_nativeSetAppDataDir",
    "Java_com_vellum_VellumFileProvider_nativeInitAssets",
    "Java_com_vellum_VellumFileProvider_nativeSetAppDataDir",
    "Java_com_vellum_VellumPermissions_nativeOnPermissionResult",
    "Java_com_vellum_render_VellumGpuSurface_nativeCreate",
    "Java_com_vellum_render_VellumGpuSurface_nativeDestroy",
    "Java_com_vellum_render_VellumGpuSurface_nativeResize"})
VELLUM_SYMBOL = re.compile(r"_Z.*(?:6vellum|11gpu_runtime)")


def symbols_archive_name(sdk_archive: str) -> str:
    return sdk_archive.removesuffix(".tar.gz") + "-symbols.zip"


def shared_libraries(root: Path) -> list[Path]:
    return [path for path in sorted(root.rglob("*.so"))
            if path.is_file() and not path.is_symlink()]


def split_debug_info(install_tree: Path, symbols_tree: Path, archives: Iterable[Path], ndk: Path,
                     run: Callable[[list[str]], None]) -> None:
    """Move the debug information of every installed library to the symbols tree.

    A shared library leaves a debug file with its build-id. A static library
    has no build-id, so its unstripped copy is kept whole. Symbol names stay in
    the installed files.
    """

    def tool(name: str) -> str:
        found = sorted(ndk.resolve().glob(f"toolchains/llvm/prebuilt/*/bin/{name}"))
        if len(found) != 1:
            raise ArtifactError(f"Android SDK builds require one NDK {name}, found {len(found)}: {ndk}")
        return str(found[0])

    objcopy, strip = tool("llvm-objcopy"), tool("llvm-strip")
    libraries = shared_libraries(install_tree)
    for path in [*libraries, *archives]:
        kept = symbols_tree / path.relative_to(install_tree)
        kept.parent.mkdir(parents=True, exist_ok=True)
        if path in libraries:
            run([objcopy, "--only-keep-debug", str(path), str(kept)])
        else:
            shutil.copyfile(path, kept)
        run([strip, "--strip-debug", str(path)])


def elf_symbols(data: bytes, sections: list[tuple[int, int, int, int]], path: Path,
                table: int) -> list[tuple[str, int, bool]]:
    """(name, binding, defined) of every named symbol of the file's tables of one type."""

    symbols = []
    for kind, offset, size, link in sections:
        if kind != table:
            continue
        if link >= len(sections) or size % 24:
            raise ArtifactError(f"installed ELF file has a malformed symbol table: {path}")
        strings, strings_end = sections[link][1], sections[link][1] + sections[link][2]
        for name, info, _, section, _, _ in struct.iter_unpack("<IBBHQQ", data[offset:offset + size]):
            if not name:
                continue
            end = data.find(b"\0", strings + name, strings_end)
            if end < 0:
                raise ArtifactError(f"installed ELF file has an unterminated symbol name: {path}")
            symbols.append((data[strings + name:end].decode("utf-8", "replace"), info >> 4, bool(section)))
    return symbols


def elf_needed_libraries(data: bytes, sections: list[tuple[int, int, int, int]], path: Path) -> list[str]:
    """The names of the libraries the file asks the loader for."""

    names = []
    for kind, offset, size, link in sections:
        if kind != SHT_DYNAMIC:
            continue
        if link >= len(sections) or size % 16:
            raise ArtifactError(f"installed ELF file has a malformed dynamic section: {path}")
        strings, strings_end = sections[link][1], sections[link][1] + sections[link][2]
        for tag, value in struct.iter_unpack("<QQ", data[offset:offset + size]):
            if tag != DT_NEEDED:
                continue
            end = data.find(b"\0", strings + value, strings_end)
            if end < 0:
                raise ArtifactError(f"installed ELF file has an unterminated library name: {path}")
            names.append(data[strings + value:end].decode("utf-8", "replace"))
    return names


def check_android_libraries(install_tree: Path, target: str) -> None:
    """Refuse an Android tree whose libraries do not resolve one another.

    Every Vellum symbol a library needs must be exported by itself or by an
    installed library it loads, directly or through another. No library may
    export a JNI load hook, or define or need an accessibility provider entry
    point.

    A tree with WINDOW_HOST_HEADER must also export the window and editor hosts'
    entry points, and exactly the Java methods in JAVA_METHODS. A tree without it
    predates the window host, and exports the Java methods of the SDL inside the
    renderer as well.
    """

    exported: set[str] = set()
    needed: dict[str, set[str]] = {}
    by_name: dict[str, set[str]] = {}
    loads: dict[str, list[str]] = {}
    for path in shared_libraries(install_tree):
        relative = path.relative_to(install_tree).as_posix()
        data = path.read_bytes()
        sections = check_elf_image(data, path, target)
        dynamic = elf_symbols(data, sections, path, SHT_DYNSYM)
        if not dynamic:
            raise ArtifactError(f"{relative} has no dynamic symbols to check")
        exports = {name for name, binding, defined in dynamic if defined and binding != STB_LOCAL}
        if hooks := sorted(filter(JNI_ENTRY.fullmatch, exports)):
            raise ArtifactError(f"{relative} exports a JNI load hook: {', '.join(hooks)}")
        every = {name for name, _, _ in (*dynamic, *elf_symbols(data, sections, path, SHT_SYMTAB))}
        if provider := sorted(filter(ACCESSIBILITY_ENTRY.match, every)):
            raise ArtifactError(f"{relative} names an accessibility provider entry point "
                                f"{target} does not have: {', '.join(provider)}")
        exported |= exports
        if path.name in by_name:
            raise ArtifactError(f"{target} install tree carries two libraries named {path.name}")
        by_name[path.name] = exports
        loads[path.name] = elf_needed_libraries(data, sections, path)
        needed[relative] = {name for name, binding, defined in dynamic
                            if not defined and binding != STB_WEAK and VELLUM_SYMBOL.match(name)}
    if not needed:
        raise ArtifactError(f"{target} install tree carries no shared library")
    for relative, names in needed.items():
        reached, pending = set(), [PurePosixPath(relative).name]
        while pending:
            if (name := pending.pop()) in by_name and name not in reached:
                reached.add(name)
                names = names - by_name[name]
                pending += loads[name]
        if missing := sorted(names):
            raise ArtifactError(f"{relative} needs symbols no installed library it loads exports: "
                                f"{', '.join(missing[:5])}")
    has_window_host = (install_tree / WINDOW_HOST_HEADER).is_file()
    if has_window_host and (absent := sorted({WINDOW_HOST_INSTALL, WINDOW_HOST_CREATE} - exported)):
        raise ArtifactError(f"{target} libraries do not export the Android window host: "
                            f"{', '.join(absent)}")
    if has_window_host and (absent := sorted(set(EDITOR_HOST_CREATE) - exported)):
        raise ArtifactError(f"{target} libraries do not export PluginViewHost::create: "
                            f"{', '.join(absent)}")
    methods = {name for name in exported if name.startswith("Java_")}
    if has_window_host and (extra := sorted(methods - JAVA_METHODS)):
        raise ArtifactError(f"{target} libraries export unlisted Java methods: {', '.join(extra)}")
    if has_window_host and (absent := sorted(JAVA_METHODS - methods)):
        raise ArtifactError(f"{target} libraries do not export Java methods: {', '.join(absent)}")


def check_no_builder_paths(install_tree: Path, directories: Iterable[Path]) -> None:
    """Refuse an installed file that names one of the builder's directories."""

    needles = sorted({str(form) for path in directories for form in (path, path.resolve())})
    for path in sorted(install_tree.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        for needle in needles:
            if needle.encode("utf-8") in data:
                raise ArtifactError(
                    f"installed file names a builder path {needle}: {path.relative_to(install_tree).as_posix()}")


def elf_build_id(data: bytes, path: Path, target: str) -> bytes:
    found = elf_build_id_offsets(data, check_elf_image(data, path, target), path)
    if len(found) != 1:
        raise ArtifactError(f"ELF file must contain exactly one GNU build-id: {path}")
    offset, size = found[0]
    return data[offset:offset + size]


def has_debug_info(data: bytes) -> bool:
    """Whether the ELF file has a .debug_info section with contents."""

    table, = struct.unpack_from("<Q", data, 0x28)
    count, names_index = struct.unpack_from("<HH", data, 0x3C)
    if names_index >= count:
        return False
    names, = struct.unpack_from("<Q", data, table + names_index * 64 + 24)
    for index in range(count):
        name, kind = struct.unpack_from("<II", data, table + index * 64)
        size, = struct.unpack_from("<Q", data, table + index * 64 + 32)
        if kind == SHT_PROGBITS and size and data[names + name:].startswith(b".debug_info\0"):
            return True
    return False


def check_symbols(libraries: dict[str, bytes], symbols: dict[str, bytes], target: str) -> None:
    """Every shipped shared library has a debug file with its build-id, and no other has one."""

    if not libraries:
        raise ArtifactError(f"{target} SDK carries no shared library")
    if set(libraries) != set(symbols):
        raise ArtifactError(f"{target} symbols and libraries differ: "
                            f"{', '.join(sorted(set(libraries) ^ set(symbols)))}")
    for name, data in libraries.items():
        if elf_build_id(data, Path(name), target) != elf_build_id(symbols[name], Path(name), target):
            raise ArtifactError(f"debug file has another build-id than its library: {name}")
        if not has_debug_info(symbols[name]):
            raise ArtifactError(f"debug file has no debug information: {name}")


def write_symbols_archive(install_tree: Path, symbols_tree: Path, output: Path, target: str) -> Path:
    """Write the reproducible symbols archive after matching it to the installed libraries."""

    def contents(root: Path) -> dict[str, bytes]:
        return {path.relative_to(root).as_posix(): path.read_bytes() for path in shared_libraries(root)}

    check_symbols(contents(install_tree), contents(symbols_tree), target)
    prefix = output.name.removesuffix(".zip")
    with zipfile.ZipFile(output, "w") as bundle:
        for path in sorted(symbols_tree.rglob("*"), key=lambda item: item.as_posix()):
            if not path.is_file():
                continue
            info = zipfile.ZipInfo(f"{prefix}/{path.relative_to(symbols_tree).as_posix()}",
                                   date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            bundle.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    return output


def validate_symbols_archive(sdk: Path, symbols: Path, target: str) -> None:
    """Match a symbols archive to the SDK archive it was published with."""

    if symbols.name != symbols_archive_name(sdk.name):
        raise ArtifactError(f"symbols archive is not named for its SDK: {symbols.name}")
    prefix = symbols.name.removesuffix(".zip") + "/"
    with zipfile.ZipFile(symbols) as bundle:
        names = bundle.namelist()
        if len(names) != len(set(names)):
            raise ArtifactError("duplicate symbols archive entry")
        for member in bundle.infolist():
            if (not member.filename.startswith(prefix) or ".." in PurePosixPath(member.filename).parts
                    or "\\" in member.filename or not stat.S_ISREG(member.external_attr >> 16)
                    or not member.filename.endswith((".so", ".a"))):
                raise ArtifactError(f"unsafe or unexpected symbols archive entry: {member.filename}")
        debug = {name.removeprefix(prefix): bundle.read(name) for name in names if name.endswith(".so")}
    libraries = {}
    with tarfile.open(sdk, "r:gz") as archive:
        for member in archive.getmembers():
            if member.isfile() and member.name.endswith(".so"):
                libraries[member.name] = archive.extractfile(member).read()
    # The payload keeps the install tree below its own top directories, so the
    # debug files name a common suffix of the archive's paths.
    matched = {}
    for name, data in libraries.items():
        suffixes = [path for path in debug if name == path or name.endswith("/" + path)]
        if len(suffixes) != 1 or suffixes[0] in matched:
            raise ArtifactError(f"no single debug file for {name}")
        matched[suffixes[0]] = data
    check_symbols(matched, debug, target)
