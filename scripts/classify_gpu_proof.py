#!/usr/bin/env python3
"""Decide whether a change can affect the Locked macOS GPU proof.

    classify_gpu_proof.py --files0-from PATH   # NUL-separated changed paths
    classify_gpu_proof.py PATH...

Prints `required` or `not-required` and exits 0; exit 2 means it was invoked
wrongly, and a caller treats anything but `not-required` as `required`.

With --early-proof it instead prints `early` or `cheap` for a pull request:
`early` when any changed path can only be proved on a GPU (GPU_RELEVANT), is
the source of a framework test the base classes as gpu, or of a new test the
base does not class yet unless the change's own manifest (--head-classes-file)
classes it pr-fast, matches a glob the base's ctest_classes.json records under gpu-only-coverage
for a test only the GPU lane runs, or the list is empty or malformed, and
`cheap` otherwise. A base without this flag exits 2, which the workflow reads as
`early`. The merge group runs the full proof whatever this says.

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

The one input --early-proof takes from the change itself is its own
scripts/ctest_classes.json, and only to place a test the base does not know.
The cheap lane labels its tests from that same manifest and runs `ctest -L
pr-fast` on the same Mac with VELLUM_REQUIRE_GPU=ON, so a new test the change
classes pr-fast still runs before merge. A test the base already classes is
judged by the base alone, and the merge group runs the full proof regardless.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ElementTree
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


# The CTest class contract (cmake/VellumTestClasses.cmake, test_ctest_classes.py).
TEST_CLASSES = ("pr-fast", "gpu", "slow")
# Kept equal to scripts/timing_tests.py CLOCK (test_classify_gpu_proof.py checks).
CLOCK = re.compile(
    r"\b(?:steady_clock|high_resolution_clock|system_clock|mach_absolute_time|"
    r"CACurrentMediaTime|CFAbsoluteTimeGetCurrent|clock_gettime|timeIntervalSinceNow|"
    r"dateWithTimeIntervalSinceNow|maximumFramesPerSecond)\b")


def manifest_names(text: str | None, key: str) -> set[str] | None:
    """The names a valid manifest lists under classes[key] (or `timing`); None
    unless the manifest meets the class contract: the schema, exactly the
    known classes, lists of names, and no test in two classes."""
    try:
        document = json.loads(text or "")
    except ValueError:
        return None
    if not isinstance(document, dict) or document.get("schema") != "vellum.ctest-classes.v1":
        return None
    classes, timing = document.get("classes"), document.get("timing", [])
    if not isinstance(classes, dict) or set(classes) != set(TEST_CLASSES):
        return None
    every = [name for names in classes.values() if isinstance(names, list) for name in names]
    if (any(not isinstance(names, list) for names in classes.values()) or not isinstance(timing, list)
            or not all(isinstance(name, str) and name for name in every + timing)
            or len(every) != len(set(every))):
        return None
    return set(timing) if key == "timing" else set(classes[key])


def head_admits(name: str, path: str, classes_text: str | None, head_classes_text: str | None,
                head_root: Path | None) -> bool:
    """Whether the change's own manifest places a test the base does not class
    in the cheap lane: the manifest is valid and classes it pr-fast, neither
    manifest lists it as timing (the stress run is in the full proof only),
    and its source, read from the change's checkout, reads no clock."""
    pr_fast = manifest_names(head_classes_text, "pr-fast")
    if pr_fast is None or name not in pr_fast or name in (manifest_names(head_classes_text, "timing") or ()):
        return False
    try:
        base_timing = json.loads(classes_text or "").get("timing", [])
        if not isinstance(base_timing, list) or name in base_timing or head_root is None:
            return False
        return not CLOCK.search((head_root / path).read_text(encoding="utf-8"))
    except (ValueError, AttributeError, OSError, UnicodeDecodeError):
        return False


def framework_test_needs_gpu(path: str, classes_text: str | None,
                             head_classes_text: str | None = None, head_root: Path | None = None) -> bool:
    """Whether `path` is a framework test source whose ctest the base lists in
    the gpu class, or lists in no class at all (a new test) unless
    head_admits() places it in the cheap lane, which runs exactly pr-fast."""
    name = framework_test_name(path)
    if name is None:
        return False
    try:
        classes = json.loads(classes_text or "")["classes"]
        listed = {cls: set(names) for cls, names in classes.items() if isinstance(names, list)}
    except (ValueError, KeyError, TypeError, AttributeError):
        return True
    if name in listed.get("gpu", set()):
        return True
    if any(name in names for names in listed.values()):
        return False
    return not head_admits(name, path, classes_text, head_classes_text, head_root)


