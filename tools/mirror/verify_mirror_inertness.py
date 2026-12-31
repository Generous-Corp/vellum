#!/usr/bin/env python3
"""Prove Pulp's two Phase-6 view-audio debts are inert in a Vellum package.

Pulp defers two compatibility debts in headers that would ship with the view
units (TEAM-LEAD RULING 2026-10-11, Phase-6-deferred compatibility debts):

- ``vellum-header-audio-widgets-include``: ``pulp/view/widgets.hpp`` includes
  the audio widgets only under ``PULP_VIEW_HAS_AUDIO_WIDGETS``, a definition
  that only Pulp's view-audio target publishes;
- ``design-import-audio-forward-decls``: ``pulp/view/design_import.hpp``
  forward-declares ``Meter``/``WaveformView`` and keeps deprecated bind
  virtuals, which must stay name-only.

Such a debt may be deferred only if a sterile consumer of the installed
package shows it inert. This checker reads a consumer that was configured
against the installed package and built with depfiles, and asserts:

1. ``no-widgets-gate-definition``: the guard is defined by no exported target
   property, no installed header, and no consumer compile command;
2. ``no-audio-headers``: no consumer translation unit includes a view-audio
   header, and the package ships none;
3. ``no-audio-symbols``: neither the consumer image nor any packaged library
   defines or references a view-audio symbol. "View-audio symbol" is a
   symbol the ``pulp-view-audio`` archive (``--view-audio-archive``) defines
   strongly, restricted to the namespaces that target owns, or the RTTI of a
   class that archive owns. A weak-only archive definition is header-inline
   code every translation unit of its header carries, so a copy elsewhere is
   not view-audio code; weak RTTI of an owned class is, because emitting it
   took that class's definition (Pulp's archive symbol closure rule).
   Without the archive, and only while the package carries no view source (no
   receipt file row under ``core/view/``), the stand-in is stricter: no
   ``pulp::view`` or Pulp product-namespace symbol may appear at all. A
   package with view source needs the archive;
4. ``name-only-forward-declarations``: no symbol of the forward-declared
   classes or the deprecated bind virtuals appears anywhere.

The floor is the contamination gate. A ``no-audio-symbols`` hit only the
audio-name pattern makes (not in the floor, not owned RTTI) and a
``name-only-forward-declarations`` hit are allowed only when a declared
``NAME_DEBTS`` entry matches the symbol: Pulp's carve keeps these symbols in
view-core, and each debt is resolved in Phase 6 by a carve or a rename (owner
ruling 2026-10-25, "Audio-named view-core symbols in the Vellum mirror").
Every matched symbol is listed under its debt in the proof, and a hit that no
declared debt matches still fails.

It records whether each debt's header ships in the package. A shipped debt
header must have been compiled by a consumer translation unit (the sterile
lane generates one from ``DEBTS`` with ``--write-debt-probe``); otherwise the
checks above would pass without ever reading the shim, so the run is refused.
A run that read nothing (no depfiles, no compile commands, an image without
symbols) is refused too, so a broken instrument cannot read as a pass.

An iOS SDK is a set of static archives, so every archive a consumer can link is
inspected, and each object must be built for the target's iOS SDK. An Android
image must be built for the target's machine.

Exit codes: 0 inert, 1 a debt is not inert, 2 the evidence is unusable.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable


SCHEMA = "vellum.mirror-inertness-proof.v1"
# The namespaces and include roots the mirrored units are spelled with. Every
# rule below is built from them, so renaming the mirror is one edit here. They
# are the `roots` of the vendored mirror-edge table
# (tools/provenance/mirror_edge_patterns.json), carried as a literal because
# this checker ships alone in the sterile acceptance bundle;
# test_verify_mirror_inertness.py holds them equal to the table. Each is a
# list, so a package part-way through a rename is checked under every spelling.
MIRROR_ROOTS = {"namespace": ("pulp", "vellum"), "include": ("pulp", "vellum")}


def root_pattern(names: tuple[str, ...]) -> str:
    """One spelling as itself, several as a non-capturing alternation."""
    escaped = [re.escape(name) for name in names]
    return escaped[0] if len(escaped) == 1 else "(?:" + "|".join(escaped) + ")"


_NS = root_pattern(MIRROR_ROOTS["namespace"])
_INC = root_pattern(MIRROR_ROOTS["include"])
GUARDS = tuple(f"{name.upper()}_VIEW_HAS_AUDIO_WIDGETS" for name in MIRROR_ROOTS["namespace"])
GUARD = GUARDS[0]
# Each debt's header below an include root, and its spelling under each root.
DEBT_HEADERS = {
    "vellum-header-audio-widgets-include": "view/widgets.hpp",
    "design-import-audio-forward-decls": "view/design_import.hpp",
}
DEBT_SPELLINGS = {
    debt: tuple(f"{root}/{header}" for root in MIRROR_ROOTS["include"])
    for debt, header in DEBT_HEADERS.items()
}
DEBTS = {debt: spellings[0] for debt, spellings in DEBT_SPELLINGS.items()}
# Two type descriptors MSVC leaves in the provider for names the debts below
# declare: `const LevelDisplay`, and the std::function wrapper of the closure in
# WaveformRecorder::set_state. The number is the closure's scope in the function.
_MSVC_LEVEL_DISPLAY = rf"^typeinfo for const {_NS}::view::LevelDisplay$"
_MSVC_RECORDER_CLOSURE = (
    rf"^typeinfo for std::_Func_impl_no_alloc<`{_NS}::view::WaveformRecorder::set_state"
    rf"\({_NS}::view::WaveformRecorder::State, {_NS}::view::Notify\)'::`\d+'::<lambda_1>, void>$")
# Declared Phase-6 name debts (owner ruling 2026-10-25). Each matches the
# demangled symbols of one Pulp view-core definition whose name reads as audio
# but which no view-audio floor rule attributes to view-audio. `rules` names the
# checks it may answer; `file` is the Pulp source that defines it.
_RTTI_PREFIX = r"(?:(?:typeinfo name for|typeinfo for|vtable for) )?"
# The compiler may split a cold path out of a function. LLVM's demangler writes
# it as `name (.cold.N)`, GNU's as `name [clone .cold]`.
_COLD_PART = r" (?:\(\.cold\.\d+\)|\[clone \.cold(?:\.\d+)?\])"
_COLD = rf"(?:{_COLD_PART})?"
# WaveformRecorder::set_state stores one closure in a std::function. libc++ names
# that wrapper __func<closure...>, matched in the debt itself; libstdc++ emits
# these two members of _Function_handler instead, and only they are declared.
_RECORDER_FUNCTION_HANDLER = (
    rf"^std::_Function_handler<void \(\), {_NS}::view::WaveformRecorder::set_state"
    rf"\({_NS}::view::WaveformRecorder::State, {_NS}::view::Notify\)::\{{lambda\(\)#1\}}>::"
    r"(?:_M_invoke\(std::_Any_data const&\)"
    rf"|_M_manager\(std::_Any_data&, std::_Any_data const&, std::_Manager_operation\)){_COLD}$")
NAME_DEBTS = {
    "view-core-level-display": {
        "rules": ["no-audio-symbols"],
        "pattern": rf"^{_RTTI_PREFIX}{_NS}::view::LevelDisplay(?:::|$)|{_MSVC_LEVEL_DISPLAY}",
        "file": "core/view/src/data_display.cpp",
        "owner": "Phase 6",
    },
    "view-core-waveform-recorder": {
        "rules": ["no-audio-symbols"],
        "pattern": rf"^{_RTTI_PREFIX}(?:std::(?:__1|__ndk1)::__function::__func<)?{_NS}::view::WaveformRecorder(?:::|$)"
                   rf"|{_RECORDER_FUNCTION_HANDLER}|{_MSVC_RECORDER_CLOSURE}",
        "file": "core/view/src/widgets.cpp",
        "owner": "Phase 6",
    },
    "view-core-paint-waveform": {
        "rules": ["no-audio-symbols"],
        "pattern": rf"^{_NS}::view::painters::paint_waveform\(",
        "file": "core/view/src/control_painters.cpp",
        "owner": "Phase 6",
    },
    "design-import-level-display-binding": {
        "rules": ["no-audio-symbols"],
        "pattern": rf"^{_NS}::view::(?:NativeImportBindingContext::bind_level_display|bind_imported_level_display)\(",
        "file": "core/view/src/design_import_legacy_registry.cpp",
        "owner": "Phase 6",
    },
    "design-import-deprecated-bind-virtuals": {
        "rules": ["no-audio-symbols", "name-only-forward-declarations"],
        "pattern": rf"^{_NS}::view::NativeImportBindingContext::(?:bind_meter|bind_waveform_display)\(",
        "file": "core/view/include/pulp/view/design_import.hpp",
        "owner": "Phase 6",
    },
}
# The plug-in host used to be a Pulp-kept definition. The 2026-11-20 owner
# decision moves its factories into Vellum, so the installed package must now
# export both create overloads and the registry functions. Any other packaged
# reference to those names still fails no-pulp-kept-references.
REFERENCE_DEBTS = {
    "view-core-plugin-view-host-declarations": {
        "rules": ["no-pulp-kept-references"],
        "pattern": rf"^{_NS}::view::(?:PluginViewHost::(?:create|set_factory|clear_factory|has_factory)"
                   r"|register_platform_plugin_view_host)\(",
        "file": "core/view/include/pulp/view/plugin_view_host.hpp",
        "owner": "Phase 6",
    },
}
PLUGIN_VIEW_HOST_EXPORTS = (
    rf"^{_NS}::view::PluginViewHost::create\({ _NS}::view::View&, { _NS}::view::PluginViewHost::Size\){_COLD}$",
    rf"^{_NS}::view::PluginViewHost::create\({ _NS}::view::View&, { _NS}::view::PluginViewHost::Options const&\){_COLD}$",
    rf"^{_NS}::view::PluginViewHost::set_factory\(",
    rf"^{_NS}::view::PluginViewHost::clear_factory\(",
    rf"^{_NS}::view::PluginViewHost::has_factory\(",
    rf"^{_NS}::view::register_platform_plugin_view_host\(\)",
)


def has_complete_plugin_view_host_exports(symbols: list[str]) -> bool:
    # A cold part alone is not the function.
    symbols = [symbol for symbol in symbols if not re.search(rf"{_COLD_PART}$", symbol)]
    return all(any(re.search(pattern, symbol) for symbol in symbols)
               for pattern in PLUGIN_VIEW_HOST_EXPORTS)


# Headers of Pulp's view-audio target and its Pulp-kept siblings: the
# audio/ subtree, the meter/waveform/spectrum family and the named widgets.
# The recorded Linux and Windows view-core closures include view/midi_learn_menu.hpp.
AUDIO_HEADER = re.compile(
    rf"(?:^|/){_INC}/view/(?!midi_learn_menu\.hpp\Z)(?:audio/|(?:widgets/)?(?:"
    r"audio\w*|meter\w*|level_display\w*|spectrum\w*|visuali[sz]\w*|waveform\w*"
    r"|eq_curve_view|midi_\w+|musical_typing_keyboard\w*|plugin_manager_panel"
    r"|sample_asset_drop_target|step_grid_view|graph_editor_view"
    r"|register_audio_widgets|hosted_editor_attachment)\.h\w*\Z)"
)
VIEW_HEADER = re.compile(rf"(?:^|/){_INC}/view/")
# Demangled view-audio symbols: the widget classes and their registration.
AUDIO_SYMBOL = re.compile(
    rf"\b{_NS}::view::(?:\w+::)*(?:"
    r"Meter|LevelDisplay|WaveformView|Waveform\w*|Spectrum\w*|Visualiz\w*"
    r"|EqCurveView|AudioBridge|AudioInspector\w*|MidiBinding|MidiKeyboard\w*"
    r"|MusicalTypingKeyboard\w*|StepGridView|GraphEditorView|PluginManagerPanel"
    r"|SampleAssetDropTarget|HostedEditorAttachment|register_audio_widgets"
    r"|bind_meter|bind_waveform_display)\b"
)
FORWARD_DECLARED = re.compile(rf"\b{_NS}::view::(?:Meter|WaveformView|\w+::bind_meter|\w+::bind_waveform_display)\b")
VIEW_SYMBOL = re.compile(rf"\b{_NS}::view::")
# Namespaces the pulp-view-audio target owns: its own widgets and the product
# subsystems it links. Every other floor symbol is an inline definition the
# archive shares with any user of canvas, runtime or the C++ library.
_VIEW_AUDIO_AREAS = r"(?:view|audio|signal|midi|music|format|host|gpu_audio|content)"
VIEW_AUDIO_OWNED = re.compile(rf"\b{_NS}::{_VIEW_AUDIO_AREAS}::")
# The pulp-view-audio archive is Pulp's own build, so it always spells Pulp's
# namespace, while a renamed package spells the same definition under another
# root. The floor is read in the archive's spelling, and an image symbol is
# respelled into it (canonical) before it is compared, so a renamed
# definition still meets its archive counterpart.
ARCHIVE_NAMESPACE = "pulp"
ARCHIVE_VIEW_AUDIO_OWNED = re.compile(rf"\b{re.escape(ARCHIVE_NAMESPACE)}::{_VIEW_AUDIO_AREAS}::")
_ROOT_QUALIFIER = re.compile(rf"\b{_NS}::")
# One declaration demangles differently on each platform: the NDK's libc++ uses
# std::__ndk1, its symbols may carry an ABI tag, and a 64-bit integer is `long`
# on Linux and Android but `long long` on Apple. The archive is an Apple build.
ARCHIVE_ABI_TAG = re.compile(r"\[abi:[^\]]*\]")


def canonical(name: str) -> str:
    """A demangled symbol with every root namespace spelled as the archive spells it."""
    return _ROOT_QUALIFIER.sub(f"{ARCHIVE_NAMESPACE}::", name)


def platform_neutral(name: str) -> str:
    """A canonical symbol without the spellings that differ between platforms."""
    name = ARCHIVE_ABI_TAG.sub("", canonical(name))
    return name.replace("std::__ndk1::", "std::__1::").replace("long long", "long")
# Any packaged header include and any packaged symbol: the evidence that the
# consumer used the package at all.
PACKAGE_INCLUDE = re.compile(rf"{_INC}/")
PACKAGE_SYMBOL = re.compile(rf"{_NS}::")
# The floor reads strength with nm_symbols.py and class ownership with
# rtti_ownership.py, both vendored byte for byte from Pulp (*.pin.json). Apple's
# nm prints a Mach-O weak definition with a strong letter, so weakness comes
# from `nm -g -m` there and from the W/V letters on ELF (nm_symbols.strength).
# A strong definition is every defined type except a weak-only one, so GNU
# unique (u) and indirect (i) definitions stay in the floor.
sys.path.append(str(Path(__file__).resolve().parent))
import nm_symbols  # noqa: E402
import pe_symbols  # noqa: E402
import rtti_ownership  # noqa: E402


# Packaged mirror libraries on every platform, shared and static.
LIBRARY_GLOBS = ("*.dylib", "*.so", "*.so.*", "*.a", "*.dll")
# What an image must be built for: the Mach-O build platform of each iOS SDK,
# whose symbols are the same for a device and a simulator, and the ELF machine
# of each Android one.
IOS_BUILD_PLATFORMS = {"ios-device-arm64": "2", "ios-simulator-arm64": "7"}
MACHO_ARM64 = "16777228"  # CPU_TYPE_ARM64, as otool -h prints it
ANDROID_MACHINES = {"android-arm64-v8a": 183, "android-x86_64": 62}
ARCHIVE_INDEX = re.compile(r"__\.SYMDEF.*")  # the archive's own symbol table, not an object


# Mach-O universal headers (FAT_MAGIC, FAT_MAGIC_64), big-endian on disk.
FAT_MAGIC = (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf")


class EvidenceError(RuntimeError):
    pass


def packages_view_source(receipt: dict[str, Any]) -> bool:
    """Whether the package carries Pulp view source, read from the receipt's
    file rows rather than from unit names, which are free text."""
    files = receipt.get("files")
    if not isinstance(files, list) or not files or not all(
            isinstance(row, dict) and isinstance(row.get("pulp_path"), str) for row in files):
        raise EvidenceError("the export receipt lists no file rows with a pulp_path")
    return any(row["pulp_path"].startswith("core/view/") for row in files)


def compile_command_findings(commands: list[dict[str, Any]]) -> list[str]:
    findings = []
    for entry in commands:
        text = entry.get("command") or " ".join(entry.get("arguments", []))
        for guard in GUARDS:
            if re.search(rf"-D\s*{guard}\b", text) or guard in text:
                findings.append(f"{entry.get('file')}: compile command defines or names {guard}")
    return findings


def package_definition_findings(package_files: Iterable[tuple[str, str]]) -> list[str]:
    findings = []
    for name, text in package_files:
        for guard in GUARDS:
            if name.endswith(".cmake") and guard in text:
                findings.append(f"{name}: exported package names {guard}")
            elif re.search(rf"^\s*#\s*define\s+{guard}\b", text, re.M):
                findings.append(f"{name}: header defines {guard}")
    return findings


def depfile_includes(text: str) -> list[str]:
    """Paths a make-style depfile lists, with continuations joined."""
    joined = text.replace("\\\n", " ")
    _, *fields = re.split(r":(?=\s|$)", joined, maxsplit=1)
    deps = fields[0] if fields else ""
    return [token.replace("\\ ", " ") for token in re.split(r"(?<!\\)\s+", deps.strip()) if token]


def ninja_deps(text: str) -> dict[str, list[str]]:
    """Parse `ninja -t deps`: an output line, then its indented inputs."""
    deps: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith((" ", "\t")):
            if current is None:
                raise EvidenceError("ninja deps listing starts with an input")
            deps[current].append(line.strip())
        else:
            current = line.split(": #deps", 1)[0]
            if "(VALID)" not in line:
                raise EvidenceError(f"ninja deps for {current} are stale")
            deps[current] = []
    return deps


def consumer_dependencies(build: Path, *, windows: bool = False) -> dict[str, list[str]]:
    """Every header each consumer translation unit read, per object file.

    Ninja folds compiler depfiles into its deps log and deletes them, so a
    Ninja build is read through `ninja -t deps`; other generators leave the
    depfiles next to the objects.
    """
    suffix = ".obj" if windows else ".o"
    if (build / ".ninja_deps").is_file():
        ninja = shutil.which("ninja")
        if not ninja:
            raise EvidenceError("the consumer was built with Ninja, but ninja is not on PATH")
        listed = subprocess.run([ninja, "-C", str(build), "-t", "deps"],
                                capture_output=True, text=True, check=False)
        if listed.returncode:
            raise EvidenceError(f"ninja -t deps failed: {listed.stderr.strip()}")
        return {name: inputs for name, inputs in ninja_deps(listed.stdout).items()
                if name.lower().endswith(suffix)}
    return {
        path.relative_to(build).as_posix(): depfile_includes(path.read_text(encoding="utf-8"))
        for path in sorted(build.rglob(f"*{suffix}.d"))
    }


def header_findings(depfiles: dict[str, list[str]], package_headers: Iterable[str]) -> list[str]:
    findings = []
    for depfile, includes in sorted(depfiles.items()):
        for include in includes:
            if AUDIO_HEADER.search(include):
                findings.append(f"{depfile}: consumer includes view-audio header {include}")
    for header in package_headers:
        if AUDIO_HEADER.search(header):
            findings.append(f"package ships view-audio header {header}")
    return findings


def floor_strength(listing: str, darwin_listing: str | None = None) -> tuple[set[str], set[str]]:
    """(strong, weak-only) mangled definitions of an archive.

    `listing` is `nm -g -P` text and `darwin_listing` its `nm -g -m` text on
    Mach-O. Strong is every defined symbol (nm_symbols.defined_any) that is not
    weak-only (nm_symbols.strength).
    """
    _, weak = nm_symbols.strength(listing, darwin_listing)
    return nm_symbols.defined_any(listing) - weak, weak


class ViewAudioFloor(frozenset):
    """Demangled view-audio-owned symbols an archive defines strongly, plus the
    classes it owns (rtti_ownership.owned_classes)."""

    owned_classes: frozenset[str] = frozenset()


def owning_symbols(listing: str, strong: set[str]) -> set[str]:
    """The strong definitions that make an archive the owner of a class.

    GNU unique (`u`) is how GCC emits a static inside an inline function on
    ELF. It is vague linkage, like W/V, and Mach-O marks the same symbol weak:
    every archive that compiles the header has a copy, so it owns nothing. It
    is still a definition, so it stays in the floor.
    """
    unique = {name for _, name, kind in nm_symbols.entries(listing) if kind == "u"}
    return strong - (unique - nm_symbols.defined_strong(listing))


def build_floor(listing: str, darwin_listing: str | None = None) -> ViewAudioFloor:
    strong, _ = floor_strength(listing, darwin_listing)
    try:
        names = rtti_ownership.demangle(strong)
    except rtti_ownership.DemangleError as error:
        raise EvidenceError(str(error)) from error
    floor = ViewAudioFloor(platform_neutral(name) for name in names.values()
                           if ARCHIVE_VIEW_AUDIO_OWNED.search(canonical(name)))
    owning = owning_symbols(listing, strong)
    owned = rtti_ownership.owned_classes(owning, names)
    # A strong vtable or typeinfo is emitted only where the class is defined.
    owned |= {cls for cls in (rtti_ownership.rtti_class(names[symbol]) for symbol in owning) if cls}
    floor.owned_classes = frozenset(platform_neutral(cls) for cls in owned)
    return floor


def floor_hit(name: str, floor: set[str]) -> bool:
    """Whether a demangled image symbol is view-audio code under `floor`,
    whichever root and platform spelling the image uses."""
    neutral = platform_neutral(name)
    if neutral in floor or canonical(name) in floor:
        return True
    cls = rtti_ownership.rtti_class(neutral)
    return bool(cls) and cls in getattr(floor, "owned_classes", ()) and not rtti_ownership.never_flagged(cls)


def view_audio_floor(archive: Path) -> ViewAudioFloor:
    """The floor of the pulp-view-audio archive (build_floor)."""
    nm = shutil.which("nm")
    if not nm:
        raise EvidenceError("nm is required")
    listed = subprocess.run([nm, "-A", "-P", "-g", str(archive)], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", check=False)
    if listed.returncode:
        raise EvidenceError(f"nm failed on {archive}: {listed.stderr.strip()}")
    darwin = subprocess.run([nm, "-g", "-m", str(archive)], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", check=False)
    floor = build_floor(listed.stdout, darwin.stdout if darwin.returncode == 0 else None)
    if not floor:
        # An empty floor would make the check pass vacuously.
        raise EvidenceError(f"{archive} defines no view-audio-owned symbol")
    return floor


def matching_debt(name: str, rule: str, debts: dict[str, dict[str, Any]]) -> str | None:
    """The declared debt that answers `rule` for `name`, if any."""
    for debt, entry in sorted(debts.items()):
        if rule in entry["rules"] and re.search(entry["pattern"], name):
            return debt
    return None


def symbol_report(symbols: dict[str, list[str]], *, view_unit_packaged: bool,
                  floor: set[str] | None = None,
                  name_debts: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Failing audio and forward-declaration hits, and the hits declared debts answer.

    A floor or owned-RTTI hit always fails. With a floor, a hit only the
    audio-name pattern makes, and any forward-declaration hit, is moved under
    the first declared debt whose pattern and rule match it.
    """
    if floor is None and view_unit_packaged:
        raise EvidenceError(
            "a package with view source needs the pulp-view-audio archive (--view-audio-archive)")
    debts = name_debts or {}
    audio: list[str] = []
    forward: list[str] = []
    answered: dict[str, list[str]] = {debt: [] for debt in debts}
    for image, names in sorted(symbols.items()):
        for name in names:
            label = f"{image}: {name}"
            if any(re.search(pattern, name) for pattern in PLUGIN_VIEW_HOST_EXPORTS):
                continue
            if floor is not None:
                if floor_hit(name, floor):
                    audio.append(label)
                elif AUDIO_SYMBOL.search(name):
                    debt = matching_debt(name, "no-audio-symbols", debts)
                    (answered[debt] if debt else audio).append(label)
            elif VIEW_SYMBOL.search(name) or VIEW_AUDIO_OWNED.search(name):
                audio.append(label)
            if FORWARD_DECLARED.search(name):
                debt = matching_debt(name, "name-only-forward-declarations", debts)
                if debt:
                    if label not in answered[debt]:
                        answered[debt].append(label)
                else:
                    forward.append(label)
    return {"audio": audio, "forward": forward, "debts": answered}


