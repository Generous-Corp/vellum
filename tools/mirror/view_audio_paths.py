#!/usr/bin/env python3
"""Recognize Pulp view-audio paths shared by mirror checks."""

from __future__ import annotations

import re
from pathlib import PurePosixPath


_AUDIO_HEADER_STEM = (
    r"(?:audio\w*|meter\w*|level_display\w*|spectrum\w*|visuali[sz]\w*|waveform\w*"
    r"|eq_curve_view|midi_\w+|musical_typing_keyboard\w*|plugin_manager_panel"
    r"|sample_asset_drop_target|step_grid_view|graph_editor_view"
    r"|register_audio_widgets|hosted_editor_attachment)"
)


def audio_header_pattern(roots: tuple[str, ...] = ("pulp", "vellum")) -> re.Pattern[str]:
    """Build the canonical view-audio header matcher for the mirror roots."""
    spelling = roots[0] if len(roots) == 1 else "(?:" + "|".join(map(re.escape, roots)) + ")"
    return re.compile(
        rf"(?:^|/){spelling}/view/(?:audio/[^/]+\.h\w*|(?:widgets/)?{_AUDIO_HEADER_STEM}\.h\w*)\Z"
    )


AUDIO_HEADER = audio_header_pattern()


def is_view_audio_path(path: str) -> bool:
    """Whether a Pulp path names a view-audio header or source."""
    normalized = path.replace("\\", "/")
    if not normalized.startswith("core/view/"):
        return False
    relative = normalized.removeprefix("core/view/")
    if relative.startswith("audio/"):
        candidate = f"pulp/view/audio/{PurePosixPath(relative.removeprefix('audio/src/')).with_suffix('.hpp')}" if relative.startswith('audio/src/') else f"pulp/view/{relative.removeprefix('audio/')}"
    elif relative.startswith("include/"):
        candidate = relative.removeprefix("include/")
    elif relative.startswith("src/"):
        source = PurePosixPath(relative.removeprefix("src/"))
        candidate = f"pulp/view/{source.with_suffix('.hpp')}"
    else:
        return False
    return bool(AUDIO_HEADER.search(candidate))
