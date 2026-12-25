#!/bin/bash
# Public Pulp at the base commit plus the patch, in ./pulp, checked by tree id.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
git clone -q --filter=blob:none https://github.com/Generous-Corp/pulp pulp
cd pulp
git checkout -q "$(tr -d '\r\n' < "$here/base")"
git apply --index "$here/pulp.patch"
tree=$(git write-tree); echo "tree $tree"
test "$tree" = "$(tr -d '\r\n' < "$here/tree")"
./setup.sh --ci --deps-only > ../setup.log 2>&1 || { tail -60 ../setup.log; exit 1; }