def symbol_findings(symbols: dict[str, list[str]], *, view_unit_packaged: bool,
                    floor: set[str] | None = None,
                    name_debts: dict[str, dict[str, Any]] | None = None) -> tuple[list[str], list[str]]:
    report = symbol_report(symbols, view_unit_packaged=view_unit_packaged, floor=floor,
                           name_debts=name_debts)
    return report["audio"], report["forward"]


def demangle(names: list[str]) -> list[str]:
    """Demangled `names`, in order, through the one vendored demangler.

    rtti_ownership.demangle normalises Mach-O `__Z` names, always passes `-n`,
    and proves the read with a control in the same batch, so it works on ELF
    and on every Apple c++filt release alike.
    """
    if not names:
        return []
    try:
        mapping = rtti_ownership.demangle(set(names))
    except rtti_ownership.DemangleError as error:
        raise EvidenceError(f"cannot demangle image symbols: {error}") from error
    return [mapping[name] for name in names]


def object_listings(path: Path, listing: str) -> list[str]:
    """What `otool` lists for each object of `path`. No member of an archive may be missing."""
    if path.suffix == ".a":
        ar = shutil.which("ar")
        if not ar:
            raise EvidenceError("ar is required for an iOS SDK")
        members = subprocess.run([ar, "-t", str(path)], capture_output=True, text=True, check=False)
        if members.returncode:
            raise EvidenceError(f"ar failed on {path}: {members.stderr.strip()}")
        expected = [name for name in members.stdout.splitlines() if not ARCHIVE_INDEX.fullmatch(name)]
        # A member's name may hold parentheses itself, so only the archive's path splits the listing.
        _, *parts = re.split(rf"^{re.escape(str(path))}\((.*)\):$", listing, flags=re.M)
        names, objects = parts[::2], parts[1::2]
        if names != expected:
            raise EvidenceError(f"{path}: otool did not list every member as an object")
    else:
        objects = [listing]
    if not objects:
        raise EvidenceError(f"{path} holds no object")
    if len(re.findall(r"^Mach header$", listing, re.M)) != len(objects):
        raise EvidenceError(f"{path}: otool listed a Mach header that belongs to no object")
    return objects


