#!/usr/bin/env python3
"""Render SDK release notes from the finalizer's publication allowlist."""

import argparse
import fnmatch
import re
import tarfile
from collections.abc import Callable
from pathlib import Path
from zipfile import ZipFile


VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
RUN = r"[1-9][0-9]*-[1-9][0-9]*"
MACOS_SDK_MINIMUM = "13.3"
MACOS_CLI_MINIMUM = "15"
PLATFORM_MINIMUMS = {
    "macOS": f"{MACOS_SDK_MINIMUM}+ for SDK libraries, {MACOS_CLI_MINIMUM}+ for CLI and native app bundles",
    "Windows": "Windows 10+",
    "Linux": "Linux toolchain floor not declared",
    "iOS device": "iOS 16.3+",
    "iOS simulator": "iOS 16.3+",
    "Android": "API 26+",
    "Web/Wasm": "WebAssembly-capable browser",
}
# For a release that has the browser SDK. The others keep the line they were
# published with, because a retry renders their page again.
WEB_SDK_TARGET = "web-wasm32"
WEB_SDK_MINIMUM = "Tested with Chrome on macOS"
# From the first release whose x64 SDK is built on Ubuntu 22.04. A retry of an
# older release must render its published page without a change.
LINUX_MINIMUM_SINCE = (0, 2, 16)
# From here on the page is short: it names the main limits, and links KNOWN_LIMITS_PAGE for the rest.
# Published pages before it must render again without a change.
SHORT_PAGE_SINCE = (0, 2, 16)
KNOWN_LIMITS_PAGE = "docs/platforms/known-limits.md"
# The browser provides the graphics and page layout. Every other empty cell is a package that is planned.
NOT_APPLICABLE = frozenset({("Web/Wasm", "vellum-gpu-runtime"), ("Web/Wasm", "vellum-rmlui-sdk")})
LINUX_MINIMUMS = {
    "x64": "Ubuntu 22.04+",
    "arm64": "Ubuntu 24.04+",
}
PLATFORMS = (
    ("macOS", "arm64 (Apple silicon)", ("darwin-arm64",)),
    ("macOS", "x86_64 (Intel)", ("darwin-x64", "darwin-x86_64")),
    ("macOS", "Universal (arm64 and x86_64)", ("darwin-universal",)),
    ("Windows", "x64", ("windows-x64",)),
    ("Windows", "arm64", ("windows-arm64",)),
    ("Linux", "x64", ("linux-x64", "linux-x86_64")),
    ("Linux", "arm64", ("linux-arm64",)),
    ("iOS device", "arm64", ("ios-device-arm64",)),
    ("iOS simulator", "arm64", ("ios-simulator-arm64",)),
    ("Android", "arm64-v8a", ("android-arm64-v8a",)),
    ("Android", "x86_64", ("android-x86_64",)),
    ("Web/Wasm", "wasm32", (WEB_SDK_TARGET, "wasm32", "wasm32-simd")),
)
ARCHIVE_EXTENSIONS = ("tar.gz", "zip")
# Releases that ship without a parity record. This file runs on its own in the
# finalizer, so a test holds the list to verify_authority_expansion.py's.
NO_PARITY_CLAIM = frozenset({"v0.2.13", "v0.2.14", "v0.2.15", "v0.2.16", "v0.2.17"})
# What one release's notes say about its macOS SDK. Exact tags, because a retry
# must render a published release's notes again without a change.
MACOS_CHANGES = {
    "v0.2.13": (
        "Plug-ins built with different Vellum versions could mix up each other's graphics code when they ran in the same "
        "host. The GPU editor could be lost, or the host could crash. Plug-ins built with this release no longer do this; "
        "rebuild yours. Tested on Apple silicon beside v0.2.3 to v0.2.6, v0.2.8 and v0.2.12.",
        "The development hooks that `pulp ship` refuses are no longer in the release library.",
        "A GPU plug-in editor no longer has to register Dawn itself.",
        "Resizing a plug-in editor could abort a host that is linked against an older macOS SDK. This was seen with v0.2.12 "
        "and a VST3 plug-in in REAPER. A new test covers the cause.",
        "Plug-ins built with Pulp get these fixes with the Pulp release that contains this version.",
    ),
}
_MACOS_LIMITS = (
    "`pulp ship` in Pulp v1.309.0 still refuses a plug-in with a scripted editor (`UI_SCRIPT`), because of a "
    "development hook in Pulp's own code. That needs a newer Pulp release.",
    "Two plug-ins that both use older, different Vellum versions still have the problem described above until they "
    "are rebuilt.",
    "Different Vellum versions in one host were tested with small test plug-ins and with AU plug-ins, not with VST3 "
    "or CLAP. They were not tested in a DAW, on an Intel Mac or with editors built with RmlUi. Intel plug-ins were "
    "tested only under Rosetta and only beside v0.2.12.",
    "If the GPU hangs while an editor closes, the host can freeze until the system resets the GPU "
    "([issue 1585](https://github.com/Generous-Corp/vellum/issues/1585)).",
    "Do not close an editor or a window from inside one of its own callbacks: the program can crash. Close it "
    "after the callback has returned.",
    "If the host resizes the editor's `NSView` itself, the editor keeps its old size and `set_resize_callback()` "
    "is not called. Call `set_size()`.",
    "`PluginViewHost::set_idle_callback()` does nothing. Use your own timer for periodic work.",
    "Mouse-move events that a program sends through `-[NSWindow sendEvent:]` do not reach an editor unless the "
    "window sets `acceptsMouseMovedEvents`. Real pointer movement is not affected.",
    "On a canvas that cannot run shaders, a knob or fader that uses one is drawn on a solid block.",
    "A style changed only in `onParamChanged()`, `bindEvents()` or `setTimeout()` appears only when something else causes a "
    "repaint.",
    "A script that reads an asset, a font or a stored value at its top level opens, but cannot be reloaded.",
    "A hidden editor keeps GPU memory it no longer needs until it is destroyed, and a closed `WindowHost` window stays in memory "
    "until the process ends.",
)
MACOS_LIMITS = {
    # v0.2.14 inherits v0.2.13's waiver terms and the same verified macOS
    # limitations. Keep both exact tags so a retry renders each release's
    # published notes identically.
    "v0.2.13": _MACOS_LIMITS,
    # This release has no "Fixed on macOS" section, so spell out the
    # compatibility limitation instead of referring to text from v0.2.13.
    "v0.2.14": (
        _MACOS_LIMITS[0],
        "Two plug-ins that use older, different Vellum versions can mix up each other's graphics code in one host "
        "until they are rebuilt with this release.",
        *_MACOS_LIMITS[2:],
    ),
}
MACOS_LIMITS["v0.2.15"] = MACOS_LIMITS["v0.2.14"]
LINUX_LIMITS = (
    "The Linux SDK does not declare a toolchain floor beyond the tested Ubuntu runner. Check the producer's "
    "glibc and libstdc++ requirements before distributing it to another Linux distribution.",
    "The SDK has no app host, JavaScript app runtime, @vellum/ui, RmlUi package or design import tools. "
    "The `vellum` CLI cannot build, run, test, capture or package apps there, and it cannot import HTML or Claude Design files.",
    "The SDK also has no C interface to the app host, packaged Node runtime, design debug runner, service discovery "
    "library or timeline editor library, and it cannot decode Draco-compressed meshes.",
    "Linux plug-in editors are supported at display scale 1. Other X11 display scales are not qualified.",
    "Accessibility uses the SDK's libdbus-1.so.3 at runtime. A plug-in editor does not start that connection, "
    "so accessibility in plug-in editors remains a known limit.",
    "Plug-ins built with different Vellum versions can run in one host if the host loads them with RTLD_LOCAL, "
    "the default of dlopen. If it uses RTLD_GLOBAL, one plug-in can end up running the other's copy of Vellum.",
    "The SDK contains no color emoji font. Emoji are drawn with a font installed on the system, Noto Color Emoji first. "
    "Without a font that has them, they are missing. On Ubuntu, install `fonts-noto-color-emoji`.",
)
# Limits of one release's Linux SDK. A retry must render v0.2.14's published page
# without a change, so its page does not name this one.
LINUX_RELEASE_LIMITS = {
    "v0.2.15": (
        "A plug-in editor made with `PluginViewHost` takes mouse and wheel input, but you cannot type into its text "
        "fields. Nothing in it moves by itself, and the mouse cursor does not change shape.",
    ),
}
_WINDOWS_LIMITS = (
    "A plug-in editor made with `PluginViewHost` takes mouse, wheel and keyboard input and runs animations, but no "
    "dropped files. Text from an input method appears once it is committed, without a preview. Frames come from a "
    "timer, not from the display's refresh. A web view embedded in the editor gets no input.",
    "The SDK opens no windows of its own. `WindowHost::create()` returns null until your program supplies a host with "
    "`WindowHost::set_factory()`, `PopupWindow::open()` always returns null, and `SdlWindowHost` is not in the SDK.",
    "The static libraries use the static release runtime. Build your program with `/MT`; `/MD` and debug builds do not link.",
    "Your program needs the SDK's DLLs, its ICU data file and fonts beside it. `vellum_copy_windows_runtime` copies them.",
    "The SDK has no C interface to the app host, packaged Node runtime, design debug runner, service discovery library "
    "or timeline editor library, and it cannot decode Draco-compressed meshes.",
    "Drawing was tested with Microsoft's software graphics adapter, not on graphics hardware. Plug-in editors were not "
    "tested in a DAW.",
)
# Each Windows SDK states its limits on its own, because the two were tested differently.
WINDOWS_LIMITS = {
    "x64": (*_WINDOWS_LIMITS, "The tests ran on Windows Server 2022, not on Windows 10 or 11."),
    "arm64": (*_WINDOWS_LIMITS, "The GPU and plug-in editor tests did not run on ARM64. Only the check of the finished package draws there: it "
              "builds and runs small programs with the installed SDK."),
}
# What each short page says is new and was fixed, by exact tag.
# The named SDKs must all be in the release.
NEW_SDKS = {
    "v0.2.16": ("New: the first SDKs for iPhone, iPad and the iOS simulator.", {"iOS device arm64", "iOS simulator arm64"}),
    "v0.2.17": ("New: the first SDKs for Android.", {"Android arm64-v8a", "Android x86_64"}),
}
FIXED = {
    "v0.2.18": "Fixed on macOS: style changes from callbacks appear immediately. "
               "Scripts can reload after reading assets, checking fonts or reading stored values at the top level.",
    "v0.2.16": "Fixed on macOS: missing dots on imported knobs, edges cut off by opacity, solid blocks where shaders cannot run, "
               "and lost text alignment in imported browser designs (import them again).",
}
# The main limits on a short page, by the first release that says them. A release without an entry takes the last one
# before it. A platform without a line cannot ship an SDK: short_page() refuses it, and a test holds the platforms that
# a release builds to this table. KNOWN_LIMITS_PAGE has these too, with the details.
LIMITS_0_2_16 = (
    ("macOS", "Do not destroy an editor or close a window inside its own callback: the program can crash. "
              "If the GPU hangs while an editor closes, the host can freeze "
              "([issue 1585](https://github.com/Generous-Corp/vellum/issues/1585))."),
    ("macOS", "Plug-ins with different Vellum versions older than v0.2.13 can crash one host. Rebuild them."),
    ("macOS", "`pulp ship` in Pulp v1.312.0 and older refuses plug-ins with a scripted editor."),
    ("Windows", "Build with `/MT`, also for debugging. `/MD` and `/MTd` do not link."),
    ("Windows", "After catching an exception from Skia or Dawn, stop using them: they can hang. "
                "A C++ stream set to throw can end the process."),
    ("Linux", "The x64 SDK needs glibc 2.35, and GCC 13 to build on Ubuntu 22.04."),
    ("iOS", "You cannot type into text fields in editors yet, and VoiceOver does not work yet."),
)
SHORT_LIMITS = {
    (0, 2, 16): LIMITS_0_2_16,
    (0, 2, 17): (
        *LIMITS_0_2_16,
        ("Android", "An app cannot take text from the keyboard yet, TalkBack does not work yet, and there are no plug-in editors."),
        ("Web/Wasm", "Screen readers cannot read an editor, files and text cannot be dropped on it, and Android keyboards "
                     "cannot delete text in it."),
    ),
}
SHORT_LIMITS[(0, 2, 18)] = tuple(
    (family, text.replace("Do not destroy an editor or close a window inside its own callback: the program can crash. ",
                          "Use `PluginViewHost::close()` or `WindowHost::close()` inside callbacks. "))
    if family == "macOS" else
    (family, "An iPhone simulator test read plug-in editor labels and values and adjusted a control through the accessibility API. "
             "You cannot type into text fields in editors yet. "
             "VoiceOver speech and a physical device were not tested.")
    if family == "iOS" else (family, text)
    for family, text in SHORT_LIMITS[(0, 2, 17)]
)
PACKAGES = (
    ("vellum-sdk", "Vellum SDK", "the `vellum` CLI and libraries for apps and plug-ins, with Skia and [Dawn](https://dawn.googlesource.com/dawn) for GPU rendering and your own GPU work."),
    ("vellum-gpu-runtime", "GPU runtime", "Dawn with a simple surface and compute API, safe to share across plug-ins in one host. For GPU work without Vellum, such as an audio plug-in that processes on the GPU and has no UI."),
    ("vellum-rmlui-sdk", "RmlUi SDK", "[RmlUi](https://mikke89.github.io/RmlUiDoc/), an HTML/CSS-style UI library, with a Metal renderer of our own, so it needs neither Vellum nor Dawn. Pulp supports it as a second UI option beside Vellum."),
)
# Platforms whose SDK has no design import tools.
WITHOUT_DESIGN_TOOLS = ("Linux", "Windows")


