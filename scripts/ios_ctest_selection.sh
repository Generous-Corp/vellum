#!/usr/bin/env bash

# Check one CTest -N selection without treating scanner errors as a missing test.
assert_ctest_selection() {
  local expectation="$1"
  local selection="$2"
  local test_name="$3"
  local scan_result

  if scan_result="$(awk -v name="$test_name" \
      '$1 == "Test" && $NF == name { found = 1 } END { print found ? "match" : "no-match" }' \
      <<<"$selection")"; then
    :
  else
    echo "::error::failed to scan the CTest selection for $test_name"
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
