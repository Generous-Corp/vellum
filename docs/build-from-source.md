# Build Vellum from source

Most users install a published SDK (see the [README](../README.md) and
[SDK artifact and installer contract](cli/install-artifact.md)). Build from
source to work on Vellum itself or to produce a local SDK artifact.

Source builds of the native renderer need macOS on Apple silicon, CMake 3.24 or
newer, Python 3.9 or newer, and a Node binary to bundle into the SDK.

## Pinned renderer

The GPU backend links one exact Skia Graphite and Dawn build. Run the commands
below from the repository root. The download helper reads the archive URL and
SHA-256 from [the dependency lock](../provenance/third-party-lock.json), uses a
private temporary directory and prints the archive path only after verification.
Keep the archive directory while you use the configured build, since CMake
may reconfigure. Remove it when you no longer need that build.

## Build and test

```sh
skia_archive="$(python3 scripts/fetch_pinned_renderer.py)" &&
cmake -S . -B build-gpu \
  -DCMAKE_BUILD_TYPE=Release \
  -DVELLUM_REQUIRE_GPU=ON \
  -DVELLUM_SKIA_ARCHIVE="$skia_archive" &&
cmake --build build-gpu --parallel 8 &&
ctest --test-dir build-gpu --output-on-failure
```

`VELLUM_REQUIRE_GPU=ON` makes configure fail instead of quietly building without
the renderer. Without the archive, the build has no GPU backend.

## Build, verify and install a local SDK artifact

The builder performs a Release build, creates a relocatable CMake install tree,
normalizes archive metadata, and writes `SHA256SUMS` and machine-readable
evidence. Two builds from the same commit and toolchain produce the same bytes;
an integration test checks this. Replace `<version>` with the version in
`CMakeLists.txt`.

```sh
skia_archive="$(python3 scripts/fetch_pinned_renderer.py)" &&
python3 scripts/build_sdk_artifact.py \
  --skia-archive "$skia_archive" \
  --node-binary "$(command -v node)" \
  --node-license /path/to/node-distribution/LICENSE \
  --node-provenance /path/to/node-provenance.json \
  --output-dir dist --json &&
python3 scripts/verify_sdk_artifact.py \
  --archive dist/vellum-sdk-<version>-darwin-arm64.tar.gz \
  --checksums dist/SHA256SUMS --json &&
./scripts/install.sh \
  --archive dist/vellum-sdk-<version>-darwin-arm64.tar.gz \
  --checksums dist/SHA256SUMS
```

With `--skia-archive`, the artifact includes the installed `Vellum::Gpu` and
`Vellum::Authoring` targets and an offline-ready `@vellum/ui` toolchain. Native
CLI commands stay unavailable unless a real `cli/vellum_native_backend.py`
exists; artifact metadata is derived from the payload and cannot claim a
missing backend.

`scripts/validate_installed_sdk.py` verifies the archive, installs to a clean
prefix, creates and validates an app through the installed CLI, checks its
project lock against SDK metadata, imports and reimports two design revisions,
checks that the imported design is embedded in the application bundle, runs
build, run, test, capture and package, and builds and tests a CMake consumer
without a Vellum or Pulp checkout.

## Development installs without the native backend

For CLI and import work, a checkout can install itself without verification.
This install has no native backend.

```sh
./scripts/install.sh --local "$PWD"
export PATH="$HOME/.local/bin:$PATH"
```

