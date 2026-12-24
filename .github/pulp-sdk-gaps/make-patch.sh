#!/bin/bash
# make-patch.sh PULP_WORKTREE: refreshes fix/ from its HEAD.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
echo 6b1cdd2138dd6e4a8e28b0832ddd3ff6b9e93c42 > "$here/fix/base"
git -C "$1" diff --binary --full-index 6b1cdd2138dd6e4a8e28b0832ddd3ff6b9e93c42 HEAD > "$here/fix/pulp.patch"
git -C "$1" rev-parse 'HEAD^{tree}' > "$here/fix/tree"
