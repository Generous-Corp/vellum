# Framework tests

Behavior tests of the units under `framework/`. They build in-tree when the
mirror package is on (`-DVELLUM_ENABLE_MIRROR=ON -DVELLUM_BUILD_TESTS=ON`),
link the same `Vellum::Mirror*` unit libraries the SDK installs, and run in
the macOS GPU lane's `ctest`.

```sh
ctest --test-dir build-gpu -L framework --output-on-failure
```

Add a test with `vellum_add_framework_test(<name> SOURCES <name>_test.cpp
UNITS Vellum::Mirror<Unit>)` in `CMakeLists.txt`. It registers as
`vellum.framework.<name>`. Configure fails when a `*_test.cpp` or `*_test.mm`
file here is named by no `vellum_add_framework_test()`, so a dropped
registration turns the lane red instead of silently running nothing. `framework_test.hpp` is the runner: `FRAMEWORK_TEST`
declares a case, `CHECK` records a failure and continues.

The provenance verifier lets these files name the units (`vellum::view`,
`<vellum/view/...>`), which other native trees may not, and holds them to
being consumers: flat files named `*_test.cpp`, `*_test.mm`, `*.hpp`,
`CMakeLists.txt` or `README.md`, none of which opens a `vellum` namespace or defines a function out of line
under a qualified name.
Whole-file copies of `framework/` sources are refused here as anywhere else,
and so is any file whose exact bytes are a Pulp-origin blob: a recorded one
always, and any blob of the Pulp checkout the provenance lane reads. Nothing
here ships: an `install()` in this directory, or one elsewhere that names it,
is refused, and the SDK builder configures with tests off.

## First-frame latency

The macOS GPU test uses an 800 x 550 window and a fixed two-shape scene.
It requires a GPU-backed editor and a native present during attach, then
captures a PNG.

| Timing | Measured interval |
| --- | --- |
| adapter_device_creation | Sum of Dawn adapter and device creation times |
| graphite_surface_creation | Entire SkiaSurface::create call |
| first_gpu_paint_to_present | Start of the paint that first presents to the parented layer through completion of the host's present path, including its Core Animation flush when used |
| back_buffer_png_capture | Entire capture_back_buffer_png call, including a second paint, submission, readback, native present attempt and PNG encoding |

The raw sample also records the wall time for attach. Each cold sample starts
with an empty Dawn blob cache. An unmeasured run primes the cache shared by
the warm samples. Cache-disabled samples bypass the Dawn blob cache.

Run the measurement from the checkout on a GitHub macOS GPU runner.

```sh
python3 tools/first_frame_latency.py \
  --harness build-gpu/tools/framework-tests/vellum-framework-first-frame-latency-test \
  --samples 5 \
  --output-dir artifacts/first-frame-samples \
  --json artifacts/first-frame-summary.json \
  --report artifacts/first-frame-report.md
```

The summary reports medians and p90 values for cold, warm and cache-disabled
runs. Samples within a mode must agree on backend, device and sandbox state.
Compare the same window, scene, backend, device, sandbox state and sample
count before interpreting a latency difference.

## Linux host tests

`linux_sdl_window_x11_test.cpp` (the SDL window host on an X server: create,
resize, a server-generated click) and `linux_atspi_tree_test.cpp` (the AT-SPI
tree over a D-Bus session) register only on Linux, under the label
`linux-host`. Run them with
`xvfb-run -a dbus-run-session -- ctest -L linux-host --output-on-failure`; a
missing display, session bus or XTest extension is a skip (exit 77). Each has a
control: the window test's `--control` run leaves out the resize and the click
and must see neither, and the AT-SPI test must fail to read a path the provider
never exported and must stop answering once the provider is shut down.
