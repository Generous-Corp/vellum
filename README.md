# Vellum

Vellum builds native UIs for desktop apps and audio plug-in editors. Generate
C++ or SwiftUI from supported designs, or write the UI by hand. Native targets
run without an embedded browser. [Try it](#getting-started).

The installed macOS SDK imports audio-free [Figma](https://www.figma.com/)
exports from the Pulp plugin. For [Claude Design](https://claude.com/product/design)
React exports and local [HTML/CSS/JS](docs/cli/import-reimport.md#claude-design-and-local-html-capture),
[Pulp's companion importer](https://github.com/Generous-Corp/pulp/blob/6b15ff0b5db9c3c38179f0993ecfc6cf025f168d/docs/guides/importing-designs.md#runnable-html-and-claude-design)
targets Pulp projects. Vellum's Chromium capture for those inputs remains
unqualified. The macOS SDK has experimental adapters for
[Google Stitch](https://stitch.google.com/), [Pencil](https://www.pen.dev/) and
[v0](https://v0.app/) exports. The source tree can convert PDF-compatible
[Illustrator `.ai`](https://www.adobe.com/products/illustrator.html) files to SVG
with Poppler. See the [import guide](docs/cli/import-reimport.md).

## Status

The source on `main` is version 0.2.7. Published SDKs are on the
[releases page](https://github.com/Generous-Corp/vellum/releases).
This table comes from the [capability manifest](docs/status/capabilities.yaml).

<!-- docs-sync: capabilities:start -->
| Platform | Status | What ships | Not yet | CI check |
| --- | --- | --- | --- | --- |
| macOS on Apple silicon | shipped | The [Vellum v0.2.6](https://github.com/Generous-Corp/vellum/releases/tag/v0.2.6) SDK archive includes the `vellum` CLI, CMake package, Skia Graphite on Dawn and Metal, `@vellum/ui` runtime, and `.app` packaging. The release also includes separate GPU runtime and `VellumRmlUiNative` archives. Current source's CLI-generated `.app` bundles require macOS 15.0 or later. This table does not claim a host floor for the published installer. | Notarized packages: `vellum package` makes an ad-hoc-signed `.app`. | [`gpu-macos-arm64`](.github/workflows/gpu-macos.yml), [`sterile-consumer`](.github/workflows/gpu-macos.yml) |
| Browser (WebAssembly) | partial | With web support in the installed SDK, `--target web` builds and packages a static site. `test` requires Chrome. `run` gives local serving instructions. | GPU rendering. Web capture requires an SDK with a web capture backend and a compatible browser. | [`gpu-macos-arm64`](.github/workflows/gpu-macos.yml), [`sterile-consumer`](.github/workflows/gpu-macos.yml) |
| Windows | in progress | No published SDK. | Renderer, windowing, SDK archive. | [`windows`](.github/workflows/windows.yml) |
| Linux | in progress | No published SDK. | Renderer, windowing, SDK archive. | [`linux`](.github/workflows/linux.yml) |
| iOS | in progress | Nothing yet. | Build, simulator, device, package. | none yet |
| macOS on Intel | in progress | No published SDK. | An x86_64 or universal SDK archive. | none yet |
| Android | in progress | No published SDK. | Window, GPU surface, input, packaged app. | [`android-framework-arm64`](.github/workflows/android.yml) |
<!-- docs-sync: capabilities:end -->

A project's `framework.lock` pins the SDK version, source commit, target and
checksum. See [application projects](docs/app-project.md) for the pin's scope.

The separate [web target](docs/web/browser-wasm-proof.md) uses WebAssembly and
Canvas2D when the installed SDK includes web support.

## What it does

### Build UIs

[Baked import](docs/cli/import-reimport.md#baked-c-and-swiftui-views) emits C++
or SwiftUI for supported sources. Reimport preserves authored files, reapplies
overlays and bindings, and reports conflicts before replacing generated output.

Use [flex layout](framework/core/view/include/vellum/view/geometry.hpp) and
[controls](framework/core/view/include/vellum/view/ui_components.hpp) such as
combo boxes. `PluginViewHost` embeds editors in plug-in host windows.
Opt-in [RmlUi packages](rmlui/README.md) cover Vellum and host-owned rendering.

For scripted UIs, use [`@vellum/ui`](packages/vellum-ui/README.md). The
macOS app host runs JavaScriptCore through `Vellum::Authoring`.
Mirror builds can use [Three.js](assets/threejs/README.md) and opt into
[V8](DEPENDENCIES.md#optional-v8-provider) via CMake.

### Draw

Use the [canvas API](framework/core/canvas/include/vellum/canvas/canvas.hpp)
for paths, gradients and layers, or render
[SVGs](framework/core/canvas/include/vellum/canvas/svg.hpp). SkiaCanvas has
[GPU post-effects](framework/core/canvas/src/named_shader_effects.hpp) such as
bloom, grain and vignette. The
[GPU API](framework/core/render/include/vellum/render/gpu_capabilities.hpp)
describes limits, features and texture format support.
[`pick_tier()`](tools/framework-tests/gpu_capabilities_test.cpp) selects a tier
from device facts without a live device.

The [native Skia canvas](DEPENDENCIES.md#active-renderer-dependency) uses
HarfBuzz for [shaping and bidirectional text](framework/core/canvas/src/skia_canvas_text.cpp)
and supports [color emoji fallback](framework/core/canvas/include/vellum/canvas/emoji_segmenter.hpp).
It bundles [Inter and Jost](framework/core/canvas/include/vellum/canvas/bundled_fonts.hpp)
and offers [deterministic or system font fallback](framework/core/canvas/include/vellum/canvas/font_options.hpp).

### Check

Replay scenarios and [capture PNGs](docs/cli/capture.md). Compare renders to
reference screenshots with the source-built [`vellum-design-ab`](tools/fidelity/README.md).
[`vellum design diff`](docs/cli/import-reimport.md#generated-file-drift)
reports deterministic generated-file drift. Use Git diffs to review code changes.
Measure time to first paint with content, frame counts and memory
[on the host you ship](docs/plugin-editor-performance.md#measuring).
Pulp's [video tooling](https://github.com/Generous-Corp/pulp/blob/6b15ff0b5db9c3c38179f0993ecfc6cf025f168d/docs/reference/desktop-video-proofs.md#remotion-composition)
can compose optional Remotion review clips outside the Vellum SDK.

## Getting started

You need a Mac with Apple silicon on macOS 15.0 or later, Python 3.9 or later,
and [GitHub CLI](https://cli.github.com/) 2.75 or later, signed in with
`gh auth login --hostname github.com` or given `GH_TOKEN`. The SDK bundles its
own Node runtime and build tools. The commands below use `github.com` even if
your terminal defaults to another GitHub host.

Check the machine:

<!-- readme-exec: id=release-prerequisites profile=clean-release -->
```sh
(
  export GH_HOST=github.com &&
  test "$(uname -s)" = Darwin &&
  test "$(uname -m)" = arm64 &&
  test "$(sw_vers -productVersion | awk -F. '{ print $1 }')" -ge 15 &&
  python3 -c 'import sys; assert sys.version_info >= (3, 9)' &&
  command -v gh >/dev/null &&
  gh --version &&
  gh release verify-asset --help >/dev/null &&
  gh auth status --hostname github.com
)
```

The quick start searches up to 100 recent releases, excluding drafts and
prereleases. It installs the first eligible SDK, then creates and runs an app.

<!-- readme-exec: id=release-install-create-run profile=clean-release -->
```sh
vellum_install_dir="${VELLUM_INSTALL_DIR:-$HOME/.local}" &&
case "$vellum_install_dir" in
  *:*) echo "VELLUM_INSTALL_DIR must not contain a colon: it would split PATH" >&2; false ;;
  "~") vellum_install_dir="$HOME" ;;
  "~/"*) vellum_install_dir="$HOME/${vellum_install_dir#\~/}" ;;
  /*) ;;
  *) vellum_install_dir="$PWD/$vellum_install_dir" ;;
esac &&
(
  export GH_HOST=github.com &&
  releases="$(gh release list --repo Generous-Corp/vellum --exclude-drafts \
    --exclude-pre-releases --limit 100 --json tagName)" &&
  tag="$(python3 -I -c '
import json, re, subprocess, sys

for candidate in json.load(sys.stdin):
    tag = candidate["tagName"]
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        continue
    release = json.loads(subprocess.check_output([
        "gh", "api", "--hostname", "github.com",
        f"repos/Generous-Corp/vellum/releases/tags/{tag}",
    ]))
    required = {"install.sh", "install_core.py", "SHA256SUMS",
                f"vellum-sdk-{tag[1:]}-darwin-arm64.tar.gz"}
    assets = {asset["name"] for asset in release["assets"] if asset["state"] == "uploaded"}
    if release["immutable"] is True and required <= assets:
        print(tag)
        break
else:
    sys.exit("No stable Vellum SDK tag found in the release list.")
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
  sh "$bootstrap_dir/install.sh" --version "${tag#v}" \
    --install-dir "$vellum_install_dir" \
    --release-base-url https://github.com/Generous-Corp/vellum/releases/download
) &&
export PATH="$vellum_install_dir/bin:$PATH" &&
(
  vellum --json doctor --require-target macos &&
  app_dir="$(mktemp -d)/vellum-hello" &&
  vellum create "Vellum Hello" --directory "$app_dir" &&
  cd "$app_dir" &&
  vellum run --no-build
)
```

Installation requires a published, immutable SDK release with a
`vMAJOR.MINOR.PATCH` tag and the required assets (`install.sh`, `install_core.py`,
`SHA256SUMS`, and the target SDK archive). The bootstrap runs after verification.
`vellum create` builds and smoke-tests the app before `vellum run` opens it.
To choose a release yourself, follow the
[exact-version install instructions](docs/cli/install-artifact.md#tagged-release-installation).

To link the SDK from your own CMake project, configure with the SDK under the
install prefix you chose (`$vellum_install_dir` above, `$HOME/.local` by
default), so CMake cannot fall back to an older SDK at another prefix. Configure
with `cmake -S . -B build -DVellum_DIR="$vellum_install_dir/lib/vellum/sdk/lib/cmake/Vellum"`
in a fresh build directory, which binds `find_package` to that SDK, then use the package:

```cmake
find_package(Vellum CONFIG REQUIRED
  PATHS "<install prefix>/lib/vellum/sdk" NO_DEFAULT_PATH)
target_link_libraries(my_app PRIVATE Vellum::Gpu)
```

The host must register a Dawn bootstrap before it creates a GPU surface. See
[GPU boundary](docs/architecture/gpu-boundary.md) and the minimal consumer in
[`apps/minimal-scene`](apps/minimal-scene/CMakeLists.txt).

### Build from source

CMake libraries built from current source target macOS 13.3 or later.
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