def check_image_target(path: Path, target: str) -> None:
    """Refuse an iOS or Android image that was built for another platform or processor."""
    if target in ANDROID_MACHINES:
        header = path.read_bytes()[:20]
        if header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != ANDROID_MACHINES[target]:
            raise EvidenceError(f"{path} is not built for {target}")
        return
    with path.open("rb") as stream:
        if stream.read(4) in FAT_MAGIC:  # otool would list one of its architectures only
            raise EvidenceError(f"{path} is not built for {target}: it holds several architectures")
    otool = shutil.which("otool")
    if not otool:
        raise EvidenceError("otool is required for an iOS SDK")
    listed = subprocess.run([otool, "-hl", str(path)], capture_output=True, text=True, check=False)
    if listed.returncode:
        raise EvidenceError(f"otool failed on {path}: {listed.stderr.strip()}")
    for commands in object_listings(path, listed.stdout):
        if (re.findall(r"^\s*platform (\S+)$", commands, re.M) != [IOS_BUILD_PLATFORMS[target]]
                or re.findall(r"^\s*0xfeedfac[ef]\s+(\d+)\s", commands, re.M) != [MACHO_ARM64]):
            raise EvidenceError(f"{path} is not built for {target}")


def symbol_lines(listing: str, *, archive: bool = False) -> list[str]:
    """The names of an `nm -j` listing, without the member headers of an archive.

    A header is a line that ends in a colon after an empty one. A symbol can end in a colon too.
    """
    lines = [line.strip() for line in listing.splitlines()]
    return [line for previous, line in zip(["", *lines], lines)
            if line and not (archive and not previous and line.endswith(":"))]


