#!/usr/bin/env python3
"""Render SDK release notes from the finalizer's publication allowlist."""

import argparse
import fnmatch
import re
import tarfile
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
    "iOS device": "iOS 16+",
    "iOS simulator": "iOS 16+",
    "Android": "API 26+",
    "Web/Wasm": "WebAssembly-capable browser",
}
# From the first release whose x64 SDK is built on Ubuntu 22.04. A retry of an
# older release must render its published page without a change.
LINUX_MINIMUM_SINCE = (0, 2, 16)
LINUX_RMLUI_SINCE = (0, 2, 17)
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
    ("Web/Wasm", "wasm32", ("wasm32", "wasm32-simd")),
)
ARCHIVE_EXTENSIONS = ("tar.gz", "zip")
# Releases that ship without a parity record. This file runs on its own in the
# finalizer, so a test holds the list to verify_authority_expansion.py's.
NO_PARITY_CLAIM = frozenset({"v0.2.13", "v0.2.14", "v0.2.15", "v0.2.16"})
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
    "v0.2.16": (
        "`pulp ship` in Pulp v1.312.0 and older refuses a plug-in with a scripted editor (`UI_SCRIPT`). "
        "This was not tested with a newer Pulp release.",
        "Plug-ins that use different Vellum versions older than v0.2.13 can mix up each other's graphics code in one host "
        "until they are rebuilt with v0.2.13 or later.",
        *_MACOS_LIMITS[2:4],
        "To close a plug-in editor from inside one of its own callbacks, use `PluginViewHost::close()`; do not destroy the "
        "host object there. Close a window after its callback has returned.",
        *_MACOS_LIMITS[5:],
    ),
}
MACOS_LIMITS["v0.2.15"] = MACOS_LIMITS["v0.2.14"]
LINUX_MINIMUM_LIMIT = (
    "The x64 SDK needs glibc 2.35 and runs with the C++ library of an untouched Ubuntu 22.04. A plug-in built with GCC 13 "
    "against it does too, unless it uses a part of GCC 13's C++ library that 22.04 lacks, such as the time zone database. "
    "To build one on Ubuntu 22.04, install GCC 13 from the `ppa:ubuntu-toolchain-r/test` archive. Plug-in editors were "
    "tested on Ubuntu 22.04 and 24.04 in containers with software graphics. The ARM64 SDK is built and checked on Ubuntu 24.04."
)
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
LINUX_RMLUI_LIMIT = LINUX_LIMITS[1].replace("@vellum/ui, RmlUi package or", "@vellum/ui or")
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


def package_contents(path: Path) -> str:
    """Describe the components present in the archive being published."""
    if path.name.endswith(".zip"):
        with ZipFile(path) as archive:
            names = set(archive.namelist())
    else:
        with tarfile.open(path, "r:gz") as archive:
            names = {member.name for member in archive if member.isfile()}
    if not names:
        raise ValueError(f"empty package: {path.name}")
    components = (
        ("CLI", ("bin/vellum", "bin/vellum.cmd")),
        ("GPU renderer", tuple(f"*vellum-gpu.{ext}" for ext in ("dylib", "so", "a", "dll", "lib"))),
        ("mirror libraries", "VellumMirrorTargets.cmake"),
        ("authoring", tuple(f"*vellum-authoring.{ext}" for ext in ("dylib", "so", "a", "dll", "lib"))),
        ("application host", "vellum-app-host"),
        ("host C API", tuple(f"*vellum-host-c.{ext}" for ext in ("dylib", "so", "a", "dll", "lib"))),
        ("RmlUi editor", "VellumRmlUiConfig.cmake"),
        ("Node", "node/bin/node"),
        ("native design tools", "vellum-design-tool"),
        ("web payload", "web/manifest.json"),
        ("GPU runtime", "VellumGpuRuntimeConfig.cmake"),
        ("Dawn static archive", "libdawn_combined.a"),
        ("RmlUi Native and Metal", "VellumRmlUiNativeConfig.cmake"),
    )
    present, absent = [], []
    for label, suffixes in components:
        suffixes = (suffixes,) if isinstance(suffixes, str) else suffixes
        (present if any(fnmatch.fnmatchcase(name, pattern) for name in names for suffix in suffixes
                        for pattern in (suffix, "*/" + suffix, "*/" + suffix + ".exe"))
         else absent).append(label)
    if not present:
        raise ValueError(f"package contains no recognized components: {path.name}")
    return "Contains: " + ", ".join(present) + ". Not packaged: " + ", ".join(absent) + "."