LEGACY_BODY = (
    "Private experimental Vellum SDK with converged native rendering and attributed text.\n\n"
    "This release is intentionally limited to the documented macOS 13.3+ arm64\n"
    "native and browser-Wasm proof lanes. It is not a Pulp dependency or a\n"
    "broad platform support claim.\n"
)


# What a script or an application sees differently from the release before, by
# tag. CHANGELOG.md says the same.
CHANGED_BEHAVIOR = {
    "v0.2.14": (
        "- In a script that uses strict mode, `this` in an `on()` handler is now `undefined`, not `null`. "
        "In other scripts it is still the global object."
    ),
}


# Every part a package can have: its name on the page and the files that show it.
# The order is the order on the page.
PARTS = (
    ("the `vellum` CLI", ("bin/vellum", "bin/vellum.cmd")),
    ("the GPU renderer", tuple(f"*vellum-gpu.{ext}" for ext in ("dylib", "so", "a", "dll", "lib"))),
    ("the framework libraries that Pulp uses", ("VellumMirrorTargets.cmake",)),
    ("authoring", tuple(f"*vellum-authoring.{ext}" for ext in ("dylib", "so", "a", "dll", "lib"))),
    ("application host", ("vellum-app-host",)),
    ("C host", tuple(f"*vellum-host-c.{ext}" for ext in ("dylib", "so", "a", "dll", "lib"))),
    ("RmlUi editor support", ("VellumRmlUiConfig.cmake",)),
    ("Node", ("node/bin/node",)),
    ("the native design tools", ("vellum-design-tool",)),
    ("the files for web output", ("web/manifest.json",)),
    ("Dawn", ("libdawn_combined.a",)),
    ("a small GPU library for surfaces and compute", ("VellumGpuRuntimeConfig.cmake",)),
    ("RmlUi", ("VellumRmlUiNativeConfig.cmake",)),
    ("a Metal renderer", ("VellumRmlUiMetalTargets.cmake",)),
)
DESIGN_TOOLS = "the native design tools"
LIBRARY_PARTS = ("authoring", "C host")
# The published pages of these releases call the application host a library. They must render again without a change.
APP_HOST_AS_LIBRARY = frozenset({"v0.2.14", "v0.2.15"})
SMALL_SDK = frozenset(name for name, _ in PARTS[:3])
# How the limits of an SDK begin that say which of the parts above it does not have.
MISSING_PARTS = ("The SDK has no app host", "The SDK also has no C interface", "The SDK has no C interface")


