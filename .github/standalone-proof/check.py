"""Starts the app, sweeps its cursors, then reads it through the desktop's real
accessibility registry. Usage: check.py APP PROBE lost|kept|baseline"""
import os, re, subprocess, sys, time
import gi
gi.require_version("Atspi", "2.0")
from gi.repository import Atspi

app, probe, want = sys.argv[1:]
log = open("app.log", "w+")
run = subprocess.Popen([app], stdout=log, stderr=subprocess.STDOUT)


def tree():
    return subprocess.run(["xwininfo", "-root", "-tree"], capture_output=True, text=True).stdout


window = None
for _ in range(120):
    time.sleep(0.5)
    found = re.search(r'^\s+(0x[0-9a-f]+) "[^"]*Cursor App[^"]*"', tree(), re.M)
    if found:
        window = found.group(1)
        break
    if run.poll() is not None:
        break
if not window:
    print(tree(), open("app.log").read())
    sys.exit("PROOF no window")
time.sleep(5)
print(tree())
swept = subprocess.run([probe, window], capture_output=True, text=True, timeout=600)
print(swept.stdout, swept.stderr)
at = tuple(map(int, re.search(r"WINDOW \d+x\d+ at (-?\d+),(-?\d+)", swept.stdout).groups()))
shapes = [(int(n), tuple(map(int, box))) for n, *box in
          re.findall(r"^CURSOR \S+ \S+ (\d+) (\d+),(\d+)-(\d+),(\d+)$", swept.stdout, re.M)]
# Each 80x60 view covers 4x3 points of the sweep, and only those.
places = sorted(box for n, box in shapes if n == 12 and (box[2] - box[0], box[3] - box[1]) == (60, 40))
gaps = [b[0] - a[0] for a, b in zip(places, places[1:])]
three = len(places) == 3 and gaps == [120, 120]
print("PROOF cursors: %d pictures, one per view: %s %s" % (len(shapes), "yes" if three else "no", places))


def slider(node, depth=0):
    if node is None or depth > 12:
        return None
    if node.get_name() == "Gain" and node.get_role_name() == "slider":
        return node
    for i in range(node.get_child_count()):
        hit = slider(node.get_child_at_index(i), depth + 1)
        if hit:
            return hit
    return None


Atspi.init()
gain = None
for _ in range(40):
    try:
        gain = slider(Atspi.get_desktop(0))
    except Exception as error:
        print("registry:", error)
    if gain:
        break
    time.sleep(0.5)
read = moved = placed = False
if gain:
    box = gain.get_extents(Atspi.CoordType.SCREEN)
    value = gain.get_value_iface()
    before = value.get_current_value()
    read = before == 3
    # Gain is 120 below the first view; its left edge is the same.
    placed = three and (box.x, box.y, box.width, box.height) == (
        at[0] + places[0][0] - 10, at[1] + places[0][1] - 10 + 120, 200, 24)
    value.set_current_value(7)
    time.sleep(1)
    moved = "app: gain is now 7.0" in open("app.log").read()
    print("PROOF slider: value %s, extents %s,%s %sx%s" % (before, box.x, box.y, box.width, box.height))
print("PROOF screen reader: finds it: %s, reads it: %s, moves it: %s, right place: %s" % (
    *("yes" if v else "no" for v in (gain, read, moved, placed)),))
alive = run.poll() is None
print("PROOF app still open:", "yes" if alive else "no")
run.terminate()
run.wait(20)
print(open("app.log").read()[-3000:])
if want == "lost":
    good = alive and len(shapes) == 1 and not gain
elif want == "baseline":
    good = alive and three and bool(gain) and read and moved
else:
    good = alive and three and bool(gain) and read and moved and placed
print("PROOF want %s: %s" % (want, "as wanted" if good else "NOT AS WANTED"))
sys.exit(0 if good else 1)
