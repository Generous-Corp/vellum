#!/usr/bin/env python3
"""Render SDK release notes from the finalizer's publication allowlist."""

import argparse
import re


VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
RUN = r"[1-9][0-9]*-[1-9][0-9]*"
MACOS_SDK_MINIMUM = "13.3"
MACOS_CLI_MINIMUM = "15"
# What the shipped libraries need, checked by vellum.linux-library-versions with
# the same limits (cmake/VellumElfExports.cmake). GCC 13.2 ships GLIBCXX_3.4.32.
LINUX_GLIBC_MINIMUM = "2.38"
LINUX_LIBSTDCXX_MINIMUM = "3.4.32"
PLATFORM_MINIMUMS = {
    "macOS": f"{MACOS_SDK_MINIMUM}+ for SDK libraries, {MACOS_CLI_MINIMUM}+ for CLI and native app bundles",
    "Windows": "Windows 10+",
    "Linux": (f"glibc {LINUX_GLIBC_MINIMUM}+ and libstdc++ with GLIBCXX_{LINUX_LIBSTDCXX_MINIMUM} (GCC 13.2+) for "
              "SDK libraries; Ubuntu 24.04+, not 22.04"),
    "iOS device": "iOS 16.3+",
    "iOS simulator": "iOS 16.3+",
    "Android": "API 26+",
    "Web/Wasm": "WebAssembly-capable browser",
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
NO_PARITY_CLAIM = frozenset({"v0.2.13"})
PACKAGES = (
    ("vellum-sdk", "Vellum SDK", "the `vellum` CLI and libraries for apps and plug-ins, with Skia and [Dawn](https://dawn.googlesource.com/dawn) for GPU rendering and your own GPU work."),
    ("vellum-gpu-runtime", "GPU runtime", "Dawn with a simple surface and compute API, safe to share across plug-ins in one host. For GPU work without Vellum, such as an audio plug-in that processes on the GPU and has no UI."),
    ("vellum-rmlui-sdk", "RmlUi SDK", "[RmlUi](https://mikke89.github.io/RmlUiDoc/), an HTML/CSS-style UI library, with a Metal renderer of our own, so it needs neither Vellum nor Dawn. Pulp supports it as a second UI option beside Vellum."),
)
# Platforms whose SDK has no design import tools. A test holds this to
# sdk_platform_differences.json, because this file runs on its own in the finalizer.
WITHOUT_DESIGN_TOOLS = ("Windows",)


LEGACY_BODY = (
    "Private experimental Vellum SDK with converged native rendering and attributed text.\n\n"
    "This release is intentionally limited to the documented macOS 13.3+ arm64\n"
    "native and browser-Wasm proof lanes. It is not a Pulp dependency or a\n"
    "broad platform support claim.\n"
)


# What a script or an application sees differently from the release before, by
# tag. CHANGELOG.md says the same.
CHANGED_BEHAVIOR = {
    "v0.2.13": (
        "- In a script that uses strict mode, `this` in an `on()` handler is now `undefined`, not `null`. "
        "In other scripts it is still the global object."
    ),
}


def render(repository: str, tag: str, assets: set[str], *, legacy: bool = False) -> str:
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

    def link(name: str, label: str) -> str:
        return f"[{label}](https://github.com/{repository}/releases/download/{tag}/{name})"

    rows = [
        "| Platform | Architecture | Minimum OS | " + " | ".join(label for _, label, _ in PACKAGES) + " |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    linked_archives = set()
    available_packages = set()
    available_families = set()
    for platform, architecture, targets in PLATFORMS:
        cells = []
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
                available_packages.add(prefix)
                available_families.add(platform.split()[0])
            formats = [extension for _, extension in downloads]
            cells.append(", ".join(link(name, extension if formats.count(extension) == 1 else name)
                                   for name, extension in downloads) or "—")
        if any(cell != "—" for cell in cells):
            rows.append("| " + " | ".join([platform, architecture, PLATFORM_MINIMUMS[platform], *cells]) + " |")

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

    smaller = " and ".join(family for family in ("Linux", "Windows") if family in available_families)
    everything = "on macOS it includes everything" if smaller else "it includes everything"
    sections = [
        f"Most people want the Vellum SDK for their platform; {everything}. "
        "The GPU runtime and RmlUi SDK are smaller pieces for using one part on its own.",
        "\n".join(rows),
    ]
    if smaller:
        sections.append(
            f"The Vellum SDK for {smaller} contains the GPU renderer, the framework libraries that Pulp uses "
            "and the `vellum` CLI. It has no app host, JavaScript app runtime, `@vellum/ui` or RmlUi, "
            "so the CLI cannot build, run, test, capture or package apps there, "
            "or import HTML or Claude Design files into a project."
        )
    without_design_tools = " and ".join(family for family in WITHOUT_DESIGN_TOOLS if family in available_families)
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
    if available_packages:
        sections.append("\n".join(f"- **{label}**: {use}" for prefix, label, use in PACKAGES
                                  if prefix in available_packages))
    if len(available_packages) > 1:
        sections.append("Use the same version of all three.")
    if tag in CHANGED_BEHAVIOR:
        sections.append("Changed behavior:\n\n" + CHANGED_BEHAVIOR[tag])
    if any(f"vellum-sdk-{tag[1:]}-darwin-arm64.{ext}" in assets for ext in ARCHIVE_EXTENSIONS):
        sections.append(
            f"The Apple silicon SDK libraries target macOS {MACOS_SDK_MINIMUM} or later. "
            f"The `vellum` CLI and native macOS `.app` bundles it packages require macOS {MACOS_CLI_MINIMUM} or later. "
            "The CLI packages static web output separately for hosting and use in a browser."
        )

    if any(f"vellum-sdk-{tag[1:]}-ios-{kind}-arm64.{ext}" in assets
           for kind in ("device", "simulator") for ext in ARCHIVE_EXTENSIONS):
        sections.append(
            "Known limits of editors on iOS: text fields cannot be typed into yet, "
            "and VoiceOver does not work yet."
        )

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

    if tag in NO_PARITY_CLAIM:
        sections.append(
            "This release does not claim that Vellum matches Pulp's own UI in every respect: "
            "the comparison of the two is not finished."
        )

    installer = []
    if "install.sh" in assets:
        installer.append(
            f"The {link('install.sh', 'macOS installer')} installs the full Vellum SDK "
            "on Apple silicon with macOS 15 or later."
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
    args = parser.parse_args()
    print(render(args.repository, args.tag, set(args.allowed_asset), legacy=args.legacy), end="")