def package_contents(path: Path, *, windows_runtime: bool = False) -> frozenset[str]:
    """Name the parts present in the archive being published."""
    if path.name.endswith(".zip"):
        with ZipFile(path) as archive:
            names = set(archive.namelist())
    else:
        with tarfile.open(path, "r:gz") as archive:
            names = {member.name for member in archive if member.isfile()}
    if not names:
        raise ValueError(f"empty package: {path.name}")
    present = frozenset(
        part for part, suffixes in PARTS
        if any(fnmatch.fnmatchcase(name, pattern) for name in names for suffix in suffixes
               for pattern in (suffix, suffix + ".exe", "*/" + suffix, "*/" + suffix + ".exe")))
    if windows_runtime and "lib/dawn_combined.lib" in names:
        present |= {"Dawn"}
    if not present:
        raise ValueError(f"package contains no recognized components: {path.name}")
    return present


def package_name(platform: str, architecture: str) -> str:
    """Name one package's platform in running text."""
    short = re.search(r"\((Intel|Apple silicon)\)", architecture)
    return f"{platform} {short[1] if short else architecture.split(' (')[0]}"


def listing(items: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(items[:-1]), items[-1]]))


def describe(parts: frozenset[str], library_parts: tuple[str, ...] = LIBRARY_PARTS) -> str:
    """Name the parts in one phrase."""
    libraries = [part for part, _ in PARTS if part in library_parts and part in parts]
    phrases = []
    for part, _ in PARTS:
        if part not in parts:
            continue
        if part in library_parts:
            if part == libraries[0]:
                phrases.append(f"the {listing(libraries)} {'libraries' if len(libraries) > 1 else 'library'}")
        elif part == "application host":
            phrases.append(f"the {part}")
        elif part == "a Metal renderer" and "RmlUi" in parts:
            phrases[-1] += f" with {part}"
        else:
            phrases.append(part)
    return listing(phrases)


