#!/bin/bash
# Drive an app with a real Vellum editor in the SDL window under Xvfb and a
# window manager. Usage: drive.sh APP OUT_DIR
set -uo pipefail
# The title has a long dash, which xdotool cannot match in the C locale.
export LC_ALL=C.UTF-8
app=$1; out=$2/shots; mkdir -p "$out"
export VK_DRIVER_FILES VK_ICD_FILENAMES PULP_AUDIO_DEVICE=null
VK_DRIVER_FILES=$(find /usr/share/vulkan -name 'lvp_icd*.json' | head -1); VK_ICD_FILENAMES=$VK_DRIVER_FILES
if [ -z "${INNER:-}" ]; then
  INNER=1 exec env -u CI xvfb-run -a -s "-screen 0 1280x1024x24 -noreset" dbus-run-session -- "$0" "$@"
fi
openbox > "$out/openbox.log" 2>&1 &
wm=$!; sleep 2
echo "drive: $app"; ldd "$app" | grep "not found"
colours() { identify -format '%k colours, %wx%h' "$1"; }
start() { # name
  "$app" > "$out/$1.log" 2>&1 & pid=$!
  id=""
  for _ in $(seq 1 60); do id=$(xdotool search --onlyvisible --name "Pulp Vellum App" 2>/dev/null | head -1); [ -n "$id" ] && break; sleep 1; done
  [ -n "$id" ] || { echo "drive: no window"; xwininfo -root -tree | head -40; cat "$out/$1.log"; exit 1; }
  sleep 6; xdotool windowactivate --sync "$id"
}
shot() { import -window "$id" "$out/$1.png"; echo "shot $1: $(colours "$out/$1.png") $(xdotool getwindowgeometry "$id" | tr '\n' ' ')"; }
stop() { # name
  wmctrl -i -c "$id"
  for _ in $(seq 1 20); do kill -0 $pid 2>/dev/null || break; sleep 1; done
  if kill -0 $pid 2>/dev/null; then echo "drive: $1 did not close"; kill -9 $pid; fi
  wait $pid; echo "drive: $1 exit $?"; tail -30 "$out/$1.log"
}
start first; xwininfo -tree -id "$id" | tail -12; shot 1-open
eval "$(xdotool getwindowgeometry --shell "$id")"
# Drag upwards and across from several points; which one is a control shows in the shots.
for f in "50 50" "50 35" "25 50" "50 65"; do set -- $f
  xdotool mousemove --window "$id" $((WIDTH*$1/100)) $((HEIGHT*$2/100)); sleep .3; xdotool mousedown 1
  for i in $(seq 1 12); do xdotool mousemove_relative -- 5 -5; sleep .05; done; xdotool mouseup 1; sleep .7; shot "2-drag-$1-$2"
done
xdotool click 4; sleep .5; shot 3-wheel
xdotool windowsize "$id" $((WIDTH*3/2)) $((HEIGHT*3/2)); sleep 2; shot 4-larger
xdotool key --clearmodifiers space; sleep .5
xdotool key --clearmodifiers ctrl+comma; sleep 2; xdotool search --onlyvisible --name "" 2>/dev/null | while read -r w; do n=$(xdotool getwindowname "$w"); [ -n "$n" ] && echo "window: $n"; done
import -window root "$out/5-root.png"
stop first
start second; shot 6-reopened; stop second
kill $wm
