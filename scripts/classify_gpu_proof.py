#!/usr/bin/env python3
"""Decide whether a change can affect the Locked macOS GPU proof.

    classify_gpu_proof.py --files0-from PATH   # NUL-separated changed paths
    classify_gpu_proof.py PATH...

Prints `required` or `not-required` and exits 0; exit 2 means it was invoked
wrongly, and a caller treats anything but `not-required` as `required`.

With --early-proof it instead prints `early` or `cheap` for a pull request:
`early` when any changed path can only be proved on a GPU (GPU_RELEVANT), is
the source of a framework test the base classes as gpu or does not class yet,
matches a glob the base's ctest_classes.json records under gpu-only-coverage
for a test only the GPU lane runs, or the list is empty or malformed, and
`cheap` otherwise. A base without this flag exits 2, which the workflow reads as
`early`. The merge group runs the full proof whatever this says.

With --control-path it prints `control` when any changed path is part of the
GPU proof's own control path (CONTROL_PATHS: the workflow, this classifier,
the test class manifest and the scripts that select, run or reuse a proof),
when the base's --classes-file has no pr-fast test, or when the list is empty
or malformed, and `cheap` otherwise. In every mode a malformed list (an
unterminated or empty record, a path with an empty, `.` or `..` component)
gets the conservative answer. The workflow runs the base's
copy, so a pull request cannot shrink the list that sends it to the full proof.

The proof is required unless every changed path is observatory evidence that
nothing the proof runs reads: the cursor, the generated reports, and event
records under provenance/pulp-observatory/. The receiver's coalesced evidence
pull requests change only these. The proof reads provenance.lock from that
directory, so the allowlist names files, not the directory.

The workflow runs this file as it exists in the base (a pull request's merge
ref's first parent; for a merge-queue entry, main's tip below it, so every
entry of a batch is judged, not only the last), never the change's own copy,
so a change cannot widen the allowlist or rewrite the rules that judge it. Any change to this file or to
a workflow is required by rule, and an empty change list is required too.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# Observatory evidence the proof never reads (traced through every script and
# test gpu-macos.yml runs; the SDK payload carries no repository provenance).
EVIDENCE = (
    re.compile(r"provenance/pulp-observatory/cursor\.json"),
    re.compile(r"provenance/pulp-observatory/reports/[^/]+"),
    re.compile(r"provenance/pulp-observatory/events/[^/]+\.yaml"),
)
# Changes that always need the proof, whatever the allowlist says.
ALWAYS = (
    re.compile(r"scripts/classify_gpu_proof\.py"),
    re.compile(r"scripts/test_classify_gpu_proof\.py"),
    re.compile(r"\.github/.*"),
)


# The rules that judge a change are proved by the full proof early too.
ALWAYS_EARLY = (
    re.compile(r"scripts/classify_gpu_proof\.py"),
    re.compile(r"scripts/test_classify_gpu_proof\.py"),
)


# A pull request that changes what decides or guards the proof depth takes
# the full proof, judged by the base's copy of this list.
CONTROL_PATHS = (
    re.compile(r"\.github/workflows/gpu-macos\.yml"),
    re.compile(r"scripts/classify_gpu_proof\.py"),
    re.compile(r"scripts/test_classify_gpu_proof\.py"),
    re.compile(r"scripts/ctest_classes\.json"),
    re.compile(r"scripts/ctest_selection\.py"),
    re.compile(r"scripts/select_reusable_gpu_proof\.py"),
    re.compile(r"scripts/select_reusable_merge_group_proof\.py"),
    re.compile(r"scripts/timing_tests\.py"),
    re.compile(r"scripts/run_ci_lane\.py"),
    re.compile(r"scripts/background_lane\.sh"),
    re.compile(r"scripts/run_parity_proofs\.py"),
    re.compile(r"cmake/VellumTestClasses\.cmake"),
)


def canonical_path(path: str) -> bool:
    """A Git-relative path: no leading slash and no empty, `.` or `..` component."""
    return bool(path) and not path.startswith("/") and all(
        part not in ("", ".", "..") for part in path.split("/"))


def read_files0(data: bytes) -> list[str] | None:
    """The paths of a NUL-terminated list, or None when it is malformed: not
    UTF-8, a last record without its NUL, an empty record, or a path that is
    not canonical."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text:
        return []
    if not text.endswith("\0"):
        return None
    paths = text[:-1].split("\0")
    return paths if all(canonical_path(path) for path in paths) else None


