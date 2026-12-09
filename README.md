# Vellum

Vellum is for developers turning design prototypes into native apps and
plug-in editors. Import a design, wire up your app logic, and ship a UI that
runs without an embedded browser. The separate [web target](docs/web/browser-wasm-proof.md)
uses WebAssembly and Canvas2D when the installed SDK includes web support.

## Status

The source on `main` is version 0.2.6. Published SDKs are on the
[releases page](https://github.com/Generous-Corp/vellum/releases).
This table comes from the [capability manifest](docs/status/capabilities.yaml).

<!-- docs-sync: capabilities:start -->
| Platform | Status | What ships | Not yet | CI check |
| --- | --- | --- | --- | --- |
| macOS on Apple silicon | shipped | SDK archive: `vellum` CLI, CMake package, Skia Graphite on Dawn and Metal, `@vellum/ui` runtime, `.app` packaging. GPU runtime and `VellumRmlUiNative` as separate archives. The installer and CLI-generated `.app` bundles require macOS 15.0 or later. | Notarized packages: `vellum package` makes an ad-hoc-signed `.app`. | [`gpu-macos-arm64`](.github/workflows/gpu-macos.yml), [`sterile-consumer`](.github/workflows/gpu-macos.yml) |
| Browser (WebAssembly) | partial | With web support in the installed SDK, `--target web` builds, tests, runs and packages a static site. | GPU rendering. Web capture requires an SDK with a web capture backend and a compatible browser. | [`gpu-macos-arm64`](.github/workflows/gpu-macos.yml), [`sterile-consumer`](.github/workflows/gpu-macos.yml) |
| Windows | in progress | No published SDK. | Renderer, windowing, SDK archive. | [`windows`](.github/workflows/windows.yml) |
| Linux | in progress | No published SDK. | Renderer, windowing, SDK archive. | [`linux`](.github/workflows/linux.yml) |
| iOS | in progress | Nothing yet. | Build, simulator, device, package. | none yet |
| macOS on Intel | in progress | No published SDK. | An x86_64 or universal SDK archive. | none yet |
| Android | in progress | No published SDK. | Window, GPU surface, input, packaged app. | [`android-framework-arm64`](.github/workflows/android.yml) |
<!-- docs-sync: capabilities:end -->

A project's `framework.lock` pins the SDK version, source commit, target and
checksum. See [application projects](docs/app-project.md) for the pin's scope.

## What it does

- [Claude Design](https://claude.com/product/design) React exports have a
  bounded Chromium capture path under development. [Figma](https://www.figma.com/)
  exports from the Pulp plugin (audio-free JSON or `.pulp.zip`) and canonical
  DesignIR JSON are supported. Local `.fig` files, [v0](https://v0.app/) TSX and
  [Pencil](https://www.pen.dev/) `.pen` files are experimental. PDF-compatible
  [Adobe Illustrator](https://www.adobe.com/products/illustrator.html) `.ai` to
  SVG conversion needs Poppler and lacks installed proof.
  [Google Stitch](https://stitch.google.com/) exports are experimental.
  Local HTML/CSS/JS shares the bounded Chromium path. Both Chromium import
  routes remain unavailable pending browser and native GPU proof. General
  React project import is unavailable. See the [design import guide](docs/cli/import-reimport.md) for
  feature checks and conversion limits.
- Reimport preserves authored files, reapplies overlays and bindings, and
  reports conflicts before replacing the active generated state.
- [Capture PNGs](docs/cli/capture.md) and compare the native render to a source
  screenshot with the source-built [`vellum-design-ab`](tools/fidelity/README.md).
  [`vellum design diff`](docs/cli/import-reimport.md#generated-file-drift)
  reports deterministic generated-file drift. Use Git diffs to review code
  changes. Pulp's [developer video tooling](https://github.com/Generous-Corp/pulp/blob/6b15ff0b5db9c3c38179f0993ecfc6cf025f168d/docs/reference/desktop-video-proofs.md#remotion-composition)
  can compose optional Remotion review clips outside the Vellum SDK.
- Build scripted UIs with [`@vellum/ui`](packages/vellum-ui/README.md). The
  macOS app host runs JavaScriptCore through `Vellum::Authoring`.
  Mirror builds can use [Three.js](assets/threejs/README.md) and opt into
  [V8](DEPENDENCIES.md#optional-v8-provider) via [CMake](CMakeLists.txt).
- Native rendering uses Skia Graphite on Dawn and Metal on macOS.
  `PluginViewHost` attaches an editor to a plug-in host window.
  The opt-in [RmlUi package](rmlui/README.md) can draw through Vellum.
  Hosts that drive RmlUi with their own renderer use the separate
  `VellumRmlUiNative` archive.

## Getting started

You need a Mac with Apple silicon on macOS 15.0 or later, Python 3.9 or later,
and [GitHub CLI](https://cli.github.com/) 2.75 or later, signed in with
`gh auth login` or given `GH_TOKEN`. The SDK bundles its own Node runtime and
build tools.

CLI-generated `.app` bundles require macOS 15.0 or later.
The SDK's CMake libraries target macOS 13.3 or later.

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

Install the newest published SDK, then create and run an app. Each step
runs only if the one before it succeeded:

<!-- readme-exec: id=release-install-create-run profile=clean-release -->
```sh
releases="$(gh release list --repo Generous-Corp/vellum --exclude-drafts \
  --exclude-pre-releases --limit 100 --json tagName)" &&
  tag="$(python3 -c '
import json, re, sys

tags = (release["tagName"] for release in json.load(sys.stdin))
sdk_version = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
tag = next((tag for tag in tags if sdk_version.fullmatch(tag)), None)
if tag is None:
    sys.exit("No stable Vellum SDK tag found in the release list.")
print(tag)
' <<RELEASES
$releases
RELEASES
)" &&
  bootstrap_dir="$(mktemp -d)" &&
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

Installation requires a published, immutable SDK release with a
`vMAJOR.MINOR.PATCH` tag and the required assets (`install.sh`, `install_core.py`,
`SHA256SUMS`, and the target SDK archive). The bootstrap runs after verification.
`vellum create` builds and smoke-tests the app before `vellum run` opens it.
See the [installer contract](docs/cli/install-artifact.md) for release selection,
verification, and exact-version installs.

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

The renderer links one pinned Skia Graphite and Dawn build. The macOS archive
is from release `chrome/m158-attested.2`.
`skia-build-mac-universal-gpu-release.zip` has SHA-256 `598c45fe77d926925c7bc37c1e5e2e3dddfe08fad26f89fb0c3e3be6788f8cba`.

On a Mac with Apple silicon:

<!-- readme-exec: id=source-sdk-build manual=source-build-not-release-quick-start -->
```sh
skia_archive="$(python3 scripts/fetch_pinned_renderer.py)" &&
  cmake -S . -B build-gpu \
    -DCMAKE_BUILD_TYPE=Release \
    -DVELLUM_REQUIRE_GPU=ON \
    -DVELLUM_SKIA_ARCHIVE="$skia_archive" &&
  cmake --build build-gpu --parallel 8 &&
  ctest --test-dir build-gpu --output-on-failure
```

[Build from source](docs/build-from-source.md) covers SDK artifacts,
development installs and the installed C++ surface. Keep the private archive
directory while you use the configured build, since CMake may reconfigure.

## Vellum and Pulp

Vellum was extracted from Pulp. Vellum owns the retained scene model,
rendering, layout, design import, scripting, the app shell, the testkit and
capture tools, and the `vellum` CLI. Pulp owns audio, MIDI, DSP, plug-in
formats, plug-in hosting, audio widgets and audio DesignIR extensions.

See the [ownership map](provenance/ownership-map.yaml) for the documented
integration boundary.

## Documentation

- [Application projects](docs/app-project.md) and the [CLI contract](docs/cli/contract.md)
- [Web-compat SDK](docs/web-compat-sdk.md) and [plug-in editor performance](docs/plugin-editor-performance.md)
- [Releasing](docs/ci/releasing.md) and the [changelog](CHANGELOG.md)

## Ownership and provenance

Authorship of the extracted code is kept in Git history. Lineage, exclusions
and attribution are recorded in [`docs/ownership.md`](docs/ownership.md),
[`provenance/pulp-extraction.json`](provenance/pulp-extraction.json) and
[`provenance/ownership-map.yaml`](provenance/ownership-map.yaml). Third-party
terms are listed in [`NOTICE.md`](NOTICE.md).

## License

Vellum is released under the [MIT license](LICENSE.md). Third-party components
keep their own licenses, listed in [`NOTICE.md`](NOTICE.md) and
[`DEPENDENCIES.md`](DEPENDENCIES.md).
