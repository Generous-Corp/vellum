#!/usr/bin/env bash
# Write every release of a repository, drafts included, as `gh api --slurp` pages.
#
# Usage: read_releases.sh <owner/repository> <output file>
#
# GitHub cuts the list into pages by position. A draft that another job deletes
# between two page requests moves the next page's first row onto the page
# already read, so one read can miss a release. This reads the whole list until
# two reads in a row agree and no id repeats, and fails after six reads. It is
# shell, not Python, because the cleanup jobs that use it hold a write token.
set -euo pipefail
repository="$1" output="$2" before=none
for try in 1 2 3 4 5 6; do
  [ "$try" -le 2 ] || sleep 2
  gh api --paginate --slurp "repos/$repository/releases?per_page=100" > "$output.partial"
  rows="$(jq -c '[.[][] | [.id, .tag_name, .draft, .prerelease, .published_at]]
    | if (map(.[0]) | unique | length) == length then . else "an id repeats" end' "$output.partial")"
  if [ "$rows" = "$before" ] && [ "${rows:0:1}" = "[" ]; then
    mv "$output.partial" "$output"
    exit 0
  fi
  before="$rows"
done
echo "::error::the release list did not settle in $try reads" >&2
exit 1