def unavailable(prefix: str, platform: str) -> str:
    if prefix == "vellum-rmlui-sdk" and platform != "macOS":
        return "Not built: the standalone renderer requires macOS Metal."
    return "Not published: no validated archive for this platform and architecture."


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
    if version < LINUX_MINIMUM_SINCE:
        linux_limits = LINUX_LIMITS
    elif version < LINUX_RMLUI_SINCE:
        linux_limits = (LINUX_MINIMUM_LIMIT, *LINUX_LIMITS[1:])
    else:
        linux_limits = (LINUX_MINIMUM_LIMIT, LINUX_RMLUI_LIMIT, *LINUX_LIMITS[2:])

    def link(name: str, label: str) -> str:
        return f"[{label}](https://github.com/{repository}/releases/download/{tag}/{name})"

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
            cell = ", ".join(link(name, extension if formats.count(extension) == 1 else name)
                             for name, extension in downloads)
            if contents_required:
                for name, _ in downloads:
                    if package_paths is None or name not in package_paths:
                        raise ValueError(f"package contents required for {name}")
                    cell += " " + package_contents(package_paths[name])
                cell = cell or unavailable(prefix, platform)
            cells.append(cell or "—")
        if contents_required or shipping:
            minimum = PLATFORM_MINIMUMS[platform]
            if contents_required and platform == "macOS":
                minimum = f"{MACOS_SDK_MINIMUM}+ for libraries; {MACOS_CLI_MINIMUM}+ for packaged CLI or apps"
            if platform == "Linux" and version >= LINUX_MINIMUM_SINCE:
                minimum = LINUX_MINIMUMS[architecture]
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

    smaller = " and ".join(family for family in ("Linux", "Windows") if family in sdk_platforms)
    everything = "on macOS it includes everything" if smaller else "it includes everything"
    sections = [
        f"Most people want the Vellum SDK for their platform; {everything}. "
        "The GPU runtime and RmlUi SDK are smaller pieces for using one part on its own."
        if not contents_required else
        "Choose the SDK for your platform and architecture. Package contents differ; "
        "the table lists what each archive contains. The standalone GPU runtime and "
        "RmlUi SDK provide separate CMake packages.",
        "\n".join(rows),
    ]
    if smaller:
        with_rmlui = "Linux" in sdk_platforms and version >= LINUX_RMLUI_SINCE
        missing = ("JavaScript app runtime or `@vellum/ui`" if with_rmlui
                   else "JavaScript app runtime, `@vellum/ui` or RmlUi")
        sections.append(
            f"The Vellum SDK for {smaller} contains the GPU renderer, the framework libraries that Pulp uses "
            f"and the `vellum` CLI. It has no app host, {missing}, "
            "so the CLI cannot build, run, test, capture or package apps there, "
            "or import HTML or Claude Design files into a project."
        )
        if with_rmlui:
            sections.append("The Linux SDK also contains the RmlUi editor package with Vellum's GPU renderer."
                            + (" The Windows SDK does not." if "Windows" in sdk_platforms else ""))
    without_design_tools = " and ".join(family for family in WITHOUT_DESIGN_TOOLS if family in sdk_platforms)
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
        ("Linux", "Known limits on Linux:", (*LINUX_RELEASE_LIMITS.get(tag, ()), *linux_limits) if contents_required else ()),
    )
    for platform, heading, items in platform_notes:
        if platform in sdk_platforms and items:
            sections.append(heading + "\n\n" + "\n".join(f"- {item}" for item in items))

    if contents_required:
        for architecture, limits in WINDOWS_LIMITS.items():
            if any(f"vellum-sdk-{tag[1:]}-windows-{architecture}.{ext}" in assets for ext in ARCHIVE_EXTENSIONS):
                sections.append(f"Known limits on Windows {architecture}:\n\n" + "\n".join(f"- {limit}" for limit in limits))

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