def framework_test_name(path: str) -> str | None:
    match = FRAMEWORK_TEST_SOURCE.fullmatch(path)
    return "vellum.framework." + match.group(1).replace("_", "-") if match else None


def admitted_tests(paths: list[str], classes_text: str | None, head_classes_text: str | None,
                   head_root: Path | None) -> list[str]:
    """The tests the change's own manifest admits to the cheap lane: the guard
    requires each to have run and passed there."""
    return sorted({framework_test_name(path) for path in paths
                   if framework_test_name(path) and framework_test_needs_gpu(path, classes_text) and
                   not framework_test_needs_gpu(path, classes_text, head_classes_text, head_root)})


def unproven_tests(names: list[str], junit_text: str | None) -> list[str]:
    """Of `names`, those the cheap lane's `ctest --output-junit` report does not
    show as registered, enabled, run and passed."""
    try:
        cases = {case.get("name"): case for case in ElementTree.fromstring(junit_text or "").iter("testcase")}
    except ElementTree.ParseError:
        return list(names)
    return [name for name in names if name not in cases or cases[name].get("status") != "run"
            or any(cases[name].find(tag) is not None for tag in ("failure", "error", "skipped"))]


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


def early_proof(paths: list[str], classes_text: str | None, head_classes_text: str | None = None,
                head_root: Path | None = None) -> tuple[bool, str]:
    """Return (early, reason): whether a pull request should run the full GPU
    proof now instead of the cheap lane, leaving it to the merge group.

    Fails closed on an empty list or a malformed path, on any path in
    GPU_RELEVANT or ALWAYS, on any path a gpu-only-coverage glob matches, and
    when the base has no test class manifest with a pr-fast test or a
    malformed gpu-only-coverage map (`classes_text` is the base's
    scripts/ctest_classes.json). `head_classes_text`, the change's own
    manifest, is read only for new framework tests the base does not class.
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
        if framework_test_needs_gpu(path, classes_text, head_classes_text, head_root):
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
        "--classes-file", type=Path,
        help="the base's scripts/ctest_classes.json, read by --early-proof; a missing or empty file means no cheap lane",
    )
    parser.add_argument(
        "--head-classes-file", type=Path,
        help="the change's own scripts/ctest_classes.json, read by --early-proof only to place "
             "a new framework test the base does not class; missing or unreadable keeps it early",
    )
    parser.add_argument("--head-root", type=Path,
                        help="the change's checkout, where an admitted test's source is read")
    parser.add_argument("--check-admitted", type=Path, metavar="JUNIT",
                        help="the cheap lane's ctest JUnit report: `early` unless every admitted test passed in it")
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    paths = list(args.paths)
    if args.files0_from is not None:
        paths += [item for item in args.files0_from.read_bytes().decode("utf-8").split("\0") if item]
    if args.early_proof:
        classes_text = None
        if args.classes_file is not None:
            try:
                classes_text = args.classes_file.read_text(encoding="utf-8")
            except OSError:
                classes_text = None
        head_classes_text = None
        if args.head_classes_file is not None:
            try:
                head_classes_text = args.head_classes_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                head_classes_text = None
        early, reason = early_proof(paths, classes_text, head_classes_text, args.head_root)
        admitted = [] if early else admitted_tests(paths, classes_text, head_classes_text, args.head_root)
        if admitted:
            reason += "; admitted by the change's manifest: " + ", ".join(admitted)
        if admitted and args.check_admitted is not None:
            try:
                junit = args.check_admitted.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                junit = None
            missing = unproven_tests(admitted, junit)
            if missing:
                early, reason = True, "admitted tests did not run and pass: " + ", ".join(missing)
        print(f"classify: {reason}", file=sys.stderr)
        print("early" if early else "cheap")
        return 0
    required, reason = classify(paths)
    print(f"classify: {reason}", file=sys.stderr)
    print("required" if required else "not-required")
    return 0


if __name__ == "__main__":
    sys.exit(main())
