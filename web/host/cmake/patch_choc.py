"""Gives a CHOC checkout the JSON parser the framework mirror builds with."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools/mirror"))
from mirror_package import CHOC_JSON_HEADER, DEPENDENCIES, PATCHED_PATHS, apply_patch  # noqa: E402

for name in (*DEPENDENCIES["choc"]["patches"], *DEPENDENCIES["choc"]["post_patches"]):
    if PATCHED_PATHS[name] == CHOC_JSON_HEADER:
        apply_patch("choc", name, Path(sys.argv[1]))
