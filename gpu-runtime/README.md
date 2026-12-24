# gpu-runtime

The GPU device layer shared by GPU audio and rendering. It is its own CMake
project (`VellumGpuRuntime`, namespace `gpu_runtime::`) and depends on neither
Pulp nor Vellum, so an audio-only GPU plug-in can link it without a UI
framework and a renderer can link it without an audio framework. It is
versioned with Vellum and builds on its own:

```sh
cmake -S gpu-runtime -B build-gpu-runtime \
    -DGPU_RUNTIME_RENDERER_ARCHIVE=/path/to/skia-build-mac-universal-gpu-release.zip
cmake --build build-gpu-runtime
ctest --test-dir build-gpu-runtime
```

## Contents

| Piece | What it is |
|---|---|
| `VellumGpuRuntime::DeviceApi` | INTERFACE target. The device headers under `<gpu_runtime/...>`: `GpuSurface`, `GpuCompute`, the Dawn proc-table installer and bootstrap, GPU diagnostics, the host hooks, the startup report, render-time tracking and the benchmark perf counters. They expose opaque handles only and name no Dawn, WebGPU or Skia type. `GPU_RUNTIME_BENCHMARK=ON` adds the perf-counter hooks; the definition travels with the target. |
| `VellumGpuRuntime::Bootstrap` | The image's one Dawn proc-table coordinator (`dawn_bootstrap.hpp`). It keeps the ABI v1 registration renderers already ship with and adds a per-bundle registration that records the bundle and its gpu-runtime version: two bundles may share one coordinator only when both their Dawn revision and their gpu-runtime version agree. |
| `VellumGpuRuntime::Device` | The Dawn surface and compute implementation, the native bootstrap (the only code that calls `dawnProcSetProcs`), GPU diagnostics and the host hooks. It links the locked `libdawn_combined.a` and no Skia. Objects are compiled with hidden visibility, so a plug-in that links it statically exports none of it. `GPU_RUNTIME_HOST_OWNS_DAWN_PROCS=ON` removes the native default, so nothing is installed until the host bootstraps; Vellum builds it that way. |
| `VellumGpuRuntime::SkiaLogBridge` | The one piece that names Skia: it routes Skia's log handler into the diagnostic sink. A renderer that links Skia calls `register_skia_log_bridge(skia_log_bridge_installer())`. |
| `renderer-lock.json` | The Skia/Dawn pin: the skia-builder `chrome/mNNN` milestone, the builder and source commits, and per platform the release asset with its SHA-256 and the SHA-256 of every static library inside it. This is the only place those values are written. |
| `cmake-lock.json` | The CMake that writes the published package's config, version and export files: a Kitware release and the SHA-256 of its macOS archive. Those files' text follows the CMake release, so `scripts/build_gpu_runtime_artifact.py` builds the archive with this CMake and `scripts/verify_gpu_runtime_artifact.py` regenerates them with it on whatever host holds the archive to its source. Building gpu-runtime yourself needs only CMake 3.24 or later. |
| `cmake/GpuRuntimeRendererLock.cmake` | `gpu_runtime_read_renderer_lock(PLATFORM <p> PREFIX <v>)` reads and validates the lock for a build. Vellum's `cmake/VellumSkiaDawn.cmake` uses it, and the installed package ships both files. |
| `cmake/GpuRuntimeDawn.cmake` | `gpu_runtime_find_dawn()` locates the consumer's copy of the locked asset (`GPU_RUNTIME_SKIA_DIR`, or `GPU_RUNTIME_RENDERER_ARCHIVE`) and checks `libdawn_combined.a` against the lock. A published package ships that library unchanged, so its config needs neither. |

The device layer depends on no framework, so the host supplies what a
framework used to: `gpu_host_hooks.hpp` takes a log sink (stderr without one),
a trace sink (events dropped without one) and process options that replace the
environment variables `GPU_RUNTIME_SOFTWARE_ADAPTER` and
`GPU_RUNTIME_LOG_BRIDGE` (a host can keep its own names by setting
`RuntimeOptions::environment_prefix`).

## In a browser

```sh
emcmake cmake -S gpu-runtime -B build-gpu-runtime-web -DCMAKE_BUILD_TYPE=Release
cmake --build build-gpu-runtime-web
GPU_RUNTIME_REQUIRE_ADAPTER=1 ctest --test-dir build-gpu-runtime-web -R web
```

