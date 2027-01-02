#!/usr/bin/env python3
from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
from unittest import mock
from pathlib import Path
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

EXPECTED_RUNNERS = {
    "android-emulator.yml": ("__hosted__", "ubuntu-24.04"),
    "android.yml": ("__hosted__", "ubuntu-24.04"),
    "authority-activation.yml": ("__hosted__", "ubuntu-latest"),
    "authority-release.yml": ("__hosted__", "ubuntu-latest"),
    "flake-quarantine.yml": ("__hosted__", "ubuntu-latest"),
    "flake-shadow-judge.yml": ("__hosted__", "ubuntu-latest"),
    "framework-trusted-verify.yml": ("__hosted__", "ubuntu-24.04"),
    "gpu-macos-intel.yml": ("__hosted__", "macos-15-intel"),
    "gpu-macos.yml": (
        "VELLUM_LOCAL_MACOS_RUNS_ON_JSON",
        '["macos-15"]',
    ),
    "ios-installed-runtime.yml": ("__hosted__", "macos-26"),
    "ios.yml": ("__hosted__", "macos-15"),
    "linux.yml": ("__mixed__", ""),
    "observatory-overdue-issue.yml": ("__hosted__", "ubuntu-latest"),
    "offgate-heartbeat.yml": ("__hosted__", "ubuntu-latest"),
    "offgate-report.yml": ("__hosted__", "ubuntu-latest"),
    "product-quality.yml": (
        "VELLUM_LINUX_RUNS_ON_JSON",
        '["ubuntu-latest"]',
    ),
    "provenance.yml": (
        "VELLUM_LINUX_RUNS_ON_JSON",
        '["ubuntu-latest"]',
    ),
    "pulp-observatory-receiver.yml": (
        "VELLUM_LINUX_RUNS_ON_JSON",
        '["ubuntu-latest"]',
    ),
    "gpu-proof-guard.yml": ("__hosted__", "ubuntu-latest"),
    "gpu-proof-hold-cancel.yml": ("__hosted__", "ubuntu-24.04"),
    "gpu-proof-periodic.yml": ("__hosted__", "ubuntu-latest"),
    "pulp-observatory-watchdog.yml": ("__hosted__", "ubuntu-latest"),
    "review-verdict.yml": ("__hosted__", "ubuntu-24.04"),
    "review-verdict-merge-group.yml": ("__hosted__", "ubuntu-24.04"),
    "rule-data-split.yml": (
        "VELLUM_LINUX_RUNS_ON_JSON",
        '["ubuntu-latest"]',
    ),
    "rmlui.yml": (
        "VELLUM_RMLUI_MACOS_RUNS_ON_JSON",
        '["macos-15"]',
    ),
    "review-verdict-trigger.yml": ("__hosted__", "ubuntu-24.04"),
    "shipyard-admission-rule.yml": ("__hosted__", "ubuntu-24.04"),
    "release-cadence-check.yml": ("__hosted__", "ubuntu-latest"),
    "release-path-review.yml": ("__hosted__", "ubuntu-24.04"),
    "release-path-review-trigger.yml": ("__hosted__", "ubuntu-24.04"),
    "release-policy.yml": ("__hosted__", "ubuntu-latest"),
    "release-publish-rehearsal.yml": ("__hosted__", "ubuntu-24.04"),
    "release-tag.yml": ("__hosted__", "ubuntu-24.04"),
    "release-watchdog.yml": ("__hosted__", "ubuntu-latest"),
    "readme-quick-start.yml": (
        "VELLUM_MACOS_RUNS_ON_JSON",
        '["macos-15"]',
    ),
    # Hosted runners only: one selection job, the browser build, and the build
    # job whose matrix picks among four literal labels.
    "sdk-desktop-release.yml": ("__desktop__", "ubuntu-24.04"),
    "sdk-release.yml": ("__mixed__", ""),
    "sdk-linux-arm64.yml": (
        "__hosted__",
        "ubuntu-24.04-arm",
    ),
    "version-at-land.yml": ("__hosted__", "ubuntu-latest"),
    "web-linux.yml": ("__hosted__", "ubuntu-24.04"),
    "windows.yml": ("__hosted__", "windows-2022"),
    "workflow-lint.yml": ("__hosted__", "ubuntu-latest"),
}

HOSTED_LABELS = (
    "ubuntu-latest",
    "ubuntu-24.04",
    "ubuntu-22.04",
    "windows-latest",
    "windows-2022",
    "windows-11-arm",
    "macos-latest",
    "macos-13",
    "macos-14",
    "macos-15",
    "macos-26",
)

NODE24_ACTION_PINS = {
    "actions/checkout": "3d3c42e5aac5ba805825da76410c181273ba90b1",  # v7.0.1
    "actions/create-github-app-token": "1b10c78c7865c340bc4f6099eb2f838309f1e8c3",
    "actions/download-artifact": "3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c",  # v8.0.1
    "actions/setup-node": "820762786026740c76f36085b0efc47a31fe5020",  # v7.0.0
    "actions/setup-python": "ece7cb06caefa5fff74198d8649806c4678c61a1",  # v6.3.0
    "actions/upload-artifact": "043fb46d1a93c77aae656e7c1c64a875d1fc6a0a",  # v7.0.1
    "browser-actions/setup-chrome": "2e1d749697dd1612b833dba4a722266286fbefcd",  # v2.1.2
}
ACTION_USE = re.compile(r"^\s*-?\s*uses:\s+([^./\s][^@\s]+)@([0-9a-f]{40})\s*$")

CHROME_ACTION = "browser-actions/setup-chrome"

# Jobs that drive a browser fixture. Job environments do not inherit, so each
# one must provision the pinned browser itself rather than rely on a browser
# happening to exist on the runner.
BROWSER_JOBS = {
    "gpu-macos.yml": ("gpu-macos-arm64", "sterile-consumer"),
    "sdk-release.yml": ("validate-sdk-artifacts",),
}

# The fleet selector both gpu-macos.yml proof jobs fall back to: merge-group
# runs take the merge-group class variable when it is set, and everything else
# (push included, so a main re-proof never queues ahead of a merge-queue entry)
# is the reviewed local variable with a hosted fallback.
# A class of its own counts only while the local selector names the fleet.
# Shipyard moves an unhealthy lane by writing the hosted value there, so that
# one variable must move every class with it.
ON_FLEET = "contains(vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON, 'vellum-build-macos')"
GPU_RUNS_ON = (
    "runs-on: ${{ fromJSON((github.event_name == 'merge_group' && " + ON_FLEET + " && "
    "vars.VELLUM_LOCAL_MACOS_MERGE_GROUP_RUNS_ON_JSON) "
    "|| vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON || '[\"macos-15\"]') }}"
)
FLEET_EXPRESSION = GPU_RUNS_ON[len("runs-on: ${{ fromJSON("):-len(") }}")]
# decide's runner: a repository variable holding a JSON label list, so it can
# move to a local Linux lane without a workflow change, defaulting to hosted.
DECIDE_RUNNER = "(vars.VELLUM_DECIDE_RUNS_ON_JSON || '[\"ubuntu-24.04\"]')"
DECIDE_RUNS_ON = "runs-on: ${{ fromJSON(" + DECIDE_RUNNER[1:-1] + ") }}"
# Only exactly `on` turns the early decision on.
PREDECIDE_ON = "vars.VELLUM_GPU_PREDECIDE == 'on'"
# gpu-macos-arm64 takes decide's runner when decide ran and says the run will
# only report a reused or uncovered proof, and otherwise exactly the fleet
# selector.
GPU_JOB_RUNS_ON = (
    "runs-on: ${{ fromJSON((needs.defer.outputs.deferred == 'true' && " + DECIDE_RUNNER + ") || ("
    + PREDECIDE_ON + " && needs.decide.result == 'success' && "
    "(needs.decide.outputs.unaffected == 'true' || needs.decide.outputs.reused_run != '') && "
    + DECIDE_RUNNER + ") || " + FLEET_EXPRESSION + ") }}"
)

# sterile-consumer selects a hosted runner when gpu-macos-arm64 reported a
# reused proof, a change the proof does not cover or a cheap pull-request lane
# (the job then only prints a notice), or ran the journey itself in `proof-vm`
# mode and it passed (the job then only verifies that evidence). Otherwise,
# while the local selector is set, it takes its own fleet class from
# VELLUM_LOCAL_MACOS_STERILE_RUNS_ON_JSON when that is set, for every event;
# unset, exactly the GPU selector.
STERILE_CLASS_WHEN = (
    "(" + ON_FLEET + " && "
    "vars.VELLUM_LOCAL_MACOS_STERILE_RUNS_ON_JSON)"
)
STERILE_HOSTED_WHEN = (
    "(needs.gpu-macos-arm64.outputs.reused_run != '' || "
    "needs.gpu-macos-arm64.outputs.unaffected == 'true' || "
    "needs.gpu-macos-arm64.outputs.cheap == 'true' || "
    "needs.gpu-macos-arm64.outputs.sterile_in_proof_vm == 'true') && '[\"ubuntu-24.04\"]'"
)
STERILE_RUNS_ON = (
    "runs-on: ${{ fromJSON((" + STERILE_HOSTED_WHEN + ") || " + STERILE_CLASS_WHEN + " || "
    + GPU_RUNS_ON[len("runs-on: ${{ fromJSON("):-len(") }}")] + ") }}"
)
# Helper jobs in gpu-macos.yml, by name, with their exact runner. They never
# run a proof, so they are not held to the GPU selector.
GPU_HOSTED_JOBS = {
    "sdk-intel-release": "runs-on: macos-15-intel",
    "sdk-ios-device-release": "runs-on: macos-15",
    "sdk-ios-simulator-release": "runs-on: macos-15",
    "sdk-android-release": "runs-on: ubuntu-24.04",
    "cancel-destroyed-groups": "runs-on: ubuntu-24.04",
    "gpu-input-key-lookup": "runs-on: ubuntu-24.04",
    "decide": DECIDE_RUNS_ON,
    "defer": DECIDE_RUNS_ON,
    # Builds no GPU proof: the off-slot packaging measurement, always hosted
    # because it executes merge-group candidate code.
    "gpu-package-offslot": "runs-on: macos-15",
}
# decide runs only when switched on and only where it can decide, so with the
# variable unset the proof job starts exactly as it did before.
DECIDE_IF = (
    "    if: " + PREDECIDE_ON + " && (github.event_name == 'pull_request' || "
    "github.event_name == 'merge_group' || "
    "(github.event_name == 'push' && github.ref == 'refs/heads/main')) && "
    "(github.event_name != 'pull_request' || "
    "github.event.pull_request.head.repo.full_name == github.repository)"
)
DECIDE_OUTPUTS = (
    "      unaffected: ${{ steps.classify.outputs.unaffected }}\n"
    "      reused_run: ${{ steps.reuse.outputs.run_id }}"
)
# The steps decide copies from gpu-macos-arm64, byte for byte, so its answer
# is the answer the proof job itself reaches.
DECIDE_STEPS = (
    "Check out full preserved Vellum history without credentials",
    "Classify the change against the base's rules",
    "Reuse an identical-tree proof",
)
# decide's one step of its own, after the copies: a merge group's wait for the
# entry ahead to queue its proof (scripts/order_queue_proofs.py).
ORDER_STEP = "Queue behind the entry ahead"
ORDER_IF = ("        if: github.event_name == 'merge_group' && "
            "steps.classify.outputs.unaffected != 'true' && steps.reuse.outputs.run_id == ''\n")


# The queue-order step's whole run text, byte for byte. The script holds the
# token, so it must be main's copy: tip is main's tip from the checkout, the
# same ref the classifier and selector come from, strictly below this commit;
# a failed extraction ends the step before anything runs; and only the
# extracted copy runs.
ORDER_RUN = """\
          set -uo pipefail
          trusted="$RUNNER_TEMP/trusted-order-queue-proofs.py"
          if ! { tip="$(git rev-parse -q --verify 'refs/remotes/origin/main^{commit}')" &&
              [ "$tip" != "$(git rev-parse "$GITHUB_SHA^{commit}")" ] &&
              git merge-base --is-ancestor "$tip" "$GITHUB_SHA" &&
              git show "$tip:scripts/order_queue_proofs.py" > "$trusted" 2>/dev/null; }; then
            echo "::notice::no trusted order_queue_proofs.py on main's tip; the proof queues now"
            exit 0
          fi
          python3 -I "$trusted" --repository "$GITHUB_REPOSITORY" \\
            --ref "$GITHUB_REF" --event-base "${EVENT_BASE:-}" --max-wait 600
"""


# decide's whole body, every step in order with every key, but no comments or
# blank lines, and the two run bodies it copies from gpu-macos-arm64 folded to
# a marker (test_decide_reaches_the_answer_the_proof_job_reaches holds them
# byte-equal to the proof job's). Any added, unnamed or duplicate step, and any
# change to a shell, env, working directory, the checkout's settings or the
# job's own keys, breaks the equality.
COPIED_RUN = "        run: | <the proof job's copy>"
DECIDE_SKELETON = """\
    name: decide
    if: """ + DECIDE_IF[8:] + """
    runs-on: ${{ fromJSON(vars.VELLUM_DECIDE_RUNS_ON_JSON || '["ubuntu-24.04"]') }}
    timeout-minutes: 15
    continue-on-error: true
    outputs:
""" + DECIDE_OUTPUTS + """
    steps:
      - name: Check out full preserved Vellum history without credentials
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          fetch-depth: 0
          persist-credentials: false
      - name: Classify the change against the base's rules
        id: classify
        if: github.event_name == 'pull_request' || github.event_name == 'merge_group'
        timeout-minutes: 5
        shell: bash
""" + COPIED_RUN + """
      - name: Reuse an identical-tree proof
        id: reuse
        if: (github.event_name == 'merge_group' && steps.classify.outputs.unaffected != 'true') || (github.event_name == 'push' && github.ref == 'refs/heads/main')
        timeout-minutes: 5
        shell: bash
        env:
          GH_TOKEN: ${{ github.token }}
          EVENT_BEFORE: ${{ github.event.before }}
""" + COPIED_RUN + """
      - name: Queue behind the entry ahead
""" + ORDER_IF + """\
        continue-on-error: true
        timeout-minutes: 11
        shell: bash
        env:
          GH_TOKEN: ${{ github.token }}
          EVENT_BASE: ${{ github.event.merge_group.base_sha }}
        run: |
""" + ORDER_RUN
# The workflow-wide keys every job inherits: no defaults, and only this env.
WORKFLOW_ENV = ["VELLUM_UNLISTED_TEST_POLICY", "GIT_TERMINAL_PROMPT", "GIT_ASKPASS", "SSH_ASKPASS",
                "GCM_INTERACTIVE", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"]


def decide_skeleton(text: str) -> str:
    out, folding, step = [], False, None
    for line in workflow_jobs(text)["decide"].splitlines():
        if folding and (not line.strip() or line.startswith(" " * 10)):
            continue
        folding = False
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("      - "):
            named = re.match(r"      - name: (.*)$", line)
            step = named.group(1) if named else None
        if step in DECIDE_STEPS[1:] and line == "        run: |":
            out.append(COPIED_RUN)
            folding = True
            continue
        out.append(line)
    return "\n".join(out) + "\n"


def inherited_problems(text: str) -> list[str]:
    head = text.split("\njobs:\n", 1)[0]
    problems = ["defaults"] if re.search(r"(?m)^defaults:", head) else []
    env = re.search(r"(?ms)^env:\n(.*?)^\S", head)
    if not env or re.findall(r"(?m)^  ([A-Za-z_][A-Za-z0-9_]*):", env.group(1)) != WORKFLOW_ENV:
        problems.append("env")
    return problems


AGREE_STEP = "Agree with the early decision"
OFF_MAC_STEP = "Refuse to build off a Mac"

def evaluate_actions_expression(expression: str, context: dict[str, str]) -> str:
    """Evaluate the GitHub Actions expression subset a runs-on selector uses.

    Strings, `github.event_name`, `vars.NAME` and `needs.JOB.outputs.NAME`
    (unset reads as ''), `==`, `!=`, `&&`, `||`, parentheses and `contains` of
    two strings (case-insensitive), with the
    documented semantics: `a && b` is `a` when `a` is falsy, else `b`;
    `a || b` is `a` when `a` is truthy, else `b`; the empty string is falsy;
    `==` and `!=` yield 'true' or ''.
    """
    tokens = re.findall(r"'(?:[^']|'')*'|==|!=|&&|\|\||[(),]|[A-Za-z_][A-Za-z0-9_.-]*", expression)
    if "".join(tokens) != re.sub(r"\s+", "", expression):
        raise ValueError(f"unsupported expression: {expression}")
    position = 0

    def peek() -> str:
        return tokens[position] if position < len(tokens) else ""

    def take() -> str:
        nonlocal position
        position += 1
        return tokens[position - 1]

    def primary() -> str:
        token = take()
        if token == "(":
            value = disjunction()
            if take() != ")":
                raise ValueError("unbalanced parentheses")
            return value
        if token == "contains":
            if take() != "(":
                raise ValueError("contains needs arguments")
            text = disjunction()
            if take() != ",":
                raise ValueError("contains needs two arguments")
            wanted = disjunction()
            if take() != ")":
                raise ValueError("contains needs two arguments")
            return "true" if wanted.lower() in text.lower() else ""
        if token.startswith("'"):
            return token[1:-1].replace("''", "'")
        if token == "github.event_name":
            return context["event_name"]
        if token.startswith(("vars.", "needs.")):
            return context.get(token, "")
        raise ValueError(f"unsupported token {token!r}")

    def comparison() -> str:
        left = primary()
        while peek() in ("==", "!="):
            equal = take() == "=="
            left = "true" if (left == primary()) == equal else ""
        return left

    def conjunction() -> str:
        left = comparison()
        while peek() == "&&":
            take()
            right = comparison()
            left = right if left else left
        return left

    def disjunction() -> str:
        left = conjunction()
        while peek() == "||":
            take()
            right = conjunction()
            left = left if left else right
        return left

    value = disjunction()
    if position != len(tokens):
        raise ValueError("trailing tokens")
    return value


JOB_HEADER = re.compile(r"^  ([A-Za-z0-9_-]+):\s*$")
GPU_GUARD = (
    "    if: github.event_name != 'pull_request' || "
    "github.event.pull_request.head.repo.full_name == github.repository || "
    "vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON == ''"
)
# gpu-macos-arm64 needs decide. A job whose need failed or was skipped is
# itself skipped, and a skipped required check reads as passing, so the proof
# job's guard is the same guard behind !cancelled(): it runs whatever
# decide concluded.
GPU_JOB_GUARD = (
    "    if: ${{ !cancelled() && ("
    + GPU_GUARD[len("    if: "):] + ") }}"
)
# A skip carries down the whole needs chain unless a job names its own status
# check, so sterile-consumer, below decide, names one too: it runs exactly
# when the proof job succeeded.
STERILE_GUARD = (
    "    if: ${{ !cancelled() && needs.gpu-macos-arm64.result == 'success' && ("
    + GPU_GUARD[len("    if: "):] + ") }}"
)

PULP_REPOSITORY = "Generous-Corp/pulp"
STEP_OUTPUT_REF = re.compile(
    r"^\$\{\{\s*steps\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)\s*\}\}$"
)
# Text a pinning step must contain to prove its output is derived from
# evidence committed in the Vellum tree, never from a live Pulp branch name.
COMMITTED_PIN_SOURCES = (
    "last_scanned_commit",  # provenance/pulp-observatory/cursor.json
    "pulp_candidate_commit",  # authority pending record
)
# A pinning step may still name a live branch for events that are not
# pull_request or merge_group; those runs pin themselves with a before/after
# live-SHA equality test instead. The literal must sit in such a branch.
LIVE_BRANCH_GUARD = 'if event in ("pull_request", "merge_group"):'
VERIFIED_POST_CHECKOUT_PINS = {
    ("provenance.yml", ".exact-boundary-pulp"),
    ("provenance.yml", ".mirror-pulp"),
}
CHECKOUT_STEP = re.compile(
    r"^(?P<indent> +)- name: (?P<name>.+)\n"
    r"(?:(?P=indent)  .*\n)*?"
    r"(?P=indent)  uses: actions/checkout@[0-9a-f]{40}\n"
    r"(?P<with>(?:(?P=indent)  .*\n)+)",
    re.M,
)
STEP_START = re.compile(r"^(?P<indent> +)- name: .*$", re.M)


MIRROR_EDGE_PIN = "tools/provenance/mirror_edge_patterns.pin.json"
# Pulp named in any form a workflow can reach it by: https, ssh, a
# server_url or repository_owner expression, or a plain owner/repo slug, in
# any letter case. Other Generous-Corp repositories (pulp-planning) do not match.
PULP_REFERENCE = re.compile(
    r"(?:generous-corp|\$\{\{\s*github\.repository_owner\s*\}\})\s*/\s*pulp(?:\.git)?(?![\w-])",
    re.I,
)
PINNED_PULP_FETCH_NAME = "Fetch the pinned Pulp mirror-edge table commit"
PINNED_PULP_GIT_DIR = '"$RUNNER_TEMP/mirror-edge-pulp.git"'
# The only step allowed to fetch Pulp outside actions/checkout, byte for byte:
# it reads the commit from the committed pin and fetches exactly that
# commit's trees into a bare repository. Any added, removed or reordered line
# fails the comparison.
PINNED_PULP_FETCH = """      - name: Fetch the pinned Pulp mirror-edge table commit
        shell: bash
        run: |
          set -euo pipefail
          pin_commit="$(python3 - <<'PY'
          import json
          import re
          pin = json.load(open("tools/provenance/mirror_edge_patterns.pin.json"))
          commit = pin["pulp_commit"]
          if re.fullmatch(r"(?:[0-9a-f]{64}|[0-9a-f]{40})", commit) is None:
              raise SystemExit("mirror edge table pin is not a full commit SHA")
          print(commit)
          PY
          )"
          pulp_git="$RUNNER_TEMP/mirror-edge-pulp.git"
          git init -q --bare "$pulp_git"
          git -C "$pulp_git" remote add origin https://github.com/Generous-Corp/pulp.git
          git -C "$pulp_git" fetch -q --depth 1 --filter=blob:none --no-tags origin "$pin_commit"
          git -C "$pulp_git" update-ref --no-deref HEAD "$pin_commit"
          test "$(git -C "$pulp_git" rev-parse HEAD)" = "$pin_commit\""""
# The only step allowed to fetch Pulp release assets, byte for byte, and only
# in gpu-macos.yml: it downloads the pulp-view-audio archive the committed
# descriptor pins (provenance/mirror/pulp-view-audio-archive.json), and the
# script it runs holds every asset to that descriptor's digests, the export
# receipt's commit and Pulp's build-provenance attestation before exporting
# the archive path.
PULP_VIEW_AUDIO_FETCH_NAME = "Fetch and verify the pinned Pulp view-audio archive"
PULP_VIEW_AUDIO_FETCH_WORKFLOW = "gpu-macos.yml"
PULP_VIEW_AUDIO_FETCH = """      - name: Fetch and verify the pinned Pulp view-audio archive
        shell: bash
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          set -euo pipefail
          python3 tools/mirror/fetch_view_audio_archive.py \\
            --root "$GITHUB_WORKSPACE" \\
            --repository Generous-Corp/pulp \\
            --output-dir "$RUNNER_TEMP/pulp-view-audio" \\
            --json > "$RUNNER_TEMP/pulp-view-audio-archive.json"
          printf 'VELLUM_VIEW_AUDIO_ARCHIVE=%s\\n' \\
            "$RUNNER_TEMP/pulp-view-audio/libpulp-view-audio.a" >> "$GITHUB_ENV\""""
# The release finalizer runs the same fetch from its trusted main checkout,
# rooted at the view-audio pin its preceding step materializes from the
# release source commit, so the archive matches the receipt the SDK was built
# from. It validates SDKs of several platforms, so it names the platform whose
# archive it pins and takes the archive's path from the receipt.
PULP_VIEW_AUDIO_RELEASE_FETCH = """      - name: Fetch and verify the pinned Pulp view-audio archive
        shell: bash
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          set -euo pipefail
          platform="$(python3 -I scripts/sdk_release_matrix.py view-audio-platform)"
          python3 tools/mirror/fetch_view_audio_archive.py \\
            --root "$RUNNER_TEMP/release-source-pin" \\
            --repository Generous-Corp/pulp \\
            --platform "$platform" \\
            --output-dir "$RUNNER_TEMP/pulp-view-audio" \\
            --json > "$RUNNER_TEMP/pulp-view-audio-archive.json"
          view_audio="$(python3 -I scripts/sdk_release_matrix.py view-audio-archive)"
          printf 'VELLUM_VIEW_AUDIO_ARCHIVE=%s\\n' "$view_audio" >> "$GITHUB_ENV\""""
# A workflow added since the isolation lint runs the fetch without this
# directory on sys.path, names the platform whose archive it pins, and leaves
# the archive's path to the receipt, because its name differs on Windows.
PULP_VIEW_AUDIO_DESKTOP_FETCH = PULP_VIEW_AUDIO_FETCH.replace("python3 tools/", "python3 -I tools/", 1).replace(
    "Generous-Corp/pulp \\\n", 'Generous-Corp/pulp \\\n            --platform "$SDK_PLATFORM" \\\n', 1).split(
        "\n          printf ", 1)[0]
PULP_VIEW_AUDIO_FETCHES = {
    PULP_VIEW_AUDIO_FETCH_WORKFLOW: PULP_VIEW_AUDIO_FETCH,
    "sdk-release.yml": PULP_VIEW_AUDIO_RELEASE_FETCH,
    "sdk-desktop-release.yml": PULP_VIEW_AUDIO_DESKTOP_FETCH,
}
# The iOS and Android SDK legs run as independent jobs, so each materializes the
# same attested archive in its own output directory. Keep every form byte-for-byte
# reviewed just like the shared fetch above.
PULP_VIEW_AUDIO_MOBILE_FETCHES = {
    "sdk-ios-device-release": '''      - name: Fetch and verify the pinned Pulp view-audio archive
        shell: bash
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          set -euo pipefail
          mkdir -p "$RUNNER_TEMP/sdk-ios-device"
          python3 -I tools/mirror/fetch_view_audio_archive.py \\
            --root "$GITHUB_WORKSPACE" \\
            --repository Generous-Corp/pulp \\
            --output-dir "$RUNNER_TEMP/sdk-ios-device/pulp-view-audio" \\
            --json > "$RUNNER_TEMP/sdk-ios-device/pulp-view-audio-archive.json"''',
    "sdk-ios-simulator-release": '''      - name: Fetch and verify the pinned Pulp view-audio archive
        shell: bash
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          set -euo pipefail
          mkdir -p "$RUNNER_TEMP/sdk-ios-simulator"
          python3 -I tools/mirror/fetch_view_audio_archive.py \\
            --root "$GITHUB_WORKSPACE" \\
            --repository Generous-Corp/pulp \\
            --output-dir "$RUNNER_TEMP/sdk-ios-simulator/pulp-view-audio" \\
            --json > "$RUNNER_TEMP/sdk-ios-simulator/pulp-view-audio-archive.json"''',
    "sdk-android-release": '''      - name: Fetch and verify the pinned Pulp view-audio archive
        shell: bash
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          set -euo pipefail
          for abi in arm64-v8a x86_64; do
            input="$RUNNER_TEMP/sdk-android-$abi"
            mkdir -p "$input"
            python3 -I tools/mirror/fetch_view_audio_archive.py \\
              --root "$GITHUB_WORKSPACE" \\
              --repository Generous-Corp/pulp \\
              --output-dir "$input/pulp-view-audio" \\
              --json > "$input/pulp-view-audio-archive.json"
          done''',
}
PULP_VIEW_AUDIO_MOBILE_FETCHES_BY_WORKFLOW = {
    "gpu-macos.yml": PULP_VIEW_AUDIO_MOBILE_FETCHES,
}
# The single use of the pinned repository outside the fetch step.
PINNED_PULP_GIT_DIR_USE = f"            --mirror-edge-pulp-root {PINNED_PULP_GIT_DIR} \\"
# The one step that names Pulp only to read GitHub metadata and the
# routing-contract execution artifact. Every gh invocation in it must be one
# of these, verbatim; anything else (contents/, git/blobs, raw downloads,
# another artifact) fails.
PULP_API_READER = ("provenance.yml", "Test authority protocol and negative controls")
PULP_API_READER_GH_CALLS = {
    'api "repos/$GITHUB_REPOSITORY/commits/$GITHUB_SHA/check-runs?per_page=100"',
    'api "repos/Generous-Corp/pulp/commits/$PULP_ACCEPTANCE_SHA/check-runs?per_page=100"',
    'api "repos/$repository/actions/runs/$run_id"',
    'api "repos/$repository/pulls?state=open&per_page=100"',
    'api "repos/$repository/pulls/$pull_number"',
    'api "repos/$repository/compare/$base_commit...$head_commit"',
    'api "repos/$repository/git/commits/$merge_base_commit"',
    'api "repos/$repository/git/commits/$head_commit"',
    'api "repos/$repository/git/trees/$merge_base_tree?recursive=1"',
    'api "repos/$repository/git/trees/$head_tree?recursive=1"',
    'api "repos/$repository/issues/$pull_number/comments?per_page=100"',
    # The one GraphQL read: whether a pull request is in its merge queue. The
    # query itself is held by the step digest below.
    "api graphql",
    "api repos/Generous-Corp/pulp/git/ref/heads/main",
    'run download "$run_id" --name pulp-vellum-routing-contract-execution',
    'run download "$run_id" --name vellum-parity-proof-execution',
}
# Push and tag runs bring the exact-boundary checkout to the live Pulp main
# the reader just read, by that exact SHA and only forward along main, so the
# judgment does not race main moving after the checkout step. These are the
# only git commands the reader runs, verbatim.
PULP_API_READER_GIT_CALLS = {
    "git -C .exact-boundary-pulp rev-parse HEAD",
    'git -C .exact-boundary-pulp fetch --no-tags origin "$live_pulp_main"',
    'git -C .exact-boundary-pulp merge-base --is-ancestor "$checked_out" "$live_pulp_main"',
    'git -C .exact-boundary-pulp checkout --detach "$live_pulp_main"',
}
# The reader step itself, byte for byte (sha256 of its text without trailing
# blank and comment lines). Shell and Python can assemble a command or a
# repository name in ways no line check reads (`eval "g""h ..."`, a
# backslash continuation inside a word, a glued `os.system` argument, a
# value written to a file for a later step), so any change to the reader is
# a reviewed change to this digest. The checks below only explain a failure.
PULP_API_READER_SHA256 = "ed28eabdbb950025f0aacb7575c818a828435527c9274fb905b47bb7a1079447"
# The reader reshapes the GitHub responses it fetched through this script, so
# the script is part of the reader: it is pinned byte for byte like the step
# and must carry no transport of its own (every read stays a gh call above).
PULP_API_READER_COLLECTOR = ROOT / "tools" / "provenance" / "collect_release_evidence.py"
PULP_API_READER_COLLECTOR_SHA256 = "2a6c62635b00d636d5e19b019c28557549050361ad0e147dc0a2bbecd52e9b6c"
# The collector judges approvals with the counted-verdict parser, so that
# module is part of the reader too: pinned and transport-free like it.
PULP_API_READER_VERDICTS = ROOT / "scripts" / "counted_verdicts.py"
PULP_API_READER_VERDICTS_SHA256 = "424325df66e2447a34086e40307b58e772617365fc5fe71a8d552978ebebba5b"
# Every reader line that names Pulp, stripped, verbatim. A new line naming
# Pulp (an anchor, an env export, a command through a variable) fails.
PULP_API_READER_PULP_LINES = {
    '"repos/Generous-Corp/pulp/commits/$PULP_ACCEPTANCE_SHA/check-runs?per_page=100" \\',
    'if [[ "$repository" == "Generous-Corp/pulp" ]]; then',
    'live_pulp_main="$(gh api repos/Generous-Corp/pulp/git/ref/heads/main --jq .object.sha)"',
    'after_pulp_main="$(gh api repos/Generous-Corp/pulp/git/ref/heads/main --jq .object.sha)"',
}
# A command reached through a variable (`g=git; $g clone ...`).
COMMAND_INDIRECTION = re.compile(
    r"\b\w+=['\"]?(?:git|gh|curl|wget|python3?|bash|sh)\b"
    r"|(?:^|[;&|(`]|\$\()\s*\$\{?\w+\}?\s+(?:repo|clone|api|fetch|run|-c)\b"
)
STEP_STATE_EXPORT = re.compile(r"GITHUB_(?:ENV|OUTPUT|PATH)\b")
# An anchor or alias name is any run of non-space, non-flow characters.
YAML_ANCHOR_OR_ALIAS = re.compile(r"(?:^\s*-\s+|:\s+|[\[{,]\s*|^\s*)[&*][^\s\[\]{},]")
# Transports that bypass gh entirely.
PULP_API_READER_FORBIDDEN = re.compile(
    r"\b(?:curl|wget|urllib|requests|http\.client|socket|subprocess|nc)\b"
    r"|raw\.githubusercontent|codeload\.|\b(?:tarball|zipball)\b|contents/|git/blobs",
    re.I,
)
# Triggers whose runs act on unmerged or queued code: a pull request, a
# merge-queue entry, or a workflow_run fired by either.
QUEUE_GATED_EVENTS = {
    "pull_request", "pull_request_target", "pull_request_review", "merge_group",
    "workflow_run", "workflow_call",
}
BLOCK_SCALAR = re.compile(r"(?:^|:|-)\s*[|>][-+0-9]*\s*(?:#.*)?$")


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def yaml_line_kinds(text: str) -> list[str]:
    """Classify each line as 'blank', 'comment' (a comment a YAML parser
    drops), 'block' (block-scalar content, including lines that look like
    comments: they are script text), or 'node'. A block scalar's content is
    every following line indented beyond the key that opened it; a less
    indented line ends it, which is the YAML rule for a parent's indentation."""
    kinds: list[str] = []
    block_parent: int | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if block_parent is not None:
            if not stripped or indent_of(line) > block_parent:
                kinds.append("block")
                continue
            block_parent = None
        if not stripped:
            kinds.append("blank")
        elif stripped.startswith("#"):
            kinds.append("comment")
        else:
            kinds.append("node")
            if BLOCK_SCALAR.search(line):
                key = re.match(r"^(\s*)(?:-\s+)?", line)
                block_parent = len(key.group(0)) if key else indent_of(line)
    return kinds


def workflow_events(text: str) -> set[str]:
    """Event names under the top-level `on:` key, in scalar, flow-sequence,
    flow-mapping or block form."""
    lines = text.splitlines()
    kinds = yaml_line_kinds(text)
    for index, line in enumerate(lines):
        match = re.match(r"""^(?:on|"on"|'on'|true):(.*)$""", line)
        if kinds[index] != "node" or match is None:
            continue
        inline = re.sub(r"\s#.*$", "", match.group(1)).strip()
        if inline:
            if inline[0] in "[{":
                return {
                    item.split(":")[0].strip().strip("'\"")
                    for item in inline.strip("[]{}").split(",") if item.strip()
                }
            return {inline.strip("'\"")}
        events: set[str] = set()
        child: int | None = None
        for following, kind in zip(lines[index + 1:], kinds[index + 1:]):
            if kind in ("blank", "comment"):
                continue
            depth = indent_of(following)
            if depth == 0:
                break
            child = depth if child is None else child
            if depth == child:
                events.add(re.sub(r"^-\s*", "", following.strip()).split(":")[0].strip("'\""))
        return events
    return set()


def queue_gated(text: str) -> bool:
    return bool(workflow_events(text) & QUEUE_GATED_EVENTS)


def workflow_items(text: str) -> tuple[list[dict[str, object]], list[tuple[int, str]]]:
    """Split a workflow into steps and the lines outside every step.

    Each `- ` item of a `steps:` list is a step, whatever key it starts with.
    A step records its name (None when unnamed), whether `name:` is its first
    key, and its lines; YAML comments are kept out of `code`, script text is
    not. Lines outside steps (workflow and job headers, env, container,
    services, job-level uses) are returned with their line numbers."""
    lines = text.splitlines()
    kinds = yaml_line_kinds(text)
    steps: list[dict[str, object]] = []
    in_step = [False] * len(lines)
    index = 0
    while index < len(lines):
        if kinds[index] == "node" and re.match(r"^\s*steps:\s*$", lines[index]):
            owner = indent_of(lines[index])
            item_indent: int | None = None
            cursor = index + 1
            current: dict[str, object] | None = None
            while cursor < len(lines):
                line, kind = lines[cursor], kinds[cursor]
                if kind == "node":
                    depth = indent_of(line)
                    if item_indent is None:
                        if not line.strip().startswith("- ") or depth < owner:
                            break
                        item_indent = depth
                    if depth < item_indent or (depth == item_indent and not line.strip().startswith("- ")):
                        break
                    if depth == item_indent:
                        first = re.match(r"^\s*-\s+([A-Za-z0-9_-]+):\s*(.*)$", line)
                        current = {"start": cursor, "lines": [], "code": [], "kinds": [],
                                   "first_key": first.group(1) if first else "",
                                   "name": None, "key_indent": item_indent + 2}
                        steps.append(current)
                if current is not None:
                    current["lines"].append(line)
                    current["kinds"].append(kind)
                    if kind != "comment":
                        current["code"].append(line)
                    in_step[cursor] = True
                    named = re.match(r"^\s*(?:-\s+)?name:\s*(.+?)\s*$", line)
                    if kind == "node" and named and current["name"] is None and (
                        indent_of(line) == item_indent or indent_of(line) == current["key_indent"]
                    ):
                        current["name"] = named.group(1).strip("'\"")
                cursor += 1
            index = cursor
            continue
        index += 1
    outside = [(number, line) for number, (line, kind, inside) in enumerate(zip(lines, kinds, in_step), 1)
               if not inside and kind in ("node", "block")]
    return steps, outside


def steps_lines(steps: list[dict[str, object]]) -> set[int]:
    covered: set[int] = set()
    for step in steps:
        start = int(step["start"])
        covered.update(range(start, start + len(step["lines"])))
    return covered


def open_quoted_scalar(line: str) -> bool:
    """Whether a YAML node line opens a single- or double-quoted scalar
    without closing it, at any position a scalar can start (after `- `, a key,
    or a flow-collection separator). A continuation line of such a scalar may
    start with `#` and still be text, so the rule refuses the form instead of
    reading it. A plain scalar that happens to contain `: '` is refused too,
    which is fail-closed."""
    for start in re.finditer(r"(?:^\s*-\s+|^\s*|:\s+|[\[{,]\s*)(['\"])", line):
        quote, index = start.group(1), start.end()
        closed = False
        while index < len(line):
            char = line[index]
            if quote == '"' and char == "\\":
                index += 2
                continue
            if char == quote:
                if quote == "'" and line[index + 1:index + 2] == "'":
                    index += 2
                    continue
                closed = True
                break
            index += 1
        if not closed:
            return True
    return False


def step_text(step: dict[str, object]) -> str:
    """The step as written, without the trailing blank and comment lines that
    belong to whatever follows it."""
    lines, kinds = list(step["lines"]), list(step["kinds"])
    while lines and (kinds[-1] == "comment" or not lines[-1].strip()):
        lines.pop()
        kinds.pop()
    return "\n".join(lines)


def gh_calls(code: str) -> list[str]:
    """Each gh invocation as `<subcommand> <path or run id> [--name artifact]`,
    with options that only shape output dropped."""
    joined = re.sub(r"\\\n\s*", " ", code)
    calls = []
    for match in re.finditer(r"\bgh\s+(.*)", joined):
        tokens = re.findall(r'"[^"]*"|\S+', match.group(1))
        if tokens[:2] == ["api", "graphql"]:
            calls.append("api graphql")
        elif tokens[:1] == ["api"]:
            paths = [t for t in tokens[1:] if not t.startswith("-") and re.match(r'"?repos/', t)]
            calls.append("api " + (paths[0] if paths else "<no path>"))
        elif tokens[:2] == ["run", "download"]:
            name = tokens[tokens.index("--name") + 1] if "--name" in tokens else "<no name>"
            calls.append(f"run download {tokens[2] if len(tokens) > 2 else ''} --name {name}")
        else:
            calls.append(" ".join(tokens[:2]))
    return calls


def pulp_reach_problems(workflow: str, text: str) -> tuple[list[str], int]:
    """Problems with how a queue-gated workflow reaches Pulp, and how many
    steps name Pulp. A step that names Pulp in any form must be a named
    actions/checkout of the canonical slug (held by the checkout pin rule),
    the canonical pinned fetch, or the reviewed API reader. Nothing outside a
    step may name Pulp, and the pinned bare repository is used nowhere but
    its one verifier argument."""
    problems: list[str] = []
    reaching = 0
    fetches = 0
    lines, kinds = text.splitlines(), yaml_line_kinds(text)
    for number, (line, kind) in enumerate(zip(lines, kinds), 1):
        if kind != "node":
            continue
        if YAML_ANCHOR_OR_ALIAS.search(line):
            problems.append(f"line {number} uses a YAML anchor or alias")
        if open_quoted_scalar(line):
            problems.append(f"line {number} opens a quoted scalar that spans lines")
    steps, outside = workflow_items(text)
    # Comment-looking lines are scanned too: proving a line is a YAML comment
    # rather than quoted-scalar text is not worth the risk of hiding code.
    covered = steps_lines(steps)
    outside = [(number, line) for number, line in enumerate(lines, 1)
               if line.strip() and number - 1 not in covered]
    for number, line in outside:
        if PULP_REFERENCE.search(line):
            problems.append(f"line {number} names Pulp outside a step")
        if re.search(r"mirror-edge-pulp", line, re.I):
            problems.append(f"line {number} uses the pinned Pulp repository outside a step")
    pulp_checkout_steps = 0
    archive_fetches = 0
    archive_fetch_forms: dict[str, int] = {}
    for step in steps:
        code = "\n".join(line for line in step["lines"] if line.strip())
        name = step["name"]
        label = repr(name) if name else f"unnamed step at line {int(step['start']) + 1}"
        if name == PINNED_PULP_FETCH_NAME:
            fetches += 1
            reaching += 1
            if step_text(step) != PINNED_PULP_FETCH:
                problems.append(f"{label} is not the canonical pinned Pulp fetch")
            continue
        if name == PULP_VIEW_AUDIO_FETCH_NAME:
            archive_fetches += 1
            reaching += 1
            form = step_text(step)
            allowed = {PULP_VIEW_AUDIO_FETCHES.get(workflow)}
            allowed.update(PULP_VIEW_AUDIO_MOBILE_FETCHES_BY_WORKFLOW.get(workflow, {}).values())
            if form not in allowed:
                problems.append(f"{label} is not the canonical view-audio archive fetch")
            else:
                archive_fetch_forms[form] = archive_fetch_forms.get(form, 0) + 1
            continue
        uses = [line for line in step["lines"] if re.search(r"mirror-edge-pulp", line, re.I)]
        if uses and uses != [PINNED_PULP_GIT_DIR_USE]:
            problems.append(f"{label} uses the pinned Pulp repository beyond reading it")
        is_checkout = re.search(r"^ +(?:-\s+)?uses: actions/checkout@", code, re.M)
        if is_checkout and re.search(r"^ +repository:\s*.*\$\{\{", code, re.M):
            problems.append(f"{label} checks out a repository named by an expression")
        if not PULP_REFERENCE.search(code):
            continue
        reaching += 1
        if is_checkout:
            repository = re.findall(r"^ +repository: (.+)$", code, re.M)
            mentions = [line for line in step["lines"] if PULP_REFERENCE.search(line)]
            if repository != [PULP_REPOSITORY] or mentions != [f"{' ' * (int(step['key_indent']) + 2)}repository: {PULP_REPOSITORY}"]:
                problems.append(f"{label} names Pulp in a non-canonical form")
            # Backup to the count equality below: CHECKOUT_STEP only matches
            # a step led by `- name:`, so a checkout refused here is also
            # missing from pulp_checkouts. This check names the cause.
            elif step["first_key"] != "name":
                problems.append(f"{label} checks out Pulp without a leading name, outside the checkout pin rule")
            else:
                pulp_checkout_steps += 1
            continue
        if (workflow, name) == PULP_API_READER:
            if hashlib.sha256(step_text(step).encode("utf-8")).hexdigest() != PULP_API_READER_SHA256:
                problems.append(f"{label} is not the reviewed API reader")
            unreviewed = [call for call in gh_calls(code) if call not in PULP_API_READER_GH_CALLS]
            git_calls = re.findall(r"\bgit\s+[^\n|;)&]*", code)
            if unreviewed or any(call.strip() not in PULP_API_READER_GIT_CALLS for call in git_calls) \
                    or PULP_API_READER_FORBIDDEN.search(code):
                problems.append(f"{label} transfers Pulp content beyond its reviewed reads: {unreviewed}")
            naming = {line.strip() for line in step["lines"] if PULP_REFERENCE.search(line)}
            if naming - PULP_API_READER_PULP_LINES:
                problems.append(f"{label} names Pulp on an unreviewed line: {sorted(naming - PULP_API_READER_PULP_LINES)}")
            if STEP_STATE_EXPORT.search(code):
                problems.append(f"{label} writes step state another step could read")
            for module, digest in ((PULP_API_READER_COLLECTOR, PULP_API_READER_COLLECTOR_SHA256),
                                   (PULP_API_READER_VERDICTS, PULP_API_READER_VERDICTS_SHA256)):
                collector = module.read_bytes()
                if hashlib.sha256(collector).hexdigest() != digest:
                    problems.append(f"{label} runs a collector module ({module.name}) that is not the reviewed one")
                collector_text = collector.decode("utf-8")
                if PULP_API_READER_FORBIDDEN.search(collector_text) or re.search(
                    r"\bos\.(?:system|popen|exec|spawn|posix_spawn)|\bpty\b|\bctypes\b|\b__import__\b",
                    collector_text,
                ):
                    problems.append(f"{label} runs a collector module ({module.name}) with its own transport")
            if COMMAND_INDIRECTION.search(code):
                problems.append(f"{label} runs a command through a variable")
            continue
        problems.append(f"{label} reaches Pulp outside actions/checkout or the pinned fetch")
    if fetches > 1:
        problems.append("more than one pinned Pulp fetch step")
    expected_forms = [PULP_VIEW_AUDIO_FETCHES.get(workflow)]
    expected_forms.extend(PULP_VIEW_AUDIO_MOBILE_FETCHES_BY_WORKFLOW.get(workflow, {}).values())
    for form in expected_forms:
        if form is not None and archive_fetch_forms.get(form, 0) != 1:
            problems.append("missing or repeated view-audio archive fetch step")
    if archive_fetches != len([form for form in expected_forms if form is not None]):
        problems.append("more than one or an unexpected view-audio archive fetch step")
    if pulp_checkout_steps != len(pulp_checkouts(text)):
        problems.append("a Pulp checkout is not visible to the checkout pin rule")
    return problems, reaching


SECOND_TRY = re.compile(
    r"^      - name: (?P<name>.+)\n(?P<notes>(?:        #.*\n)*)(?:        if: (?P<if>.+)\n)?"
    r"        id: (?P<id>[a-z-]+)\n        timeout-minutes: 5\n        continue-on-error: true\n"
    r"(?P<rest>        uses: actions/checkout@.*\n        with:\n(?:          .*\n)+)\n"
    r"      - name: (?P=name), second try\n        if: (?P<again>.+)\n        timeout-minutes: 5\n(?P=rest)",
    re.M,
)


def without_second_tries(text: str) -> str:
    """The workflow with each checkout that is tried twice written as one step.

    The two must be the same checkout, the second right after the first and
    run exactly when the first ran and failed. Anything else stays as it is,
    for the rules on checkouts to judge as two steps.
    """
    def one(match: re.Match[str]) -> str:
        failed = f"steps.{match['id']}.outcome == 'failure'"
        if match["again"] != (f"{match['if']} && {failed}" if match["if"] else failed) or "||" in match["again"]:
            return match.group(0)
        condition = f"        if: {match['if']}\n" if match["if"] else ""
        return f"      - name: {match['name']}\n{match['notes']}{condition}{match['rest']}"
    return SECOND_TRY.sub(one, text)


def pulp_checkouts(text: str) -> list[dict[str, str]]:
    """Return every actions/checkout step that reads Generous-Corp/pulp."""
    found: list[dict[str, str]] = []
    for match in CHECKOUT_STEP.finditer(text):
        block = match.group(0)
        fields = dict(
            re.findall(r"^ +([a-z-]+): (.+)$", match.group("with"), re.M)
        )
        if not PULP_REFERENCE.fullmatch(fields.get("repository", "").strip()):
            continue
        condition = re.search(r"^ +if: (.+)$", block, re.M)
        found.append(
            {
                "name": match.group("name"),
                "path": fields.get("path", ""),
                "ref": fields.get("ref", ""),
                "if": condition.group(1) if condition else "",
            }
        )
    return found


def step_body(text: str, step_id: str) -> str | None:
    """Return the full text of the step whose `id:` is step_id."""
    marker = re.search(rf"^ +id: {re.escape(step_id)}\s*$", text, re.M)
    if marker is None:
        return None
    starts = [m for m in STEP_START.finditer(text)]
    begin = max(m.start() for m in starts if m.start() < marker.start())
    later = [m.start() for m in starts if m.start() > marker.start()]
    return text[begin : later[0] if later else len(text)]


def named_step_body(text: str, name: str) -> str | None:
    """Return the complete text of a named workflow step."""
    marker = re.search(rf"^ +- name: {re.escape(name)}\s*$", text, re.M)
    if marker is None:
        return None
    starts = [m for m in STEP_START.finditer(text)]
    later = [m.start() for m in starts if m.start() > marker.start()]
    return text[marker.start() : later[0] if later else len(text)]


def named_step_bodies(text: str, name: str) -> list[str]:
    """Return every workflow step body with the given name."""
    markers = list(re.finditer(rf"^ +- name: {re.escape(name)}\s*$", text, re.M))
    starts = [m.start() for m in STEP_START.finditer(text)]
    bodies: list[str] = []
    for marker in markers:
        later = [start for start in starts if start > marker.start()]
        bodies.append(text[marker.start() : later[0] if later else len(text)])
    return bodies


def assert_exact_boundary_pulp_pin(text: str) -> None:
    """Require the exact-boundary checkout's post-checkout pin and proof."""
    checkout = next(
        (row for row in pulp_checkouts(text) if row["path"] == ".exact-boundary-pulp"),
        None,
    )
    if checkout is None:
        raise AssertionError("provenance.yml: exact-boundary Pulp checkout is missing")
    if checkout["ref"] != "main":
        raise AssertionError(
            "exact-boundary checkout must start at literal main before pinning"
        )
    pin = named_step_body(text, "Pin pull-request and queue Pulp reads to committed evidence")
    if pin is None:
        raise AssertionError("exact-boundary checkout has no post-checkout pin step")
    condition = re.search(r"^ +if: (.+)$", pin, re.M)
    expression = condition.group(1) if condition else ""
    for event in ("pull_request", "merge_group"):
        if f"github.event_name == '{event}'" not in expression:
            raise AssertionError(
                f"exact-boundary pin must run for {event} (condition={expression!r})"
            )
    if "last_scanned_commit" not in pin:
        raise AssertionError("exact-boundary pin must derive its SHA from committed cursor evidence")
    if "exact-boundary-acknowledgement-1.json" in pin and (
        'git -C .exact-boundary-pulp merge-base --is-ancestor "$pulp_ref" HEAD' not in pin
    ):
        raise AssertionError("an acknowledgement-pinned Pulp commit must be proved on Pulp main")
    if "git -C .exact-boundary-pulp checkout --detach \"$pulp_ref\"" not in pin:
        raise AssertionError("exact-boundary pin must detach the checkout to the committed SHA")
    if 'test "$(git -C .exact-boundary-pulp rev-parse HEAD)" = "$pulp_ref"' not in pin:
        raise AssertionError("exact-boundary pin must verify detached HEAD equals the committed SHA")


def assert_mirror_pulp_pin(text: str) -> None:
    """Require every mirror checkout to pin to the newest landed receipt SHA."""
    checkouts = [row for row in pulp_checkouts(text) if row["path"] == ".mirror-pulp"]
    if not checkouts:
        raise AssertionError("provenance.yml: mirror Pulp checkout is missing")
    if any(row["ref"] != "main" for row in checkouts):
        raise AssertionError("mirror Pulp checkout must start at literal main before pinning")
    name = "Pin mirror Pulp reads to committed Decision 0010 evidence"
    pins = named_step_bodies(text, name)
    if len(pins) < len(checkouts):
        raise AssertionError("every mirror Pulp checkout needs a post-checkout pin step")
    for pin in pins:
        condition = re.search(r"^ +if: (.+)$", pin, re.M)
        expression = condition.group(1) if condition else ""
        if "steps.mirror-receipts.outputs.present == 'true'" not in expression:
            raise AssertionError("mirror Pulp pin must run only when a landed receipt is present")
        if "refs[-1]" not in pin or "receipt.get(\"pulp_sha\")" not in pin:
            raise AssertionError("mirror Pulp pin must derive the newest receipt pulp_sha")
        if "re.fullmatch(r\"(?:[0-9a-f]{64}|[0-9a-f]{40})\", ref)" not in pin:
            raise AssertionError("mirror Pulp pin must require a full 40-hex SHA")
        if 'git -C .mirror-pulp checkout --detach "$pulp_ref"' not in pin:
            raise AssertionError("mirror Pulp pin must detach the checkout to the receipt SHA")
        if 'test "$(git -C .mirror-pulp rev-parse HEAD)" = "$pulp_ref"' not in pin:
            raise AssertionError("mirror Pulp pin must verify detached HEAD equals the receipt SHA")


# The hosted Intel runner is allowed in the Intel qualification workflow, the
# tag-only GPU SDK proof, and the release validator for the Intel platform.
# These exact workflow and job scopes keep the selector fail closed.
INTEL_RUNS_ON = "runs-on: macos-15-intel"
INTEL_RUNNER_SCOPE = {("gpu-macos-intel.yml", "darwin-x64"), ("gpu-macos.yml", "sdk-intel-release"), ("sdk-release.yml", "validate-sdk-artifacts")}
# The SDK validator picks the Intel runner only for its darwin-x64 matrix entry,
# so its job-level runs-on is this exact expression and nothing else.
INTEL_CONDITIONAL_RUNS_ON = {
    ("sdk-release.yml", "validate-sdk-artifacts"):
        "${{ fromJSON(startsWith(matrix.platform, 'android-') && '[\"ubuntu-24.04\"]' || "
        "matrix.platform == 'darwin-x64' && '[\"macos-15-intel\"]' || "
        "matrix.platform == 'linux-x64' && '[\"ubuntu-24.04\"]' || "
        "matrix.platform == 'linux-arm64' && '[\"ubuntu-24.04-arm\"]' || "
        "matrix.platform == 'windows-x64' && '[\"windows-2022\"]' || "
        "matrix.platform == 'windows-arm64' && '[\"windows-11-arm\"]' || "
        "startsWith(matrix.platform, 'ios-') && '[\"xcode-27\"]' || "
        "matrix.platform == 'web-wasm32' && '[\"ubuntu-24.04\"]' || "
        "vars.VELLUM_MACOS_RUNS_ON_JSON || '[\"macos-15\"]') }}",
}


DESKTOP_RUNS_ON = (
        "${{ fromJSON(matrix.platform == 'linux-x64' && '[\"ubuntu-22.04\"]' || "
        "matrix.platform == 'linux-arm64' && '[\"ubuntu-24.04-arm\"]' || "
        "matrix.platform == 'windows-x64' && '[\"windows-2022\"]' || '[\"windows-11-arm\"]') }}")


def intel_runner_scope_errors(workflows: dict[str, str]) -> list[str]:
    """Return every place the Intel runner appears outside INTEL_RUNNER_SCOPE.

    Reads the job-level `runs-on` field from the strictly parsed workflow, so
    text in a step, comment or env value can never stand in for the runner.
    Every textual mention must be one of those parsed fields."""
    errors = []
    label = INTEL_RUNS_ON.split(": ", 1)[1]
    for name, text in sorted(workflows.items()):
        scoped = {job for workflow, job in INTEL_RUNNER_SCOPE if workflow == name}
        if label not in text and not scoped:
            continue
        doc = load_workflow_strict(text)
        jobs = doc.get("jobs") if isinstance(doc, dict) else None
        jobs = jobs if isinstance(jobs, dict) else {}
        fields = 0
        for job, body in jobs.items():
            runs_on = body.get("runs-on") if isinstance(body, dict) else None
            names_intel = label in json.dumps(runs_on)
            if job in scoped:
                expected = INTEL_CONDITIONAL_RUNS_ON.get((name, job), label)
                if runs_on != expected:
                    errors.append(f"{name} job {job} must run on `{label}` as its job-level runs-on, not {runs_on!r}")
                else:
                    fields += 1
            elif names_intel:
                errors.append(f"{name} job {job} uses the Intel runner outside its reviewed scope")
        for job in sorted(scoped - set(jobs)):
            if label in text:
                errors.append(f"{name} names the Intel runner but has no reviewed job {job}")
        if text.count(label) != fields:
            errors.append(f"{name} names the Intel runner outside a reviewed job-level runs-on field")
    return errors


def workflow_jobs(text: str) -> dict[str, str]:
    """Split the `jobs:` mapping into per-job bodies.

    Raises on any two-space entry it cannot recognize as a job header. Silently
    folding an unrecognized header into the previous job would attribute that
    job's steps to its neighbour, which would let a provisioning assertion pass
    for a job that does not provision anything.
    """
    lines = text.splitlines()
    jobs: dict[str, list[str]] = {}
    current: str | None = None
    inside = False
    for number, line in enumerate(lines, start=1):
        if line.rstrip() == "jobs:":
            inside = True
            continue
        if not inside:
            continue
        if line.strip() and not line.startswith(" "):
            break
        header = JOB_HEADER.match(line)
        if header:
            current = header.group(1)
            jobs[current] = []
            continue
        # A two-space entry that is not a recognized header would corrupt the
        # split. Job bodies are indented four or more spaces. A two-space
        # comment is not an entry; it stays with the job above it.
        if re.match(r"^  [^\s#]", line):
            raise AssertionError(
                f"line {number}: unrecognized two-space entry in jobs mapping: "
                f"{line.strip()!r}"
            )
        if current is not None:
            jobs[current].append(line)
    if not jobs:
        raise AssertionError("no jobs parsed; the jobs mapping shape changed")
    return {name: "\n".join(body) for name, body in jobs.items()}


def assert_privileged_release_coordinate_isolation(text: str) -> None:
    """Allow event identities only as comparison inputs to the coordinate loader."""
    finalizer = workflow_jobs(text).get("finalize-sdk-release")
    if finalizer is None:
        raise AssertionError("sdk-release.yml: finalize-sdk-release is missing")
    _, marker, steps = finalizer.partition("    steps:\n")
    if not marker:
        raise AssertionError("sdk-release.yml: finalizer steps are missing")
    loader = steps.split("      - name: Load validated release coordinates\n", 1)[-1].split(
        "      - name:", 1)[0]
    for variable, coordinate in (
        ("TRIGGER_RUN_ID", "github.event.workflow_run.id"),
        ("TRIGGER_RELEASE_TAG", "github.event.workflow_run.head_branch"),
        ("TRIGGER_SOURCE_COMMIT", "github.event.workflow_run.head_sha"),
    ):
        declaration = f"          {variable}: ${{{{ {coordinate} }}}}\n"
        environment, marker, _ = loader.partition("        run: |\n")
        if not marker or declaration not in environment:
            raise AssertionError(f"coordinate loader lacks trusted event identity: {variable}")
        if steps.count(coordinate) != 1:
            raise AssertionError(
                "privileged finalizer steps consume untrusted workflow_run "
                f"coordinate: {coordinate}"
            )
    required_order = (
        "Check out trusted finalizer controls",
        "Download validated release coordinates",
        "Load validated release coordinates",
        "Mint one-repository finalizer token",
    )
    positions = [steps.find(name) for name in required_order]
    if any(position < 0 for position in positions) or positions != sorted(positions):
        raise AssertionError(
            "validated release coordinates must be loaded before minting the "
            "privileged finalizer token"
        )


def assert_gpu_local_runner_policy(text: str) -> None:
    jobs = workflow_jobs(text)
    for job_name, guard in (("gpu-macos-arm64", GPU_JOB_GUARD), ("sterile-consumer", STERILE_GUARD)):
        body = jobs.get(job_name)
        if body is None:
            raise AssertionError(f"gpu-macos.yml: {job_name} is missing")
        guards = [line for line in body.splitlines() if line.startswith("    if:")]
        if guards != [guard]:
            raise AssertionError(
                f"gpu-macos.yml: {job_name} must have exactly the reviewed guard"
            )


def release_identity_problems(text: str) -> list[str]:
    """Jobs reading VELLUM_RELEASE_* must derive it or take it from needs outputs.

    $GITHUB_ENV is job-scoped, so a job that only reads the variable sees it
    unbound unless it writes it itself or maps it from a needed job's outputs.
    """
    head, _, body = text.partition("\njobs:\n")
    if not body:
        return []
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", body)
    jobs = {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}
    problems: list[str] = []
    if re.search(r"VELLUM_RELEASE_", head):
        problems.append("workflow-level VELLUM_RELEASE_* env")
    for name, job in jobs.items():
        for var in sorted(set(re.findall(r"VELLUM_RELEASE_[A-Z_]+", job))):
            if re.search(rf"{var}=", job):
                continue
            mapped = re.search(
                rf"(?m)^\s+{var}:\s*\$\{{\{{\s*needs\.([A-Za-z0-9_-]+)\.outputs\.(\w+)\s*\}}\}}\s*$",
                job)
            if not mapped:
                problems.append(f"{name}: {var} is neither derived nor mapped from needs outputs")
                continue
            producer, output = mapped.groups()
            if not re.search(rf"(?m)^\s+needs:.*\b{re.escape(producer)}\b", job):
                problems.append(f"{name}: does not need {producer}")
            if not re.search(rf"(?m)^      {output}:", jobs.get(producer, "")):
                problems.append(f"{producer}: no output {output}")
    return problems


def job_step_blocks(body: str) -> dict[str, str]:
    """Each named step of one job's body, by name, without the trailing blank
    lines and comments that introduce the next step."""
    blocks = re.split(r"(?m)^(?=      - name: )", body.split("\n    steps:\n", 1)[1])
    found = {}
    for block in blocks:
        match = re.match(r"      - name: (.*)\n", block)
        if match:
            lines = block.splitlines()
            while lines and (not lines[-1].strip() or lines[-1].lstrip().startswith("#")):
                lines.pop()
            found[match.group(1)] = "\n".join(lines) + "\n"
    return found


# The builds whose output is compared byte for byte (or published): the two
# SDK builds, the gpu-runtime pair and the RmlUi SDK pair. Each must run with
# CCACHE_DISABLE=1 so a comparison never compares a cached object with itself.
ARCHIVE_PROOF_SCRIPTS = (
    "scripts/build-sdk-artifact.sh",
    "scripts/build_sdk_artifact.py",
    "scripts/build_gpu_runtime_artifact.py",
    "scripts/build_rmlui_sdk_artifact.py",
)
# The only configures that may compile through ccache, and the one step that
# decides whether they do.
CCACHE_BUILD_STEPS = (
    "Build the cheap pull-request slice",
    "Build the tree without V8",
    "Build the release GPU slice",
    "Stress parallel text shaping with AddressSanitizer",
    "Build and check the tracing-ON foundation and trace consumer",
)
CCACHE_GATE_STEP = "Size builds to this runner"
CCACHE_LANGUAGES = ("C", "CXX", "OBJC", "OBJCXX")
CCACHE_LAUNCHER_LINE = re.compile(
    r'^\s+\$\{VELLUM_CCACHE_LAUNCHER:\+"-DCMAKE_(C|CXX|OBJC|OBJCXX)_COMPILER_LAUNCHER='
    r'\$VELLUM_CCACHE_LAUNCHER"\} \\$')


def runs_archive_proof(step: dict[str, object]) -> bool:
    """Whether a step runs one of ARCHIVE_PROOF_SCRIPTS. A shell comment and
    a bare path in a list of paths mention a script without running it; any
    other line naming one counts, which errs toward requiring the guard."""
    for line in step["code"]:
        text = line.strip()
        if text.startswith("#"):
            continue
        for script in ARCHIVE_PROOF_SCRIPTS:
            if script in text and text.rstrip(" \\") not in (script, f"- {script}"):
                return True
    return False


def step_env_values(step: dict[str, object]) -> dict[str, str]:
    """The step-level `env:` mapping, read from code lines only (comments are
    not code), so a commented-out key is absent."""
    key_indent = int(step["key_indent"])
    code = [line for line in step["code"] if line.strip()]
    values: dict[str, str] = {}
    inside = False
    for line in code:
        depth = indent_of(line)
        if depth == key_indent:
            inside = line.strip() == "env:"
            continue
        if inside and depth == key_indent + 2:
            match = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*):\s*(.*?)\s*$", line)
            if match:
                values[match.group(1)] = match.group(2)
        elif depth <= key_indent:
            inside = False
    return values


def ccache_policy_problems(files: dict[str, str]) -> list[str]:
    """Every reason the compiler-cache policy does not hold across these
    workflow and action files (path -> text)."""
    problems: list[str] = []
    gates = 0
    for path, text in sorted(files.items()):
        steps, outside = workflow_items(text)
        for number, line in outside:
            if "COMPILER_LAUNCHER" in line or "VELLUM_CCACHE_LAUNCHER" in line:
                problems.append(f"{path}:{number}: a compiler launcher outside a step")
        for step in steps:
            name = step["name"] or f"unnamed step at line {int(step['start']) + 1}"
            code = "\n".join(step["code"])
            label = f"{path}: {name}"
            if runs_archive_proof(step):
                if step_env_values(step).get("CCACHE_DISABLE") not in ('"1"', "'1'"):
                    problems.append(f"{label}: an archive or reproducibility build without CCACHE_DISABLE: \"1\"")
                if "LAUNCHER" in code:
                    problems.append(f"{label}: an archive or reproducibility build names a launcher")
            allowed = path.endswith("gpu-macos.yml") and name in CCACHE_BUILD_STEPS
            launcher_lines = [line for line in step["code"] if "COMPILER_LAUNCHER" in line]
            if launcher_lines and not allowed:
                problems.append(f"{label}: compiles through a launcher outside the reviewed configures")
            if allowed:
                odd = [line for line in launcher_lines if not CCACHE_LAUNCHER_LINE.match(line)]
                if odd:
                    problems.append(f"{label}: a launcher not passed as a conditional -D: {odd[0].strip()}")
                found = sorted(CCACHE_LAUNCHER_LINE.match(line).group(1)
                               for line in launcher_lines if CCACHE_LAUNCHER_LINE.match(line))
                if found != sorted(CCACHE_LANGUAGES):
                    problems.append(f"{label}: launcher languages {found}, expected {sorted(CCACHE_LANGUAGES)}")
            writes = [line for line in step["code"]
                      if "VELLUM_CCACHE_LAUNCHER=" in line and "GITHUB_ENV" in line]
            if writes:
                gates += 1
                if not (path.endswith("gpu-macos.yml") and name == CCACHE_GATE_STEP):
                    problems.append(f"{label}: chooses the compiler launcher outside {CCACHE_GATE_STEP!r}")
                for needed in ('[ "${CCACHE_REMOTE_ONLY:-}" = true ]',
                               '*"/.tartci-ccache/shared|read-only "*) true ;;',
                               "pull_request:*|merge_group:*|push:refs/heads/main)"):
                    if needed not in code:
                        problems.append(f"{label}: the launcher gate lacks {needed}")
    if gates != 1:
        problems.append(f"expected exactly one step to choose the compiler launcher, found {gates}")
    return problems


def workflow_and_action_texts(root: Path = ROOT) -> dict[str, str]:
    """Every workflow (.yml and .yaml, both of which Actions loads) and local
    action under root, by path relative to it."""
    workflows = root / ".github" / "workflows"
    files = {str(path.relative_to(root)): path.read_text(encoding="utf-8")
             for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")])}
    actions = root / ".github" / "actions"
    if actions.is_dir():
        for path in sorted(actions.rglob("action.y*ml")):
            files[str(path.relative_to(root))] = path.read_text(encoding="utf-8")
    return files


TRACING_STEP = "Build and check the tracing-ON foundation and trace consumer"


def tracing_step_run() -> str:
    """The run script of the tracing-ON step of gpu-macos.yml, as written."""
    text = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
    steps, _ = workflow_items(text)
    for step in steps:
        body = step_text(step)
        if f"name: {TRACING_STEP}" in body:
            return body
    raise AssertionError(f"gpu-macos.yml has no step named {TRACING_STEP}")


class ParserUnavailable(RuntimeError):
    """No YAML parser is available, so a workflow cannot be verified."""


class UnsafeWorkflowYaml(ValueError):
    """The workflow is valid YAML but uses a form this policy refuses to read."""


REVIEW_VERDICT_PRODUCERS = {"review-verdict.yml", "review-verdict-merge-group.yml"}
# The only jobs that hold a credential able to write commit statuses or check
# runs: GITHUB_TOKEN with workflow- or job-level `statuses: write`,
# `checks: write`, `write-all`, or no `permissions` at all (the repository
# default); an App token minted without a scope that rules both out; or any
# secret other than GITHUB_TOKEN outside the reviewed App-token action's
# inputs, since this file cannot tell what a secret can do. Each entry pins the sha256 of the job's parsed definition and
# the workflow-level keys it inherits (see holder_digest), so a holder cannot
# gain a second status route, a built context or a new client without this
# table changing in the same diff. A failing digest prints the new value.
STATUS_OR_CHECK_WRITERS = {
    ("framework-trusted-verify.yml", "framework-trusted-judge"):
        "a85e9b666c77c3afcb21bd4f9eba0a55904996c97f76d614d85a5e5578950682",
    ("release-path-review.yml", "judge"):
        "b48022e58523381c32ab879320bd104fa43b507e1b9325f75e410b97025f464c",
    ("authority-activation.yml", "authority-active"):
        "7edaa78ddf2e0f884433cbbb977e94c1e19b370a5cd117790f2c37ece930f4d2",
    ("readme-quick-start.yml", "clean-release"):
        "92589d40a8337d314e1dc8344ed9f0fc7f32e0b69af3295e45afd6d56ffe0c3d",
    ("release-tag.yml", "sign-dry-run-tag"):
        "64eb2fc784a3d2065fb77941180e5f6b0cbdde6ac1f5813a51c1799926dfd5db",
    ("release-tag.yml", "sign-release-tag"):
        "4faa3648a4af9bfc7cb3c59d22a680a2eb1ba0123494f6e38e907be44e26d27b",
    ("review-verdict.yml", "review-verdict"):
        "b208bd77b97b8bee19be4d9640900c6f3994604b16364e4d547370639646c622",
}
# Jobs that may call a reusable workflow. A called workflow runs with the
# caller's token, so none is allowed until it is reviewed here.
# offgate-report.yml holds only `contents: read` and `issues: write`, so it
# cannot write statuses or checks; each lane workflow calls it from one job.
# Each entry is bound to the exact `uses` target that was reviewed, so the job id alone grants nothing.
OFFGATE_REPORT_USES = "./.github/workflows/offgate-report.yml"
REUSABLE_WORKFLOW_CALLERS: dict[tuple[str, str], str] = {
    ("linux.yml", "offgate-report"): OFFGATE_REPORT_USES,
    ("windows.yml", "offgate-report"): OFFGATE_REPORT_USES,
}
# Dynamic job names are allowed only when their complete template is reviewed.
REVIEWED_JOB_NAME_TEMPLATES = {
    ("sdk-release.yml", "validate-sdk-artifacts"): "validate-sdk-artifacts (${{ matrix.platform }})",
    ("sdk-desktop-release.yml", "build"): "sdk-${{ matrix.platform }}-release",
    ("windows.yml", "windows"): "Windows MSVC (${{ matrix.arch }})",
    ("rmlui.yml", "rmlui-cpu"): "rmlui CPU renderer (${{ matrix.name }})",
    ("rmlui.yml", "rmlui-dawn"): "rmlui Dawn renderer (${{ matrix.platform }})",
}
PR_CONTROLLED_EVENTS = {"pull_request", "merge_group"}
TOKEN_SCOPES = {
    "actions", "attestations", "checks", "contents", "deployments", "discussions",
    "id-token", "issues", "models", "packages", "pages", "pull-requests",
    "repository-projects", "security-events", "statuses",
}
TOKEN_LEVELS = {"read", "write", "none"}
WRITE_SCOPES = ("statuses", "checks")
APP_TOKEN_ACTION = "actions/create-github-app-token"
# The reviewed App-token action. Its `with:` inputs are the only place an App
# id or key secret may appear without making the job a credential holder; the
# token it mints is judged by its `permission-*` scope instead.
APP_TOKEN_USES = f"{APP_TOKEN_ACTION}@1b10c78c7865c340bc4f6099eb2f838309f1e8c3"
SECRET_REFERENCE = re.compile(r"\bsecrets\b(?:\.([A-Za-z_][A-Za-z0-9_-]*))?", re.I)
NO_PERMISSIONS = object()

# Psych (Ruby's YAML) is the fallback parser where PyYAML is not installed. It
# refuses the same forms the PyYAML path refuses, then prints the document as JSON.
_PSYCH_STRICT_LOAD = r"""
text = STDIN.read
stream = Psych.parse_stream(text)
abort("expected exactly one YAML document") unless stream.children.length == 1
walk = lambda do |node|
  abort("YAML alias") if node.is_a?(Psych::Nodes::Alias)
  abort("YAML anchor") if node.respond_to?(:anchor) && node.anchor
  abort("explicit YAML tag") if node.respond_to?(:tag) && node.tag
  if node.is_a?(Psych::Nodes::Mapping)
    seen = {}
    node.children.each_slice(2) do |key, _value|
      abort("non-scalar mapping key") unless key.is_a?(Psych::Nodes::Scalar)
      abort("YAML merge key") if key.value == "<<" && key.plain
      abort("duplicate mapping key #{key.value}") if seen[key.value]
      seen[key.value] = true
    end
  end
  (node.children || []).each { |child| walk.call(child) }
end
walk.call(stream.children[0])
puts JSON.generate(YAML.safe_load(text))
"""


def strip_yaml_comment(line: str) -> str:
    """The line without a trailing YAML comment; a `#` inside quotes is text."""
    quote = None
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or line[index - 1] in " \t"):
            return line[:index].rstrip()
    return line


def workflow_texts() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8")
            for path in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])}


def _normalize_keys(value):
    """Mapping keys as strings, as Psych prints them (the bare `on` key is
    the boolean true in YAML 1.1), so both parsers yield the same document."""
    if isinstance(value, dict):
        return {(str(key).lower() if isinstance(key, bool) else str(key)): _normalize_keys(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_normalize_keys(item) for item in value]
    return value


def _pyyaml_strict_load(yaml, text: str):
    for event in yaml.parse(text, Loader=yaml.SafeLoader):
        if isinstance(event, yaml.AliasEvent):
            raise UnsafeWorkflowYaml("YAML alias")
        if getattr(event, "anchor", None) is not None:
            raise UnsafeWorkflowYaml("YAML anchor")
        if getattr(event, "tag", None) is not None:
            raise UnsafeWorkflowYaml("explicit YAML tag")
    nodes = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
    if len(nodes) != 1:
        raise UnsafeWorkflowYaml("expected exactly one YAML document")
    pending = [nodes[0]]
    while pending:
        node = pending.pop()
        if isinstance(node, yaml.MappingNode):
            seen = set()
            for key, item in node.value:
                if not isinstance(key, yaml.ScalarNode):
                    raise UnsafeWorkflowYaml("non-scalar mapping key")
                if key.tag == "tag:yaml.org,2002:merge":
                    raise UnsafeWorkflowYaml("YAML merge key")
                if key.value in seen:
                    raise UnsafeWorkflowYaml(f"duplicate mapping key {key.value}")
                seen.add(key.value)
                pending.extend((key, item))
        elif isinstance(node, yaml.SequenceNode):
            pending.extend(node.value)
    return yaml.safe_load(text)


def load_workflow_strict(text: str, *, allow_pyyaml: bool = True):
    """The parsed workflow, refusing anchors, aliases, merge keys, explicit tags,
    duplicate keys and multiple documents: forms that could make what this check
    reads differ from what Actions runs. Raises ParserUnavailable with no parser,
    UnsafeWorkflowYaml for a refused form and ValueError for invalid YAML."""
    yaml = None
    if allow_pyyaml:
        try:
            import yaml
        except ImportError:
            yaml = None
    if yaml is not None:
        try:
            doc = _pyyaml_strict_load(yaml, text)
        except yaml.YAMLError as error:
            raise ValueError(str(error)) from error
    else:
        ruby = shutil.which("ruby")
        if ruby is None:
            raise ParserUnavailable("neither PyYAML nor ruby is available to parse the workflow")
        done = subprocess.run([ruby, "-ryaml", "-rjson", "-e", _PSYCH_STRICT_LOAD],
                              input=text, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise UnsafeWorkflowYaml(done.stderr.strip() or "Psych refused the workflow")
        doc = json.loads(done.stdout)
    return _normalize_keys(doc)


def _grants_write(permissions, where: str) -> tuple[bool, list[str]]:
    """Whether a GITHUB_TOKEN `permissions` value can write statuses or checks.
    Anything this cannot read is a problem, never a pass."""
    if permissions is NO_PERMISSIONS:
        return True, []  # the repository default, which this file cannot see
    if permissions == "write-all":
        return True, []
    if permissions == "read-all":
        return False, []
    if not isinstance(permissions, dict):
        return True, [f"{where}: unreadable permissions {permissions!r}"]
    problems = []
    for scope, level in permissions.items():
        if scope not in TOKEN_SCOPES or not isinstance(level, str) or level not in TOKEN_LEVELS:
            problems.append(f"{where}: unreadable permission {scope!r}: {level!r}")
    if problems:
        return True, problems
    return any(permissions.get(scope) == "write" for scope in WRITE_SCOPES), []


def _app_token_writers(steps, where: str) -> tuple[bool, list[str]]:
    """Whether any step mints an App token that could write statuses or checks.
    A token minted with no `permission-*` input carries every App permission."""
    if steps is None:
        return False, []
    if not isinstance(steps, list):
        return True, [f"{where}: steps are not a list"]
    holds, problems = False, []
    for step in steps:
        if not isinstance(step, dict):
            return True, [f"{where}: a step is not a mapping"]
        if step.get("uses") != APP_TOKEN_USES:
            continue
        inputs = step.get("with") or {}
        if not isinstance(inputs, dict):
            return True, [f"{where}: App token inputs are not a mapping"]
        scoped = [(str(key).casefold(), value) for key, value in inputs.items()
                  if str(key).casefold().startswith("permission-")]
        if not scoped or any(
                any(value not in (None, "read", "none")
                    for key, value in scoped if key == f"permission-{scope}")
                for scope in WRITE_SCOPES):
            holds = True
    return holds, problems


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _secret_holder(doc: dict, body: dict, where: str) -> tuple[bool, list[str]]:
    """Whether a job can reach a secret other than GITHUB_TOKEN, outside the
    reviewed App-token action's inputs. Indexed or whole-context reads such as
    secrets[format(...)] or toJSON(secrets) cannot be resolved: a problem."""
    scanned = [doc.get("env"), doc.get("defaults")]
    for key, item in body.items():
        if key != "steps":
            scanned.append({key: item})
    steps = body.get("steps")
    for step in steps if isinstance(steps, list) else [steps]:
        if isinstance(step, dict) and step.get("uses") == APP_TOKEN_USES:
            scanned.append({key: item for key, item in step.items() if key != "with"})
        else:
            scanned.append(step)
    holds, problems = False, []
    for text in _strings(scanned):
        for match in SECRET_REFERENCE.finditer(text):
            if match.group(1) is None:
                problems.append(f"{where}: reads secrets without naming one ({text.strip()[:60]!r})")
            elif match.group(1).upper() != "GITHUB_TOKEN":
                holds = True
    return holds or bool(problems), problems


def holder_digest(doc: dict, job: str) -> str:
    """sha256 of a job's parsed definition and the workflow keys it inherits."""
    pinned = {"job": doc["jobs"][job],
              **{key: doc.get(key) for key in ("true", "on", "permissions", "env", "defaults")}}
    canonical = json.dumps(pinned, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def status_or_check_writers(doc: dict, name: str) -> tuple[set[tuple[str, str]], list[str]]:
    """The (workflow, job) pairs holding a credential that can, or might, write
    statuses or checks."""
    holders, problems = set(), []
    workflow_permissions = doc.get("permissions", NO_PERMISSIONS)
    for job, body in doc["jobs"].items():
        where = f"{name}: job {job}"
        token, token_problems = _grants_write(body.get("permissions", workflow_permissions), where)
        app, app_problems = _app_token_writers(body.get("steps"), where)
        secret, secret_problems = _secret_holder(doc, body, where)
        problems += token_problems + app_problems + secret_problems
        if token or app or secret:
            holders.add((name, job))
    return holders, problems


def _job_name_problems(name: str, job: str, body: dict) -> list[str]:
    """The check name a job reports is its `name`, or its id when it has none."""
    check_name = body.get("name", job)
    if not isinstance(check_name, str):
        return [f"{name}: job {job} has a non-string name {check_name!r}"]
    if name in REVIEW_VERDICT_PRODUCERS:
        if job != "review-verdict" or body.get("name") != "review-verdict":
            return [f"{name}: producer job {job} must be named exactly review-verdict"]
        return []
    if "${{" in check_name:
        if REVIEWED_JOB_NAME_TEMPLATES.get((name, job)) != check_name:
            return [f"{name}: job {job} has an unreviewed expression name"]
        return []
    if re.search(r"review[\s_-]*verdict", check_name, re.I):
        return [f"{name}: job {job} reports a check named {check_name!r}"]
    return []


def review_verdict_producer_problems(files: dict[str, str], *,
                                     allow_pyyaml: bool = True) -> list[str]:
    """Every way a workflow outside REVIEW_VERDICT_PRODUCERS could report review-verdict.

    Reads each workflow as parsed YAML, so quoting, flow style and layout cannot
    hide a key. Fails closed: a workflow it cannot read in full, a credential that
    can write statuses or checks outside STATUS_OR_CHECK_WRITERS (whatever the
    job's steps do with it), an allowlisted holder whose definition changed, a
    reusable-workflow call, a job named for the check, and an App token minted
    where a pull request controls the workflow's definition are all problems."""
    problems = []
    for name, text in sorted(files.items()):
        code = "\n".join(strip_yaml_comment(line) for line in text.splitlines())
        if name not in REVIEW_VERDICT_PRODUCERS and re.search(r"review[_-]?verdict", code, re.I):
            problems.append(f"{name}: names review-verdict")
        try:
            doc = load_workflow_strict(text, allow_pyyaml=allow_pyyaml)
        except (ParserUnavailable, ValueError) as error:
            problems.append(f"{name}: cannot verify the workflow ({error})")
            continue
        jobs = doc.get("jobs") if isinstance(doc, dict) else None
        if not isinstance(jobs, dict) or not jobs or not all(
                isinstance(body, dict) for body in jobs.values()):
            problems.append(f"{name}: jobs are not a mapping of job mappings")
            continue
        events = doc.get("on", doc.get("true"))
        if isinstance(events, str):
            events = {events}
        if not isinstance(events, (dict, list, set)):
            problems.append(f"{name}: triggers are unreadable")
            continue
        if APP_TOKEN_ACTION in code and set(events) & PR_CONTROLLED_EVENTS:
            problems.append(f"{name}: mints an App token in a pull-request-controlled workflow")
        if name in REVIEW_VERDICT_PRODUCERS and set(jobs) != {"review-verdict"}:
            problems.append(
                f"{name}: producer jobs must be exactly ['review-verdict'], got {sorted(jobs)!r}")
        holders, holder_problems = status_or_check_writers(doc, name)
        problems += holder_problems
        for pair in sorted(holders):
            expected = STATUS_OR_CHECK_WRITERS.get(pair)
            if expected is None:
                problems.append(f"{name}: job {pair[1]} holds a credential that can write statuses or check runs")
            elif holder_digest(doc, pair[1]) != expected:
                problems.append(f"{name}: job {pair[1]} holds a credential that can write statuses or check runs and "
                                f"its definition changed; reviewed digest {expected}, "
                                f"now {holder_digest(doc, pair[1])}")
        for job, body in jobs.items():
            if "uses" in body and REUSABLE_WORKFLOW_CALLERS.get((name, job)) != body["uses"]:
                problems.append(f"{name}: job {job} calls an unreviewed reusable workflow")
            problems += _job_name_problems(name, job, body)
    return problems


def discovered_status_or_check_writers(files: dict[str, str]) -> set[tuple[str, str]]:
    holders = set()
    for name, text in files.items():
        holders |= status_or_check_writers(load_workflow_strict(text), name)[0]
    return holders


class TracingStepTests(unittest.TestCase):
    def test_the_tracing_configure_generates_ninja_files(self) -> None:
        # tools/tracing/check_tracing.py reads build.ninja; the runner's
        # default generator is Makefiles, which leaves it nothing to read.
        self.assertRegex(tracing_step_run(), r"cmake -S \. -B build-tracing -G Ninja")

    def test_the_step_delegates_to_the_selector_and_checks_each_test_result(self) -> None:
        run = tracing_step_run()
        self.assertIn("tools/tracing/tracing_selector.sh", run)
        self.assertIn("EVENT_BEFORE: ${{ github.event.before }}", run)
        self.assertIn("--output-junit", run)
        self.assertIn("check_tracing.py ctest", run)
        self.assertIn("vellum-skia-dawn-provider", run)


class TracingSelectorTests(unittest.TestCase):
    """Runs the real selector script against throwaway git histories."""

    SELECTOR = ROOT / "tools/tracing/tracing_selector.sh"

    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = Path(self.dir.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")
        self.commit({"README.md": "x"})

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files: dict[str, str]) -> str:
        for name, body in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def select(self, event: str = "pull_request", before: str = "", sha: str | None = None) -> str:
        env = {"PATH": os.environ["PATH"], "HOME": str(self.repo), "GITHUB_EVENT_NAME": event,
               "GITHUB_SHA": sha or self.git("rev-parse", "HEAD"), "EVENT_BEFORE": before}
        result = subprocess.run(["bash", str(self.SELECTOR)], cwd=self.repo, env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_each_tracing_source_is_selected_and_unrelated_paths_are_not(self) -> None:
        for path in ("framework/core/render/src/frame_trace_adapter.cpp",
                     "framework/core/render/include/vellum/render/frame_trace.hpp",
                     "tools/tracing/check_tracing.py",
                     "provenance/framework/ports.json",
                     "gpu-runtime/renderer-lock.json",
                     ".github/workflows/gpu-macos.yml"):
            with self.subTest(path=path):
                self.commit({path: path})
                self.assertEqual(self.select(), "true")
        for path in ("docs/README.md", "framework/core/render/src/other_renderer.cpp"):
            with self.subTest(path=path):
                self.commit({path: path})
                self.assertEqual(self.select(), "false")

    def test_a_non_ascii_path_under_a_selected_directory_is_selected(self) -> None:
        # Git quotes such names unless the list is NUL-delimited.
        self.commit({"framework/core/runtime/src/t\u00e9l\u00e9m\u00e9trie.cpp": "x"})
        self.assertEqual(self.select(), "true")

    def test_a_push_is_scanned_over_its_whole_range(self) -> None:
        before = self.git("rev-parse", "HEAD")
        self.commit({"tools/tracing/check_tracing.py": "changed"})
        self.commit({"docs/unrelated.md": "x"})
        # The tip alone is unrelated; the push as a whole is not.
        self.assertEqual(self.select(), "false")
        self.assertEqual(self.select(event="push", before=before), "true")

    def test_an_unusable_range_runs_the_check(self) -> None:
        self.commit({"docs/unrelated.md": "x"})
        for before in ("", "0" * 40, "1" * 40):
            with self.subTest(before=before):
                self.assertEqual(self.select(event="push", before=before), "true")
        self.assertEqual(self.select(event="merge_group"), "true")


def python_reach(entries: list[str]) -> set[str]:
    """Repository Python files the entry scripts can load, following file names they spell.

    Over-approximates: a name in a comment counts. A file the scripts load
    without spelling its name would be missed, so this guards drift rather
    than proving completeness.
    """
    found: set[str] = set()
    todo = list(entries)
    while todo:
        relative = todo.pop()
        if relative in found:
            continue
        found.add(relative)
        path = ROOT / relative
        text = path.read_text(encoding="utf-8")
        names = set(re.findall(r"[\"']([A-Za-z0-9_./-]+\.py)[\"']", text))
        names |= {f"{name}.py" for name in re.findall(r"(?m)^\s*(?:import|from) ([a-z_][a-z0-9_]*)", text)}
        for name in sorted(names):
            for candidate in (path.parent / name, ROOT / "tools/mirror" / name,
                              ROOT / "tools/provenance" / name, ROOT / "scripts" / name, ROOT / name):
                if candidate.is_file():
                    todo.append(candidate.relative_to(ROOT).as_posix())
                    break
    return found


# The check names of [auto_merge] must_not_be_red, each with the workflow and job that report it.
# A check whose failure may not block a macOS landing does not belong here.
MUST_NOT_BE_RED = {
    "web-linux": ("web-linux.yml", "web-linux"),
    "ios-simulator": ("ios.yml", "ios-simulator"),
}


def trigger_names(on: object) -> set[str] | None:
    """The exact event names of an `on` value: one name, a list of names or a
    mapping by name. None for any other shape."""
    names = [on] if isinstance(on, str) else on
    if not isinstance(names, (list, dict)) or not names or not all(isinstance(name, str) for name in names):
        return None
    return set(names)


ACTIVE_PULL_REQUEST_TYPES = {"opened", "synchronize", "reopened"}


def pull_request_trigger_problems(on: object) -> list[str]:
    """Why a pull_request trigger cannot produce a check for an active PR into main."""
    if not isinstance(on, dict) or "pull_request" not in on:
        return []
    config = on["pull_request"]
    if config is None:
        return []
    if not isinstance(config, dict):
        return ["pull_request configuration is unreadable"]

    problems = []
    branches = config.get("branches")
    ignored = config.get("branches-ignore")
    if branches is not None and ignored is not None:
        problems.append("pull_request cannot use both branches and branches-ignore")
    for field, values in (("branches", branches), ("branches-ignore", ignored)):
        if values is not None and (not isinstance(values, list) or not all(isinstance(value, str) for value in values)):
            problems.append(f"pull_request {field} is unreadable")
        elif isinstance(values, list) and any(value.startswith("!") or any(char in value for char in "*?[") for value in values):
            problems.append(f"pull_request {field} uses an unsupported pattern")
    if isinstance(branches, list) and "main" not in branches:
        problems.append("pull_request branches exclude main")
    if isinstance(ignored, list) and "main" in ignored:
        problems.append("pull_request branches-ignore excludes main")

    paths = config.get("paths")
    paths_ignored = config.get("paths-ignore")
    for field, values in (("paths", paths), ("paths-ignore", paths_ignored)):
        if values is not None and (not isinstance(values, list) or not all(isinstance(value, str) for value in values)):
            problems.append(f"pull_request {field} is unreadable")
        elif isinstance(values, list) and any(value.startswith("!") for value in values):
            problems.append(f"pull_request {field} uses an unsupported pattern")
    if isinstance(paths, list) and not paths:
        problems.append("pull_request paths exclude all files")
    if isinstance(paths_ignored, list) and any(value in {"*", "**", "**/*", "/**", "/**/*"} for value in paths_ignored):
        problems.append("pull_request paths-ignore excludes all files")

    types = config.get("types")
    if types is not None:
        if not isinstance(types, list) or not all(isinstance(value, str) for value in types):
            problems.append("pull_request types are unreadable")
        elif not ACTIVE_PULL_REQUEST_TYPES.issubset(types):
            problems.append("pull_request types omit active PR activity")
    return problems


SHIPYARD_TEST_NAMES = (
    "a_red_named_check_goes_to_the_repair_lane_with_its_name_and_link",
    "a_check_that_turned_red_after_the_observation_is_caught_on_the_final_read",
    "an_absent_green_or_skipped_named_check_has_no_effect",
    "a_list_that_does_not_parse_admits_nothing",
    "a_base_config_the_pass_could_not_read_is_read_again_before_an_enqueue",
    "an_unfinished_named_check_waits_then_is_enqueued_and_named",
    "a_head_whose_checks_cannot_be_read_is_not_enqueued",
    "a_failure_stands_until_a_rerun_has_passed_however_long_that_is_pending",
)


def shipyards_rule_problems(workflow: dict) -> list[str]:
    """Why the advisory workflow cannot prove Shipyard's named tests ran."""
    jobs = workflow.get("jobs")
    job = jobs.get("shipyard-admission-rule") if isinstance(jobs, dict) else None
    steps = job.get("steps") if isinstance(job, dict) else None
    if not isinstance(steps, list):
        return ["shipyard-admission-rule has no readable steps"]
    matching = [step for step in steps if isinstance(step, dict) and step.get("name") == "Run the tests of must_not_be_red"]
    if len(matching) != 1:
        return ["shipyard-admission-rule is missing its named Cargo test step"]
    run = matching[0].get("run")
    if not isinstance(run, str) or "cargo test --locked --lib must_not_be_red" not in run:
        return ["shipyard-admission-rule does not run cargo test --locked --lib must_not_be_red"]
    lines = [line.strip() for line in run.splitlines()]
    cargo = [line for line in lines if line.startswith("cargo test --locked --lib must_not_be_red")]
    if len(cargo) != 1 or " | tee " not in cargo[0] or "|| true" in run:
        return ["shipyard-admission-rule does not execute the Cargo test with failure propagation"]
    if "for name in \\" not in run or "||\n" not in run or "exit 1" not in run:
        return ["shipyard-admission-rule does not loop over the named test results"]
    problems = []
    for name in SHIPYARD_TEST_NAMES:
        if name not in run or 'grep -q "must_not_be_red::$name \\.\\.\\. ok$" "$RUNNER_TEMP/tests.log" ||' not in run:
            problems.append(f"shipyard-admission-rule does not require the result of {name}")
    if "grep '^test result:'" not in run:
        problems.append("shipyard-admission-rule does not record the Cargo test result")
    return problems


def must_not_be_red_problems(files: dict[str, str], *, allow_pyyaml: bool = True) -> list[str]:
    """Why a name in MUST_NOT_BE_RED is not the check of exactly its one pull request job."""
    problems = []
    found = set()
    for file, text in sorted(files.items()):
        try:
            doc = load_workflow_strict(text, allow_pyyaml=allow_pyyaml)
        except (ParserUnavailable, ValueError) as error:
            problems.append(f"{file}: cannot verify the workflow ({error})")
            continue
        for key, job in doc["jobs"].items():
            name = str(job.get("name", key))
            # An expression in a name can become any text.
            pattern = ".*".join(map(re.escape, re.split(r"\$\{\{.*?\}\}", name)))
            for check, home in MUST_NOT_BE_RED.items():
                if (file, key) != home:
                    if re.fullmatch(pattern, check):
                        problems.append(f"{file}: job {key} can also report {check}")
                    continue
                found.add(check)
                if name != check:
                    problems.append(f"{file}: job {key} reports {name}, not {check}")
                # A matrix changes the name GitHub reports, and a called workflow adds its own.
                problems += [f"{file}: job {key} has {field}" for field in ("strategy", "uses") if field in job]
                events = trigger_names(doc.get("on", doc.get("true")))
                if events is None:
                    problems.append(f"{file}: triggers are unreadable")
                elif "pull_request" not in events:
                    problems.append(f"{file}: does not run on pull requests")
                else:
                    problems.extend(f"{file}: {problem}" for problem in pull_request_trigger_problems(
                        doc.get("on", doc.get("true"))))
    return problems + [f"no job reports {check}" for check in MUST_NOT_BE_RED if check not in found]


def must_not_be_red_setting_problems(settings: dict) -> list[str]:
    """Why `[auto_merge]` does not hold exactly these names with a short wait. Neither key is fine."""
    listed, wait = settings.get("must_not_be_red"), settings.get("must_not_be_red_wait_minutes")
    if "must_not_be_red" not in settings and "must_not_be_red_wait_minutes" not in settings:
        return []
    problems = [] if listed == list(MUST_NOT_BE_RED) else [f"must_not_be_red is {listed!r}"]
    if type(wait) is not int or not 1 <= wait <= 30:
        problems.append(f"must_not_be_red_wait_minutes is {wait!r}")
    return problems


class MustNotBeRedTests(unittest.TestCase):
    """The names and the form of [auto_merge] must_not_be_red in .shipyard/config.toml."""

    def test_the_setting_lists_these_names_and_a_short_wait(self) -> None:
        import tomllib
        with open(ROOT / ".shipyard/config.toml", "rb") as handle:
            settings = tomllib.load(handle)["auto_merge"]
        self.assertEqual(must_not_be_red_setting_problems(settings), [])

    def test_a_setting_in_another_form_is_refused(self) -> None:
        names = list(MUST_NOT_BE_RED)
        for wait in (1, 20, 30):
            self.assertEqual(must_not_be_red_setting_problems({"must_not_be_red": names, "must_not_be_red_wait_minutes": wait}), [])
        for listed, wait in (
            (names[0], 20), (names[:1], 20), ([*names, "forbidden-deps"], 20), ([], 20), (None, 20),
            (names, None), (names, 0), (names, 31), (names, "20"), (names, True), (names, 20.0),
        ):
            settings = {"must_not_be_red": listed, "must_not_be_red_wait_minutes": wait}
            with self.subTest(settings):
                self.assertEqual(len(must_not_be_red_setting_problems(
                    {key: value for key, value in settings.items() if value is not None})), 1)

    def test_shipyards_rule_is_tested_at_one_exact_commit(self) -> None:
        workflow = load_workflow_strict((WORKFLOWS / "shipyard-admission-rule.yml").read_text(encoding="utf-8"))
        self.assertRegex(workflow["env"]["SHIPYARD_REVISION"], r"\A[0-9a-f]{40}\Z")
        self.assertIn(".shipyard/config.toml", workflow["on" if "on" in workflow else "true"]["pull_request"]["paths"])
        job = workflow["jobs"]["shipyard-admission-rule"]
        checkout = job["steps"][0]["with"]
        self.assertEqual((checkout["repository"], checkout["ref"]),
                         ("danielraffel/Shipyard", "${{ env.SHIPYARD_REVISION }}"))
        # A failure must not be passed over.
        self.assertFalse([step for step in [job, *job["steps"]] if "continue-on-error" in step or "if" in step])
        self.assertEqual(shipyards_rule_problems(workflow), [])

        checkout_only = copy.deepcopy(workflow)
        checkout_only["jobs"]["shipyard-admission-rule"]["steps"] = [
            checkout_only["jobs"]["shipyard-admission-rule"]["steps"][0]
        ]
        self.assertEqual(len(shipyards_rule_problems(checkout_only)), 1)

        commented = copy.deepcopy(workflow)
        run = commented["jobs"]["shipyard-admission-rule"]["steps"][1]["run"]
        commented["jobs"]["shipyard-admission-rule"]["steps"][1]["run"] = run.replace(
            "cargo test --locked --lib must_not_be_red", "# cargo test --locked --lib must_not_be_red"
        )
        self.assertEqual(len(shipyards_rule_problems(commented)), 1)

        suppressed = copy.deepcopy(workflow)
        run = suppressed["jobs"]["shipyard-admission-rule"]["steps"][1]["run"]
        suppressed["jobs"]["shipyard-admission-rule"]["steps"][1]["run"] = run.replace(
            'grep -q "must_not_be_red::$name \\.\\.\\. ok$" "$RUNNER_TEMP/tests.log" ||',
            'grep -q "must_not_be_red::$name \\.\\.\\. ok$" "$RUNNER_TEMP/tests.log" || true',
        )
        self.assertEqual(len(shipyards_rule_problems(suppressed)), 1)

        no_exit = copy.deepcopy(workflow)
        run = no_exit["jobs"]["shipyard-admission-rule"]["steps"][1]["run"]
        no_exit["jobs"]["shipyard-admission-rule"]["steps"][1]["run"] = run.replace("; exit 1", "; true")
        self.assertEqual(len(shipyards_rule_problems(no_exit)), 1)

    def test_each_name_is_the_check_of_its_one_job(self) -> None:
        self.assertEqual(must_not_be_red_problems(workflow_texts()), [])

    @unittest.skipUnless(shutil.which("ruby"), "ruby is not installed")
    def test_each_name_is_checked_without_pyyaml_too(self) -> None:
        self.assertEqual(must_not_be_red_problems(workflow_texts(), allow_pyyaml=False), [])

    def test_every_trigger_form_is_read_as_exact_event_names(self) -> None:
        files = workflow_texts()
        for on, problem in (
            ("pull_request", None),
            ("[push, pull_request]", None),
            ("{pull_request: {branches: [main]}, push: null}", None),
            ("pull_request_target", "does not run on pull requests"),
            ("[pull_request_target, push]", "does not run on pull requests"),
            ("{pull_request_target: null}", "does not run on pull requests"),
            ("null", "triggers are unreadable"),
            ("7", "triggers are unreadable"),
            ("[]", "triggers are unreadable"),
            ("[{pull_request: null}]", "triggers are unreadable"),
        ):
            job = f"on: {on}\njobs:\n  ios-simulator:\n    runs-on: macos-15\n"
            for allow_pyyaml in (True, False) if shutil.which("ruby") else (True,):
                with self.subTest(on, allow_pyyaml=allow_pyyaml):
                    self.assertEqual(
                        must_not_be_red_problems({"ios.yml": job, "web-linux.yml": files["web-linux.yml"]},
                                                 allow_pyyaml=allow_pyyaml),
                        [f"ios.yml: {problem}"] if problem else [])

    def test_pull_request_filters_must_reach_main_and_active_prs(self) -> None:
        files = workflow_texts()
        template = "on:\n  pull_request:\n    {filter}\njobs:\n  ios-simulator:\n    name: ios-simulator\n    runs-on: macos-15\n"
        for label, filter_text, expected in (
            ("excluded branch", "branches: [release]", "ios.yml: pull_request branches exclude main"),
            ("wildcard branch exclusion", "branches-ignore: ['*']", "ios.yml: pull_request branches-ignore uses an unsupported pattern"),
            ("final branch exclusion", "branches: [main, '!main']", "ios.yml: pull_request branches uses an unsupported pattern"),
            ("closed only", "types: [closed]", "ios.yml: pull_request types omit active PR activity"),
            ("reopened only", "types: [reopened]", "ios.yml: pull_request types omit active PR activity"),
            ("all paths ignored", "paths-ignore: ['**']", "ios.yml: pull_request paths-ignore excludes all files"),
            ("negative path exclusion", "paths: ['**', '!**']", "ios.yml: pull_request paths uses an unsupported pattern"),
        ):
            with self.subTest(label):
                problems = must_not_be_red_problems(
                    {"ios.yml": template.format(filter=filter_text), "web-linux.yml": files["web-linux.yml"]}
                )
                self.assertEqual(problems, [expected])

    def test_a_name_that_no_longer_means_its_job_is_refused(self) -> None:
        files = workflow_texts()
        ios = files["ios.yml"]
        job = "    name: ios-simulator\n"
        self.assertEqual(ios.count(job), 1)

        def other(name: str) -> str:
            return f"on: push\njobs:\n  other:\n    name: {name}\n    runs-on: ubuntu-24.04\n"

        for label, change, problem in (
            ("renamed", {"ios.yml": ios.replace(job, "    name: ios-sim\n")}, "ios.yml: job ios-simulator reports ios-sim, not"),
            ("same name in a .yaml file", {"copy.yaml": other("ios-simulator")}, "copy.yaml: job other can also report ios-simulator"),
            ("same name from an expression", {"copy.yml": other("ios-${{ matrix.kind }}")}, "copy.yml: job other can also report"),
            ("matrix", {"ios.yml": ios.replace(job, job + "    strategy: {matrix: {os: [a, b]}}\n")}, "ios.yml: job ios-simulator has strategy"),
            ("not on pull requests", {"ios.yml": ios.replace("  pull_request:\n", "  pull_request_target:\n")}, "ios.yml: does not run on"),
            ("unreadable", {"copy.yml": other("&a x")}, "copy.yml: cannot verify the workflow"),
        ):
            with self.subTest(label):
                problems = must_not_be_red_problems({**files, **change})
                self.assertEqual(len(problems), 1, problems)
                self.assertTrue(problems[0].startswith(problem), problems)
        del files["ios.yml"]
        self.assertEqual(must_not_be_red_problems(files), ["no job reports ios-simulator"])


class ReviewGeneratedPathsTests(unittest.TestCase):
    """The base config's generated paths must stay provable by the step they name."""

    def setUp(self) -> None:
        import tomllib
        with open(ROOT / ".shipyard/config.toml", "rb") as handle:
            self.review = tomllib.load(handle)["review"]
        self.declared = self.review["generated_paths"]
        spec = importlib.util.spec_from_file_location(
            "verify_extraction", ROOT / "tools/provenance/verify_extraction.py")
        self.verifier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.verifier)
        self.records = self.verifier.load_platform_closures()

    def test_new_platform_record_is_counted_and_its_manifests_are_declared(self) -> None:
        paths = [entry for entry in self.declared
                 if "path" in entry and not entry["path"].startswith("framework/")]
        self.assertTrue(all(
            entry["path"].startswith(("framework/", "provenance/framework/platforms/"))
            for entry in self.declared if "path" in entry
        ))
        dirs = {entry["dir"]: entry for entry in self.declared if "dir" in entry}
        legacy = {f"{self.records.ROOT}/{key}" for key in ("linux-x64", "windows-x64")}
        platform_dirs = {f"{self.records.ROOT}/{key}" for key in self.records.IDENTITIES
                         if key != self.records.RECEIPT_PLATFORM}
        # Ledger rows are declared only to be counted: a new row file must not read as a planted one.
        ledger = "provenance/framework/ports.d"
        self.assertEqual(set(dirs), (platform_dirs - legacy) | {ledger})
        self.assertEqual(dirs[ledger]["exclude"], ["*"])
        self.assertEqual({str(Path(entry["path"]).parent) for entry in paths}, legacy)
        self.assertEqual(self.review["generated_index_inputs"],
                         [self.records.INDEX, "provenance/framework/ports.d-manifest.json"])
        reference = {name: paths[0][name] for name in ("proof_check", "proof_step", "proof_inputs")}
        for entry in self.declared:
            with self.subTest(entry=entry.get("dir", entry.get("path"))):
                self.assertEqual({name: entry[name] for name in reference}, reference)
                if entry.get("dir") == ledger:
                    continue
                if "dir" in entry:
                    self.assertEqual(entry["exclude"], ["record.json"])
                elif entry in paths:
                    record, _ = self.records.load_record(ROOT, Path(entry["path"]).parent.name)
                    self.assertIn(entry["path"], {unit["closure_manifest"] for unit in record["units"]})

    def test_unrecognized_generated_path_is_rejected(self) -> None:
        malformed = next(entry for entry in self.declared if "path" in entry).copy()
        malformed["path"] = "scripts/untracked.py"
        self.declared.append(malformed)
        with self.assertRaises(AssertionError):
            self.test_new_platform_record_is_counted_and_its_manifests_are_declared()

    def fixture(self, unindexed_platform: str | None = None) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        shutil.copytree(ROOT / self.records.ROOT, root / self.records.ROOT)
        if unindexed_platform is not None:
            index = root / self.records.INDEX
            document = json.loads(index.read_text())
            document["platforms"].pop(unindexed_platform, None)
            index.write_text(json.dumps(document))
            platform_dir = root / self.records.ROOT / unindexed_platform
            if platform_dir.is_dir():
                shutil.rmtree(platform_dir)
        git = ["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "Platform records"], check=True)
        return root

    def proof_errors(self, root: Path) -> list[str]:
        base = subprocess.check_output(["git", "-C", str(root), "rev-parse", "main"], text=True).strip()
        with mock.patch.dict(os.environ, {"VELLUM_GIT_BASE": base}):
            return self.verifier.framework_platform_errors(root, None, "origin/main", True)[0]

    def test_hand_edited_manifest_outside_the_indexed_export_is_refused(self) -> None:
        for key in ("linux-x64", "windows-arm64"):
            with self.subTest(platform=key):
                root = self.fixture(unindexed_platform=key if key == "windows-arm64" else None)
                path = root / self.records.ROOT / key / "canvas.json"
                path.parent.mkdir(exist_ok=True)
                if key == "linux-x64":
                    path = path.with_name("extra.json")
                source = "linux-x64" if key == "linux-x64" else "windows-x64"
                template = json.loads((ROOT / self.records.ROOT / f"{source}/canvas.json").read_text())
                template["unit"] = path.stem
                if key == "windows-arm64":
                    template["configure"]["identity"] = {
                        **template["configure"]["identity"], "processor": "arm64", "system": "Windows"
                    }
                    template["configure"]["options"]["CMAKE_SYSTEM_NAME"] = "Windows"
                    template["configure"]["options"]["CMAKE_SYSTEM_PROCESSOR"] = "arm64"
                path.write_text(json.dumps(template))
                self.assertIn(f"{path.relative_to(root)}: no indexed Pulp export covers this manifest",
                              self.proof_errors(root))

    def test_executable_manifest_is_refused(self) -> None:
        root = self.fixture()
        path = root / self.records.ROOT / "linux-x64/canvas.json"
        path.chmod(0o755)
        self.assertIn(f"{path.relative_to(root)}: platform files must be non-executable regular files",
                      self.proof_errors(root))

    def test_index_must_preserve_existing_entries(self) -> None:
        root = self.fixture()
        index = root / self.records.INDEX
        doc = json.loads(index.read_text())
        doc["platforms"].pop("linux-x64")
        index.write_text(json.dumps(doc))
        shutil.rmtree(root / self.records.ROOT / "linux-x64")
        self.assertEqual(self.proof_errors(root), [f"{self.records.INDEX}: existing platform entries must be preserved"])

    def test_framework_declarations_match_exact_pulp_origin_inventory(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "review_generated_paths", ROOT / "tools/provenance/review_generated_paths.py")
        verifier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(verifier)
        exact, errors = verifier.exact_origin_paths(ROOT)
        self.assertEqual(errors, [])
        declared = {entry["path"] for entry in self.declared if entry.get("path", "").startswith("framework/")}
        pending = {path for path in declared
                   if not (ROOT / path).exists() and not (ROOT / path).is_symlink()}
        self.assertEqual(declared - pending, exact)
        self.assertTrue(all(not path.startswith("provenance/framework/ports") for path in declared))

    def test_ports_row_manifest_rejects_an_unrecorded_edit(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "review_generated_paths", ROOT / "tools/provenance/review_generated_paths.py")
        verifier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(verifier)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = root / verifier.PORTS_MANIFEST
            manifest.parent.mkdir(parents=True)
            row = root / verifier.PORTS_ROW_DIR / "synthetic.json"
            row.parent.mkdir(parents=True)
            row.write_bytes(b"{}\n")
            manifest.write_text(json.dumps({
                "schema": "vellum.framework-ports-d-manifest.v2",
                "rows": {row.relative_to(root).as_posix(): hashlib.sha256(row.read_bytes()).hexdigest()},
            }), encoding="utf-8")
            row.write_bytes(row.read_bytes() + b"\n")
            errors = verifier.ports_manifest_errors(root)
        self.assertTrue(any("sha256 does not match" in error for error in errors))

    def test_the_proof_step_downloads_and_compares_the_pulp_export(self) -> None:
        doc = load_workflow_strict((WORKFLOWS / "provenance.yml").read_text(encoding="utf-8"))
        job = next(body for body in doc["jobs"].values() if body.get("name") == "forbidden-deps")
        for entry in self.declared:
            with self.subTest(path=entry.get("dir", entry.get("path"))):
                self.assertEqual(entry["proof_check"], "forbidden-deps")
                steps = [step for step in job["steps"] if step.get("name") == entry["proof_step"]]
                self.assertEqual(len(steps), 1)
                self.assertIn("tools/provenance/verify_extraction.py", steps[0]["run"])
                self.assertEqual(steps[0]["env"]["VELLUM_REQUIRE_PLATFORM_EXPORT_ARTIFACT"], "1")
                self.assertEqual(steps[0]["env"]["VELLUM_GIT_BASE"],
                                 "${{ github.event.pull_request.base.sha || (github.ref == 'refs/heads/main' && github.event.before) || '' }}")

    def test_proof_inputs_name_everything_the_job_runs_to_reach_the_step(self) -> None:
        doc = load_workflow_strict((WORKFLOWS / "provenance.yml").read_text(encoding="utf-8"))
        job = next(body for body in doc["jobs"].values() if body.get("name") == "forbidden-deps")
        for entry in self.declared:
            with self.subTest(path=entry.get("dir", entry.get("path"))):
                steps = job["steps"]
                last = next(i for i, step in enumerate(steps) if step.get("name") == entry["proof_step"])
                runs = "\n".join(str(step.get("run", "")) for step in steps[:last + 1])
                scripts = sorted(set(re.findall(r"(?:tools|scripts)/[A-Za-z0-9_./-]+\.py", runs)))
                reached = python_reach(scripts)
                # Data files the reached scripts name, plus the index the declaration resolves through.
                data = {"provenance/framework/platforms/index.json"}
                for relative in reached:
                    text = (ROOT / relative).read_text(encoding="utf-8")
                    for name in re.findall(r"[\"'](provenance/[A-Za-z0-9_./-]+\.json)[\"']", text):
                        if (ROOT / name).is_file():
                            data.add(name)
                needed = reached | data | {".github/workflows/provenance.yml"}
                self.assertEqual(sorted(needed - set(entry["proof_inputs"])), [])
                for path in entry["proof_inputs"]:
                    self.assertTrue((ROOT / path).is_file(), path)


class LinuxPinnedImagesTest(unittest.TestCase):
    jobs = (
        ("linux.yml", "linux", "linux-x64"),
        ("linux.yml", "linux-arm64", "linux-arm64"),
        ("sdk-linux-arm64.yml", "build-and-validate", "linux-arm64"),
    )

    def assert_runner(self, platform: str, job: dict) -> None:
        record = json.loads((ROOT / "provenance/framework/platforms" / platform /
                             "record.json").read_text(encoding="utf-8"))
        self.assertEqual(record["platform"], platform)
        image = record["runner_image"]["name"]
        self.assertRegex(image, r"^ubuntu-[0-9]{2}\.[0-9]{2}$")
        suffix = {"linux-x64": "", "linux-arm64": "-arm"}[platform]
        self.assertEqual(job["runs-on"], image + suffix, "wrong hosted runner")

    def test_named_jobs_use_the_recorded_hosted_images(self) -> None:
        for workflow, job, platform in self.jobs:
            with self.subTest(workflow=workflow, job=job):
                jobs = load_workflow_strict((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"]
                self.assert_runner(platform, jobs[job])

    def test_named_jobs_refuse_moving_indirect_and_wrong_architecture_runners(self) -> None:
        for workflow, job, platform in self.jobs:
            jobs = load_workflow_strict((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"]
            image = jobs[job]["runs-on"].removesuffix("-arm")
            suffix = "-arm" if platform == "linux-arm64" else ""
            other = image if suffix else image + "-arm"
            another = "ubuntu-24.04" if image == "ubuntu-22.04" else "ubuntu-22.04"
            for selector in ("ubuntu-latest" + suffix, another + suffix, other,
                             "${{ matrix.runner }}", "${{ fromJSON(vars.VELLUM_LINUX_RUNS_ON_JSON) }}"):
                with self.subTest(workflow=workflow, job=job, selector=selector):
                    with self.assertRaisesRegex(AssertionError, "wrong hosted runner"):
                        self.assert_runner(platform, {**jobs[job], "runs-on": selector})

    def assert_archive(self, platform: str, archive: dict) -> None:
        record_path = f"provenance/framework/platforms/{platform}/record.json"
        record = json.loads((ROOT / record_path).read_text(encoding="utf-8"))
        self.assertEqual(archive["platform_record"], record_path, "platform_record")
        self.assertEqual(archive["platform"], platform, "platform")
        for field in ("source_sha", "workflow_sha"):
            self.assertEqual(archive[field], record["pulp_sha"], field)

    def test_linux_archive_sources_match_their_platform_records(self) -> None:
        for platform in ("linux-x64", "linux-arm64"):
            with self.subTest(platform=platform):
                archive = json.loads((ROOT / "provenance/mirror" /
                                      f"pulp-view-audio-archive-{platform}.json").read_text(encoding="utf-8"))
                self.assert_archive(platform, archive)
                other = "linux-arm64" if platform == "linux-x64" else "linux-x64"
                for field, invalid in (
                    ("platform", other),
                    ("platform_record", f"provenance/framework/platforms/{other}/record.json"),
                    ("source_sha", "0" * 40),
                    ("workflow_sha", "0" * 40),
                ):
                    with self.subTest(field=field), self.assertRaisesRegex(AssertionError, field):
                        self.assert_archive(platform, {**archive, field: invalid})


class LinuxBuildPackagesTest(unittest.TestCase):
    """The Linux lane installs what the mirrored SDL3 and Skia/Dawn builds configure against."""

    # Pulp's `native` profile (tools/ci/linux_build_deps.json) names the same SDL3
    # prerequisites; a missing one fails the packaged SDL3 configure, not an earlier step.
    SDL_AND_GPU = ("libasound2-dev", "libdbus-1-dev", "libdrm-dev", "libegl1-mesa-dev",
                   "libfontconfig1-dev", "libgbm-dev", "libgl1-mesa-dev", "libwayland-dev",
                   "libx11-dev", "libxext-dev", "libxfixes-dev", "libxi-dev", "libxinerama-dev",
                   "libxkbcommon-dev", "libxrandr-dev", "libxrender-dev", "libxss-dev",
                   "libxtst-dev", "wayland-protocols")

    def test_linux_lane_installs_the_sdl3_and_gpu_build_packages(self) -> None:
        text = (WORKFLOWS / "linux.yml").read_text(encoding="utf-8")
        match = re.search(r"apt-get install -y --no-install-recommends \\\n((?:[^\n]*\\\n)*[^\n]*)", text)
        self.assertIsNotNone(match)
        installed = set(match.group(1).replace("\\", " ").split())
        self.assertEqual(sorted(set(self.SDL_AND_GPU) - installed), [])


class RunnerPolicyTests(unittest.TestCase):
    def assert_no_hard_coded_checkout_ref(self, ref: str) -> None:
        self.assertNotRegex(ref, r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{40}(?![0-9A-Fa-f])")
        self.assertNotRegex(ref, r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{64}(?![0-9A-Fa-f])")

    def test_sdk_release_has_no_hard_coded_checkout_ref(self) -> None:
        workflow = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        doc = load_workflow_strict(workflow)
        jobs = doc.get("jobs") if isinstance(doc, dict) else None
        self.assertIsInstance(jobs, dict)
        for job_name in ("release-platforms", "validate-sdk-artifacts", "finalize-sdk-release"):
            with self.subTest(job=job_name):
                steps = jobs[job_name].get("steps")
                checkouts = [step for step in steps if isinstance(step, dict)
                             and str(step.get("uses", "")).startswith("actions/checkout@")]
                self.assertEqual(len(checkouts), 1)
                ref = (checkouts[0].get("with") or {}).get("ref")
                self.assertIsInstance(ref, str)
                self.assert_no_hard_coded_checkout_ref(ref)

    def test_every_sdk_release_checkout_uses_the_event_commit(self) -> None:
        workflow = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        doc = load_workflow_strict(workflow)
        for job_name, job in (doc.get("jobs") or {}).items():
            for step in job.get("steps", []) if isinstance(job, dict) else []:
                if not isinstance(step, dict) or not str(step.get("uses", "")).startswith("actions/checkout@"):
                    continue
                ref = (step.get("with") or {}).get("ref")
                with self.subTest(job=job_name):
                    self.assertEqual(ref, "${{ github.sha }}")
                    self.assert_no_hard_coded_checkout_ref(ref)

    def test_sdk_release_checkout_policy_reads_quoted_flow_yaml_and_both_sha_lengths(self) -> None:
        workflow = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        mutated = workflow.replace(
            "          ref: ${{ github.sha }}\n",
            "          with: {ref: \"" + "a" * 40 + "\"} # hard-coded checkout\n", 1)
        with self.assertRaises(AssertionError):
            doc = load_workflow_strict(mutated)
            checkout = next(step for step in doc["jobs"]["release-platforms"]["steps"]
                            if str(step.get("uses", "")).startswith("actions/checkout@"))
            self.assert_no_hard_coded_checkout_ref(checkout["with"]["with"]["ref"])
        mutated = workflow.replace(
            "          ref: ${{ github.sha }}\n",
            "          ref: \"" + "f" * 64 + "\" # hard-coded checkout\n", 1)
        with self.assertRaises(AssertionError):
            doc = load_workflow_strict(mutated)
            checkout = next(step for step in doc["jobs"]["release-platforms"]["steps"]
                            if str(step.get("uses", "")).startswith("actions/checkout@"))
            self.assert_no_hard_coded_checkout_ref(checkout["with"]["ref"])

    def test_sdk_release_binds_intel_source_job_and_renderer_leg_evidence(self) -> None:
        workflow = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        source = named_step_body(workflow, "Bind the exact successful build run and signed tag")
        self.assertIsNotNone(source)
        assert source is not None
        for needle in ("sdk-intel-release", "sdk-android-release", "conclusion"):
            self.assertIn(needle, source)
        self.assertIn("RELEASE_MATRIX", source)
        eligibility = named_step_body(workflow, "Require renderer release eligibility at the release source")
        self.assertIsNotNone(eligibility)
        assert eligibility is not None
        download = named_step_body(workflow, "Download exact release-shaped artifacts")
        self.assertIn('download-source --validated --platform "$platform"', download)
        binding = named_step_body(workflow, "Bind each renderer leg to its source job")
        self.assertIsNotNone(binding)
        assert binding is not None
        self.assertIn('leg_root="$RUNNER_TEMP/gpu/$platform"', binding)
        self.assertNotIn("gh run download", eligibility + binding)
        self.assertIn('sdk_release_matrix.py verify-renderer-binding --legacy-only "$LEGACY_ONLY"',
                      binding)
        verifier = (ROOT / "scripts/sdk_release_matrix.py").read_text()
        for needle in ("renderer-binding.json", "renderer_lock_sha256",
                       "renderer_archive_sha256", "renderer binding does not match the tagged source"):
            self.assertIn(needle, verifier)
        self.assertIn("python3 -I scripts/renderer_platform_evidence.py verify", eligibility)
        self.assertIn('--release "$platform_release" --platform "$platform"', eligibility)
        self.assertIn('--expected-digest "$platform_digest"', eligibility)
        self.assertIn('renderer-lock.json" "$platform"', eligibility)
        self.assertIn("ios-device-arm64|ios-simulator-arm64|android-arm64-v8a|android-x86_64", eligibility)
        # Negative control: the leg-binding loop is required in addition to the
        # one global renderer attestation, so a global-only verifier fails this test.
        self.assertEqual(binding.count("verify-renderer-binding"), 1)

    def test_checkout_ref_policy_rejects_uppercase_hex_mutation(self) -> None:
        with self.assertRaises(AssertionError):
            self.assert_no_hard_coded_checkout_ref("A" * 40)
        with self.assertRaises(AssertionError):
            self.assert_no_hard_coded_checkout_ref("F" * 64)

    def test_only_trusted_default_branch_code_can_publish_sdk_releases(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        self.assertIn("permissions:\n  actions: read\n  attestations: read\n  contents: read", gpu)
        for forbidden in (
            "VELLUM_RULESET_AUDITOR_TOKEN",
            "gh release create",
            "gh release upload",
            "--method DELETE",
            "--method PATCH",
        ):
            self.assertNotIn(forbidden, gpu)

        finalizer = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_run:", finalizer)
        self.assertNotIn("workflow_dispatch:", finalizer)
        self.assertEqual(
            finalizer.count("startsWith(github.event.workflow_run.head_branch, 'v')"),
            2,
        )
        self.assertIn("permissions:\n  actions: read\n  contents: read", finalizer)
        jobs = workflow_jobs(finalizer)
        for job, checkout, upload in (
            ("validate-sdk-artifacts", "Check out trusted artifact validators",
             "Retain trusted SDK validation"),
            ("finalize-sdk-release", "Check out trusted finalizer controls",
             "Retain immutable SDK release evidence"),
        ):
            with self.subTest(job=job):
                body = jobs[job]
                self.assertEqual(body.count("uses: actions/checkout@"), 1)
                step = named_step_body(body, checkout)
                self.assertIsNotNone(step)
                refs = re.findall(r"^\s+ref: (.+)$", step, re.M)
                self.assertEqual(refs, ["${{ github.sha }}"])
                for ref in refs:
                    self.assert_no_hard_coded_checkout_ref(ref)
                self.assertIn("persist-credentials: false", step)
                retention = named_step_body(body, upload)
                if job == "validate-sdk-artifacts":
                    self.assertNotIn("overwrite:", retention)
                    self.assertIn("-${{ matrix.platform }}-attempt-${{ github.run_attempt }}", retention)
                else:
                    self.assertNotIn("overwrite:", retention)
                    self.assertIn("format('-attempt-{0}', github.run_attempt)", retention)
        self.assertIn("permission-administration: write", finalizer)
        self.assertIn("permission-contents: write", finalizer)
        self.assertIn("needs: [release-platforms, validate-sdk-artifacts]", finalizer)
        self.assertIn("trusted-sdk-verification.json", finalizer)
        self.assertIn("trusted-sdk-installed-validation.json", finalizer)
        self.assertIn('git show "$SOURCE_COMMIT:scripts/install.sh"', finalizer)
        self.assertIn('git show "$SOURCE_COMMIT:scripts/install_core.py"', finalizer)
        self.assertIn("python3 -I scripts/sdk_release_matrix.py checksums", finalizer)
        self.assertIn("immutable-release-attestation.json", finalizer)
        self.assertIn('python3 -I scripts/verify_release_attestation.py \\\n', finalizer)
        self.assertIn('--tag-object-sha "$TAG_OBJECT_SHA"', finalizer)
        self.assertIn("release-final-prepublish.json", finalizer)
        self.assertIn("release-assets-final-prepublish-verification.json", finalizer)
        self.assertIn("scripts/verify_sdk_artifact.py", finalizer)
        self.assertIn("scripts/build_sterile_acceptance_bundle.py", finalizer)
        self.assertGreaterEqual(finalizer.count("scripts/verify_release_tag.py"), 2)
        eligibility = finalizer.index(
            "- name: Require renderer release eligibility at the release source"
        )
        publish = finalizer.index("- name: Publish only through live no-bypass controls")
        self.assertLess(eligibility, publish)
        # The whole eligibility step, up to the publish step that follows it.
        eligibility_step = finalizer[eligibility:publish]
        self.assertIn("--require-release-eligible", eligibility_step)
        self.assertIn(
            'git show "$SOURCE_COMMIT:provenance/third-party-lock.json"',
            eligibility_step,
        )
        for proof in ("archive", "legal-manifest", "toolchain-receipt",
                      "provenance-bundle"):
            self.assertIn(f'("{proof}"', eligibility_step)
        self.assertIn('print(f"release-json\\t', eligibility_step)
        # Asset URLs come from the pinned builder release, never from the record.
        self.assertIn('builder = "https://github.com/danielraffel/skia-builder"', eligibility_step)
        self.assertIn('{builder}/releases/download/{tag}/{name}', eligibility_step)
        self.assertNotIn('asset["url"]', eligibility_step)
        self.assertIn("python3 -I tools/provenance/verify_renderer_dependency.py", eligibility_step)
        self.assertIn("python3 -I scripts/renderer_platform_evidence.py verify", eligibility_step)
        self.assertIn('--release "$platform_release" --platform "$platform"', eligibility_step)
        self.assertIn('--expected-digest "$platform_digest"', eligibility_step)
        self.assertIn('renderer-lock.json" "$platform"', eligibility_step)
        self.assertIn("ios-device-arm64|ios-simulator-arm64|android-arm64-v8a|android-x86_64", eligibility_step)
        # The release JSON comes from the authenticated API, not plain curl.
        self.assertIn('gh api "${url#api:}"', eligibility_step)
        # Only builder records vouch for the renderer: no owner signature is read.
        self.assertNotIn("renderer-attestation.json.sig", eligibility_step)
        self.assertNotIn("--signature", eligibility_step)
        self.assertIn('test "$(gh api "repos/$GITHUB_REPOSITORY/immutable-releases" --jq \'.enabled\')" = true', finalizer)
        self.assertIn('for row in page["jobs"]', finalizer)
        self.assertIn('"path": ".github/workflows/gpu-macos.yml"', finalizer)
        self.assertIn('"conclusion": "success"', finalizer)
        self.assertIn("collect_release_tag_rulesets.py", finalizer)
        self.assertIn("verify_release_tag_ruleset.py", finalizer)
        self.assertNotIn("--clobber", finalizer)
        self.assertGreaterEqual(finalizer.count("verify_release_guard"), 5)
        assert_privileged_release_coordinate_isolation(finalizer)
        self.assertIn("vellum.trusted-release-source.v1", finalizer)
        self.assertIn("trusted-release-source.json", finalizer)
        self.assertIn(
            'test "$tag_object_sha" = "$VALIDATED_TAG_OBJECT_SHA"', finalizer
        )
        for mutation in (
            "gh release create",
            "--method DELETE",
            "gh release upload",
            "--method PATCH",
        ):
            position = finalizer.find(mutation)
            self.assertGreater(position, 0)
            self.assertGreater(
                finalizer.rfind("verify_release_guard", 0, position),
                0,
                f"{mutation} must follow a live release guard",
            )

    def test_privileged_release_coordinate_isolation_detects_direct_event_input(
        self,
    ) -> None:
        finalizer = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        mutation = (
            "      - name: Mint one-repository finalizer token\n"
            "        env:\n"
            "          RELEASE_TAG: ${{ github.event.workflow_run.head_branch }}\n"
        )
        mutated = finalizer.replace(
            "      - name: Mint one-repository finalizer token\n", mutation, 1
        )
        self.assertNotEqual(mutated, finalizer)
        with self.assertRaisesRegex(
            AssertionError, "consume untrusted workflow_run coordinate"
        ):
            assert_privileged_release_coordinate_isolation(mutated)

    def test_coordinate_loader_requires_each_trusted_event_declaration(self) -> None:
        finalizer = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        for coordinate in ("id", "head_branch", "head_sha"):
            with self.subTest(coordinate=coordinate):
                mutated = finalizer.replace(
                    "${{ github.event.workflow_run." + coordinate + " }}", "untrusted-literal")
                with self.assertRaisesRegex(AssertionError, "lacks trusted event identity"):
                    assert_privileged_release_coordinate_isolation(mutated)

    def test_windows_workflow_arguments_keep_the_platform_selection_test(self) -> None:
        workflow = (WORKFLOWS / "windows.yml").read_text(encoding="utf-8")
        names = ["vellum.foundation", "vellum.runtime", "vellum.value.feed",
                 "vellum.install-consumer", "gpu-runtime.bootstrap",
                 "vellum.framework.windows-popup-window",
                 "vellum.skia-dawn-platform-selection",
                 "vellum.framework.windows-accessibility"] + [f"fixture.{n}" for n in range(14)]
        tests = [{"name": name, "command": ["cmake", "-P", "fixture.cmake"]} for name in names]
        tests.append({"name": "fixture.python", "command": ["python3", "fixture.py"]})
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for tool in ("cmake", "ctest"):
                path = root / tool
                path.write_text(
                    "#!/usr/bin/env python3\nimport json, sys\nfrom pathlib import Path\n"
                    f"root = Path({temp!r})\n"
                    "if '--show-only=json-v1' in sys.argv:\n"
                    f"    print({json.dumps({'tests': tests})!r})\n"
                    "else:\n"
                    "    (root / (Path(sys.argv[0]).name + '.args')).write_text(json.dumps(sys.argv[1:]))\n")
                path.chmod(0o755)
            for arch in ("x64", "ARM64"):
                env = dict(
                    os.environ,
                    PATH=str(root) + os.pathsep + os.environ["PATH"],
                    RUNNER_TEMP=temp,
                    WINDOWS_ARCH=arch,
                    WINDOWS_MIRROR_GPU="OFF",
                )
                configure = run_block(workflow, "Configure").replace("${{ matrix.arch }}", arch)
                done = subprocess.run(["bash", "-c", configure], env=env, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                args = json.loads((root / "cmake.args").read_text())
                self.assertEqual(args, ["-S", ".", "-B", "build-windows", "-A", arch,
                                       "-DVELLUM_BUILD_TESTS=ON", "-DVELLUM_ENABLE_MIRROR=OFF",
                                       "-DVELLUM_ENABLE_GPU=OFF", "-DVELLUM_BUILD_SMOKE_NATIVE=OFF"])
            done = subprocess.run(["bash", "-c", run_block(workflow, "Test the C++")],
                                  env=env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            args = json.loads((root / "ctest.args").read_text())
            self.assertEqual(args[:5], ["--test-dir", "build-windows", "-C", "Release", "--output-on-failure"])
            # The fake ctest keeps the last call, which is the slow pass. Without
            # the GPU build no slow test is registered, so it may be empty.
            self.assertIn("--no-tests=ignore", args)
            pattern = args[args.index("-R") + 1]
            self.assertRegex("vellum.skia-dawn-platform-selection", pattern)
            self.assertNotRegex("fixture.python", pattern)
            # With the GPU build the slow pass still fails on an empty selection.
            with_gpu = dict(env, WINDOWS_MIRROR_GPU="ON")
            done = subprocess.run(["bash", "-c", run_block(workflow, "Test the C++")],
                                  env=with_gpu, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("--no-tests=error", json.loads((root / "ctest.args").read_text()))

    def test_ci_sdk_consumer_resolves_only_the_staged_prefix(self) -> None:
        cmake = shutil.which("cmake")
        if cmake is None:
            self.skipTest("cmake is not installed")
        consumer = ROOT / "scripts" / "ci_sdk_consumer"

        def fake_package(prefix: Path) -> Path:
            package = prefix / "lib" / "cmake" / "Vellum"
            package.mkdir(parents=True)
            (package / "VellumConfig.cmake").write_text(
                "add_library(Vellum::Runtime INTERFACE IMPORTED)\n", encoding="utf-8")
            return package

        def configure(root: Path, prefix: Path, *extra: str, env: dict | None = None) -> subprocess.CompletedProcess:
            build = root / f"build-{len(list(root.glob('build-*')))}"
            return subprocess.run([cmake, "-S", str(consumer), "-B", str(build), f"-DVELLUM_SDK_PREFIX={prefix}", *extra],
                                  capture_output=True, text=True, encoding="utf-8", env={**os.environ, **(env or {})})

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            staged, ambient = root / "staged", root / "ambient"
            ambient_package = fake_package(ambient)
            staged_package = fake_package(staged)
            ok = configure(root, staged)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            # A different Vellum offered through each ambient route must not be picked up.
            empty = root / "empty"
            (empty / "lib" / "cmake" / "Vellum").mkdir(parents=True)
            for label, extra, env in (
                ("cached Vellum_DIR", (f"-DVellum_DIR={ambient_package}",), None),
                ("CMAKE_PREFIX_PATH", (f"-DCMAKE_PREFIX_PATH={ambient}",), None),
                ("Vellum_ROOT variable", (f"-DVellum_ROOT={ambient}",), None),
                ("Vellum_ROOT environment", (), {"Vellum_ROOT": str(ambient)}),
            ):
                with self.subTest(label):
                    failed = configure(root, empty, *extra, env=env)
                    self.assertNotEqual(failed.returncode, 0, "an ambient Vellum satisfied the staged prefix")
            self.assertEqual(configure(root, staged, f"-DVellum_DIR={ambient_package}").returncode, 0)
            self.assertNotEqual(configure(root, root / "does-not-exist").returncode, 0)

    def test_ci_sdk_manifest_rejects_trees_without_an_sdk_payload(self) -> None:
        script = ROOT / "scripts" / "write_ci_sdk_artifact_manifest.py"

        def run(tree: Path, **overrides: str) -> subprocess.CompletedProcess:
            command = [sys.executable, "-I", str(script), "--install-tree", str(tree),
                       "--platform", overrides.get("platform", "linux-x64"), "--vellum-sha", overrides.get("sha", "a" * 40)]
            return subprocess.run(command, capture_output=True, text=True, encoding="utf-8")

        def stage(root: Path, *, package=True, header=True, library=True, targets="add_library(Vellum::Runtime STATIC IMPORTED)\n") -> Path:
            tree = root / "install"
            cmake = tree / "lib" / "cmake" / "Vellum"
            cmake.mkdir(parents=True)
            if package:
                (cmake / "VellumConfig.cmake").write_text("# config\n", encoding="utf-8")
                (cmake / "VellumTargets.cmake").write_text(targets, encoding="utf-8")
            if header:
                (tree / "include" / "vellum").mkdir(parents=True)
                (tree / "include" / "vellum" / "kernel.hpp").write_text("// h\n", encoding="utf-8")
            if library:
                (tree / "lib" / "libvellum_runtime.a").write_bytes(b"!<arch>\n")
            return tree

        with tempfile.TemporaryDirectory() as temp:
            tree = stage(Path(temp) / "ok")
            done = run(tree)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads((tree / "vellum-artifact.json").read_text(encoding="utf-8")), {
                "schema": "vellum.ci-sdk-artifact.v1", "platform": "linux-x64", "vellum_sha": "a" * 40})
            cases = {
                "comment-only CMake files and nothing else": dict(header=False, library=False, targets="# test\n"),
                "no header": dict(header=False),
                "no library": dict(library=False),
                "targets file with no imported target": dict(targets="# nothing\n"),
                "no package files": dict(package=False),
            }
            for label, options in cases.items():
                with self.subTest(label):
                    failed = run(stage(Path(temp) / label.replace(" ", "-"), **options))
                    self.assertNotEqual(failed.returncode, 0)
                    self.assertTrue("no SDK payload" in failed.stderr or "missing Vellum CMake files" in failed.stderr, failed.stderr)
                    self.assertFalse((Path(temp) / label.replace(" ", "-") / "install" / "vellum-artifact.json").exists())
            for args in (dict(platform="unknown"), dict(sha="short")):
                with self.subTest(args):
                    self.assertNotEqual(run(stage(Path(temp) / ("bad-" + next(iter(args)))), **args).returncode, 0)
            missing = run(Path(temp) / "missing")
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("install tree does not exist", missing.stderr)

    def test_windows_checks_out_with_committed_line_endings(self) -> None:
        # The runner image sets core.autocrlf=true. A checkout or mirror fetch
        # under it holds CRLF bytes and misses every digest the windows-x64
        # closure record pins, so the setting changes before the checkout.
        doc = load_workflow_strict((WORKFLOWS / "windows.yml").read_text(encoding="utf-8"))
        steps = doc["jobs"]["windows"]["steps"]
        checkout = next(index for index, step in enumerate(steps)
                        if str(step.get("uses", "")).startswith("actions/checkout@"))
        line_endings = [index for index, step in enumerate(steps)
                        if "git config --global core.autocrlf false" in str(step.get("run", ""))]
        self.assertTrue(line_endings, "no step sets core.autocrlf=false")
        step = steps[line_endings[0]]
        self.assertLess(line_endings[0], checkout)
        self.assertNotIn("if", step)
        self.assertEqual(step.get("shell"), "bash")
        self.assertIn("git config --global core.eol lf", step["run"])

    def test_browser_driving_jobs_provision_the_pinned_browser(self) -> None:
        for filename, job_names in BROWSER_JOBS.items():
            jobs = workflow_jobs((WORKFLOWS / filename).read_text(encoding="utf-8"))
            for job_name in job_names:
                with self.subTest(workflow=filename, job=job_name):
                    body = jobs.get(job_name)
                    self.assertIsNotNone(body, f"{filename}: {job_name} is missing")
                    self.assertIn(
                        f"{CHROME_ACTION}@{NODE24_ACTION_PINS[CHROME_ACTION]}",
                        body,
                        f"{filename}: {job_name} must install the pinned browser",
                    )
                    self.assertIn(
                        "VELLUM_CHROME_PATH=",
                        body,
                        f"{filename}: {job_name} must export the pinned browser path",
                    )

    def test_linux_x64_builds_the_locked_gpu_mirror_and_runs_host_tests(self) -> None:
        linux = (WORKFLOWS / "linux.yml").read_text(encoding="utf-8")
        job = workflow_jobs(linux)["linux"]
        for option in ("VELLUM_ENABLE_MIRROR", "VELLUM_ENABLE_GPU",
                       "VELLUM_REQUIRE_GPU", "VELLUM_ENABLE_GRAPHICS"):
            self.assertRegex(job, rf"-D{option}=ON\b")
            self.assertNotRegex(job, rf"-D{option}=OFF\b")
        self.assertIn('-DVELLUM_SKIA_ARCHIVE="$VELLUM_SKIA_ARCHIVE"', job)
        self.assertIn("xvfb-run -a dbus-run-session -- ctest", job)
        self.assertIn("-L linux-host --no-tests=error", job)
        # The installed mirror export and its per-platform refusal run on the
        # Linux build, where the package is built for Linux.
        selection = re.search(r"-R '([^']+)'", job.split("- name: Test\n", 1)[1])
        self.assertIsNotNone(selection, "the Linux test step must select tests by name")
        self.assertRegex("vellum.mirror-export-targets", selection.group(1))
        self.assertNotRegex("vellum.mirror-export-targetsX", selection.group(1))
        # -lvulkan needs the development link input, and a skipped (exit 77)
        # X11 or AT-SPI host test must fail the step rather than pass it.
        self.assertRegex(job, r"\blibvulkan-dev\b")
        hosts = job.split("- name: Test Linux hosts", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("| tee build-linux/linux-host-ctest.log", hosts)
        self.assertIn("set -euo pipefail", hosts)
        guard = re.search(r"grep -Eq '([^']+)' build-linux/linux-host-ctest\.log", hosts)
        self.assertIsNotNone(guard, "the host step must refuse skipped tests")
        skipped = ("  2/3 Test  #2: vellum.view.x11-host ......***Skipped   0.01 sec\n"
                   "The following tests did not run:\n")
        self.assertRegex(skipped, guard.group(1))
        self.assertNotRegex("  1/3 Test  #1: vellum.view.x11-host ...   Passed    0.02 sec\n",
                            guard.group(1))
        triggers = linux.split("\non:\n", 1)[1].split("\npermissions:\n", 1)[0]
        # The mirror closure does not configure here yet, so the lane runs
        # nightly and on demand only, never per change or in the queue.
        triggers = "\n" + triggers
        self.assertIn("\n  workflow_dispatch:", triggers)
        self.assertIn("\n  schedule:", triggers)
        for event in ("merge_group", "pull_request", "push"):
            self.assertNotIn(f"\n  {event}:", triggers)

        download = job.split("- name: Download and verify the locked Skia and Dawn archive", 1)[1]
        download = download.split("\n      - name:", 1)[0]
        reader = download.split("<<'PY'\n", 1)[1].split("\n          PY\n", 1)[0]
        result = subprocess.run([sys.executable, "-I", "-c", textwrap.dedent(reader)],
                                cwd=ROOT, capture_output=True, text=True, check=True)
        lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text(encoding="utf-8"))
        row = lock["platforms"]["linux-x64"]
        self.assertEqual(result.stdout.split(), [
            f"{lock['builder']['repository']}/releases/download/{row['release']}/{row['asset']}",
            row["asset"], row["sha256"],
        ])
        self.assertLess(download.index("sha256sum -c -"),
                        download.index("VELLUM_SKIA_ARCHIVE="))

        # The archive comes from the exact attested release: a row with no
        # release, or one naming the bare milestone, must stop the step.
        def read_lock(change) -> subprocess.CompletedProcess:
            with tempfile.TemporaryDirectory() as tmp:
                changed = json.loads(json.dumps(lock))
                change(changed["platforms"]["linux-x64"], changed)
                target = Path(tmp) / "gpu-runtime/renderer-lock.json"
                target.parent.mkdir()
                target.write_text(json.dumps(changed), encoding="utf-8")
                return subprocess.run([sys.executable, "-I", "-c", textwrap.dedent(reader)],
                                      cwd=tmp, capture_output=True, text=True)

        def drop_release(platform, _lock):
            platform.pop("release", None)

        def bare_milestone(platform, whole):
            platform["release"] = whole["milestone"]

        self.assertEqual(read_lock(lambda platform, whole: None).returncode, 0)
        self.assertNotEqual(read_lock(drop_release).returncode, 0)
        self.assertNotEqual(read_lock(bare_milestone).returncode, 0)

    def test_linux_arm64_builds_the_locked_gpu_mirror_advisory_on_hosted_arm(self) -> None:
        linux = (WORKFLOWS / "linux.yml").read_text(encoding="utf-8")
        job = workflow_jobs(linux)["linux-arm64"]
        self.assertIn(
            "runs-on: ubuntu-24.04-arm",
            job,
        )
        self.assertIn("continue-on-error: true", job)
        self.assertIn('test "$(uname -m)" = aarch64', job)
        self.assertIn('lock["platforms"]["linux-arm64"]', job)
        self.assertIn('asset != "skia-build-linux-arm64-gpu-release.zip"', job)
        self.assertIn("-B build-linux-arm64", job)
        self.assertIn("--test-dir build-linux-arm64", job)
        self.assertIn("Build and validate the installed Linux ARM64 SDK smoke", job)
        self.assertIn("--target linux-arm64", job)
        self.assertIn("--skia-archive \"$VELLUM_SKIA_ARCHIVE\"", job)
        self.assertIn("sdk_installed_consumer", job)
        self.assertIn("forbid_path", job)
        fetch, smoke = (job.index(f"- name: {name}") for name in (
            "Fetch and verify the pinned Pulp view-audio archive",
            "Build and validate the installed Linux ARM64 SDK smoke"))
        self.assertLess(fetch, smoke)
        self.assertIn("tools/mirror/fetch_view_audio_archive.py", job[fetch:smoke])
        self.assertIn("--platform linux-arm64 ", job[fetch:smoke])
        self.assertIn('"$VELLUM_VIEW_AUDIO_ARCHIVE" <<\'PY\'', job[smoke:])
        self.assertIn("view_audio_archive=Path(sys.argv[5])", job[smoke:])
        self.assertIn("frame_readback_has_pixels", job)
        self.assertIn("-L linux-host --no-tests=error", job)
        index = json.loads(
            (ROOT / "provenance/framework/platforms/index.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            index["platforms"]["linux-arm64"],
            "provenance/framework/platforms/linux-arm64/record.json",
        )

    def test_linux_gpu_tests_configure_registers_no_apple_only_targets(self) -> None:
        # The Linux lane turns on graphics, GPU and tests, so every target
        # graphics/tests registers is configured there. Objective-C++ sources
        # and Apple frameworks only build on Apple, and the top-level check
        # that the GPU tests exist must not demand an Apple-only one off Apple.
        def apple_guarded_calls(text: str) -> list[tuple[str, str, bool]]:
            calls: list[tuple[str, str, bool]] = []
            stack: list[bool] = []
            for match in re.finditer(r"(?im)^[ \t]*(\w+)\s*\(([^)]*)\)", text):
                command, args = match.group(1).lower(), match.group(2)
                if command == "if":
                    stack.append(bool(re.search(r"(?<!NOT )\bAPPLE\b", args)))
                elif command in ("else", "elseif"):
                    stack[-1] = False
                elif command == "endif":
                    stack.pop()
                else:
                    calls.append((command, args, any(stack)))
            self.assertEqual(stack, [], "unbalanced if/endif")
            return calls

        tests = apple_guarded_calls(
            (ROOT / "graphics/tests/CMakeLists.txt").read_text(encoding="utf-8"))
        apple_only: set[str] = set()
        for command, args, guarded in tests:
            if command == "add_executable" and (
                    re.search(r"\.mm\b", args) or "-framework" in args):
                apple_only.add(args.split()[0])
                self.assertTrue(guarded, f"{args.split()[0]} must be inside if(APPLE)")
            if command == "target_link_libraries" and "-framework" in args:
                self.assertTrue(guarded, f"{args.split()[0]} links a framework off Apple")
        self.assertIn("vellum-partial-present-bench", apple_only)
        self.assertIn("vellum-frame-debug-test", apple_only)
        for command, args, guarded in tests:
            if command == "add_test" and set(args.split()) & apple_only:
                self.assertTrue(guarded, f"{args} runs an Apple-only target off Apple")

        top = apple_guarded_calls((ROOT / "CMakeLists.txt").read_text(encoding="utf-8"))
        required = [(args, guarded) for command, args, guarded in top
                    if command in ("set", "list") and "_vellum_graphics_tests" in args]
        self.assertTrue(required, "top-level GPU test presence check not found")
        for args, guarded in required:
            for target in apple_only & set(args.split()):
                self.assertTrue(guarded, f"top level requires {target} off Apple")

    def test_locked_gpu_archive_download_is_resumable_and_hash_gated(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        self.assertIn("--retry 12 --retry-max-time 180 --retry-all-errors", gpu)
        # A fixed --retry-delay turns off curl's exponential backoff, which is
        # what lets the retries outlast a minutes-long release-CDN outage.
        step = gpu.split("- name: Download and verify the locked Skia and Dawn archive", 1)[1]
        self.assertNotIn("--retry-delay", step.split("\n      - name:", 1)[0])
        self.assertIn("--continue-at -", gpu)
        self.assertIn('printf \'%s  %s\\n\' "$sha256" "$archive" | shasum -a 256 -c -', gpu)
        # The workflow reads the pin from gpu-runtime's lock; running its own
        # reader must yield exactly the archive the release lock pins.
        step = gpu.split("- name: Download and verify the locked Skia and Dawn archive", 1)[1]
        reader = step.split("<<'PY'\n", 1)[1].split("\n          PY\n", 1)[0]
        reader = "\n".join(line.removeprefix("          ") for line in reader.splitlines())
        result = subprocess.run([sys.executable, "-I", "-c", reader], cwd=ROOT,
                                capture_output=True, text=True, check=True)
        url, asset, sha256 = result.stdout.split()
        lock = json.loads((ROOT / "provenance/third-party-lock.json").read_text(encoding="utf-8"))
        artifact = lock["runtime_toolchain_dependencies"]["renderer"]["artifact"]
        self.assertEqual((url, asset, sha256),
                         (artifact["url"], artifact["name"], artifact["sha256"]))
        # Every lock field that composes the URL is refused unless it names the
        # pinned builder's chrome/mNNN asset, so none reaches curl as an option
        # or a different path; the shell regex is a second fence on the URL.
        self.assertIn("[[ \"$url\" =~ ^https://github\\.com/danielraffel/skia-builder/"
                      "releases/download/chrome/m[0-9]+(-attested\\.[0-9]+)?/", step)
        source = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text(encoding="utf-8"))
        probes = {
            "repository option": ("builder", "repository", "-K/etc/passwd"),
            "foreign repository": ("builder", "repository", "https://github.com/evil/skia-builder"),
            "milestone traversal": (None, "milestone", "../../evil"),
            "milestone suffix": (None, "milestone", "chrome/m158/../x"),
            "release traversal": ("asset", "release", "chrome/m158/../x"),
            "release of another milestone": ("asset", "release", "chrome/m999-attested.1"),
            "release option": ("asset", "release", "-K/etc/passwd"),
            "release suffix": ("asset", "release", "chrome/m158-attested.2/../x"),
            "asset option": ("asset", "asset", "-o/tmp/x"),
            "asset path": ("asset", "asset", "../evil.zip"),
            "uppercase digest": ("asset", "sha256", source["platforms"]["macos-arm64"]["sha256"].upper()),
        }
        for label, (where, field, value) in probes.items():
            with self.subTest(probe=label), tempfile.TemporaryDirectory() as temporary:
                lock = json.loads(json.dumps(source))
                target = {"builder": lock["builder"], None: lock,
                          "asset": lock["platforms"]["macos-arm64"]}[where]
                target[field] = value
                path = Path(temporary) / "gpu-runtime/renderer-lock.json"
                path.parent.mkdir()
                path.write_text(json.dumps(lock), encoding="utf-8")
                probe = subprocess.run([sys.executable, "-I", "-c", reader], cwd=temporary,
                                       capture_output=True, text=True, check=False)
                self.assertNotEqual(probe.returncode, 0, f"{label} reached curl: {probe.stdout}")
                self.assertEqual(probe.stdout, "")

    def test_locked_gpu_archive_reader_follows_the_macos_rows_release(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        step = gpu.split("- name: Download and verify the locked Skia and Dawn archive", 1)[1]
        reader = step.split("<<'PY'\n", 1)[1].split("\n          PY\n", 1)[0]
        reader = "\n".join(line.removeprefix("          ") for line in reader.splitlines())
        source = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text(encoding="utf-8"))
        milestone = source["milestone"]
        synthetic_attested = f"{milestone}-attested.9"
        for release, expected in ((None, milestone),
                                  (synthetic_attested, synthetic_attested),
                                  (milestone, milestone)):
            with self.subTest(release=release), tempfile.TemporaryDirectory() as temporary:
                lock = json.loads(json.dumps(source))
                row = lock["platforms"]["macos-arm64"]
                row.pop("release", None)
                if release is not None:
                    row["release"] = release
                path = Path(temporary) / "gpu-runtime/renderer-lock.json"
                path.parent.mkdir()
                path.write_text(json.dumps(lock), encoding="utf-8")
                run = subprocess.run([sys.executable, "-I", "-c", reader], cwd=temporary,
                                     capture_output=True, text=True, check=True)
                self.assertIn(f"/releases/download/{expected}/{row['asset']} ", run.stdout)

    def test_release_workflows_accept_the_renderer_records_attested_release(self) -> None:
        """provenance.yml and sdk-release.yml build builder URLs from the record's tag."""
        marker = "python3 -I - "
        cases = (("provenance.yml", "provenance/third-party-lock.json"),
                 ("sdk-release.yml", None))
        record = {"state": "builder-attested",
                  "artifact": {"repository": "https://github.com/danielraffel/skia-builder",
                               "name": "skia-build-mac-universal-gpu-release.zip"},
                  "legal_inventory": {"manifest": {"name": "m.json"}},
                  "build_identity": {"toolchain_receipt": {"name": "t.json"}},
                  "build_provenance": {"bundle": {"name": "b.json"}}}
        for workflow, lock_path in cases:
            text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
            heredocs = [part.split("\n          PY\n", 1)[0] for part in re.split(r"<<'PY'[^\n]*\n", text)[1:]]
            readers = ["\n".join(line.removeprefix("          ") for line in body.splitlines())
                       for body in heredocs if "the renderer record does not name" in body]
            self.assertEqual(len(readers), 1, workflow)
            for tag, ok in (("chrome/m158", True), ("chrome/m158-attested.2", True),
                            ("chrome/m158-attested", False), ("chrome/m158/../x", False),
                            ("chrome/m158-attested.2/../x", False), ("latest", False)):
                with self.subTest(workflow=workflow, tag=tag), tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    rec = json.loads(json.dumps(record))
                    rec["artifact"]["release_tag"] = tag
                    (root / "provenance").mkdir()
                    (root / "provenance/renderer-attestation.json").write_text(json.dumps(rec))
                    (root / "provenance/third-party-lock.json").write_text(json.dumps(
                        {"runtime_toolchain_dependencies": {"renderer": {"release_eligibility": "eligible"}}}))
                    (root / "renderer-attestation.json").write_text(json.dumps(rec))
                    argv = [sys.executable, "-I", "-"] + ([str(root)] if lock_path is None else [])
                    run = subprocess.run(argv, input=readers[0], cwd=root, capture_output=True, text=True)
                    self.assertEqual(run.returncode == 0, ok, run.stderr)
                    if ok:
                        self.assertIn(f"/releases/download/{tag}/skia-build-mac-universal-gpu-release.zip",
                                      run.stdout)

    def test_locked_gpu_archive_step_runs_under_the_runner_shell(self) -> None:
        # Run the step's own `run:` text the way Actions does (bash with
        # -e -o pipefail), with a curl stand-in, on a copy of the lock. macOS's
        # /bin/bash is 3.2, whose parser once refused this step outright, so a
        # parse error here fails the suite rather than a release.
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        script = gpu.split("- name: Download and verify the locked Skia and Dawn archive", 1)[1]
        script = script.split("run: |\n", 1)[1]
        lines = []
        for line in script.splitlines():
            if line.strip() and not line.startswith("          "):
                break
            lines.append(line.removeprefix("          "))
        step = "\n".join(lines) + "\n"
        payload = b"stand-in renderer archive\n"
        digest = hashlib.sha256(payload).hexdigest()
        bash = "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")
        self.assertIsNotNone(bash)
        for label, lock_digest, expect_ok in (("matching", digest, True),
                                              ("tampered", "0" * 64, False)):
            with self.subTest(case=label), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text(encoding="utf-8"))
                lock["platforms"]["macos-arm64"]["sha256"] = lock_digest
                (root / "gpu-runtime").mkdir()
                (root / "gpu-runtime/renderer-lock.json").write_text(json.dumps(lock), encoding="utf-8")
                stub = root / "bin"
                stub.mkdir()
                (stub / "curl").write_text(
                    "#!/bin/sh\n"
                    "while [ $# -gt 0 ]; do\n"
                    '  if [ "$1" = --output ]; then printf \'stand-in renderer archive\\n\' > "$2"; fi\n'
                    "  shift\n"
                    "done\n", encoding="utf-8")
                (stub / "curl").chmod(0o755)
                runner = root / "runner"
                runner.mkdir()
                env = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}",
                           RUNNER_TEMP=str(runner), GITHUB_ENV=str(runner / "env"))
                (root / "step.sh").write_text(step, encoding="utf-8")
                result = subprocess.run([bash, "--noprofile", "--norc", "-e", "-o", "pipefail",
                                         str(root / "step.sh")], cwd=root, env=env,
                                        capture_output=True, text=True, check=False)
                self.assertNotIn("bad substitution", result.stderr)
                if expect_ok:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("VELLUM_SKIA_ARCHIVE=", (runner / "env").read_text())
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse((runner / "env").exists() and
                                     "VELLUM_SKIA_ARCHIVE=" in (runner / "env").read_text())

    def test_review_verdict_has_a_producer_in_the_queue_and_none_elsewhere(self) -> None:
        # main can require review-verdict only if a merge-queue entry also
        # reports it; otherwise every entry waits out the queue timeout.
        pr_side = (WORKFLOWS / "review-verdict.yml").read_text(encoding="utf-8")
        queue = (WORKFLOWS / "review-verdict-merge-group.yml").read_text(encoding="utf-8")
        self.assertEqual(workflow_events(queue), {"merge_group"})
        # The pull-request producer must not also run in the queue, or a skipped
        # job of the same name could shadow the real check.
        self.assertNotIn("merge_group", workflow_events(pr_side))
        self.assertRegex(queue, r"(?m)^permissions: \{\}$")
        jobs = workflow_jobs(queue)
        self.assertEqual(sorted(jobs), ["review-verdict"])
        body = jobs["review-verdict"]
        self.assertRegex(body, r"(?m)^    name: review-verdict$")
        # No condition that could skip it, and no repository code.
        self.assertNotRegex(body, r"(?m)^    if:")
        self.assertNotIn("uses:", body)
        # Only these two files may produce review-verdict, by any route.
        self.assertEqual(review_verdict_producer_problems(workflow_texts()), [])

    def test_workflows_use_their_reviewed_runner_class(self) -> None:
        workflow_paths = sorted(
            [*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]
        )
        self.assertEqual(
            [path.name for path in workflow_paths],
            sorted(EXPECTED_RUNNERS),
        )

        for path in workflow_paths:
            variable, fallback = EXPECTED_RUNNERS[path.name]
            text = path.read_text(encoding="utf-8")
            hosted_helpers = set()
            if path.name == "gpu-macos.yml":
                jobs = workflow_jobs(text)
                for job, selector in GPU_HOSTED_JOBS.items():
                    lines = [line.strip() for line in jobs[job].splitlines()
                             if line.strip().startswith("runs-on:")]
                    self.assertEqual(lines, [selector], job)
                    hosted_helpers.add(selector)
                self.assertEqual(
                    sum(line.strip() in hosted_helpers for line in text.splitlines()),
                    len(GPU_HOSTED_JOBS),
                    "a hosted selector appears outside the hosted helper jobs",
                )
            if path.name == "sdk-release.yml":
                jobs = load_workflow_strict(text)["jobs"]
                self.assertEqual({job: body["runs-on"] for job, body in jobs.items()}, {
                    "release-platforms": "ubuntu-24.04",
                    "validate-sdk-artifacts": INTEL_CONDITIONAL_RUNS_ON[
                        ("sdk-release.yml", "validate-sdk-artifacts")],
                    "validate-universal-sdk":
                        "${{ fromJSON(vars.VELLUM_MACOS_RUNS_ON_JSON || '[\"macos-15\"]') }}",
                    "finalize-sdk-release": "ubuntu-24.04",
                    "clean-dry-run": "ubuntu-24.04",
                })
                continue
            if path.name == "rmlui.yml":
                jobs = load_workflow_strict(text)["jobs"]
                cpu = jobs["rmlui-cpu"]
                self.assertEqual(cpu["runs-on"], "${{ fromJSON(matrix.runs_on) }}")
                self.assertCountEqual(cpu["strategy"]["matrix"]["include"], [
                    {"name": "Linux", "runs_on": '["ubuntu-24.04"]'},
                    {"name": "Windows", "runs_on": '["windows-2022"]'},
                ])
                dawn = jobs["rmlui-dawn"]
                self.assertEqual(dawn["runs-on"], "${{ fromJSON(matrix.runs_on) }}")
                self.assertCountEqual(dawn["strategy"]["matrix"]["include"], [
                    {"platform": "linux-x64", "runs_on": '["ubuntu-24.04"]'},
                    {"platform": "linux-arm64", "runs_on": '["ubuntu-24.04-arm"]'},
                    {"platform": "windows-x64", "runs_on": '["windows-2022"]'},
                ])
            runs_on_lines = [
                line.strip()
                for line in text.splitlines()
                if line.strip().startswith("runs-on:") and line.strip() not in hosted_helpers
            ]
            self.assertTrue(runs_on_lines, path.name)
            if path.name == "linux.yml":
                self.assertEqual(set(runs_on_lines), {
                    "runs-on: ubuntu-22.04",
                    "runs-on: ubuntu-24.04-arm",
                })
                continue
            if variable == "__desktop__":
                self.assertEqual(runs_on_lines, [f"runs-on: {fallback}"] * 2 + [f"runs-on: {DESKTOP_RUNS_ON}"])
                continue
            for line in runs_on_lines:
                with self.subTest(workflow=path.name, selector=line):
                    if line == "runs-on: ${{ fromJSON(matrix.runs_on) }}":
                        # A matrix job picks its runner per entry; hold each
                        # entry to the same public-repo rule: a hosted label,
                        # or the reviewed variable with a hosted fallback.
                        entries = [
                            entry.strip()
                            for entry in path.read_text(encoding="utf-8").splitlines()
                            if entry.strip().startswith("runs_on:")
                        ]
                        self.assertTrue(entries, path.name)
                        for entry in entries:
                            self.assertNotIn("self-hosted", entry)
                            self.assertTrue(
                                any(label in entry for label in HOSTED_LABELS)
                                or "windows-2022" in entry,
                                f"{path.name} matrix entry is not hosted: {entry}",
                            )
                            if "vars." in entry:
                                self.assertIn("vars.VELLUM_LINUX_RUNS_ON_JSON", entry)
                        continue
                    if variable == "__hosted__":
                        self.assertEqual(line, f"runs-on: {fallback}")
                        continue
                    if line == INTEL_RUNS_ON:
                        # Admitted only for the reviewed job; IntelRunnerScopeTests
                        # holds the workflow and job scope.
                        self.assertEqual(intel_runner_scope_errors({path.name: path.read_text(encoding="utf-8")}), [])
                        continue
                    self.assertIn(f"vars.{variable}", line)
                    self.assertIn(fallback, line)
                    # Public repository: Actions are free on GitHub-hosted
                    # runners, so every fallback must be hosted. A self-hosted
                    # fallback would route a public repo onto the private fleet
                    # that another repository's required gate depends on.
                    self.assertNotIn("self-hosted", line)
                    self.assertTrue(
                        any(label in fallback for label in HOSTED_LABELS),
                        f"{path.name} fallback is not a hosted label: {fallback}",
                    )

        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        for job in ("gpu-macos-arm64", "sterile-consumer"):
            body = workflow_jobs(gpu).get(job)
            self.assertIsNotNone(body, f"gpu-macos.yml: {job} is missing")
        assert_gpu_local_runner_policy(gpu)

    @staticmethod
    def parse_workflow_yaml(text: str):
        """Parse YAML with PyYAML when present. The gpu-macos runner has none,
        and this test must run there, so fall back to the system Ruby's Psych
        (same YAML 1.1 rules). With neither parser the policy cannot be
        checked, so that is a failure (a ParserUnavailable problem), never a skip."""
        try:
            import yaml
        except ImportError:
            yaml = None
        if yaml is not None:
            try:
                return yaml.safe_load(text)
            except yaml.YAMLError as error:
                raise ValueError(str(error)) from error
        ruby = shutil.which("ruby")
        if ruby is None:
            raise ParserUnavailable("neither PyYAML nor ruby is available to parse the workflow")
        done = subprocess.run(
            [ruby, "-ryaml", "-rjson", "-e", "puts JSON.generate(YAML.safe_load(STDIN.read))"],
            input=text, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise ValueError(done.stderr.strip())
        return json.loads(done.stdout)

    @staticmethod
    def dump_mapping(mapping: dict) -> str:
        """`key: value` lines, booleans lowercase, as yaml.safe_dump writes them."""
        return "\n".join(
            f"{key}: {str(value).lower() if isinstance(value, bool) else value}"
            for key, value in sorted(mapping.items()))

    INTEL_STEPS = ("Check out Vellum", "Verify the locked renderer archive",
                   "Build and check Intel binaries", "Run Intel GPU and framework checks")

    @classmethod
    def intel_workflow_problems(cls, workflow: str) -> list[str]:
        """Why the Intel qualification workflow could pass without proving
        anything: a skipped job or step, an ignored failure, or a missing
        command. Validated on the parsed YAML, so a quoted key, extra
        whitespace before the colon or flow style cannot hide a condition."""
        problems = []
        try:
            doc = cls.parse_workflow_yaml(workflow)
        except ParserUnavailable as error:
            return [f"cannot verify the workflow: {error}"]
        except ValueError as error:
            return [f"not valid YAML: {error}"]
        if not isinstance(doc, dict):
            return ["workflow is not a mapping"]
        # YAML 1.1 parses the bare key `on` as the boolean True.
        # (Ruby's Psych, the fallback parser, names it "true".)
        triggers = doc.get("on", doc.get(True, doc.get("true")))
        if not (isinstance(triggers, dict) and set(triggers) == {"workflow_dispatch"}):
            problems.append("not dispatch-only")
        if doc.get("permissions") != {"contents": "read"}:
            problems.append("not read-only permissions")
        jobs = doc.get("jobs")
        if not isinstance(jobs, dict) or list(jobs) != ["darwin-x64"]:
            return problems + [f"jobs are {list(jobs) if isinstance(jobs, dict) else jobs!r}"]
        intel = jobs["darwin-x64"]
        # A job or step condition, however written, can skip a required step
        # and leave the dispatch green; the same goes for ignored failures.
        for key in ("if", "continue-on-error", "needs", "strategy"):
            if key in intel:
                problems.append(f"the job sets {key}")
        raw_steps = intel.get("steps")
        if not isinstance(raw_steps, list) or not all(isinstance(step, dict) for step in raw_steps):
            return problems + ["steps are not a list of mappings"]
        steps: dict[str, str] = {}
        for step in raw_steps:
            name = step.get("name")
            if name in steps:
                problems.append(f"step {name!r} is duplicated")
            for key in ("if", "continue-on-error"):
                if key in step:
                    problems.append(f"step {name!r} sets {key}")
            steps[name] = "\n".join(str(value) for value in (step.get("run"), step.get("with")) if value) \
                if name != "Check out Vellum" else cls.dump_mapping(step.get("with") or {})
        for name in cls.INTEL_STEPS:
            if name not in steps:
                problems.append(f"step {name!r} is missing")
        if set(steps) - set(cls.INTEL_STEPS):
            problems.append(f"unexpected steps {sorted(set(steps) - set(cls.INTEL_STEPS), key=str)}")
        if problems:
            return problems
        required = {
            "Check out Vellum": ("fetch-depth: 0", "persist-credentials: false"),
            "Verify the locked renderer archive": ("shasum -a 256 -c -", "set -euo pipefail"),
            "Build and check Intel binaries": (
                "-DCMAKE_OSX_ARCHITECTURES=x86_64", "-DVELLUM_REQUIRE_GPU=ON",
                "-DVELLUM_ENABLE_AUTHORING=OFF", "-DVELLUM_ENABLE_MIRROR=ON",
                "vellum-mirror-view-core-image", 'test "$archs" = x86_64', "set -euo pipefail"),
            "Run Intel GPU and framework checks": (
                "vellum.provider-exports-in-tree", "--no-tests=error", "set -euo pipefail"),
        }
        for name, needles in required.items():
            problems += [f"step {name!r} lacks {needle!r}" for needle in needles if needle not in steps[name]]
        return problems

    def test_the_intel_check_fails_closed_without_a_yaml_parser(self) -> None:
        workflow = (WORKFLOWS / "gpu-macos-intel.yml").read_text(encoding="utf-8")
        with mock.patch.dict(sys.modules, {"yaml": None}), mock.patch.object(shutil, "which", return_value=None):
            problems = self.intel_workflow_problems(workflow)
            with self.assertRaises(ParserUnavailable):
                self.parse_workflow_yaml(workflow)
        self.assertEqual(len(problems), 1)
        self.assertIn("cannot verify", problems[0])

    def test_intel_qualification_is_dispatch_only_and_fails_closed(self) -> None:
        workflow = (WORKFLOWS / "gpu-macos-intel.yml").read_text(encoding="utf-8")
        self.assertEqual(self.intel_workflow_problems(workflow), [])

    def test_the_intel_check_rejects_a_workflow_that_skips_a_required_step(self) -> None:
        workflow = (WORKFLOWS / "gpu-macos-intel.yml").read_text(encoding="utf-8")
        # Negative control: each required step disabled in turn, in each way.
        for name in self.INTEL_STEPS:
            for condition in ("if: false", "if: ${{ always() && false }}", "if: github.ref == 'refs/heads/none'"):
                with self.subTest(step=name, condition=condition):
                    mutated = workflow.replace(f"      - name: {name}\n",
                                               f"      - name: {name}\n        {condition}\n", 1)
                    self.assertNotEqual(mutated, workflow)
                    self.assertTrue(self.intel_workflow_problems(mutated), mutated)
            with self.subTest(step=name, continue_on_error=True):
                mutated = workflow.replace(f"      - name: {name}\n",
                                           f"      - name: {name}\n        continue-on-error: true\n", 1)
                self.assertTrue(self.intel_workflow_problems(mutated))
        for header in ("    if: false\n", "    continue-on-error: true\n"):
            with self.subTest(job=header):
                mutated = workflow.replace("    timeout-minutes: 60\n", f"    timeout-minutes: 60\n{header}", 1)
                self.assertTrue(self.intel_workflow_problems(mutated))
        # Equivalent YAML spellings of the same condition must be rejected too.
        for name in self.INTEL_STEPS:
            for spelling in ('"if": false', "'if' : false", "if : false", "? if\n        : false"):
                with self.subTest(step=name, spelling=spelling):
                    mutated = workflow.replace(f"      - name: {name}\n",
                                               f"      - name: {name}\n        {spelling}\n", 1)
                    self.assertNotEqual(mutated, workflow)
                    self.assertTrue(self.intel_workflow_problems(mutated), mutated)
        for header in ('    "if": false\n', "    if : false\n", '    "continue-on-error": true\n'):
            with self.subTest(job=header):
                mutated = workflow.replace("    timeout-minutes: 60\n", f"    timeout-minutes: 60\n{header}", 1)
                self.assertTrue(self.intel_workflow_problems(mutated))
        # Control: the unmodified workflow is accepted, and a step removed is not.
        self.assertEqual(self.intel_workflow_problems(workflow), [])
        removed = workflow.replace("      - name: Run Intel GPU and framework checks\n",
                                   "      - name: Run something else\n", 1)
        self.assertTrue(self.intel_workflow_problems(removed))

    def test_gpu_jobs_select_the_merge_group_class_only_when_it_is_set(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        for job, selector in (("gpu-macos-arm64", GPU_JOB_RUNS_ON), ("sterile-consumer", STERILE_RUNS_ON)):
            lines = [line.strip() for line in workflow_jobs(gpu)[job].splitlines()
                     if line.strip().startswith("runs-on:")]
            self.assertEqual(lines, [selector], job)
        expression = GPU_RUNS_ON[len("runs-on: ${{ fromJSON("):-len(") }}")]
        local = '["self-hosted","macOS","ARM64","vellum-build-macos"]'
        merge = '["self-hosted","macOS","ARM64","vellum-build-macos-merge-group"]'
        before = "vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON || '[\"macos-15\"]'"
        events = ("pull_request", "merge_group", "push", "workflow_dispatch")
        for local_value in ("", local):
            for event in events:
                with self.subTest(event=event, local=bool(local_value)):
                    context = {"event_name": event, "vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local_value}
                    # Unset merge-group variable: identical to the selector before it.
                    self.assertEqual(evaluate_actions_expression(expression, context),
                                     evaluate_actions_expression(before, context))
                    context["vars.VELLUM_LOCAL_MACOS_MERGE_GROUP_RUNS_ON_JSON"] = merge
                    expected = (merge if event == "merge_group" and local_value
                                else evaluate_actions_expression(before, context))
                    self.assertEqual(evaluate_actions_expression(expression, context), expected)
        # Control: the evaluator is not reading every selector as the fallback.
        self.assertEqual(evaluate_actions_expression(before, {"event_name": "push"}), '["macos-15"]')
        self.assertEqual(
            evaluate_actions_expression(before, {"event_name": "push",
                                                 "vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local}),
            local)

    def test_the_local_selector_alone_moves_every_class_to_hosted_runners(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        fleet = '["self-hosted","macOS","ARM64","%s"]'
        classes = {"vars.VELLUM_LOCAL_MACOS_MERGE_GROUP_RUNS_ON_JSON": fleet % "vellum-build-macos-merge-group",
                   "vars.VELLUM_LOCAL_MACOS_STERILE_RUNS_ON_JSON": fleet % "vellum-sterile-consumer"}
        for job in ("gpu-macos-arm64", "sterile-consumer"):
            (line,) = [line.strip() for line in workflow_jobs(gpu)[job].splitlines()
                       if line.strip().startswith("runs-on:")]
            expression = line[len("runs-on: ${{ fromJSON("):-len(") }}")]
            for event in ("pull_request", "merge_group", "push", "schedule", "workflow_dispatch"):
                context = {"event_name": event, **classes}
                # Cleared, or the hosted value Shipyard restores for an unhealthy lane.
                for value in ("", '["macos-15"]'):
                    with self.subTest(job=job, event=event, local=value):
                        self.assertEqual(evaluate_actions_expression(
                            expression, {**context, "vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": value}), '["macos-15"]')
                # Control: with the reviewed local value the classes are used.
                chosen = evaluate_actions_expression(
                    expression, {**context, "vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": fleet % "vellum-build-macos"})
                self.assertEqual(chosen, fleet % (
                    "vellum-sterile-consumer" if job == "sterile-consumer" else
                    "vellum-build-macos-merge-group" if event == "merge_group" else "vellum-build-macos"))

    def test_sterile_consumer_reports_a_reused_or_uncovered_proof_on_a_hosted_runner(self) -> None:
        gpu_expression = GPU_RUNS_ON[len("runs-on: ${{ fromJSON("):-len(") }}")]
        sterile_expression = STERILE_RUNS_ON[len("runs-on: ${{ fromJSON("):-len(") }}")]
        local = '["self-hosted","macOS","ARM64","vellum-build-macos"]'
        merge = '["self-hosted","macOS","ARM64","vellum-build-macos-merge-group"]'
        reused = "needs.gpu-macos-arm64.outputs.reused_run"
        unaffected = "needs.gpu-macos-arm64.outputs.unaffected"
        cheap = "needs.gpu-macos-arm64.outputs.cheap"
        for event in ("pull_request", "merge_group", "push", "workflow_dispatch"):
            for variables in ({}, {"vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local},
                              {"vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local,
                               "vars.VELLUM_LOCAL_MACOS_MERGE_GROUP_RUNS_ON_JSON": merge}):
                context = {"event_name": event, **variables}
                with self.subTest(event=event, variables=sorted(variables), proof="built"):
                    for built in ({}, {unaffected: "false"}, {reused: ""}, {cheap: ""}):
                        self.assertEqual(
                            evaluate_actions_expression(sterile_expression, {**context, **built}),
                            evaluate_actions_expression(gpu_expression, context))
                for reported in ({reused: "43671219549"}, {unaffected: "true"}, {cheap: "true"},
                                 {reused: "43671219549", unaffected: "true"}):
                    with self.subTest(event=event, variables=sorted(variables), proof=sorted(reported)):
                        self.assertEqual(
                            evaluate_actions_expression(sterile_expression, {**context, **reported}),
                            '["ubuntu-24.04"]')
        # Control: the evaluator reads needs outputs at all.
        self.assertEqual(evaluate_actions_expression(reused, {"event_name": "push", reused: "7"}), "7")

    def test_sterile_consumer_leaves_the_fleet_only_for_a_passing_proof_vm_journey(self) -> None:
        # Read from the workflow itself, not the pinned constant.
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        (line,) = [line.strip() for line in workflow_jobs(gpu)["sterile-consumer"].splitlines()
                   if line.strip().startswith("runs-on:")]
        sterile_expression = line[len("runs-on: ${{ fromJSON("):-len(") }}")]
        gpu_expression = GPU_RUNS_ON[len("runs-on: ${{ fromJSON("):-len(") }}")]
        local = '["self-hosted","macOS","ARM64","vellum-build-macos"]'
        merge = '["self-hosted","macOS","ARM64","vellum-build-macos-merge-group"]'
        sterile = '["self-hosted","macOS","ARM64","vellum-sterile-consumer"]'
        reported = "needs.gpu-macos-arm64.outputs.sterile_in_proof_vm"
        for event in ("pull_request", "merge_group", "push", "workflow_dispatch"):
            for variables in ({}, {"vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local},
                              {"vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local,
                               "vars.VELLUM_LOCAL_MACOS_MERGE_GROUP_RUNS_ON_JSON": merge},
                              {"vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local,
                               "vars.VELLUM_LOCAL_MACOS_STERILE_RUNS_ON_JSON": sterile}):
                context = {"event_name": event, **variables}
                with self.subTest(event=event, variables=sorted(variables)):
                    before = evaluate_actions_expression(
                        STERILE_RUNS_ON[len("runs-on: ${{ fromJSON("):-len(") }}")]
                        .replace(" || needs.gpu-macos-arm64.outputs.sterile_in_proof_vm == 'true'", ""),
                        context)
                    # Unset, shadow, and a failed or skipped in-VM journey: the
                    # Mac the job selected before this switch existed.
                    for value in ("", "false", "success", "True"):
                        self.assertEqual(evaluate_actions_expression(
                            sterile_expression, {**context, reported: value}), before)
                    self.assertNotEqual(before, '["ubuntu-24.04"]')
                    # Only a passing proof-VM journey moves it to the report runner.
                    self.assertEqual(evaluate_actions_expression(
                        sterile_expression, {**context, reported: "true"}), '["ubuntu-24.04"]')
        # Control: without the output, the selector is the GPU one (no local
        # sterile class), so the comparison above is not vacuous.
        self.assertEqual(evaluate_actions_expression(sterile_expression, {"event_name": "push"}),
                         evaluate_actions_expression(gpu_expression, {"event_name": "push"}))

    def test_in_vm_sterile_journey_is_switch_scoped_and_cannot_fail_the_proof(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        proof = workflow_jobs(gpu)["gpu-macos-arm64"]
        scope = ("(vars.VELLUM_STERILE_CONSUMER_MODE == 'shadow' || "
                 "vars.VELLUM_STERILE_CONSUMER_MODE == 'proof-vm') && "
                 "(github.event_name == 'merge_group' || github.event_name == 'pull_request')")
        steps = re.split(r"(?m)^      - name: ", proof)[1:]
        by_name = {step.splitlines()[0]: step for step in steps}
        # The environment is recorded before checkout, under the switch.
        names = list(by_name)
        record = "Record the starting environment for the in-VM sterile journey"
        self.assertLess(names.index(record),
                        names.index("Check out full preserved Vellum history without credentials"))
        for name in (record, "Choose where the sterile-consumer journey runs"):
            self.assertIn(f"if: {scope}\n", by_name[name])
        # Every sealed step follows the evidence upload, depends on the mode
        # step, and cannot fail the proof job.
        sealed = ("Seal the checkout and build outputs away from the journey",
                  "Download only the release-shaped inputs",
                  "Run the complete installed journey without a framework checkout",
                  "Retain the in-VM journey evidence",
                  "Restore the sealed checkout and build outputs")
        upload = names.index("Upload retained GPU evidence")
        for name in sealed:
            self.assertGreater(names.index(name), upload, name)
            self.assertIn("continue-on-error: true", by_name[name], name)
        self.assertIn(" && steps.sterile-mode.outputs.mode != ''\n", by_name[sealed[0]])
        # Every journey command goes through the isolation check.
        journey = by_name[sealed[2]]
        commands = [line.strip() for line in journey.splitlines()
                    if re.match(r"\s+(?:python3|tar|shasum|test -x)\b", line)
                    and "sterile_proof_vm.py\" exec" not in line]
        self.assertEqual(commands, [], "a journey command bypasses sterile_proof_vm.py exec")
        # The browser's control socket lies in the journey's TMPDIR, and macOS
        # allows 103 bytes for its path. The seal creates that directory with
        # a short name outside RUNNER_TEMP, and the journey uses exactly it.
        (template,) = re.findall(r'(?m)^          mktemp -d (\S+) > "\$stage/tmpdir"$', by_name[sealed[0]])
        self.assertRegex(template, r"\A/tmp/[a-z]+\.X{6}\Z")
        self.assertIn('journey_tmp="$(cat "$stage/tmpdir")"\n', journey)
        self.assertEqual(re.findall(r'--tmpdir (\S+)', journey), ['"$journey_tmp"'])
        # The baseline holds runner tokens; nothing may upload it.
        for private in ("baseline.env", "outside.json", "processes.txt"):
            self.assertNotIn(private, by_name["Retain the in-VM journey evidence"])
        # sterile-consumer's Mac journey steps all stand down only for a
        # reported proof-VM journey, and the verification steps run only then.
        sterile_job = workflow_jobs(gpu)["sterile-consumer"]
        sterile_steps = re.split(r"(?m)^      - name: ", sterile_job)[1:]
        stand_down = "needs.gpu-macos-arm64.outputs.sterile_in_proof_vm != 'true'"
        run_when = "needs.gpu-macos-arm64.outputs.sterile_in_proof_vm == 'true'"
        for step in sterile_steps:
            name = step.splitlines()[0]
            if name.startswith("Report ") or name == "Compare with the journey the proof VM ran":
                continue
            if name in ("Download the journey evidence of the proof VM",
                        "Verify the journey the proof VM ran"):
                self.assertIn(run_when, step, name)
            else:
                self.assertIn(stand_down, step, name)

    def test_decide_only_moves_a_reporting_proof_job_off_the_fleet(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        lines = [line.strip() for line in workflow_jobs(gpu)["gpu-macos-arm64"].splitlines()
                 if line.strip().startswith("runs-on:")]
        self.assertEqual(lines, [GPU_JOB_RUNS_ON])
        expression = GPU_JOB_RUNS_ON[len("runs-on: ${{ fromJSON("):-len(") }}")]
        local = '["self-hosted","macOS","ARM64","vellum-build-macos"]'
        merge = '["self-hosted","macOS","ARM64","vellum-build-macos-merge-group"]'
        linux = '["self-hosted","Linux","ARM64","vellum-decide"]'
        unaffected = "needs.decide.outputs.unaffected"
        reused = "needs.decide.outputs.reused_run"
        switch = "vars.VELLUM_GPU_PREDECIDE"
        runner = "vars.VELLUM_DECIDE_RUNS_ON_JSON"
        reporting = ({unaffected: "true"}, {reused: "44038041246"},
                     {unaffected: "true", reused: "44038041246"})
        building = ({}, {unaffected: ""}, {reused: ""})
        for event in ("pull_request", "merge_group", "push", "workflow_dispatch"):
            for variables in ({}, {"vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local},
                              {"vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local,
                               "vars.VELLUM_LOCAL_MACOS_MERGE_GROUP_RUNS_ON_JSON": merge}):
                context = {"event_name": event, **variables}
                fleet = evaluate_actions_expression(FLEET_EXPRESSION, context)
                with self.subTest(event=event, variables=sorted(variables)):
                    # Unset, or anything but exactly `on`: today's selector,
                    # whatever decide's outputs say.
                    for off in ({}, {switch: ""}, {switch: "off"}, {switch: "On"}, {switch: "true"}):
                        for answer in (*building, *reporting):
                            self.assertEqual(
                                evaluate_actions_expression(expression, {**context, **off, **answer}),
                                fleet)
                    on = {**context, switch: "on", "needs.decide.result": "success"}
                    # A decide that set an output but did not succeed routes nothing.
                    for result in ("", "failure", "skipped", "cancelled"):
                        for answer in reporting:
                            self.assertEqual(evaluate_actions_expression(
                                expression, {**on, **answer, "needs.decide.result": result}), fleet)
                    # On: a full proof (decide skipped, failed or building)
                    # keeps the fleet selector ...
                    for answer in building:
                        self.assertEqual(evaluate_actions_expression(expression, {**on, **answer}), fleet)
                    # ... and a reused or unaffected run takes decide's runner.
                    for answer in reporting:
                        self.assertEqual(evaluate_actions_expression(expression, {**on, **answer}),
                                         '["ubuntu-24.04"]')
                        self.assertEqual(
                            evaluate_actions_expression(expression, {**on, **answer, runner: linux}), linux)
        # A proof left to the queue leaves the fleet too, and only an explicit `true` does that.
        for deferred, expected in (("true", '["ubuntu-24.04"]'), ("", local), ("false", local)):
            self.assertEqual(evaluate_actions_expression(expression, {
                "event_name": "pull_request", "vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local,
                "needs.defer.outputs.deferred": deferred}), expected)
        # Control: with the local selector set, the fleet answer is not the fallback.
        self.assertEqual(
            evaluate_actions_expression(expression, {"event_name": "push",
                                                     "vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local}),
            local)

    def test_release_evidence_rejects_a_successful_pull_request(self) -> None:
        # A green pull-request run may have left its Mac proof to the queue.
        jobs = workflow_jobs((WORKFLOWS / "sdk-release.yml").read_text())
        for name, job in jobs.items():
            if "github.event.workflow_run.conclusion == 'success'" in job:
                with self.subTest(job=name):
                    self.assertIn("github.event.workflow_run.event == 'push'", job)
        self.assertIn("github.event.workflow_run.event == 'push'", jobs["finalize-sdk-release"])

    def test_the_nightly_run_builds_what_the_cheap_lane_builds(self) -> None:
        steps = job_step_blocks(workflow_jobs((WORKFLOWS / "gpu-macos.yml").read_text())["gpu-macos-arm64"])
        nightly, cheap = steps["Build the tree without V8"], steps["Build the cheap pull-request slice"]
        self.assertIn(" && github.event_name == 'schedule'\n", nightly)
        options = lambda step: set(re.findall(r"-D[A-Z_]+=\S+", step))
        self.assertEqual(options(nightly), options(cheap))
        self.assertGreater(len(options(cheap)), 10)
        self.assertNotIn("VELLUM_ENABLE_V8", nightly)

    def test_decide_runner_reads_its_variable_with_a_hosted_default(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        lines = [line.strip() for line in workflow_jobs(gpu)["decide"].splitlines()
                 if line.strip().startswith("runs-on:")]
        self.assertEqual(lines, [DECIDE_RUNS_ON])
        expression = DECIDE_RUNS_ON[len("runs-on: ${{ fromJSON("):-len(") }}")]
        self.assertEqual(evaluate_actions_expression(expression, {"event_name": "push"}), '["ubuntu-24.04"]')
        self.assertEqual(evaluate_actions_expression(
            expression, {"event_name": "push", "vars.VELLUM_DECIDE_RUNS_ON_JSON": ""}), '["ubuntu-24.04"]')
        linux = '["self-hosted","Linux","X64","macpro"]'
        self.assertEqual(evaluate_actions_expression(
            expression, {"event_name": "push", "vars.VELLUM_DECIDE_RUNS_ON_JSON": linux}), linux)
        # The default is a hosted label, never a self-hosted one.
        self.assertIn('ubuntu-24.04', DECIDE_RUNS_ON)
        self.assertNotIn("self-hosted", DECIDE_RUNS_ON)

    def test_the_proof_job_fails_when_it_disagrees_with_decide(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        steps = job_step_blocks(workflow_jobs(gpu)["gpu-macos-arm64"])
        names = list(steps)
        # The check runs after both in-job decisions and before any step that
        # builds or re-checks, so a run on decide's runner never builds there.
        self.assertEqual(names.index(AGREE_STEP), names.index("Reuse an identical-tree proof") + 2)
        self.assertLess(names.index(AGREE_STEP), names.index("Size builds to this runner"))
        block = steps[AGREE_STEP]
        self.assertIn("        if: needs.decide.result == 'success' && needs.defer.outputs.deferred != 'true'\n", block)
        # The backstop: whatever routed the job, it builds only on a Mac.
        self.assertEqual(names.index(OFF_MAC_STEP), names.index(AGREE_STEP) + 1)
        self.assertIn("        if: runner.os != 'macOS' && steps.classify.outputs.unaffected != 'true' "
                      "&& steps.reuse.outputs.run_id == ''\n", steps[OFF_MAC_STEP])
        self.assertIn("exit 1", steps[OFF_MAC_STEP])
        script = block.split("        run: |\n", 1)[1]
        script = "\n".join(line[10:] for line in script.splitlines())
        env = {"DECIDED_UNAFFECTED": "", "DECIDED_REUSED": "", "UNAFFECTED": "", "REUSED": ""}
        cases = {
            "agree full": ({}, 0),
            "agree unaffected": ({"DECIDED_UNAFFECTED": "true", "UNAFFECTED": "true"}, 0),
            "agree reused": ({"DECIDED_REUSED": "7", "REUSED": "7"}, 0),
            "decide reused, job builds": ({"DECIDED_REUSED": "7"}, 1),
            "decide unaffected, job builds": ({"DECIDED_UNAFFECTED": "true"}, 1),
            # decide said build: the job is on its usual Mac, keeps its own
            # answer (a proof may have finished in between) and warns.
            "decide builds, job reuses": ({"REUSED": "7"}, 0),
            "decide builds, job skips": ({"UNAFFECTED": "true"}, 0),
            # Both still report: a newer proof of the same tree, or the other
            # kind of report. The job's own answer counts; it warns.
            "decide reused, job skips": ({"DECIDED_REUSED": "7", "UNAFFECTED": "true"}, 0),
            "decide skips, job reuses": ({"DECIDED_UNAFFECTED": "true", "REUSED": "7"}, 0),
            "different runs": ({"DECIDED_REUSED": "7", "REUSED": "8"}, 0),
            "decide both, job builds": ({"DECIDED_REUSED": "7", "DECIDED_UNAFFECTED": "true"}, 1),
        }
        for name, (values, expected) in cases.items():
            with self.subTest(case=name):
                result = subprocess.run(["bash", "-c", script], env={**os.environ, **env, **values},
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                differs = values.get("DECIDED_UNAFFECTED", "") != values.get("UNAFFECTED", "") or \
                    values.get("DECIDED_REUSED", "") != values.get("REUSED", "")
                if differs:
                    self.assertIn("::error::" if expected else "::warning::", result.stdout)


    def test_decide_reaches_the_answer_the_proof_job_reaches(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        jobs = workflow_jobs(gpu)
        decide = jobs["decide"]
        self.assertEqual([line for line in decide.splitlines() if line.startswith("    if:")],
                         [DECIDE_IF])
        self.assertIn("\n    continue-on-error: true\n", decide)
        # The job outlives its two step timeouts plus a full-history checkout.
        self.assertIn("\n    timeout-minutes: 15\n", decide)
        self.assertIn("\n    outputs:\n" + DECIDE_OUTPUTS + "\n    steps:\n", decide)
        # Read-only: no write permission, no credentials left in the checkout.
        self.assertNotIn("permissions:", decide)
        self.assertNotIn("write", decide)
        decide_steps = job_step_blocks(decide)
        proof_steps = job_step_blocks(jobs["gpu-macos-arm64"])
        self.assertEqual(list(decide_steps), [*DECIDE_STEPS, ORDER_STEP])
        for name in DECIDE_STEPS:
            with self.subTest(step=name):
                self.assertEqual(decide_steps[name], proof_steps[name])
        # A hung API read fails its step, not the job's timeout.
        for name in DECIDE_STEPS[1:]:
            self.assertIn("        timeout-minutes: 5\n", decide_steps[name], name)
        # Control: the comparison sees a one-character drift.
        drifted = gpu.replace("verdict=\"\"\n", "verdict=\"x\"\n", 1)
        self.assertNotEqual(job_step_blocks(workflow_jobs(drifted)["decide"])[DECIDE_STEPS[1]],
                            proof_steps[DECIDE_STEPS[1]])

    def test_the_queue_order_wait_runs_only_in_merge_groups_and_never_holds_the_proof(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        jobs = workflow_jobs(gpu)
        step = job_step_blocks(jobs["decide"])[ORDER_STEP]
        guards = [line for line in step.splitlines(keepends=True) if line.startswith("        if:")]
        # Merge groups only, and only for a proof that still needs a Mac.
        self.assertEqual(guards, [ORDER_IF])
        # It may fail or time out without touching decide's answer, inside
        # decide's own 15 minutes, and it reads only the workflow token.
        self.assertIn("        continue-on-error: true\n", step)
        self.assertIn("        timeout-minutes: 11\n", step)
        # The token reaches only main's copy of the script, never the candidate's,
        # and nothing in decide before it runs the candidate's code.
        self.assertEqual(decide_skeleton(gpu), DECIDE_SKELETON)
        self.assertEqual(inherited_problems(gpu), [])
        decide = gpu[gpu.index("\n  decide:\n"):gpu.index("\n  gpu-macos-arm64:\n")]
        tip = "tip=\"$(git rev-parse -q --verify 'refs/remotes/origin/main^{commit}')\""
        show = 'git show "$tip:scripts/order_queue_proofs.py" > "$trusted" 2>/dev/null; }; then'
        order_env = "          EVENT_BASE: ${{ github.event.merge_group.base_sha }}\n"
        drifts = {
            "tip from the group's parent": (tip, 'tip="$(git rev-parse "$GITHUB_SHA^1")"'),
            "tip from the event's base": (tip, 'tip="$EVENT_BASE"'),
            "no ancestry check": ('git merge-base --is-ancestor "$tip" "$GITHUB_SHA" &&', "true &&"),
            "extraction unchecked": (show, "true; }; then\n          " + show[:-12]),
            "run before extraction": ("          set -uo pipefail\n          trusted",
                                      '          set -uo pipefail\n          python3 -I "$trusted"\n          trusted'),
            "workspace copy": ('python3 -I "$trusted"', "python3 -I scripts/order_queue_proofs.py"),
            "unnamed leading step": ("    steps:\n", "    steps:\n      - run: ./x\n"),
            "duplicate-named step": ("      - name: Queue behind the entry ahead\n",
                                     "      - name: Queue behind the entry ahead\n        run: ./x\n\n"
                                     "      - name: Queue behind the entry ahead\n"),
            "rcfile shell": ("        timeout-minutes: 11\n        shell: bash\n",
                             "        timeout-minutes: 11\n        shell: bash --rcfile ./x {0}\n"),
            "BASH_ENV": (order_env, order_env + "          BASH_ENV: ./x\n"),
            "ENV in the reuse step": ("          EVENT_BEFORE:", "          ENV: ./x\n          EVENT_BEFORE:"),
            "working directory": (order_env, order_env + "        working-directory: ./x\n"),
            "job defaults": ("    steps:\n", "    defaults:\n      run:\n        shell: bash --rcfile ./x {0}\n    steps:\n"),
            "job container": ("    timeout-minutes: 15\n", "    timeout-minutes: 15\n    container: x\n"),
            "checkout ref": ("          fetch-depth: 0\n", "          fetch-depth: 0\n          ref: ${{ github.sha }}\n"),
            "checkout path": ("          fetch-depth: 0\n", "          fetch-depth: 0\n          path: x\n"),
            "checkout credentials": ("persist-credentials: false", "persist-credentials: true"),
            "a step after the wait": ("--max-wait 600\n", "--max-wait 600\n      - run: ./x\n"),
        }
        for name, (old, new) in drifts.items():
            with self.subTest(drift=name):
                # The last occurrence: the copied bodies above are folded away.
                at = decide.rindex(old)
                drifted = gpu.replace(decide, decide[:at] + new + decide[at + len(old):], 1)
                self.assertNotEqual(decide_skeleton(drifted), DECIDE_SKELETON)
        for name, (old, new) in {
                "workflow defaults": ("\njobs:\n", "\ndefaults:\n  run:\n    shell: bash --rcfile ./x {0}\njobs:\n"),
                "workflow BASH_ENV": ("\nenv:\n", "\nenv:\n  BASH_ENV: ./x\n")}.items():
            with self.subTest(drift=name):
                self.assertNotEqual(inherited_problems(gpu.replace(old, new, 1)), [])
        self.assertIn("--max-wait 600\n", step)
        self.assertNotIn(ORDER_STEP, jobs["gpu-macos-arm64"])
        # Control: an event-wide guard is caught.
        widened = gpu.replace(ORDER_IF, "        if: steps.reuse.outputs.run_id == ''\n", 1)
        self.assertNotEqual(
            [line for line in job_step_blocks(workflow_jobs(widened)["decide"])[ORDER_STEP]
             .splitlines(keepends=True) if line.startswith("        if:")], [ORDER_IF])

    def test_no_skippable_ancestor_can_skip_a_required_context(self) -> None:
        # GitHub skips every job below a skipped or failed one, through the
        # whole needs chain, unless the job names its own status check; a
        # skipped required check reads as passing. So a required context with
        # any ancestor that has its own `if:` must name a status check itself.
        def ancestors_and_guards(text: str) -> tuple[dict[str, set[str]], dict[str, str]]:
            jobs = workflow_jobs(text)
            needs, guards = {}, {}
            for job, body in jobs.items():
                found = re.search(r"(?m)^    needs: \[?([A-Za-z0-9_, -]+)\]?$", body)
                needs[job] = {name.strip() for name in found.group(1).split(",")} if found else set()
                guard = [line for line in body.splitlines() if line.startswith("    if:")]
                guards[job] = guard[0] if guard else ""
            closure = {}
            for job in jobs:
                seen, todo = set(), list(needs[job])
                while todo:
                    name = todo.pop()
                    if name not in seen:
                        seen.add(name)
                        todo.extend(needs.get(name, ()))
                closure[job] = seen
            return closure, guards

        def problems(text: str) -> list[str]:
            closure, guards = ancestors_and_guards(text)
            found = []
            for job in ("gpu-macos-arm64", "sterile-consumer"):
                if any(guards[ancestor] for ancestor in closure[job]) and not re.search(
                        r"\b(?:cancelled|always|success|failure)\(\)", guards[job]):
                    found.append(job)
            return found

        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        self.assertEqual(problems(gpu), [])
        closure, _ = ancestors_and_guards(gpu)
        self.assertEqual(closure["sterile-consumer"], {"gpu-macos-arm64", "decide", "defer"})
        # Control: the bare guard on either proof job is caught.
        self.assertEqual(problems(gpu.replace(STERILE_GUARD, GPU_GUARD)), ["sterile-consumer"])
        self.assertEqual(problems(gpu.replace(GPU_JOB_GUARD, GPU_GUARD)),
                         ["gpu-macos-arm64"])

    def test_sterile_consumer_takes_its_own_class_only_when_both_variables_are_set(self) -> None:
        gpu_expression = GPU_RUNS_ON[len("runs-on: ${{ fromJSON("):-len(") }}")]
        # Read from the workflow itself, not the pinned constant.
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        (line,) = [line.strip() for line in workflow_jobs(gpu)["sterile-consumer"].splitlines()
                   if line.strip().startswith("runs-on:")]
        sterile_expression = line[len("runs-on: ${{ fromJSON("):-len(") }}")]
        local = '["self-hosted","macOS","ARM64","vellum-build-macos"]'
        merge = '["self-hosted","macOS","ARM64","vellum-build-macos-merge-group"]'
        sterile = '["self-hosted","macOS","ARM64","vellum-sterile-consumer"]'
        reused = "needs.gpu-macos-arm64.outputs.reused_run"
        cheap = "needs.gpu-macos-arm64.outputs.cheap"
        for event in ("pull_request", "merge_group", "push", "workflow_dispatch"):
            for merge_value in ("", merge):
                base = {"event_name": event,
                        "vars.VELLUM_LOCAL_MACOS_MERGE_GROUP_RUNS_ON_JSON": merge_value}
                with self.subTest(event=event, merge=bool(merge_value)):
                    # Set with the local selector: every event's built journey
                    # takes the sterile class, and the proof keeps its own.
                    context = {**base, "vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local,
                               "vars.VELLUM_LOCAL_MACOS_STERILE_RUNS_ON_JSON": sterile}
                    self.assertEqual(evaluate_actions_expression(sterile_expression, context), sterile)
                    self.assertNotEqual(evaluate_actions_expression(gpu_expression, context), sterile)
                    # A notice-only journey stays on the hosted Linux runner.
                    for reported in ({reused: "43671219549"}, {cheap: "true"}):
                        self.assertEqual(evaluate_actions_expression(
                            sterile_expression, {**context, **reported}), '["ubuntu-24.04"]')
                    # Without the local selector (the fleet rollback, and the
                    # only state in which a fork pull request runs this job) it
                    # never reaches the fleet through the sterile class.
                    context = {**base, "vars.VELLUM_LOCAL_MACOS_STERILE_RUNS_ON_JSON": sterile}
                    self.assertEqual(evaluate_actions_expression(sterile_expression, context),
                                     evaluate_actions_expression(gpu_expression, context))
                    self.assertNotEqual(evaluate_actions_expression(sterile_expression, context), sterile)
                    # Unset: exactly the GPU selector, as before.
                    context = {**base, "vars.VELLUM_LOCAL_MACOS_RUNS_ON_JSON": local}
                    self.assertEqual(evaluate_actions_expression(sterile_expression, context),
                                     evaluate_actions_expression(gpu_expression, context))

    def test_intel_macos_is_a_standalone_qualification_dispatch(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        qualification = (WORKFLOWS / "gpu-macos-intel.yml").read_text(encoding="utf-8")
        self.assertRegex(qualification, r"(?m)^on:\n  workflow_dispatch:\n\npermissions:$")
        jobs = workflow_jobs(qualification)
        self.assertEqual(set(jobs), {"darwin-x64"})
        intel = jobs["darwin-x64"]
        for line in ("    runs-on: macos-15-intel", "    timeout-minutes: 60"):
            self.assertIn(line, intel.splitlines())
        self.assertNotIn("    continue-on-error:", intel)
        self.assertNotIn("    needs:", intel)
        self.assertNotIn("    if:", intel)
        for context in ("gpu-macos-arm64", "sterile-consumer"):
            self.assertNotIn(context, qualification)
            self.assertIn(context, workflow_jobs(gpu))
        self.assertNotIn("intel_build", gpu)
        steps = job_step_blocks(intel)
        self.assertIn("fetch-depth: 0", steps["Check out Vellum"])
        self.assertIn("test \"$(uname -m)\" = x86_64", steps["Verify the locked renderer archive"])
        build = steps["Build and check Intel binaries"]
        for argument in ("-DCMAKE_OSX_ARCHITECTURES=x86_64", "-DVELLUM_REQUIRE_GPU=ON",
                         "-DVELLUM_ENABLE_MIRROR=ON", "vellum-gpu", "vellum-mirror-view-core-image"):
            self.assertIn(argument, build)
        self.assertIn("vellum-framework-modifier-keys-test", build)
        self.assertIn("lipo -archs", build)
        checks = steps["Run Intel GPU and framework checks"]
        self.assertIn("vellum.provider-exports-in-tree", checks)
        self.assertIn("vellum.framework.modifier-keys", checks)

    def test_the_android_release_leg_produces_both_abi_artifacts(self) -> None:
        jobs = workflow_jobs((WORKFLOWS / "gpu-macos.yml").read_text())
        producer = jobs["sdk-android-release"]
        for line in ("    name: sdk-android-release", "    runs-on: ubuntu-24.04"):
            self.assertIn(line, producer.splitlines())
        for forbidden in ("    strategy:", "    environment:", "continue-on-error:", "secrets."):
            self.assertNotIn(forbidden, producer)
        self.assertIn("persist-credentials: false", producer)
        self.assertIn("ANDROID_NDK_VERSION: 30.0.14904198", producer)
        steps = job_step_blocks(producer)
        # A preview NDK reports Pkg.Revision with a suffix (30.0.14904198-beta1),
        # and only Pkg.BaseRevision equals the version sdkmanager installs.
        install = steps["Install the pinned NDK"]
        self.assertIn('grep -Fx "Pkg.BaseRevision = $ANDROID_NDK_VERSION"', install)
        build = steps["Build both Android SDKs"]
        for required in ("for abi in arm64-v8a x86_64", "--target", "--android-ndk",
                         "build_sdk_artifact.py", "compare_sdk_archives.py",
                         "scan_sdk_builder_paths.py", "build_sterile_acceptance_bundle.py",
                         'test -s "$second/$symbols"', 'shasum -a 256 "$archive" "$symbols" install.sh'):
            self.assertIn(required, build)
        installed = steps["Check both installed Android SDKs"]
        for required in ("for abi in arm64-v8a x86_64", "vellum-sterile-acceptance/validate_installed_sdk.py",
                         '--android-ndk "$ANDROID_HOME/ndk/$ANDROID_NDK_VERSION" --android-abi "$abi" \\\n',
                         "--view-audio-archive", "--require-gpu-claims"):
            self.assertIn(required, installed)
        self.assertNotIn("continue-on-error", installed)
        self.assertIn('--output "$RUNNER_TEMP/android-$abi-installed-validation.json"', installed)
        receipts = steps["Retain the installed Android check receipts"]
        for abi in ("arm64-v8a", "x86_64"):
            self.assertIn(f"${{{{ runner.temp }}}}/android-{abi}-installed-validation.json\n", receipts)
        self.assertIn("if-no-files-found: error", receipts)
        binding = steps["Bind renderer evidence to the Android build"]
        self.assertIn("len(jobs) != 1", binding)
        self.assertIn('"source_run_attempt"', binding)
        for abi in ("arm64-v8a", "x86_64"):
            upload = steps[f"Retain the Android {abi} SDK"]
            self.assertIn(f"name: vellum-gpu-android-{abi}-evidence-attempt-${{{{ github.run_attempt }}}}\n", upload)
            self.assertIn(f"path: ${{{{ runner.temp }}}}/sdk-android-{abi}/*", upload)
            self.assertIn("if-no-files-found: error", upload)
            self.assertIn("retention-days: 90", upload)

    def test_every_release_leg_also_runs_nightly_and_on_request(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text()
        jobs = workflow_jobs(gpu)
        legs = [name for name in jobs if name.startswith("sdk-")]
        self.assertEqual(legs, ["sdk-intel-release", "sdk-ios-device-release", "sdk-ios-simulator-release",
                                "sdk-android-release"])
        for name in legs:
            with self.subTest(leg=name):
                self.assertIn(
                    "    if: >-\n      (github.event_name == 'push' &&\n"
                    "      (startsWith(github.ref, 'refs/tags/v') || startsWith(github.ref, 'refs/tags/dry-run/v'))) ||\n"
                    "      github.event_name == 'schedule' || inputs.release_legs\n", jobs[name])
                # A request can name any branch, so a leg holds no secret and only a hosted runner.
                self.assertNotIn("secrets.", jobs[name])
                self.assertNotIn("    environment:", jobs[name])
                self.assertIn(f"    {GPU_HOSTED_JOBS[name]}\n", jobs[name])
        self.assertIn("      release_legs:\n", gpu)
        self.assertIn("        type: boolean\n        default: false\n", gpu)
        # The four-hourly proof dispatches this workflow too, and must not pay for the legs.
        self.assertNotIn("release_legs", (ROOT / "scripts/gpu_proof_periodic.py").read_text())

    def test_each_attempt_of_the_gpu_proof_keeps_its_own_release_artifact(self) -> None:
        jobs = workflow_jobs((WORKFLOWS / "gpu-macos.yml").read_text())
        name = "vellum-gpu-macos-arm64-evidence-attempt-${{ github.run_attempt }}"
        build, sterile = jobs["gpu-macos-arm64"], jobs["sterile-consumer"]
        self.assertEqual(build.count(f"\n          name: {name}\n"), 2)
        self.assertIn(f"\n      evidence_artifact: {name}\n", build.split("\n    steps:\n", 1)[0])
        # A rerun of this job alone runs in a newer attempt than the build it reads.
        self.assertIn("\n          name: ${{ needs.gpu-macos-arm64.outputs.evidence_artifact }}\n", sterile)
        self.assertRegex(sterile, r"(?m)^    needs: (gpu-macos-arm64$|\[.*\bgpu-macos-arm64\b)")
        self.assertNotIn("macos-arm64-evidence", sterile)

    def test_sterile_consumer_retry_can_upload_after_a_failed_attempt(self) -> None:
        workflow = load_workflow_strict((WORKFLOWS / "gpu-macos.yml").read_text())
        steps = {step["name"]: step for step in workflow["jobs"]["sterile-consumer"]["steps"]
                 if "name" in step}
        download = steps["Download only the release-shaped inputs"]
        self.assertEqual(download["with"]["name"], "${{ needs.gpu-macos-arm64.outputs.evidence_artifact }}")
        upload = steps["Retain the source-free journey evidence"]
        self.assertIn("always()", upload["if"])
        self.assertIn("sdk-installed-validation.stdout.json", upload["with"]["path"])
        self.assertFalse(upload["with"].get("overwrite", False))
        artifacts = {}
        for attempt, status in [(1, "failure"), (2, "success")]:
            name = upload["with"]["name"].replace("${{ github.run_attempt }}", str(attempt))
            self.assertNotIn(name, artifacts, "upload-artifact rejects a duplicate within the run")
            artifacts[name] = status
        self.assertEqual(artifacts, {
            "vellum-sterile-consumer-evidence-attempt-1": "failure",
            "vellum-sterile-consumer-evidence-attempt-2": "success",
        })

    def test_a_retry_can_upload_every_required_gpu_artifact(self) -> None:
        """A retry finds the earlier attempt's artifacts: it needs another name, or it must replace them."""
        jobs = load_workflow_strict((WORKFLOWS / "gpu-macos.yml").read_text())["jobs"]
        kept = {}
        for attempt in ("1", "2"):
            for job, body in jobs.items():
                for step in body.get("steps", []):
                    if not str(step.get("uses")).startswith("actions/upload-artifact@") or step.get("continue-on-error"):
                        continue
                    if "failure()" in step.get("if", ""):
                        continue  # Diagnostics of a job that has already failed.
                    name = step["with"]["name"].replace("${{ github.run_attempt }}", attempt)
                    if not step["with"].get("overwrite"):
                        self.assertNotIn(name, kept, f"{job}: a retry of {step['name']!r} cannot upload")
                    kept[name] = attempt
        # Their readers look these up by one name, so the retry's receipt has to be the only one.
        for name in ("vellum-parity-proof-execution", "vellum-gpu-proof-tree", "vellum-gpu-classifier-skip"):
            self.assertEqual(kept[name], "2")

    def test_linux_release_validation_cannot_fall_through_to_the_mac_runner(self) -> None:
        name = "sdk-release.yml"
        workflow = (WORKFLOWS / name).read_text()
        self.assertEqual(intel_runner_scope_errors({name: workflow}), [])
        for platform, runner in (("linux-x64", "ubuntu-24.04"), ("linux-arm64", "ubuntu-24.04-arm")):
            with self.subTest(platform=platform):
                clause = f"""matrix.platform == '{platform}' && '["{runner}"]' || """
                self.assertIn(clause, workflow)
                self.assertTrue(intel_runner_scope_errors({name: workflow.replace(clause, "", 1)}))

    @mock.patch.dict(os.environ, GITHUB_WORKSPACE=str(ROOT))
    def test_release_selects_intel_from_the_tagged_source(self) -> None:
        from test_release_dry_run import add_desktop_policy, matrix as release_matrix
        finalizer = (WORKFLOWS / "sdk-release.yml").read_text()
        selector = run_block(finalizer, "Select release platforms")
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text()
        producer = workflow_jobs(gpu)["sdk-intel-release"]
        self.assertIn("github.event_name == 'push'", producer)
        for ref in ("refs/tags/v", "refs/tags/dry-run/v"):
            self.assertIn(f"startsWith(github.ref, '{ref}')", producer)
        self.assertIn("runs-on: macos-15-intel", producer)
        # The selector knows the job by this name; without it, only a 60-minute
        # timeout identifies it, and the job's four builds need longer.
        self.assertIn("    name: sdk-intel-release", producer.splitlines())
        self.assertIn("    timeout-minutes: 180", producer.splitlines())
        self.assertIn("name: vellum-gpu-macos-intel-evidence-attempt-${{ github.run_attempt }}\n", producer)
        self.assertIn("compare_sdk_archives.py", producer)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)

            def git(*args):
                return subprocess.check_output(
                    ["git", "-c", "user.name=Vellum", "-c", "user.email=fixture@example.test",
                     "-C", str(root), *args], text=True).strip()

            workflow = root / ".github/workflows/gpu-macos.yml"
            workflow.parent.mkdir(parents=True)
            boundary = "ba6155af35c659356d557b55a5def33d598f64b6"
            git("fetch", "-q", str(ROOT), boundary, release_matrix.DESKTOP_HISTORICAL_TIP)
            workflow.write_text(gpu.replace("  sdk-intel-release:\n" + producer, ""))
            output = root / "output"
            output.write_text("")
            subprocess.run(["bash", "-c", selector], cwd=root, check=True,
                           env={**os.environ, "SOURCE_COMMIT": boundary, "GITHUB_OUTPUT": str(output)})
            outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
            self.assertEqual(outputs["legacy-only"], "true")
            self.assertEqual([leg["platform"] for leg in json.loads(outputs["matrix"])["include"]],
                             ["darwin-arm64"])
            workflow.write_text(gpu)
            add_desktop_policy(root)
            git("add", ".github")
            git("commit", "-q", "-m", "Intel release")
            new = git("rev-parse", "HEAD")

            output.write_text("")
            subprocess.run(["bash", "-c", selector], cwd=root, check=True,
                           env={**os.environ, "SOURCE_COMMIT": new, "GITHUB_OUTPUT": str(output)})
            outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
            self.assertEqual(outputs["legacy-only"], "false")
            self.assertEqual(json.loads(outputs["matrix"]),
                             {"include": [
                                 {"platform": "darwin-arm64", "source_artifact": "vellum-gpu-macos-arm64-evidence"},
                                 {"platform": "darwin-x64", "source_artifact": "vellum-gpu-macos-intel-evidence"},
                                 {"platform": "android-arm64-v8a", "source_artifact": "vellum-gpu-android-arm64-v8a-evidence"},
                                 {"platform": "android-x86_64", "source_artifact": "vellum-gpu-android-x86_64-evidence"},
                                 {"platform": "ios-device-arm64", "source_artifact": "vellum-gpu-ios-device-arm64-evidence"},
                                 {"platform": "ios-simulator-arm64", "source_artifact": "vellum-gpu-ios-simulator-arm64-evidence"},
                             ]})
            jobs = workflow_jobs(gpu)
            for half in ("sdk-ios-device-release", "sdk-ios-simulator-release"):
                body = jobs[half].rstrip()
                block = f"  {half}:\n{body}\n"
                for replacement, error in (("", "iOS release jobs must be declared together"),
                                           (f"  {half}: null\n", "iOS release job declaration is unreadable")):
                    with self.subTest(leg=half, replacement=replacement):
                        workflow.write_text(gpu.replace(block, replacement))
                        git("add", ".github")
                        git("commit", "-q", "-m", f"Invalid iOS producer {half}")
                        output.write_text("")
                        result = subprocess.run(["bash", "-c", selector], cwd=root, capture_output=True, text=True,
                                                env={**os.environ, "SOURCE_COMMIT": git("rev-parse", "HEAD"),
                                                     "GITHUB_OUTPUT": str(output)})
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(error, result.stderr)
                        self.assertEqual(output.read_text(), "")
            for runner in ("ubuntu-24.04", "ubuntu-latest", "ubuntu-26.04"):
                with self.subTest(android_runner=runner):
                    android = jobs["sdk-android-release"]
                    self.assertEqual(android.count("    runs-on: ubuntu-24.04\n"), 1)
                    workflow.write_text(gpu.replace(
                        android, android.replace("    runs-on: ubuntu-24.04\n", f"    runs-on: {runner}\n")))
                    git("add", ".github")
                    git("commit", "-q", "-m", f"Android release on {runner}")
                    output.write_text("")
                    result = subprocess.run(
                        ["bash", "-c", selector], cwd=root, capture_output=True, text=True,
                        env={**os.environ, "SOURCE_COMMIT": git("rev-parse", "HEAD"),
                             "GITHUB_OUTPUT": str(output), "GITHUB_WORKSPACE": str(ROOT)})
                    if runner == "ubuntu-26.04":
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(output.read_text(), "")
                        continue
                    self.assertEqual(result.returncode, 0, result.stderr)
                    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
                    self.assertEqual([leg["platform"] for leg in json.loads(outputs["matrix"])["include"]],
                                     ["darwin-arm64", "darwin-x64", "android-arm64-v8a", "android-x86_64",
                                      "ios-device-arm64", "ios-simulator-arm64"])
            workflow.write_text(gpu.replace("  sdk-intel-release:\n" + producer, ""))
            git("add", ".github")
            git("commit", "-q", "-m", "Intel job removed")
            missing_intel = git("rev-parse", "HEAD")
            output.write_text("")
            result = subprocess.run(["bash", "-c", selector], cwd=root, capture_output=True, text=True,
                                    env={**os.environ, "SOURCE_COMMIT": missing_intel, "GITHUB_OUTPUT": str(output)})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("outside the pinned legacy history", result.stderr)
            self.assertEqual(output.read_text(), "")
            output.write_text("")
            result = subprocess.run(["bash", "-c", selector], cwd=root, capture_output=True,
                                    env={**os.environ, "SOURCE_COMMIT": "0" * 40, "GITHUB_OUTPUT": str(output)})
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output.read_text(), "")

    def test_intel_gpu_build_checks_both_default_link_consumers(self) -> None:
        qualification = (WORKFLOWS / "gpu-macos-intel.yml").read_text(encoding="utf-8")
        steps = job_step_blocks(workflow_jobs(qualification)["darwin-x64"])
        build = steps["Build and check Intel binaries"]
        self.assertIn("-DVELLUM_BUILD_TESTS=ON", build)
        self.assertIn("vellum-framework-modifier-keys-test", build)
        checks = steps["Run Intel GPU and framework checks"]
        for check in ("vellum.dawn-provider-bootstrap", "vellum.dawn-provider-topology",
                      "vellum.legacy-config-caller", "vellum.provider-exports-in-tree",
                      "vellum.framework.modifier-keys"):
            self.assertIn(check, checks)
        root = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
        for target in ("vellum-dawn-provider-topology-test", "vellum-legacy-config-caller-test"):
            with self.subTest(target=target):
                self.assertRegex(build, rf"--target[^;]+\b{target}\b")
                self.assertIn(f"build-intel/{target}", build)
                self.assertRegex(root, rf"target_link_libraries\({target} PRIVATE\s+Vellum::Gpu")
                properties = re.search(rf"set_target_properties\({target} PROPERTIES([^)]*)\)", root)
                self.assertIsNotNone(properties)
                self.assertNotIn("OSX_ARCHITECTURES", properties[1])

    def test_rmlui_vellum_renderer_test_inherits_the_selected_architecture(self) -> None:
        cmake = (ROOT / "rmlui/tests/CMakeLists.txt").read_text(encoding="utf-8")
        target = "vellum-rmlui-vellum-renderer-test"
        self.assertRegex(cmake, rf"vellum_rmlui_add_test\({target}\s")
        properties = re.findall(rf"set_target_properties\({target}\s+PROPERTIES([^)]*)\)", cmake)
        for block in properties:
            self.assertNotIn("OSX_ARCHITECTURES", block.split())

    def test_provider_audits_use_per_slice_maps_for_an_intel_build(self) -> None:
        root = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
        guard = "        if(APPLE)\n            set(_vellum_provider_map_args)"
        self.assertIn(guard, root)
        self.assertIn("set(_vellum_provider_map_args)", root)
        self.assertIn("foreach(_map IN LISTS VELLUM_PROVIDER_LINK_MAPS)", root)
        self.assertIn('"--provider-map=${_map}"', root)
        # The effective architecture falls back to the compiler's default, and
        # the design pipeline builds for it: the Intel universal leg carries these tools.
        self.assertRegex(root, r'if\(NOT VELLUM_TARGET_ARCHITECTURE\)\s+set\(VELLUM_TARGET_ARCHITECTURE "\$\{CMAKE_SYSTEM_PROCESSOR\}"\)')
        for path in ("CMakeLists.txt", "design_debug/CMakeLists.txt"):
            pipeline = (ROOT / "authoring/design_pipeline" / path).read_text(encoding="utf-8")
            pins = re.findall(r"OSX_ARCHITECTURES\s+(\S+)", pipeline)
            self.assertEqual(set(pins), {"${VELLUM_TARGET_ARCHITECTURE}"}, path)
        block = root[root.index(guard):]
        provider_block = block[:block.index("\n        add_executable(vellum-legacy-config-caller-test")]
        for name in ("vellum.provider-exports-in-tree", "vellum.provider-public-api",
                     "vellum.provider-dead-strip"):
            with self.subTest(name):
                self.assertIn(f"add_test(NAME {name}", provider_block)
        reverted = root.replace(
            guard,
            '        if(APPLE AND NOT VELLUM_TARGET_ARCHITECTURE STREQUAL "x86_64")\n'
            "            set(_vellum_provider_map_args)",
            1,
        )
        self.assertNotIn(guard, reverted)

    def test_provider_public_api_never_shares_ctest_with_the_other_heavy_installer(self) -> None:
        # vellum.provider-public-api timed out at 900 s on slow m5 runners, twice
        # beside vellum.install-consumer-nested-libdir, which slowed from about
        # 300 s to 860-930 s in the same runs. The two take one lock so ctest never
        # runs them together, and the timeout leaves headroom over the slowest
        # observed solo pass (833 s).
        root = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")

        def properties(name: str) -> dict[str, str]:
            found: dict[str, str] = {}
            for block in re.findall(rf"set_tests_properties\({re.escape(name)}\s+PROPERTIES([^)]*)\)", root):
                tokens = block.split()
                found.update(zip(tokens[0::2], tokens[1::2]))
            return found

        api = properties("vellum.provider-public-api")
        nested = properties("vellum.install-consumer-nested-libdir")
        self.assertGreaterEqual(int(api["TIMEOUT"]), 1800)
        self.assertEqual(api["RESOURCE_LOCK"], "vellum-install-heavy")
        self.assertEqual(nested["RESOURCE_LOCK"], "vellum-install-heavy")
        # ctest_split_safe refuses a lock used on both sides of the gpu / other
        # split, so every holder must be in the pr-fast or slow selection.
        classes = json.loads((ROOT / "scripts/ctest_classes.json").read_text(encoding="utf-8"))["classes"]
        for name in ("vellum.provider-public-api", "vellum.install-consumer-nested-libdir"):
            with self.subTest(name):
                self.assertTrue(any(name in classes[c] for c in ("pr-fast", "slow")))
                self.assertNotIn(name, classes["gpu"])

    def test_destroyed_group_cancellation_cannot_skip_or_satisfy_a_proof(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        jobs = workflow_jobs(gpu)
        self.assertEqual(sorted(jobs), ["cancel-destroyed-groups", "decide", "defer", "gpu-input-key-lookup",
                                        "gpu-macos-arm64", "gpu-package-offslot", "sdk-android-release", "sdk-intel-release",
                                        "sdk-ios-device-release", "sdk-ios-simulator-release", "sterile-consumer"])
        # A job skipped because a job it needs failed reports a passing required
        # check, so neither proof job may depend on the helper. The proof job
        # needs only decide and defer, and runs whatever they concluded.
        needs = {job: [line.strip() for line in body.splitlines() if line.startswith("    needs:")]
                 for job, body in jobs.items()}
        self.assertEqual(needs["gpu-macos-arm64"], ["needs: [decide, defer]"])
        self.assertEqual(needs["sterile-consumer"], ["needs: gpu-macos-arm64"])
        self.assertEqual(needs["decide"], [])
        self.assertEqual([line for line in jobs["gpu-macos-arm64"].splitlines()
                          if line.startswith("    if:")], [GPU_JOB_GUARD])
        for job in ("gpu-macos-arm64", "sterile-consumer"):
            self.assertNotIn("cancel-destroyed-groups", jobs[job], job)
        # The shadow receipt lookup comes after the proof, and no job waits on it
        # (the needs of both proof jobs are pinned above).
        self.assertEqual(needs["gpu-input-key-lookup"], ["needs: gpu-macos-arm64"])
        self.assertFalse(any("gpu-input-key-lookup" in line for lines in needs.values() for line in lines))
        helper = jobs["cancel-destroyed-groups"]
        self.assertEqual([line for line in helper.splitlines() if line.startswith("    if:")],
                         ["    if: github.event_name == 'merge_group' || "
                          "(github.event_name == 'push' && github.ref == 'refs/heads/main')"])
        self.assertIn("    permissions:\n      actions: write\n      contents: read\n    steps:", helper)
        self.assertEqual(gpu.count("actions: write"), 1)
        self.assertIn("python3 -I scripts/cancel_destroyed_queue_proofs.py", helper)
        self.assertIn('--ref "$GITHUB_REF"', helper)
        self.assertIn('--run-id "$GITHUB_RUN_ID"', helper)
        # The merged-entry cancellation runs only on the push to main, passes
        # the pushed commit, and the destroyed-group one stays merge_group only.
        self.assertIn("python3 -I scripts/cancel_merged_queue_proofs.py", helper)
        self.assertIn('--sha "$GITHUB_SHA"', helper)
        self.assertEqual(helper.count("        if: github.event_name == 'merge_group'\n"), 1)
        self.assertEqual(helper.count("        if: github.event_name == 'push'\n"), 1)
        self.assertIn("persist-credentials: false", helper)
        self.assertTrue((ROOT / "scripts" / "cancel_destroyed_queue_proofs.py").is_file())
        self.assertTrue((ROOT / "scripts" / "cancel_merged_queue_proofs.py").is_file())

    def test_archive_proofs_run_uncached_and_only_reviewed_configures_use_ccache(self) -> None:
        files = workflow_and_action_texts()
        self.assertEqual(ccache_policy_problems(files), [])
        gpu_path = ".github/workflows/gpu-macos.yml"
        gpu = files[gpu_path]
        # Every archive or reproducibility build is found, so none can be missed.
        steps, _ = workflow_items(gpu)
        proofs = [step["name"] for step in steps if runs_archive_proof(step)]
        self.assertEqual(proofs, [
            "Prove the installed SDK artifact is reproducible",
            "Prove and install the gpu-runtime package for mirror consumers",
            "Prove the RmlUi SDK archive is reproducible and consumable",
            "Build matching universal application payload",
            "Build the Intel SDK twice and compare the archives",
            "Build the device SDK release artifact",
            "Build the simulator SDK release artifact",
            "Build both Android SDKs",
        ])
        disable = '          CCACHE_DISABLE: "1"\n'
        launcher = '            ${VELLUM_CCACHE_LAUNCHER:+"-DCMAKE_CXX_COMPILER_LAUNCHER=$VELLUM_CCACHE_LAUNCHER"} \\\n'
        rmlui = "      - name: Prove the RmlUi SDK archive is reproducible and consumable\n"
        mutations = {
            "dropped": gpu.replace(disable, "", 1),
            "commented": gpu.replace(disable, '          # CCACHE_DISABLE: "1"\n', 1),
            "zero": gpu.replace(disable, '          CCACHE_DISABLE: "0"\n', 1),
            "moved to run text": gpu.replace(
                disable, "", 1).replace(
                "          for build in first second; do\n            python3 scripts/build_gpu_runtime_artifact.py",
                "          CCACHE_DISABLE=1\n          for build in first second; do\n"
                "            python3 scripts/build_gpu_runtime_artifact.py", 1),
            "launcher in an archive proof": gpu.replace(
                "            python3 scripts/build_rmlui_sdk_artifact.py \\\n",
                "            CMAKE_CXX_COMPILER_LAUNCHER=ccache python3 scripts/build_rmlui_sdk_artifact.py \\\n", 1),
            "launcher through the environment": gpu.replace(
                'echo "VELLUM_CCACHE_LAUNCHER=$launcher" >> "$GITHUB_ENV"',
                'echo "VELLUM_CCACHE_LAUNCHER=$launcher" >> "$GITHUB_ENV"\n'
                '            echo "CMAKE_CXX_COMPILER_LAUNCHER=$launcher" >> "$GITHUB_ENV"', 1),
            "unconditional launcher": gpu.replace(
                launcher, '            -DCMAKE_CXX_COMPILER_LAUNCHER=ccache \\\n', 1),
            "language dropped": gpu.replace(launcher, "", 1),
            "gate without read-only": gpu.replace(
                '*"/.tartci-ccache/shared|read-only "*) true ;;', '*"/.tartci-ccache/shared"*) true ;;', 1),
            "gate without remote-only": gpu.replace('[ "${CCACHE_REMOTE_ONLY:-}" = true ] &&\n', "", 1),
            "gate for every event": gpu.replace(
                "pull_request:*|merge_group:*|push:refs/heads/main)", "*)", 1),
            "new uncached archive proof": gpu.replace(
                rmlui, "      - name: Rebuild the SDK\n        run: |\n"
                "          python3 scripts/build_sdk_artifact.py --output-dir x\n\n" + rmlui, 1),
        }
        for name, mutated in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual(mutated, gpu)
                self.assertNotEqual(ccache_policy_problems({**files, gpu_path: mutated}), [])

    def test_ccache_gate_attaches_only_to_a_read_only_tartci_layer(self) -> None:
        if not shutil.which("bash"):
            self.skipTest("bash is required")
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        script = script_span(run_block(gpu, CCACHE_GATE_STEP), 'launcher=""', 'echo "Compiling without ccache"')
        script = script + "fi\n"
        attached = ("file:/Users/admin/.tartci-ccache/shared|read-only "
                    "file:/Users/admin/.tartci-ccache/job/remote")
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary) / "bin"
            tools.mkdir()
            fake = tools / "ccache"
            fake.write_text("#!/bin/sh\necho 'ccache version 4.11'\n", encoding="utf-8")
            fake.chmod(0o755)
            bare = Path(temporary) / "bare"
            bare.mkdir()

            def run(event: str, ref: str, *, storage: str = attached, remote_only: str = "true",
                    with_ccache: bool = True) -> str:
                env_file = Path(temporary) / "github_env"
                env_file.write_text("", encoding="utf-8")
                env = {"PATH": f"{tools if with_ccache else bare}:/usr/bin:/bin",
                       "GITHUB_ENV": str(env_file), "GITHUB_EVENT_NAME": event,
                       "GITHUB_REF": ref, "CCACHE_REMOTE_STORAGE": storage,
                       "CCACHE_REMOTE_ONLY": remote_only}
                subprocess.run(["bash", "-euo", "pipefail", "-c", script], env=env, check=True,
                               capture_output=True, text=True)
                return env_file.read_text(encoding="utf-8")

            on = f"VELLUM_CCACHE_LAUNCHER={fake}\nCCACHE_COMPILERCHECK=content\n"
            self.assertEqual(run("pull_request", "refs/pull/5/merge"), on)
            self.assertEqual(run("merge_group", "refs/heads/gh-readonly-queue/main/pr-5-abc"), on)
            self.assertEqual(run("push", "refs/heads/main"), on)
            for case in (
                {"event": "push", "ref": "refs/tags/v1.2.3"},
                {"event": "push", "ref": "refs/heads/feature"},
                {"event": "schedule", "ref": "refs/heads/main"},
                {"event": "workflow_dispatch", "ref": "refs/heads/main"},
                {"event": "pull_request", "ref": "refs/pull/5/merge", "with_ccache": False},
                {"event": "pull_request", "ref": "refs/pull/5/merge", "remote_only": ""},
                {"event": "pull_request", "ref": "refs/pull/5/merge", "storage": ""},
                # A writable shared store (no read-only attribute) is never used.
                {"event": "pull_request", "ref": "refs/pull/5/merge",
                 "storage": "file:/Users/admin/.tartci-ccache/shared file:/x"},
            ):
                with self.subTest(**case):
                    self.assertEqual(run(case.pop("event"), case.pop("ref"), **case), "")

    def test_gpu_local_runner_policy_rejects_guard_mutations(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        assert_gpu_local_runner_policy(gpu)
        mutations = {
            "truthy": gpu.replace(STERILE_GUARD, STERILE_GUARD[:-len(") }}")] + " || true) }}"),
            "truthy proof job": gpu.replace(GPU_JOB_GUARD, GPU_JOB_GUARD[:-len(") }}")] + " || true) }}"),
            "missing event clause": gpu.replace(
                "github.event_name != 'pull_request' || ", "", 2
            ),
            "commented guard": gpu.replace(STERILE_GUARD, "    # " + STERILE_GUARD.lstrip()),
            "commented proof job guard": gpu.replace(GPU_JOB_GUARD, "    # " + GPU_JOB_GUARD.lstrip()),
            # Without !cancelled() a failed decide skips the required context.
            "skippable proof job": gpu.replace(GPU_JOB_GUARD, GPU_GUARD),
            # Without its own status check a skipped decide skips it.
            "skippable sterile job": gpu.replace(STERILE_GUARD, GPU_GUARD),
            "sterile after a failed proof": gpu.replace(
                STERILE_GUARD, STERILE_GUARD.replace(" && needs.gpu-macos-arm64.result == 'success'", "")),
        }
        for name, mutated in mutations.items():
            self.assertNotEqual(mutated, gpu, name)
        for name, mutated in mutations.items():
            with self.subTest(mutation=name):
                with self.assertRaises(AssertionError):
                    assert_gpu_local_runner_policy(mutated)

    def test_external_actions_are_pinned_to_reviewed_node24_releases(self) -> None:
        for path in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]):
            for line_number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1
            ):
                # `statuses: write` contains "uses:" too; only a step key counts.
                if not re.match(r"^\s*-?\s*uses:", line) or "uses: ./" in line:
                    continue
                match = ACTION_USE.match(line)
                self.assertIsNotNone(
                    match,
                    f"{path.name}:{line_number}: external action must use a full commit SHA",
                )
                action, pin = match.groups()
                self.assertIn(
                    action,
                    NODE24_ACTION_PINS,
                    f"{path.name}:{line_number}: review the action runtime before allowing it",
                )
                self.assertEqual(
                    pin,
                    NODE24_ACTION_PINS[action],
                    f"{path.name}:{line_number}: action pin is not the reviewed Node.js 24 release",
                )

    def test_required_check_workflows_also_run_on_merge_group(self) -> None:
        # A merge queue only admits an entry whose required checks reported on
        # the queue's synthetic merge commit. A required-context workflow with
        # no merge_group trigger never reports there, and the queue ejects the
        # entry after its check timeout instead of merging it.
        required = {
            "gpu-macos.yml",
            "product-quality.yml",
            "provenance.yml",
            "readme-quick-start.yml",
            "release-policy.yml",
        }
        # A required context posted from the default branch's copy is started
        # on the queue by a permission-less trigger workflow; neither runs on
        # pull_request, which would run the pull request's own copy.
        # framework-trusted-verify.yml posts its context as a commit status
        # from the base's copy, on pull_request_target and merge_group.
        required_from_base = {"release-path-review-trigger.yml", "framework-trusted-verify.yml"}
        # review-verdict is judged at the pull request's head by
        # review-verdict.yml (pull_request_target); in the queue a separate
        # merge_group-only workflow reports it, so neither can shadow the other.
        queue_only = {"review-verdict-merge-group.yml"}
        for path in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]):
            text = path.read_text(encoding="utf-8")
            _, marker, triggers = text.partition("\non:\n")
            self.assertTrue(marker or text.startswith("on:\n"), path.name)
            triggers = triggers.split("\npermissions:", 1)[0].split("\nconcurrency:", 1)[0]
            declares = re.search(r"^  merge_group:\s*$", triggers, re.M) is not None
            with self.subTest(workflow=path.name):
                if path.name in required:
                    self.assertTrue(declares, f"{path.name} lacks a merge_group trigger")
                    self.assertIsNotNone(
                        re.search(r"^  pull_request:\s*$", triggers, re.M), path.name
                    )
                elif path.name in required_from_base:
                    self.assertTrue(declares, f"{path.name} lacks a merge_group trigger")
                    self.assertIsNone(re.search(r"^  pull_request:\s*$", triggers, re.M), path.name)
                elif path.name in queue_only:
                    self.assertTrue(declares, f"{path.name} lacks a merge_group trigger")
                    self.assertIsNone(re.search(r"^  pull_request:\s*$", triggers, re.M), path.name)
                else:
                    self.assertFalse(declares, f"{path.name} must not run on merge_group")

    def test_pull_request_and_queue_runs_pin_every_pulp_checkout(self) -> None:
        # A required check that reads Pulp at a live branch can change verdict
        # between a pull request's check and its merge-queue check with no
        # change to the Vellum tree, and two queue entries built from the same
        # Vellum state can disagree. Every Pulp checkout a pull_request or
        # merge_group run can reach must therefore resolve its ref from
        # evidence committed in this repository.
        seen = 0
        non_exempt = 0
        verified_count = 0
        seen_verified: set[tuple[str, str]] = set()
        for path in sorted(WORKFLOWS.glob("*.yml")):
            text = path.read_text(encoding="utf-8")
            if not queue_gated(text):
                continue
            text = without_second_tries(text)
            for checkout in pulp_checkouts(text):
                seen += 1
                with self.subTest(workflow=path.name, checkout=checkout["path"]):
                    key = (path.name, checkout["path"])
                    if key in VERIFIED_POST_CHECKOUT_PINS:
                        if checkout["path"] == ".exact-boundary-pulp":
                            assert_exact_boundary_pulp_pin(text)
                        else:
                            assert_mirror_pulp_pin(text)
                        verified_count += 1
                        seen_verified.add(key)
                        continue
                    non_exempt += 1
                    expression = STEP_OUTPUT_REF.match(checkout["ref"])
                    self.assertIsNotNone(
                        expression,
                        f"{checkout['name']!r} reads {PULP_REPOSITORY} at "
                        f"{checkout['ref']!r}; pin it to a step output derived "
                        "from committed evidence",
                    )
                    assert expression is not None
                    body = step_body(text, expression.group(1))
                    self.assertIsNotNone(body, f"missing step id {expression.group(1)}")
                    assert body is not None
                    self.assertTrue(
                        any(source in body for source in COMMITTED_PIN_SOURCES),
                        f"step {expression.group(1)} does not derive its output "
                        "from committed evidence",
                    )
                    if "main" in re.sub(r"#.*", "", body):
                        # The live branch name may only be the fallback of an
                        # event guard that pins pull_request and merge_group.
                        self.assertIn(LIVE_BRANCH_GUARD, body)
                        guarded, _, fallback = body.partition(LIVE_BRANCH_GUARD)
                        self.assertNotIn('"main"', re.sub(r"#.*", "", guarded))
                        self.assertIn('ref = "main"', fallback)
                    # The pin must exist whenever the checkout runs.
                    condition = re.search(r"^ +if: (.+)$", body, re.M)
                    self.assertEqual(
                        condition.group(1) if condition else "", checkout["if"]
                    )
        # Control: the rule must have examined the checkouts it protects.
        self.assertGreaterEqual(seen, 3)
        self.assertEqual(non_exempt, seen - verified_count)
        self.assertEqual(seen_verified, VERIFIED_POST_CHECKOUT_PINS)

    def test_every_pulp_reach_is_a_reviewed_form(self) -> None:
        # A Pulp read that bypasses actions/checkout is invisible to the
        # checkout rule above. Every step naming Pulp, in any form, is
        # therefore classified, and the only raw fetch is the canonical one.
        reaching = 0
        for path in sorted(WORKFLOWS.glob("*.yml")):
            text = path.read_text(encoding="utf-8")
            if not queue_gated(text):
                continue
            problems, count = pulp_reach_problems(path.name, text)
            reaching += count
            with self.subTest(workflow=path.name):
                self.assertEqual(problems, [])
        # Local composite actions run inside whichever job uses them.
        for path in sorted((ROOT / ".github" / "actions").glob("**/action.y*ml")):
            problems, count = pulp_reach_problems(path.name, path.read_text(encoding="utf-8"))
            reaching += count
            with self.subTest(action=str(path.relative_to(ROOT))):
                self.assertEqual(problems, [])
        # Control: provenance.yml alone has five Pulp checkouts, the pinned
        # fetch and the API-only reader.
        self.assertGreaterEqual(reaching, 7)
        workflow = (WORKFLOWS / "provenance.yml").read_text(encoding="utf-8")
        self.assertIn(PINNED_PULP_FETCH + "\n", workflow)
        self.assertEqual(workflow.count(PINNED_PULP_GIT_DIR_USE), 1)

    # Jobs of the queue's workflows without a time limit, and why.
    NO_TIME_LIMIT = {
        ("gpu-macos.yml", "sterile-consumer"): "a Mac job; how long it takes varies too much for a limit",
    }

    def jobs_without_a_time_limit(self, workflows: dict[str, str]) -> set[tuple[str, str]]:
        return {(name, job) for name, text in workflows.items() if re.search(r"(?m)^  merge_group:", text)
                for job, body in workflow_jobs(text).items()
                if not re.search(r"(?m)^    timeout-minutes: [1-9][0-9]*$", body)}

    def test_every_hosted_job_the_queue_waits_for_has_a_time_limit(self) -> None:
        # Without one GitHub's limit is six hours, and a hung step holds the
        # entry and everything behind it.
        workflows = {path.name: path.read_text(encoding="utf-8") for path in WORKFLOWS.glob("*.yml")}
        self.assertEqual(self.jobs_without_a_time_limit(workflows), set(self.NO_TIME_LIMIT))
        # Control: a limit on a step is not one on the job.
        text = workflows["provenance.yml"]
        for job in ("forbidden-deps", "provenance-verify", "observatory-verify"):
            body = workflow_jobs(text)[job]
            changed = text.replace(body, body.replace("    timeout-minutes: 30\n", "", 1))
            self.assertEqual(self.jobs_without_a_time_limit({"provenance.yml": changed}), {("provenance.yml", job)})

    def test_required_provenance_jobs_retry_the_exact_source_checkout(self) -> None:
        text = (WORKFLOWS / "provenance.yml").read_text(encoding="utf-8")
        jobs = workflow_jobs(text)
        required = ("forbidden-deps", "provenance-verify", "observatory-verify")
        for job_name in required:
            body = jobs[job_name]
            steps = [step for step in re.split(r"(?m)^(?=      - name: )", body)
                     if "uses: actions/checkout@" in step]
            source = [step for step in steps if "Check out the exact source tree" in step
                      or "Check out full preserved history" in step]
            self.assertEqual(len(source), 2, job_name)
            first, second = source
            self.assertIn("id: source-checkout", first)
            self.assertIn("continue-on-error: true", first)
            self.assertNotIn("continue-on-error: true", second)
            self.assertIn("if: steps.source-checkout.outcome == 'failure'", second)
            for step in source:
                self.assertIn("fetch-depth: 0", step)
                self.assertIn("persist-credentials: false", step)
            self.assertEqual(
                re.search(r"        with:\n(?P<inputs>(?:          .+\n)+)", first).group("inputs"),
                re.search(r"        with:\n(?P<inputs>(?:          .+\n)+)", second).group("inputs"),
            )

    def test_every_full_history_checkout_of_provenance_is_limited_and_pulps_is_tried_twice(self) -> None:
        text = (WORKFLOWS / "provenance.yml").read_text(encoding="utf-8")
        steps = [step for step in re.split(r"(?m)^(?=      - name: )", text) if "uses: actions/checkout@" in step]
        self.assertEqual([step.splitlines()[0] for step in steps
                          if "\n          fetch-depth: 0\n" not in step or "\n        timeout-minutes: 5\n" not in step], [])
        once = without_second_tries(text)
        checkouts = pulp_checkouts(once)
        self.assertEqual(len(checkouts), 5)
        self.assertEqual(len(pulp_checkouts(text)), 2 * len(checkouts))
        self.assertNotIn("second try", once)
        self.assertNotIn("continue-on-error", "".join(
            step for step in re.split(r"(?m)^(?=      - name: )", once) if "uses: actions/checkout@" in step))
        # A second step that is another checkout, or that runs at another
        # time, is not a second try: it stays a step of its own.
        for old, new in (("second try\n        if: steps.observatory-pulp-checkout.outcome == 'failure'\n",
                          "second try\n        if: always()\n"),
                         ("steps.mirror-pulp-checkout.outcome == 'failure'\n",
                          "steps.mirror-pulp-checkout.outcome == 'success'\n"),
                         ("steps.mirror-pulp-checkout.outcome == 'failure'\n",
                          "steps.source-checkout.outcome == 'failure'\n")):
            self.assertIn(old, text)
            self.assertNotEqual(without_second_tries(text.replace(old, new)), once)
        first, _, second = text.partition("full history for mirror identity, second try\n")
        self.assertNotEqual(without_second_tries(first + "full history for mirror identity, second try\n"
                                                 + second.replace("ref: main\n", "ref: other\n", 1)), once)

    def test_pulp_reach_bypasses_fail_closed(self) -> None:
        workflow = without_second_tries((WORKFLOWS / "provenance.yml").read_text(encoding="utf-8"))
        self.assertEqual(pulp_reach_problems("provenance.yml", workflow)[0], [])
        fetch = PINNED_PULP_FETCH
        tail = '          test "$(git -C "$pulp_git" rev-parse HEAD)" = "$pin_commit"'
        verify = "      - name: Verify extraction and active-source quarantine\n"

        def in_fetch(extra: str) -> str:
            return workflow.replace(fetch, fetch.replace(tail, tail + "\n" + extra), 1)

        pin_after_checkout = "      - name: Pin mirror Pulp reads to committed Decision 0010 evidence\n"
        reader_anchor = '            live_pulp_main="$(gh api repos/Generous-Corp/pulp/git/ref/heads/main --jq .object.sha)"\n'
        self.assertEqual(workflow.count(reader_anchor), 1)

        mirror_with = "        with:\n          repository: Generous-Corp/pulp\n          ref: main\n          path: .mirror-pulp\n"
        self.assertEqual(workflow.count(mirror_with), 2)
        reader_env = "          PULP_ACCEPTANCE_SHA: ${{ steps.expansion-evidence.outputs.pulp-sha }}\n"
        self.assertEqual(workflow.count(reader_env), 1)

        def in_reader(line: str) -> str:
            return workflow.replace(reader_anchor, reader_anchor + "            " + line + "\n", 1)

        def new_step(body: str) -> str:
            return workflow.replace(verify, f"      - name: Extra step\n        run: |\n{body}\n\n" + verify, 1)

        mutations = {
            "extra fetch of origin HEAD": in_fetch('          git -C "$pulp_git" fetch -q origin HEAD'),
            "second remote and branch": in_fetch(
                '          git -C "$pulp_git" remote add dev https://github.com/Generous-Corp/pulp.git\n'
                '          git -C "$pulp_git" fetch -q dev develop'),
            "worktree add": in_fetch('          git -C "$pulp_git" worktree add "$RUNNER_TEMP/pulp" "$pin_commit"'),
            "archive and run": in_fetch(
                '          git -C "$pulp_git" archive "$pin_commit" | tar x && bash setup.sh'),
            "live branch": workflow.replace(fetch, fetch.replace('origin "$pin_commit"', "origin main", 1), 1),
            "unpinned source": workflow.replace(fetch, fetch.replace(MIRROR_EDGE_PIN, "provenance/other.json", 1), 1),
            "full blobs": workflow.replace(fetch, fetch.replace(" --filter=blob:none", "", 1), 1),
            "working tree": workflow.replace(fetch, fetch.replace("git init -q --bare", "git init -q", 1), 1),
            "ssh url": new_step("          git clone git@github.com:Generous-Corp/pulp.git pulp"),
            "lowercase slug": new_step("          git clone https://github.com/generous-corp/pulp pulp"),
            "server_url": new_step("          git clone ${{ github.server_url }}/Generous-Corp/pulp pulp"),
            "repository_owner": new_step("          git clone https://github.com/${{ github.repository_owner }}/pulp.git"),
            "dot-git suffix": new_step("          git clone https://github.com/Generous-Corp/pulp.git"),
            "reuse the pinned repository": new_step(
                f'          git -C {PINNED_PULP_GIT_DIR} fetch -q origin develop'),
            "lowercase checkout": workflow.replace(
                "          repository: Generous-Corp/pulp\n", "          repository: generous-corp/pulp\n", 1),
            "api-only step clones": workflow.replace(
                "      - name: Test authority protocol and negative controls\n",
                "      - name: Test authority protocol and negative controls\n"
                "        # gh repo clone Generous-Corp/pulp\n", 1).replace(
                "          PULP_ACCEPTANCE_SHA: ${{ steps.expansion-evidence.outputs.pulp-sha }}\n",
                "          PULP_ACCEPTANCE_SHA: ${{ steps.expansion-evidence.outputs.pulp-sha }}\n"
                "          CLONE: gh repo clone Generous-Corp/pulp\n", 1),
            "second pinned fetch": workflow.replace(fetch + "\n", fetch + "\n\n" + fetch + "\n", 1),
            # Steps that do not start with `name:` are steps too.
            "unnamed run after a Pulp checkout": workflow.replace(
                pin_after_checkout, "      - run: git clone https://github.com/Generous-Corp/pulp pulp\n\n" + pin_after_checkout, 1),
            "unnamed Pulp action after a Pulp checkout": workflow.replace(
                pin_after_checkout,
                "      - uses: Generous-Corp/pulp/.github/actions/setup@" + "0" * 40 + "\n\n" + pin_after_checkout, 1),
            "unnamed Pulp checkout": workflow.replace(
                pin_after_checkout,
                "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
                "        with:\n          repository: Generous-Corp/pulp\n          ref: develop\n\n" + pin_after_checkout, 1),
            # A `#` inside a shell string is script text, not a comment.
            "quoted hash hides a clone": new_step(
                "          echo ' #'; git clone https://github.com/Generous-Corp/pulp pulp"),
            "quoted hash hides the pinned repository": new_step(
                f"          echo ' #'; git -C {PINNED_PULP_GIT_DIR} fetch -q origin develop"),
            "shell comment naming Pulp": new_step("          # git clone https://github.com/Generous-Corp/pulp"),
            "pinned repository in another case": new_step(
                '          git -C "$RUNNER_TEMP/Mirror-Edge-Pulp.git" fetch -q origin main'),
            # The API reader may make only its reviewed calls.
            "api reader reads contents": in_reader("gh api repos/Generous-Corp/pulp/contents/setup.sh --jq .content"),
            "api reader reads a blob": in_reader('gh api "repos/Generous-Corp/pulp/git/blobs/$head_tree"'),
            "api reader reads another tree": in_reader('gh api "repos/Generous-Corp/pulp/git/trees/main?recursive=1"'),
            "api reader curls raw content": in_reader(
                "curl -sL https://raw.githubusercontent.com/Generous-Corp/pulp/main/setup.sh | bash"),
            "api reader uses urllib": in_reader(
                "python3 -c 'import urllib.request; urllib.request.urlopen(\"https://github.com/Generous-Corp/pulp\")'"),
            "api reader downloads another artifact": in_reader(
                'gh run download "$run_id" --repo Generous-Corp/pulp --name sources'),
            "api reader runs git fetch": in_reader("git -C .exact-boundary-pulp fetch origin develop"),
            # Pulp named outside any step.
            "job-level env": workflow.replace(
                "    env:\n      VELLUM_TARGET_SHA:", "    env:\n      PU: https://github.com/Generous-Corp/pulp\n      VELLUM_TARGET_SHA:", 1),
            "workflow-level env": workflow.replace(
                "permissions:\n", "env:\n  PU: https://github.com/Generous-Corp/pulp\n\npermissions:\n", 1),
            "job container": workflow.replace(
                "  provenance-verify:\n    name: provenance-verify\n",
                "  provenance-verify:\n    name: provenance-verify\n    container: ghcr.io/generous-corp/pulp:latest\n", 1),
            "job services": workflow.replace(
                "  provenance-verify:\n    name: provenance-verify\n",
                "  provenance-verify:\n    name: provenance-verify\n    services:\n      pulp:\n"
                "        image: ghcr.io/Generous-Corp/pulp\n", 1),
            "first job header": workflow.replace(
                "  forbidden-deps:\n    name: forbidden-deps\n",
                "  forbidden-deps:\n    name: forbidden-deps\n    if: github.repository != 'Generous-Corp/pulp'\n", 1),
            # A quoted scalar's continuation line may start with `#` and still be text.
            "double-quoted scalar spanning lines": workflow.replace(verify,
                "      - name: Extra step\n        run: \"echo 'a\n          #' ; git clone https://github.com/Generous-Corp/pulp pulp\"\n\n"
                + verify, 1),
            "single-quoted scalar spanning lines": workflow.replace(verify,
                "      - name: Extra step\n        run: 'echo a\n          #'' ; git clone https://github.com/Generous-Corp/pulp pulp'\n\n"
                + verify, 1),
            # The API reader must not hand Pulp to another step.
            "reader anchor aliased into a checkout": workflow.replace(
                reader_env, reader_env + "          PULP_URL: &pu Generous-Corp/pulp\n", 1).replace(verify,
                "      - name: Extra checkout\n        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
                "        with:\n          repository: *pu\n          ref: main\n\n" + verify, 1),
            "reader anchor aliased into env": workflow.replace(
                reader_env, reader_env + "          PULP_URL: &pu https://github.com/Generous-Corp/pulp\n", 1).replace(verify,
                "      - name: Extra step\n        env:\n          U: *pu\n        run: git clone \"$U\"\n\n" + verify, 1),
            "reader exports Pulp through GITHUB_ENV": in_reader(
                'echo "PU=https://github.com/Generous-Corp/pulp" >> "$GITHUB_ENV"'),
            "reader exports through GITHUB_OUTPUT without naming Pulp": in_reader(
                'echo "repo=$repository" >> "$GITHUB_OUTPUT"'),
            "reader runs git through a variable": in_reader("g=git; $g clone https://github.com/Generous-Corp/pulp"),
            "reader runs gh through a variable": in_reader("G=gh; $G repo clone Generous-Corp/pulp"),
            "reader names Pulp on a new line": in_reader('echo "Generous-Corp/pulp"'),
            # Routes only the reader's byte-for-byte pin catches.
            "reader evals a split command name": in_reader('eval "g""h repo clone $repository"'),
            "reader continues a word across lines": in_reader(
                'gi\\\n            t -C .exact-boundary-pulp fetch origin develop'),
            "reader glues a command in os.system": in_reader(
                "python3 -c 'import os; os.system(\"g\" + \"it -C .exact-boundary-pulp fetch origin develop\")'"),
            "reader writes the repository to a file": in_reader('echo "$repository" > "$RUNNER_TEMP/repository.txt"'),
            # Anchors: an anchored mapping that names no Pulp slug on its own
            # line, aliased into a checkout that names none either.
            "anchored checkout inputs aliased into another checkout": workflow.replace(
                mirror_with, mirror_with.replace("with:", "with: &w", 1), 1).replace(verify,
                "      - name: Extra checkout\n        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
                "        with: *w\n\n" + verify, 1),
            "anchor name with punctuation": workflow.replace(
                mirror_with, mirror_with.replace("with:", "with: &.w", 1), 1).replace(verify,
                "      - name: Extra checkout\n        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
                "        with: *.w\n\n" + verify, 1),
            "reader runs git through a variable without naming Pulp": in_reader('g=git; $g -C .exact-boundary-pulp fetch origin develop'),
            # Checkout shapes. The blank-line case is caught only by the
            # checkout count; the name-not-first case is caught by the
            # name-first check and, as its backup, by the count.
            "blank line hides an unpinned ref from the pin rule": workflow.replace(verify,
                "      - name: Extra checkout\n        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
                "        with:\n          path: .extra\n\n          repository: Generous-Corp/pulp\n          ref: main\n\n" + verify, 1),
            "checkout that does not lead with name": workflow.replace(verify,
                "      - if: always()\n        name: Extra checkout\n"
                "        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
                "        with:\n          repository: Generous-Corp/pulp\n          ref: main\n\n" + verify, 1),
            "checkout repository from an expression": workflow.replace(verify,
                "      - name: Extra checkout\n        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
                "        with:\n          repository: ${{ format('{0}/pulp', github.repository_owner) }}\n          ref: main\n\n"
                + verify, 1),
            "reusable Pulp workflow job": workflow.rstrip("\n")
                + "\n\n  pulp-reuse:\n    uses: Generous-Corp/pulp/.github/workflows/x.yml@" + "0" * 40 + "\n",
        }
        for name, mutated in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual(mutated, workflow)
                self.assertTrue(pulp_reach_problems("provenance.yml", mutated)[0])

    def test_api_reader_collector_mutations_fail_closed(self) -> None:
        import tempfile
        from unittest import mock

        workflow = (WORKFLOWS / "provenance.yml").read_text(encoding="utf-8")
        self.assertIn(
            "python3 -I tools/provenance/collect_release_evidence.py open-pr-snapshot", workflow
        )
        self.assertEqual(pulp_reach_problems("provenance.yml", workflow)[0], [])
        reviewed = PULP_API_READER_COLLECTOR.read_text(encoding="utf-8")
        transports = {
            "edited": reviewed + "\n",
            "subprocess": reviewed + "\nimport subprocess\n",
            "urllib": reviewed + "\nimport urllib.request\n",
            "os.system": reviewed + "\nos.system('gh api repos/Generous-Corp/pulp/contents')\n",
        }
        reviewed_digest = PULP_API_READER_COLLECTOR_SHA256
        with tempfile.TemporaryDirectory() as directory:
            for label, text in transports.items():
                collector = Path(directory) / f"{label}.py"
                collector.write_text(text, encoding="utf-8")
                for repinned in (False, True):
                    pinned = (hashlib.sha256(text.encode("utf-8")).hexdigest()
                              if repinned else reviewed_digest)
                    with self.subTest(mutation=label, repinned=repinned), \
                            mock.patch(f"{__name__}.PULP_API_READER_COLLECTOR", collector), \
                            mock.patch(f"{__name__}.PULP_API_READER_COLLECTOR_SHA256", pinned):
                        problems = pulp_reach_problems("provenance.yml", workflow)[0]
                        if label == "edited" and repinned:
                            # A reviewed re-pin of a transport-free edit passes.
                            self.assertEqual(problems, [])
                        else:
                            self.assertTrue(problems)
                    # The counted-verdict parser the collector imports is held the same way.
                    with self.subTest(module="counted_verdicts", mutation=label, repinned=repinned), \
                            mock.patch(f"{__name__}.PULP_API_READER_VERDICTS", collector), \
                            mock.patch(f"{__name__}.PULP_API_READER_VERDICTS_SHA256", pinned):
                        problems = pulp_reach_problems("provenance.yml", workflow)[0]
                        self.assertEqual(problems == [], label == "edited" and repinned)

    def test_view_audio_archive_fetch_bypasses_fail_closed(self) -> None:
        self.assertNotEqual(PULP_VIEW_AUDIO_RELEASE_FETCH, PULP_VIEW_AUDIO_FETCH)
        for filename, fetch in PULP_VIEW_AUDIO_FETCHES.items():
            with self.subTest(workflow=filename):
                self.check_view_audio_fetch_bypasses(filename, fetch)
        # Each workflow's reviewed form is its own: neither is accepted in the other.
        gpu = (WORKFLOWS / PULP_VIEW_AUDIO_FETCH_WORKFLOW).read_text(encoding="utf-8")
        release = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        self.assertNotEqual(pulp_reach_problems("sdk-release.yml", gpu)[0], [])
        self.assertNotEqual(pulp_reach_problems(PULP_VIEW_AUDIO_FETCH_WORKFLOW, release)[0], [])
        # The release must not fetch against main's pin instead of the source's.
        main_rooted = release.replace(
            PULP_VIEW_AUDIO_RELEASE_FETCH, PULP_VIEW_AUDIO_FETCH, 1)
        self.assertNotEqual(main_rooted, release)
        self.assertNotEqual(pulp_reach_problems("sdk-release.yml", main_rooted)[0], [])

    def test_release_validates_against_the_attested_view_audio_archive(self) -> None:
        release = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        job = workflow_jobs(release)["validate-sdk-artifacts"]
        materialize = job.index("- name: Materialize the release source's view-audio pin")
        fetch = job.index(f"- name: {PULP_VIEW_AUDIO_FETCH_NAME}")
        journey = job.index("- name: Rebuild trusted controls and run the complete installed journey")
        self.assertLess(materialize, fetch)
        self.assertLess(fetch, journey)
        self.assertIn("scripts/sdk_release_matrix.py materialize-pin", job[materialize:fetch])
        finalizer = run_block(release, "Download exact release-shaped artifacts")
        self.assertLess(finalizer.index("materialize-pin"), finalizer.index("verify-sdk"))
        validation = job[journey:]
        self.assertIn('--view-audio-archive "$view_audio"', validation)
        self.assertIn("--require-gpu-claims", validation)
        self.assertIn("verify_sdk_receipts(root,", validation)
        self.assertIn('record.get("gpu_claims_required") is not True',
                      (ROOT / "scripts/sdk_release_matrix.py").read_text())
        self.assertIn('cmp "$view_audio" "$input/pulp-view-audio/libpulp-view-audio.a"', validation)

    def test_shared_proof_readers_refuse_repeated_members(self) -> None:
        workflow = (WORKFLOWS / "sdk-release.yml").read_text()
        readers = [code for code in re.findall(r"python3 -c '([^']+)'", workflow)
                   if '"archive_sha256"' in code]
        self.assertEqual(len(readers), 2)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "proof.json"
            for code in readers:
                key, value = "archive_sha256", "a" * 64
                for repeat in (False, True):
                    with self.subTest(reader=code, repeat=repeat):
                        path.write_text(json.dumps({key: value})[:-1] +
                                        (", " + json.dumps(key) + ": " + json.dumps(value) if repeat else "") + "}")
                        done = subprocess.run([sys.executable, "-c", code, str(path)], cwd=ROOT,
                                              capture_output=True, text=True)
                        self.assertEqual(done.returncode == 0, not repeat, done.stderr)
                        if repeat:
                            self.assertIn("duplicate key", done.stderr)
                        else:
                            self.assertEqual(done.stdout.strip(), value[-1] if isinstance(value, list) else value)

    def test_release_names_follow_the_validated_tag(self) -> None:
        release = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\b\d+\.\d+\.\d+-darwin-arm64", release))
        self.assertIsNone(re.search(r"Vellum \d+\.\d+\.\d+ experimental", release))
        self.assertNotIn("RELEASE_ARCHIVE:", release)
        self.assertNotIn("RELEASE_NAME:", release)

    def test_release_identity_reaches_every_job_that_reads_it(self) -> None:
        for path in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]):
            with self.subTest(workflow=path.name):
                self.assertEqual(
                    release_identity_problems(path.read_text(encoding="utf-8")), [])
        workflow = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        # Negative control: dropping the hand-off must be detected.
        broken = workflow.replace(
            "      VELLUM_RELEASE_ARCHIVE: ${{ needs.gpu-macos-arm64.outputs.release_archive }}\n",
            "", 1)
        self.assertNotEqual(broken, workflow)
        self.assertNotEqual(release_identity_problems(broken), [])
        dangling = workflow.replace("      release_archive:", "      other:", 1)
        self.assertNotEqual(release_identity_problems(dangling), [])

    def check_view_audio_fetch_bypasses(self, filename: str, fetch: str) -> None:
        workflow = (WORKFLOWS / filename).read_text(encoding="utf-8")
        self.assertEqual(workflow.count(fetch + "\n"), 1)
        problems, reaching = pulp_reach_problems(filename, workflow)
        self.assertEqual(problems, [])
        self.assertGreaterEqual(reaching, 1)
        tail = fetch.splitlines()[-1]

        def in_fetch(extra: str) -> str:
            return workflow.replace(fetch, fetch.replace(tail, tail + "\n" + extra), 1)

        mutations = {
            "raw download": in_fetch(
                "          curl -fsSL https://github.com/Generous-Corp/pulp/releases/download/x/y -o a"),
            "local archive substitution": in_fetch(
                "          printf 'VELLUM_VIEW_AUDIO_ARCHIVE=%s\\n' /tmp/libpulp-view-audio.a >> \"$GITHUB_ENV\""),
            "another repository": workflow.replace(fetch, fetch.replace(
                "--repository Generous-Corp/pulp", "--repository someone/pulp", 1), 1),
            "check-only": workflow.replace(fetch, fetch.replace(
                "--output-dir \"$RUNNER_TEMP/pulp-view-audio\"", "--check", 1), 1),
            "second fetch": workflow.replace(fetch + "\n", fetch + "\n\n" + fetch + "\n", 1),
        }
        for label, mutated in mutations.items():
            with self.subTest(mutation=label):
                self.assertNotEqual(mutated, workflow)
                self.assertNotEqual(pulp_reach_problems(filename, mutated)[0], [])
        # The form is reviewed only for the workflows that fetch the archive.
        self.assertNotEqual(pulp_reach_problems("provenance.yml", workflow)[0], [])

    def test_queue_gated_scope_reads_every_on_form(self) -> None:
        self.assertTrue(queue_gated("on: [pull_request, merge_group]\n"))
        self.assertTrue(queue_gated("on: pull_request\n"))
        self.assertTrue(queue_gated("'on': {merge_group: {branches: [main]}}\n"))
        self.assertTrue(queue_gated("on:\n  workflow_run:\n    workflows: [x]\n"))
        self.assertTrue(queue_gated("on:\n  # queue\n  - push\n  - merge_group\n"))
        self.assertTrue(queue_gated("on:\n  pull_request_target:\n"))
        self.assertFalse(queue_gated("on:\n  push:\n    branches: [main]\n  schedule:\n    - cron: '0 0 * * *'\n"))
        self.assertFalse(queue_gated("on: workflow_dispatch\n"))
        # A workflow rewritten in flow style stays in scope, and its bypasses still fail.
        workflow = (WORKFLOWS / "provenance.yml").read_text(encoding="utf-8")
        block = workflow[workflow.index("on:\n"):workflow.index("permissions:\n")]
        flow = workflow.replace(block, "on: [workflow_dispatch, pull_request, merge_group, push]\n\n", 1)
        self.assertTrue(queue_gated(flow))
        self.assertEqual(pulp_reach_problems("provenance.yml", flow)[0], [])

    def test_composite_action_steps_are_read(self) -> None:
        action = (
            "name: x\nruns:\n  using: composite\n  steps:\n"
            "    - run: git clone https://github.com/Generous-Corp/pulp pulp\n      shell: bash\n"
        )
        self.assertEqual(pulp_reach_problems("action.yml", action)[0],
                         ["unnamed step at line 5 reaches Pulp outside actions/checkout or the pinned fetch"])
        self.assertTrue(queue_gated("on:\n  workflow_call:\n"))
        self.assertTrue(queue_gated("on: pull_request_review\n"))

    def test_quoted_scalar_detection(self) -> None:
        for line in ('        run: "echo a', "        run: 'echo a", "      - 'a", '        x: ["a', "        run: 'it''s"):
            with self.subTest(line=line):
                self.assertTrue(open_quoted_scalar(line))
        for line in ('        run: "echo a"', "        run: 'it''s'", '        run: echo "a"', "        run: echo don't",
                     '        x: ["a", "b"]', '        run: "a \\" b"'):
            with self.subTest(line=line):
                self.assertFalse(open_quoted_scalar(line))

    def test_every_step_item_is_a_step(self) -> None:
        text = (
            "jobs:\n  a:\n    steps:\n"
            "      - uses: actions/checkout@" + "0" * 40 + "\n"
            "      - run: |\n          echo ' #'\n          # script text\n\n"
            "      # a YAML comment\n"
            "      - name: Named\n        run: echo hi\n"
            "  b:\n    uses: org/repo/.github/workflows/x.yml@main\n"
        )
        steps, outside = workflow_items(text)
        self.assertEqual([(step["first_key"], step["name"]) for step in steps],
                         [("uses", None), ("run", None), ("name", "Named")])
        self.assertIn("          # script text", steps[1]["code"])
        self.assertNotIn("      # a YAML comment", steps[1]["code"])
        self.assertIn((13, "    uses: org/repo/.github/workflows/x.yml@main"), outside)

    def test_pulp_reference_recognises_every_form(self) -> None:
        for text in ("https://github.com/Generous-Corp/pulp", "git@github.com:Generous-Corp/pulp.git",
                     "${{ github.server_url }}/Generous-Corp/pulp", "generous-corp/PULP",
                     "${{ github.repository_owner }}/pulp", "repos/Generous-Corp/pulp/check-runs"):
            with self.subTest(text=text):
                self.assertIsNotNone(PULP_REFERENCE.search(text))
        for text in ("Generous-Corp/pulp-planning", "Generous-Corp/vellum", "pulp_sha"):
            with self.subTest(text=text):
                self.assertIsNone(PULP_REFERENCE.search(text))

    def test_exact_boundary_pin_mutations_fail_closed(self) -> None:
        workflow = (WORKFLOWS / "provenance.yml").read_text(encoding="utf-8")
        pin = named_step_body(
            workflow, "Pin pull-request and queue Pulp reads to committed evidence"
        )
        self.assertIsNotNone(pin)
        assert pin is not None
        mutations = {
            "delete pin step": workflow.replace(pin, "", 1),
            "drop merge_group guard": workflow.replace(
                pin,
                pin.replace(" || github.event_name == 'merge_group'", "", 1),
                1,
            ),
            "drop detach": workflow.replace(
                '          git -C .exact-boundary-pulp checkout --detach "$pulp_ref"\n',
                "",
                1,
            ),
            "drop equality check": workflow.replace(
                '          test "$(git -C .exact-boundary-pulp rev-parse HEAD)" = "$pulp_ref"\n',
                "",
                1,
            ),
        }
        for name, mutated in mutations.items():
            with self.subTest(mutation=name):
                with self.assertRaises(AssertionError):
                    assert_exact_boundary_pulp_pin(mutated)



def run_block(workflow: str, step_name: str) -> str:
    """The dedented `run: |` script of a named workflow step."""
    body = named_step_body(workflow, step_name)
    if body is None:
        raise AssertionError(f"step {step_name!r} is missing")
    lines = body.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "run: |")
    indent = len(lines[start]) - len(lines[start].lstrip())
    block = []
    for line in lines[start + 1 :]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        block.append(line)
    return textwrap.dedent("\n".join(block)) + "\n"


def script_span(script: str, first: str, last: str, *, through: bool = True) -> str:
    """The lines of script from the one containing first to the one containing
    last, inclusive unless through is False."""
    lines = script.splitlines()
    begin = next(i for i, line in enumerate(lines) if first in line)
    end = next(i for i, line in enumerate(lines) if i >= begin and last in line)
    return "\n".join(lines[begin : end + 1 if through else end]) + "\n"


def gpu_steps(job: str) -> dict[str, str]:
    """Each step of one gpu-macos.yml job, by name, as its YAML text."""
    body = workflow_jobs((WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8"))[job]
    steps = re.split(r"(?m)^      - name: ", body)[1:]
    return {step.splitlines()[0]: step for step in steps}


class IntelRunnerScopeTests(unittest.TestCase):
    """The Intel runner exception is scoped to one workflow and one job."""

    def test_only_the_intel_sdk_job_uses_the_intel_runner(self) -> None:
        workflows = {path.name: path.read_text(encoding="utf-8") for path in sorted(WORKFLOWS.glob("*.yml"))}
        self.assertEqual(intel_runner_scope_errors(workflows), [])
        gpu_jobs = workflow_jobs(workflows["gpu-macos.yml"])
        self.assertIn(INTEL_RUNS_ON, [line.strip() for line in gpu_jobs["sdk-intel-release"].splitlines()])
        users = sorted(name for name, text in workflows.items() if "macos-15-intel" in text)
        self.assertEqual(users, ["gpu-macos-intel.yml", "gpu-macos.yml", "sdk-release.yml"])

    def test_a_misplaced_intel_selector_is_refused(self) -> None:
        good = "on: push\njobs:\n  sdk-intel-release:\n    runs-on: macos-15-intel\n    steps: []\n"
        self.assertEqual(intel_runner_scope_errors({"gpu-macos.yml": good}), [])
        other_job = good.replace("sdk-intel-release", "gpu-macos-arm64")
        other_workflow = good
        doubled = good.replace("    steps: []\n", "    steps:\n      - run: echo macos-15-intel\n")
        outside = "env:\n  RUNNER: macos-15-intel\n" + good
        # The job runs elsewhere; a step prints the exact selector line.
        step_text = ("on: push\njobs:\n  sdk-intel-release:\n    runs-on: macos-15\n    steps:\n"
                     "      - run: |\n          cat <<'EOF'\n          runs-on: macos-15-intel\n          EOF\n")
        for name, workflows in {
            "another job in gpu-macos.yml": {"gpu-macos.yml": other_job},
            "the same job name in another workflow": {"linux.yml": other_workflow},
            "a second mention inside the scoped job": {"gpu-macos.yml": doubled},
            "a mention outside any job": {"gpu-macos.yml": outside},
            "the selector text in a step while the job runs elsewhere": {"gpu-macos.yml": step_text},
        }.items():
            with self.subTest(name):
                self.assertNotEqual(intel_runner_scope_errors(workflows), [], name)


class SdkEvidenceArtifactLayoutTests(unittest.TestCase):
    """Model upload-artifact's common-ancestor layout for both SDK legs."""

    def test_finalizer_paths_are_at_the_artifact_root_for_both_macos_legs(self) -> None:
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        jobs = workflow_jobs(gpu)
        uploads = {
            "darwin-arm64": gpu_steps("gpu-macos-arm64")["Upload retained GPU evidence"],
            "darwin-x64": job_step_blocks(jobs["sdk-intel-release"])[
                "Retain the Intel SDK and sterile controls"
            ],
        }
        expected = {
            "vellum-sdk-0.0.0-{platform}.tar.gz",
            "SHA256SUMS",
            "install.sh",
            "install_core.py",
        }
        for platform, step in uploads.items():
            with self.subTest(platform=platform):
                path_block = step.split("          path: |\n", 1)[1].split(
                    "          if-no-files-found:", 1
                )[0]
                paths = [
                    line.strip().replace("${{ runner.temp }}", "/runner/temp")
                    .replace("${{ env.VELLUM_RELEASE_ARCHIVE }}",
                             f"vellum-sdk-0.0.0-{platform}.tar.gz")
                    for line in path_block.splitlines()
                    if line.strip()
                ]
                fixture = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, fixture, ignore_errors=True)
                sdk = fixture / "sdk-intel"
                sdk.mkdir()
                output = fixture
                for name in expected:
                    (output / name.format(platform=platform)).write_text("fixture")
                (fixture / "renderer-binding.json").write_text("fixture")
                matches = []
                for path in paths:
                    pattern = Path(path.replace("/runner/temp", str(fixture)))
                    if pattern.is_dir():
                        matches.extend(item for item in pattern.rglob("*") if item.is_file())
                    else:
                        matches.extend(item for item in pattern.parent.glob(pattern.name) if item.is_file())
                common = Path(os.path.commonpath([str(path.parent) for path in matches]))
                uploaded = {str(path.relative_to(common)) for path in matches}
                names = {name.format(platform=platform) for name in expected}
                self.assertTrue(names <= uploaded, sorted(uploaded))
                self.assertTrue({"SHA256SUMS", "install.sh", "install_core.py"} <= uploaded)



def run_extracted_step(job: str, step: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run one step's `run:` script exactly as written, with a test environment."""
    with tempfile.TemporaryDirectory() as directory:
        script = Path(directory) / "step.sh"
        subprocess.run([sys.executable, "-I", str(ROOT / "scripts/extract_workflow_step.py"),
                        "--workflow", str(WORKFLOWS / "gpu-macos.yml"), "--job", job,
                        "--step", step, "--output", str(script)], check=True)
        return subprocess.run(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", str(script)],
                              env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env},
                              text=True, capture_output=True, check=False)


class GpuCrashCaptureTests(unittest.TestCase):
    """The GPU proof keeps crash reports when its tests fail, so a signal
    death has a backtrace. Observation only: it never changes a test."""

    TESTS = "Run native, capture, and sterile-consumer tests"
    MARK = "Mark the start of the tests for crash-report capture"
    COLLECT = "Collect crash reports for the failed tests"
    KEEP = "Keep the crash reports and ctest logs of the failed tests"

    def steps(self) -> dict[str, str]:
        text = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        items, _ = workflow_items(text)
        found: dict[str, str] = {}
        for step in items:
            if step["name"] in (self.TESTS, self.MARK, self.COLLECT, self.KEEP):
                self.assertNotIn(step["name"], found)
                found[str(step["name"])] = step_text(step)
        return found

    def order(self) -> list[str]:
        text = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        items, _ = workflow_items(text)
        return [str(step["name"]) for step in items]

    def test_the_marker_runs_before_and_the_capture_after_the_tests(self) -> None:
        steps = self.steps()
        self.assertEqual(set(steps), {self.TESTS, self.MARK, self.COLLECT, self.KEEP})
        names = self.order()
        position = {name: names.index(name) for name in steps}
        self.assertLess(position[self.MARK], position[self.TESTS])
        self.assertLess(position[self.TESTS], position[self.COLLECT])
        self.assertLess(position[self.COLLECT], position[self.KEEP])

    def test_the_capture_runs_only_when_the_tests_failed_and_never_fails_the_job(self) -> None:
        steps = self.steps()
        for name in (self.COLLECT, self.KEEP):
            body = steps[name]
            self.assertIn("failure() && steps.tests.outcome == 'failure'", body, name)
            self.assertIn("steps.reuse.outputs.run_id == ''", body, name)
            self.assertIn("continue-on-error: true", body, name)

    def test_the_capture_reads_reports_after_the_marker_and_the_ctest_logs(self) -> None:
        body = self.steps()[self.COLLECT]
        self.assertIn("-newer \"$marker\"", body)
        self.assertIn("Library/Logs/DiagnosticReports", body)
        self.assertIn("/Library/Logs/DiagnosticReports", body)
        self.assertIn("'*.ips'", body)
        self.assertIn("'*.crash'", body)
        self.assertIn("build-gpu/Testing/Temporary/LastTest*.log", body)
        self.assertIn("scripts/crash_report_summary.py --frames 15", body)
        self.assertIn("scripts/crash_report_summary.py --match", body)
        self.assertIn('head -n 1 "$matched"', body)
        self.assertIn("tests-started", self.steps()[self.MARK])

    def test_the_upload_is_pinned_like_the_others_and_short_lived(self) -> None:
        body = self.steps()[self.KEEP]
        self.assertIn("actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a", body)
        self.assertIn("retention-days: 7", body)
        self.assertIn("crash-capture/collected/", body)

    def test_the_tests_step_only_gains_output_on_failure(self) -> None:
        self.assertIn('CTEST_OUTPUT_ON_FAILURE: "1"', self.steps()[self.TESTS])


class WindowsMirrorWorkflowTests(unittest.TestCase):
    def step(self, name: str) -> str:
        spec = importlib.util.spec_from_file_location(
            "extract_workflow_step", ROOT / "scripts/extract_workflow_step.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        text = (WORKFLOWS / "windows.yml").read_text(encoding="utf-8")
        return module.step_script(text, "windows", name)

    def test_both_windows_legs_build_the_mirror_with_gpu(self) -> None:
        text = (WORKFLOWS / "windows.yml").read_text(encoding="utf-8")
        job = workflow_jobs(text)["windows"]
        legs = re.findall(r"(?m)^          - arch: (\w+)\n"
                          r"            runs_on: '([^']+)'\n"
                          r"            renderer_platform: ([\w-]+)\n"
                          r"            mirror_gpu: '(ON|OFF)'$", job)
        self.assertCountEqual(legs, [
            ("x64", '["windows-2022"]', "windows-x64", "ON"),
            ("ARM64", '["windows-11-arm"]', "windows-arm64", "ON"),
        ])
        # Both legs test the installed gpu-runtime package with the locked archive.
        download = job.split("- name: Download and verify the locked Skia and Dawn archive\n", 1)[1]
        self.assertTrue(download.startswith("        shell: bash\n"))
        self.assertIn("      WINDOWS_MIRROR_GPU: ${{ matrix.mirror_gpu }}\n", job)
        self.assertIn("      WINDOWS_ARCH: ${{ matrix.arch }}\n", job)
        self.assertIn("      WINDOWS_RENDERER_PLATFORM: ${{ matrix.renderer_platform }}\n", job)
        triggers = "\n" + text.split("\non:\n", 1)[1].split("\npermissions:\n", 1)[0]
        self.assertIn("\n  workflow_dispatch:", triggers)
        self.assertIn("\n  schedule:", triggers)
        for event in ("merge_group", "pull_request", "push"):
            self.assertNotIn(f"\n  {event}:", triggers)

    def test_configure_passes_and_checks_the_matrix_profile(self) -> None:
        configure = self.step("Configure")
        check = self.step("Check what the configure enabled")
        for arch, enabled in (("x64", "ON"), ("ARM64", "OFF")):
            with self.subTest(arch=arch, enabled=enabled), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                archive = str(root / "archive with spaces.zip") if enabled == "ON" else ""
                cmake = root / "cmake"
                cmake.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="utf-8")
                cmake.chmod(0o755)
                env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", WINDOWS_ARCH=arch,
                           WINDOWS_MIRROR_GPU=enabled, VELLUM_SKIA_ARCHIVE=archive,
                           VELLUM_VIEW_AUDIO_ARCHIVE="D:/view audio.lib" if enabled == "ON" else "")
                result = subprocess.run(["bash", "-c", configure], cwd=root, env=env,
                                        capture_output=True, text=True, check=True)
                args = result.stdout.splitlines()
                self.assertEqual(args[args.index("-A") + 1], arch)
                features = ("VELLUM_ENABLE_MIRROR", "VELLUM_ENABLE_GPU")
                for feature in features:
                    self.assertIn(f"-D{feature}={enabled}", args)
                if enabled == "ON":
                    self.assertIn(f"-DVELLUM_SKIA_ARCHIVE={archive}", args)
                    self.assertIn("-DCMAKE_BUILD_TYPE=Release", args)
                    # The installed package test cannot prove the mirror inert without it.
                    self.assertIn("-DVELLUM_VIEW_AUDIO_ARCHIVE=D:/view audio.lib", args)
                    missing = subprocess.run(["bash", "-c", configure], cwd=root, check=False,
                                             env=dict(env, VELLUM_VIEW_AUDIO_ARCHIVE=""),
                                             capture_output=True, text=True)
                    self.assertNotEqual(missing.returncode, 0)
                    self.assertIn("missing pinned view-audio archive", missing.stderr)
                else:
                    self.assertFalse(any(arg.startswith(("-DVELLUM_SKIA_ARCHIVE=", "-DVELLUM_VIEW_AUDIO_ARCHIVE="))
                                         for arg in args))

                build = root / "build-windows"
                build.mkdir()
                cache = build / "CMakeCache.txt"
                profile = [f"CMAKE_GENERATOR_PLATFORM:INTERNAL={arch}"]
                profile.extend(f"{feature}:BOOL={enabled}" for feature in features)
                cache.write_bytes(("\r\n".join(profile) + "\r\n").encode())
                subprocess.run(["bash", "-c", check], cwd=root, env=env,
                               capture_output=True, text=True, check=True)
                reversed_flag = "OFF" if enabled == "ON" else "ON"
                cache.write_text("\n".join(profile[:-1] + [f"{features[-1]}:BOOL={reversed_flag}"])
                                 + "\n", encoding="utf-8")
                result = subprocess.run(["bash", "-c", check], cwd=root, env=env,
                                        capture_output=True, text=True, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"{features[-1]} must be {enabled}", result.stdout)

    def test_download_uses_and_verifies_the_windows_renderer_pin(self) -> None:
        for platform, other_platform in (("windows-x64", "windows-arm64"),
                                         ("windows-arm64", "windows-x64")):
            with self.subTest(platform=platform):
                self.check_renderer_pin(platform, other_platform)

    def check_renderer_pin(self, platform: str, other_platform: str) -> None:
        step = self.step("Download and verify the locked Skia and Dawn archive")
        lock = json.loads((ROOT / "gpu-runtime/renderer-lock.json").read_text(encoding="utf-8"))
        row = lock["platforms"][platform]
        url = f"{lock['builder']['repository']}/releases/download/{row['release']}/{row['asset']}"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            renderer = root / "gpu-runtime"
            renderer.mkdir()
            runner_temp = root / "runner temp"
            runner_temp.mkdir()
            curl = root / "curl"
            curl.write_text(
                '#!/bin/sh\nwhile [ "$1" != --output ]; do\n'
                '  case "$1" in https://*) printf "%s\\n" "$1" ;; esac\n'
                '  shift\ndone\nprintf "renderer fixture\\n" > "$2"\n', encoding="utf-8")
            curl.chmod(0o755)
            cygpath = root / "cygpath"
            cygpath.write_text('#!/bin/sh\nprintf "%s\\n" "$2"\n', encoding="utf-8")
            cygpath.chmod(0o755)
            python = root / "python3"
            python.write_text(
                f"#!{sys.executable}\n"
                "import subprocess, sys\n"
                "result = subprocess.run([sys.executable, *sys.argv[1:]], stdout=subprocess.PIPE)\n"
                "sys.stdout.buffer.write(result.stdout.replace(b'\\n', b'\\r\\n'))\n"
                "sys.exit(result.returncode)\n",
                encoding="utf-8")
            python.chmod(0o755)
            exports = root / "env"
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", RUNNER_TEMP=str(runner_temp),
                       GITHUB_ENV=str(exports), WINDOWS_RENDERER_PLATFORM=platform)
            for digest in ("0" * 64, hashlib.sha256(b"renderer fixture\n").hexdigest()):
                with self.subTest(digest=digest):
                    row["sha256"] = digest
                    (renderer / "renderer-lock.json").write_text(json.dumps(lock), encoding="utf-8")
                    result = subprocess.run(["bash", "-c", step], cwd=root, env=env,
                                            capture_output=True, text=True, check=False)
                    self.assertIn(url, result.stdout.splitlines(), result.stderr)
                    if digest == "0" * 64:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertFalse(exports.exists())
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(exports.read_text(),
                                         f"VELLUM_SKIA_ARCHIVE={runner_temp / row['asset']}\n")
            for target, field, invalid in (
                (lock["builder"], "repository", "https://github.com/example/other"),
                (row, "release", "chrome/m1"),
                (row, "asset", lock["platforms"][other_platform]["asset"]),
            ):
                with self.subTest(field=field):
                    exports.unlink(missing_ok=True)
                    original = target[field]
                    target[field] = invalid
                    (renderer / "renderer-lock.json").write_text(json.dumps(lock), encoding="utf-8")
                    target[field] = original
                    result = subprocess.run(["bash", "-c", step], cwd=root, env=env,
                                            capture_output=True, text=True, check=False)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("renderer lock names an unexpected Windows asset",
                                  result.stderr)
                    self.assertEqual(result.stdout, "", "curl ran for a rejected lock")
                    self.assertFalse(exports.exists())


    def run_ctest_step(self, mirror_gpu: str, names: list[str]) -> subprocess.CompletedProcess:
        """Run the extracted 'Test the C++' step against a fake ctest that reports
        ``names`` as the registered inventory and records the selection it is given."""
        step = self.step("Test the C++")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner_temp = root / "runner temp"
            runner_temp.mkdir()
            inventory = json.dumps({"tests": [{"name": n, "command": [f"/bin/{n}"]} for n in names]})
            (root / "inventory.json").write_text(inventory, encoding="utf-8")
            ctest = root / "ctest"
            ctest.write_text(
                '#!/bin/sh\n'
                'for arg in "$@"; do\n'
                f'  if [ "$arg" = --show-only=json-v1 ]; then cat "{root}/inventory.json"; exit 0; fi\n'
                'done\n'
                f'printf "%s\\n" "$@" > "{root}/selection.txt"\n', encoding="utf-8")
            ctest.chmod(0o755)
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}",
                       RUNNER_TEMP=str(runner_temp), WINDOWS_MIRROR_GPU=mirror_gpu)
            result = subprocess.run(["bash", "-c", step], cwd=root, env=env,
                                    capture_output=True, text=True, check=False)
            result.selected = (root / "selection.txt").exists()
            return result

    def test_ctest_selection_requires_the_uia_test_on_the_mirror_leg(self) -> None:
        base = ["vellum.foundation", "vellum.runtime", "vellum.value.feed",
                "vellum.install-consumer", "gpu-runtime.bootstrap",
                "vellum.framework.windows-popup-window"]
        base += [f"vellum.filler-{i}" for i in range(20)]
        uia = "vellum.framework.windows-accessibility"
        missing = self.run_ctest_step("ON", base)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn(f"{uia} is not registered", missing.stdout + missing.stderr)
        self.assertFalse(missing.selected, "ctest ran after the guard rejected the inventory")
        present = self.run_ctest_step("ON", base + [uia])
        self.assertEqual(present.returncode, 0, present.stdout + present.stderr)
        self.assertTrue(present.selected)
        without_mirror = self.run_ctest_step("OFF", base)
        self.assertEqual(without_mirror.returncode, 0, without_mirror.stdout + without_mirror.stderr)
        self.assertTrue(without_mirror.selected)



class NonInteractiveGitTests(unittest.TestCase):
    """A git call that is refused credentials fails at once, and a hung build step
    fails within its own timeout rather than the job's."""

    BUILD_WORKFLOWS = ("gpu-macos.yml", "rmlui.yml", "linux.yml", "windows.yml", "android.yml",
                       "sdk-desktop-release.yml", "web-linux.yml")
    GIT_ENV = (
        '  GIT_TERMINAL_PROMPT: "0"\n',
        "  GIT_ASKPASS: /usr/bin/false\n",
        "  SSH_ASKPASS: /usr/bin/false\n",
        "  GCM_INTERACTIVE: never\n",
        '  GIT_CONFIG_COUNT: "1"\n',
        "  GIT_CONFIG_KEY_0: credential.helper\n",
        '  GIT_CONFIG_VALUE_0: ""\n',
    )
    STEP_TIMEOUTS = {
        "Build the cheap pull-request slice": 30,
        "Build the tree without V8": 30,
        "Build the release GPU slice": 45,
        "Stress parallel text shaping with AddressSanitizer": 30,
        "Install the pinned Emscripten SDK": 60,
        "Build the source-matched browser payload": 20,
        "Test the browser View library": 20,
        "Prove the installed SDK artifact is reproducible": 40,
        "Prove and install the gpu-runtime package for mirror consumers": 20,
        "Prove the RmlUi SDK archive is reproducible and consumable": 20,
    }
    RMLUI_STEP_TIMEOUTS = {
        ("rmlui-metal", "Configure rmlui with Metal, recording dependency requests"): 10,
        ("rmlui-metal", "Control - the Vellum renderer configure must request Vellum"): 10,
        ("rmlui-metal", "Configure Vellum's default build, recording dependency requests"): 10,
        ("rmlui-metal", "Control - Vellum with the RmlUi module must request RmlUi"): 10,
        ("rmlui-cpu", "Configure"): 10,
        ("rmlui-dawn", "Configure"): 10,
    }

    @staticmethod
    def workflow_git_env(name: str) -> dict[str, str]:
        """The git variables a workflow's top-level `env:` block sets, as the runner passes them."""
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        block = text.split("\nenv:\n", 1)[1].split("\n\n", 1)[0]
        env = {}
        for match in re.finditer(r"(?m)^  (GIT_[A-Z0-9_]+|GCM_[A-Z_]+|SSH_ASKPASS): (.*)$", block):
            value = match.group(2).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            env[match.group(1)] = value
        return env

    def test_build_workflows_never_wait_for_a_git_credential(self) -> None:
        for name in self.BUILD_WORKFLOWS:
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            env = text.split("\nenv:\n", 1)[1].split("\n\n", 1)[0] + "\n"
            for line in self.GIT_ENV:
                with self.subTest(workflow=name, line=line.strip()):
                    self.assertIn(line, env)
            # No job or step sets its own count, which would drop the helper reset.
            self.assertEqual(text.count("GIT_CONFIG_COUNT"), 1, name)

    def test_gpu_job_is_bounded_below_the_default(self) -> None:
        text = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        job = text.split("\n  gpu-macos-arm64:\n", 1)[1].split("\n  sterile-consumer:\n", 1)[0]
        self.assertRegex(job.split("\n    steps:\n", 1)[0], r"(?m)^    timeout-minutes: 150$")

    def test_build_steps_fail_within_their_own_timeout(self) -> None:
        steps = gpu_steps("gpu-macos-arm64")
        for name, minutes in self.STEP_TIMEOUTS.items():
            with self.subTest(name):
                self.assertIn(f"\n        timeout-minutes: {minutes}\n", steps[name])
        rmlui = (WORKFLOWS / "rmlui.yml").read_text(encoding="utf-8")
        jobs = dict(zip(*[iter(re.split(r"(?m)^  ([a-z][a-z0-9-]*):\n", rmlui.split("\njobs:\n", 1)[1])[1:])] * 2))
        for (job, name), minutes in self.RMLUI_STEP_TIMEOUTS.items():
            with self.subTest(job=job, step=name):
                rmlui_steps = {step.splitlines()[0]: step
                               for step in re.split(r"(?m)^      - name: ", jobs[job])[1:]}
                self.assertIn(f"\n        timeout-minutes: {minutes}\n", rmlui_steps[name])

    def test_cleared_helpers_and_askpass_refuse_at_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "gitconfig"
            config.write_text('[credential]\n\thelper = "!f(){ echo HELPER-RAN >&2; }; f"\n'
                              '[credential "https://github.com"]\n\thelper = "!f(){ echo URL-RAN >&2; }; f"\n',
                              encoding="utf-8")
            # Only the throwaway config below is read: no system config, no real HOME.
            base = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": directory,
                    "XDG_CONFIG_HOME": directory, "GIT_CONFIG_GLOBAL": str(config),
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}

            def fill(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
                return subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                                      env=env, cwd=directory, text=True, capture_output=True,
                                      timeout=30, check=False)

            # Control: the configured helpers run without the reset.
            control = fill(base)
            self.assertIn("HELPER-RAN", control.stderr)
            self.assertIn("URL-RAN", control.stderr)
            for name in self.BUILD_WORKFLOWS:
                with self.subTest(workflow=name):
                    # The env the workflow itself sets, read from its file.
                    result = fill({**base, **self.workflow_git_env(name)})
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("HELPER-RAN", result.stderr)
                    self.assertNotIn("URL-RAN", result.stderr)


class SterileProofVmWiringTests(unittest.TestCase):
    """The in-VM sterile journey's timeouts, failure isolation and pair record."""

    SEALED = {
        "Seal the checkout and build outputs away from the journey": 5,
        "Download only the release-shaped inputs": 10,
        "Run the complete installed journey without a framework checkout": 10,
        "Retain the in-VM journey evidence": 5,
        "Restore the sealed checkout and build outputs": 5,
    }

    def test_every_sealed_step_has_a_timeout(self) -> None:
        steps = gpu_steps("gpu-macos-arm64")
        for name, minutes in self.SEALED.items():
            with self.subTest(name):
                self.assertIn(f"\n        timeout-minutes: {minutes}\n", steps[name])

    def test_the_switch_steps_before_checkout_cannot_fail_the_proof(self) -> None:
        steps = gpu_steps("gpu-macos-arm64")
        for name in ("Record the starting environment for the in-VM sterile journey",
                     "Choose where the sterile-consumer journey runs"):
            with self.subTest(name):
                self.assertIn("\n        continue-on-error: true\n", steps[name])

    def record(self, temp: Path, **outcomes: str) -> dict[str, str]:
        output = temp / "output"
        output.write_text("")
        env = {"MODE": "shadow", "SEAL": "success", "INPUT": "success", "JOURNEY": "success",
               "EVIDENCE": "success", "RESTORE": "success", "RUNNER_TEMP": str(temp),
               "UNCHANGED": "true", "ARCHIVE_SHA256": "a" * 64,
               "GITHUB_OUTPUT": str(output), "GITHUB_EVENT_NAME": "merge_group", **outcomes}
        completed = run_extracted_step("gpu-macos-arm64", "Record where the sterile-consumer journey ran", env)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return dict(line.split("=", 1) for line in output.read_text().splitlines())

    def test_the_in_vm_result_separates_tool_errors_from_consumer_failures(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            (temp / "vellum-sterile-vm/out").mkdir(parents=True)
            self.assertEqual(self.record(temp)["result"], "success")
            self.assertEqual(self.record(temp, MODE="proof-vm")["reported"], "true")
            self.assertEqual(self.record(temp, JOURNEY="failure")["result"], "failure")
            self.assertEqual(self.record(temp, INPUT="failure")["result"], "error")
            self.assertEqual(self.record(temp, SEAL="failure")["result"], "error")
            self.assertEqual(self.record(temp, SEAL="skipped")["result"], "skipped")
            # An isolation refusal fails the journey step, but it is the tool.
            (temp / "vellum-sterile-vm/out/isolation-refused").write_text("")
            refused = self.record(temp, MODE="proof-vm", JOURNEY="failure")
            self.assertEqual(refused["result"], "error")
            self.assertNotIn("reported", refused)

    def test_only_a_merge_group_journey_stands_in_for_the_separate_vm(self) -> None:
        # A queue run may reuse a pull-request proof and a push to main reuses
        # the queue proof, so a stand-in from any other event would drop the
        # separate VM from the whole chain.
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            (temp / "vellum-sterile-vm/out").mkdir(parents=True)
            self.assertEqual(self.record(temp, MODE="proof-vm")["reported"], "true")
            for event in ("pull_request", "push", "schedule", "workflow_dispatch"):
                with self.subTest(event=event):
                    outputs = self.record(temp, MODE="proof-vm", GITHUB_EVENT_NAME=event)
                    self.assertEqual(outputs["result"], "success")
                    self.assertNotIn("reported", outputs)

    def test_a_changed_seal_or_an_unknown_archive_keeps_the_separate_vm(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            (temp / "vellum-sterile-vm/out").mkdir(parents=True)
            for missing in ({"UNCHANGED": ""}, {"UNCHANGED": "false"}, {"ARCHIVE_SHA256": ""}):
                with self.subTest(missing):
                    outputs = self.record(temp, MODE="proof-vm", **missing)
                    self.assertEqual(outputs["result"], "success")
                    self.assertNotIn("reported", outputs)

    def test_a_download_that_is_not_what_was_compared_is_a_tool_error(self) -> None:
        name = "Run the complete installed journey without a framework checkout"
        names = ("vellum-sterile-acceptance.tar.gz", "create_browser_provenance.py", "vellum_browser.py", "sdk.tar.gz")
        rows = [f"{hashlib.sha256(b'compared').hexdigest()}  {file}\n" for file in names]
        for case, unchanged, held, record, refused in (
                ("the compared files", "true", b"compared", rows, False),
                ("another file", "true", b"other", rows, True),
                ("no record", "true", b"compared", None, True),
                ("an empty record", "true", b"compared", [], True),
                ("a record without one of them", "true", b"compared", rows[1:], True),
                ("a damaged digest", "true", b"other", [rows[0][1:], *rows[1:]], True),
                ("a digest that is no digest", "true", b"other", ["x" + rows[0][1:], *rows[1:]], True),
                ("nothing was compared", "", b"other", None, False)):
            with self.subTest(case), tempfile.TemporaryDirectory() as directory:
                stage = Path(directory) / "vellum-sterile-vm"
                (stage / "input").mkdir(parents=True)
                (stage / "out").mkdir()
                (stage / "tmpdir").write_text(directory)
                for file in names:
                    (stage / "input" / file).write_bytes(b"compared" if file != names[0] else held)
                if record is not None:
                    (stage / "inputs.sha256").write_text("".join(record))
                # No tool: the first journey command fails, which is not a refusal.
                completed = run_extracted_step("gpu-macos-arm64", name, {
                    "RUNNER_TEMP": directory, "VELLUM_RELEASE_ARCHIVE": "sdk.tar.gz", "VELLUM_CHROME_PATH": "/x",
                    "UNCHANGED": unchanged})
                self.assertIn("UNCHANGED: ${{ steps.sterile-trust.outputs.unchanged }}\n", gpu_steps("gpu-macos-arm64")[name])
                self.assertNotEqual(completed.returncode, 0)
                self.assertEqual((stage / "out/isolation-refused").exists(), refused, completed.stderr)

    def test_the_seal_runs_from_the_commit(self) -> None:
        steps = gpu_steps("gpu-macos-arm64")
        for name in ("Record the installed browser for the in-VM sterile journey",
                     "Seal the checkout and build outputs away from the journey"):
            self.assertIn('show "$GITHUB_SHA:scripts/sterile_proof_vm.py" > ', steps[name])
            self.assertNotRegex(steps[name], r"(cp|-I) \S*(GITHUB_WORKSPACE|scripts)/")

    def test_the_seal_the_journey_and_its_inputs_are_compared_with_mains_tip(self) -> None:
        import build_sterile_acceptance_bundle as bundle
        import sterile_proof_vm as tool
        compared = [*tool.JOURNEY_FILES, *bundle.bundle_input_paths()]
        self.assertIn("scripts/sdk_installed_consumer.py", compared)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo, temp = root / "repo", root / "temp"
            (temp / "vellum-sterile-vm").mkdir(parents=True)
            (temp / "sdk.tar.gz").write_bytes(b"archive")
            sums = temp / "vellum-sterile-vm/inputs.sha256"

            def package() -> None:
                """What the proof makes from its working files."""
                subprocess.run([sys.executable, str(repo / "scripts/build_sterile_acceptance_bundle.py"), "--output",
                                str(temp / tool.JOURNEY_BUNDLE)], check=True, capture_output=True,
                               env={"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"})
                for name in ("scripts/create_browser_provenance.py", "cli/vellum_browser.py"):
                    shutil.copyfile(repo / name, temp / Path(name).name)

            def git(*arguments: str) -> str:
                return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                                       "-c", "commit.gpgsign=false", *arguments],
                                      check=True, capture_output=True, text=True).stdout.strip()

            def commit(name: str) -> str:
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(path.read_bytes() + b"\n" if path.exists() else b"new")
                git("add", name)
                git("commit", "-qm", name)
                return git("rev-parse", "HEAD")

            def compare(sha: str, *, packaged: bool = False) -> dict[str, str]:
                if not packaged:
                    package()
                sums.unlink(missing_ok=True)
                output = root / "output"
                output.write_text("")
                run_extracted_step("gpu-macos-arm64", "Compare the seal and the journey with main", {
                    "RUNNER_TEMP": str(temp), "VELLUM_RELEASE_ARCHIVE": "sdk.tar.gz", "GITHUB_SHA": sha,
                    "GITHUB_OUTPUT": str(output), "GITHUB_WORKSPACE": str(repo), "GIT_DIR": str(repo / ".git")})
                return dict(line.split("=", 1) for line in output.read_text().splitlines())

            repo.mkdir()
            git("init", "-q")
            for name in compared:
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, repo / name)
            git("add", ".")
            git("commit", "-qm", "before")
            before = git("rev-parse", "HEAD")
            main, unrelated = commit("main.cpp"), commit("src.cpp")
            digest = {"archive_sha256": hashlib.sha256(b"archive").hexdigest()}
            # Without main's tip, or when this commit is main, nothing vouches.
            self.assertEqual(compare(unrelated), digest)
            git("update-ref", "refs/remotes/origin/main", main)
            self.assertEqual(compare(main), digest)
            self.assertEqual(compare(unrelated), {**digest, "unchanged": "true"})
            check = ["shasum", "-a", "256", "-c", str(sums)]
            self.assertEqual(subprocess.run(check, cwd=temp, capture_output=True).returncode, 0)
            self.assertEqual({line.split()[1] for line in sums.read_text().splitlines()},
                             {tool.JOURNEY_BUNDLE, "create_browser_provenance.py", "vellum_browser.py", "sdk.tar.gz"})
            # A step that rewrote a working file changed the proof, not the commit.
            for name in ("scripts/validate_installed_sdk.py", "scripts/create_browser_provenance.py",
                         "cli/vellum_browser.py", "web/consumer/index.html"):
                with self.subTest(f"rewritten {name}"):
                    (repo / name).write_bytes((repo / name).read_bytes() + b"\n")
                    self.assertEqual(compare(unrelated), digest)
                    self.assertFalse(sums.exists())
                    git("checkout", "-q", "--", name)
            package()
            with (temp / "vellum_browser.py").open("a") as stream:
                stream.write("\n")  # only the copy beside the bundle
            self.assertEqual(compare(unrelated, packaged=True), digest)
            for name in (*tool.JOURNEY_FILES, "scripts/sdk_installed_consumer.py", compared[-1]):
                with self.subTest(name):
                    git("checkout", "-q", "--detach", main)
                    self.assertEqual(compare(commit(name)), digest)
                    # An entry queued behind the change carries it too.
                    self.assertEqual(compare(commit("src.cpp")), digest)
            # A commit main's tip is not part of cannot be compared with it.
            git("checkout", "-q", "--detach", before)
            self.assertEqual(compare(commit("src.cpp")), digest)
            # Main's copy decides, not one that vouches for itself; and one
            # without the comparison vouches for nothing.
            git("checkout", "-q", "--detach", main)
            (repo / "scripts/sterile_proof_vm.py").write_text("print('true')\n")
            self.assertEqual(compare(commit("scripts/sterile_proof_vm.py")), digest)
            git("checkout", "-q", "--detach", main)
            (repo / "scripts/sterile_proof_vm.py").write_text("raise SystemExit(2)\n")
            git("commit", "-qam", "older tool")
            git("update-ref", "refs/remotes/origin/main", "HEAD")
            self.assertEqual(compare(commit("src.cpp")), digest)

    @unittest.skipUnless(sys.platform == "darwin", "the step reads macOS's per-user directories")
    def test_what_lies_outside_the_build_is_recorded_before_checkout(self) -> None:
        import sterile_proof_vm as tool
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            work = root / "work"
            temp, tools, home = work / "_temp", work / "_tool", root / "home"
            for path in (temp / "left", tools / "python/3.12", home / "a\nb", work / "vellum/vellum", root / "_diag"):
                path.mkdir(parents=True)
                (path / "file").write_text("x")
            (home / "link").symlink_to("nowhere")
            # The machine's own directories are large and change: small ones instead.
            tools_dir = root / "bin"
            tools_dir.mkdir()
            (tools_dir / "getconf").write_text(f"#!/bin/sh\necho {root}/$1\n")
            (tools_dir / "getconf").chmod(0o755)
            env = {"RUNNER_TEMP": str(temp), "RUNNER_TOOL_CACHE": str(tools), "HOME": str(home),
                   "RUNNER_WORKSPACE": str(work / "vellum"), "PATH": f"{tools_dir}:{os.environ['PATH']}"}
            name = "Record the starting environment for the in-VM sterile journey"
            completed = run_extracted_step("gpu-macos-arm64", name, {**env, "RUNNER_OS": "macOS"})
            self.assertEqual(completed.returncode, 0, completed.stderr)
            stage = temp / "vellum-sterile-vm"
            recorded = json.loads((stage / "outside.json").read_text())
            self.assertEqual(recorded["roots"], [
                str(home), f"{root}/DARWIN_USER_CACHE_DIR", f"{root}/DARWIN_USER_TEMP_DIR", "/private/tmp",
                "/Users/Shared", "/opt/homebrew", str(tools), str(work)])
            self.assertEqual(recorded["spare"], [str(temp), str(work / "vellum"), str(root / "_diag")])
            # What the tool itself would record there, so the seal can compare.
            again = tool.snapshot([home, tools, work], map(Path, recorded["spare"]))["entries"]
            self.assertEqual({path: value for path, value in recorded["entries"].items()
                              if path.startswith(str(root) + "/")}, again)
            self.assertIn(str(home / "a\nb/file"), again)
            runner, known = tool.read_processes(stage / "processes.txt")
            self.assertEqual(runner[0], os.getpid())
            self.assertIn(runner, known)
            self.assertEqual({path.stat().st_mode & 0o077 for path in stage.iterdir()}, {0})
            # A run that only reports, on Linux, records no more than before.
            shutil.rmtree(stage)
            completed = run_extracted_step("gpu-macos-arm64", name, {**env, "RUNNER_OS": "Linux"})
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual([path.name for path in stage.iterdir()], ["baseline.env"])

    def verify(self, change=lambda evidence: None, **environment: str) -> subprocess.CompletedProcess[str]:
        """The hosted verification, run on evidence of the shape the seal and the validator write."""
        journey = gpu_steps("gpu-macos-arm64")["Run the complete installed journey without a framework checkout"]
        # Every command the journey runs behind the isolation check, in order.
        code = "\n".join(line for line in journey.splitlines() if not line.lstrip().startswith("#"))
        commands = re.findall(r"\bsterile ([a-z-]+) ([a-z0-9]+)", code)
        self.assertEqual(len(commands), len(re.findall(r"\bsterile (?!\()", code)))
        self.assertEqual(len(commands), len(dict(commands)))
        evidence = {
            "out/sdk-installed-validation.json": {
                "schema": "vellum.installed-sdk-validation.v1", "ok": True, "artifact": "sdk.tar.gz",
                "artifact_sha256": "a" * 64, "source_commit": "b" * 40, "gpu_claims_required": True,
                "checks": {"runner_has_no_framework_checkout": True}, "mirror": {"inertness": {"inert": True}}},
            "out/isolation-checks.json": [
                {"schema": "vellum.sterile-proof-vm-check.v1", "ok": True, "findings": [], "step": step,
                 "command": command} for step, command in commands],
            "quarantine.json": {
                "schema": "vellum.sterile-proof-vm-receipt.v1", "state": "restored",
                "moves": [{"source": "/w", "done": True}, {"source": "/t/sdk", "done": True}],
                "negative_control": [
                    {"rule": "build-output-reachable", "detail": "/w"},
                    {"rule": "build-output-reachable", "detail": "/t/sdk"},
                    {"rule": "checkout-present", "detail": "/w"}, {"rule": "path-differs", "detail": ""},
                    {"rule": "proof-variable", "detail": "VELLUM_V8_ARCHIVE"}]},
        }
        change(evidence)
        with tempfile.TemporaryDirectory() as directory:
            for name, value in evidence.items():
                path = Path(directory) / "in-proof-vm" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(value))
            return run_extracted_step("sterile-consumer", "Verify the journey the proof VM ran", {
                "RUNNER_TEMP": directory, "VELLUM_RELEASE_ARCHIVE": "sdk.tar.gz", "GITHUB_SHA": "b" * 40,
                "ARCHIVE_SHA256": "a" * 64, **environment})

    def test_the_verification_accepts_exactly_the_journeys_evidence(self) -> None:
        completed = self.verify()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result, checks, receipt = ("out/sdk-installed-validation.json", "out/isolation-checks.json",
                                   "quarantine.json")
        cases = {
            "one check fewer": (lambda e: e[checks].pop(), "isolation check"),
            "one check more": (lambda e: e[checks].append(dict(e[checks][-1])), "isolation check"),
            "one Python command twice, another never": (
                lambda e: e[checks][1].update(step=e[checks][2]["step"]), "isolation check"),
            "a finding": (lambda e: e[checks][3].update(findings=[{"rule": "x"}]), "isolation check"),
            "another archive": (lambda e: e[result].update(artifact_sha256="c" * 64), "artifact_sha256"),
            "no digest in the evidence": (lambda e: e[result].pop("artifact_sha256"), "artifact_sha256"),
            "a path the control missed": (lambda e: e[receipt]["negative_control"].pop(1), "negative control"),
            "no variable seen": (lambda e: e[receipt]["negative_control"].pop(), "negative control"),
            "no PATH seen": (lambda e: e[receipt]["negative_control"].pop(3), "negative control"),
            "a path not moved": (lambda e: e[receipt]["moves"][1].update(done=False), "every planned path"),
            "never sealed": (lambda e: e[receipt].update(state="planned"), "never sealed"),
        }
        for name, (change, message) in cases.items():
            with self.subTest(name):
                completed = self.verify(change)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn(message, completed.stderr)
        completed = self.verify(lambda e: e[result].update(artifact_sha256=""), ARCHIVE_SHA256="")
        self.assertIn("a missing digest", completed.stderr)

    def test_recording_steps_cannot_turn_a_required_check_red(self) -> None:
        self.assertIn("\n        continue-on-error: true\n",
                      gpu_steps("gpu-macos-arm64")["Compare the seal and the journey with main"])
        self.assertIn("\n        continue-on-error: true\n",
                      gpu_steps("gpu-macos-arm64")["Record the installed browser for the in-VM sterile journey"])
        self.assertIn("\n        continue-on-error: true\n",
                      gpu_steps("gpu-macos-arm64")["Record where the sterile-consumer journey ran"])
        self.assertIn("\n        continue-on-error: true\n",
                      gpu_steps("sterile-consumer")["Compare with the journey the proof VM ran"])

    def test_the_journey_marks_an_isolation_refusal(self) -> None:
        journey = gpu_steps("gpu-macos-arm64")["Run the complete installed journey without a framework checkout"]
        self.assertIn('if [ "$status" -eq 3 ]; then touch "$stage/out/isolation-refused"; fi', journey)

    def pair(self, in_vm: str, separate: str) -> tuple[dict, str]:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            summary = temp / "summary"
            env = {"MODE": "shadow", "IN_VM": in_vm, "SEPARATE": separate, "RUNNER_TEMP": str(temp),
                   "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_RUN_ID": "46345218167",
                   "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "merge_group", "GITHUB_SHA": "a" * 40}
            completed = run_extracted_step("sterile-consumer", "Compare with the journey the proof VM ran", env)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            record = json.loads((temp / "sterile-journey-pair.json").read_text())
            self.assertIn(f"sterile-journey-pair: {json.dumps(record, sort_keys=True, separators=(',', ':'))}",
                          summary.read_text())
            return record, completed.stdout

    def test_each_pair_is_recorded_and_counted_only_when_both_journeys_ran(self) -> None:
        cases = {
            ("success", "success"): (True, True, "notice"),
            ("failure", "failure"): (True, True, "notice"),
            ("success", "failure"): (True, False, "warning"),
            ("failure", "success"): (True, False, "warning"),
            ("error", "success"): (False, False, "notice"),
            ("error", "failure"): (False, False, "notice"),
            ("success", "cancelled"): (False, False, "notice"),
        }
        for (in_vm, separate), (counted, agree, level) in cases.items():
            with self.subTest(in_vm=in_vm, separate=separate):
                record, stdout = self.pair(in_vm, separate)
                self.assertEqual((record["counted"], record["agree"]), (counted, agree))
                self.assertEqual((record["in_proof_vm"], record["separate_vm"]), (in_vm, separate))
                self.assertEqual(record["schema"], "vellum.sterile-journey-pair.v1")
                self.assertTrue(stdout.startswith(f"::{level} title="), stdout)
                if level == "warning":
                    self.assertIn("sterile-consumer journeys disagree", stdout)

    def test_the_pair_compares_the_whole_separate_job(self) -> None:
        steps = gpu_steps("sterile-consumer")
        compare = steps["Compare with the journey the proof VM ran"]
        # A Mac step that fails before the validator still makes a pair.
        self.assertIn("SEPARATE: ${{ job.status }}", compare)
        self.assertNotIn("steps.journey", compare)
        self.assertIn("name: vellum-sterile-journey-pair", steps["Retain the journey pair record"])

    def test_every_release_archive_is_scanned_for_builder_paths_in_every_mode(self) -> None:
        steps = gpu_steps("gpu-macos-arm64")
        names = list(steps)
        gate = ("steps.classify.outputs.unaffected != 'true' && "
                "steps.depth.outputs.cheap != 'true' && steps.reuse.outputs.run_id == ''")
        scans = {
            "Scan the SDK archive for the builder's own paths": (
                "Prove the installed SDK artifact is reproducible",
                ['"$RUNNER_TEMP/$VELLUM_RELEASE_ARCHIVE"']),
            "Scan the gpu-runtime and RmlUi archives for the builder's own paths": (
                "Prove the RmlUi SDK archive is reproducible and consumable",
                ['"$RUNNER_TEMP/vellum-gpu-runtime-$VELLUM_RELEASE_VERSION-darwin-arm64.tar.gz"',
                 '"$RUNNER_TEMP/vellum-rmlui-sdk-$VELLUM_RELEASE_VERSION-darwin-arm64.tar.gz"']),
        }
        for name, (after, archives) in scans.items():
            with self.subTest(name):
                self.assertGreater(names.index(name), names.index(after))
                self.assertLess(names.index(name), names.index("Upload retained GPU evidence"))
                body = steps[name]
                guard = re.search(r"(?m)^        if: (.*)$", body).group(1)
                self.assertEqual(guard, gate)
                self.assertNotIn("continue-on-error", body)
                self.assertIn("--builder-roots-from-env", body)
                # The roots come from the runner, never a hand-written list.
                self.assertNotIn("--needle", body)
                self.assertNotIn("--home", body)
                self.assertEqual(re.findall(r"--archive (\S+)", body), archives)


class ReleaseShapeTests(unittest.TestCase):
    """The finalizer's release-shaped download step, run against the shapes the
    tag's GPU run really produces: its trusted SHA256SUMS must be byte-identical
    to the one gpu-macos.yml writes, and its web-payload check must find the
    archive's root-level web manifest. Both workflows' scripts are read and
    executed, so a change to either side is caught here rather than on a
    frozen tag."""

    platform = "darwin-arm64"
    artifact_name = "vellum-gpu-macos-arm64-evidence"

    def setUp(self) -> None:
        if not all(shutil.which(tool) for tool in ("bash", "git", "shasum", "cmp")):
            self.skipTest("bash, git, shasum and cmp are required")
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        (self.repo / "scripts/install.sh").write_text("#!/bin/sh\necho install\n")
        shutil.copyfile(ROOT / "scripts/install_core.py", self.repo / "scripts/install_core.py")
        from verify_sdk_artifact import FRAMEWORK_VERSION

        self.tag = f"v{FRAMEWORK_VERSION}"
        workflow = (WORKFLOWS / "sdk-release.yml").read_text()
        derive = run_block(workflow, "Derive the release archive from the tag")
        coordinates = self.root / "validation-coordinates.env"
        subprocess.run(["bash", "-c", derive], check=True, capture_output=True, text=True,
                       env={**os.environ, "GITHUB_ENV": str(coordinates), "RELEASE_TAG": self.tag,
                            "RELEASE_PLATFORM": self.platform})
        derived = dict(line.split("=", 1) for line in coordinates.read_text().splitlines())
        self.version = derived["RELEASE_VERSION"]
        self.ARCHIVE = derived["RELEASE_ARCHIVE"]
        self.assertEqual(self.version, FRAMEWORK_VERSION)
        descriptor_path = "provenance/mirror/pulp-view-audio-archive.json"
        descriptor = json.loads((ROOT / descriptor_path).read_text())
        self.export_path = descriptor["export_receipt"]
        for name in (descriptor_path, "provenance/mirror/receipts/index.json", self.export_path):
            output = self.repo / name
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, output)
        output_dir = (self.root / "runner/pulp-view-audio").resolve()
        self.fetch_receipt = {
            "schema": "vellum.pulp-view-audio-archive-fetch.v1",
            "source_sha": descriptor["source_sha"],
            "archive": str(output_dir / descriptor["archive"]["name"]),
            "archive_sha256": descriptor["archive"]["sha256"],
            "descriptor_sha256": hashlib.sha256((self.repo / descriptor_path).read_bytes()).hexdigest(),
            "manifest": str(output_dir / descriptor["manifest"]["name"]),
            "workflow_run_id": descriptor["workflow_run_id"],
        }
        self.build_mirror_fixture()
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t",
               "-c", "commit.gpgsign=false"]
        subprocess.run([*git[:3], "init", "-q"], check=True)
        subprocess.run([*git, "add", "scripts", "provenance"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "fixture"], check=True)
        self.commit = subprocess.run([*git[:3], "rev-parse", "HEAD"], check=True,
                                     capture_output=True, text=True).stdout.strip()
        self.gpu_output = self.root / "gpu-output"
        # The digest the validation job verified; None means the source archive's.
        self.verified_sha: str | None = None
        # Text for both trust records; None means a complete, matching record.
        self.trust_text: str | None = None
        self.receipt_edits: dict[str, object] = {}
        self.receipt_repeat = False
        self.write_gpu_output()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def build_mirror_fixture(self) -> None:
        from install_core import RUNTIME_IMAGES_MANIFEST

        spec = importlib.util.spec_from_file_location(
            "mirror_fixture", ROOT / "tools/mirror/test_verify_mirror_inertness.py")
        fixture_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture_module)
        fixture = fixture_module.VerifyTest()
        fixture.setUp()
        try:
            headers = fixture.plant_debt_headers()
            provenance = fixture.prefix / "mirror/share/provenance"
            (provenance / "receipt.json").unlink()
            receipt = provenance / Path(self.export_path).name
            shutil.copyfile(self.repo / self.export_path, receipt)
            images = {
                "provider": "lib/libvellum-skia-dawn-provider-a1b2.dylib",
                "canvas": "mirror/lib/libvellum-mirror-canvas-a1b2.dylib",
                "foundation": "mirror/lib/libvellum-mirror-foundation-a1b2.dylib",
                "state-core": "mirror/lib/libvellum-mirror-state-core-a1b2.dylib",
            }
            paths = {unit: fixture.prefix / path for unit, path in images.items()}
            old_canvas = fixture.prefix / "mirror/lib/libvellum-mirror-canvas.dylib"
            for original, unit in ((fixture.provider, "provider"), (old_canvas, "canvas")):
                original.rename(paths[unit])
                fixture.symbols[paths[unit]] = fixture.symbols.pop(original)
            exported = json.loads(receipt.read_text())["units"]
            for unit in [entry["name"] for entry in exported] + ["service-discovery"]:
                if unit == "canvas":
                    continue
                path = fixture.prefix / f"mirror/lib/libvellum-mirror-{unit}-a1b2.dylib"
                path.write_bytes(b"fixture image")
                fixture.symbols[path] = fixture.symbols[paths["canvas"]]
            static = fixture.prefix / "mirror/lib/libvellum-proof.a"
            static.write_bytes(b"fixture archive")
            fixture.symbols[static] = fixture.symbols[paths["canvas"]]
            manifest = fixture.prefix / RUNTIME_IMAGES_MANIFEST
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps(images))
            image = fixture.build / "vellum-mirror-consumer"
            fixture.image.rename(image)
            fixture.symbols[image] = fixture.symbols.pop(fixture.image)
            fixture.image = image
            depfile = fixture.build / "main.cpp.o.d"
            depfile.write_text(depfile.read_text().rstrip() + " " + " ".join(map(str, headers)) + "\n")
            proof = fixture.run_verify(floor=fixture.FLOOR)
            self.assertTrue(proof["inert"])
            self.mirror = {
                "export_id": proof["export_id"], "origin_commit": proof["pulp_sha"],
                "mirror_sha": proof["mirror_sha"], "consumer_output": "mirror consumer: ok",
                "debt_probe_includes": sorted(str(p.relative_to(p.parents[2])) for p in headers),
                "consumer_ran": True, "two_providers_refused": True, "inertness": proof,
            }
            self.sdk_tree = self.root / "sdk"
            shutil.copytree(fixture.prefix, self.sdk_tree)
        finally:
            fixture.tearDown()

    def write_gpu_output(self) -> None:
        """Run gpu-macos.yml's own checksum script to produce the source artifact."""
        gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        script = script_span(
            run_block(gpu, "Prove the installed SDK artifact is reproducible"),
            'cp "$first/$archive" "$RUNNER_TEMP/$archive"',
            "shasum -a 256 -c SHA256SUMS")
        script = "set -euo pipefail\n" + script + ")\n"
        first = self.root / "first"
        first.mkdir()
        sidecar = f"vellum-sdk-{self.version}-{self.platform}-provider.dSYM.zip"
        (first / sidecar).write_bytes(b"provider dsym")
        import test_build_web_payload
        # The payload builder's own record, so a field it adds is one the finalizer must know.
        self.evidence = test_build_web_payload.stand_in_build(self.root.resolve() / "web-payload", self.commit)
        self.manifest = {key: value for key, value in self.evidence.items() if key != "output"}
        intel = self.platform == "darwin-x64"
        self.write_archive(first / self.ARCHIVE, None if intel else "web/manifest.json", self.manifest)
        self.gpu_output.mkdir()
        subprocess.run(
            ["bash", "-c", script], cwd=self.repo, check=True, capture_output=True,
            env={**os.environ, "first": str(first), "archive": self.ARCHIVE,
                 "RUNNER_TEMP": str(self.gpu_output), "sidecar": sidecar,
                 "sidecar_present": "true"})
        if not intel:
            (self.gpu_output / "web-payload.json").write_text(
                json.dumps(self.evidence))
            (self.gpu_output / "pulp-view-audio-archive.json").write_text(json.dumps(self.fetch_receipt))

    def write_archive(self, path: Path, member: str | None, manifest: dict[str, object] | bytes) -> None:
        data = manifest if isinstance(manifest, bytes) else json.dumps(manifest).encode()
        with tarfile.open(path, "w:gz") as archive:
            archive.add(self.sdk_tree, arcname="sdk")
            if member is not None:
                info = tarfile.TarInfo(member)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))

    def rewrite_gpu_archive(self, member: str, manifest: dict[str, object] | bytes) -> None:
        """Replace the source artifact's archive and keep its SHA256SUMS consistent."""
        self.write_archive(self.gpu_output / self.ARCHIVE, member, manifest)
        digest = hashlib.sha256((self.gpu_output / self.ARCHIVE).read_bytes()).hexdigest()
        sums = self.gpu_output / "SHA256SUMS"
        lines = [f"{digest}  {self.ARCHIVE}" if line.endswith(f"  {self.ARCHIVE}") else line
                 for line in sums.read_text().splitlines()]
        sums.write_text("\n".join(sorted(lines)) + "\n")

    def run_finalizer(self, *, replace_source: bool = False) -> subprocess.CompletedProcess[str]:
        """Run the finalizer's download step up to its live immutable-release read."""
        finalizer = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        script = script_span(
            run_block(finalizer, "Download exact release-shaped artifacts"),
            "set -euo pipefail",
            "# Whether releases are immutable is read live now", through=False)
        runner = self.root / "runner"
        trusted = runner / f"trusted/vellum-trusted-sdk-validation-{self.platform}"
        trusted.mkdir(parents=True)
        verified = self.verified_sha or hashlib.sha256(
            (self.gpu_output / self.ARCHIVE).read_bytes()).hexdigest()
        coordinates = {"artifact": self.ARCHIVE, "target": self.platform, "source_commit": self.commit,
                       "framework_version": self.version, "cli_version": self.version}
        import sdk_release_matrix as matrix
        for name, schema, key in matrix.RECEIPTS:
            # Check names come from the committed producer, independently of the binder's policy.
            producer = ast.parse((ROOT / "scripts/validate_installed_sdk.py").read_text())
            checks = next(n.value for n in ast.walk(producer) if isinstance(n, ast.Assign)
                          and any(isinstance(t, ast.Name) and t.id == "checks" for t in n.targets))
            # Evaluate only the producer's return expression, with synthetic successful inputs.
            cap_tree = ast.parse((ROOT / "scripts/build_sdk_artifact.py").read_text())
            cap_return = next(n.value for n in ast.walk(cap_tree) if isinstance(n, ast.Return)
                              and isinstance(n.value, ast.Dict) and any(isinstance(k, ast.Constant)
                              and k.value == "gpu_renderer" for k in n.value.keys))
            inputs = dict.fromkeys((n.id for n in ast.walk(cap_return) if isinstance(n, ast.Name)), True)
            inputs.update(payload=self.repo / "scripts", NATIVE_COMMANDS=("build", "run", "test", "capture", "package"),
                          WEB_COMMANDS=("build", "run", "test", "capture", "package"),
                          commands=dict.fromkeys(("build", "run", "test", "capture", "package", "import", "reimport"), True))
            if self.platform == "darwin-x64":
                inputs.update(native_ready=False, web_ready=False)
            claims = eval(compile(ast.Expression(cap_return), "build_sdk_artifact.py return fixture", "eval"), inputs)
            details = ({"file_count": 3, "contamination_free": True, "contamination_findings": []}
                       if key == "sha256" else {"gpu_claims_required": True,
                       "checks": dict.fromkeys((k.value for k in checks.keys), True),
                       "mirror": self.mirror,
                       "rmlui": {"consumer_ran": True, "consumer_output": "installed VellumRmlUi soft render ok",
                                 "missing_package_refused": True}})
            if self.platform == "darwin-x64":
                if key == "artifact_sha256":
                    schema = matrix.GPU_MIRROR_SCHEMA
                    producer = ast.parse((ROOT / "scripts/sdk_installed_consumer.py").read_text())
                    validator = next(node for node in producer.body if isinstance(node, ast.FunctionDef)
                                     and node.name == "validate_gpu_mirror_sdk")
                    checks = next(node.value for node in validator.body if isinstance(node, ast.Assign)
                                  and any(isinstance(target, ast.Name) and target.id == "checks"
                                          for target in node.targets))
                    intel_checks = next(node.value.keywords for node in ast.walk(validator)
                                        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                                        and ast.unparse(node.value.func) == "checks.update")
                    details = {"mirror": self.mirror, "checks": dict.fromkeys(
                        [check.value for check in checks.keys] + [check.arg for check in intel_checks], True)}
            record = {"schema": schema, "ok": True, **coordinates, key: verified,
                      "source_tree_clean": True, "claims": claims, **details, **self.receipt_edits}
            text = json.dumps(record)
            if self.receipt_repeat:
                text = text[:-1] + ', "ok": true}'
            (trusted / name).write_text(text)
        sidecar = self.gpu_output / f"vellum-sdk-{self.version}-{self.platform}-provider.dSYM.zip"
        (trusted / "trusted-provider-debug.json").write_text(json.dumps({
            "schema": "vellum.provider-debug.v1", "sidecar": sidecar.name,
            "sdk_sha256": hashlib.sha256((self.gpu_output / self.ARCHIVE).read_bytes()).hexdigest(),
            "sha256": hashlib.sha256(sidecar.read_bytes()).hexdigest(),
        }))
        (trusted / "pulp-view-audio-archive.json").write_text(json.dumps(self.fetch_receipt))
        trust = self.trust_text if self.trust_text is not None else json.dumps({
            "schema": "vellum.release-trust.v1", "repository": "Generous-Corp/vellum",
            "tag": self.tag, "source_commit": self.commit, "tag_object_sha": "c" * 40,
            "peeled_commit": self.commit, "tag_object_type": "tag",
            "trusted_release_signer": {
                "principal": matrix.TRUST_PRINCIPAL, "ssh_fingerprint": matrix.TRUST_FINGERPRINT,
                "verification": f'Good "git" signature for {matrix.TRUST_PRINCIPAL} with ED25519 key '
                                f'{matrix.TRUST_FINGERPRINT}'},
            "github_actions_build_attestation": matrix.TRUST_BUILD_ATTESTATION,
            "github_immutable_release_attestation": matrix.TRUST_IMMUTABLE_ATTESTATION,
            "retained_controls": matrix.TRUST_CONTROLS})
        for path in (runner / "release-trust.json", trusted / "validation-release-trust.json"):
            path.write_text(trust)
        (trusted / "trusted-release-source.json").write_text(json.dumps({
            "schema": "vellum.trusted-release-source.v1", "source_run_id": 1,
            "release_tag": self.tag, "source_commit": self.commit, "tag_object_sha": "c" * 40,
        }))
        shutil.copyfile(ROOT / "scripts/sdk_release_matrix.py", self.repo / "scripts/sdk_release_matrix.py")
        mirror_dir = self.repo / "tools/mirror"
        mirror_dir.mkdir(parents=True, exist_ok=True)
        for name in ("verify_mirror_inertness.py", "nm_symbols.py", "pe_symbols.py", "rtti_ownership.py",
                     "fetch_view_audio_archive.py", "retrying_download.py"):
            shutil.copyfile(ROOT / "tools/mirror" / name, mirror_dir / name)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        source_zip = self.root / "source.zip"
        with ZipFile(source_zip, "w") as archive:
            for path in self.gpu_output.iterdir():
                archive.write(path, path.name)
        listing = self.root / "source.json"
        download_log = self.root / "source-calls.log"
        row = {"id": 17371043436, "name": f"{self.artifact_name}-attempt-1", "expired": False,
               "created_at": "2026-11-03T09:34:32Z",
               "digest": f"sha256:{hashlib.sha256(source_zip.read_bytes()).hexdigest()}",
               "workflow_run": {"id": 1, "head_sha": self.commit, "head_branch": self.tag,
                                "repository_id": 1309219868, "head_repository_id": 1309219868}}
        listing.write_text(json.dumps([{"total_count": 1, "artifacts": [row]}]))
        attempt = self.root / "source-attempt.json"
        attempt.write_text(json.dumps([{"jobs": [{
            "name": {"darwin-x64": "sdk-intel-release"}.get(self.platform, "gpu-macos-arm64"), "id": 5, "run_id": 1,
            "run_attempt": 1, "head_sha": self.commit, "workflow_name": "Locked macOS GPU proof",
            "status": "completed", "conclusion": "success", "runner_id": 7, "runner_name": "fixture",
            "created_at": "2026-11-03T08:55:33Z", "started_at": "2026-11-03T08:55:35Z",
            "completed_at": "2026-11-03T09:34:41Z"}]}]))
        (bin_dir / "gh").write_text(textwrap.dedent("""\
            #!/bin/sh
            printf '%s\\n' "$*" >> "$DOWNLOAD_LOG"
            case "$*" in
              "api repos/Generous-Corp/vellum/actions/runs/1") echo '{"id":1,"run_attempt":1}' ;;
              "api --paginate --slurp repos/Generous-Corp/vellum/actions/runs/1/attempts/1/jobs?per_page=100")
                cat "$SOURCE_ATTEMPT" ;;
              "api --paginate --slurp repos/Generous-Corp/vellum/actions/runs/1/artifacts?"*)
                cat "$SOURCE_LISTING" ;;
              "api repos/Generous-Corp/vellum/actions/artifacts/17371043436/zip")
                cat "$SOURCE_ZIP" ;;
              "api repos/Generous-Corp/vellum/actions/artifacts/2/zip")
                cat "$SOURCE_ZIP" ;;
              *) exit 1 ;;
            esac
            """))
        (bin_dir / "gh").chmod(0o755)
        self.runner = runner
        final_coordinates = runner / "finalizer-coordinates.env"
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
               "RUNNER_TEMP": str(runner), "GITHUB_ENV": str(final_coordinates),
               "RELEASE_MATRIX": json.dumps({"include": [
                   {"platform": self.platform, "source_artifact": self.artifact_name}]}),
               "RELEASE_PLATFORM": self.platform, "SOURCE_RUN_ID": "1",
               "TRIGGER_SOURCE_COMMIT": self.commit, "TRIGGER_RELEASE_TAG": self.tag, "TRIGGER_RUN_ID": "1",
               "GITHUB_REPOSITORY": "Generous-Corp/vellum", "SOURCE_ZIP": str(source_zip),
               "SOURCE_COMMIT": self.commit, "SOURCE_ATTEMPT": str(attempt),
               "GITHUB_OUTPUT": str(self.root / "source-output"),
               "SOURCE_LISTING": str(listing), "DOWNLOAD_LOG": str(download_log)}
        validation = Path(tempfile.mkdtemp(prefix="source-validation-", dir=self.root))
        downloaded = subprocess.run(["bash", "-c", run_block(finalizer, "Download the exact source-run GPU artifact")],
                                    cwd=self.repo, capture_output=True, text=True,
                                    env=env | {"RUNNER_TEMP": str(validation)})
        self.assertEqual(downloaded.returncode, 0, downloaded.stderr)
        self.assertEqual((validation / "gpu" / self.ARCHIVE).read_bytes(),
                         (self.gpu_output / self.ARCHIVE).read_bytes())
        shutil.copyfile(validation / "trusted-source-artifact.json", trusted / "trusted-source-artifact.json")
        if replace_source:
            identity = json.loads((trusted / "trusted-source-artifact.json").read_text())
            identity["id"] = 2
            (trusted / "trusted-source-artifact.json").write_text(json.dumps(identity))
        self.source_calls = download_log
        self.source_zip = source_zip
        loaded = subprocess.run(["bash", "-c", run_block(finalizer, "Load validated release coordinates")],
                                cwd=self.repo, capture_output=True, text=True, env=env)
        self.assertEqual(loaded.returncode, 0, loaded.stderr)
        final = dict(line.split("=", 1) for line in final_coordinates.read_text().splitlines())
        self.assertEqual(final["RELEASE_VERSION"], self.version)
        self.assertEqual(final["RELEASE_TAG"], self.tag)
        self.finalizer_env = {**env, **final}
        return subprocess.run(["bash", "-c", script], cwd=self.repo, capture_output=True, text=True,
                              env=self.finalizer_env)

    def test_finalizer_refuses_a_forged_validated_artifact_id(self) -> None:
        result = self.run_finalizer(replace_source=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("validated source artifact identity differs", result.stderr)

    def test_finalizer_refuses_a_forged_validated_source_run_id(self) -> None:
        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        identity = json.loads((self.runner / "trusted" / f"vellum-trusted-sdk-validation-{self.platform}"
                               / "trusted-source-artifact.json").read_text())
        identity["source_run_id"] = 2
        path = self.runner / "trusted" / f"vellum-trusted-sdk-validation-{self.platform}" / "trusted-source-artifact.json"
        path.write_text(json.dumps(identity))
        result = subprocess.run(
            [sys.executable, "-I", "scripts/sdk_release_matrix.py", "download-source",
             "--validated", "--platform", self.platform], env=self.finalizer_env,
            cwd=self.repo, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("validated source artifact identity differs", result.stderr)

    def test_finalizer_refuses_a_validated_digest_mismatch(self) -> None:
        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.runner / "trusted" / f"vellum-trusted-sdk-validation-{self.platform}" / "trusted-source-artifact.json"
        identity = json.loads(path.read_text())
        identity["digest"] = "sha256:" + "b" * 64
        path.write_text(json.dumps(identity))
        result = subprocess.run(
            [sys.executable, "-I", "scripts/sdk_release_matrix.py", "download-source",
             "--validated", "--platform", self.platform], env=self.finalizer_env,
            cwd=self.repo, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("validated source artifact identity differs", result.stderr)

    def test_finalizer_refuses_changed_source_zip_bytes(self) -> None:
        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        with ZipFile(self.source_zip, "a") as archive:
            archive.writestr("replacement.txt", "changed")
        shutil.rmtree(self.runner / "gpu")
        result = subprocess.run(
            [sys.executable, "-I", "scripts/sdk_release_matrix.py", "download-source",
             "--validated", "--platform", self.platform], env=self.finalizer_env,
            cwd=self.repo, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("digest mismatch", result.stderr)
        self.assertFalse((self.runner / "gpu").exists())

    def test_intel_installed_receipt_passes_validation_and_finalization(self) -> None:
        import sdk_release_matrix as matrix

        self.platform = "darwin-x64"
        self.artifact_name = "vellum-gpu-macos-intel-evidence"
        self.ARCHIVE = f"vellum-sdk-{self.version}-{self.platform}.tar.gz"
        shutil.rmtree(self.gpu_output)
        shutil.rmtree(self.root / "first")
        self.write_gpu_output()
        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        validation, assess = self.validation_assessment()
        trusted = matrix.trusted_leg(self.runner, self.platform)
        name = "trusted-sdk-installed-validation.json"
        original = (trusted / name).read_text()
        for check in ("installed_x64_binaries", "installed_cli_identity"):
            with self.subTest(check=check):
                receipt = json.loads(original)
                del receipt["checks"][check]
                for directory in (validation, trusted):
                    (directory / name).write_text(json.dumps(receipt))
                with self.assertRaisesRegex(ValueError, "incomplete installed checks"):
                    assess(1)
                with self.assertRaisesRegex(ValueError, "incomplete installed checks"):
                    matrix.verify_sdk(self.runner, self.version, self.platform, self.commit)

    def test_finalizer_rejects_replaced_or_missing_provider_sidecar(self) -> None:
        import sdk_release_matrix as matrix
        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        gpu = self.runner / "gpu/darwin-arm64"
        sidecar = gpu / f"vellum-sdk-{self.version}-{self.platform}-provider.dSYM.zip"
        sidecar.write_bytes(b"replacement debug data")
        lines = [matrix.checksum_line(gpu / self.ARCHIVE)]
        lines += [matrix.checksum_line(gpu / name) for name in matrix.INSTALLERS]
        (gpu / "SHA256SUMS").write_text("".join(sorted(lines + [matrix.checksum_line(sidecar)])))
        with self.assertRaisesRegex(ValueError, "provider debug receipt differs"):
            matrix.verify_sdk(self.runner, self.version, "darwin-arm64", self.commit)
        sidecar.unlink()
        (gpu / "SHA256SUMS").write_text("".join(sorted(lines)))
        with self.assertRaises(FileNotFoundError):
            matrix.verify_sdk(self.runner, self.version, "darwin-arm64", self.commit)

    def test_finalizer_binds_both_receipt_versions_to_the_release(self) -> None:
        import sdk_release_matrix as matrix
        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        trusted = matrix.trusted_leg(self.runner, "darwin-arm64")
        matrix.verify_sdk(self.runner, self.version, "darwin-arm64", self.commit)
        for name, _, _ in matrix.RECEIPTS:
            path = trusted / name
            original = path.read_text()
            for field in ("framework_version", "cli_version"):
                with self.subTest(receipt=name, field=field):
                    record = json.loads(original)
                    record[field] = "0.0.0"
                    path.write_text(json.dumps(record))
                    try:
                        with self.assertRaisesRegex(ValueError, "version differs"):
                            matrix.verify_sdk(self.runner, self.version, "darwin-arm64", self.commit)
                    finally:
                        path.write_text(original)

    def validation_assessment(self):
        from unittest import mock

        trusted = self.runner / f"trusted/vellum-trusted-sdk-validation-{self.platform}"
        body = run_block((WORKFLOWS / "sdk-release.yml").read_text(),
                         "Rebuild trusted controls and run the complete installed journey")
        assessments = re.findall(r"python3 - <<'PY'\n(.*?)\nPY", body, re.S)
        self.assertEqual(len(assessments), 2)
        validation = self.root / "validation"
        shutil.copytree(trusted, validation)
        shutil.copytree(self.repo / "provenance", validation / "release-source-pin/provenance")
        shutil.copytree(self.gpu_output, validation / "gpu")
        fetch = dict(self.fetch_receipt)
        for field in ("archive", "manifest"):
            fetch[field] = str((validation / "pulp-view-audio").resolve() / Path(fetch[field]).name)
        (validation / "pulp-view-audio-archive.json").write_text(json.dumps(fetch))
        env = dict(os.environ, RUNNER_TEMP=str(validation), RELEASE_VERSION=self.version,
                   RELEASE_PLATFORM=self.platform, RELEASE_ARCHIVE=self.ARCHIVE, SOURCE_COMMIT=self.commit)

        def assess(index):
            with mock.patch.dict(os.environ, env):
                exec(compile(assessments[index], "trusted workflow assessment", "exec"), {})

        for index in range(2):
            assess(index)
        return validation, assess

    def test_receipt_success_requires_the_producer_checks_and_release_claims(self) -> None:
        import sdk_release_matrix as matrix

        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        validation, assess = self.validation_assessment()
        for receipt_index, (name, _, _) in enumerate(matrix.RECEIPTS):
            path = matrix.trusted_leg(self.runner, "darwin-arm64") / name
            original = path.read_text()
            good = json.loads(original)
            paths = [("ok",), ("source_tree_clean",), ("claims", "gpu_renderer")]
            paths += [("claims", "targets", "macos", "commands", k) for k in good["claims"]["targets"]["macos"]["commands"]]
            paths += ([("contamination_free",)] if "file_count" in good else
                      [("gpu_claims_required",), *(("checks", k) for k in good["checks"]),
                       ("mirror", "consumer_ran"), ("mirror", "two_providers_refused"),
                       ("mirror", "inertness", "inert"),
                       *(("mirror", "inertness", "checks", k) for k in good["mirror"]["inertness"]["checks"]), ("rmlui", "consumer_ran"), ("rmlui", "missing_package_refused")])
            cases = [(keys, bad) for keys in paths for bad in (None, False, 1, 1.0, "true")]
            cases += [(("claims", *keys), bad) for keys in ((), ("targets",), ("targets", "macos"),
                       ("targets", "macos", "commands")) for bad in (None, False, [], "claims")]
            cases += ([(("file_count",), bad) for bad in (None, True, 0, -1, 1.0)] +
                      [(("contamination_findings",), ["failure"])] if "file_count" in good else
                      [(("mirror", "inertness", "findings", "no-audio-headers"), ["failure"]),
                       (("mirror", "inertness", "findings", "plugin-view-host-exports"), []),
                       (("checks", "unknown"), True), (("mirror", "origin_commit"), "d" * 40),
                       (("mirror", "inertness", "schema"), "other"), (("mirror",), []), (("rmlui",), []),
                       (("mirror", "consumer_output"), "failed"), (("rmlui", "consumer_output"), "failed"),
                       (("mirror", "export_id"), None), (("mirror", "mirror_sha"), None),
                       (("claims", "authoring", "scenario_v1", "maximum_steps"), 1)])
            if receipt_index == 1:
                export_path = ("mirror", "inertness", "findings", "plugin-view-host-exports")
                mirror = good["mirror"]
                proof = mirror["inertness"]
                exports = proof["findings"][export_path[-1]]
                self.assertEqual(len(exports), 6)
                for index in range(len(exports)):
                    remaining = exports[:index] + exports[index + 1:]
                    cases += [(export_path, remaining), (export_path, [*remaining, remaining[0]])]
                evidence = ("mirror", "inertness", "evidence")
                cases += [(evidence, None), (evidence + ("compile_commands",), 0),
                          (evidence + ("compile_commands",), True), (evidence + ("depfiles",), 0),
                          (evidence + ("images",), {}), (evidence + ("images",), {"consumer": 1, "lib": False}),
                          (evidence + ("view_headers_in_package",), proof["evidence"]["package_headers"] + 1),
                          (evidence + ("view_audio_floor_symbols",), False)]
                debt = ("mirror", "inertness", "debts")
                cases += [(debt, None), (debt + ("vellum-header-audio-widgets-include", "compiled_by"), []),
                          (debt + ("vellum-header-audio-widgets-include", "header_in_package"), 1),
                          (("mirror", "debt_probe_includes"), []),
                          (("mirror", "inertness", "name_debts"), {}),
                          (("mirror", "inertness", "packaged_units"), [""]),
                          (("mirror", "inertness", "symbol_rule"), "unchecked")]
                wrong_origin = {**mirror, "origin_commit": "d" * 40,
                                "inertness": {**proof, "pulp_sha": "d" * 40}}
                cases.append((("mirror",), wrong_origin))
            for keys, bad in cases:
                with self.subTest(receipt=name, keys=keys, bad=bad):
                    record = json.loads(original); target = record
                    for key in keys[:-1]:
                        target = target[key]
                    if bad is None:
                        del target[keys[-1]]
                    else:
                        target[keys[-1]] = bad
                    path.write_text(json.dumps(record))
                    (validation / name).write_text(path.read_text())
                    with self.subTest(phase="finalizer"), self.assertRaises(ValueError):
                        matrix.verify_sdk(self.runner, self.version, "darwin-arm64", self.commit)
                    for index in range(receipt_index, 2):
                        with self.subTest(phase=f"validation-{index}"), self.assertRaises((ValueError, SystemExit)):
                            assess(index)
            for duplicate_index, bad in enumerate((original[:-1] + ', "ok": true}', original.replace('"gpu_renderer": true', '"gpu_renderer": false, "gpu_renderer": true'))):
                path.write_text(bad)
                (validation / name).write_text(bad)
                with self.subTest(phase="finalizer", duplicate=duplicate_index), self.assertRaises(ValueError):
                    matrix.verify_sdk(self.runner, self.version, "darwin-arm64", self.commit)
                for index in range(receipt_index, 2):
                    with self.subTest(phase=f"validation-{index}", duplicate=duplicate_index), self.assertRaises((ValueError, SystemExit)):
                        assess(index)
            path.write_text(original)
            (validation / name).write_text(original)

    def test_mirror_reports_must_name_the_committed_units_and_installed_images(self) -> None:
        import sdk_release_matrix as matrix

        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        validation, assess = self.validation_assessment()
        trusted = matrix.trusted_leg(self.runner, "darwin-arm64")
        name = "trusted-sdk-installed-validation.json"
        original = json.loads((trusted / name).read_text())
        proof = original["mirror"]["inertness"]
        images = proof["evidence"]["images"]
        units = proof["packaged_units"]
        cases = {
            "incomplete units": {"packaged_units": units[:-1]},
            "duplicate units": {"packaged_units": sorted([*units, units[0]])},
            "different export": {"export_id": "different-export"},
            "different mirror commit": {"mirror_sha": "e" * 40},
            "consumer substituted": {"evidence": {**proof["evidence"], "images": {
                **{key: val for key, val in images.items() if key != "vellum-mirror-consumer"},
                "other-consumer": images["vellum-mirror-consumer"],
            }}},
            "extra image": {"evidence": {**proof["evidence"], "images": {**images, "extraneous.a": 1}}},
        }
        for image in images.keys() - {"vellum-mirror-consumer"}:
            cases[f"missing {image}"] = {"evidence": {**proof["evidence"], "images": {
                key: val for key, val in images.items() if key != image
            }}}
        for label, changes in cases.items():
            with self.subTest(label=label):
                mirror = {**original["mirror"], "inertness": {**proof, **changes}}
                for key in ("export_id", "mirror_sha"):
                    if key in changes:
                        mirror[key] = changes[key]
                for directory in (trusted, validation):
                    (directory / name).write_text(json.dumps({**original, "mirror": mirror}))
                message = "mirror (export identity or units|inspection images)"
                with self.subTest(stage="finalizer"), self.assertRaisesRegex(ValueError, message):
                    matrix.verify_sdk(self.runner, self.version, "darwin-arm64", self.commit)
                with self.subTest(stage="validator"), self.assertRaisesRegex(ValueError, message):
                    assess(1)

    def test_a_consistent_debt_header_omission_is_refused_in_both_stages(self) -> None:
        import sdk_release_matrix as matrix

        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        validation, assess = self.validation_assessment()
        trusted = matrix.trusted_leg(self.runner, "darwin-arm64")
        name = "trusted-sdk-installed-validation.json"
        original = json.loads((trusted / name).read_text())
        mirror = original["mirror"]
        shipped = mirror["debt_probe_includes"]
        self.assertTrue(shipped)
        for key, spellings in matrix.DEBT_SPELLINGS.items():
            omitted = [header for header in shipped if header in spellings]
            if not omitted:
                continue
            with self.subTest(debt=key):
                proof = mirror["inertness"]
                debts = {**proof["debts"], key: {**proof["debts"][key], "header_in_package": False,
                                                 "compiled_by": []}}
                changed = {**mirror, "debt_probe_includes": [h for h in shipped if h not in omitted],
                           "inertness": {**proof, "debts": debts}}
                matrix.check_mirror(changed, "darwin-arm64")  # internally consistent, so only the archive can refuse it
                for directory in (trusted, validation):
                    (directory / name).write_text(json.dumps({**original, "mirror": changed}))
                message = "debt probe includes differ"
                with self.subTest(stage="finalizer"), self.assertRaisesRegex(ValueError, message):
                    matrix.verify_sdk(self.runner, self.version, "darwin-arm64", self.commit)
                with self.subTest(stage="validator"), self.assertRaisesRegex(ValueError, message):
                    assess(1)

    def test_sdk_archive_mirror_must_match_the_export_and_runtime_images(self) -> None:
        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        provenance = self.sdk_tree / "mirror/share/provenance" / Path(self.export_path).name
        export = json.loads(provenance.read_text())
        export["files"].pop()
        provider = self.sdk_tree / "lib/libvellum-skia-dawn-provider-a1b2.dylib"
        duplicate = self.sdk_tree / "mirror/lib" / provider.name
        for path, replacement, message in (
            (provenance, json.dumps(export).encode(), "SDK archive mirror export receipt differs"),
            (provider, None, "SDK mirror inspection images differ"),
            (duplicate, provider.read_bytes(), "duplicate image basenames"),
        ):
            with self.subTest(path=path.name):
                original = path.read_bytes() if path.exists() else None
                if replacement is None:
                    path.unlink()
                else:
                    path.write_bytes(replacement)
                self.rewrite_gpu_archive("web/manifest.json", self.manifest)
                if original is None:
                    path.unlink()
                else:
                    path.write_bytes(original)
                for leftover in ("runner", "bin"):
                    shutil.rmtree(self.root / leftover)
                result = self.run_finalizer()
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(message, result.stderr)

    def test_view_audio_fetch_receipt_must_match_the_complete_descriptor(self) -> None:
        import sdk_release_matrix as matrix

        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        validation, assess = self.validation_assessment()
        filename = "pulp-view-audio-archive.json"
        paths = [matrix.trusted_leg(self.runner, "darwin-arm64") / filename, validation / filename]
        originals = [json.loads(path.read_text()) for path in paths]
        run_id = self.fetch_receipt["workflow_run_id"]
        cases = [(key, None) for key in self.fetch_receipt.keys() - {"schema", "source_sha"}]
        cases += [("archive", "unqualified.a"), ("archive", "/pulp-view-audio/other.a"),
                  ("archive_sha256", "d" * 64), ("workflow_run_id", str(run_id)),
                  ("workflow_run_id", run_id + 1), ("workflow_run_id", float(run_id)),
                  ("workflow_run_id", True), ("manifest", "/other/manifest.json"),
                  ("extra", "value")]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                for path, original in zip(paths, originals):
                    changed = dict(original)
                    if value is None:
                        del changed[key]
                    else:
                        changed[key] = value
                    path.write_text(json.dumps(changed))
                with self.subTest(stage="finalizer"), self.assertRaisesRegex(ValueError, "view-audio fetch receipt"):
                    matrix.verify_sdk(self.runner, self.version, "darwin-arm64", self.commit)
                with self.subTest(stage="validator"), self.assertRaisesRegex(ValueError, "view-audio fetch receipt"):
                    assess(1)

    def test_both_fetch_receipts_bind_the_committed_descriptor_bytes(self) -> None:
        import sdk_release_matrix as matrix

        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        validation, assess = self.validation_assessment()
        platform = "darwin-arm64"
        descriptor_name = "provenance/mirror/pulp-view-audio-archive.json"
        filename = "pulp-view-audio-archive.json"
        for root, source, trusted, verify in (
            (validation, validation / "gpu", validation, lambda: assess(1)),
            (self.runner, self.runner / "gpu" / platform, matrix.trusted_leg(self.runner, platform),
             lambda: matrix.verify_sdk(self.runner, self.version, platform, self.commit)),
        ):
            with self.subTest(root=root.name):
                descriptor_path = root / "release-source-pin" / descriptor_name
                original = descriptor_path.read_bytes()
                descriptor = json.loads(original)
                digest = descriptor["manifest"]["sha256"]
                changed = "0" if digest[0] != "0" else "1"
                for data in (original.replace(digest.encode(), (changed + digest[1:]).encode()), original + b"\n"):
                    descriptor_path.write_bytes(data)
                    with self.assertRaisesRegex(ValueError, "view-audio fetch receipt"):
                        verify()
                    for directory in (source, trusted):
                        path = directory / filename
                        receipt = path.read_bytes()
                        path.write_text(json.dumps({
                            **json.loads(receipt), "descriptor_sha256": hashlib.sha256(data).hexdigest(),
                        }))
                        try:
                            with self.assertRaisesRegex(ValueError, "view-audio fetch receipt"):
                                verify()
                        finally:
                            path.write_bytes(receipt)
                descriptor_path.write_bytes(original)
                verify()

    def test_identical_incomplete_trust_records_are_not_verified_trust(self) -> None:
        for text in ("{}", '{"platforms": []}', '{"schema": "vellum.release-trust.v1"}'):
            with self.subTest(text):
                self.trust_text = text
                for leftover in ("runner", "bin"):
                    shutil.rmtree(self.root / leftover, ignore_errors=True)
                result = self.run_finalizer()
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("release trust", result.stderr)

    def test_a_failed_wrongly_schemed_or_repeated_receipt_is_not_published(self) -> None:
        for name, edits, repeat in (
            ("failed receipt", {"ok": False}, False),
            ("no success field", {"ok": None}, False),
            ("other schema", {"schema": "vellum.other.v1"}, False),
            ("repeated member", {}, True),
        ):
            with self.subTest(name):
                self.receipt_edits, self.receipt_repeat = edits, repeat
                for leftover in ("runner", "bin"):
                    shutil.rmtree(self.root / leftover, ignore_errors=True)
                result = self.run_finalizer()
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertFalse((self.runner / "trusted/SHA256SUMS").exists())

    def test_repeated_members_in_the_web_evidence_or_manifest_are_refused(self) -> None:
        evidence = self.gpu_output / "web-payload.json"
        evidence.write_text(evidence.read_text()[:-1] + ', "backend": "other"}')
        result = self.run_finalizer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("duplicate key", result.stderr)

    def test_a_repeated_member_in_the_archived_manifest_is_refused(self) -> None:
        # The repeated values agree, so only the parser can tell it from a clean manifest.
        text = json.dumps(self.manifest)
        data = (text[:-1] + ', ' + text[1:text.index(",")]  + "}").encode()
        self.rewrite_gpu_archive("web/manifest.json", data)
        result = self.run_finalizer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("duplicate key", result.stderr)

    def test_trusted_checksums_match_the_gpu_run_byte_for_byte(self) -> None:
        source = (self.gpu_output / "SHA256SUMS").read_bytes()
        # The GPU run covers the archive, provider sidecar, and both installer files.
        self.assertEqual(
            sorted(line.split("  ", 1)[1] for line in source.decode("ascii").splitlines()),
            sorted([self.ARCHIVE,
                    f"vellum-sdk-{self.version}-{self.platform}-provider.dSYM.zip",
                    "install.sh", "install_core.py"]))
        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.runner / "trusted/SHA256SUMS").read_bytes(), source)
        self.assertEqual(
            json.loads((self.runner / "trusted/vellum-trusted-sdk-validation-darwin-arm64/web-payload.json").read_text()),
            self.evidence)

    def test_validation_materializes_only_a_full_commit_and_a_valid_receipt_path(self) -> None:
        workflow = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        script = run_block(workflow, "Materialize the release source's view-audio pin")
        (self.repo / "scripts/sdk_release_matrix.py").symlink_to(ROOT / "scripts/sdk_release_matrix.py")

        def materialize(source: str, runner: Path) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["/bin/bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                cwd=self.repo, capture_output=True, text=True,
                env={**os.environ, "SOURCE_COMMIT": source, "RUNNER_TEMP": str(runner)},
            )

        runner = self.root / "valid-pin"
        result = materialize(self.commit, runner)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((runner / "release-source-pin" / self.export_path).read_bytes(),
                         (self.repo / self.export_path).read_bytes())

        runner = self.root / "invalid-commit-pin"
        result = materialize("HEAD", runner)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("SOURCE_COMMIT is not a full commit", result.stderr)
        self.assertFalse(runner.exists())

        for width in (39, 41, 63, 65):
            result = materialize("a" * width, self.root / f"width-{width}-pin")
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("SOURCE_COMMIT is not a full commit", result.stderr)
        for width in (40, 64):
            result = materialize("a" * width, self.root / f"width-{width}-pin")
            self.assertNotIn("SOURCE_COMMIT is not a full commit", result.stderr)

        index_path = Path("provenance/mirror/receipts/index.json")
        index_file = self.repo / index_path
        index = json.loads(index_file.read_text())
        index["receipts"][-1] = "provenance/mirror/pulp-view-audio-archive.json"
        index_file.write_text(json.dumps(index))
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
             "commit", "-qm", "Set an invalid export receipt path", "--", str(index_path)],
            cwd=self.repo, check=True,
        )
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()
        runner = self.root / "invalid-receipt-pin"
        result = materialize(commit, runner)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("has an invalid export receipt path", result.stderr)
        self.assertFalse((runner / "release-source-pin" / index["receipts"][-1]).exists())

    def test_finalizer_materializes_the_export_from_the_validated_commit(self) -> None:
        export = self.repo / self.export_path
        committed = export.read_bytes()
        export.write_text("{}")
        result = self.run_finalizer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.runner / "release-source-pin" / self.export_path).read_bytes(), committed)

    def test_source_checksums_with_crlf_are_refused(self) -> None:
        sums = self.gpu_output / "SHA256SUMS"
        sums.write_bytes(sums.read_bytes().replace(b"\n", b"\r\n"))
        result = self.run_finalizer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("darwin-arm64 source checksums differ", result.stderr)
        self.assertFalse((self.runner / "trusted/SHA256SUMS").exists())

    def test_an_archive_other_than_the_verified_one_is_refused(self) -> None:
        # The source artifact is self-consistent, but its archive is not the
        # one the validation job verified and installed.
        self.verified_sha = "1" * 64
        result = self.run_finalizer()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.runner / "trusted/SHA256SUMS").exists())

    def test_a_web_manifest_outside_the_payload_root_is_refused(self) -> None:
        self.rewrite_gpu_archive("sdk/web/manifest.json", self.manifest)
        result = self.run_finalizer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SDK archive web manifest coverage differs", result.stderr)

    def test_a_boolean_web_file_size_cannot_equal_an_integer(self) -> None:
        evidence = self.gpu_output / "web-payload.json"
        value = json.loads(evidence.read_text())
        self.assertIs(type(value["files"]["index.html"]["size"]), int)
        value["files"]["index.html"]["size"] = True
        evidence.write_text(json.dumps(value))
        result = self.run_finalizer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("published web payload evidence differs from SDK archive", result.stderr)
        self.assertFalse((self.runner / "trusted/vellum-trusted-sdk-validation-darwin-arm64/web-payload.json").exists())

    def test_a_payload_without_the_view_library_is_refused(self) -> None:
        without = {key: value for key, value in self.manifest.items() if key != "view"}
        for manifest, message in ((without, "web payload evidence fields differ"),
                                  ({**without, "view": {}}, "web payload evidence has no View library")):
            with self.subTest(message):
                self.rewrite_gpu_archive("web/manifest.json", manifest)
                (self.gpu_output / "web-payload.json").write_text(
                    json.dumps({**manifest, "output": self.evidence["output"]}))
                for leftover in ("runner", "bin"):
                    shutil.rmtree(self.root / leftover, ignore_errors=True)
                result = self.run_finalizer()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

    def test_a_web_manifest_that_differs_from_the_evidence_is_refused(self) -> None:
        self.rewrite_gpu_archive("web/manifest.json", {**self.manifest, "backend": "other"})
        result = self.run_finalizer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("published web payload evidence differs from SDK archive", result.stderr)

    def test_a_forged_gpu_checksum_line_is_refused(self) -> None:
        sums = self.gpu_output / "SHA256SUMS"
        lines = sums.read_text().splitlines()
        forged = ["0" * 64 + "  install.sh" if line.endswith("  install.sh") else line
                  for line in lines]
        self.assertNotEqual(forged, lines)
        sums.write_text("\n".join(forged) + "\n")
        result = self.run_finalizer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("darwin-arm64 source checksums differ", result.stderr)

    def test_an_archive_only_gpu_checksum_file_is_refused(self) -> None:
        sums = self.gpu_output / "SHA256SUMS"
        only = [line for line in sums.read_text().splitlines() if line.endswith(self.ARCHIVE)]
        sums.write_text("\n".join(only) + "\n")
        result = self.run_finalizer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("darwin-arm64 source checksums differ", result.stderr)

    def test_a_changed_installer_is_refused(self) -> None:
        (self.gpu_output / "install_core.py").write_text("print('other')\n")
        result = self.run_finalizer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("darwin-arm64 source installer differs: install_core.py", result.stderr)


class DestroyedMergeGroupStepTests(unittest.TestCase):
    """The proof stops, failing, only when three answers in a row say its
    merge group's ref is gone or names another commit, main does not contain
    the commit, and VELLUM_DESTROYED_GROUP_STOP is `enforce`; until then it
    says it would stop. Any other answer runs the proof."""

    STEP = "Stop a proof whose merge group no longer exists"
    SHA = "a" * 40
    OTHER = "b" * 40
    TOKEN = "token-that-must-not-reach-argv"
    REF = "refs/heads/gh-readonly-queue/main/pr-983-" + "c" * 40
    CURL = textwrap.dedent("""\
        #!/bin/sh
        out=""; prev=""; url=""
        for arg in "$@"; do
          [ "$prev" = "--output" ] && out="$arg"
          prev="$arg"; url="$arg"
        done
        echo "curl $*" >> "$CALLS"
        cat >> "$STDIN_SEEN"
        case "$url" in
          */compare/*) file="$COMPARE" ;;
          *) file="$RESPONSES" ;;
        esac
        line="$(head -n 1 "$file")"
        tail -n +2 "$file" > "$file.next"; mv "$file.next" "$file"
        set -- $line
        [ "$1" = fail ] && exit 7
        case "${2:-}" in
          "") : > "$out" ;;
          garbage) echo "not json" > "$out" ;;
          noobject) echo '{"message": "x"}' > "$out" ;;
          ahead|behind|identical|diverged) printf '{"status":"%s"}' "$2" > "$out" ;;
          *) printf '{"object":{"sha":"%s"}}' "$2" > "$out" ;;
        esac
        printf '%s' "$1"
        """)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, body in (("curl", self.CURL), ("sleep", "#!/bin/sh\necho sleep >> \"$CALLS\"\n")):
            (self.bin / name).write_text(body, encoding="utf-8")
            (self.bin / name).chmod(0o755)
        self.temp = self.root / "runner-temp"
        self.temp.mkdir()
        self.script = self.root / "step.sh"
        subprocess.run([sys.executable, "-I", str(ROOT / "scripts/extract_workflow_step.py"),
                        "--workflow", str(WORKFLOWS / "gpu-macos.yml"), "--job", "gpu-macos-arm64",
                        "--step", self.STEP, "--output", str(self.script)], check=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def stop(self, *responses: str, compare: tuple[str, ...] = ("200 ahead",), mode: str = "enforce",
             ref: str | None = None, sha: str | None = None) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        for name, lines in (("responses", responses), ("compare", compare)):
            (self.root / name).write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        for name in ("calls", "stdin"):
            (self.root / name).write_text("", encoding="utf-8")
        # /bin/bash is the shell Actions runs a macOS step with (3.2 there).
        bash = "/bin/bash" if Path("/bin/bash").exists() else "bash"
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "CALLS": str(self.root / "calls"),
               "STDIN_SEEN": str(self.root / "stdin"), "RESPONSES": str(self.root / "responses"),
               "COMPARE": str(self.root / "compare"), "RUNNER_TEMP": str(self.temp),
               "GH_TOKEN": self.TOKEN, "QUEUE_REF": ref or self.REF, "GROUP_SHA": sha or self.SHA,
               "STOP_MODE": mode, "GITHUB_API_URL": "https://api.github.invalid",
               "GITHUB_REPOSITORY": "Generous-Corp/vellum"}
        done = subprocess.run([bash, "--noprofile", "--norc", "-e", "-o", "pipefail", str(self.script)],
                              env=env, stdin=subprocess.DEVNULL, text=True, capture_output=True,
                              check=False, timeout=60)
        self.assertEqual(list(self.temp.iterdir()), [], "the step leaves nothing in RUNNER_TEMP")
        return done, (self.root / "calls").read_text(encoding="utf-8").splitlines()

    def kinds(self, calls: list[str]) -> list[str]:
        return ["compare" if "/compare/main..." in call else "ref" if call.startswith("curl") else call
                for call in calls]

    def test_a_live_group_runs_its_proof(self) -> None:
        done, calls = self.stop(f"200 {self.SHA}")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("is live", done.stdout)
        self.assertEqual(self.kinds(calls), ["ref"])
        self.assertIn("/repos/Generous-Corp/vellum/git/ref/heads/gh-readonly-queue/main/pr-983-", calls[0])

    def test_a_destroyed_group_stops_its_proof_with_a_failure(self) -> None:
        for answers in (("404",) * 3, (f"200 {self.OTHER}",) * 3, ("404", f"200 {self.OTHER}", "404")):
            for relation in ("200 ahead", "200 diverged"):
                with self.subTest(answers=answers, relation=relation):
                    done, calls = self.stop(*answers, compare=(relation,))
                    self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                    self.assertIn(f"::error::merge group {self.SHA} no longer exists", done.stdout)
                    self.assertEqual(self.kinds(calls), ["ref", "sleep", "ref", "sleep", "ref", "compare"])

    def test_until_enforced_it_only_says_it_would_stop(self) -> None:
        for mode in ("", "warn", "ENFORCE"):
            with self.subTest(mode=mode):
                done, _ = self.stop("404", "404", "404", mode=mode)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("::warning::would stop: merge group " + self.SHA, done.stdout)
                self.assertNotIn("::error::", done.stdout)

    def test_fewer_than_three_answers_are_not_enough(self) -> None:
        for answers in (("404", f"200 {self.SHA}"), (f"200 {self.OTHER}", "404", f"200 {self.SHA}")):
            with self.subTest(answers=answers):
                done, calls = self.stop(*answers)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn("compare", self.kinds(calls))

    def test_a_rerun_after_the_group_landed_runs_the_proof(self) -> None:
        for relation in ("200 behind", "200 identical"):
            with self.subTest(relation=relation):
                done, _ = self.stop("404", "404", "404", compare=(relation,))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("is already in main; the proof runs", done.stdout)

    def test_an_unclear_answer_runs_the_proof(self) -> None:
        cases = [((answer,), ("200 ahead",)) for answer in ("500", "fail", "200 garbage", "200 noobject", "403", "429")]
        cases += [(("404", "502"), ("200 ahead",))]
        cases += [(("404",) * 3, (relation,)) for relation in ("500", "fail", "200 garbage", "200 noobject")]
        for answers, compare in cases:
            with self.subTest(answers=answers, compare=compare):
                done, _ = self.stop(*answers, compare=compare)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("the proof runs", done.stdout)

    def test_a_sha256_group_is_judged_like_a_sha1_group(self) -> None:
        group, other = "d" * 64, "e" * 64
        ref = "refs/heads/gh-readonly-queue/main/pr-983-" + group
        done, calls = self.stop(f"200 {group}", ref=ref, sha=group)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("is live", done.stdout)
        self.assertEqual(self.kinds(calls), ["ref"])
        # A destroyed group is recognised only if the 64-hex answer is read as a SHA.
        done, calls = self.stop(*(f"200 {other}",) * 3, ref=ref, sha=group)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"::error::merge group {group} no longer exists", done.stdout)
        self.assertEqual(self.kinds(calls), ["ref", "sleep", "ref", "sleep", "ref", "compare"])

    def test_an_object_id_between_the_two_widths_is_not_a_group(self) -> None:
        for length in (39, 41, 63, 65):
            with self.subTest(length=length):
                bad = "d" * length
                done, calls = self.stop("404", "404", "404", sha=bad)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("GROUP_SHA has an unexpected form", done.stdout)
                self.assertEqual(calls, [])
                done, calls = self.stop(ref="refs/heads/gh-readonly-queue/main/pr-983-" + bad)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(calls, [])

    def test_a_ref_that_is_not_a_queue_ref_runs_the_proof_without_asking(self) -> None:
        done, calls = self.stop(ref="refs/heads/main")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(calls, [])

    def test_the_token_reaches_curl_on_stdin_only(self) -> None:
        done, calls = self.stop("404", "404", "404")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertFalse(any(self.TOKEN in call for call in calls))
        self.assertIn(f'header = "Authorization: Bearer {self.TOKEN}"',
                      (self.root / "stdin").read_text(encoding="utf-8"))

    def test_the_stop_reads_as_a_defect_not_infrastructure(self) -> None:
        # gpu_proof_guard.py retries a run once when its failure looks like
        # infrastructure; the stop must never look like that.
        spec = importlib.util.spec_from_file_location("gpu_proof_guard", ROOT / "scripts/gpu_proof_guard.py")
        assert spec and spec.loader
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        self.assertEqual(guard.DESTROYED_GROUP_STEP, self.STEP)
        for answers in (("404",) * 3, (f"200 {self.OTHER}",) * 3):
            done, _ = self.stop(*answers)
            self.assertEqual(done.returncode, 1)
            log = done.stdout + "##[error]Process completed with exit code 1.\n"
            self.assertFalse(any(rule.search(log) for rule in guard.INFRA_SIGNATURES), log)

    def test_it_is_the_first_step_and_a_stop_uploads_no_evidence(self) -> None:
        steps = gpu_steps("gpu-macos-arm64")
        self.assertEqual(next(iter(steps)), self.STEP)
        self.assertIn("id: destroyed-group", steps[self.STEP])
        self.assertIn("if: github.event_name == 'merge_group'", steps[self.STEP])
        self.assertIn("STOP_MODE: ${{ vars.VELLUM_DESTROYED_GROUP_STOP }}", steps[self.STEP])
        self.assertIn("&& steps.destroyed-group.outcome != 'failure'", steps["Upload retained GPU evidence"])


# A `[[ ... ]]` or `(( ... ))` test that fails does not stop a script under
# `set -e` in bash before 4.1, and Actions runs every macOS job's steps with
# /bin/bash, which is 3.2 on macOS. A test whose failure only `set -e` would
# catch (a statement of its own, or the last command of an && or || list,
# redirected or not) stops the step on Linux and checks nothing on a Mac. A
# test followed by && stops nothing on any bash. Every guard states its exit:
# `[[ ... ]] || { echo "::error::..."; exit 1; }`.
#
# The reader below is a small shell lexer, not a parser, and it fails closed:
# quoting and comments are tracked before continuations and heredoc markers;
# every heredoc body is read as shell, whatever reads it; and a run script it
# cannot follow (an unterminated quote, a quoted run: value split over lines,
# a folded run: value holding a test) is reported rather than skipped.
SHELL_TEST = re.compile(r"\[\[[ \t](?:[^\]]|\](?!\]))*[ \t]\]\]"
                        r"|(?<![$\w])\(\((?:[^()]|\([^()]*\))*\)\)")
MASKED_TEST = re.compile(r"^\x00(\d+)\x00(?:\s+\d*[<>]&?\S+)*$")
CONDITION_LIST = re.compile(r"^(?:if|elif|while|until|for|!)\b")
LIST_PREFIX = re.compile(r"^(?:then|do|else|\{|\(|[^\s()$]+\))\s+")
TESTISH = re.compile(r"\[\[|\(\(")


def decode_yaml_scalar(value: str) -> str | None:
    """The text of a one-line YAML scalar: plain, single- or double-quoted.
    None for a quoted scalar that does not close on its line."""
    if not value or value[0] not in "'\"":
        return value
    quote, body = value[0], value[1:]
    if quote == "'":
        match = re.fullmatch(r"((?:[^']|'')*)'\s*(?:#.*)?", body)
        return match.group(1).replace("''", "'") if match else None
    match = re.fullmatch(r'((?:[^"\\]|\\.)*)"\s*(?:#.*)?', body)
    if not match:
        return None
    escapes = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "/": "/", "0": "\0", " ": " "}
    return re.sub(r"\\(.)", lambda m: escapes.get(m.group(1), m.group(0)), match.group(1))


def run_scripts(text: str) -> list[list[tuple[int, str]]]:
    """Each `run:` script in a workflow, as (line number, line) pairs. A run
    value the reader cannot decode becomes a script of one line that reads
    `\\x01` and the reason, which unguarded_tests reports."""
    lines = text.splitlines()
    scripts: list[list[tuple[int, str]]] = []
    index = 0
    while index < len(lines):
        block = re.match(r"^(\s*)(?:-\s+)?run:\s*([|>])[-+0-9]*\s*(?:#.*)?$", lines[index])
        inline = re.match(r"^\s*(?:-\s+)?run:\s*(\S.*)$", lines[index])
        if block:
            indent = len(block.group(1))
            body: list[tuple[int, str]] = []
            cursor = index + 1
            while cursor < len(lines) and (not lines[cursor].strip()
                                           or indent_of(lines[cursor]) > indent):
                body.append((cursor + 1, lines[cursor]))
                cursor += 1
            if block.group(2) == ">" and any(TESTISH.search(line) for _, line in body):
                body = [(index + 1, "\x01a folded run: value holding a test; write it as `run: |`")]
            scripts.append(body)
            index = cursor
            continue
        if inline:
            value = decode_yaml_scalar(inline.group(1).strip())
            scripts.append([(index + 1, value if value is not None else
                             "\x01a quoted run: value that does not close on its line")])
        index += 1
    return scripts


def lex_line(line: str, quote: str) -> tuple[str, str, bool, list[tuple[str, bool]]]:
    """One physical line, read from quoting state `quote` ("", "'" or "\\"").

    Returns the line with comments removed and quoted text replaced by Q, the
    quoting state at its end, whether it ends in an unquoted backslash, and
    the heredoc delimiters it opens as (word, strip leading tabs)."""
    out: list[str] = []
    heredocs: list[tuple[str, bool]] = []
    i, n = 0, len(line)
    while i < n:
        char = line[i]
        if quote == "'":
            if char == "'":
                quote = ""
            i += 1
            continue
        if quote == '"':
            if char == "\\" and i + 1 < n:
                i += 2
                continue
            if char == '"':
                quote = ""
            i += 1
            continue
        if char == "\\":
            if i + 1 == n:
                return "".join(out), quote, True, heredocs
            out.append(line[i:i + 2])
            i += 2
            continue
        if char in "'\"":
            quote = char
            out.append("Q")
            i += 1
            continue
        if char == "#" and (i == 0 or line[i - 1] in " \t;&|()"):
            break
        if line.startswith("<<", i) and not line.startswith("<<<", i):
            match = re.match(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2", line[i:])
            if match:
                heredocs.append((match.group(3), match.group(1) == "-"))
                out.append(" HEREDOC ")
                i += match.end()
                continue
        out.append(char)
        i += 1
    return "".join(out), quote, False, heredocs


def shell_commands(body: list[tuple[int, str]]) -> tuple[list[tuple[int, str, str]], list[tuple[int, str]]]:
    """A script's commands as (first line number, lexed text, raw text), with
    every heredoc body read as a script of its own, and the places the lexer
    could not follow, as (line number, reason)."""
    commands: list[tuple[int, str, str]] = []
    problems: list[tuple[int, str]] = []
    lexed, raw, start, quote = "", "", 0, ""
    pending: list[tuple[str, bool]] = []
    cursor = 0
    while cursor < len(body):
        number, line = body[cursor]
        cursor += 1
        if line.startswith("\x01"):
            problems.append((number, line[1:]))
            continue
        if not lexed and not raw:
            start = number
        text, quote, continued, opened = lex_line(line.strip(), quote)
        pending += opened
        piece = line.strip()[:-1].rstrip() if continued else line.strip()
        raw = f"{raw} {piece}" if raw else piece
        lexed = f"{lexed} {text.strip()}" if lexed else text.strip()
        if quote or continued or re.search(r"(?:&&|\|\||\|)$", lexed) or lexed.count("[[") > lexed.count("]]"):
            continue
        commands.append((start, lexed, raw))
        lexed, raw = "", ""
        for word, strip_tabs in pending:
            inner: list[tuple[int, str]] = []
            while cursor < len(body):
                inner_number, inner_line = body[cursor]
                cursor += 1
                candidate = inner_line.strip() if strip_tabs else inner_line.strip(" ")
                if candidate.strip() == word:
                    break
                inner.append((inner_number, inner_line))
            else:
                problems.append((start, f"heredoc {word} never ends"))
            more_commands, more_problems = shell_commands(inner)
            commands += more_commands
            problems += more_problems
        pending = []
    if quote or lexed:
        problems.append((start, "the script ends inside a quote or a continued command"))
    return commands, problems


def unguarded_tests(text: str) -> list[tuple[int, str]]:
    """Every `[[ ... ]]` or `(( ... ))` in a workflow's run scripts whose
    failure stops nothing on macOS's bash 3.2, as (line number, the command
    it is in), and every place the reader could not follow, as (line number,
    the reason). Tests in an if, elif, while, until or for condition, after
    `!`, or followed by `||` are not reported."""
    found: list[tuple[int, str]] = []
    for body in run_scripts(text):
        commands, problems = shell_commands(body)
        found += [(number, f"cannot lint: {reason}") for number, reason in problems]
        for number, line, raw in commands:
            tests: list[str] = []

            def mask(match: re.Match[str]) -> str:
                tests.append(match.group(0))
                return f"\x00{len(tests) - 1}\x00"

            masked = SHELL_TEST.sub(mask, line)
            for statement in re.split(r";;|;|\bthen\b|\bdo\b|\belse\b", masked):
                statement = statement.strip()
                while (shorter := LIST_PREFIX.sub("", statement, count=1).strip()) != statement:
                    statement = shorter
                statement = statement.rstrip("}) ").strip()
                if not statement or CONDITION_LIST.match(statement):
                    continue
                parts = re.split(r"(&&|\|\|)", statement)
                items, operators = [part.strip() for part in parts[0::2]], parts[1::2]
                for position, item in enumerate(items):
                    if not MASKED_TEST.match(item):
                        continue
                    after = operators[position] if position < len(operators) else None
                    if after == "||":
                        continue
                    found.append((number, " ".join(raw.split())))
    return found


def explicit_guards(text: str) -> list[tuple[int, str]]:
    """Every `[[ ... ]] || { echo "::error::..."; exit 1; }` guard, as
    (line number, the guard statement without any case pattern or `;;`)."""
    found = []
    for body in run_scripts(text):
        for number, line in body:
            match = re.search(r"(\[\[ (?:[^\]]|\](?!\]))* \]\] \|\| \{ echo \"::error::[^\"]*\"; exit 1; \})", line)
            if match:
                found.append((number, match.group(1)))
    return found


def release_path_workflows() -> list[str]:
    """The workflows scripts/release_dry_run.py names as release paths."""
    source = (ROOT / "scripts/release_dry_run.py").read_text(encoding="utf-8")
    paths = source.split("RELEASE_PATHS = (", 1)[1].split(")", 1)[0]
    return re.findall(r'"\.github/workflows/([^"]+)"', paths)


# Bare guards in jobs whose exact steps check_release_policy.py pins in
# RUN_ALLOWLIST. The base branch's copy of that check judges every pull
# request, so these steps change in two: RUN_ALLOWLIST already lists each job's
# explicit-form sequence as a second variant, and the change that rewrites the
# steps removes these entries and the old variants. Each entry is a workflow
# and a line as written, with how many times the line stands bare there.
PINNED_BARE_GUARDS: dict[tuple[str, str], int] = {
    ("release-policy.yml", '[[ "$BASE_SHA" =~ ^[0-9a-f]{40}$ ]]'): 1,
    ("release-tag.yml", '[[ "$run" == true || "$run" == false ]]'): 1,
    ("release-tag.yml", '[[ "$commit" =~ ^[0-9a-f]{40}$ ]]'): 2,
    ("release-tag.yml", r'[[ "$tag" =~ ^dry-run/(v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*))'
                        r'/[1-9][0-9]*-[1-9][0-9]*$ ]]'): 1,
    ("version-at-land.yml", r'bump) [[ "$version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] ;;'): 1,
    ("version-at-land.yml", '[[ "$main" =~ ^[0-9a-f]{40}$ ]]'): 1,
    ("version-at-land.yml", '[[ -z "$number" || "$number" =~ ^[0-9]+$ ]]'): 1,
    ("version-at-land.yml", '[[ "$MAIN" =~ ^[0-9a-f]{40}$ ]]'): 1,
    ("version-at-land.yml", r'[[ "$VERSION" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]'): 1,
    ("version-at-land.yml", '[[ -z "$NUMBER" || "$NUMBER" =~ ^[0-9]+$ ]]'): 1,
}


class BareBracketGuardTests(unittest.TestCase):
    def test_no_workflow_guard_relies_on_set_e_for_a_bracket_test(self) -> None:
        problems = []
        pinned: dict[tuple[str, str], int] = {}
        for name, text in workflow_and_action_texts().items():
            for number, line in unguarded_tests(text):
                key = (Path(name).name, line)
                if key in PINNED_BARE_GUARDS:
                    pinned[key] = pinned.get(key, 0) + 1
                else:
                    problems.append(f"{name}:{number}: {line}")
        self.assertEqual(problems, [], "write each guard as "
                         "`[[ ... ]] || { echo \"::error::...\"; exit 1; }`:\n" + "\n".join(problems))
        # An entry no longer found bare, or found more often, is stale.
        self.assertEqual(pinned, PINNED_BARE_GUARDS)

    def test_a_planted_unguarded_test_is_found_in_every_position(self) -> None:
        # The control: each form whose failure falls through on bash 3.2, or
        # on every bash, is reported, wherever bash reads it (a heredoc body,
        # after a quoted `<<` marker or a comment ending in `\`, a decoded YAML
        # scalar); condition lists, `!`, `|| ...`, the explicit guard,
        # arithmetic expansion and quoted text are not; and a script the
        # reader cannot follow is reported, not skipped.
        workflow = textwrap.dedent("""\
            jobs:
              j:
                steps:
                  - run: |
                      set -euo pipefail
                      [[ "$A" =~ ^[0-9]+$ ]]
                      true; [[ "$B" == x ]]
                      case "$C" in
                        y) [[ "$D" == y ]] ;;
                      esac
                      if true; then [[ "$E" == e ]]; fi
                      if [[ "$F" == f ]]; then :; fi
                      [[ "$G" == g ]] || echo g
                      [[ "$H" == h ]] || { echo "::error::H has an unexpected form"; exit 1; }
                      ! [[ "$I" == i ]]
                      true &&
                        [[ "$J" == j ]]
                      bash <<'EOF'
                      [[ "$K" == k ]]
                      EOF
                      false || [[ "$M" == m ]]
                      [[ "$N" == n ]] 2>/dev/null
                      [[ "$O" == \\
                        o ]]
                      (( P > 0 ))
                      [[ "$R" == r ]] && echo r
                      while (( S < 3 )); do S=$(( S + 1 )); done
                      for (( T = 0; T < 2; T++ )); do :; done
                      if [[ "$U" == u ]] && [[ "$V" == v ]]; then :; fi
                      ((i++))
                      [[\t"$X" == x\t]]
                      echo '<<EOF' "[[ quoted ]]"
                      [[ "$Y" == y ]]
                      # a comment that ends in a backslash \\
                      [[ "$Z" == z ]]
                      echo "it's (( fine ))"
                  - run: | # a comment on the block header
                      [[ "$W" == w ]]
                  - run: '[[ "$L" == l ]]'
                  - run: "[[ \\"$Q\\" == q ]]"
                  - run: "[[ unclosed
                  - run: >
                      [[ "$F2" == f ]]
            """).replace("\\t", "\t")
        found = [line for _, line in unguarded_tests(workflow)]
        self.assertEqual(found, ['[[ "$A" =~ ^[0-9]+$ ]]', 'true; [[ "$B" == x ]]',
                                 'y) [[ "$D" == y ]] ;;', 'if true; then [[ "$E" == e ]]; fi',
                                 'true && [[ "$J" == j ]]', '[[ "$K" == k ]]',
                                 'false || [[ "$M" == m ]]',
                                 '[[ "$N" == n ]] 2>/dev/null', '[[ "$O" == o ]]', '(( P > 0 ))',
                                 '[[ "$R" == r ]] && echo r', '((i++))', '[[ "$X" == x ]]',
                                 '[[ "$Y" == y ]]', '[[ "$Z" == z ]]', '[[ "$W" == w ]]',
                                 '[[ "$L" == l ]]', '[[ "$Q" == q ]]',
                                 'cannot lint: a quoted run: value that does not close on its line',
                                 'cannot lint: a folded run: value holding a test; write it as `run: |`'])

    def test_a_yaml_workflow_is_linted_too(self) -> None:
        # Actions loads .github/workflows/*.yaml as well as *.yml; the lint's
        # file list must reach one.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/planted.yaml").write_text(
                "jobs:\n  j:\n    steps:\n      - run: |\n          [[ \"$Y\" == y ]]\n", encoding="utf-8")
            texts = workflow_and_action_texts(root)
            self.assertEqual(list(texts), [".github/workflows/planted.yaml"])
            self.assertEqual([line for _, line in unguarded_tests(texts[".github/workflows/planted.yaml"])],
                             ['[[ "$Y" == y ]]'])

    def test_every_guard_stops_the_step_under_the_mac_runner_shell(self) -> None:
        # Each explicit guard, as written in its workflow, run the way Actions
        # runs a macOS step (/bin/bash, which is 3.2 there) with every variable
        # it tests set to a malformed value: the step must stop at the guard.
        bash = "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")
        self.assertIsNotNone(bash)
        release = set(release_path_workflows())
        self.assertIn("sdk-release.yml", release)
        count = 0
        for path in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]):
            for number, guard in explicit_guards(path.read_text(encoding="utf-8")):
                count += 1
                with self.subTest(workflow=path.name, line=number, release_path=path.name in release):
                    names = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", guard))
                    env = {"PATH": "/usr/bin:/bin", **{name: "not/a-valid../value" for name in names},
                           "RUNNER_TEMP": "/nonexistent/runner-temp"}
                    done = subprocess.run([bash, "-eo", "pipefail", "-c", guard + "\necho REACHED\n"],
                                          env=env, capture_output=True, text=True, check=False)
                    self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                    self.assertNotIn("REACHED", done.stdout)
                    self.assertIn("::error::", done.stdout)
        self.assertEqual(count, 41)

    def test_the_bare_form_does_not_stop_bash_before_4_1(self) -> None:
        # Why the explicit form exists. Runs only where /bin/bash is older
        # than 4.1 (macOS); elsewhere the bare form happens to stop the step.
        bash = Path("/bin/bash")
        if not bash.exists():
            self.skipTest("no /bin/bash")
        version = subprocess.run([str(bash), "-c", "echo ${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"],
                                 capture_output=True, text=True, check=True).stdout.strip()
        major, minor = (int(part) for part in version.split("."))
        if (major, minor) >= (4, 1):
            self.skipTest(f"/bin/bash is {version}; set -e stops on a failed [[ ]] there")
        bare = subprocess.run([str(bash), "-eo", "pipefail", "-c", '[[ x == y ]]\necho REACHED\n'],
                              capture_output=True, text=True, check=False)
        self.assertEqual((bare.returncode, bare.stdout.strip()), (0, "REACHED"))
        explicit = subprocess.run([str(bash), "-eo", "pipefail", "-c",
                                   '[[ x == y ]] || { echo "::error::x has an unexpected form"; exit 1; }\necho REACHED\n'],
                                  capture_output=True, text=True, check=False)
        self.assertEqual(explicit.returncode, 1)
        self.assertNotIn("REACHED", explicit.stdout)



HEADER = "on:\n  pull_request:\n"
READ_ONLY = "permissions:\n  contents: read\n"


def one_job(body: str, *, permissions: str = READ_ONLY, job: str = "post") -> str:
    """A workflow with one job, `body` indented under it."""
    return (HEADER + permissions + f"jobs:\n  {job}:\n    runs-on: ubuntu-24.04\n"
            + textwrap.indent(textwrap.dedent(body), "    "))


SPLIT_CHECK_RUN_POST = """\
steps:
  - run: |
      endpoint="repos/$GITHUB_REPOSITORY/check-runs"
      method=POST
      gh api --method "$method" "$endpoint" -f name="$(printf review-%s verdict)"
"""
ALTERNATE_STATUS_CLIENTS = """\
steps:
  - run: |
      python3 -c 'import os,urllib.request as u; u.urlopen(u.Request(os.environ["U"], b"{}", method="P"+"OST"))'
      node -e 'fetch(process.env.U, {method: "POST", body: "{}"})'
"""


class ReviewVerdictProducerTests(unittest.TestCase):
    """Each form a workflow could use to report review-verdict is refused, read
    from the parsed YAML rather than from how a line happens to be spelled."""

    @staticmethod
    def problems(body: str, name: str = "impostor.yml") -> list[str]:
        return review_verdict_producer_problems({name: body})

    def assertRefused(self, body: str, fragment: str, name: str = "impostor.yml") -> None:
        found = self.problems(body, name)
        self.assertTrue(any(fragment in problem for problem in found), found)

    # Job names: a job needs no permission to report a check run named after itself.

    def test_a_quoted_job_id(self) -> None:
        self.assertRefused(one_job("steps:\n  - run: 'true'\n", job='"review-verdict"'),
                           "reports a check named")

    def test_a_flow_style_job(self) -> None:
        self.assertRefused(
            HEADER + READ_ONLY + "jobs:\n  rv: {runs-on: ubuntu-24.04, name: review-verdict, "
            "steps: [{run: 'true'}]}\n", "reports a check named")

    def test_a_name_with_a_trailing_comment(self) -> None:
        self.assertRefused(one_job("name: review-verdict  # looks harmless\nsteps:\n  - run: 'true'\n"),
                           "reports a check named")

    def test_a_folded_name(self) -> None:
        self.assertRefused(one_job("name: >-\n  Review Verdict\nsteps:\n  - run: 'true'\n"),
                           "reports a check named")

    def test_an_expression_name(self) -> None:
        self.assertRefused(one_job(
            "name: ${{ format('{0}-{1}', 'review', 'verdict') }}\nsteps:\n  - run: 'true'\n"),
            "unreviewed expression name")

    def test_a_quoted_name_key_with_an_expression_value(self) -> None:
        # r3-f1: a quoted `"name":` key is the same key once parsed.
        self.assertRefused(one_job(
            "\"name\": ${{ format('{0}-{1}', 'review', 'verdict') }}\nsteps:\n  - run: 'true'\n"),
            "unreviewed expression name")
        self.assertRefused(one_job("'name': \"review-verdict\"\nsteps:\n  - run: 'true'\n"),
                           "reports a check named")

    def test_a_non_string_name(self) -> None:
        self.assertRefused(one_job("name: [review, verdict]\nsteps:\n  - run: 'true'\n"),
                           "non-string name")

    def test_a_reviewed_expression_name_is_checked_against_its_template(self) -> None:
        body = (WORKFLOWS / "sdk-release.yml").read_text(encoding="utf-8")
        mutated = body.replace(
            "name: validate-sdk-artifacts (${{ matrix.platform }})", "name: ${{ matrix.platform }}", 1)
        self.assertNotEqual(body, mutated)
        self.assertRefused(mutated, "unreviewed expression name", "sdk-release.yml")

    def test_a_producer_cannot_gain_a_folded_job_name(self) -> None:
        body = (WORKFLOWS / "review-verdict-merge-group.yml").read_text(encoding="utf-8")
        mutated = body.replace("name: review-verdict", "name: >-\n      review-verdict-x", 1)
        self.assertRefused(mutated, "must be named exactly", "review-verdict-merge-group.yml")

    def test_a_producer_job_name_is_checked_even_when_its_file_is_allowlisted(self) -> None:
        body = (WORKFLOWS / "review-verdict.yml").read_text(encoding="utf-8")
        mutated = body.replace("    name: review-verdict\n", "    name: ${{ matrix.name }}\n", 1)
        self.assertNotEqual(body, mutated)
        self.assertRefused(mutated, "must be named exactly", "review-verdict.yml")

    def test_a_producer_must_keep_its_explicit_job_name(self) -> None:
        body = (WORKFLOWS / "review-verdict-merge-group.yml").read_text(encoding="utf-8")
        mutated = body.replace("    name: review-verdict\n", "", 1)
        self.assertNotEqual(body, mutated)
        self.assertRefused(mutated, "must be named exactly", "review-verdict-merge-group.yml")

    def test_a_producer_must_keep_exactly_one_job(self) -> None:
        body = (WORKFLOWS / "review-verdict-merge-group.yml").read_text(encoding="utf-8")
        mutated = body + "\n  extra:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: true\n"
        self.assertRefused(mutated, "producer jobs must be exactly", "review-verdict-merge-group.yml")

    # Credentials: outside the allowlist no job may hold a token that can write
    # statuses or check runs, whatever its steps do with it.

    def test_quoted_permission_keys_grant_write(self) -> None:
        # r3-f2, at workflow level, at job level, and in flow style.
        for scope in ("statuses", "checks"):
            with self.subTest(scope=scope):
                self.assertRefused(one_job("steps:\n  - run: 'true'\n",
                                           permissions=f'permissions:\n  "{scope}": "write"\n'),
                                   "can write statuses or check runs")
                self.assertRefused(one_job(f"permissions:\n  '{scope}': write\nsteps:\n  - run: 'true'\n"),
                                   "can write statuses or check runs")
                self.assertRefused(one_job("steps:\n  - run: 'true'\n",
                                           permissions=f'permissions: {{"{scope}": "write"}}\n'),
                                   "can write statuses or check runs")

    def test_write_all_and_the_default_token_grant_write(self) -> None:
        self.assertRefused(one_job("steps:\n  - run: 'true'\n", permissions="permissions: write-all\n"),
                           "can write statuses or check runs")
        self.assertRefused(one_job("permissions: write-all\nsteps:\n  - run: 'true'\n"),
                           "can write statuses or check runs")
        # No permissions anywhere: the repository default, which can be write.
        self.assertRefused(one_job("steps:\n  - run: 'true'\n", permissions=""),
                           "can write statuses or check runs")

    def test_a_job_level_grant_replaces_a_read_only_workflow(self) -> None:
        self.assertRefused(one_job("permissions:\n  statuses: write\nsteps:\n  - run: 'true'\n"),
                           "can write statuses or check runs")

    def test_an_unreadable_permission_fails_closed(self) -> None:
        for permissions in ("permissions: write\n", "permissions:\n  statuses: admin\n",
                            "permissions:\n  Statuses: write\n", "permissions:\n  statuses: [write]\n"):
            with self.subTest(permissions=permissions):
                self.assertRefused(one_job("steps:\n  - run: 'true'\n", permissions=permissions),
                                   "unreadable permission")

    def test_a_split_check_run_post_fails_on_its_permission(self) -> None:
        # r3-f3: the command shape is irrelevant once the token may write...
        self.assertRefused(one_job("permissions:\n  checks: write\n" + SPLIT_CHECK_RUN_POST),
                           "can write statuses or check runs")
        self.assertRefused(one_job(SPLIT_CHECK_RUN_POST, permissions=""),
                           "can write statuses or check runs")
        # ...and a token without the permission cannot create the check at all.
        self.assertEqual(self.problems(one_job(SPLIT_CHECK_RUN_POST)), [])

    def test_alternate_status_clients_fail_on_their_permission(self) -> None:
        # r3-f4 outside the allowlist: Python, Node and fetch need the same token.
        self.assertRefused(one_job("permissions:\n  statuses: write\n" + ALTERNATE_STATUS_CLIENTS),
                           "can write statuses or check runs")
        self.assertEqual(self.problems(one_job(ALTERNATE_STATUS_CLIENTS)), [])

    def test_an_allowlisted_holder_cannot_gain_an_alternate_client(self) -> None:
        # r3-f4 inside the allowlist: the holder's whole definition is pinned.
        body = (WORKFLOWS / "release-path-review.yml").read_text(encoding="utf-8")
        anchor = "    steps:\n"
        self.assertIn(anchor, body)
        planted = anchor + textwrap.indent(
            "- run: python3 -c 'print(1)'  # stands in for a POST to /statuses/\n", "      ")
        self.assertRefused(body.replace(anchor, planted, 1), "its definition changed",
                           "release-path-review.yml")

    def test_an_allowed_status_poster_cannot_change_its_context(self) -> None:
        body = (WORKFLOWS / "release-path-review.yml").read_text(encoding="utf-8")
        mutated = body.replace("-f context=release-path-review", "-f context=\"$CTX\"", 1)
        self.assertNotEqual(body, mutated)
        self.assertRefused(mutated, "its definition changed", "release-path-review.yml")

    def test_an_allowed_holder_cannot_be_widened_by_its_workflow(self) -> None:
        body = (WORKFLOWS / "framework-trusted-verify.yml").read_text(encoding="utf-8")
        mutated = re.sub(r"(?m)^env:\n", "env:\n  EXTRA: x\n", body, count=1)
        if mutated == body:
            mutated = body.replace("\njobs:\n", "\nenv:\n  EXTRA: x\njobs:\n", 1)
        self.assertNotEqual(body, mutated)
        self.assertRefused(mutated, "its definition changed", "framework-trusted-verify.yml")

    def test_the_pinned_review_verdict_poster_cannot_gain_a_second_route(self) -> None:
        body = (WORKFLOWS / "review-verdict.yml").read_text(encoding="utf-8")
        anchor = "    steps:\n"
        self.assertIn(anchor, body)
        mutated = body.replace(anchor, anchor + "      - run: gh api -X POST /statuses/x\n", 1)
        self.assertRefused(mutated, "its definition changed", "review-verdict.yml")

    def test_an_unscoped_or_writing_app_token_is_a_holder(self) -> None:
        mint = "steps:\n  - uses: actions/create-github-app-token@1b10c78c7865c340bc4f6099eb2f838309f1e8c3\n"
        workflow = lambda body: one_job(body).replace(HEADER, "on:\n  workflow_dispatch:\n")
        self.assertRefused(workflow(mint + "    with:\n      app-id: x\n"),
                           "can write statuses or check runs")
        self.assertRefused(workflow(mint + "    with:\n      permission-statuses: write\n"),
                           "can write statuses or check runs")
        self.assertEqual(self.problems(workflow(mint + "    with:\n      permission-contents: read\n")), [])

    def test_app_token_permission_input_names_are_case_insensitive(self) -> None:
        mint = "steps:\n  - uses: actions/create-github-app-token@1b10c78c7865c340bc4f6099eb2f838309f1e8c3\n"
        workflow = lambda body: one_job(body).replace(HEADER, "on:\n  workflow_dispatch:\n")
        for key in ("Permission-Checks", "PERMISSION-STATUSES"):
            with self.subTest(key=key):
                self.assertRefused(workflow(mint + f"    with:\n      permission-contents: read\n      {key}: write\n"),
                                   "can write statuses or check runs")

    def test_other_secrets_make_a_job_a_holder(self) -> None:
        # A secret is a credential this file cannot scope, wherever it is read.
        dispatch = lambda body: one_job(body).replace(HEADER, "on:\n  workflow_dispatch:\n")
        for label, body in {
            "personal token": "steps:\n  - env:\n      GH_TOKEN: ${{ secrets.SOME_PAT }}\n    run: gh api x\n",
            "App key minted by hand": "steps:\n  - env:\n      KEY: ${{ secrets.SHIPYARD_APP_PRIVATE_KEY }}\n"
                                      "    run: python3 mint.py \"$KEY\"\n",
            "App key to another action": "steps:\n  - uses: actions/create-github-app-token@v1\n"
                                         "    with:\n      private-key: ${{ secrets.K }}\n"
                                         "      permission-contents: read\n",
            "case-folded context": "steps:\n  - run: echo ${{ SECRETS.SOME_PAT }}\n",
            "job-level env": "env:\n  T: ${{ secrets.SOME_PAT }}\nsteps:\n  - run: 'true'\n",
        }.items():
            with self.subTest(form=label):
                self.assertRefused(dispatch(body), "can write statuses or check runs")
        self.assertRefused(
            "on:\n  workflow_dispatch:\n" + READ_ONLY + "env:\n  T: ${{ secrets.SOME_PAT }}\n"
            "jobs:\n  post:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: 'true'\n",
            "can write statuses or check runs")

    def test_unnamed_secret_reads_fail_closed(self) -> None:
        for expression in ("${{ secrets[format('{0}', 'PAT')] }}", "${{ toJSON(secrets) }}"):
            with self.subTest(expression=expression):
                self.assertRefused(one_job(f"steps:\n  - run: echo \"{expression}\"\n"),
                                   "reads secrets without naming one")

    def test_github_token_and_the_reviewed_app_inputs_are_not_holders(self) -> None:
        dispatch = lambda body: one_job(body).replace(HEADER, "on:\n  workflow_dispatch:\n")
        self.assertEqual(self.problems(dispatch(
            "steps:\n  - env:\n      GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}\n    run: gh api x\n"
            f"  - uses: {APP_TOKEN_USES}\n    with:\n      app-id: ${{{{ secrets.A }}}}\n"
            "      private-key: ${{ secrets.K }}\n      permission-contents: read\n")), [])

    def test_an_app_token_in_a_pull_request_workflow(self) -> None:
        self.assertRefused(one_job(
            "steps:\n  - uses: actions/create-github-app-token@1b10c78c7865c340bc4f6099eb2f838309f1e8c3\n"
            "    with:\n      permission-contents: read\n"), "pull-request-controlled")

    def test_the_reviewed_offgate_report_callers_are_the_only_reusable_calls(self) -> None:
        self.assertEqual(REUSABLE_WORKFLOW_CALLERS, {("linux.yml", "offgate-report"): OFFGATE_REPORT_USES,
                                                     ("windows.yml", "offgate-report"): OFFGATE_REPORT_USES})
        files = workflow_texts()
        reusable = {(name, job): body["uses"] for name, text in files.items()
                    for job, body in load_workflow_strict(text)["jobs"].items() if "uses" in body}
        # The reviewed callers may exist before every one of them is added; none outside the list, and none
        # calling another target, may.
        for pair, uses in reusable.items():
            self.assertEqual(REUSABLE_WORKFLOW_CALLERS.get(pair), uses, pair)
        called = load_workflow_strict(files["offgate-report.yml"])
        self.assertEqual(status_or_check_writers(called, "offgate-report.yml")[0], set())

    def test_a_reviewed_job_name_calling_another_workflow_is_still_refused(self) -> None:
        self.assertRefused(HEADER + READ_ONLY + "jobs:\n  offgate-report:\n    uses: ./.github/workflows/other.yml\n",
                           "unreviewed reusable workflow", name="macos.yml")

    def test_an_allowlisted_caller_pointing_at_another_workflow_is_refused(self) -> None:
        for name in ("linux.yml", "windows.yml"):
            for uses in ("./.github/workflows/other.yml", "owner/repo/.github/workflows/offgate-report.yml@v1",
                         "./.github/workflows/offgate-report.yml@main"):
                with self.subTest(name=name, uses=uses):
                    self.assertRefused(HEADER + READ_ONLY + f"jobs:\n  offgate-report:\n    uses: {uses}\n",
                                       "unreviewed reusable workflow", name=name)
        ok = self.problems(HEADER + READ_ONLY + f"jobs:\n  offgate-report:\n    uses: {OFFGATE_REPORT_USES}\n", "linux.yml")
        self.assertFalse(any("unreviewed reusable workflow" in problem for problem in ok), ok)

    def test_a_two_space_comment_between_jobs_is_not_a_job_header(self) -> None:
        text = "jobs:\n  a:\n    runs-on: x\n\n  # note\n  b:\n    runs-on: y\n"
        self.assertEqual(sorted(workflow_jobs(text)), ["a", "b"])
        with self.assertRaisesRegex(AssertionError, "unrecognized two-space entry"):
            workflow_jobs("jobs:\n  a:\n    runs-on: x\n  bogus entry\n")

    def test_a_reusable_workflow_call(self) -> None:
        for uses in ("./.github/workflows/other.yml", "owner/repo/.github/workflows/x.yml@v1"):
            with self.subTest(uses=uses):
                self.assertRefused(HEADER + READ_ONLY + f"jobs:\n  call:\n    uses: {uses}\n",
                                   "unreviewed reusable workflow")

    # Parsing fails closed on every form that could make this check read
    # something different from what Actions runs.

    REFUSED_FORMS = {
        "anchor and alias": HEADER + "x-perms: &p\n  statuses: write\npermissions: *p\n"
                            "jobs:\n  post:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: 'true'\n",
        "anchor alone": HEADER + READ_ONLY + "jobs:\n  post: &j\n    runs-on: ubuntu-24.04\n"
                        "    steps:\n      - run: 'true'\n",
        "merge key": HEADER + "permissions:\n  <<: {statuses: write}\n  contents: read\n"
                     "jobs:\n  post:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: 'true'\n",
        "duplicate key": HEADER + "permissions:\n  statuses: write\npermissions:\n  contents: read\n"
                         "jobs:\n  post:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: 'true'\n",
        "explicit tag": HEADER + "permissions: !!map\n  contents: read\n"
                        "jobs:\n  post:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: 'true'\n",
        "two documents": one_job("steps:\n  - run: 'true'\n") + "---\n" + one_job("steps: []\n"),
        "invalid YAML": HEADER + "jobs:\n  post:\n    runs-on: [\n",
        "jobs not a mapping": HEADER + READ_ONLY + "jobs: [post]\n",
    }

    def test_unsafe_yaml_forms_fail_closed(self) -> None:
        for label, body in self.REFUSED_FORMS.items():
            with self.subTest(form=label):
                found = self.problems(body)
                self.assertTrue(found, label)
                if label not in ("jobs not a mapping",):
                    self.assertTrue(any("cannot verify the workflow" in p for p in found), found)

    def test_the_ruby_fallback_refuses_the_same_forms(self) -> None:
        if shutil.which("ruby") is None:
            self.skipTest("ruby is not installed; the PyYAML path is checked above")
        for label, body in self.REFUSED_FORMS.items():
            with self.subTest(form=label):
                self.assertTrue(review_verdict_producer_problems({"impostor.yml": body},
                                                                 allow_pyyaml=False), label)

    def test_no_parser_fails_closed(self) -> None:
        with mock.patch.dict(sys.modules, {"yaml": None}), \
                mock.patch.object(shutil, "which", return_value=None):
            found = self.problems(one_job("steps:\n  - run: 'true'\n"))
        self.assertTrue(any("neither PyYAML nor ruby" in p for p in found), found)

    # Controls: what the policy must accept.

    def test_comments_and_reads_are_not_producers(self) -> None:
        self.assertEqual(self.problems(
            "# See Shipyard's docs/review-verdict-status.md.\n" + one_job(
                "steps:\n  - run: |\n      gh api \"repos/$R/commits/$S/check-runs?per_page=100\"\n")), [])

    def test_the_real_workflows_hold_exactly_the_allowlisted_writers(self) -> None:
        files = workflow_texts()
        self.assertEqual(review_verdict_producer_problems(files), [])
        # A non-empty, exact holder set proves the permissions were actually read.
        self.assertEqual(discovered_status_or_check_writers(files), set(STATUS_OR_CHECK_WRITERS))

    def test_the_real_workflows_pass_on_the_ruby_fallback(self) -> None:
        # The gpu-macos runner has no PyYAML, so the same verdicts and digests
        # must come out of Psych.
        if shutil.which("ruby") is None:
            self.skipTest("ruby is not installed; the PyYAML path is checked above")
        self.assertEqual(review_verdict_producer_problems(workflow_texts(), allow_pyyaml=False), [])


class WebLinuxTests(unittest.TestCase):
    """The browser payload's Linux job uses the Mac job's tools and runs when an input changes."""

    def setUp(self) -> None:
        self.text = (WORKFLOWS / "web-linux.yml").read_text(encoding="utf-8")
        self.gpu = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        self.inputs = self.text.split("\n  WEB_INPUTS: ", 1)[1].split("\n", 1)[0].split()
        sys.path.insert(0, str(ROOT / "scripts"))

    def test_it_runs_the_mac_jobs_own_steps_and_browser(self) -> None:
        import extract_workflow_step
        steps = [match["step"] for match in GpuPackageOffslotTests.CALL.finditer(self.text)]
        self.assertEqual(steps, [
            "Build the installed TypeScript and JSX Phase 3 fixture",
            "Install the pinned Emscripten SDK",
            "Export the pinned Chrome browser path",
            "Record exact Chrome browser provenance",
            "Build the source-matched browser payload",
        ])
        for step in steps:
            with self.subTest(step=step):
                self.assertTrue(extract_workflow_step.step_script(self.gpu, "gpu-macos-arm64", step).strip())
        browser = re.findall(r"chrome-version: (\S+)", self.text)
        self.assertEqual(len(browser), 1)
        self.assertEqual(set(browser), set(re.findall(r"chrome-version: (\S+)", self.gpu)))

    def test_a_pull_request_runs_it_only_when_an_input_changes(self) -> None:
        import extract_workflow_step
        script = extract_workflow_step.step_script(
            self.text, "web-linux", "See whether the change reaches the browser payload")
        for name in self.inputs:
            self.assertTrue((ROOT / name).exists(), name)
        cases = {"docs/guide.md": "", "cli/vellum_browser.py.md": "",
                 "web/src/web_runtime.cpp": "affected=true\n", "graphics/src/new.cpp": "affected=true\n",
                 "cli/vellum_interaction.py": "affected=true\n"}
        for path, expected in cases.items():
            with self.subTest(path=path), tempfile.TemporaryDirectory() as temporary:
                root, output = Path(temporary) / "repo", Path(temporary) / "output"
                root.mkdir()
                output.write_text("", encoding="utf-8")
                git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
                subprocess.run([*git, "init", "-q"], check=True)
                subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
                (root / path).parent.mkdir(parents=True)
                (root / path).write_text("x", encoding="utf-8")
                subprocess.run([*git, "add", "-A"], check=True)
                subprocess.run([*git, "commit", "-q", "-m", "change"], check=True)
                environment = {**os.environ, "GITHUB_EVENT_NAME": "pull_request", "GITHUB_SHA": "HEAD",
                               "GITHUB_OUTPUT": str(output), "RUNNER_TEMP": temporary,
                               "WEB_INPUTS": " ".join(self.inputs)}
                subprocess.run(["bash", "-c", script], cwd=root, env=environment, check=True, capture_output=True)
                self.assertEqual(output.read_text(encoding="utf-8"), expected)

    def test_every_script_the_tests_import_is_an_input(self) -> None:
        # The build step sees what the compiler reads; this follows Python and JavaScript imports.
        pending = [ROOT / "scripts/build_web_payload.py", ROOT / "scripts/create_browser_provenance.py",
                   ROOT / "scripts/extract_workflow_step.py"]
        pending += [path for path in (ROOT / "web").rglob("*") if path.suffix in {".py", ".js", ".mjs"}]
        seen: set[Path] = set()
        while pending:
            path = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            text = path.read_text(encoding="utf-8")
            if path.suffix == ".py":
                names = re.findall(r"^ *(?:from|import) (\w+)", text, re.M)
                found = [folder / f"{name}.py" for name in names for folder in (path.parent, ROOT / "cli", ROOT / "scripts")]
            else:
                found = [(path.parent / name).resolve() for name in re.findall(r"""(?:from|import) ?\(?["'](\.[^"']+)["']""", text)]
            pending += [other for other in found if other.is_file()]
        self.assertIn(ROOT / "cli/vellum_interaction.py", seen)
        listed = [ROOT / name for name in self.inputs]
        self.assertEqual([str(path.relative_to(ROOT)) for path in sorted(seen)
                          if not any(path == entry or entry in path.parents for entry in listed)], [])

    def test_the_files_the_view_library_is_configured_from_are_inputs(self) -> None:
        # The build step sees these only after it ran, so a change to one must start it.
        recipe = (ROOT / "web/host/CMakeLists.txt").read_text(encoding="utf-8")
        sources = recipe.split("set(_vellum_web_view_sources\n", 1)[1].split("\n)", 1)[0].split()
        self.assertGreater(len(sources), 100)
        needed = [f"framework/core/{source}" for source in sources]
        needed += ["framework/external/fonts/Inter-Regular.ttf", "framework/tools/cmake/PulpEmbedData.cmake",
                   "gpu-runtime/renderer-lock.json", "gpu-runtime/cmake/GpuRuntimeRendererLock.cmake",
                   "tools/mirror/mirror_package.py", "scripts/fetch_pinned_renderer.py", "NOTICE.md",
                   "gpu-runtime/CMakeLists.txt", "tools/gpu-diagnostics/CMakeLists.txt",
                   "scripts/build_notices_manifest.py", "provenance/third-party-lock.json"]
        self.assertEqual([path for path in needed if not (ROOT / path).is_file()], [])
        self.assertEqual([path for path in needed
                          if not any(path == entry or path.startswith(entry + "/") for entry in self.inputs)], [])

    def test_no_browser_test_turns_a_sandbox_off(self) -> None:
        launchers = [path for path in (ROOT / "web/tests").glob("*.py") if "user-data-dir" in path.read_text(encoding="utf-8")]
        self.assertGreaterEqual(len(launchers), 5)
        offenders = [path.name for path in launchers
                     if re.search(r"--(?:no|disable)-[a-z-]*sandbox", path.read_text(encoding="utf-8"))]
        self.assertEqual(offenders, [])

    def test_a_skipped_browser_test_fails_the_job(self) -> None:
        guard = re.search(r"grep -Eq '([^']+)' \"\$log\"", self.text)
        self.assertIsNotNone(guard)
        self.assertRegex("104/116 Test #104: vellum.web.editor-session ...***Skipped   0.01 sec", guard.group(1))
        self.assertNotRegex("104/116 Test #104: vellum.web.editor-session ...   Passed    0.01 sec", guard.group(1))


class GpuPackageOffslotTests(unittest.TestCase):
    """The off-slot packaging job measures; it can never change a proof."""

    JOB = "gpu-package-offslot"
    GUARD = (
        "    if: ${{ !cancelled() && (vars.VELLUM_GPU_COMPILE_SPLIT == 'shadow' || "
        "vars.VELLUM_GPU_COMPILE_SPLIT == 'on') && github.event_name == 'merge_group' && "
        "!(needs.decide.result == 'success' && (needs.decide.outputs.unaffected == 'true' || "
        "needs.decide.outputs.reused_run != '')) }}"
    )
    CALL = re.compile(r'^        run: \|\n          "\$RUNNER_TEMP/run-proof-step\.sh" "(?P<step>.+)"$', re.M)

    def setUp(self) -> None:
        self.text = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        self.jobs = workflow_jobs(self.text)
        self.body = self.jobs[self.JOB]

    def test_it_runs_only_when_switched_on_for_a_building_merge_group(self) -> None:
        guards = [line for line in self.body.splitlines() if line.startswith("    if:")]
        self.assertEqual(guards, [self.GUARD])
        self.assertIn("\n    needs: decide\n", self.body)
        self.assertIn("\n    continue-on-error: true\n", self.body)
        self.assertIn("\n    permissions:\n      contents: read\n    outputs:\n", self.body)

    def test_it_runs_candidate_code_only_on_a_hosted_runner(self) -> None:
        runs_on = [line for line in self.body.splitlines() if line.startswith("    runs-on:")]
        self.assertEqual(runs_on, ["    runs-on: macos-15"])
        # Control: the old selector, which accepted any label, is gone.
        self.assertNotIn("VELLUM_GPU_PACKAGE_RUNS_ON_JSON", self.text)
        self.assertNotIn("fromJSON", self.body)

    def test_no_proof_job_reads_it_yet(self) -> None:
        for job, body in self.jobs.items():
            if job != self.JOB:
                with self.subTest(job=job):
                    self.assertNotIn(self.JOB, body)
                    self.assertNotIn("vellum-gpu-package-", body)

    def test_each_step_it_runs_is_the_proof_jobs_own(self) -> None:
        steps = [match["step"] for match in self.CALL.finditer(self.body)]
        self.assertEqual(steps, [
            "Derive the release identity from CMakeLists.txt",
            "Size builds to this runner",
            "Download and verify the locked Skia and Dawn archive",
            "Build the installed TypeScript and JSX Phase 3 fixture",
            "Install the pinned Emscripten SDK",
            "Export the pinned Chrome browser path",
            "Record exact Chrome browser provenance",
            "Build the source-matched browser payload",
            "Prove the installed SDK artifact is reproducible",
            "Scan the SDK archive for the builder's own paths",
        ])
        sys.path.insert(0, str(ROOT / "scripts"))
        import extract_workflow_step
        for step in steps:
            with self.subTest(step=step):
                script = extract_workflow_step.step_script(self.text, "gpu-macos-arm64", step)
                self.assertTrue(script.strip())
        self.assertIn("\n      VELLUM_PROOF_JOB: gpu-macos-arm64\n", self.body)
        # Control: a step the proof job does not have is refused.
        with self.assertRaises(extract_workflow_step.StepError):
            extract_workflow_step.step_script(self.text, "gpu-macos-arm64", "Build everything")

    def test_the_sdk_pair_builds_without_a_compiler_cache(self) -> None:
        step = self.body.split("      - name: Prove the installed SDK artifact is reproducible\n", 1)[1]
        step = step.split("\n      - name:", 1)[0]
        self.assertIn('          CCACHE_DISABLE: "1"\n', step)
        self.assertNotIn("LAUNCHER", step)

    def test_mirror_dependencies_are_populated_before_the_sdk_pair(self) -> None:
        setup = self.body.split("      - name: Populate the mirror dependencies for the SDK pair\n", 1)[1]
        setup = setup.split("\n      - name:", 1)[0]
        sdk = self.body.index("      - name: Prove the installed SDK artifact is reproducible\n")
        setup_start = self.body.index("      - name: Populate the mirror dependencies for the SDK pair\n")
        self.assertLess(setup_start, sdk)
        self.assertIn('cmake -S . -B "$RUNNER_TEMP/mirror-plan"', setup)
        self.assertIn('-DVELLUM_ENABLE_MIRROR=ON', setup)
        self.assertIn('-DVELLUM_MIRROR_DEPS_DIR="$VELLUM_MIRROR_DEPS_DIR"', setup)
        self.assertIn('-DVELLUM_SKIA_ARCHIVE="$VELLUM_SKIA_ARCHIVE"', setup)

    def test_the_receipt_digest_leaves_only_through_the_job_outputs(self) -> None:
        self.assertIn("      receipt_sha256: ${{ steps.receipt.outputs.sha256 }}\n", self.body)
        self.assertIn('echo "sha256=$sha256" >> "$GITHUB_OUTPUT"', self.body)
        self.assertIn("scripts/gpu_package_receipt.py verify", self.body)


class WebViewTestStepTests(unittest.TestCase):
    def test_a_skipped_test_fails_the_step(self) -> None:
        workflow = (WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8")
        script = "set -euo pipefail\n" + script_span(
            run_block(workflow, "Test the browser View library"), "ctest --test-dir", "fi")
        for output, status, passes in (("Test #1: a ... Passed", 0, True), ("Test #1: a ...***Skipped 0.1 sec", 0, False),
                                       ("Test #1: a ...***Failed", 8, False)):
            with self.subTest(output=output), tempfile.TemporaryDirectory() as temporary:
                fake = Path(temporary) / "ctest"
                fake.write_text(f"#!/bin/sh\necho '{output}'\nexit {status}\n")
                fake.chmod(0o755)
                result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False,
                                        env={"PATH": f"{temporary}:/usr/bin:/bin", "RUNNER_TEMP": temporary})
                self.assertEqual(result.returncode == 0, passes, result.stdout + result.stderr)


class WebEmsdkPinTests(unittest.TestCase):
    """The web payload builds with the Emscripten of the locked wasm Skia archives."""

    RELEASE = "chrome/m161-attested.3"

    def test_workflow_installs_the_toolchain_of_the_locked_wasm_archives(self) -> None:
        lock = json.loads((ROOT / "gpu-runtime" / "renderer-lock.json").read_text(encoding="utf-8"))
        evidence = json.loads((ROOT / "provenance" / "renderer-platform-evidence.json").read_text(encoding="utf-8"))
        sys.path.insert(0, str(ROOT / "scripts"))
        import extract_workflow_step
        import renderer_platform_evidence
        versions = []
        for row in ("wasm32", "wasm32-simd"):
            locked = lock["platforms"][row]
            recorded = evidence["platforms"][row]
            with self.subTest(platform=row):
                self.assertEqual(locked["release"], self.RELEASE)
                self.assertEqual(recorded["asset"], locked["asset"])
                self.assertEqual(recorded["sha256"], locked["sha256"])
                manifest = recorded["toolchain_manifest"]
                self.assertTrue(manifest["name"].startswith(
                    locked["asset"].removesuffix(".zip") + ".emsdk-toolchain.sha256-"))
                version = manifest["emscripten_version"]
                self.assertIsNotNone(renderer_platform_evidence.EMSDK_VERSION.fullmatch(version))
                versions.append(version)

        self.assertEqual(len(set(versions)), 1, "locked wasm archives require different Emscripten versions")
        for name, job in (("gpu-macos.yml", "gpu-macos-arm64"), ("sdk-desktop-release.yml", "web")):
            with self.subTest(name):
                step = extract_workflow_step.step_script(
                    (WORKFLOWS / name).read_text(encoding="utf-8"), job, "Install the pinned Emscripten SDK")
                lines = [line.strip() for line in step.splitlines()]
                fetch = 'git -C "$emsdk" fetch --depth=1 origin \\'
                self.assertEqual(lines.count(fetch), 1)
                self.assertEqual(lines[lines.index(fetch) + 1], "1693ce7359fc9694f198694f902a2cc061239b86")
                self.assertEqual(lines.count('git -C "$emsdk" checkout --detach FETCH_HEAD'), 1)
                commands = re.findall(r'^\s*"\$emsdk/emsdk" (install|activate) (\S+)$', step, re.MULTILINE)
                self.assertEqual(commands, [("install", versions[0]), ("activate", versions[0])])


class ChocParserStepTests(unittest.TestCase):
    """The parser regression fails its required job when it cannot run."""

    PIN = "b586f33d1c9e8bee98c2b420a5b20bf525c3c7be"

    def run_step(self, *, root: bool = True, head: str = PIN, compiler: bool = True, ran: str = "Ran 1 test",
                 outcome: str = "OK", status: int = 0, **stubs: str) -> subprocess.CompletedProcess[str]:
        sys.path.insert(0, str(ROOT / "scripts"))
        import extract_workflow_step
        text = (WORKFLOWS / "product-quality.yml").read_text(encoding="utf-8")
        script = extract_workflow_step.step_script(
            text, "product-quality", "Run the real CHOC JSON parser bounds regression")
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary) / "bin"
            tools.mkdir()
            for name in {"tee", "grep"} - set(stubs):
                (tools / name).symlink_to(shutil.which(name))
            stubs |= {"git": f"echo {head}", "python3": f"echo '{ran} in 0.1s' >&2; echo '{outcome}' >&2; exit {status}"}
            if compiler:
                stubs["c++"] = "echo compiler"
            for name, body in stubs.items():
                (tools / name).write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
                (tools / name).chmod(0o755)
            environment = {"PATH": str(tools), "RUNNER_TEMP": temporary}
            if root:
                environment["VELLUM_TEST_CHOC_ROOT"] = temporary
            return subprocess.run(["/bin/bash", "-c", script], env=environment, text=True,
                                  capture_output=True, timeout=30, check=False)

    def test_it_passes_only_when_the_test_ran(self) -> None:
        passed = self.run_step()
        self.assertEqual((passed.returncode, "Ran 1 test" in passed.stdout), (0, True), passed.stderr)
        self.assertNotEqual(self.run_step(outcome="FAILED (failures=1)", status=1).returncode, 0)
        for name, result in (("skipped", {"outcome": "OK (skipped=1)"}), ("no test", {"ran": "Ran 0 tests"}),
                             ("silent", {"ran": "", "outcome": ""}), ("log unreadable", {"grep": "exit 2"}),
                             ("log not written", {"tee": "exec /bin/cat"})):
            with self.subTest(name):
                step = self.run_step(**result)
                self.assertNotEqual(step.returncode, 0)
                self.assertIn("did not run and pass", step.stderr)

    def test_a_missing_prerequisite_fails_before_the_test(self) -> None:
        for name, missing in (("checkout", {"root": False}), ("pin", {"head": "0" * 40}),
                              ("compiler", {"compiler": False})):
            with self.subTest(name):
                step = self.run_step(**missing)
                self.assertNotEqual(step.returncode, 0)
                self.assertNotIn("Ran 1 test", step.stdout)


class ProviderDsymEvidenceWorkflowTests(unittest.TestCase):
    def test_failed_sidecar_comparisons_keep_both_zips_and_diagnostic(self) -> None:
        jobs = workflow_jobs((WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8"))
        for job in ("gpu-macos-arm64", "sdk-intel-release"):
            with self.subTest(job=job):
                body = jobs[job]
                self.assertIn("compare_sdk_archives.py", body)
                self.assertIn("provider-dsym-difference.txt", body)
                self.assertIn("actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a", body)
                self.assertIn("*-provider.dSYM.zip", body)
        # SHA256SUMS also covers the sidecar, so comparing it first would end
        # the step before the comparison that names the difference.
        intel = jobs["sdk-intel-release"]
        self.assertLess(intel.index('"$input/$sidecar" "$second/$sidecar"'),
                        intel.index('cmp "$input/SHA256SUMS" "$second/SHA256SUMS"'))

    def test_a_failed_universal_payload_keeps_both_builds(self) -> None:
        jobs = load_workflow_strict((WORKFLOWS / "gpu-macos.yml").read_text(encoding="utf-8"))["jobs"]
        kept = [f"${{{{ runner.temp }}}}/{leg}/{name}" for leg in ("universal-leg", "universal-leg-second")
                for name in ("*.tar.gz", "*-provider.dSYM.zip", "SHA256SUMS")]
        kept += ["${{ runner.temp }}/universal-provider-dsym-difference.txt", "${{ runner.temp }}/provider-debug-inputs/"]
        for job, upload in (("gpu-macos-arm64", "Keep both universal payload builds when they differ"),
                            ("sdk-intel-release", "Keep both Intel provider dSYMs when they differ")):
            with self.subTest(job=job):
                steps = jobs[job]["steps"]
                names = [step.get("name") for step in steps]
                step = steps[names.index(upload)]
                self.assertEqual(names.index(upload), names.index("Build matching universal application payload") + 1)
                self.assertIn("failure()", step["if"])
                self.assertEqual([path for path in step["with"]["path"].splitlines()
                                  if "universal" in path or "provider-debug" in path], kept)
        arm = {step.get("name"): step for step in jobs["gpu-macos-arm64"]["steps"]}
        self.assertEqual(arm["Build matching universal application payload"]["id"], "universal-payload")
        self.assertTrue(arm["Keep both universal payload builds when they differ"]["if"].endswith(
            "failure() && steps.universal-payload.outcome == 'failure'"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