def control_path(paths: list[str] | None, classes_text: str | None = None) -> tuple[bool, str]:
    """Return (control, reason): whether a change touches the proof's control
    path, or the base has no valid test class manifest with a pr-fast test
    (`classes_text`), so the cheap lane has no policy to run."""
    if not has_pr_fast_tests(classes_text):
        return True, "the base has no test class manifest with a pr-fast test"
    if not paths:
        return True, "no changed paths were supplied"
    for path in paths:
        if not canonical_path(path):
            return True, f"unexpected path {path!r}"
        if any(rule.fullmatch(path) for rule in CONTROL_PATHS):
            return True, f"{path} is on the GPU proof's control path"
    return False, f"none of the {len(paths)} changed paths is on the control path"


def classify(paths: list[str]) -> tuple[bool, str]:
    """Return (required, reason)."""
    if not paths:
        return True, "no changed paths were supplied"
    for path in paths:
        if not path or path.startswith("/") or ".." in path.split("/"):
            return True, f"unexpected path {path!r}"
        if any(rule.fullmatch(path) for rule in ALWAYS):
            return True, f"{path} always needs the proof"
        if not any(rule.fullmatch(path) for rule in EVIDENCE):
            return True, f"{path} can affect the proof"
    return False, f"all {len(paths)} changed paths are observatory evidence"


# Paths whose change can only be caught by a GPU adapter: the Skia/Dawn
# graphics backend and its tests, the pinned renderer runtime, the apps that
# open a window or capture a frame, and the workflow that runs the proof. A pull request
# touching any of them runs the full proof now; anything else gets the cheap
# lane and the merge group runs the full proof before main moves.
GPU_RELEVANT = (
    re.compile(r"graphics/.*"),
    re.compile(r"gpu-runtime/.*"),
    re.compile(r"apps/.*"),
    re.compile(r"packages/vellum-swift/.*"),
    re.compile(r".*\.(metal|wgsl)"),
    re.compile(r"provenance/third-party-lock\.json"),
    re.compile(r"\.github/workflows/gpu-macos\.yml"),
    re.compile(r"scripts/(run_parity_proofs|build_web_payload|select_reusable_[a-z_]*proof|classify_gpu_proof)\.py"),
)


def has_pr_fast_tests(classes_text: str | None) -> bool:
    """Whether the base's test class manifest lists at least one pr-fast test.
    The cheap lane runs `ctest -L pr-fast`, so without such a test it proves
    nothing; an absent, unreadable or empty manifest says no."""
    try:
        document = json.loads(classes_text or "")
        names = document["classes"]["pr-fast"]
        return (document["schema"] == "vellum.ctest-classes.v1" and isinstance(names, list)
                and any(isinstance(name, str) and name for name in names))
    except (ValueError, KeyError, TypeError):
        return False


# A framework test's source names its ctest: tools/framework-tests/foo_bar_test.mm
# is vellum.framework.foo-bar. Only the GPU proof runs a test of the gpu class,
# so a pull request that changes one would otherwise first run it in the merge
# group, where a failure blocks every entry of the batch.
FRAMEWORK_TEST_SOURCE = re.compile(r"tools/framework-tests/([a-z0-9_]+)_test\.(?:mm|cpp)")


def framework_test_needs_gpu(path: str, classes_text: str | None) -> bool:
    """Whether `path` is a framework test source whose ctest the base lists in
    the gpu class, or lists in no class at all (a new test: its class is not
    known from the base, so it is treated as needing the GPU)."""
    match = FRAMEWORK_TEST_SOURCE.fullmatch(path)
    if not match:
        return False
    name = "vellum.framework." + match.group(1).replace("_", "-")
    try:
        classes = json.loads(classes_text or "")["classes"]
        listed = {cls: set(names) for cls, names in classes.items() if isinstance(names, list)}
    except (ValueError, KeyError, TypeError, AttributeError):
        return True
    if name in listed.get("gpu", set()):
        return True
    return not any(name in names for names in listed.values())


