# Web drawing benchmark

Draws a scene in headless Chrome, many frames at a time, and writes one JSON
results file.

```
python3 web/bench/run_bench.py --build /path/to/editor-build --out results.json
```

`--build` is a folder with `PulpSuperConvolverUi.js` and `.wasm`. It is not in
this repository. The runner works on macOS only (it asks Chrome for ANGLE on
Metal). It needs Python 3.9 or later, `ps`, and the Chrome that the other
browser proofs use (`VELLUM_CHROME_PATH` or an installed one). Each launch has
its own profile and is served on 127.0.0.1 below a secret path of its own.

## Scenes and variants

A scene is one module with a default export:

```
prepare(canvas, { assets }) -> { draw(tMs), readPixels(), dispose() }
```

`draw` paints one whole frame before it returns. `readPixels` is called right
after it and may return a promise. A scene must change its picture on every
frame: the page reads four frames in a row before and after the measured ones,
and refuses the run if one is a single colour or equals the one before. Frames
during the measured part are not read. `--scene` names another module by path, inside this repository or not;
its folder is copied and served with it. `--variant NAME SCENE BUILD` adds a second scene
or build, run interleaved with the first and judged against it.

## Modes

- `steady`: after each frame the page stays busy until 90 % of the frame
  interval, so the processor keeps its clock. Judge draw time here only.
- `paced`: no filler. Read frame drops, processor time, memory and graphics
  card time here. In steady mode the filler dominates processor time.

## Numbers

Each is the median over the launches (`--rounds`, one launch per round), with
the range between launches as its spread.

| Name | Meaning |
|---|---|
| `draw median`, `p95`, `worst` | time `draw` holds the drawing thread, per frame, ms |
| `cpuSecondsMeasured`, `cpuSecondsTotal` | processor time of the browser's process tree, over the measured frames and over the launch |
| `framesShown`, `framesDropped` | animation frames drawn, and display slots missed between them |
| `jsBytesPerFrame` | growth of the JavaScript heap during `draw`; frames where the heap shrank (a collection) are left out and counted in `collectedFrames`, other collections go unnoticed |
| `firstFrameMs` | navigation to the first drawn frame, cold profile, local server |
| `gpuMs` | timer query around `draw`, paced mode only; zero and missing results are left out, `not available` when none remain |

`--rounds` is 6 by default and at least 5. `--warmup` and `--frames` are limited
to 1800 each. A launch is given up after 90 seconds of silence; 1800 frames take
30 s at 60 Hz, and a much slower scene can still time out, which fails the run.

Win, loss and tie are reported for steady `draw median` only. A difference no
larger than the spread is a tie. Every run also launches the first variant with
a 2 ms delay per frame. The run is valid only if that control reads slower by
2 ms, within 0.5 ms and beyond the spread.

Exit status: 0 measured, 1 failed or invalid control, 2 refused. A run is
refused, with no results file, for a software graphics adapter, a scene that does
not paint a new picture on every frame, or a 1-minute load above `--max-load`
(default 28), checked before each launch and after the last. An older file at
`--out` is deleted when the run starts.

Before the first launch the runner copies its own folder and every scene and
build folder to a private temporary one, and serves and hashes only that copy.
Later edits do not affect the run. Links are served only if they are relative
and lead to a file in the same folder.

## Not measured

- Draw time ends when the commands are submitted, not when the graphics card
  finishes or the display shows them.
- Headless frame cadence is not a visible window on a display.
- Processes that exit before a sample are missing from processor time.
- Memory inside WebAssembly is not JavaScript memory.
- Download size, slow networks, repeat visits and phones.

Tests that need no browser: `python3 web/bench/test_bench.py`.
