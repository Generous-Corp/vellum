# Vellum

> **Status: work in progress. Under active development, experimental, 0.x.**
> APIs, schemas, CLI names, and the working name itself change without notice.
> Exact-pin SDK compatibility only. Not production software, and not accepting
> external users or contributions yet. This repository is public for transparency
> and CI, not as an invitation to depend on it.

## What this is

Vellum is an experimental, audio-free application framework extracted to test
one product question: can a developer import a design, add TypeScript or
JavaScript behavior, and ship a GPU-rendered application without Chromium or an
OS WebView as the primary UI runtime?

This repository has reached its first independent-validation milestone.
The project CLI and repository shape are usable. An audio-free native C++
kernel, deterministic DesignIR import/reimport, hardened JS/TS/JSX retained-tree
runtime, JavaScriptCore host, installable CMake SDK, and a retained scene
rendered through Skia Graphite, Dawn, and Metal are executable in-tree. A
macOS 13.3+ arm64 SDK artifact built with the pinned renderer also provides the
first installed native backend: it bundles authored TS/JS/JSX and optional imported
DesignIR, builds and runs a real `.app`, executes finite scenarios, captures a
GPU PNG, and emits an ad-hoc-signed application package using installed bytes
only. Its retained paint contract includes non-square and repeating linear
gradients, outset box shadows with spread and blur, attributed text runs, and
installed Inter/Jost faces with Unicode fallback. An experimental browser proof
now runs browser JavaScript against the
shared C++ runtime, retained scene, and paint-command traversal compiled to
Wasm, with Canvas2D as an explicitly identified presentation shell. It is not
yet a GPU-backend or arbitrary compatibility claim. Exact-pinned SDK artifacts
may expose build/test/run-instructions/static-package for web while unsupported
targets continue to fail closed.

Gradient scenes use schema version 8. The native Skia path supports linear,
elliptical radial, two-circle radial, and conic gradients with pad, repeat, or
reflect spread. Linear and conic angles follow CSS: 0 points up and angles run
clockwise. Positions are fractions of the painted box; an ellipse's `radiusX`
and `radiusY` are fractions of its width and height (0 means half), and the
two-circle form's `startRadius` and `endRadius` are fractions of its shorter
side (0 means 0). `colorSpace` names the space the stops are written in (srgb,
linear-srgb or display-p3) and `interpolation` the space they blend in (srgb,
linear-srgb or oklab); without either, gradients blend exactly as before
version 8. `repeatLength` applies to linear gradients only. A field on the
wrong kind, an unknown colour space, or two identical circles is refused with a
`VELLUM_GRADIENT_NOT_EXPRESSIBLE` diagnostic instead of being approximated.
The Canvas2D proof shell reports `VELLUM_WEB_GRADIENT_NOT_EXPRESSIBLE` for
each version 8 gradient and gradient stroke it cannot draw before drawing its
base colour.

Vector assets use scene schema version 9 and DesignIR schema version 6
(`DESIGN_IR_VECTOR_ASSET_VERSION`). A `vector` node holds a compiled vector
asset: a display list of groups (transform, clip, opacity) and paths whose
fills and strokes carry colours or gradients, which the Skia renderer and the
Canvas2D shell both draw. DesignIR carries it as a `vector` node with
`properties.vector`, and vellum-ui as the `Vector` primitive. The vellum-ui
primitive and the native materializer refuse an asset the native renderer
would refuse; DesignIR checks versions and field gating, not the asset's
contents.

Vector assets can come from SVG. `importSvgAsset` in `@vellum/design-ir`
turns a sanitized SVG into a canonical subtree of path and group nodes when
it can, so colours bound through `colorTokens` keep following their tokens,
every element keeps a stable identity, and a change redraws only its node.
An asset over its node or path-data budget, or one using what only the
compiled form carries (user-space or transformed gradients, focal radial
gradients, diagonal linear gradients, coincident stops), becomes one
`vector` node holding a compiled display list that the Skia renderer and
the Canvas2D shell both draw. Nothing is rasterized: what only a rasterizer
draws (text, images, patterns, filters, markers) is dropped as a loss. Every
dropped or approximated feature is a loss in the DesignIR `lossReport`.
Document types, entities, scripts, event handlers, external or data
references, reference cycles, expansion past 50,000 nodes or 262,144 path
commands and points, and numbers beyond one million are refused before any
lowering.

