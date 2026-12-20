#!/usr/bin/env bash

# Check one CTest -N selection without treating scanner errors as a missing test.
assert_ctest_selection() {
  local expectation="$1"
  local selection="$2"
  local test_name="$3"
  local scan_result

  if scan_result="$(awk -v name="$test_name" '
      BEGIN { state = 0; total = -1; tests = 0; found = 0; malformed = 0; banner = 0 }
      /^Internal ctest changing into directory: .+$/ {
        if (state != 0 || banner) malformed = 1
        banner = 1
        next
      }
      /^Test project( |$)/ {
        if (state != 0) malformed = 1
        state = 1
        next
      }
      /^[[:space:]]+Test #[0-9]+: .+$/ {
        if (state != 1) {
          malformed = 1
          next
        }
        test = $0
        sub(/^[[:space:]]+Test #[0-9]+: /, "", test)
        tests++
        if (test == name) found = 1
        next
      }
      /^Total Tests: [0-9]+$/ {
        if (state != 1) {
          malformed = 1
        } else {
          total = $3
          state = 2
        }
        next
      }
      /^[[:space:]]*$/ { next }
      { malformed = 1 }
      END {
        if (state != 2 || total < 0 || total != tests || malformed) {
          print "invalid"
          exit 2
        }
        print found ? "match" : "no-match"
      }' <<<"$selection")"; then
    :
  else
    echo "::error::invalid CTest selection for $test_name"
    return 1
  fi

  if [[ "$scan_result" == match ]]; then
    if [[ "$expectation" == absent ]]; then
      echo "::error::$test_name is present in the non-GUI CTest selection"
      return 1
    fi
    return 0
  fi

  if [[ "$scan_result" == no-match && "$expectation" == absent ]]; then
    return 0
  fi
  if [[ "$scan_result" == no-match ]]; then
    echo "::error::$test_name is absent from the unfiltered CI CTest selection"
    return 1
  fi

  echo "::error::invalid CTest scan result for $test_name"
  return 1
}
