#!/usr/bin/env bash
set -euo pipefail
planned=${1:?planned commit is required}
fetched=${2:?fetched commit is required}
test "$(git rev-parse "$planned^")" = "$(git rev-parse "$fetched^")"
test "$(git rev-parse "$planned^{tree}")" = "$(git rev-parse "$fetched^{tree}")"
