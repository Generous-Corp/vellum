#!/usr/bin/env python3
"""Fail when a native file of a release carries a development hook.

    check_release_hooks.py PATH...

Each PATH is a native file or a directory searched for them. A hook is a
switch, literal or function that only a development build compiles in. Pulp's
release scan (tools/cmake/release_artifact_forbidden.json, the gates
tracing-off, reload-ship, bridge-exec-off and dev-env-off) refuses a product
that contains one, so an SDK that carries it makes every product unshippable.

The scan searches bytes, which covers string literals and symbol names alike.
Both are needed: an optimizing compiler can store a short literal inside an
instruction, where no string search finds it, and a stripped library has no
symbol names.

A scan that reads the wrong files finds nothing, so it must also find
CONTROL, a literal of the code that registers script functions.
"""

from __future__ import annotations

from pathlib import Path
import sys

# Pulp's patterns for the four gates, in its order.
PULP_MARKERS = (
    "perfetto",
    "PERFETTO_TRACK_EVENT",
    "PULP_TRACING_COMPILED_IN__DO_NOT_SHIP",
    "watcher_loop",
    "PULP_RELOAD_DEV_WATCHER_ACTIVE",
    "register_platform_services_exec_api",
    "execAsync",
    "PULP_DEV_HOT_RELOAD",
    "PULP_RELOAD_LOGIC_PATH",
    "resolve_logic_path",
    "PULP_SKP_CAPTURE_DIR",
    "PULP_TEST_POINTER_DRAG",
    "PULP_PARTIAL_RENDERING_DEBUG",
    "PULP_PARTIAL_REPAINT",
    "PULP_TEST_FORCE_WIN_FRAME_TIMER_FAILURE",
    "PULP_EMBED_GPU_FRAME_STAT",
    "FORGE_MODULAR_TEST_PROMPT",
    "SC_GPU",
)
# A literal too long to be stored in an instruction, so it shows on every
# platform even where execAsync does not.
MARKERS = (*PULP_MARKERS, ".npm-global")
CONTROL = "__dispatch__"

# Mach-O (thin and universal), ELF, PE and ar archives.
MAGICS = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\x7fELF", b"MZ", b"!<arch>\n")


def native_files(roots: list[Path]) -> list[Path]:
    """The regular files under roots, or roots themselves, that hold native code."""
    found = []
    for root in roots:
        for path in sorted(root.rglob("*")) if root.is_dir() else [root]:
            if path.is_symlink() and path != root or not path.is_file():
                continue
            with path.open("rb") as handle:
                if handle.read(8).startswith(MAGICS):
                    found.append(path)
    return found


def problems(roots: list[Path]) -> list[str]:
    """What keeps these files from a release; empty when they were read and are clean."""
    files = native_files(roots)
    found = []
    control = False
    for path in files:
        data = path.read_bytes()
        control = control or CONTROL.encode() in data
        found += [f"{path.name} carries the development hook {marker}"
                  for marker in MARKERS if marker.encode() in data]
    if not control:
        found.append(f"development hooks not checked: none of {len(files)} native files carries {CONTROL}")
    return found


def main(arguments: list[str]) -> int:
    if not arguments:
        print(__doc__, file=sys.stderr)
        return 2
    found = problems([Path(argument) for argument in arguments])
    for problem in found:
        print(problem, file=sys.stderr)
    if not found:
        print("no development hook found")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
