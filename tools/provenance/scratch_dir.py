"""A scratch directory whose cleanup tolerates files that appear while it is removed.

On macOS, Finder, Spotlight or a sandboxed tool can write a `.DS_Store` into a
directory between `rmtree` listing it and removing it, so a plain
`tempfile.TemporaryDirectory` ends with `OSError: [Errno 66] Directory not
empty` after the test it belongs to has already passed or failed on its merits.
The authority tests use this instead, so that cleanup noise cannot fail a gate.
"""

from __future__ import annotations

import tempfile


def scratch_dir(**kwargs) -> "tempfile.TemporaryDirectory[str]":
    kwargs.setdefault("ignore_cleanup_errors", True)
    return tempfile.TemporaryDirectory(**kwargs)