def all_parts(packages: list[tuple[str, str, frozenset[str]]]) -> frozenset[str]:
    return frozenset().union(*(parts for _, _, parts in packages))


def explain_packages(contents: dict[str, list[tuple[str, str, frozenset[str]]]], *, dash: bool,
                     library_parts: tuple[str, ...] = LIBRARY_PARTS) -> list[str]:
    """Say what each column contains and which packages have fewer parts, from the archives alone."""
    columns, differences = [], []
    for prefix, label, _ in PACKAGES:
        packages = contents[prefix]
        if not packages:
            continue
        every = all_parts(packages)
        text = describe(every, library_parts)
        if prefix != "vellum-sdk":
            text = text[0].upper() + text[1:] + ", without the rest of Vellum. It is a separate CMake package"
        columns.append(f"- **{label}**: {text}.")
        groups: dict[tuple[frozenset[str], bool], list[str]] = {}
        labels = {}
        for name, _, _ in packages:
            labels[name] = labels.get(name, 0) + 1
        for name, archive, parts in packages:
            if parts != every:
                # Windows has its own line even where another platform has the same parts.
                entry_label = archive if labels[name] > 1 else name
                groups.setdefault((parts, name.startswith("Windows")), []).append(entry_label)
        lines = []
        for (parts, _), names in sorted(groups.items(), key=lambda group: -len(group[0][0])):
            missing = every - parts
            short = (f"everything except {describe(missing, library_parts)}" if len(missing) < len(parts)
                     else f"only {describe(parts, library_parts)}")
            lines.append(f"- **{listing(names)}**: {short}.")
        if lines:
            differences.append(f"\\* This {label} has fewer parts:\n\n" + "\n".join(lines))
    sections = ["— means not available yet."] if dash else []
    if columns:
        sections.append("What is in each column:\n\n" + "\n".join(columns))
    return sections + differences