def slice_flags(path: Path) -> list[list[str]]:
    """The nm flags that read each slice of `path`.

    Apple's nm lists only the host's slice of a universal image, so the others
    would pass unread. A single-architecture image needs no flag.
    """
    with path.open("rb") as image:
        if image.read(4) not in FAT_MAGIC:
            return [[]]
    lipo = shutil.which("lipo")
    if not lipo:
        raise EvidenceError("lipo is required to read a universal image")
    listed = subprocess.run([lipo, "-archs", str(path)], capture_output=True, text=True, check=False)
    if listed.returncode or not listed.stdout.split():
        raise EvidenceError(f"lipo failed on {path}: {listed.stderr.strip()}")
    return [["-arch", arch] for arch in listed.stdout.split()]


def nm_names(path: Path, *flags: str) -> list[str]:
    nm = shutil.which("nm")
    if not nm:
        raise EvidenceError("nm is required")
    # -j lists every defined and undefined symbol name, one per line.
    listed = subprocess.run([nm, *flags, "-j", str(path)], capture_output=True, text=True, check=False)
    if listed.returncode:
        raise EvidenceError(f"nm failed on {path}: {listed.stderr.strip()}")
    return symbol_lines(listed.stdout, archive=path.suffix == ".a")


def image_symbols(path: Path) -> list[str]:
    """Demangled symbols of `path`, those only a later slice lists included."""
    slices = [nm_names(path, *flags) for flags in slice_flags(path)]
    if not all(slices):
        raise EvidenceError(f"a slice of {path} lists no symbols")
    names = list(slices[0])
    for others in slices[1:]:
        seen = set(names)
        names += [name for name in others if name not in seen]
    return [line for line in demangle(names) if line]


