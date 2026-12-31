#!/usr/bin/env python3
"""Black-box proof of a host that runs an application without a window: its
steps, state file, tree dump, custom component and the pixels it captures.

usage: test_headless_host.py HOST BACKEND SHEEN_COMPONENT [--no-window-code]
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cli"))
from vellum_png import RgbaImage, read_png  # noqa: E402

BUNDLE = r"""
(() => {
  let state = { title: "", count: 0, drag: "none", key: "none" };
  let late = "no";
  let dirty = false;
  setTimeout(() => { late = "yes"; dirty = true; }, 30);
  const text = (id, value, color) => ({ type: "text", id, style: { height: 24, fontSize: 18, color },
    children: [{ type: "text-run", id: id + "/run", text: value, children: [] }] });
  const tree = () => ({
    type: "stack", id: "screen", style: { width: 320, height: 240, backgroundColor: "#000000" },
    events: { keyDown: "key" },
    children: [
      { type: "text-input", id: "title", primitiveVersion: 1, value: state.title, placeholder: "",
        selection: { start: state.title.length, end: state.title.length },
        style: { width: 200, height: 32 }, children: [],
        events: { change: "change", compositionStart: "none", compositionUpdate: "none", compositionEnd: "none" } },
      { type: "button", id: "add", style: { width: 100, height: 30, backgroundColor: "#0000FF" },
        events: { press: "add", drag: "drag" }, children: [] },
      text("ink", "WWWWWWWW", state.count > 2 ? "#000000" : "#FF0000"),
      text("status", [state.count, state.drag, state.key, late].join(" "), "#000000"),
      { type: "custom", id: "sheen", component: "sheen", properties: { angle: 360 },
        style: { width: 100, height: 40 }, children: [] }] });
  const render = () => { dirty = false; return JSON.stringify({
    protocol: "vellum.authoring-host.v1", tree: tree() }); };
  const actions = {
    none() {}, add() { state.count += 1; }, change(event) { state.title = event.value; },
    drag(event) { state.drag = `${event.x - event.startX},${event.y - event.startY}`; },
    key(event) { state.key = event.key; },
  };
  globalThis.__vellum = {
    protocol: "vellum.authoring-host.v1", renderJSON: render, pumpJSON: render, isDirty: () => dirty,
    dispatchJSON(request) { const { action, payload } = JSON.parse(request); actions[action](payload); return render(); },
    hasCommand: () => false,
    snapshotStateJSON: () => JSON.stringify(state),
    restoreStateJSON(snapshot) { state = JSON.parse(snapshot); return render(); },
  };
})();
"""


def count(image: RgbaImage, matches) -> int:
    pixels = image.pixels
    return sum(1 for at in range(0, len(pixels), 4) if matches(*pixels[at:at + 3]))


def red(r: int, g: int, b: int) -> bool:
    return r > 150 and g < 60 and b < 60


def small_files() -> None:
    """No file of this process grows past 64 bytes, as on a full disk."""
    import resource
    resource.setrlimit(resource.RLIMIT_FSIZE, (64, 64))


def main() -> int:
    host, backend, sheen = sys.argv[1:4]
    failures: list[str] = []

    def expect(condition: bool, message: str, run: subprocess.CompletedProcess | None = None) -> None:
        if not condition:
            failures.append(message + (f"\n{run.stdout}{run.stderr}" if run else ""))

    with tempfile.TemporaryDirectory() as temporary:
        # A directory outside ASCII, which Windows' narrow paths cannot name.
        root = Path(temporary) / "\u00e4\u65e5\u672c"
        root.mkdir()
        bundle = root / "app.js"
        bundle.write_text(BUNDLE, encoding="utf-8")

        def run(*arguments: str, component: bool = True, limit=None) -> subprocess.CompletedProcess:
            command = [host, "--bundle", str(bundle)]
            if component:
                command += ["--component", f"sheen={sheen}"]
            # Without the signal, a write past the limit is an error like any other.
            return subprocess.run([*command, *arguments], text=True, encoding="utf-8", capture_output=True,
                                  check=False, timeout=120, preexec_fn=limit, restore_signals=limit is None)

        def refused(reason: str, *arguments: str, component: bool = True) -> None:
            result = run(*arguments, component=component)
            expect(result.returncode not in (0, None) and reason in result.stderr, f"not refused: {reason}", result)

        state = root / "new" / "state.json"
        dump = root / "tree.json"
        steps = run("--state-file", str(state), "--dump-tree", str(dump), "--capture-dir", str(root / "out"),
                    "--input", "title", "Board ", "--compose", "title", "\u65e5\u672c\u8a9e",
                    # A drag presses its target too.
                    "--press", "add", "--drag", "add", "12", "9", "--key-down", "screen", "z",
                    "--assert-text", "status", "2 12,9 z yes", "--capture-step", "ink",
                    "--press", "add", "--capture-step", "con-ink", "--expect-width", "320",
                    "--expect-height", "240", "--capture", str(root / "last.png"), "--capture-scale", "2")
        expect(steps.returncode == 0, "the steps run", steps)
        expect(f"renderer=Skia Graphite backend={backend} fallback=false width=640 height=480" in steps.stdout
               and "components=1" in steps.stdout, "the renderer is named", steps)
        if steps.returncode == 0:
            saved = json.loads(state.read_text(encoding="utf-8"))
            expect(saved == {"title": "Board \u65e5\u672c\u8a9e", "count": 3, "drag": "12,9", "key": "z"},
                   f"the state is saved: {saved}")
            nodes = {node["id"]: node["box"]["width"]
                     for node in json.loads(dump.read_text(encoding="utf-8"))["nodes"]}
            expect(nodes.get("add") == 100, f"the tree is dumped: {nodes}")
            ink, no_ink = (read_png(root / "out" / f"{name}.png") for name in ("ink", "con-ink"))
            drawn = count(ink, red)
            # Eight letters of 18 pixels cover some hundred pixels.
            expect(drawn > 200, f"text is drawn: {drawn} red pixels")
            expect(count(no_ink, red) == 0, "and only text is red")
            expect(count(ink, lambda r, g, b: (r, g, b) == (0, 0, 255)) >= 2900, "the button is drawn")
            expect(count(ink, lambda r, g, b: (r, g, b) == (255, 255, 255)) >= 1900, "the component is drawn")
            doubled = read_png(root / "last.png")
            expect((doubled.width, doubled.height) == (640, 480), "a capture can be doubled")

        restored = run("--state-file", str(state), "--assert-text", "status", "3 12,9 z yes",
                       "--key", "title", "Backspace")
        expect(restored.returncode == 0, "the state is restored", restored)
        if restored.returncode == 0:
            expect(json.loads(state.read_text(encoding="utf-8"))["title"] == "Board \u65e5\u672c",
                   "one Backspace deletes one character")
        clock = run("--manual-clock", "--assert-text", "status", "none no", "--advance", "29",
                    "--assert-text", "status", "none no", "--advance", "1", "--assert-text", "status", "none yes")
        expect(clock.returncode == 0, "time moves only by its steps", clock)

        refused("usage: vellum-app-host", "--unknown-step", "x")
        refused("usage: vellum-app-host", "--key", "title", "F1")
        refused("scenario text assertion failed for status", "--assert-text", "status", "9")
        refused("scenario press target is missing", "--press", "nothing")
        refused("scenario drag target has no drag binding: title", "--drag", "title", "1", "1")
        refused("scenario target has no keyUp binding: screen", "--key-up", "screen", "z")
        refused("scenario command is not defined: go", "--command", "go")
        refused("scenario advance requires --manual-clock", "--advance", "5")
        refused("does not match scenario viewport", "--no-window", "--expect-width", "321")
        refused("custom component", "--no-window", component=False)
        refused("custom component module is not a regular file", "--no-window",
                "--component", f"other={root / 'none'}")
        # Windows would send these to a device and report success.
        for name in ("NUL", "con", "com1.first", "Lpt9"):
            refused("usage: vellum-app-host", "--capture-step", name)
        missing = run("--no-window", "--bundle", str(root / "none.js"))
        expect(missing.returncode == 2 and "could not read application bundle" in missing.stderr
               and root.name in missing.stderr, "a missing bundle is named", missing)
        nowhere = run("--dump-tree", str(root / "none" / "tree.json"))
        expect(nowhere.returncode == 1 and "could not write tree dump" in nowhere.stderr
               and root.name in nowhere.stderr, "a dump that cannot be written is named", nowhere)
        if os.name == "posix":
            result = root / "result"
            result.write_text("old", encoding="utf-8")
            before = sorted(root.iterdir())
            # The dump comes before any drawing: a graphics driver may need larger files.
            full = run("--dump-tree", str(result), limit=small_files)
            expect(full.returncode == 1 and "could not write tree dump" in full.stderr,
                   "a dump on a full disk fails", full)
            expect(result.read_text(encoding="utf-8") == "old", "and keeps the old file")
            expect(sorted(root.iterdir()) == before, "and leaves nothing else")
            if Path("/dev/full").exists():
                refused("could not write capture", "--capture", "/dev/full")
            (root / "device.png").symlink_to("/dev/null")
            refused("scenario capture is not a file", "--capture-dir", str(root), "--capture-step", "device")
            linked = root / "linked.json"
            linked.symlink_to(root / "result")
            through = run("--dump-tree", str(linked))
            expect(through.returncode == 0 and linked.is_symlink()
                   and "nodes" in json.loads((root / "result").read_text(encoding="utf-8")),
                   "a link is followed", through)
            printed = run("--dump-tree", "/dev/stdout")
            expect(printed.returncode == 0 and '"nodes"' in printed.stdout, "a dump can be printed", printed)
        if "--no-window-code" in sys.argv and sys.platform == "darwin":
            refused("pass --no-window")
    for failure in failures:
        sys.stderr.write(f"FAILED: {failure}\n")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
