#!/bin/bash
# make-patch.sh PULP_WORKTREE: refreshes fix/ from its HEAD, against Pulp main.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); base=$(git -C "$1" merge-base origin/main HEAD)
echo "$base" > "$here/fix/base"
git -C "$1" diff --binary --full-index "$base" HEAD > "$here/fix/pulp.patch"
git -C "$1" rev-parse 'HEAD^{tree}' > "$here/fix/tree"