On Windows, PowerShell has the same local-development install. To install a
published SDK there, see [Install an SDK on Windows](cli/install-artifact.md#install-an-sdk-on-windows).

```powershell
.\scripts\install.ps1 -LocalRoot $PWD
$env:Path = "$HOME\.local\bin;$env:Path"
vellum create "Vellum Hello" -d "$env:TEMP\vellum-hello"
```

## Use an installed SDK from CMake

To link the SDK from your own CMake project, configure with the SDK under the
install prefix you chose (`$vellum_install_dir` in the README quick start, `$HOME/.local` by
default), so CMake cannot fall back to an older SDK at another prefix. Configure
with `cmake -S . -B build -DVellum_DIR="$vellum_install_dir/lib/vellum/sdk/lib/cmake/Vellum"`
in a fresh build directory, which binds `find_package` to that SDK, then use the package:

```cmake
find_package(Vellum CONFIG REQUIRED
  PATHS "<install prefix>/lib/vellum/sdk" NO_DEFAULT_PATH)
target_link_libraries(my_app PRIVATE Vellum::Gpu)
```

The host must register a Dawn bootstrap before it creates a GPU surface. See
[GPU boundary](architecture/gpu-boundary.md) and the minimal consumer in
[`apps/minimal-scene`](../apps/minimal-scene/CMakeLists.txt).

An app that opens a GPU window, on iOS as on the desktop, must call
`vellum::app_host::register_native_dawn_bootstrap()` before it creates the
window, or the window stays blank.

A GPU plug-in editor on macOS, iOS, Windows or Linux is the exception: it
registers the native bootstrap itself when nobody has, so a plug-in needs no
code for it.
A host that owns Dawn's proc table registers its bootstrap, or calls
`vellum::render::set_dawn_proc_installer()`, before its first editor opens. On
Windows and Linux the framework does not ask an installer registered through
`gpu_runtime::`, so the editor does not start the GPU and says why. A
bootstrap registered after the first editor opens, for the same Dawn revision, is accepted
without its callback running, so a callback that installs its own table is
never used. When a bootstrap callback refuses, no editor installs a table in its
place until a registration succeeds. When an editor cannot start the GPU it
logs why and paints on the CPU where the platform can.

### Compatibility note for older macOS SDKs

A GPU plug-in editor built directly on macOS SDK v0.2.12 or earlier still must
register Dawn before it opens the editor. Pass the plug-in's own bundle
identifier:

```cpp
#include <vellum/graphics/dawn_native_bootstrap.hpp>

std::string error;
if (!vellum::app_host::register_native_dawn_bootstrap_for_bundle(
        "com.example.my-plugin", &error)) {
    // Report `error` and use a non-GPU editor.
}
```

Pulp plug-ins need nothing extra: Pulp registers Dawn for them, when the plug-in
image loads or when its Vellum editor opens.

## The installed C++ surface

The installed `Vellum::Gpu` target exposes the renderer-neutral `Scene`,
`LinearGradient`, `BoxShadow`, `TextStyle`, `TextRun`, `Affine2D`, and
`CornerRadii` types; nodes also carry a group `opacity`. The matching
`@vellum/ui` surface serializes `backgroundLinearGradient`, `boxShadow`,
`transform` (CSS transform functions about the box centre), `opacity`,
per-corner `border*Radius` keys, and per-run font, color, tracking, underline,
and line-through styles.

Packaged fonts resolve from `share/vellum/fonts` relative to the installed GPU
library, so moving the install prefix does not reconnect the SDK to its source
tree. `SkiaDawnSurface::measure_text` gives installed C++ consumers the same
shaping path without creating a surface; its `TextMeasureOptions` overload
measures a paragraph wrapped and aligned by a version 13 `TextLayout`.
Concurrent callers are supported when they keep their own input values; Vellum
serializes `ParagraphBuilder` creation and layout while SkParagraph uses the
shared packaged-font collection. The macOS proof runs a randomized concurrency
fixture for 100 Release rounds and 20 AddressSanitizer rounds.

A program that carries its own copy of the renderer library must carry the
SDK's `share/vellum/fonts` folder too, with every file in it. The library looks
for the folder from its own location:

| System | Library copied to | Folder copied to |
| --- | --- | --- |
| Linux, macOS | `<app>/lib/` | `<app>/share/vellum/fonts/` |
| macOS app bundle | `Contents/Frameworks/` | `Contents/Resources/vellum/fonts/` |
| Windows | beside the program | `share\vellum\fonts\` beside the program |

On Windows, `vellum_copy_windows_runtime(<target>)` copies the DLLs, the ICU
data and the fonts. The package has no such helper for Linux and macOS, because
a program there normally loads the library from the installed SDK. Without the
folder, measuring or drawing text fails with `Vellum packaged font directory is
unavailable`. A program can also name the folder itself: `font_directory` in the
surface's options and in `measure_text`.

GPU surface creation requires a host-owned, versioned `DawnBootstrap`. Register
it with `register_dawn_bootstrap` before calling `SkiaDawnSurface::create`. Link
`Vellum::DawnHeaders` when the host supplies that callback: it exports the
matching Dawn declarations and revision header but no Dawn archives. The
installed `Vellum::SkiaDawnProvider` dylib is the only owner of the static Dawn
definitions, and `Vellum::Gpu` forwards through it, so a Pulp compute host can
use the same provider without a second copy of Dawn. A caller that registers no
bootstrap fails closed. See [GPU boundary](architecture/gpu-boundary.md).

A consumer that targets another system or architecture than the SDK was built
for (a universal or x86_64 macOS build, or iOS) gets "not found" with the
reason, and no targets, so an optional consumer can fall back to its own
provider. [`apps/minimal-scene`](../apps/minimal-scene/CMakeLists.txt) is a
minimal consumer.
