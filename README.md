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
version 0.2.12. See [platform status](docs/status/platforms.md).

## Getting started

You need a Mac with Apple silicon on macOS 15.0 or later.
[Getting started](docs/getting-started.md) installs the newest verified SDK
release, then creates and runs an app. To choose a release yourself, follow the
[exact-version install instructions](docs/cli/install-artifact.md#tagged-release-installation).
To build the SDK yourself, see [build from source](docs/build-from-source.md).
The Vellum SDK has everything; the GPU runtime is Dawn without Vellum, and the RmlUi SDK is RmlUi without Vellum, so you can take one part without the rest.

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
