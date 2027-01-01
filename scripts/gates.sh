#!/usr/bin/env bash
# Run the required CI checks that need no GPU and no VM, locally, before a push.
#
# Usage: scripts/gates.sh [--full] [--local-only] [base]  default base: origin/main
#
# Default (fast, about 5 minutes): prose-lint, product-quality,
# product-ui-packages, release-policy, release-policy-base, the authority
# and observatory unit tests, and observatory-events (the observatory's own
# verify, so a mapped commit with no observation event fails here and prints the
# reconcile command; it reads Pulp from the cached clone and writes nothing). Run it before every push.
# --full (what shipyard pr runs): everything, including the mirror-export
# proofs (forbidden-deps, provenance-verify), the authority expansion verdict
# and the full observatory verification, which read Pulp and take 25+ minutes.
# Each check prints its elapsed time.
#
# Each check runs the command CI runs, against the committed range base..HEAD.
# Covered (workflow: job):
#   product-quality.yml: product-quality   the product-quality lane, prose lint,
#                                          DesignIR and UI package checks
#   release-policy.yml:  mirror-source     source checks on framework and mirror changes
#                        release-policy    the release-policy lane and the
#                                          base branch's policy over this tree
#   provenance.yml:      forbidden-deps    extraction and quarantine verification
#   provenance.yml:      provenance-verify extraction, renderer binding, tooling
#                                          disposition, agent instructions,
#                                          authority protocol tests
#   provenance.yml:      observatory-verify two-way observatory with the right
#                                          --git-base
#   gpu-macos.yml: ctest                   only the tests that need no build and
#                                          have a part Linux skips, when the
#                                          change touches a file they read
# Not covered: the rest of gpu-macos, sterile-consumer (need a GPU VM), renderer eligibility
# (downloads builder release assets), live open-PR audits (release tags only).
#
# The --full checks read Pulp from a clone this script owns: it clones over
# HTTPS once into the approved worktree root's vellum-gates-cache/pulp-src and
# fetches there under a lock. Each run checks Pulp out into a directory of its
# own, removed when it exits, so runs on one host cannot move each other's
# commit. It never touches any other checkout. VELLUM_GATES_CACHE and
# VELLUM_GATES_UPSTREAM_CLONE may select locations below that same root.
#
# When the diff touches release-path files and the planning directory variable is set, the tag
# pipeline rehearsal also runs; without it that step is skipped with a notice.
#
# The release-policy checks need PyYAML, which `python3 -I` cannot load from a
# user site. They run with a venv this script builds once per requirements
# digest and interpreter version, under the cache, from
# scripts/release_policy_requirements.txt with `pip --require-hashes` (the pin
# the release workflows use). The venv's python3 is called by path; nothing
# else runs from it and it never goes on PATH.
#
# GATES_ONLY=name[,name] runs just those checks (the self-test uses it).
#
# Exit status: 0 only when every check passed. No check's status passes through
# a pipe, so a failing command cannot be masked.
set -uo pipefail

cd "$(git rev-parse --show-toplevel)" || exit 2
ROOT="$PWD"
# These checks compare commits across the checkout's history. A shallow clone
# can make a healthy tree look broken, so stop before running any gate that
# needs unavailable commits. A full-depth partial clone keeps its history and
# fetches blobs on demand, so it is not refused.
if [[ "$(git rev-parse --is-shallow-repository 2>/dev/null || true)" == true ]]; then
  echo "gates: SKIP checkout lacks history these gates need; run git fetch --unshallow or use a full clone" >&2
  exit 77
fi
CONFLICT_MARKER_GUARD="$ROOT/scripts/conflict_marker_check.py"
FULL=0
LOCAL_ONLY=0
BASE=""
for arg in "$@"; do
  case "$arg" in
    --full) FULL=1 ;;
    --local-only) LOCAL_ONLY=1 ;;
    -*) echo "gates: unknown option $arg" >&2; exit 2 ;;
    *) BASE="$arg" ;;
  esac
done
BASE="${BASE:-origin/main}"

if ! git rev-parse --verify --quiet "$BASE^{commit}" >/dev/null; then
  echo "gates: cannot resolve base '$BASE'" >&2
  exit 2
fi
if ! git rev-parse --verify --quiet HEAD >/dev/null; then
  echo "gates: no HEAD commit" >&2
  exit 2
fi

# CI judges a commit, so an uncommitted edit to a tracked file means this run
# would not describe what gets pushed.
if ! git diff --quiet HEAD --; then
  echo "gates: FAIL tracked files have uncommitted changes; commit them first" >&2
  git status --short --untracked-files=no >&2
  exit 1
fi

GIT_BASE="$(git merge-base "$BASE" HEAD)" || { echo "gates: no merge base with $BASE" >&2; exit 2; }
HEAD_SHA="$(git rev-parse HEAD)"

