#!/bin/bash
# Type into the text field of a Vellum editor in the SDL window.
# Usage: drive-text.sh APP OUT_DIR
set -uo pipefail
export LC_ALL=C.UTF-8
app=$1; out=$2/shots; mkdir -p "$out"
export VK_DRIVER_FILES VK_ICD_FILENAMES PULP_AUDIO_DEVICE=null
VK_DRIVER_FILES=$(find /usr/share/vulkan -name 'lvp_icd*.json' | head -1); VK_ICD_FILENAMES=$VK_DRIVER_FILES
if [ -z "${INNER:-}" ]; then
  INNER=1 exec env -u CI xvfb-run -a -s "-screen 0 1280x1024x24 -noreset" dbus-run-session -- "$0" "$@"
fi
openbox > /dev/null 2>&1 & wm=$!; sleep 2
"$app" > "$out/text.log" 2>&1 & pid=$!
id=""
for _ in $(seq 1 60); do id=$(xwininfo -root -tree | awk '/"Pulp Text App/ {print $1; exit}'); [ -n "$id" ] && break; sleep 1; done
[ -n "$id" ] || { echo "drive: no text window"; cat "$out/text.log"; exit 1; }
sleep 6; timeout 10 xdotool windowactivate --sync "$id"
eval "$(xdotool getwindowgeometry --shell "$id")"
xdotool mousemove --window "$id" $((WIDTH/3)) $((HEIGHT/2)) click 1; sleep .5
xdotool type --delay 80 "Hi a,b 12x"; xdotool key --delay 80 BackSpace; sleep 1
import -window "$id" "$out/7-text.png"
wmctrl -i -c "$id"; for _ in $(seq 1 20); do kill -0 $pid 2>/dev/null || break; sleep 1; done
kill -0 $pid 2>/dev/null && { echo "drive: text app did not close"; kill -9 $pid; }
wait $pid; rc=$?; kill $wm
echo "drive: text app exit $rc, last: $(grep 'text field:' "$out/text.log" | tail -1)"; tail -20 "$out/text.log"
[ $rc = 0 ] && [ "$(grep 'text field:' "$out/text.log" | tail -1)" = "text field: [Hi a,b 12]" ]