A DesignIR document is written at the oldest schema version that carries every
field it uses: version 1 without any of the later fields, version 2 for the
`compositing` object (blend mode, opacity, mask and isolation), 3 for material
references, 4 for animation tracks and 5 for plot bindings. Version 6 covers
path and vector nodes, `properties.path`, `properties.vector`,
`properties.image.source`, and the paint keys `transform`, `clipPath` and
`overflow`. The validator and the published schema refuse each field below the
version that adds it, whatever the document's version.

The history-preserving Pulp projection has been removed from the active tip.
Its authorship and exact blobs remain auditable in Git history and immutable
`provenance/` records; Vellum does not maintain a synchronized editable copy.

## What this is not

- It is not arbitrary HTML, CSS, DOM, website, or React-DOM compatibility.
- It is not an audio, MIDI, DSP, plug-in-format, or plug-in-hosting framework.
- It does not claim one renderer or WebGPU backend on every target.
- It is not a public, stable, production-supported framework.
- It does not claim smaller binaries, lower memory, or higher performance than
  Electron, Tauri, Flutter, Qt, or React Native without equivalent benchmarks.

## Quick start

The following is the exact published, immutable `v0.1.6` tagged-release flow
from `Generous-Corp/vellum`. `v0.1.6` is the current published release; the
source tree on `main` identifies as `0.2.7`, the next release, and is
unreleased. The name `v0.1.7` is retired and is never reused: it was published
only on a deleted incubation repository (see
[`provenance/retired-release-tags.json`](provenance/retired-release-tags.json)).
`v0.1.8` and `v0.1.9` are retired too: their tags stay in place, frozen, but no
release was published from either and none will be.
Install and authenticate [GitHub CLI 2.75.0 or newer](https://cli.github.com/)
first (`gh auth login`, or set `GH_TOKEN` or `GITHUB_TOKEN` for an unattended
agent). This minimum provides the immutable-release verification commands used
by the installer.

Verify the supported host and bootstrap prerequisites first:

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

If Python is missing or too old, install the current Xcode Command Line Tools
with `xcode-select --install` or a current Python from python.org. The SDK
bundles its exact Node runtime and application build tools; system Node, npm,
CMake, and Ninja are not prerequisites for this release path.

The fastest authenticated path downloads the version-pinned bootstrap and lets
it acquire and verify the matching installer core and macOS 13.3+ arm64 SDK:

<!-- readme-exec: id=release-install-create-run profile=clean-release -->
```sh
bootstrap_dir="$(mktemp -d)"
gh release download v0.1.6 \
  --repo Generous-Corp/vellum \
  --pattern install.sh \
  --dir "$bootstrap_dir"
gh release verify-asset v0.1.6 "$bootstrap_dir/install.sh" \
  --repo Generous-Corp/vellum
sh "$bootstrap_dir/install.sh" --version 0.1.6
export PATH="$HOME/.local/bin:$PATH"
vellum --json doctor --require-target macos

app_dir="$(mktemp -d)/vellum-hello"
vellum create "Vellum Hello" --directory "$app_dir"
cd "$app_dir"
vellum run --no-build
```

`vellum create` scaffolds, builds, and runs the finite smoke scenario by
default, so the first application is validated before `run` launches it. To
start from a supported Pulp Figma-plugin export instead, use:

<!-- readme-exec: id=figma-imported-start manual=requires-user-supplied-export -->
```sh
vellum create "Imported App" \
  --from figma /absolute/path/to/frame.pulp.zip \
  --run
```

This is the bounded, credential-free plugin JSON/`.pulp.zip` contract documented
in [Import and reimport](docs/cli/import-reimport.md), not a `.fig` file or
arbitrary Figma API response. The first release retains the exact exported
bytes and conversion diagnostics; a Vellum-owned exporter remains an explicit
product limitation.

For the cautious bootstrap path, download the checksum manifest and both
bootstrap files together, select their exact basename entries, require exactly
one row for each bootstrap file, and verify them before executing either script:

<!-- readme-exec: id=cautious-bootstrap manual=alternative-to-quick-start -->
```sh
bootstrap_dir="$(mktemp -d)"
gh release download v0.1.6 \
  --repo Generous-Corp/vellum \
  --pattern SHA256SUMS \
  --pattern install.sh \
  --pattern install_core.py \
  --dir "$bootstrap_dir"
for asset in install.sh install_core.py SHA256SUMS
do
  gh release verify-asset v0.1.6 "$bootstrap_dir/$asset" \
    --repo Generous-Corp/vellum
done
(
  cd "$bootstrap_dir"
  awk '$2 == "install.sh" || $2 == "*install.sh"' \
    SHA256SUMS > install.sh.sha256
  awk '$2 == "install_core.py" || $2 == "*install_core.py"' \
    SHA256SUMS > install_core.py.sha256
  test "$(awk 'END { print NR }' install.sh.sha256)" -eq 1
  test "$(awk 'END { print NR }' install_core.py.sha256)" -eq 1
  cat install.sh.sha256 install_core.py.sha256 > bootstrap.sha256
  shasum -a 256 -c bootstrap.sha256
)
sh "$bootstrap_dir/install.sh" --version 0.1.6
```

Both paths verify the initial bootstrap against GitHub's immutable-release
attestation before executing it. The installer then verifies the matching
installer core, archive release digests, and release `SHA256SUMS` before it
extracts or activates SDK bytes. No `curl | sh` path is advertised.

The checkout-only development path remains available for CLI and import work:

<!-- readme-exec: id=checkout-development-install manual=unverified-development-path -->
```sh
git clone https://github.com/Generous-Corp/vellum.git
cd vellum
./scripts/install.sh --local "$PWD"
export PATH="$HOME/.local/bin:$PATH"
```

That explicitly unverified development install intentionally has no native
backend; use the tagged release or a verified local SDK artifact for the
installed native journey.

## Requirements

The release quick start supports macOS 13.3 or newer on Apple silicon.
It requires Python 3.9 or newer and an authenticated GitHub CLI 2.75.0 or newer. The SDK bundles its exact Node runtime,
application build tools, and pinned framework dependencies. Chrome is required
only for browser scenarios. Source SDK development additionally requires the
toolchain named in the detailed commands below.

`vellum doctor` reports requirements as versioned JSON. `vellum doctor --fix`
repairs project-local SDK material that can be changed safely and gives one
actionable instruction for OS-owned or licensed prerequisites.

## What was extracted and what stayed in Pulp

Vellum owns its independently implemented retained scene model, rendering,
layout, bounded design import and reimport, scripting surface, app shell,
generic testkit/capture primitives, and application CLI.

Pulp continues to own audio, MIDI, DSP, plug-in formats, plug-in hosting, audio
widgets, audio DesignIR extensions, DAW integration, and Pulp product tooling.
The exact machine-readable authority state is
[`provenance/ownership-map.yaml`](provenance/ownership-map.yaml). Source
authority for the selected mapped framework slices is active in Vellum. Pulp
does not yet consume the Vellum SDK as a dependency; source authority and
dependency adoption are separate transitions.

## Anatomy of a generated application

`app.toml` is the developer-owned application, target, capability, and package
authority. `framework.lock` pins one exact SDK artifact. Immutable design
snapshots live under `sources/imported/`; normalized DesignIR, generated UI,
tokens, assets, and reports are inspectable and tool-owned. Hand-written
TypeScript/JavaScript lives under `src/`; optional application C++ lives under
`native/`; scenarios and capture matrices live under `tests/`.

Generated applications commit `.vellum/agent-instructions.md` and `AGENTS.md`
so agents preserve the same generated-versus-authored boundary. See
[Import and reimport](docs/cli/import-reimport.md) for the complete ownership
and conflict contract.

An editor embedded in a plug-in has its own frame, focus and memory rules, and
a way to measure them against the product's Pulp-UI build: see
[Plug-in editor performance](docs/plugin-editor-performance.md).

## Capability and platform status

This table is generated from
[`docs/status/capabilities.yaml`](docs/status/capabilities.yaml). `supported`
is reserved for a capability whose named evidence check is green on the same
commit.

<!-- docs-sync: capabilities:start -->
| Capability or target | Status | Evidence check | Honest boundary |
| --- | --- | --- | --- |
| macOS native application | experimental | `gpu-macos-arm64` | macOS 13.3+ arm64; exact-pin SDK; ad-hoc package |
| Figma plugin export import/reimport | experimental | `product-quality`, `gpu-macos-arm64` | bounded single-root Pulp plugin JSON or `.pulp.zip`; not `.fig` or live REST |
| Browser JavaScript plus shared C++ Wasm core | partial | `gpu-macos-arm64` | Canvas2D presentation shell; no browser GPU-backend claim |
| Windows native application | planned | none | local-development CLI bootstrap only; no native product evidence |
| Linux native application | planned | none | no native product evidence |
| iOS native application | planned | none | no simulator, device, or package evidence |
| Android native application | planned | none | no emulator, device, or package evidence |
<!-- docs-sync: capabilities:end -->

## Commands

| Command | Purpose |
| --- | --- |
| `vellum create` | Scaffold `blank`, `imported-app`, or `cpp-component` and validate the exact-pinned project |
| `vellum doctor` | Inspect requirements and repair safe project-local state |
| `vellum import`, `vellum reimport` | Materialize or update a supported immutable design source |
| `vellum build`, `vellum run`, `vellum dev` | Build, launch, or watch a declared target |
| `vellum test`, `vellum capture` | Run finite scenarios and retain visual evidence |
| `vellum package` | Produce the target's current package format |

Every command accepts `--json` before or after the command and emits one stable
`vellum.cli.result.v1` object. See [the CLI contract](docs/cli/contract.md).

### Pinned macOS native SDK and first app

Download and verify the exact Skia/Dawn toolchain recorded in
[`DEPENDENCIES.md`](DEPENDENCIES.md), then configure Vellum with its extraction
root:

<!-- readme-exec: id=source-sdk-build manual=source-build-not-release-quick-start -->
```sh
curl -fL \
  https://github.com/danielraffel/skia-builder/releases/download/chrome/m158-attested.2/skia-build-mac-universal-gpu-release.zip \
  -o /tmp/vellum-skia-m158.zip
printf '%s  %s\n' \
  598c45fe77d926925c7bc37c1e5e2e3dddfe08fad26f89fb0c3e3be6788f8cba \
  /tmp/vellum-skia-m158.zip | shasum -a 256 -c -
cmake -S . -B build-gpu \
  -DCMAKE_BUILD_TYPE=Release \
  -DVELLUM_REQUIRE_GPU=ON \
  -DVELLUM_SKIA_ARCHIVE=/tmp/vellum-skia-m158.zip
cmake --build build-gpu --parallel
ctest --test-dir build-gpu --output-on-failure
python3 scripts/build_sdk_artifact.py \
  --skia-archive /tmp/vellum-skia-m158.zip \
  --node-binary "$(command -v node)" \
  --node-license /path/to/node-distribution/LICENSE \
  --node-provenance /path/to/node-provenance.json \
  --output-dir dist --json
./scripts/install.sh \
  --archive dist/vellum-sdk-0.2.7-darwin-arm64.tar.gz \
  --checksums dist/SHA256SUMS

app_dir="$(mktemp -d)/palette-board"
vellum create "Palette Board" --directory "$app_dir"
cd "$app_dir"
vellum run --no-build
```

With this SDK, `create` scaffolds, builds, and runs the finite smoke scenario by
default; it fails if any proof step fails. `--run` may be passed directly to
`create` to launch after validation. The packaged host must report Skia Graphite
over Dawn/Metal, no fallback, semantic interaction routing, and non-blank output.

On Windows PowerShell, the equivalent local-development installer is:

<!-- readme-exec: id=windows-development-install manual=unsupported-clean-release-host -->
```powershell
.\scripts\install.ps1 -LocalRoot $PWD
$env:Path = "$HOME\.local\bin;$env:Path"
vellum create "Vellum Hello" -d "$env:TEMP\vellum-hello"
```

### CLI journey

<!-- readme-exec: id=cli-journey manual=illustrative-requires-prepared-project -->
```sh
vellum create MyApp
cd myapp
vellum doctor --fix
vellum import ./revision-a.source.json --source-type figma --as main
vellum reimport --source ./revision-b.source.json --as main
vellum build --target macos
vellum dev --target macos
vellum run --target macos
vellum test
vellum capture --scenario smoke --output artifacts/smoke.png
vellum capture --matrix tests/capture-matrix.json --montage --output artifacts/montage.png
vellum package --target macos --output dist
```

The one-command imported path is
`vellum create "Imported App" --from figma ./frame.pulp.zip --run`; it uses
the permanent source key `main` unless `--as` supplies another key. The
installed dispatcher safely stages the normal Pulp archive shape without an
external unzip command and retains the original bytes as immutable source
evidence.

`create` is deterministic and separates imported snapshots, normalized
DesignIR, generated UI, tokens/assets, hand-written app logic, optional native
components, platform modules, tests, and packaging configuration. The macOS GPU
artifact implements this complete command lane. An artifact built without the
pinned renderer advertises only import/reimport. Backends are discovered through
`VELLUM_SDK_ROOT`, `VELLUM_BACKEND`, or `PATH`.

Generated applications use `app.toml` as the sole editable authority for app
identity, entry point, targets, capabilities, and packaging. `framework.lock`
pins the exact SDK artifact and JS package identity. `package-lock.json` is an
exact npm lock; an installed SDK validates its exact shape, projects immutable
`@vellum/ui` runtime bytes into ignored `.vellum/packages/`, and materializes
those bytes without external npm before `create` reports success.

The native authoring slice includes a controlled, versioned `TextInput`,
pointer focus, direct key/text dispatch, caret and selection state, IME
composition, synchronized accessibility text semantics, bounded semantic
`input`/`key` scenarios, and opt-in `persistence = "state-v1"` whole-app
snapshots on macOS. Its deliberately narrow limitations—including no
clipboard editing, general storage API, state migration, synchronization, or
mobile text host—are documented in
[`@vellum/ui`](packages/vellum-ui/README.md) and
[Interaction capture and montages](docs/cli/capture.md).

The accepted source contract, generated tree, ownership boundary, and conflict
workflow are documented in [Import and reimport](docs/cli/import-reimport.md).
The semantic interaction driver, offscreen capture path, and deterministic
contact-sheet format are documented in [Interaction capture and montages](docs/cli/capture.md).
The deterministic watch/build/reload supervisor, its evidence transcript, and
native/web state-continuity limits are documented in
[Development loop](docs/cli/dev.md).

Agents and automation should follow the versioned
[Vellum application-authoring skill](.agents/skills/vellum-app-authoring/SKILL.md).
Its adjacent machine-readable manifest is checked against the real CLI parser,
source-support policy, ownership boundary, and capability-failure semantics by
`python3 tools/agent_instructions/verify.py --json`; instructions cannot name a
command, flag, or import route that the checked-in product surface does not
support. SDK artifacts install the same contract under
`$VELLUM_SDK_ROOT/.agents/skills/vellum-app-authoring/`.

### Build and install an immutable local SDK artifact

The builder performs a Release build, creates a relocatable CMake install tree,
normalizes archive metadata, and emits both `SHA256SUMS` and machine-readable
evidence. Building twice from the same source commit and toolchain is covered
by the integration test.

<!-- readme-exec: id=local-sdk-artifact manual=source-build-not-release-quick-start -->
```sh
python3 scripts/build_sdk_artifact.py \
  --skia-archive /tmp/vellum-skia-m158.zip \
  --node-binary "$(command -v node)" \
  --node-license /path/to/node-distribution/LICENSE \
  --node-provenance /path/to/node-provenance.json \
  --output-dir dist --json
python3 scripts/verify_sdk_artifact.py \
  --archive dist/vellum-sdk-0.2.7-darwin-arm64.tar.gz \
  --checksums dist/SHA256SUMS --json
./scripts/install.sh \
  --archive dist/vellum-sdk-0.2.7-darwin-arm64.tar.gz \
  --checksums dist/SHA256SUMS
```

To compose the pinned GPU and authoring SDK into the artifact, pass the Skia
archive verified in the preceding section:

<!-- readme-exec: id=gpu-sdk-artifact manual=source-build-not-release-quick-start -->
```sh
python3 scripts/build_sdk_artifact.py \
  --skia-archive /tmp/vellum-skia-m158.zip \
  --node-binary "$(command -v node)" \
  --node-license /path/to/node-distribution/LICENSE \
  --node-provenance /path/to/node-provenance.json \
  --output-dir dist --json
```

That artifact includes the installed `Vellum::Gpu` and `Vellum::Authoring`
targets and an offline-ready `@vellum/ui` toolchain. Native CLI commands remain
unavailable unless a real `cli/vellum_native_backend.py` exists; artifact
metadata is derived from the payload and cannot claim a missing backend.

The installed `Vellum::Gpu` target exposes the renderer-neutral `Scene`,
`LinearGradient`, `BoxShadow`, `TextStyle`, `TextRun`, `Affine2D`, and
`CornerRadii` types; nodes also carry a group `opacity`. The matching
`@vellum/ui` surface serializes `backgroundLinearGradient`, `boxShadow`,
`transform` (CSS transform functions about the box centre), `opacity`,
per-corner `border*Radius` keys, and per-run font, color, tracking, underline,
and line-through styles. Packaged
fonts resolve from `share/vellum/fonts` relative to the installed GPU library,
so moving the install prefix does not reconnect the SDK to its source tree.
`SkiaDawnSurface::measure_text` provides the same shaping path to installed C++
consumers without creating a surface; its `TextMeasureOptions` overload measures
a paragraph wrapped and aligned by a version 13 `TextLayout`. Concurrent callers are supported when
they retain their own input values; Vellum serializes `ParagraphBuilder`
creation and layout while SkParagraph uses the shared packaged-font collection. The
locked macOS proof runs the deterministic randomized concurrency fixture for
100 Release rounds and 20 AddressSanitizer rounds before accepting the GPU
slice.

GPU surface creation requires a host-owned versioned `DawnBootstrap`. Register
it with `register_dawn_bootstrap` before calling the unchanged
`SkiaDawnSurface::create` ABI. Link `Vellum::DawnHeaders` when the host supplies
that callback: it exports the matching Dawn declarations and revision header but
no Dawn archives. The installed `Vellum::SkiaDawnProvider` dylib remains the
sole owner of the static Dawn definitions, while `Vellum::Gpu` forwards through
that provider. A Pulp compute host can use the same provider without a second
copy of Dawn in its executable. An unregistered legacy caller fails closed.

Verified installs are immutable and content-addressed under
`PREFIX/lib/vellum-installs/<version>-<target>-<archive-sha256>`.
`PREFIX/lib/vellum` is the exact active-version symlink, and
`PREFIX/bin/vellum` is the managed stable launcher. The active CMake tree is
therefore available at `PREFIX/lib/vellum/sdk`; consumers can add that
directory to `CMAKE_PREFIX_PATH` and use
`find_package(Vellum CONFIG REQUIRED)`. A consumer that targets another system
or architecture than the SDK was built for (for example a universal or x86_64
macOS build against the arm64 SDK, or iOS) gets "not found" with the reason,
and no targets, so an optional consumer can keep its own provider.

Every immutable install writes an ownership receipt and
`install-manifest.json`. Verified installs record the archive SHA-256, target,
version, and source commit; local installs are explicitly unverified and carry
no fabricated hash. New projects pin this identity in `framework.lock`, so a
same-version but different SDK artifact is rejected before backend execution.

An exact reinstall verifies and reuses the content-addressed install instead of
editing it. Installation is serialized by a prefix lock; archive extraction and
self-test happen before activation; and activation rolls the launcher, active
pointer, and state back to the previously verified SDK if the transaction
fails. The uninstaller removes only files covered by verified ownership
receipts and refuses incomplete, modified, or unmanaged state.

Keep a verified `install.sh` and `install_core.py` together to inspect or remove
an installation:

<!-- readme-exec: id=installed-maintenance manual=destructive-or-post-install-maintenance -->
```sh
sh ./install.sh --verify-installed
sh ./install.sh --uninstall
```

Pass the same `--install-dir PREFIX` used during installation when it was not
the default `$HOME/.local`.

`scripts/validate_installed_sdk.py` verifies the archive, installs to a clean
prefix, creates and validates an app through the installed CLI, checks its
project lock against SDK metadata, imports and reimports two design revisions,
proves the imported design is embedded in the application bundle, exercises
build/run/test/capture/package, and builds/tests a sterile CMake consumer
without a Vellum or Pulp checkout.

An exact release is consumed without a moving `latest` pointer. Once `v0.2.7`
is published, the checkout installer installs it with:

<!-- readme-exec: id=version-install-only manual=subset-of-release-quick-start -->
```sh
./scripts/install.sh --version 0.2.7
```

The release `SHA256SUMS` covers the SDK archive, `install.sh`, and
`install_core.py`. The source-controlled `scripts/INSTALLER_SHA256SUMS` covers
the two bootstrap scripts and is checked when preparing the tag. Release
publication also retains `release-trust.json`. It records that the release
workflow does not generate GitHub Actions build artifact attestations, as distinct
from the automatic release attestation GitHub creates when an immutable release
is published. After downloading the assets, verify that release attestation and
an asset with:

<!-- readme-exec: id=release-attestation-check manual=post-download-verification-example -->
```sh
gh release verify v0.1.6 --repo Generous-Corp/vellum
gh release verify-asset v0.1.6 ./vellum-sdk-0.1.6-darwin-arm64.tar.gz \
  --repo Generous-Corp/vellum
```

Each release relies on a trusted-key SSH-signed annotated Git
tag bound to the exact source commit, same-run byte repeatability, GitHub's
immutable-release attestation and asset digests, `SHA256SUMS`, and sterile
installed-SDK validation. It does not claim a GitHub Actions build artifact
attestation. GitHub documents the two distinct controls in
[Immutable releases](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases)
and [GitHub security features](https://docs.github.com/en/code-security/getting-started/github-security-features#artifact-attestations).

Checksum verification protects downloaded bytes but does not make an
unreviewed network script intrinsically safe. Review the pinned bootstrap or
use the cautious path above; no `curl | sh` command is advertised.

## Ownership, provenance, and attribution

- No Pulp audio, plug-in, host, or product adapters belong in Vellum.
- Pulp does not currently consume this repository as an SDK dependency.
- macOS and browser/Wasm are the first proof targets; the browser proof and its
  exact non-claims are documented in
  [Browser/Wasm proof](docs/web/browser-wasm-proof.md). Other platforms should
  not be claimed before executable evidence exists.
- Import compatibility is a documented subset, not arbitrary DOM/CSS support.
- The installed macOS lane proves DesignIR materialization, JS/TS/JSX behavior,
  native GPU rendering, finite testing, capture, and `.app` packaging. It does
  not prove a browser GPU backend, browser CLI/package workflow, other
  native targets, release notarization, arbitrary web compatibility, or the
  external demonstration application.
- Ownership and provenance are described in
  [`docs/ownership.md`](docs/ownership.md),
  [`provenance/pulp-extraction.json`](provenance/pulp-extraction.json), and
  [`provenance/ownership-map.yaml`](provenance/ownership-map.yaml).
- Independent downstream proofs are pinned in
  [`provenance/downstream-consumers.v1.json`](provenance/downstream-consumers.v1.json).
  Its offline verifier checks immutable identities, repository separation, the
  evidence ladder, and the framework-first fix protocol:
  `python3 tools/provenance/verify_downstream_consumers.py`.
- README shell blocks are fail-closed classified by
  `python3 scripts/readme_exec.py --lint`. The manually dispatched clean-release
  proof retains its environment, transcript, and timings. Performance targets
  remain explicitly unratified in
  [`product/budget-ratification.v1.json`](product/budget-ratification.v1.json)
  until a reviewed clean run supplies complete evidence.

The active implementation's lineage, exclusions, third-party dependencies, and
attribution are recorded in [`docs/ownership.md`](docs/ownership.md),
[`provenance/pulp-extraction.json`](provenance/pulp-extraction.json),
[`provenance/ownership-map.yaml`](provenance/ownership-map.yaml),
[`NOTICE.md`](NOTICE.md), and [`DEPENDENCIES.md`](DEPENDENCIES.md).

## Versioning and support status

Vellum is experimental 0.x software. Projects pin one exact framework
version, source commit, target tuple, SDK checksum, CLI API, and JS package
identity in `framework.lock`. Exact-pin source/API compatibility is the current
promise; there is no universal C++ ABI promise. Schemas and CLI names may change
between explicitly reviewed upgrades. The working name is not permanent.

## License

Vellum's repository license is [MIT](LICENSE.md). Extracted-history attribution
and third-party terms remain documented in [NOTICE.md](NOTICE.md) and
[DEPENDENCIES.md](DEPENDENCIES.md).
