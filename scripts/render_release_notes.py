#!/usr/bin/env python3
"""Render SDK release notes from the finalizer's publication allowlist."""

import argparse
import re


VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
RUN = r"[1-9][0-9]*-[1-9][0-9]*"
PLATFORMS = {
    "macOS (Apple silicon)": ("darwin-arm64",),
    "macOS (Intel)": ("darwin-x64", "darwin-x86_64"),
    "Windows (Intel or AMD)": ("windows-x64",),
    "Windows (Arm)": ("windows-arm64",),
    "Linux (Intel or AMD)": ("linux-x64", "linux-x86_64"),
    "Linux (Arm)": ("linux-arm64",),
    "iOS": ("ios-device-arm64", "ios-simulator-arm64"),
    "Android": ("android-arm64-v8a", "android-x86_64"),
}
PACKAGES = (
    ("vellum-sdk", "Vellum SDK", "the `vellum` CLI and libraries for apps and plug-ins, with Skia and [Dawn](https://dawn.googlesource.com/dawn) for GPU rendering and your own GPU work."),
    ("vellum-gpu-runtime", "GPU runtime", "Dawn with a simple surface and compute API, safe to share across plug-ins in one host. For GPU work without Vellum, such as an audio plug-in that processes on the GPU and has no UI."),
    ("vellum-rmlui-sdk", "RmlUi SDK", "[RmlUi](https://mikke89.github.io/RmlUiDoc/), an HTML/CSS-style UI library, with a Metal renderer of our own, so it needs neither Vellum nor Dawn. Pulp supports it as a second UI option beside Vellum."),
)


LEGACY_BODY = (
    "Private experimental Vellum SDK with converged native rendering and attributed text.\n\n"
    "This release is intentionally limited to the documented macOS 13.3+ arm64\n"
    "native and browser-Wasm proof lanes. It is not a Pulp dependency or a\n"
    "broad platform support claim.\n"
)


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

    rows = []
    available_packages = set()
    for label, platforms in PLATFORMS.items():
        cells = []
        for prefix, _, _ in PACKAGES:
            downloads = []
            for platform in platforms:
                for extension in ("tar.gz", "zip"):
                    name = f"{prefix}-{tag[1:]}-{platform}.{extension}"
                    if name in assets:
                        downloads.append((name, extension))
            if downloads:
                available_packages.add(prefix)
            formats = [extension for _, extension in downloads]
            cells.append(", ".join(link(name, extension if formats.count(extension) == 1 else name)
                                   for name, extension in downloads))
        if any(cells):
            rows.append("| " + " | ".join([label, *cells]) + " |")

    sections = ["The **Vellum SDK** has everything. The other two downloads are smaller pieces for using one part without the rest."]
    if rows:
        sections.append("\n".join([
            "| Platform | " + " | ".join(label for _, label, _ in PACKAGES) + " |",
            "| --- | --- | --- | --- |",
            *rows,
        ]))
        sections.append("\n".join(f"- **{label}**: {use}" for prefix, label, use in PACKAGES
                                  if prefix in available_packages))
        if len(available_packages) > 1:
            sections.append("Use the same version of all three.")
    if any(f"vellum-sdk-{tag[1:]}-darwin-arm64.{ext}" in assets for ext in ("tar.gz", "zip")):
        sections.append(
            "The Apple silicon SDK libraries target macOS 13.3 or later. "
            "The `vellum` CLI and native macOS `.app` bundles it packages require macOS 15 or later. "
            "The CLI packages static web output separately for hosting and use in a browser."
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

    platform_suffix = "|".join(platform for platforms in PLATFORMS.values() for platform in platforms)
    checksums = [link(name, name) for name in sorted(assets) if name == "SHA256SUMS" or
                 re.fullmatch(rf"vellum-(gpu-runtime|rmlui-sdk)(-({platform_suffix}))?\.sha256", name)]
    if checksums:
        sections.append("Check your downloads with " + ", ".join(checksums) + ".")

    evidence = []
    if "release-assets-verification.json" in assets:
        evidence.append(link("release-assets-verification.json", "Machine-readable verification")
                        + " records the files checked before publication.")
    web = [link(name, name) for name in sorted(assets)
           if re.fullmatch(rf"web-payload(-({platform_suffix}))?\.json", name)]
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