def glob_rule(glob: str) -> re.Pattern[str]:
    """A repository path glob as a pattern: `**` crosses directories, `*` and
    `?` do not, and everything else is literal."""
    parts = re.split(r"(\*\*|\*|\?)", glob)
    pattern = "".join({"**": ".*", "*": "[^/]*", "?": "[^/]"}.get(part, re.escape(part)) for part in parts)
    return re.compile(pattern)


def gpu_only_coverage(classes_text: str | None) -> list[tuple[str, re.Pattern[str]]] | None:
    """The base's gpu-only-coverage map as (test, path rule) pairs: for each
    test only the GPU lane runs, the repository paths whose change only that
    test can catch. Empty when the manifest has no map (test_ctest_classes.py
    requires one in the repository's manifest); None when the manifest or the
    map is malformed."""
    try:
        document = json.loads(classes_text or "")
        coverage = document.get("gpu-only-coverage", {})
    except (ValueError, AttributeError):
        return None
    if not isinstance(coverage, dict):
        return None
    rules: list[tuple[str, re.Pattern[str]]] = []
    for test, globs in coverage.items():
        if not isinstance(test, str) or not isinstance(globs, list):
            return None
        for glob in globs:
            if not isinstance(glob, str) or not glob or glob.startswith("/") or ".." in glob.split("/"):
                return None
            rules.append((test, glob_rule(glob)))
    return rules


def early_proof(paths: list[str], classes_text: str | None) -> tuple[bool, str]:
    """Return (early, reason): whether a pull request should run the full GPU
    proof now instead of the cheap lane, leaving it to the merge group.

    Fails closed on an empty list or a malformed path, on any path in
    GPU_RELEVANT or ALWAYS, on any path a gpu-only-coverage glob matches, and
    when the base has no test class manifest with a pr-fast test or a
    malformed gpu-only-coverage map (`classes_text` is the base's
    scripts/ctest_classes.json).
    """
    if not has_pr_fast_tests(classes_text):
        return True, "the base has no test class manifest with a pr-fast test"
    coverage = gpu_only_coverage(classes_text)
    if coverage is None:
        return True, "the base's gpu-only-coverage map is malformed"
    if not paths:
        return True, "no changed paths were supplied"
    for path in paths:
        if not path or path.startswith("/") or ".." in path.split("/"):
            return True, f"unexpected path {path!r}"
        if any(rule.fullmatch(path) for rule in ALWAYS_EARLY + GPU_RELEVANT):
            return True, f"{path} can only be proved on a GPU"
        if framework_test_needs_gpu(path, classes_text):
            return True, f"{path} is a gpu-class framework test only the GPU proof runs"
        for test, rule in coverage:
            if rule.fullmatch(path):
                return True, f"{path} is covered only by {test}, which only the GPU proof runs"
    return False, f"none of the {len(paths)} changed paths needs a GPU adapter"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--files0-from", type=Path)
    parser.add_argument(
        "--early-proof",
        action="store_true",
        help="print `early` or `cheap`: whether a pull request should run the full proof now",
    )
    parser.add_argument(
        "--control-path",
        action="store_true",
        help="print `control` or `cheap`: whether a change touches the proof's control path",
    )
    parser.add_argument(
        "--classes-file", type=Path,
        help="the base's scripts/ctest_classes.json, read by --early-proof and --control-path; a missing or empty file means no cheap lane",
    )
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    paths: list[str] | None = list(args.paths)
    if args.files0_from is not None:
        listed = read_files0(args.files0_from.read_bytes())
        paths = None if listed is None else paths + listed
    if paths is not None and not all(canonical_path(path) for path in paths):
        paths = None
    if paths is None:
        # A malformed list is judged by the most conservative answer of each mode.
        print("classify: the changed-path list is malformed", file=sys.stderr)
        print("control" if args.control_path else "early" if args.early_proof else "required")
        return 0
    classes_text = None
    if args.classes_file is not None:
        try:
            classes_text = args.classes_file.read_text(encoding="utf-8")
        except OSError:
            classes_text = None
    if args.control_path:
        control, reason = control_path(paths, classes_text)
        print(f"classify: {reason}", file=sys.stderr)
        print("control" if control else "cheap")
        return 0
    if args.early_proof:
        early, reason = early_proof(paths, classes_text)
        print(f"classify: {reason}", file=sys.stderr)
        print("early" if early else "cheap")
        return 0
    required, reason = classify(paths)
    print(f"classify: {reason}", file=sys.stderr)
    print("required" if required else "not-required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
