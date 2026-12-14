#!/usr/bin/env bash
# Prints "true" when the change under test touches a tracing, mirror, runtime
# or renderer-pin path (so the tracing-ON check applies), "false" only after a
# successful scan found none. Any failure to establish the range or to read it
# prints "true": an unreadable selector never skips the check.
#
# Environment: GITHUB_EVENT_NAME, GITHUB_SHA, EVENT_BEFORE (push before SHA).
set -u
sha="${GITHUB_SHA:?GITHUB_SHA is required}"
pattern='^(framework/core/runtime/|cmake/VellumTracing\.cmake$|tools/tracing/|tools/mirror/|mirror/|provenance/mirror/|provenance/framework/|provenance/third-party-lock\.json$|gpu-runtime/renderer-lock\.json$|tools/framework-tests/(CMakeLists\.txt|trace_consumer_test\.cpp|trace_shape\.hpp|native_trace_test\.cpp)$|framework/core/render/src/frame_trace_adapter\.cpp$|framework/core/render/include/|CMakeLists\.txt$|\.github/workflows/gpu-macos\.yml$)'

base=""
case "${GITHUB_EVENT_NAME:-}" in
  merge_group)
    # A queue entry is diffed against main's tip: its first parent can already
    # hold earlier queued entries.
    base="$(git rev-parse -q --verify 'refs/remotes/origin/main^{commit}')" &&
      [ "$base" != "$(git rev-parse "$sha^{commit}")" ] &&
      git merge-base --is-ancestor "$base" "$sha" || base=""
    ;;
  push)
    # The whole push: an earlier commit of it can hold the tracing change.
    before="${EVENT_BEFORE:-}"
    if [[ "$before" =~ ^[0-9a-f]{40,64}$ && ! "$before" =~ ^0+$ ]]; then
      base="$(git rev-parse -q --verify "$before^{commit}")" || base=""
    fi
    ;;
  *)
    base="$(git rev-parse -q --verify "$sha^1")" || base=""
    ;;
esac

paths="$(mktemp)" || { echo true; exit 0; }
trap 'rm -f "$paths"' EXIT
if [ -z "$base" ] || ! git diff -z --name-only --no-renames "$base" "$sha" > "$paths"; then
  echo "No comparison range could be established; the tracing-ON check runs." >&2
  echo true
  exit 0
fi
# NUL-delimited records are literal paths (git quotes names otherwise).
while IFS= read -r -d '' path; do
  if [[ "$path" =~ $pattern ]]; then
    echo true
    exit 0
  fi
done < "$paths"
echo false