def platform_parts(contents: dict[str, list[tuple[str, str, frozenset[str]]]], family: str,
                  architecture: str | None = None) -> frozenset[str]:
    prefix = family if architecture is None else f"{family} {architecture}"
    return all_parts([(name, archive, parts) for name, archive, parts in contents["vellum-sdk"]
                      if name == prefix or (architecture is None and name.startswith(prefix + " "))])


def sdk_limits(limits: tuple[str, ...], parts: frozenset[str]) -> tuple[str, ...]:
    """`limits` as written for SMALL_SDK. For other parts, the lines that name missing ones come from the archives."""
    if parts == SMALL_SDK:
        return limits
    return (*(limit for limit in limits if not limit.startswith(MISSING_PARTS)), *component_limits(parts))


def component_limits(parts: frozenset[str]) -> list[str]:
    """Describe only components absent from this platform's SDK inventory."""
    first = []
    if "application host" not in parts:
        first.extend(("app host", "JavaScript app runtime", "@vellum/ui"))
    if "RmlUi editor support" not in parts:
        first.append("RmlUi editor support" if "RmlUi" in parts else "RmlUi package")
    if DESIGN_TOOLS not in parts:
        first.append("design import tools")
    lines = []
    if first:
        text = ", ".join(first[:-1]) + (" or " if len(first) > 1 else "") + first[-1]
        lines.append("The SDK has no " + text + ".")
        if "application host" not in parts:
            lines.append("The `vellum` CLI cannot build, run, test, capture or package apps there, and it cannot import HTML or Claude Design files.")
    second = []
    if "C host" not in parts:
        second.append("C interface to the app host")
    if "Node" not in parts:
        second.append("packaged Node runtime")
    if DESIGN_TOOLS not in parts:
        second.append("design debug runner")
    second.extend(("service discovery library", "timeline editor library"))
    text = ", ".join(second[:-1]) + (" or " if len(second) > 1 else "") + second[-1]
    lines.append(f"The SDK {'also ' if first else ''}has no " + text + ", and it cannot decode Draco-compressed meshes.")
    return lines


def short_page(repository: str, tag: str, rows: list[str], contents: dict[str, list[tuple[str, str, frozenset[str]]]],
               link: Callable[[str, str], str], assets: set[str]) -> str:
    """The page from SHORT_PAGE_SINCE on. What the packages contain comes from the archives alone."""
    sections = ["Choose the package for your platform. If you combine packages, use the same version.", "\n".join(rows)]
    marks = [text for mark, text in (("—", "— means not available yet, planned."),
                                     ("n/a", "n/a means does not apply: the browser provides the graphics and page layout."))
             if any(f"| {mark} |" in row for row in rows)]
    if marks:
        sections.append(" ".join(marks))
    columns, smaller = [], []
    for prefix, label, _ in PACKAGES:
        if not contents[prefix]:
            continue
        every = all_parts(contents[prefix])
        text = describe(every)
        columns.append(f"- **{label}**: {text[0].upper() + text[1:]}.")
        groups: dict[frozenset[str], list[tuple[str, str]]] = {}
        for name, archive, parts in contents[prefix]:
            if parts != every:
                groups.setdefault(parts, []).append((name, archive))
        lines = []
        for parts, packages in sorted(groups.items(), key=lambda group: -len(group[0])):
            missing = every - parts
            text = f"everything except {describe(missing)}" if len(missing) < len(parts) else f"only {describe(parts)}"
            if any(name.startswith("iOS ") for name, _ in packages):
                text = text.replace("only the `vellum` CLI", "only the `vellum` CLI (for iOS, it runs on your Mac)")
            lines.append(f"- **{listing(group_names(packages, contents[prefix]))}**: {text}.")
        if lines:
            smaller.append(f"\\* This {label} is smaller:\n\n" + "\n".join(lines))
    if columns:
        sections.append("What is in each column:\n\n" + "\n".join(columns))
    sections += smaller

    families = {name.split()[0] for name, _, _ in contents["vellum-sdk"]}
    version = tuple(map(int, tag[1:].split(".")))
    if version >= (0, 2, 18) and any(name.startswith("Windows ") for name, _, _ in contents["vellum-gpu-runtime"]):
        sections.append("The Windows GPU runtime test shares an offscreen surface's D3D12 software adapter "
                        "with compute. Standalone compute on a PC without a graphics card remains unverified. "
                        "`initialize_standalone()` found no adapter on either Windows test machine. "
                        "Physical graphics hardware was not tested.")
    if tag in CHANGED_BEHAVIOR:
        sections.append("Changed behavior:\n\n" + CHANGED_BEHAVIOR[tag])
    names = {name for name, _, _ in contents["vellum-sdk"]}
    news = [NEW_SDKS[tag][0]] if tag in NEW_SDKS and names >= NEW_SDKS[tag][1] else []
    if tag in FIXED and "macOS" in families:
        news.append(FIXED[tag])
    if news:
        sections.append(" ".join(news))
    known = SHORT_LIMITS[max(since for since in SHORT_LIMITS if since <= version)]
    if missing := sorted(families - {family for family, _ in known}):
        raise ValueError(f"SHORT_LIMITS has no main limit for {', '.join(missing)}, whose SDK this release ships")
    limits = [f"- **{family}**: {text}" for family, text in known if family in families]
    page = f"[All known limits by platform](https://github.com/{repository}/blob/{tag}/{KNOWN_LIMITS_PAGE})"
    sections.append("Main limits:\n\n" + "\n".join(limits) + f"\n\n{page}." if limits else f"{page}.")
    if tag in NO_PARITY_CLAIM:
        sections.append("This release does not claim to match Pulp's own UI.")

    installing = []
    if "install.sh" in assets:
        installing.append(f"- On Apple silicon (macOS 15+), use the {link('install.sh', 'macOS installer')}.")
    if "Windows" in families and "install_core.py" in assets:
        installing.append(f"- On Windows, download {link('install_core.py', 'install_core.py')} and `SHA256SUMS`, then run "
                          "`python install_core.py unpack --archive ARCHIVE --checksums SHA256SUMS --directory FOLDER`.")
    if "SHA256SUMS" in assets:
        others = any(re.fullmatch(r"vellum-(gpu-runtime|rmlui-sdk)(-.+)?\.sha256", name) for name in assets)
        installing.append(f"- Check an SDK with {link('SHA256SUMS', 'SHA256SUMS')}"
                          + (", another package with its `.sha256` file." if others else "."))
    if installing:
        sections.append("\n".join(installing))
    return "\n\n".join(sections) + "\n"


