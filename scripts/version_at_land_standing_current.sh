#!/usr/bin/env bash
set -euo pipefail
planned=${1:?planned commit is required}
fetched=${2:?fetched commit is required}
main=${3:?planned main commit is required}
resolve() {
  local value
  value=$(git rev-parse --verify --quiet "$1") || return 1
  [ -n "$value" ] || return 1
  printf '%s\n' "$value"
}
planned=$(resolve "$planned^{commit}") || exit 1
fetched=$(resolve "$fetched^{commit}") || exit 1
main=$(resolve "$main^{commit}") || exit 1
for commit in "$planned" "$fetched"; do
  parents=$(git show -s --format=%P "$commit") || exit 1
  [ "$parents" = "$main" ] || exit 1
done
planned_tree=$(resolve "$planned^{tree}") || exit 1
fetched_tree=$(resolve "$fetched^{tree}") || exit 1
[ "$planned_tree" = "$fetched_tree" ]