def image_defined_symbols(path: Path) -> list[str]:
    """Demangled symbols every slice of `path` defines for other binaries to link.

    This serves only checks that require a symbol; forbidden symbols are read
    with `image_symbols`, which reports what any slice lists. `-g` leaves out
    local definitions, which only `path` itself can use. Undefined names are not
    subtracted: one member of an archive may reference what another defines.
    """
    slices = [nm_names(path, *flags, "-g", "--defined-only") for flags in slice_flags(path)]
    everywhere = set(slices[0]).intersection(*slices[1:])
    return [line for line in demangle([name for name in slices[0] if name in everywhere]) if line]


def shipped_debt_headers(prefix: Path) -> dict[str, list[Path]]:
    """Each debt's header as the package ships it, under an include root."""
    shipped: dict[str, list[Path]] = {}
    for debt, spellings in DEBT_SPELLINGS.items():
        shipped[debt] = sorted(
            path for path in prefix.rglob(Path(DEBT_HEADERS[debt]).name)
            if path.is_file() and any(path.as_posix().endswith(f"/include/{header}") for header in spellings)
        )
    return shipped


def write_debt_probe(prefix: Path, output: Path) -> list[str]:
    """Write a translation unit that includes every shipped debt header.

    Generated from DEBTS so the probe cannot drift from the debts the proof
    names. With no debt header in the package it includes nothing.
    """
    included = sorted({
        header
        for debt, paths in shipped_debt_headers(prefix).items()
        for header in DEBT_SPELLINGS[debt]
        if any(path.as_posix().endswith(f"/include/{header}") for path in paths)
    })
    lines = [
        "// Generated by tools/mirror/verify_mirror_inertness.py --write-debt-probe.",
        "// Compiles every Phase-6 debt header the installed package ships.",
    ]
    lines += [f"#include <{header}>" for header in included]
    if not included:
        lines.append("// The package ships no debt header.")
    lines.append("")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines), encoding="utf-8")
    return included


