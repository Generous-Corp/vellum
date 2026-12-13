# Vellum

Vellum is a framework for fast GPU graphics, for interfaces where you don't
want a web browser inside your app. Bring in a design, and Vellum draws it
natively on the GPU.

## Why Vellum exists

Vellum started inside [Pulp](https://github.com/Generous-Corp/pulp), an audio
DSP framework. Embedding a browser in a plug-in or a sequencer adds latency and
memory, and we wanted rich interfaces without paying for that. We were inspired
by projects like [Visage](https://github.com/VitalAudio/visage). The UI layer
proved useful beyond audio, so we pulled it out into its own framework, built
so that importing a design is as easy as pointing the CLI at it. It aims to
serve desktop apps, plug-ins, the web and mobile from one UI.

## Why use it

- **Bring your design as it is.** Import Figma frames exported by the Pulp
  Figma plugin. Adapters for Pencil, v0, Stitch, DESIGN.md tokens and SVG are
  experimental.
- **Native, not a web page.** Vellum renders with Skia on the GPU, with no
  browser runtime to load or keep in memory.
- **Web-style authoring.** Write UI in JSX with `@vellum/ui`, or generate C++
  or SwiftUI views from an imported design.
- **Edit, reimport, keep your changes.** Generated code stays separate from
  yours, so a reimport updates the design without touching your edits.
- **Check it against the design.** Capture the native render offscreen and
  compare it with a reference image.
- **Fast iteration.** `vellum dev` rebuilds and reloads after each save.

## How it works

1. **Import.** `vellum import` reads the design and converts it to Vellum's
   structured design format.
2. **Generate.** Vellum writes C++ or SwiftUI views from the design and keeps
   your own code separate.
3. **Render.** Your app draws the view tree with Skia on the GPU.
4. **Check.** `vellum capture` renders scenarios offscreen to PNG for
   comparison with the design.
5. **Iterate.** Change the design and reimport, or edit the code and let
   `vellum dev` reload it.

For HTML/CSS and Claude Design, the importer renders the page once in headless
Chrome to capture exact layout and styles. Chrome runs only at import time and
never ships in your app. These two routes are not shipped yet. The
[import guide](docs/cli/import-reimport.md) lists every route and its status,
and [what Vellum includes](docs/features.md) covers the rest of the framework.

## Status

Vellum ships for macOS on Apple silicon. A project can also build a static web
app, which draws with Canvas2D rather than the GPU. The source on `main` is
version 0.2.7. See [platform status](docs/status/platforms.md).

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

To link the installed SDK from your own CMake project, see
[use an installed SDK from CMake](docs/build-from-source.md#use-an-installed-sdk-from-cmake).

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

Vellum was extracted from Pulp, the DSP and plug-in framework.

Vellum owns the retained scene model, rendering, layout, design import,
scripting, the app shell, the testkit and capture tools, and the `vellum` CLI.
Pulp owns audio, MIDI, DSP, plug-in formats, plug-in hosting, audio widgets and
audio DesignIR extensions.

See the [ownership map](provenance/ownership-map.yaml) for the documented
integration boundary.

## Documentation

- [Import and reimport](docs/cli/import-reimport.md) and [what Vellum includes](docs/features.md)
- [Development loop](docs/cli/dev.md) and [capture](docs/cli/capture.md)
- [Application projects](docs/app-project.md) and the [CLI contract](docs/cli/contract.md)
- [Web-compat SDK](docs/web-compat-sdk.md) and [plug-in editor performance](docs/plugin-editor-performance.md)
- [Platform status](docs/status/platforms.md), [releasing](docs/ci/releasing.md) and the [changelog](CHANGELOG.md)

The CLI returns JSON results and renders offscreen captures, so scripts and
coding agents can drive it and inspect what it built.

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
