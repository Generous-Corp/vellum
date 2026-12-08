# Vellum

Vellum is a C++ UI and rendering framework designed for audio plug-in
editors, though not limited to them. You build the interface with web tools
and languages (TypeScript, JavaScript or JSX, a subset of DOM and CSS, or a
Figma design imported through the CLI), which designers and coding agents
already work in, and Vellum renders it natively on the GPU, so a plug-in
inside a DAW does not embed a browser. It pairs with the
[Pulp](https://github.com/Generous-Corp/pulp) audio framework and is Pulp's
default UI on macOS with Apple silicon.

## Status

The source on `main` is version 0.2.6. Published SDKs are on the
[releases page](https://github.com/Generous-Corp/vellum/releases). The table
below is generated from [`docs/status/capabilities.yaml`](docs/status/capabilities.yaml).
"Shipped" and "partial" are in a published SDK and name the CI job that checks
them. "In progress" means work is under way, whether or not CI builds it yet.
"Planned" means not started.

<!-- docs-sync: capabilities:start -->
| Platform | Status | What ships | Not yet | CI check |
| --- | --- | --- | --- | --- |
| macOS 13.3+ on Apple silicon | shipped | SDK archive: `vellum` CLI, CMake package, Skia Graphite on Dawn and Metal, `@vellum/ui` runtime, `.app` packaging. GPU runtime and `VellumRmlUiNative` as separate archives. The installer needs a macOS 15+ host. | Notarized packages: `vellum package` makes an ad-hoc-signed `.app`. | [`gpu-macos-arm64`](.github/workflows/gpu-macos.yml), [`sterile-consumer`](.github/workflows/gpu-macos.yml) |
| Browser (WebAssembly) | partial | The C++ runtime compiled to Wasm, driven by browser JavaScript, inside the macOS SDK. `--target web` builds, tests, runs and packages a static site. | GPU rendering (it draws through Canvas2D) and `vellum capture`. | [`gpu-macos-arm64`](.github/workflows/gpu-macos.yml), [`sterile-consumer`](.github/workflows/gpu-macos.yml) |
| Windows (x64, ARM64) | in progress | Nothing yet. CI builds and tests the core C++ libraries with MSVC, without the renderer. | Renderer, windowing, SDK archive. | [`windows`](.github/workflows/windows.yml) |
| Linux | in progress | Nothing yet. CI builds and tests the core C++ libraries, without the renderer or the script host. | Renderer, windowing, SDK archive. | [`linux`](.github/workflows/linux.yml) |
| iOS | in progress | Nothing yet. | Build, simulator, device, package. | none yet |
| macOS on Intel | in progress | Nothing yet. Pulp builds without Vellum on Intel Macs. | An x86_64 or universal SDK archive. | none yet |
| Android | in progress | Nothing yet. CI compiles the framework for arm64-v8a with the NDK and checks the objects. | Window, GPU surface, input, packaged app. | [`android-framework-arm64`](.github/workflows/android.yml) |
<!-- docs-sync: capabilities:end -->

A project pins one exact SDK (version, source commit, target and checksum) in
its `framework.lock`. Compatibility is promised for that exact pin only; there
is no C++ ABI promise across versions, and schemas and CLI names can change
between releases.

## What it does

Everything below ships in the macOS Apple silicon SDK. Other platforms have
none of it yet, except where noted.

- GPU rendering with Skia Graphite on Dawn, on Metal.
- Text shaping with SkParagraph: attributed text runs, bidirectional text,
  bundled Inter and Jost fonts, Unicode fallback.
- Layout with flexbox (Yoga) and CSS grid.
- Scripted UIs in TypeScript, JavaScript or JSX through
  [`@vellum/ui`](packages/vellum-ui/README.md), run by JavaScriptCore or
  QuickJS; V8 is a build option.
- A [web-compat layer](docs/web-compat-sdk.md) that gives scripted UIs a
  subset of DOM and CSS.
- [Design import](docs/cli/import-reimport.md) from Pulp Figma-plugin
  exports, local `.fig` files and DesignIR JSON. Reimport keeps generated files apart from your code. SVG
  becomes vector assets.
- Text input with caret, selection and IME composition.
- Accessibility through NSAccessibility, including text.
- Plug-in editor hosting: `PluginViewHost` places a GPU editor in a plug-in
  host's window. Pulp's format adapters open their editors through it (see
  Pulp's [`view_bridge.cpp`](https://github.com/Generous-Corp/pulp/blob/main/core/format/src/view_bridge.cpp)).
- Scenario tests with `vellum test`, also on the browser target, and offscreen
  PNG capture with `vellum capture`.
- A browser target: the C++ runtime compiled to WebAssembly, drawn through
  Canvas2D.
- [RmlUi](rmlui/README.md) documents drawn in a Vellum editor
  (`VellumRmlUi`). The RmlUi entry point for hosts with their own renderer
  (`VellumRmlUiNative`) is a separate archive.

## Getting started

You need a Mac with Apple silicon on macOS 15 or later (the apps you build run
on macOS 13.3 or later), Python 3.9 or later, and
[GitHub CLI](https://cli.github.com/) 2.75 or later, signed in with
`gh auth login` or given `GH_TOKEN`. The SDK bundles its own Node runtime and
build tools.

Check the machine:

<!-- readme-exec: id=release-prerequisites profile=clean-release -->
```sh
test "$(uname -s)" = Darwin
test "$(uname -m)" = arm64
test "$(sw_vers -productVersion | awk -F. '{ print $1 }')" -ge 15
python3 -c 'import sys; assert sys.version_info >= (3, 9)'
command -v gh >/dev/null
gh --version
gh release verify-asset --help >/dev/null
gh auth status --hostname github.com
```

Install the newest published release, then create and run an app. Each step
runs only if the one before it succeeded:

<!-- readme-exec: id=release-install-create-run profile=clean-release -->
```sh
tag="$(gh release list --repo Generous-Corp/vellum --exclude-drafts \
  --exclude-pre-releases --limit 1 --json tagName --jq '.[0].tagName')"
bootstrap_dir="$(mktemp -d)"
test -n "$tag" &&
  gh release download "$tag" \
    --repo Generous-Corp/vellum \
    --pattern install.sh \
    --dir "$bootstrap_dir" &&
  gh release verify-asset "$tag" "$bootstrap_dir/install.sh" \
    --repo Generous-Corp/vellum &&
  sh "$bootstrap_dir/install.sh" --version "${tag#v}" &&
  export PATH="$HOME/.local/bin:$PATH" &&
  vellum --json doctor --require-target macos &&
  app_dir="$(mktemp -d)/vellum-hello" &&
  vellum create "Vellum Hello" --directory "$app_dir" &&
  cd "$app_dir" &&
  vellum run --no-build
```

Releases are published without GitHub's "latest" marker, so the block takes
the most recent published, non-prerelease release from the list. The bootstrap
script runs only after it passes GitHub's immutable-release attestation, and it
checks the SDK archive against the release's `SHA256SUMS` before installing
into `~/.local`. `vellum create` builds the app
and runs a smoke scenario before `vellum run` opens it.
[Application projects](docs/app-project.md) describes the project layout and
commands. [SDK artifact and installer contract](docs/cli/install-artifact.md)
covers pinning a version, the cautious bootstrap (attestation plus
`SHA256SUMS` for both bootstrap files), verifying and uninstalling.

To link the SDK from your own CMake project:

```cmake
list(APPEND CMAKE_PREFIX_PATH "$ENV{HOME}/.local/lib/vellum/sdk")
find_package(Vellum CONFIG REQUIRED)
target_link_libraries(my_app PRIVATE Vellum::Gpu)
```

The host must register a Dawn bootstrap before it creates a GPU surface. See
[GPU boundary](docs/architecture/gpu-boundary.md) and the minimal consumer in
[`apps/minimal-scene`](apps/minimal-scene/CMakeLists.txt).

### Build from source

The renderer links one pinned Skia Graphite and Dawn build. On a Mac with Apple
silicon:

<!-- readme-exec: id=source-sdk-build manual=source-build-not-release-quick-start -->
```sh
curl -fL \
  https://github.com/danielraffel/skia-builder/releases/download/chrome/m158-attested.2/skia-build-mac-universal-gpu-release.zip \
  -o /tmp/vellum-skia.zip &&
  printf '%s  %s\n' \
    598c45fe77d926925c7bc37c1e5e2e3dddfe08fad26f89fb0c3e3be6788f8cba \
    /tmp/vellum-skia.zip | shasum -a 256 -c - &&
  cmake -S . -B build-gpu \
    -DCMAKE_BUILD_TYPE=Release \
    -DVELLUM_REQUIRE_GPU=ON \
    -DVELLUM_SKIA_ARCHIVE=/tmp/vellum-skia.zip &&
  cmake --build build-gpu --parallel 8 &&
  ctest --test-dir build-gpu --output-on-failure
```

[Build from source](docs/build-from-source.md) covers SDK artifacts,
development installs and the installed C++ surface.

## Vellum and Pulp

Vellum was extracted from Pulp. Vellum owns the retained scene model,
rendering, layout, design import, scripting, the app shell, the testkit and
capture tools, and the `vellum` CLI. Pulp owns audio, MIDI, DSP, plug-in
formats, plug-in hosting, audio widgets and audio DesignIR extensions.

Pulp pins one Vellum release in its
[`pulp.lock`](https://github.com/Generous-Corp/pulp/blob/main/pulp.lock). On
macOS with Apple silicon, Pulp's
[`setup.sh`](https://github.com/Generous-Corp/pulp/blob/main/setup.sh) defaults
to `PULP_UI=vellum` and stages that SDK, and Pulp's configure finds or fetches
it ([`PulpVellumResolve.cmake`](https://github.com/Generous-Corp/pulp/blob/main/tools/cmake/PulpVellumResolve.cmake)).
On other platforms Pulp builds without Vellum for now, and `PULP_UI=none`
builds without a UI anywhere. The exact split is in
[`provenance/ownership-map.yaml`](provenance/ownership-map.yaml).

## Documentation

- [Application projects](docs/app-project.md): layout, commands, text input
- [Import and reimport](docs/cli/import-reimport.md): accepted design sources
- [Interaction capture and montages](docs/cli/capture.md)
- [Development loop](docs/cli/dev.md)
- [Custom components](docs/cli/custom-components.md)
- [CLI contract](docs/cli/contract.md)
- [SDK artifact and installer contract](docs/cli/install-artifact.md)
- [Scene and DesignIR schema versions](docs/schemas.md)
- [Web-compat SDK package](docs/web-compat-sdk.md)
- [Browser target](docs/web/browser-wasm-proof.md)
- [GPU boundary](docs/architecture/gpu-boundary.md)
- [Plug-in editor performance](docs/plugin-editor-performance.md)
- [Build from source](docs/build-from-source.md)
- [Releasing](docs/ci/releasing.md) and the [changelog](CHANGELOG.md)

## Ownership and provenance

Authorship of the extracted code is kept in Git history. Lineage, exclusions
and attribution are recorded in [`docs/ownership.md`](docs/ownership.md),
[`provenance/pulp-extraction.json`](provenance/pulp-extraction.json) and
[`provenance/ownership-map.yaml`](provenance/ownership-map.yaml). Third-party
terms are in [`NOTICE.md`](NOTICE.md) and [`DEPENDENCIES.md`](DEPENDENCIES.md).

## License

Vellum is released under the [MIT license](LICENSE.md). Third-party components
keep their own licenses, listed in [`NOTICE.md`](NOTICE.md) and
[`DEPENDENCIES.md`](DEPENDENCIES.md).