def resolved(path: str, base: Path) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        return candidate.resolve()
    except OSError:
        return candidate


def windows_images(images: list[Path], consumer_build: Path, depfiles: dict[str, list[str]],
                   archive: Path | None, target: str) -> tuple[dict[str, list[str]], dict[str, list[str]], ViewAudioFloor | None]:
    dumpbin = shutil.which("dumpbin")
    if not dumpbin:
        raise EvidenceError("dumpbin from the MSVC toolchain is required")
    try:
        parsed = {}
        for path in images:
            try:
                parsed[path] = pe_symbols.PEImage(path.read_bytes(), target)
            except pe_symbols.WindowsSymbolError as error:
                raise EvidenceError(f"{path}: {error}") from error
        consumer, *libraries = images
        if parsed[consumer].dll or any(not parsed[path].dll for path in libraries):
            raise EvidenceError("expected a PE executable consumer and PE DLL libraries")
        by_name = {path.name.lower().encode("ascii"): parsed[path] for path in libraries}
        installed_imports = set()
        for library, target in parsed[consumer].imports:
            if library in by_name:
                exports = by_name[library].exports
                if isinstance(target, int):
                    installed_imports.update(exports.get(target, ()))
                elif any(target in names for names in exports.values()):
                    installed_imports.add(target)
        floor = None
        if archive is not None:
            _, strong = pe_symbols.coff_symbols(archive, dumpbin)
            names = pe_symbols.demangle(strong, MIRROR_ROOTS["namespace"])
            floor = ViewAudioFloor(platform_neutral(name) for name in names.values()
                                   if ARCHIVE_VIEW_AUDIO_OWNED.search(canonical(name)))
            floor.owned_classes = frozenset(
                platform_neutral(owner) for name in names.values()
                if (owner := rtti_ownership.member_owner(name)))
            if not floor:
                raise EvidenceError(f"{archive} defines no view-audio-owned COFF symbol")

        objects = set()
        for output in depfiles:
            obj = resolved(output.replace("\\", "/").removesuffix(".d"), consumer_build)
            defined, _ = pe_symbols.coff_symbols(obj, dumpbin)
            objects.update(defined)
        raw_symbols = {}
        for path, pe in parsed.items():
            raw_symbols[path] = (set().union(*pe.exports.values()) | pe.references(by_name)
                                 | pe.type_descriptors)
        raw_symbols[consumer].update(objects)
        decoded = pe_symbols.demangle(set().union(installed_imports, *raw_symbols.values()),
                                      MIRROR_ROOTS["namespace"])
        if not any(PACKAGE_SYMBOL.search(decoded[name]) for name in installed_imports):
            raise EvidenceError("the consumer image imports no symbol from the installed mirror DLLs")
        return (
            {path.name: sorted({decoded[name] for name in names}) for path, names in raw_symbols.items()},
            {path.name: sorted({decoded[name] for name in parsed[path].definitions}) for path in libraries},
            floor,
        )
    except pe_symbols.WindowsSymbolError as error:
        raise EvidenceError(str(error)) from error