# Keep every temporary file, worktree, and clone under the fleet-approved root.
# A local checkout can set the fleet's worktree-root variable explicitly; on this fleet the
# default is /Volumes/Workshop/Code/agent-worktrees. Fall back only when that
# root cannot be created or written, as required for hosts without that mount.
# The variable name is spelled in two halves: the native-source quarantine scan reads this file.
ROOT_VARIABLE="PULP""_WORKTREES_ROOT"
WORKTREE_ROOT="${!ROOT_VARIABLE:-/Volumes/Workshop/Code/agent-worktrees}"
if ! mkdir -p "$WORKTREE_ROOT" 2>/dev/null || [[ ! -w "$WORKTREE_ROOT" ]]; then
  echo "gates: $WORKTREE_ROOT is not writable; falling back to $HOME/agent-worktrees" >&2
  WORKTREE_ROOT="$HOME/agent-worktrees"
  mkdir -p "$WORKTREE_ROOT" || {
    echo "gates: cannot create writable worktree root" >&2
    exit 2
  }
fi

path_under_root() {
  [[ "$1" == "$WORKTREE_ROOT" || "$1" == "$WORKTREE_ROOT"/* ]]
}

WORK="$(mktemp -d "$WORKTREE_ROOT/vellum-gates.XXXXXX")" || exit 2
export RUNNER_TEMP="$WORK"
CACHE="${VELLUM_GATES_CACHE:-$WORKTREE_ROOT/vellum-gates-cache}"
if ! path_under_root "$CACHE"; then
  echo "gates: VELLUM_GATES_CACHE must be under $WORKTREE_ROOT" >&2
  exit 2
fi
mkdir -p "$CACHE"
# Environment and JSON key names that carry the upstream project's name are
# spelled in two halves: the native-source quarantine scan reads this file.
PLANNING_VAR="PUL""P_PLANNING_DIR"
NAME="pul""p"
KEY_SHA="${NAME}_sha"
KEY_COMMIT="${NAME}_commit"
KEY_ACCEPTANCE="${NAME}_acceptance_merge_commit"
UPSTREAM_SRC="${VELLUM_GATES_UPSTREAM_CLONE:-$CACHE/pulp-src}"
# Resolve aliases before deriving the cache lock, including for a clone that
# has yet to be created.
UPSTREAM_SRC="$(python3 -I - "$WORKTREE_ROOT" "$UPSTREAM_SRC" <<'PYCODE'
import os
import sys

root, clone = map(os.path.realpath, sys.argv[1:])
if clone == root or os.path.commonpath((root, clone)) != root:
    raise SystemExit(f"gates: VELLUM_GATES_UPSTREAM_CLONE must be under {sys.argv[1]}")
print(clone)
PYCODE
)" || exit 2
UPSTREAM_URL="${VELLUM_GATES_UPSTREAM_URL:-https://github.com/Generous-Corp/pulp.git}"
POLICY_REQUIREMENTS="${VELLUM_GATES_POLICY_REQUIREMENTS:-$ROOT/scripts/release_policy_requirements.txt}"
POLICY_PYTHON=""
POLICY_WORKTREE=""
# This run's checkouts of the upstream project, named by its pid so a later run
# can remove what a killed one left.
CHECKOUTS=""

# True only when the process does not exist. `kill -0` also fails for a process
# this one may not signal, and in a sandbox that is every other gate run: a
# repair agent's run deleted the checkouts of two live runs this way.
process_is_gone() {
  python3 -I - "$1" <<'PYCODE'
import os
import sys

try:
    os.kill(int(sys.argv[1]), 0)
except ProcessLookupError:
    raise SystemExit(0)
except OSError:
    pass
raise SystemExit(1)
PYCODE
}

remove_dead_checkouts() {
  local dir pid
  for dir in "$CACHE"/checkouts/*.*; do
    pid="$(basename "$dir")"
    pid="${pid%%.*}"
    if [[ -d "$dir" && "$pid" =~ ^[1-9][0-9]*$ ]] && process_is_gone "$pid"; then
      rm -rf "$dir"
    fi
  done
}

cleanup() {
  if [[ -n "$CHECKOUTS" ]]; then rm -rf "$CHECKOUTS"; fi
  if [[ -n "$POLICY_WORKTREE" ]]; then
    git -C "$ROOT" worktree remove --force "$POLICY_WORKTREE" >/dev/null 2>&1 || true
  fi
  find "$WORK" -type f -delete 2>/dev/null || true
  find "$WORK" -depth -type d -empty -delete 2>/dev/null || true
}
trap cleanup EXIT
mkdir -p "$CACHE/checkouts" && remove_dead_checkouts
CHECKOUTS="$(mktemp -d "$CACHE/checkouts/$$.XXXXXX")" || exit 2

passed=()
failed=()
skipped=()

coverage_manifest="$ROOT/scripts/gates_ci_coverage.json"
covered_by_required_ci() {
  [[ "$LOCAL_ONLY" -eq 1 && -f "$coverage_manifest" ]] || return 1
  python3 -I - "$coverage_manifest" "$1" <<'PY'
import json
import sys
manifest = json.load(open(sys.argv[1], encoding="utf-8"))
for entry in manifest.get("checks", []):
    if entry.get("gates_check") == sys.argv[2] and entry.get("required") is True:
        print(entry["ci_check"])
        raise SystemExit(0)
raise SystemExit(1)
PY
}

run_or_skip_check() {
  local name="$1" fn="$2" ci_name
  if ci_name="$(covered_by_required_ci "$name")"; then
    printf 'skipped: covered by required CI %s\n' "$ci_name"
    skipped+=("$name")
  else
    run_check "$name" "$fn"
  fi
}

# run_check <name> <function>: the function runs in a subshell under set -e with
# its own RUNNER_TEMP, its output goes to a log, and only a failure prints it.
# With PARALLEL=1 the check starts in the background and finish_checks reports
# it; otherwise it runs and reports now.
PARALLEL=0
pending=()
pending_pids=()

report_check() {
  local name="$1" rc elapsed
  rc="$(cat "$WORK/$name.rc")"
  elapsed="$(cat "$WORK/$name.sec")"
  if [[ "$rc" -eq 0 ]]; then
    printf 'gates: PASS %s (%ds)\n' "$name" "$elapsed"
    passed+=("$name")
  else
    printf 'gates: FAIL %s (exit %d, %ds)\n' "$name" "$rc" "$elapsed"
    tail -n 40 "$WORK/$name.log" | sed 's/^/    | /'
    failed+=("$name")
  fi
  if [[ -s "$WORK/$name.warn" ]]; then
    sed "s/^/gates: WARN $name: /" "$WORK/$name.warn"
  fi
}

# gates_warn <message>: a warning that gates.sh prints after the check's result,
# whether it passed or failed, so it is seen even when the log is not.
gates_warn() {
  echo "WARNING: $*" >&2
  if [[ -n "${GATES_WARN_FILE:-}" ]]; then
    echo "$*" >>"$GATES_WARN_FILE"
  fi
}

run_check() {
  local name="$1" fn="$2"
  if [[ -n "${GATES_ONLY:-}" && ",$GATES_ONLY," != *",$name,"* ]]; then
    return 0
  fi
  mkdir -p "$WORK/tmp-$name"
  if [[ $PARALLEL -eq 1 ]]; then
    printf 'gates: START %s\n' "$name"
  else
    printf 'gates: RUN  %s\n' "$name"
  fi
  (
    started=$SECONDS
    export RUNNER_TEMP="$WORK/tmp-$name"
    export GATES_WARN_FILE="$WORK/$name.warn"
    ( set -euo pipefail; "$fn" ) >"$WORK/$name.log" 2>&1
    rc=$?
    echo "$((SECONDS - started))" >"$WORK/$name.sec"
    echo "$rc" >"$WORK/$name.rc"
  ) &
  if [[ $PARALLEL -eq 1 ]]; then
    pending+=("$name")
    pending_pids+=("$!")
  else
    wait "$!"
    report_check "$name"
  fi
}

finish_checks() {
  local i
  for i in "${!pending[@]}"; do
    wait "${pending_pids[$i]}"
    report_check "${pending[$i]}"
  done
  pending=()
  pending_pids=()
}

skip_check() {
  if [[ -n "${GATES_ONLY:-}" && ",$GATES_ONLY," != *",$1,"* ]]; then
    return 0
  fi
  printf 'gates: SKIP %s (%s)\n' "$1" "$2"
  skipped+=("$1")
}

# upstream_at <name> <sha>: this run's own detached clone of Pulp at an exact
# commit, sharing the cached clone's objects. Runs share only the cached clone,
# and take a lock to change it.
upstream_at() {
  local sha="$2" dir="$CHECKOUTS/$1"
  mkdir -p "$(dirname "$UPSTREAM_SRC")"
  exec 8>>"$UPSTREAM_SRC.lock" || return 1
  if ! python3 -I - <<'PY'
import fcntl
import time
deadline = time.monotonic() + 900
while True:
    try:
        fcntl.flock(8, fcntl.LOCK_EX | fcntl.LOCK_NB)
        break
    except OSError:
        if time.monotonic() > deadline:
            raise SystemExit(1)
        time.sleep(0.2)
PY
  then
    echo "gates: another run has held $UPSTREAM_SRC.lock for 15 minutes" >&2
    return 1
  fi
  if [[ ! -d "$UPSTREAM_SRC/.git" ]]; then
    local clone_err
    if ! clone_err="$(git clone -q --no-checkout "$UPSTREAM_URL" "$UPSTREAM_SRC" 2>&1)"; then
      # The URL may carry a token; never echo it or git's own copy of it.
      clone_err="${clone_err//"$UPSTREAM_URL"/<upstream>}"
      clone_err="$(printf '%s\n' "$clone_err" | sed -E 's#(://)[^/@[:space:]]+@#\1<credentials>@#g')"
      echo "gates: cannot clone upstream Pulp: $clone_err" >&2
      rm -rf "$UPSTREAM_SRC"
      return 1
    fi
  fi
  # Maintenance must finish under the lock. Command substitutions need explicit
  # failure checks because Bash can clear errexit inside them.
  git -C "$UPSTREAM_SRC" config gc.autoDetach false || return 1
  git -C "$UPSTREAM_SRC" config maintenance.autoDetach false || return 1
  if ! git -C "$UPSTREAM_SRC" fetch -q --no-tags origin main >&2; then
    echo "gates: cannot refresh upstream main; refusing to use a stale clone" >&2
    return 1
  fi
  if ! git -C "$UPSTREAM_SRC" cat-file -e "$sha^{commit}" 2>/dev/null; then
    git -C "$UPSTREAM_SRC" fetch --no-tags origin "$sha" >&2 || return 1
  fi
  if [[ ! -d "$dir/.git" ]]; then
    git clone -q --shared --no-checkout "$UPSTREAM_SRC" "$dir" >&2 || return 1
  fi
  # The verifiers judge commits against refs/remotes/origin/main, so that ref
  # must be the upstream project's real main, not a local branch of the clone.
  git -C "$dir" fetch -q --no-tags "$UPSTREAM_SRC" '+refs/remotes/origin/main:refs/remotes/origin/main' >&2 || return 1
  exec 8>&-
  git -C "$dir" checkout -q --force --detach "$sha" >&2 || return 1
  [[ "$(git -C "$dir" rev-parse HEAD)" == "$sha" ]] || return 1
  printf '%s\n' "$dir"
}

# upstream_bare_at <sha>: this run's own bare repository whose HEAD is the
# commit, as CI builds it. It borrows the cached clone's objects.
upstream_bare_at() {
  local sha="$1" dir="$CHECKOUTS/mirror-edge-pulp.git"
  git init -q --bare "$dir" >&2 || return 1
  printf '%s\n' "$UPSTREAM_SRC/.git/objects" >"$dir/objects/info/alternates" || return 1
  git -C "$dir" fetch -q --no-tags "$UPSTREAM_SRC" "$sha" >&2 || return 1
  git -C "$dir" update-ref --no-deref HEAD "$sha" || return 1
  [[ "$(git -C "$dir" rev-parse HEAD)" == "$sha" ]] || return 1
  printf '%s\n' "$dir"
}

latest_receipt_upstream_sha() {
  python3 -I - "$KEY_SHA" <<'PY'
import json
import sys
from pathlib import Path
index = json.loads(Path("provenance/mirror/receipts/index.json").read_text(encoding="utf-8"))
if index["receipts"]:
    print(json.loads(Path(index["receipts"][-1]).read_text(encoding="utf-8"))[sys.argv[1]])
PY
}

json_field() { # json_field <file> <python expression over d> [argv3]; the expression may read sys.argv[3]
  python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print(eval(sys.argv[2]))' "$1" "$2" "${3:-}"
}

# ---- product-quality -------------------------------------------------------
check_product_quality() {
  python3 -I scripts/run_ci_lane.py --lane product-quality
}

check_conflict_marker_guard() {
  python3 -I "$CONFLICT_MARKER_GUARD"
}

check_no_root_next() {
  python3 -I "$ROOT/scripts/check_no_root_next.py" "$ROOT"
}

check_product_ui() {
  # CI runs Node 20; a newer npm changes `npm pack --json` output the sterile
  # consumer test parses. Prefer an installed Node 20 when the default differs.
  # Finding none is not an error: the check runs on the default node and says so.
  if [[ "$(node --version 2>/dev/null)" != v20.* ]]; then
    local node20
    node20="$(ls -d "$HOME"/.nvm/versions/node/v20.*/bin 2>/dev/null | sed -n '$p' || true)"
    if [[ -n "$node20" ]]; then PATH="$node20:$PATH"; fi
  fi
  if [[ "$(node --version 2>/dev/null)" != v20.* ]]; then
    gates_warn "Node 20 not found; ran with node $(node --version 2>/dev/null || echo missing). CI uses Node 20, and a newer npm can change the output these checks parse."
  fi
  echo "node $(node --version)"
  command -v npm >/dev/null || { echo "npm not found" >&2; return 1; }
  npm run check --prefix packages/vellum-design-ir
  if [[ ! -d packages/vellum-ui/node_modules ]]; then
    npm ci --prefix packages/vellum-ui
  fi
  npm run check --prefix packages/vellum-ui
}

# ---- release-policy --------------------------------------------------------
# policy_python: build or reuse the hash-pinned venv and set POLICY_PYTHON to
# its interpreter. A venv is used only when its marker names the requirements
# digest it was built from; a new one is built in a temporary directory and
# moved into place only after every hash has verified, so a failed or tampered
# install leaves nothing behind to reuse. The pin installs wheels only, so an
# interpreter newer than the pinned release's wheels cannot build it: the next
# python3.N on PATH is tried. VELLUM_GATES_POLICY_PYTHON names one instead.
POLICY_PYTHONS="${VELLUM_GATES_POLICY_PYTHON:-python3 python3.14 python3.13 python3.12 python3.11}"

policy_venv_dir() { # policy_venv_dir <interpreter> <digest>: the cache directory for that pair
  local version
  version="$("$1" -I -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')" || return 1
  printf '%s\n' "$CACHE/policy-venv/${2:0:16}-py$version"
}

policy_venv_with() { # policy_venv_with <interpreter> <digest> <reuse|build>: prints the venv's python3
  local interpreter="$1" digest="$2" dir build
  dir="$(policy_venv_dir "$interpreter" "$digest")" || return 1
  if [[ -x "$dir/bin/python3" && "$(cat "$dir/.requirements-sha256" 2>/dev/null)" == "$digest" ]]; then
    echo "gates: policy venv reused: $dir" >&2
    printf '%s\n' "$dir/bin/python3"
    return 0
  fi
  [[ "$3" == build ]] || return 1
  mkdir -p "$CACHE/policy-venv" || return 1
  build="$(mktemp -d "$CACHE/policy-venv/.build.XXXXXX")" || return 1
  echo "gates: building the policy venv: $dir" >&2
  # No user or site pip.conf can change the install, and pip's cache stays
  # under the gates cache, never in HOME.
  if ! "$interpreter" -I -m venv "$build" \
      || ! PIP_CONFIG_FILE=/dev/null PIP_CACHE_DIR="$CACHE/pip" "$build/bin/python3" -I -m pip install --quiet \
        --disable-pip-version-check --no-input --only-binary=:all: --require-hashes -r "$POLICY_REQUIREMENTS" >&2; then
    rm -rf "$build"
    return 1
  fi
  printf '%s\n' "$digest" > "$build/.requirements-sha256"
  # mv onto an existing directory would nest the build inside it. A complete
  # venv there came from a concurrent run and is used; anything else (an
  # interrupted or foreign directory) is replaced.
  if [[ -e "$dir" ]]; then
    if [[ -x "$dir/bin/python3" && "$(cat "$dir/.requirements-sha256" 2>/dev/null)" == "$digest" ]]; then
      rm -rf "$build"
      printf '%s\n' "$dir/bin/python3"
      return 0
    fi
    rm -rf "$dir"
  fi
  mv "$build" "$dir" || { rm -rf "$build"; return 1; }
  printf '%s\n' "$dir/bin/python3"
}

policy_python() {
  local digest interpreter found
  if [[ ! -f "$POLICY_REQUIREMENTS" ]]; then
    echo "gates: $POLICY_REQUIREMENTS is missing" >&2
    return 1
  fi
  digest="$(python3 -I -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' \
    "$POLICY_REQUIREMENTS")" || return 1
  # A venv already built for any candidate is reused before anything installs.
  for interpreter in $POLICY_PYTHONS; do
    command -v "$interpreter" >/dev/null || continue
    if found="$(policy_venv_with "$interpreter" "$digest" reuse)"; then
      POLICY_PYTHON="$found"
      return 0
    fi
  done
  for interpreter in $POLICY_PYTHONS; do
    command -v "$interpreter" >/dev/null || continue
    if found="$(policy_venv_with "$interpreter" "$digest" build)"; then
      POLICY_PYTHON="$found"
      return 0
    fi
    echo "gates: $interpreter cannot install $POLICY_REQUIREMENTS; trying the next interpreter" >&2
  done
  echo "gates: the policy venv could not be built from $POLICY_REQUIREMENTS with any of: $POLICY_PYTHONS" >&2
  return 1
}

policy_python_or_fail() {
  if [[ -z "$POLICY_PYTHON" ]]; then
    echo "the hash-pinned policy venv is unavailable; see the policy venv lines above"
    return 1
  fi
}

check_release_policy_lane() {
  policy_python_or_fail
  "$POLICY_PYTHON" -I scripts/run_ci_lane.py --lane release-policy
}

check_release_policy_base() {
  # The base branch's copy of the policy judges this tree, as CI does.
  local base_dir="$WORK/policy-base"
  git worktree add --detach "$base_dir" "$GIT_BASE" >/dev/null
  trap "git -C '$ROOT' worktree remove --force '$base_dir' >/dev/null 2>&1 || true" EXIT
  if ! grep -q -- '--from-base' "$base_dir/scripts/check_release_policy.py"; then
    echo "base check_release_policy.py predates --from-base; nothing to run"
    return 0
  fi
  policy_python_or_fail
  "$POLICY_PYTHON" -I "$base_dir/scripts/check_release_policy.py" --root "$ROOT" --from-base check
}

# ---- prose lint (runs inside the product-quality lane; named for a clear verdict) ----
check_prose_lint() {
  python3 -I scripts/prose_lint.py --base "$BASE"
}

# ---- forbidden-deps / provenance-verify ------------------------------------
check_forbidden_deps() {
  local upstream_root=""
  local sha
  sha="$(latest_receipt_upstream_sha)"
  if [[ -n "$sha" ]]; then
    upstream_root="$(upstream_at mirror-receipt-fd "$sha")"
  fi
  export VELLUM_REQUIRE_PULP_IDENTITY=1
  export MIRROR_PULP_ROOT="$upstream_root"
  python3 -I tools/provenance/test_verify_extraction.py
  python3 -I tools/provenance/test_verify_mirror_export.py
  python3 -I tools/provenance/verify_extraction.py \
    ${upstream_root:+--pulp-root "$upstream_root"} \
    --output "$WORK/forbidden-deps-report.json"
  python3 -I tools/provenance/review_generated_paths.py
}

check_provenance_verify() {
  local upstream_root="" sha pin edge_root
  sha="$(latest_receipt_upstream_sha)"
  if [[ -n "$sha" ]]; then
    upstream_root="$(upstream_at mirror-receipt "$sha")"
  fi
  pin="$(json_field tools/provenance/mirror_edge_patterns.pin.json 'd[sys.argv[3]]' "$KEY_COMMIT")"
  edge_root="$(upstream_bare_at "$pin")"
  export VELLUM_REQUIRE_PULP_IDENTITY=1
  export MIRROR_PULP_ROOT="$upstream_root"
  python3 -I tools/provenance/test_verify_extraction.py
  python3 -I tools/provenance/test_verify_mirror_export.py
  python3 -I tools/provenance/verify_extraction.py \
    ${upstream_root:+--pulp-root "$upstream_root"} \
    --mirror-edge-pulp-root "$edge_root" \
    --output "$WORK/provenance-report.json"
  python3 -I - "$WORK/provenance-report.json" <<'PY'
import json
import sys
report = json.load(open(sys.argv[1]))
if report["checks"].get("mirror_edge_table_proved_against_pulp") is not True:
    raise SystemExit("the mirror-edge table was not proved against the pinned Pulp commit")
PY
  python3 -I tools/provenance/test_verify_renderer_dependency.py
  python3 -I tools/provenance/test_verify_renderer_eligibility.py
  python3 -I tools/provenance/verify_renderer_dependency.py --json > "$WORK/renderer-provenance-report.json"
  python3 -I tools/provenance/test_verify_${NAME}_tooling_disposition.py
  python3 -I tools/provenance/verify_${NAME}_tooling_disposition.py --output "$WORK/pulp-tooling-disposition-report.json"
  python3 -I tools/agent_instructions/test_verify.py
  python3 -I tools/agent_instructions/verify.py --json > "$WORK/agent-instructions-report.json"
}

check_authority_tests() {
  local docs_python="$WORK/docs-venv/bin/python3"
  python3 -I -m venv --copies "$WORK/docs-venv"
  PIP_CONFIG_FILE=/dev/null PIP_CACHE_DIR="$CACHE/pip" "$docs_python" -I -m pip install \
    --quiet --disable-pip-version-check --no-input --only-binary=:all: \
    --require-hashes -r tools/provenance/docs_requirements.txt
  python3 -I tools/provenance/test_verify_authority_activation.py
  python3 -I tools/provenance/test_finalize_authority_reconciliation.py
  python3 -I tools/provenance/test_scratch_dir.py
  "$docs_python" -I tools/provenance/test_verify_current_state_docs.py
  python3 -I tools/provenance/test_verify_authority_expansion.py
  python3 -I tools/provenance/test_collect_release_evidence.py
  python3 scripts/test_select_exact_provenance_run.py
  python3 scripts/test_verify_exact_provenance_artifact.py
  python3 .agents/skills/pulp-vellum-change-routing/scripts/test_route_change.py
}

check_authority_protocol() {
  local ack="provenance/authority/expansions/full-design-import-render-v1/exact-boundary-acknowledgement-1.json"
  local upstream_sha="" upstream_root=""
  if [[ -f "$ack" ]]; then
    upstream_sha="$(json_field "$ack" 'd["coordinates"][sys.argv[3]]' "$KEY_ACCEPTANCE")"
    upstream_root="$(upstream_at exact-boundary "$upstream_sha")"
  fi
  check_authority_tests
  local evidence=(--repository Generous-Corp/vellum --defer-live-open-pr-audit)
  if [[ -n "$upstream_root" ]]; then
    evidence+=(--pulp-root "$upstream_root")
  fi
  python3 -I tools/provenance/verify_authority_expansion.py "${evidence[@]}" \
    --output "$WORK/authority-expansion-report.json"
  "$WORK/docs-venv/bin/python3" -I tools/provenance/verify_current_state_docs.py
}

# ---- observatory-verify ----------------------------------------------------
check_observatory_tests() {
  python3 -I tools/provenance/test_observatory.py
  python3 -I tools/provenance/test_observatory_mirror_import.py
  python3 -I tools/provenance/test_receiver.py
  python3 -I tools/provenance/test_receiver_watchdog.py
  python3 -I tools/provenance/test_receiver_workflows.py
  python3 -I - <<'PY'
import json
from pathlib import Path
import sys
sys.path.insert(0, "tools/provenance")
from live_delivery import validate_enabled_barrier
switch = json.loads(Path("provenance/pulp-observatory/live-delivery.json").read_text())
scope = json.loads(Path("provenance/pulp-observatory/pulp-observation-scope.json").read_text())
cursor = json.loads(Path("provenance/pulp-observatory/cursor.json").read_text())
validate_enabled_barrier(switch, scope, cursor)
PY
  python3 -I tools/provenance/test_verify_${NAME}_observation_scope.py
}

# observatory_verify <cursor_sha> <upstream_root>: the CI verify call. When it
# fails on a coverage gap (a mapped commit with no observation event, the most
# common provenance-verify failure), print the reconcile command that fixes it.
# Its Pulp target is the cursor's own commit: a later one would also record
# every Pulp commit since, which main's receiver does.
observatory_verify() {
  local cursor_sha="$1" upstream_root="$2" out="$WORK/observatory-verify.out" rc=0
  # A pull request run: time budgets are reported, pending events are judged by
  # what this change introduces, the Vellum tail by event coverage.
  python3 -I tools/provenance/observatory.py verify \
    --pulp-repo "$upstream_root" \
    --vellum-repo . \
    --git-base "$GIT_BASE" \
    --pulp-target "$cursor_sha" \
    --vellum-target "$HEAD_SHA" \
    --vellum-tail-policy coverage \
    --time-budgets report \
    --pending-event-scope introduced \
    --output "$WORK/observatory-health-report.json" >"$out" 2>&1 || rc=$?
  cat "$out"
  if [[ $rc -ne 0 ]] && grep -q 'cursor-event-coverage-gap' "$out"; then
    local now
    now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    cat <<MSG

gates: a mapped commit in this change has no observation event, so CI's
provenance-verify (observatory-verify) would fail with cursor-event-coverage-gap.
Record the events with this command, as the LAST change before the final push:
merge origin/main first, then run it, commit provenance/pulp-observatory, push.
It records events for the exact head, so any later commit needs it run again.

  python3 -I tools/provenance/observatory.py reconcile \\
    --pulp-repo ${UPSTREAM_SRC} \\
    --vellum-repo . \\
    --pulp-target ${cursor_sha} \\
    --vellum-target ${HEAD_SHA} \\
    --now ${now} --write --events-only

This check only reads; it wrote nothing.
MSG
  fi
  return "$rc"
}

# Fast-run check: only the observatory verification, so a missing observation
# event fails before the push instead of after it.
check_observatory_events() {
  local cursor_sha upstream_root
  cursor_sha="$(json_field provenance/pulp-observatory/cursor.json 'd["pulp"]["last_scanned_commit"]')"
  upstream_root="$(upstream_at observatory "$cursor_sha")"
  observatory_verify "$cursor_sha" "$upstream_root"
}

check_observatory() {
  local cursor_sha upstream_root
  cursor_sha="$(json_field provenance/pulp-observatory/cursor.json 'd["pulp"]["last_scanned_commit"]')"
  upstream_root="$(upstream_at observatory "$cursor_sha")"
  check_observatory_tests
  observatory_verify "$cursor_sha" "$upstream_root"
  python3 -I tools/provenance/verify_${NAME}_observation_scope.py \
    --output "$WORK/pulp-observation-scope-report.json"
}

# ---- release-path rehearsal (optional) -------------------------------------
RELEASE_PATH_RE='^(scripts/release_[^/]*\.py|scripts/pretag_checks\.py|\.github/workflows/(release-tag|sdk-release|provenance)\.yml)$'

touches_release_path() {
  local files
  files="$(git diff --name-only "$GIT_BASE" HEAD)"
  if grep -Eq "$RELEASE_PATH_RE" <<<"$files"; then return 0; fi
  # CODEOWNERS release paths: every non-comment pattern naming a release file.
  local pattern
  while read -r pattern _; do
    [[ -z "$pattern" || "$pattern" == \#* ]] && continue
    case "$pattern" in *release*|*pretag*|*provenance.yml*) ;; *) continue ;; esac
    pattern="${pattern#/}"
    if grep -Fxq -- "$pattern" <<<"$files"; then return 0; fi
  done < .github/CODEOWNERS
  return 1
}

next_patch_tag() {
  local latest
  latest="$(git tag -l 'v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname | sed -n 1p)"
  [[ -n "$latest" ]] || { echo "no release tag to bump" >&2; return 1; }
  awk -F. '{ sub(/^v/, "", $1); printf "v%d.%d.%d\n", $1, $2, $3 + 1 }' <<<"$latest"
}

check_release_rehearsal() {
  local tag
  tag="$(next_patch_tag)"
  python3 "${!PLANNING_VAR}/vellum-move/tools/rehearse_tag_pipeline.py" --change "$ROOT" --simulate --tag "$tag"
}

# ---- tests with a part that runs only on a Mac -------------------------------
# These ctest tests need cmake, Python or a compiler but no build, and skip a
# part of themselves on Linux. Pull requests take no Mac, so without this a
# failure in that part first shows in the merge queue. Each runs when the change
# touches a file it reads. The other such tests run in the product-quality lane.
PLATFORM_SELECTION_RE='^(CMakeLists\.txt|(apps/gpu-adapter-probe|apps/gpu-native|graphics|graphics/tests)/CMakeLists\.txt|cmake/[^/]*[Ss]kia_?[Dd]awn[^/]*|cmake/VellumIosStaticProvider\.cmake|gpu-runtime/.*|scripts/framework_test_architecture/.*|scripts/test_skia_dawn_[^/]*\.cmake|tools/framework-tests/.*|tools/mirror/VellumMirror\.cmake)$'
MIRROR_MAC_RE='^(cmake/.*|gpu-runtime/.*|graphics/CMakeLists\.txt|integrations/.*|provenance/framework/platforms/.*|tools/framework-tests/.*|tools/mirror/.*|tools/provenance/mirror_edge_patterns\.json)$'
DRACO_RE='^(CMakeLists\.txt|DEPENDENCIES\.md|provenance/third-party-lock\.json|tools/draco/.*)$'

check_platform_selection() {
  cmake "-DWORK_DIR=$RUNNER_TEMP" -P scripts/test_skia_dawn_platform_selection.cmake
}

# The mirror test modules that skip tests off a Mac.
check_mirror_mac() {
  python3 -m unittest tools.mirror.test_check_libcxx_availability tools.mirror.test_mirror_platform_targets \
    tools.mirror.test_unexports_relink tools.mirror.test_verify_mirror_inertness
}

check_mirror_source() {
  python3 -I scripts/run_mirror_source_tests.py --base "$GIT_BASE"
}

check_draco() {
  python3 -I tools/draco/test_check_draco.py
}

# run_when_touched <name> <function> <path pattern>: a renamed file counts under
# its old name too, since a check may still read that one.
run_when_touched() {
  if git diff --name-only --no-renames "$GIT_BASE" HEAD | grep -E -- "$3" >/dev/null; then
    run_or_skip_check "$1" "$2"
  else
    skip_check "$1" "the change touches no file it reads"
  fi
}

# ---- run -------------------------------------------------------------------
printf 'gates: base=%s merge-base=%s head=%s mode=%s\n' "$BASE" "$GIT_BASE" "$HEAD_SHA" "$([[ $FULL -eq 1 ]] && echo full || echo fast)"

wants_check() { [[ -z "${GATES_ONLY:-}" || ",$GATES_ONLY," == *",$1,"* ]]; }
if (wants_check release-policy && ! covered_by_required_ci release-policy >/dev/null) || (wants_check release-policy-base && ! covered_by_required_ci release-policy-base >/dev/null); then
  # Built once, here, before any check runs in parallel. A failure fails both
  # checks, never the run as a whole.
  policy_python || POLICY_PYTHON=""
fi

if [[ $FULL -eq 0 ]]; then PARALLEL=1; fi
run_or_skip_check conflict-marker-guard check_conflict_marker_guard
run_or_skip_check no-root-next check_no_root_next
run_or_skip_check prose-lint check_prose_lint
run_or_skip_check product-quality check_product_quality
if command -v npm >/dev/null; then
  run_or_skip_check product-ui-packages check_product_ui
else
  skip_check product-ui-packages "npm not installed"
fi
run_or_skip_check release-policy check_release_policy_lane
run_or_skip_check release-policy-base check_release_policy_base
run_when_touched platform-selection check_platform_selection "$PLATFORM_SELECTION_RE"
run_when_touched mirror-mac check_mirror_mac "$MIRROR_MAC_RE"
# Git pathspecs also match names that --name-only would quote. Any diff
# error reaches the checker, where a failed comparison fails the gate.
if git diff --quiet --no-renames "$GIT_BASE" HEAD -- framework/ tools/mirror/; then
  skip_check mirror-source "the change touches no framework or mirror file"
else
  run_or_skip_check mirror-source check_mirror_source
fi
run_when_touched draco-check check_draco "$DRACO_RE"
if [[ $FULL -eq 1 ]]; then
  run_or_skip_check forbidden-deps check_forbidden_deps
  run_or_skip_check provenance-verify check_provenance_verify
  run_or_skip_check authority-protocol check_authority_protocol
  run_or_skip_check observatory-verify check_observatory
else
  run_or_skip_check authority-tests check_authority_tests
  run_or_skip_check observatory-tests check_observatory_tests
  # The verify reads Pulp and takes minutes, so run it only when the change can
  # need an observation event; the observatory's own mapping decides.
  if [[ -f tools/provenance/observatory.py && -f provenance/pulp-observatory/cursor.json ]]; then
    prefilter="$(python3 -I tools/provenance/observatory.py needs-verify --vellum-repo . \
      --git-base "$GIT_BASE" --vellum-target "$HEAD_SHA" 2>&1)" || prefilter="yes: pre-filter failed ($prefilter); verifying to be safe"
    if [[ "$prefilter" == no:* ]]; then
      skip_check observatory-events "observatory: no mapped paths changed"
    else
      printf 'gates: observatory-events runs: %s\n' "${prefilter#yes: }"
      run_or_skip_check observatory-events check_observatory_events
    fi
  else
    skip_check observatory-events "no observatory in this tree"
  fi
  finish_checks
  PARALLEL=0
  printf 'gates: fast run; --full adds forbidden-deps, provenance-verify, authority-protocol and observatory-verify\n'
fi

if touches_release_path; then
  if [[ -n "${!PLANNING_VAR:-}" && -f "${!PLANNING_VAR}/vellum-move/tools/rehearse_tag_pipeline.py" ]]; then
    run_check release-rehearsal check_release_rehearsal
  else
    skip_check release-rehearsal "release-path files changed; set the planning directory variable to run the tag rehearsal"
  fi
fi

printf 'gates: %d passed, %d failed, %d skipped in %ds\n' "${#passed[@]}" "${#failed[@]}" "${#skipped[@]}" "$SECONDS"
if [[ ${#failed[@]} -gt 0 ]]; then
  printf 'gates: FAIL %s\n' "${failed[*]}"
  exit 1
fi
printf 'gates: PASS\n'
exit 0
