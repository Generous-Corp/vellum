#!/bin/bash
# make-patch.sh PULP_WORKTREE [DIR]: refreshes fix/ or DIR/ from its HEAD, against Pulp main.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); out=$here/${2:-fix}; mkdir -p "$out"; base=$(git -C "$1" merge-base origin/main HEAD)
echo "$base" > "$out/base"
git -C "$1" diff --binary --full-index "$base" HEAD > "$out/pulp.patch"
git -C "$1" rev-parse 'HEAD^{tree}' > "$out/tree"