def group_names(packages: list[tuple[str, str]], column: list[tuple[str, str, frozenset[str]]]) -> list[str]:
    """Name packages with the same parts: by platform where all of its packages are here, else one by one."""
    names = []
    for name, archive in packages:
        family = name.split()[0]
        whole = [other for label, other, _ in column if label.split()[0] == family]
        if len(whole) > 1 and set(whole) <= {other for _, other in packages}:
            name = family
        elif sum(label == name for label, _, _ in column) > 1:
            name = archive
        if name not in names:
            names.append(name)
    return names


def render(repository: str, tag: str, assets: set[str], *, legacy: bool = False, package_paths: dict[str, Path] | None = None) -> str:
    # Both rehearsal passes use the same body so they can resume the same draft.
    status = ""
    if re.fullmatch(rf"publish-rehearsal/{RUN}", tag):
        status = "Publish rehearsal: synthetic assets, not an SDK. Deleted when the run ends.\n"
    elif re.fullmatch(rf"dry-run/v{VERSION}/{RUN}", tag):
        status = "Release dry run: this draft is never published and is deleted when the run ends.\n"
    elif not re.fullmatch(rf"v{VERSION}", tag):
        raise ValueError("expected a validated release tag")
    if legacy:
        return LEGACY_BODY + ("\n" + status if status else "")
    if status:
        return status
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("invalid GitHub repository")

    version = tuple(map(int, tag[1:].split(".")))
    contents_required = version >= (0, 2, 14)
    short = version >= SHORT_PAGE_SINCE
    historical_ios_notes = tag in {"v0.2.14", "v0.2.15"}

    def link(name: str, label: str) -> str:
        return f"[{label}](https://github.com/{repository}/releases/download/{tag}/{name})"

    contents: dict[str, list[tuple[str, str, frozenset[str]]]] = {prefix: [] for prefix, _, _ in PACKAGES}
    found = {}
    if contents_required:
        for prefix, _, _ in PACKAGES:
            for platform, architecture, targets in PLATFORMS:
                for name in (f"{prefix}-{tag[1:]}-{target}.{extension}"
                             for target in targets for extension in ARCHIVE_EXTENSIONS):
                    if name not in assets:
                        continue
                    if package_paths is None or name not in package_paths:
                        raise ValueError(f"package contents required for {name}")
                    windows_runtime = version >= (0, 2, 18) and platform == "Windows" and prefix == "vellum-gpu-runtime"
                    found[name] = package_contents(package_paths[name], windows_runtime=windows_runtime)
                    contents[prefix].append((package_name(platform, architecture), name, found[name]))

    rows = [
        "| Platform | Architecture | Minimum OS | " + " | ".join(label for _, label, _ in PACKAGES) + " |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    linked_archives = set()
    available_packages = set()
    available_families = set()
    sdk_platforms = set()
    for platform, architecture, targets in PLATFORMS:
        cells = []
        shipping = False
        for prefix, _, _ in PACKAGES:
            downloads = []
            for target in targets:
                for extension in ARCHIVE_EXTENSIONS:
                    name = f"{prefix}-{tag[1:]}-{target}.{extension}"
                    if name in assets:
                        if name in linked_archives:
                            raise ValueError(f"release archive maps to multiple rows: {name}")
                        linked_archives.add(name)
                        downloads.append((name, extension))
            if downloads:
                shipping = True
                available_packages.add(prefix)
                available_families.add(platform.split()[0])
                if prefix == "vellum-sdk":
                    sdk_platforms.add(platform)
            formats = [extension for _, extension in downloads]
            if contents_required:
                cell = ", ".join(link(name, name) + ("" if found[name] == all_parts(contents[prefix]) else "\\*") for name, _ in downloads)
            else:
                cell = ", ".join(link(name, extension if formats.count(extension) == 1 else name)
                                 for name, extension in downloads)
            cells.append(cell or ("n/a" if short and (platform, prefix) in NOT_APPLICABLE else "—"))
        if contents_required or shipping:
            minimum = PLATFORM_MINIMUMS[platform]
            if historical_ios_notes and platform.startswith("iOS "):
                minimum = "iOS 16+"
            if contents_required and platform == "macOS":
                minimum = f"{MACOS_SDK_MINIMUM}+ for libraries; {MACOS_CLI_MINIMUM}+ for packaged CLI or apps"
            if platform == "Linux" and version >= LINUX_MINIMUM_SINCE:
                minimum = LINUX_MINIMUMS[architecture]
            if platform == "Web/Wasm" and f"vellum-sdk-{tag[1:]}-{WEB_SDK_TARGET}.tar.gz" in assets:
                minimum = WEB_SDK_MINIMUM
            rows.append("| " + " | ".join([platform, architecture, minimum, *cells]) + " |")

    platform_suffix = "|".join(target for _, _, targets in PLATFORMS for target in targets)
    web_payload_pattern = re.compile(rf"web-payload(-({platform_suffix}))?\.json")
    if any(web_payload_pattern.fullmatch(name) for name in assets):
        available_families.add("Web/Wasm")

    archive_suffixes = tuple(f".{extension}" for extension in ARCHIVE_EXTENSIONS)
    auxiliary_archives = re.compile(
        rf"vellum-sdk-{VERSION}-(darwin-[A-Za-z0-9_-]+-provider\.dSYM|android-[A-Za-z0-9_-]+-symbols)\.zip"
    )
    unknown_archives = sorted(
        name for name in assets - linked_archives
        if name.endswith(archive_suffixes) and not auxiliary_archives.fullmatch(name)
    )
    if unknown_archives:
        raise ValueError("unmapped release archives: " + ", ".join(unknown_archives))

    if short:
        return short_page(repository, tag, rows, contents, link, assets)

    smaller = " and ".join(family for family in ("Linux", "Windows") if family in sdk_platforms)
    everything = "on macOS it includes everything" if smaller else "it includes everything"
    sections = [
        f"Most people want the Vellum SDK for their platform; {everything}. "
        "The GPU runtime and RmlUi SDK are smaller pieces for using one part on its own."
        if not contents_required else
        "Choose the package for your platform and architecture. "
        "What each column contains is explained below the table.",
        "\n".join(rows),
    ]
    if contents_required:
        sections += explain_packages(contents, dash=any("| — |" in row for row in rows), library_parts=(
            (*LIBRARY_PARTS, "application host") if tag in APP_HOST_AS_LIBRARY else LIBRARY_PARTS))

        def every_sdk(family: str, fits) -> bool:
            return all(fits(parts) for name, _, parts in contents["vellum-sdk"] if name.startswith(family))

        smaller = " and ".join(family for family in ("Linux", "Windows")
                               if family in sdk_platforms and every_sdk(family, lambda parts: parts == SMALL_SDK))
    if smaller:
        sections.append(
            f"The Vellum SDK for {smaller} contains the GPU renderer, the framework libraries that Pulp uses "
            "and the `vellum` CLI. It has no app host, JavaScript app runtime, `@vellum/ui` or RmlUi, "
            "so the CLI cannot build, run, test, capture or package apps there, "
            "or import HTML or Claude Design files into a project."
        )
    without_design_tools = " and ".join(family for family in WITHOUT_DESIGN_TOOLS if family in sdk_platforms and
                                       (not contents_required or every_sdk(family, lambda parts: DESIGN_TOOLS not in parts)))
    if without_design_tools:
        sections.append(
            f"The Vellum SDK for {without_design_tools} also has no design import tools in this version. "
            "There, `vellum import` cannot read Pencil, v0, Stitch or DESIGN.md files, detect a source with "
            "`--detect-only`, or write C++ or SwiftUI with `--emit`. "
            "`vellum design` commands such as `md-lint` and `scene` do not run."
        )
    missing_families = [family for family in ("macOS", "Windows", "Linux", "iOS", "Android", "Web/Wasm")
                       if family not in available_families]
    if missing_families:
        sections.append("Not yet available: " + ", ".join(missing_families) + ".")
    if available_packages and not contents_required:
        sections.append("\n".join(f"- **{label}**: {use}" for prefix, label, use in PACKAGES
                                  if prefix in available_packages))
    if len(available_packages) > 1:
        sections.append("Use matching versions when combining packages." if contents_required else
                        "Use the same version of all three.")
    if tag in CHANGED_BEHAVIOR:
        sections.append("Changed behavior:\n\n" + CHANGED_BEHAVIOR[tag])
    if not contents_required and any(f"vellum-sdk-{tag[1:]}-darwin-arm64.{ext}" in assets for ext in ARCHIVE_EXTENSIONS):
        sections.append(
            f"The Apple silicon SDK libraries target macOS {MACOS_SDK_MINIMUM} or later. "
            f"The `vellum` CLI and native macOS `.app` bundles it packages require macOS {MACOS_CLI_MINIMUM} or later. "
            "The CLI packages static web output separately for hosting and use in a browser."
        )

    platform_notes = (
        ("macOS", "Fixed on macOS:", MACOS_CHANGES.get(tag, ())),
        ("macOS", "Known limits on macOS:", MACOS_LIMITS.get(tag, ())),
        # These limits apply from the first published Linux SDK onward.
        ("Linux", "Known limits on Linux:",
         (*LINUX_RELEASE_LIMITS.get(tag, ()), *sdk_limits(LINUX_LIMITS, platform_parts(contents, "Linux"))) if contents_required else ()),
    )
    for platform, heading, items in platform_notes:
        if platform in sdk_platforms and items:
            sections.append(heading + "\n\n" + "\n".join(f"- {item}" for item in items))

    if contents_required:
        for architecture, limits in WINDOWS_LIMITS.items():
            if any(f"vellum-sdk-{tag[1:]}-windows-{architecture}.{ext}" in assets for ext in ARCHIVE_EXTENSIONS):
                lines = sdk_limits(limits, platform_parts(contents, "Windows", architecture))
                sections.append(f"Known limits on Windows {architecture}:\n\n" + "\n".join(f"- {line}" for line in lines))

    # gpu-runtime/src/windows_std_exceptions.cpp has the details. Remove this once
    # the Windows Skia and Dawn archives are built with exceptions.
    if any(name.startswith(tuple(f"{prefix}-{tag[1:]}-windows-" for prefix in
                                 ("vellum-sdk", "vellum-gpu-runtime"))) for name in linked_archives):
        sections.append(
            "Known limits on Windows, because Skia and Dawn are built without C++ exceptions there:\n\n"
            "- After certain faults inside Skia or Dawn, an exception can pass through their code without cleaning up. "
            "If you catch it, do not go on using Skia or Dawn: they can hang or give wrong results. "
            "If nobody catches it, the process ends.\n"
            "- A C++ stream set to throw on errors, with `exceptions()`, can end the process instead."
        )
    if "Windows" in sdk_platforms:
        sections.append(
            "To install the SDK on Windows, download it with `SHA256SUMS` and `install_core.py`, then run "
            "`python install_core.py unpack --archive ARCHIVE --checksums SHA256SUMS --directory FOLDER`."
        )

    if tag in NO_PARITY_CLAIM:
        sections.append(
            "This release does not claim that Vellum matches Pulp's own UI in every respect: "
            "the comparison of the two is not finished."
        )

    installer = []
    if "install.sh" in assets:
        installer.append(
            f"The {link('install.sh', 'macOS installer')} installs the full Vellum SDK "
            "on Apple silicon with macOS 15 or later." if not contents_required else
            f"Use the {link('install.sh', 'macOS installer')} on Apple silicon with macOS 15 or later."
        )
    if "install_core.py" in assets:
        installer.append(f"See also the {link('install_core.py', 'installer helper')}.")
    if installer:
        sections.append(" ".join(installer))

    checksums = [link(name, name) for name in sorted(assets) if name == "SHA256SUMS" or
                 re.fullmatch(rf"vellum-(gpu-runtime|rmlui-sdk)(-({platform_suffix}))?\.sha256", name)]
    if checksums:
        sections.append("Check your downloads with " + ", ".join(checksums) + ".")

    evidence = []
    if "release-assets-verification.json" in assets:
        evidence.append(link("release-assets-verification.json", "Machine-readable verification")
                        + " records the files checked before publication.")
    web = [link(name, name) for name in sorted(assets) if web_payload_pattern.fullmatch(name)]
    if web:
        evidence.append("Web payload metadata describes the SDK’s browser Wasm proof (" + ", ".join(web) + ").")
    if evidence:
        sections.append(" ".join(evidence))
    return "\n\n".join(sections) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--allowed-asset", action="append", default=[])
    parser.add_argument("--legacy", action="store_true")
    parser.add_argument("--package", action="append", default=[], help="published name=local archive")
    args = parser.parse_args()
    paths = dict(item.split("=", 1) for item in args.package)
    print(render(args.repository, args.tag, set(args.allowed_asset), legacy=args.legacy,
                 package_paths={name: Path(path) for name, path in paths.items()}), end="")
