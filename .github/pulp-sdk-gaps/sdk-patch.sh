#!/bin/bash
# sdk-patch.sh SDK: applies this patch's changes to CMake files and headers to a
# released SDK. Whole files from a newer main would not fit that SDK.
set -euo pipefail
s=$1; bad=0
while read -r f; do
 case $f in core/*/include/*) t="$s/include/${f#core/*/include/}";; *) t=$(find "$s/lib/cmake" -name "$(basename "$f")" | head -1); [ -n "$t" ] || t="$s/lib/cmake/Pulp/$(basename "$f")";; esac
 if [ ! -f "$t" ]; then
  if git cat-file -e "${BASE:-HEAD}:$f" 2>/dev/null; then echo "not in this SDK: $f"; else mkdir -p "$(dirname "$t")"; cp "$f" "$t"; echo "added $f"; fi; continue
 fi
 perl -pi -e 's/\r$//' "$t"
 git diff ${BASE:-HEAD} -- "$f" | patch --no-backup-if-mismatch -s "$t" && echo "patched $f" || { echo "REJECTED $f"; cat "$t.rej" 2>/dev/null; bad=1; }
done < <(git diff --name-only ${BASE:-HEAD} -- 'core/*/include/*' tools/cmake)
exit $bad
