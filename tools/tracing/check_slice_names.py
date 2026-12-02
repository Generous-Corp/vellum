#!/usr/bin/env python3
"""Checks that the trace slices the editor timing comparison reads exist under their agreed names.

    check_slice_names.py <repo>

Each row names a slice, its category and the source file that opens it. The
slice names are a query vocabulary shared with trace-analysis tooling, so a
rename is a break: a missing or renamed slice fails here instead of reading as
zero in a later comparison.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# (category, name, source file) rows. Rows are added alongside the slices
# they pin, in changes of their own.
SLICES: tuple[tuple[str, str, str], ...] = (
    ("render", "plugin_editor_frame", "framework/core/view/platform/mac/gpu_plugin_editor_host_mac.mm"),
    ("canvas", "image_decode", "framework/core/canvas/src/skia_resource_counting.hpp"),
    ("gpu", "gpu_submit", "framework/core/render/src/skia_surface.cpp"),
    ("gpu", "gpu_present", "gpu-runtime/src/gpu_surface_dawn.cpp"),
    ("js", "scripted_ui_document_load", "framework/core/view/src/scripted_ui.cpp"),
    ("js", "script_embedded_lookup", "framework/core/view/src/js_quickjs_engine.cpp"),
    ("js", "script_precompile", "framework/core/view/src/js_quickjs_engine.cpp"),
    ("js", "script_bytecode_lookup", "framework/core/view/src/js_quickjs_engine.cpp"),
    ("js", "script_bytecode_read", "framework/core/view/src/js_quickjs_engine.cpp"),
    ("js", "script_compile", "framework/core/view/src/js_quickjs_engine.cpp"),
    ("js", "script_execute", "framework/core/view/src/js_quickjs_engine.cpp"),
)


def errors(repo: Path, slices=SLICES) -> list[str]:
    found: list[str] = []
    for category, name, relative in slices:
        try:
            text = (repo / relative).read_text(encoding="utf-8")
        except OSError as error:
            found.append(f"{relative}: unreadable: {error}")
            continue
        if not re.search(rf'"{re.escape(category)}",\s*"{re.escape(name)}"', text):
            found.append(f'{relative}: no slice ("{category}", "{name}")')
    return found


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    problems = errors(Path(sys.argv[1]))
    for problem in problems:
        print(f"FAIL {problem}")
    if not problems:
        print(f"{len(SLICES)} trace slice names present")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