Under Emscripten `VellumGpuRuntime::Device` holds `GpuCompute`, the diagnostics and
the host hooks, and nothing that needs a window. JavaScript creates the device and
passes it to the module as `preinitializedWebGPUDevice`; only the async operations
return data. A project that adds this one sets `GPU_RUNTIME_REQUIRE_DEVICE=ON` to get
the library. `VellumGpuRuntime::Dawn` is Emscripten's `emdawnwebgpu` port.
`cmake/GpuRuntimeDawnWeb.cmake` pins the port release and lists the proven Emscripten
versions, and configure stops on any other. Emscripten hashes the port's archive when
it downloads it. A port already in the Emscripten cache is not hashed again: only its
recorded URL is compared. An installed package serves only the
Emscripten version that built it. No release publishes one.

## Who reads the lock

- `cmake/VellumSkiaDawn.cmake` checks the downloaded archive and its libraries
  against it.
- `.github/workflows/gpu-macos.yml` downloads the asset it names.
- `scripts/check_renderer_lock.py` fails when the release-eligibility lock
  (`provenance/third-party-lock.json`), the builder records
  (`provenance/renderer-attestation.json`) or a document quoting the pin
  disagrees with it, or when any other file holds a locked digest.

A renderer bump edits `renderer-lock.json` first; the check then names every
record that still has to follow.

## Checks

- `gpu-runtime.device-api-consumer` builds and runs against the API target
  alone, with no include directory or library beyond it.
- `gpu-runtime.device-api-closure` refuses any header that includes or names
  something above the device API (Pulp, Vellum, Dawn, WebGPU, Skia) or opens a
  namespace outside `gpu_runtime`.
- `gpu-runtime.renderer-lock-reader` reads the lock back and proves that each
  kind of malformed lock stops configure.
- `gpu-runtime.bootstrap` drives the coordinator through its public API:
  malformed, throwing, failing and re-entrant registrations, then the
  per-bundle sharing rules and ABI v1 on the same coordinator.
- `gpu-runtime.device` links the device library alone: the host hooks, the
  diagnostic sink, the Skia bridge seam, the native bootstrap's identity check,
  the default proc-table path in both ownership modes, and a standalone
  `GpuCompute`.
- `gpu-runtime.install-consumer` (standalone builds) installs the package and
  builds a consumer that finds it by exact version and reads the shipped lock.
- `gpu-runtime.web-dawn-pin` runs the browser build's configure check on a proven
  setup and on five that must be refused.
- `gpu-runtime.web-consumer` (standalone Emscripten builds) installs the package,
  builds a page against it and compares every sample it computes on WebGPU. Its
  control drops the page's GPU commands and must report that every sample is zero.

### Intel host shader qualification

`GPU_RUNTIME_BUILD_GRAPHITE_HOST_TESTS=ON`, together with
`GPU_RUNTIME_BUILD_TESTS=ON`, builds an opt-in renderer consumer and registers
`gpu-runtime.graphite-old-sdk-host`. It needs the full locked renderer provider,
including Skia, rather than the device-only package. Both linked provider archives
are configure dependencies, so replacing either one in place reruns its digest
check before an incremental relink. This adds no Skia dependency
to the production device library.

Run this test on physical Intel macOS with a hardware Metal adapter. It rejects
Rosetta, missing adapters, CPU adapters and the Null backend. The test draws an
antialiased circle through Graphite and reads back its green center and black
corner pixels. It runs both a modern test executable and a disposable copy whose
linked SDK is 10.12. Older DAW hosts can otherwise make Metal select a language
version that cannot compile the arrays in Graphite's generated shaders. Device
initialization alone does not exercise this failure.

The helper writes a fresh result under `graphite-host-proof/` with executable
hashes, exit codes and diagnostics. It changes only a copy of the test executable;
it does not patch a host application or plug-in. Passing this renderer test is a
prerequisite, not proof of installed product editors, audio or installer behavior.

The SDK-10.12 case passes only with a renderer provider that selects the Metal
shader language from runtime macOS availability. The provider pinned for
`macos-arm64` must carry that fix before this test passes on hardware; until
then the case is expected to fail with a shader compile error. The checker's
own verdict logic is covered by `gpu-runtime.graphite-host-checker-unit`, which
runs on any host.