def verify(prefix: Path, consumer_build: Path, image: Path,
           view_audio_archive: Path | None = None,
           install_libdir: str = "lib", *, target: str | None = None) -> dict[str, Any]:
    mirror = prefix / "mirror"
    if not (mirror / "lib/cmake/VellumMirror").is_dir():
        raise EvidenceError(f"{prefix} has no packaged mirror units")
    receipts = sorted((mirror / "share/provenance").glob("*.json"))
    if len(receipts) != 1:
        raise EvidenceError("the package must carry exactly one export receipt")
    receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
    units = sorted(unit["name"] for unit in receipt.get("units", []))
    view_unit_packaged = packages_view_source(receipt)

    manifest = prefix / "share/vellum/runtime-images.json"
    try:
        runtime = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else None
        provider_path = runtime["provider"] if runtime is not None else None
        if manifest.exists() and (not isinstance(provider_path, str) or not provider_path):
            raise ValueError("missing provider path")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise EvidenceError(f"invalid SDK runtime image manifest: {error}") from error
    windows_manifest = provider_path is not None and Path(provider_path).suffix.lower() == ".dll"
    windows = target in pe_symbols.MACHINES if target is not None else windows_manifest
    static = target in IOS_BUILD_PLATFORMS
    if target is not None and not (windows or static or target in ANDROID_MACHINES
                                   or target.partition("-")[0] in {"darwin", "linux"}):
        raise EvidenceError(f"unknown SDK target {target!r}")
    if static != (provider_path is not None and Path(provider_path).suffix == ".a") \
            or static != (runtime is not None and runtime.get("linkage") == "static"):
        raise EvidenceError("SDK target and runtime image manifest disagree on the static iOS layout")
    if windows != windows_manifest:
        raise EvidenceError("SDK target and runtime image manifest disagree on the Windows layout")

    commands_path = consumer_build / "compile_commands.json"
    try:
        commands = json.loads(commands_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise EvidenceError(f"consumer compile commands are unreadable: {error}") from error
    if not commands:
        raise EvidenceError("consumer has no compile commands")
    depfiles = consumer_dependencies(consumer_build, windows=windows)
    if windows:
        depfiles = {name: [path.replace("\\", "/") for path in paths] for name, paths in depfiles.items()}
    if len(depfiles) < len(commands) or not all(depfiles.values()):
        raise EvidenceError("not every consumer translation unit left a depfile")
    if not any(PACKAGE_INCLUDE.search(include) for includes in depfiles.values() for include in includes):
        raise EvidenceError("consumer depfiles name no packaged header; the consumer did not use the package")

    package_files = []
    package_headers = []
    for path in sorted(item for item in prefix.rglob("*") if item.is_file()):
        relative = path.relative_to(prefix).as_posix()
        if path.suffix in {".cmake", ".h", ".hh", ".hpp", ".hxx", ".inc", ".ipp"}:
            package_files.append((relative, path.read_text(encoding="utf-8", errors="replace")))
        if path.suffix in {".h", ".hh", ".hpp", ".hxx"}:
            package_headers.append(relative)
    libraries = {path for pattern in LIBRARY_GLOBS for path in (mirror / "lib").glob(pattern)}
    if windows:
        dll_dir = mirror / "bin"
        if not dll_dir.is_dir():
            raise EvidenceError("the Windows SDK has no mirror/bin directory")
        libraries.update(path for path in dll_dir.iterdir() if path.is_file() and path.suffix.lower() == ".dll")
        for unit in ("canvas", "foundation", "state-core"):
            path = runtime.get(unit)
            if (not isinstance(path, str) or (prefix / path).parent != mirror / "bin"
                    or prefix / path not in libraries):
                raise EvidenceError(f"the Windows runtime image manifest names no installed {unit} DLL")
    if not libraries:
        raise EvidenceError("the package carries no mirror libraries")
    if static:
        # A consumer links these into its own binary, from any directory a target
        # names, so each one in the SDK is inspected.
        libraries.update(path for pattern in LIBRARY_GLOBS for path in prefix.rglob(pattern) if not path.is_dir())
    if provider_path is not None:
        provider = prefix / provider_path
        provider_dir = "bin" if windows else install_libdir
        if provider.parent != prefix / provider_dir or not provider.is_file():
            raise EvidenceError(f"the package carries no provider at {provider}")
        libraries.add(provider)
    else:
        libraries.update(
            path for suffix in (".dylib", ".so")
            if (path := prefix / install_libdir / f"libvellum-skia-dawn-provider{suffix}").is_file()
        )
    images = [image, *sorted(libraries)]
    basenames = [path.name.lower() if windows else path.name for path in images]
    if len(set(basenames)) != len(images):
        raise EvidenceError("SDK mirror inspection has duplicate image basenames")
    if static or target in ANDROID_MACHINES:
        for path in images:
            check_image_target(path, target)
    if windows:
        symbols, defined_symbols, floor = windows_images(
            images, consumer_build, depfiles, view_audio_archive, target or "windows-x64")
    else:
        symbols = {path.name: image_symbols(path) for path in images}
        defined_symbols = {path.name: image_defined_symbols(path) for path in libraries}
        floor = view_audio_floor(view_audio_archive) if view_audio_archive else None
    for path in images:
        if not symbols[path.name]:
            raise EvidenceError(f"{path} lists no symbols")
    if not any(PACKAGE_SYMBOL.search(name) for name in symbols[image.name]):
        raise EvidenceError("the consumer image references no packaged symbol")

    # A shipped debt header proves nothing unless a consumer compiled it.
    compiled: dict[Path, list[str]] = {}
    for depfile, includes in depfiles.items():
        for include in includes:
            compiled.setdefault(resolved(include, consumer_build), []).append(depfile)
    debt_records = {}
    for debt, headers_shipped in shipped_debt_headers(prefix).items():
        compiled_by: list[str] = []
        for header in headers_shipped:
            users = compiled.get(header.resolve(), [])
            if not users:
                raise EvidenceError(
                    f"package ships {header.relative_to(prefix).as_posix()} ({debt}), "
                    "but no consumer translation unit compiled it")
            compiled_by.extend(users)
        debt_records[debt] = {
            "header": DEBTS[debt],
            "header_in_package": bool(headers_shipped),
            "compiled_by": sorted(set(compiled_by)),
        }

    definition = compile_command_findings(commands) + package_definition_findings(package_files)
    headers = header_findings(depfiles, package_headers)
    report = symbol_report(symbols, view_unit_packaged=view_unit_packaged, floor=floor,
                           name_debts=NAME_DEBTS)
    audio_symbols, forward_symbols = report["audio"], report["forward"]
    referenced = {
        debt: [f"{name}: {symbol}" for name, names in sorted(symbols.items()) if name != image.name
               for symbol in names if re.search(entry["pattern"], symbol)
               and not any(re.search(pattern, symbol) for pattern in PLUGIN_VIEW_HOST_EXPORTS)]
        for debt, entry in REFERENCE_DEBTS.items()
    }
    pulp_kept_references = [hit for hits in referenced.values() for hit in hits]
    # An export counts only where a packaged library defines it: a library
    # that merely references the symbol does not provide it.
    symbols_every_slice_defines = [symbol for names in defined_symbols.values() for symbol in names]
    host_exports = [symbol for symbol in symbols_every_slice_defines
                    if any(re.search(pattern, symbol) for pattern in PLUGIN_VIEW_HOST_EXPORTS)]
    checks = {
        "no-widgets-gate-definition": not definition,
        "no-audio-headers": not headers,
        "no-audio-symbols": not audio_symbols,
        "name-only-forward-declarations": not forward_symbols,
        "no-pulp-kept-references": not pulp_kept_references,
        "plugin-view-host-exports": has_complete_plugin_view_host_exports(host_exports),
    }
    return {
        "schema": SCHEMA,
        "inert": all(checks.values()),
        "export_id": receipt.get("export_id"),
        "pulp_sha": receipt.get("pulp_sha"),
        "mirror_sha": receipt.get("mirror_sha"),
        "packaged_units": units,
        "debts": debt_records,
        "name_debts": {
            debt: dict(NAME_DEBTS[debt], matched=len(hits), symbols=hits)
            for debt, hits in report["debts"].items()
        } | {
            debt: dict(REFERENCE_DEBTS[debt], matched=len(hits), symbols=hits)
            for debt, hits in referenced.items()
        },
        "symbol_rule": (
            "view_audio_symbol_floor" if floor is not None
            else "no pulp::view or product-namespace symbol (no view source packaged)"
        ),
        "checks": checks,
        "evidence": {
            "compile_commands": len(commands),
            "depfiles": len(depfiles),
            "package_headers": len(package_headers),
            "view_headers_in_package": sum(1 for h in package_headers if VIEW_HEADER.search(h)),
            "images": {name: len(names) for name, names in symbols.items()},
            "view_audio_floor_symbols": len(floor) if floor is not None else None,
        },
        "findings": {
            "no-widgets-gate-definition": definition,
            "no-audio-headers": headers,
            "no-audio-symbols": audio_symbols,
            "name-only-forward-declarations": forward_symbols,
            "no-pulp-kept-references": pulp_kept_references,
            "plugin-view-host-exports": host_exports,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--prefix", type=Path, required=True, help="installed SDK CMake prefix")
    parser.add_argument("--write-debt-probe", type=Path, metavar="CPP",
                        help="write the translation unit that compiles every shipped debt header, then exit")
    parser.add_argument("--target", help="verified SDK target")
    parser.add_argument("--consumer-build", type=Path)
    parser.add_argument("--image", type=Path, help="the linked consumer executable")
    parser.add_argument("--view-audio-archive", type=Path,
                        help="Pulp's view-audio archive (the target's MSVC .lib on Windows); required with view source")
    parser.add_argument("--install-libdir", default="lib",
                        help="library directory relative to the installed prefix (default: lib)")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.write_debt_probe:
        included = write_debt_probe(args.prefix.resolve(), args.write_debt_probe)
        print(json.dumps({"debt_probe": str(args.write_debt_probe), "includes": included}))
        return 0
    if not args.consumer_build or not args.image:
        parser.error("--consumer-build and --image are required to verify")
    try:
        proof = verify(args.prefix.resolve(), args.consumer_build.resolve(), args.image.resolve(),
                       args.view_audio_archive.resolve() if args.view_audio_archive else None,
                       args.install_libdir, target=args.target)
    except (OSError, EvidenceError) as error:
        print(f"vellum-mirror-inertness: unusable evidence: {error}", file=sys.stderr)
        return 2
    rendered = json.dumps(proof, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if proof["inert"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
