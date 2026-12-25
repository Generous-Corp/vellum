#!/bin/bash
# make-patch.sh PULP_WORKTREE: refreshes base, pulp.patch and tree from its HEAD.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); base=$(git -C "$1" merge-base origin/main HEAD)
echo "$base" > "$here/base"
git -C "$1" diff --binary --full-index "$base" HEAD > "$here/pulp.patch"
git -C "$1" rev-parse 'HEAD^{tree}' > "$here/tree"
