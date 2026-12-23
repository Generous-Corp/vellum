#!/usr/bin/env bash
# Run one command beside later workflow steps and join it before the verdict.
#
#   background_lane.sh start NAME DIR -- COMMAND...   run COMMAND in DIR, detached
#   background_lane.sh join NAME [TIMEOUT_SECONDS]    wait, replay its log, exit with its status
#
# State lives in ${BACKGROUND_LANE_STATE:-$RUNNER_TEMP}. `join` fails closed: a
# command that was never started, a missing exit status and a timeout (default
# 1800 s, after which the command is killed) all fail the step.
set -uo pipefail

state="${BACKGROUND_LANE_STATE:-${RUNNER_TEMP:-}}"
[ -n "$state" ] && [ -d "$state" ] || { echo "background_lane: no state directory" >&2; exit 2; }
action="${1:-}"; name="${2:-}"
[ -n "$name" ] || { echo "usage: background_lane.sh start|join NAME ..." >&2; exit 2; }
log="$state/$name.log"; status="$state/$name.status"; pidfile="$state/$name.pid"

case "$action" in
  start)
    dir="${3:-}"
    [ -d "$dir" ] && [ "${4:-}" = -- ] && [ "$#" -ge 5 ] || { echo "usage: background_lane.sh start NAME DIR -- COMMAND..." >&2; exit 2; }
    shift 4
    rm -f "$log" "$status" "$status.tmp" "$pidfile"
    (
      cd "$dir" || { echo 97 > "$status.tmp"; mv "$status.tmp" "$status"; exit 0; }
      "$@"
      echo $? > "$status.tmp"
      mv "$status.tmp" "$status"
    ) > "$log" 2>&1 < /dev/null &
    echo $! > "$pidfile"
    echo "background_lane: started $name (pid $(cat "$pidfile"))"
    ;;
  join)
    timeout="${3:-1800}"
    [ -f "$pidfile" ] || { echo "background_lane: $name was never started" >&2; exit 1; }
    waited=0
    while [ ! -f "$status" ]; do
      if [ "$waited" -ge "$timeout" ]; then
        # Stop the wrapper before its command. Killing the command first lets the
        # wrapper wake up and write a status file after this join has returned.
        wrapper="$(cat "$pidfile")"
        children="$(pgrep -P "$wrapper" 2>/dev/null)"
        # shellcheck disable=SC2086 # one pid per word
        kill "$wrapper" $children 2>/dev/null
        for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$wrapper" 2>/dev/null || break; sleep 0.1; done
        cat "$log"
        echo "background_lane: $name did not finish within ${timeout}s" >&2
        exit 124
      fi
      sleep "${BACKGROUND_LANE_POLL:-2}"; waited=$((waited + ${BACKGROUND_LANE_POLL:-2}))
    done
    cat "$log"
    code="$(cat "$status")"
    case "$code" in ''|*[!0-9]*) echo "background_lane: $name left no usable status" >&2; exit 1;; esac
    echo "background_lane: $name exited $code after ${waited}s of waiting"
    exit "$code"
    ;;
  *) echo "usage: background_lane.sh start|join NAME ..." >&2; exit 2;;
esac
