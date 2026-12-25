#!/bin/bash
# Usage: show.sh APP SHOTS NAME, under an X server.
set -uo pipefail
export LC_ALL=C.UTF-8
app=$1; out=$2; name=$3; tag=${name// /-}
openbox > /dev/null 2>&1 & wm=$!; sleep 2
"$app" > "$out/$tag.log" 2>&1 & pid=$!
id=""
for _ in $(seq 1 30); do
  kill -0 $pid 2>/dev/null || break
  id=$(xwininfo -root -tree | grep -F "\"Pulp $name" | awk '{print $1; exit}'); [ -n "$id" ] && break; sleep 1
done
echo "=== $name on Linux"
if [ -n "$id" ]; then
  sleep 5; echo "show: window $id, running $(kill -0 $pid 2>/dev/null && echo yes || echo no)"
  xwininfo -id "$id" -tree | sed -n 1,12p
  timeout 10 xdotool windowactivate --sync "$id"; import -window root "$out/$tag-1-open.png"
  xdotool key --clearmodifiers ctrl+comma; sleep 3; import -window root "$out/$tag-2-after-ctrl-comma.png"
  xwininfo -root -tree | grep '"Pulp'
  wmctrl -i -c "$id"; sleep 5
else
  echo "show: NO WINDOW"; import -window root "$out/$tag-1-open.png"
fi
kill -0 $pid 2>/dev/null && { echo "show: still running, stopped by the script"; kill $pid; }
wait $pid; echo "show: exit $?"; echo "--- its output"; tail -40 "$out/$tag.log"
kill $wm
