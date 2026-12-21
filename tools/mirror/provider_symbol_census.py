#!/usr/bin/env python3
"""Check the installed Skia/Dawn provider's export and bind tables."""

from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
from pathlib import Path
import re
import subprocess
import sys


# Include vendor types embedded in template names, such as libc++ helpers
# instantiated by Tint. Vellum's own API can name vendor types in signatures.
PRIVATE_NAMES = re.compile(r"4tint|4dawn6native|5skgpu|4SkSL|4absl")
OWNED_BY_VENDOR = re.compile(
    r"^__Z(?:N[KRVO]*|T[IVS]N|TTN)(?:4tint|4dawn6native|5skgpu|4SkSL|4absl)"
)
IMPORT = re.compile(r"^\s*0x[0-9a-fA-F]+\s+(\S+)\s+\(from (.+)\)$", re.MULTILINE)
# Imports through which a UI library could raise a macOS privacy prompt
# (Microphone, Camera, Input Monitoring, Local Network, Screen Recording,
# Accessibility, Automation). Any CoreAudio HAL query, even device
# enumeration, makes coreaudiod run a Microphone check on the process. The provider is a shared library, so an unused subsystem keeps
# its imports; keeping them out of the image keeps the prompt path out too.
PRIVACY_IMPORT = re.compile(
    r"^_(?:OBJC_CLASS_\$_)?(?:AVCapture|SCShareableContent|SCStream|NSAppleScript)"
    r"|^_(?:AudioObject|AudioDevice|AudioHardware|AudioQueueNew"
    r"|IOHIDManager|IOHIDDevice|IOHIDRequestAccess|DNSService|CGWindowListCreateImage|CGEventPost"
    r"|CGEventTapCreate|CGRequestScreenCaptureAccess|CGRequestListenEventAccess"
    r"|CGRequestPostEventAccess|AXUIElement|AXIsProcessTrustedWithOptions"
    r"|AEDeterminePermissionToAutomateTarget|AESend)"
)
# Negative control: dyld_info rows for camera, audio, screen capture, event
# access, Accessibility, HID access and Automation exercise parser and matcher.
PLANTED_PRIVACY_ROWS = """\
          0x9001  _OBJC_CLASS_$_AVCaptureDevice (from AVFoundation)
          0x9002  _AudioObjectGetPropertyData (from CoreAudio)
          0x9003  _CGRequestScreenCaptureAccess (from CoreGraphics)
          0x9004  _CGRequestListenEventAccess (from CoreGraphics)
          0x9005  _CGRequestPostEventAccess (from CoreGraphics)
          0x9006  _AXIsProcessTrustedWithOptions (from ApplicationServices)
          0x9007  _IOHIDRequestAccess (from IOKit)
          0x9008  _AESendMessage (from ApplicationServices)
"""
PLANTED = {
    "__ZN4tint7plantedEv",
    "__ZN4dawn6native7plantedEv",
    "__ZN5skgpu7plantedEv",
    "__ZN4SkSL7plantedEv",
    "__ZN4absl7plantedEv",
}


def run(*args: str | Path) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", type=Path)
    parser.add_argument("export_list", type=Path)
    parser.add_argument("--plant", action="store_true")
    parser.add_argument("--provider-map", type=Path, action="append", default=[])
    parser.add_argument("--require-symbol", action="append", default=[])
    parser.add_argument("--plant-privacy", action="store_true",
                        help="append prompt-raising import rows to dyld_info's output (negative control)")
    args = parser.parse_args()

    patterns = [line.strip() for line in args.export_list.read_text().splitlines()
                if line.strip() and not line.lstrip().startswith("#")]
    exports = set(run("nm", "-j", "-gU", args.provider).splitlines())
    if not patterns or not any("register_native_dawn_bootstrap" in name for name in exports):
        raise RuntimeError("provider export census could not see the allowlist and bootstrap")
    if args.plant:
        exports.update(PLANTED)

    def allowed(name: str) -> bool:
        return not OWNED_BY_VENDOR.search(name) and any(
            fnmatchcase(name, pattern) for pattern in patterns
        )

    unexpected = sorted(name for name in exports if not allowed(name))
    # dyld_info reads both chained fixups and classic bind opcodes. The
    # provider's private definitions require local relocations.
    import_table = run("dyld_info", "-imports", args.provider)
    if args.plant_privacy:
        import_table += PLANTED_PRIVACY_ROWS
    imports = IMPORT.findall(import_table)
    if not imports:
        raise RuntimeError("provider import census could not see any dynamic binds")
    defined = set(run("nm", "-jU", args.provider).splitlines())
    if args.provider_map:
        scripts = Path(__file__).resolve().parents[2] / "scripts"
        sys.path.insert(0, str(scripts))
        import provider_exports as proof  # noqa: E402

        architectures = proof.architectures(proof.run, args.provider)
        maps = proof.maps_by_arch(args.provider_map, architectures)
        for arch, link_map in maps.items():
            output, kept, _, _ = proof.read_link_map(link_map, arch)
            proof.match_map(link_map, output, args.provider, arch, len(architectures) > 1,
                            proof.export_offsets(args.provider, arch), kept)
            defined.update(kept)
    missing = [symbol for symbol in args.require_symbol if symbol not in defined]
    if missing:
        raise RuntimeError("provider link map does not define required symbol(s): "
                           + ", ".join(missing))
    private_binds = sorted(f"{name} (from {owner})" for name, owner in imports
                           if not allowed(name) and
                           (name in defined or PRIVATE_NAMES.search(name)))
    privacy = sorted({name for name, _owner in imports if PRIVACY_IMPORT.search(name)})
    if unexpected or private_binds or privacy:
        for label, names in (("exports", unexpected), ("binds", private_binds),
                             ("privacy-prompt imports", privacy)):
            if names:
                print(f"provider has {len(names)} unexpected {label}: {', '.join(names[:8])}",
                      file=sys.stderr)
        return 1
    print("installed provider export and bind census: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
