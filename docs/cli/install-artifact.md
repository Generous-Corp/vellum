# SDK artifact and installer contract

The repository builds a reproducible local artifact, and the installer supports
local development, verified local archive, and an exact-version release mode.
The commands below use the published, immutable `v0.1.6` SDK release as an
example. Choose another published, immutable SDK release from the
[releases page](https://github.com/Generous-Corp/vellum/releases) with a
`vMAJOR.MINOR.PATCH` tag and the required assets (`install.sh`, `install_core.py`,
`SHA256SUMS`, and the target SDK archive). Use the full tag for `gh release`
and the same version without the `v` for `install.sh --version`. The source
tree identifies as `0.2.16`.
The name `v0.1.7` is retired and is never reused; [`provenance/retired-release-tags.json`](../../provenance/retired-release-tags.json)
records why, and `scripts/verify_release_tag.py` refuses any retired tag.
`v0.1.8` and `v0.1.9` are retired too: their tags stay in place, frozen, but no
release was published from either and none will be.

## Tagged-release installation

Installing the application SDK is documented for an arm64 Mac running macOS
15.0 or newer plus Python 3.9 or newer. These docs make no claim about a published
installer's own host check.
Current source's CLI-generated `.app` bundles require macOS 15.0 or later.
CMake library deployment targets vary by release.
The `v0.1.6` SDK in this example targets macOS 15.0 or later.
Install [GitHub CLI 2.75.0 or newer](https://cli.github.com/) and authenticate with
`gh auth login --hostname github.com`, or provide `GH_TOKEN`/`GITHUB_TOKEN` for
unattended use. The recipes and their installer subprocesses use `github.com`.
The minimum CLI version provides the immutable-release verification commands
required by the installer.

A release can be downloaded and installed in one step only with `install.sh` on
the supported macOS target. On Windows, `install.ps1` installs a downloaded
archive (see [Install an SDK on Windows](#install-an-sdk-on-windows)) or a
`-LocalRoot` development copy. PowerShell parses no archive itself, so it never
becomes a second artifact-verification authority.

Each step runs only if the one before it succeeded, so a failed verification
never reaches `sh`:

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
  bootstrap_dir="$(mktemp -d)" &&
  gh release download v0.1.6 \
    --repo Generous-Corp/vellum \
    --pattern install.sh \
    --dir "$bootstrap_dir" &&
  gh release verify-asset v0.1.6 "$bootstrap_dir/install.sh" \
    --repo Generous-Corp/vellum &&
  sh "$bootstrap_dir/install.sh" --version 0.1.6 \
    --install-dir "$vellum_install_dir" \
    --release-base-url https://github.com/Generous-Corp/vellum/releases/download
) &&
export PATH="$vellum_install_dir/bin:$PATH" &&
(
  app_dir="$(mktemp -d)/vellum-hello" &&
  vellum create "Vellum Hello" --directory "$app_dir" &&
  cd "$app_dir" &&
  vellum run --no-build
)
```

The README quick start scans up to 100 recent releases, excludes drafts
and prereleases, and takes the first immutable `vMAJOR.MINOR.PATCH` release
with all required assets. SDK releases are published without GitHub's
latest marker. The bootstrap installs to
`~/.local` by default.

The convenience path verifies the initial bootstrap against GitHub's
immutable-release attestation before executing it. The bootstrap then downloads
`SHA256SUMS`, `install_core.py`, and the exact target archive, uses
`gh release verify-asset` on all three, checks the installer-core and archive
hashes again against `SHA256SUMS`, and only then executes the core.

For a cautious bootstrap, download the release manifest and both scripts,
extract only their exact basename entries, require exactly one row for each
bootstrap file, and verify them before execution:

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
  export GH_HOST=github.com || exit "$?"
  bootstrap_dir="$(mktemp -d)" || exit "$?"
  gh release download v0.1.6 \
    --repo Generous-Corp/vellum \
    --pattern SHA256SUMS \
    --pattern install.sh \
    --pattern install_core.py \
    --dir "$bootstrap_dir" || exit "$?"
  for asset in install.sh install_core.py SHA256SUMS
  do
    gh release verify-asset v0.1.6 "$bootstrap_dir/$asset" \
      --repo Generous-Corp/vellum || exit "$?"
  done
  cd "$bootstrap_dir" &&
  awk '$2 == "install.sh" || $2 == "*install.sh"' \
    SHA256SUMS > install.sh.sha256 &&
  awk '$2 == "install_core.py" || $2 == "*install_core.py"' \
    SHA256SUMS > install_core.py.sha256 &&
  awk 'END { exit (NR != 1) }' install.sh.sha256 &&
  awk 'END { exit (NR != 1) }' install_core.py.sha256 &&
  cat install.sh.sha256 install_core.py.sha256 > bootstrap.sha256 &&
  shasum -a 256 -c bootstrap.sha256 &&
  sh ./install.sh --version 0.1.6 \
    --install-dir "$vellum_install_dir" \
    --release-base-url https://github.com/Generous-Corp/vellum/releases/download
)
```

Do not replace either flow with `curl | sh`: anonymous `curl` does not perform
the GitHub release-digest verification used by this release contract, and piping a
network script executes it before it can be reviewed or checksummed.

The gzip-compressed tar has this root layout:

```text
vellum_cli.py
vellum_backend.py
vellum_manifest.py
vellum_png.py
templates/basic/...                 # canonical shared base
templates/blank/...
templates/imported-app/...
templates/cpp-component/...
metadata.json
sdk/include/...
sdk/lib/cmake/Vellum/...
sdk/lib/libvellum-*.a
sdk/bin/vellum                     # vellum.cmd on Windows
sdk/bin/vellum-app-host             # pinned-Skia mode
sdk/lib/libvellum-authoring.dylib   # pinned-Skia mode
sdk/lib/libvellum-gpu.dylib         # pinned-Skia mode
sdk/share/vellum/runtime-images.json # installed paths and compile_definitions for raw-path consumers
sdk/lib/libvellum-skia-dawn-provider-<identity>.dylib # pinned-Skia provider closure
sdk/mirror/lib/libvellum-mirror-foundation-<identity>.dylib # forwards to the provider
sdk/mirror/lib/libvellum-mirror-canvas-<identity>.dylib # forwards to the provider
sdk/mirror/lib/libvellum-mirror-state-core-<identity>.dylib # forwards to the provider
sdk/mirror/lib/libvellum-mirror-service-discovery-<identity>.dylib # macOS service discovery
design-ir/bin/vellum-backend.js
design-ir/src/...
design-ir/schema/...
design-ir/LICENSE.md
ui/package.json                     # pinned-Skia mode
ui/scripts/build-project.mjs        # pinned-Skia mode
ui/node_modules/esbuild/...         # exact package-lock versions
ui/node_modules/typescript/...
node/bin/node                       # exact SDK-local Node executable
node/LICENSE                        # complete Node distribution license
node/provenance.json                # exact version/source/hash tuple
vellum_native_backend.py            # pinned-Skia mode
```

For an extracted SDK, put its `sdk/bin` directory on `PATH` and run
`vellum import --help`. Python 3.9 or newer must be on `PATH`.

Raw-path consumers must apply every `compile_definitions` entry from
`runtime-images.json` and link the listed foundation image alongside the
canvas image when resolving the shared runtime logging accessor. The installed
mirror consumer uses both inputs so logging state remains process-wide. The
only entry an SDK writes is `VELLUM_RUNTIME_LOG_SHARED_STATE=1`; an installer
or consumer refuses a manifest with any other entry, or the same one twice.

On macOS, service discovery (`ServiceBrowser`, `ServicePublisher` and the
Bonjour backend they install) is not in the provider: the backend calls the
DNSService API, which can raise the Local Network prompt, so it ships in
`libvellum-mirror-service-discovery-<identity>.dylib`. A consumer that uses it
links `Vellum::MirrorServiceDiscovery`, or that file on the raw path; a plug-in
that does not use it never loads it. `runtime-images.json` does not list it,
because the images it lists are the ones every raw-path consumer needs.

`metadata.json` uses `vellum.sdk-artifact.v1`, records framework and CLI
compatibility, inventories every payload file by SHA-256, and states capability
claims. Claims are derived from the files and installed CMake targets, then
independently recomputed by the verifier. The default artifact claims the
authoring CLI, deterministic DesignIR import/reimport, and CMake SDK while
recording GPU rendering and native application commands as unavailable.

GPU artifacts claim `custom_components` (native only) when the installed
`Vellum::ComponentAbi` target, its versioned C header, the native host, and the
complete native backend are all present. The verifier derives that claim again
from archive bytes.

Pass the verified pinned Skia archive explicitly to compose the target's
pinned-Skia profile. On `darwin-arm64` that is the native application SDK: the
installed `Vellum::Gpu` and `Vellum::Authoring` targets plus `@vellum/ui` and its
exact esbuild/TypeScript dependencies, which need an exact Node runtime.

Published macOS releases provide `darwin-arm64`, `darwin-x64` for Intel, and
`darwin-universal`. Universal assembly uses dedicated arm64 and x86_64 builds
with `--universal-application-leg`, both using the native application profile.
The standalone Intel archive keeps its GPU + mirror profile. Assembly preserves
both Node distribution records, combines the architecture-specific esbuild
packages, and regenerates the payload manifest. Other nonbinary files and modes
must match. Mach-O images, static libraries and provider debug symbols carry both
architectures.

A macOS validation job checks the assembled archive, runs the sterile installed
consumer, and validates its provider dSYM before publication. The release carries
separate SDK verification and installed-validation records, the dSYM, and the
assembly receipt. `install.sh --target` accepts any of the three macOS targets;
omitting `--target` selects the host architecture.

```sh
skia_archive="$(python3 scripts/fetch_pinned_renderer.py)" &&
python3 scripts/build_sdk_artifact.py \
  --skia-archive "$skia_archive" \
  --node-binary "$(command -v node)" \
  --node-license /path/to/node-distribution/LICENSE \
  --node-provenance /path/to/node-provenance.json \
  --output-dir dist --json
```

On `linux-x64`, `linux-arm64`, `windows-x64` and `windows-arm64` the same option composes the SDK with
`Vellum::Gpu`, the Skia/Dawn provider and the mirror's units for CMake consumers,
installed where `share/vellum/runtime-images.json` names them (`lib/` on Linux;
`bin/` on Windows, with their import libraries in `lib/`). On Linux and Windows it also carries
`bin/vellum-gpu-adapter-probe` (`.exe` on Windows), which `vellum diagnose-gpu` runs;
on Windows the DLLs it loads are installed beside it. The package check needs a
Vulkan adapter on Linux and a Direct3D 12 adapter on Windows, and a software
driver is enough. It also carries the application host, `@vellum/ui` and Node, so
`vellum create`, `build`, `run`, `test`, `capture` and `package` make applications
for that system. The package check uses them all: it opens the packaged
application in a window, clicks it and closes it, on Linux on a virtual display
(Xvfb) when there is no other. This SDK has no Authoring or RmlUi package for
CMake. Build it with the command above on a host of that target: `--skia-archive` names the verified pinned Skia/Dawn archive built for
that target (`scripts/fetch_pinned_renderer.py` fetches the macOS one), and
`VELLUM_MIRROR_DEPS_DIR` may name the mirror's prebuilt dependencies.

A `windows-arm64` archive holds only ARM64 images and libraries. The builder
refuses x64, ARM64EC and ARM64X ones. No SDK archive exists for `wasm32`, whose
pinned renderer has no Dawn. The browser runtime is the `--web-payload` of a host
SDK.

The payload's top level is a fixed list of files. It may also hold `web/view/`,
the View library for WebAssembly, which is all or nothing: every archive and
CMake file it must have is named in `scripts/install_core.py`, headers may sit
only in its named include folders, and anything else is refused. The builder lists
the headers in `web/view/include/HEADERS.txt`, and a missing or an extra one is
refused. The Skia and CHOC headers must match the digest in
`scripts/build_web_payload.py`. The Skia archives must be the ones
`gpu-runtime/renderer-lock.json` pins for `wasm32`, and every member of an
archive must be a WebAssembly object.

`node-provenance.json` uses `vellum.node-runtime-provenance.v1` and contains
exactly `schema`, `name` (`Node.js`), `version`, SDK `target`, HTTPS
`source_url`, `distribution_sha256`, `binary_sha256`, `license_file`
(`LICENSE`), and `license_sha256`. Construction rejects a runtime whose probed
version or bytes do not match this record. Verification independently requires
the executable, license, and record as one indivisible payload and recomputes
the executable and license hashes.

Web capture depends on an SDK that provides a web capture backend and on a
compatible Chrome installation. The capture proof provisions both; its browser
setup does not add capture to a published SDK. A pinned browser is
not trusted merely because its path exists: the proof lane records its
four-part version and executable SHA-256 in
`vellum.browser-runtime-provenance.v1`, names the immutable
`browser-actions/setup-chrome` action ref, and exports
`VELLUM_CHROME_PROVENANCE`. When `VELLUM_REQUIRE_CHROME_PROVENANCE=1` is set,
the web backend fails closed if the browser version or bytes differ from that
record. Local development may use an unpinned system browser, but
`vellum doctor --require-target web` reports that browser as unverified.

Create a record after provisioning the exact browser:

```sh
python3 scripts/create_browser_provenance.py \
  --browser /path/to/chrome \
  --requested-version 151.0.7922.47 \
  --source-action browser-actions/setup-chrome@<40-hex-ref> \
  --output /tmp/browser-provenance.json
```

Create the record from a verified Node distribution before composing the SDK:

```sh
python3 scripts/create_node_provenance.py \
  --node-binary /path/to/node/bin/node \
  --node-license /path/to/node/LICENSE \
  --target darwin-arm64 \
  --source-url https://nodejs.org/dist/v22.16.0/node-v22.16.0-darwin-arm64.tar.gz \
  --distribution-sha256 <sha256-from-the-signed-node-release-list> \
  --output /tmp/node-provenance.json
```

`build`, `run`, `test`, `capture`, and `package` become available only when the
installed app host, GPU/authoring libraries, UI compiler and locked dependencies,
and `cli/vellum_native_backend.py` all exist. Missing any one of those payloads
keeps every native command claim false.

The installer creates three distinct executable roles under
`$VELLUM_SDK_ROOT/bin`: `vellum-backend` is the stable dispatcher,
`vellum-import-backend` runs the packaged DesignIR backend, and
`vellum-native-backend` is installed only when its source implementation was
packaged. Import and native command implementations therefore cannot shadow one
another. Application-capable artifacts carry their exact Node.js 20+ runtime,
license, and provenance; verified installation does not require system Node.
Local development installs remain an explicit system-Node fallback. The GPU
artifact contains its locked esbuild platform binary and TypeScript compiler;
application builds do not resolve framework packages from the network. Project
creation validates the committed npm lock's exact shape and materializes the
exact runtime package directly from SDK bytes without external npm.

The verified installer stores SDKs immutably at
`PREFIX/lib/vellum-installs/<version>-<target>-<archive-sha256>`. It caches the
verified archive by SHA-256 at `PREFIX/lib/vellum-cache`, then exposes exactly
one active SDK through the `PREFIX/lib/vellum` symlink and managed
`PREFIX/bin/vellum` launcher. The active SDK's `install-manifest.json` records
the exact archive basename, SHA-256, target, framework version, and source
commit. `vellum create` copies that identity into `framework.lock`, and later
commands reject a different installed artifact even when its framework version
matches.

Each immutable SDK has a complete file/directory ownership receipt. A prefix
lock serializes installation, verification, and removal. The installer safely
extracts into staging, verifies the metadata inventory, runs `vellum --version`
against staged bytes, and only then atomically activates the new install. If
activation fails, it restores the prior active pointer, launcher, and installer
state. Reinstalling the exact artifact verifies and reuses the existing
content-addressed SDK; it never edits that SDK in place. Corrupt cache entries,
modified installed bytes, incomplete activation state, symlink escapes, and
unmanaged launchers fail closed.

Keep a verified `install.sh` and `install_core.py` adjacent for lifecycle
commands:

```sh
sh ./install.sh --verify-installed
sh ./install.sh --uninstall
```

Use `--install-dir PREFIX` on installation and lifecycle commands to select a
prefix other than `$HOME/.local`. `--verify-installed` checks the active
pointer, ownership receipt, installed hashes and modes, managed launcher,
installer state, and CLI self-test. `--uninstall` first performs the same
verification, then removes only receipt-owned SDK files, owned archive-cache
entries, the managed launcher, active pointer, and installer state. It refuses
modified or unmanaged content and leaves unrelated prefix files untouched.

A `--local` install is a separate, explicitly unverified development mode. It
records `verified: false` with null archive, hash, and commit fields and never
manufactures release identity. It is not installed into, or mixed with, the
transactional immutable layout.

The release `SHA256SUMS` contains exactly one basename entry each for the SDK
archive, `install.sh`, and `install_core.py`. The installer requires exactly one
entry for every file it verifies and aborts before extraction or core execution
when an entry is missing, duplicated, malformed, or mismatched. The
source-controlled `scripts/INSTALLER_SHA256SUMS` covers `install.sh` and
`install_core.py` and is checked as part of tag preparation. Release mode
requires an exact version, derives one archive basename from OS/architecture,
and rejects `latest`.

Build and validate the artifact:

```sh
python3 scripts/build_sdk_artifact.py --output-dir dist --json
python3 scripts/verify_sdk_artifact.py \
  --archive dist/vellum-sdk-0.2.16-darwin-arm64.tar.gz \
  --checksums dist/SHA256SUMS --json
python3 scripts/validate_installed_sdk.py \
  --archive dist/vellum-sdk-0.2.16-darwin-arm64.tar.gz \
  --checksums dist/SHA256SUMS \
  --output dist/installed-validation.json --json
```

Android SDK builds require `--android-ndk` and a target of
`android-arm64-v8a` or `android-x86_64`. The builder selects that NDK's CMake
toolchain, the matching ABI and API 26. It refuses a missing toolchain or an
unsupported ABI before configuring. The `sdk-android-release` job
of `sdk-mobile-qualification.yml` builds both targets twice on Ubuntu each night
and on dispatch, compares the archives and retains separate per-ABI evidence.
Releases carry no Android SDK yet. These archives do not prove
installed consumption, lifecycle, input or Vulkan readback on a device.

An Android SDK contains no emoji font. Color emoji therefore need a font from the
device; no device run has checked which one is used.

SDL is not a supported Android host. The SDK's libraries export no
`JNI_OnLoad`, so an app's own hook is the only one that runs, and SDL cannot
start without the one it defines. Drive the view from an Android `Surface`
instead. The SDL window host also registers no accessibility provider on
Android or iOS, so TalkBack and VoiceOver find nothing in it.

An Android app declares these static native methods to reach the libraries. The SDK
ships no Java classes, and no released name is removed:

| Class | Methods |
| --- | --- |
| `com.vellum.VellumFileProvider` | `nativeInitAssets(Context)`, `nativeSetAppDataDir(String)` |
| `com.vellum.VellumPermissions` | `nativeOnPermissionResult(int, boolean)` |
| `com.vellum.render.VellumGpuSurface` | `nativeCreate(Surface, int, int, float)`, `nativeResize(int, int)`, `nativeDestroy()` |

The libraries also export three `com.pulp` names. They are for Pulp's own app and
are not public API.

The Android libraries ship without debug information. The builder writes it to
`vellum-sdk-<version>-<target>-symbols.zip` beside the SDK archive, with one
debug file per shared library, under the library's install path and with its
GNU build-id. Point `ndk-stack` or `llvm-symbolizer` at the unpacked files to
read a crash. The static libraries are there too, unstripped.

The normal builder refuses a dirty source tree so `source_commit` identifies
the packaged bytes. Its explicit `--allow-dirty` mode exists for local testing
and records `source_tree_clean=false` in metadata and evidence.

The last command produces `vellum.installed-sdk-validation.v1` evidence for
checksum verification, clean-prefix installation, CMake relocation, sterile
consumer configure/build/test, installed-CLI project creation, and exact
project-lock compatibility, including the exact artifact SHA. It also runs
installed CLI import and reimport from
two fixture revisions, verifies that the accepted active revision advances,
embeds the materialized imported design in a real `.app`, and exercises the
installed build/run/test/capture/package journey.

The mirror, inertness and native-journey checks each run only when the
artifact claims the capability they cover. The release lanes therefore pass
`--require-gpu-claims`, which fails unless the artifact claims what its
profile releases: a macOS SDK the GPU renderer and every native macOS
command, a Linux or Windows SDK the GPU renderer and every command for its own
system. The lanes also pass the provenance-pinned
`--view-audio-archive` the mirror inertness proof needs.

The template gate uses only the installed launcher and SDK bytes:

```sh
python3 scripts/templates_smoke.py \
  --install-prefix /absolute/installed/prefix \
  --output dist/templates-smoke.json --json
```

It scaffolds `blank`, imports a generated deterministic DesignIR source through
`imported-app`, and scaffolds `cpp-component`; each project then runs installed
`doctor --fix`, `build`, and `test`. The lower-level CMake package proof has one
canonical source entry at [`apps/minimal-scene`](../../apps/minimal-scene).
Copy that directory outside this checkout and run its documented
configure/build/CTest recipe with `CMAKE_PREFIX_PATH` set to the installed
`VELLUM_SDK_ROOT`.

The tagged-release workflow publishes a draft only after reproducibility,
artifact verification, and installed-SDK validation pass. It uploads the SDK,
the two installer scripts, `SHA256SUMS`, and retained evidence; creates build
trust evidence for the repository's available controls; then publishes
the immutable, non-`latest` release and verifies it.

After authenticated download, independently inspect GitHub's release
verification and asset digest:

```sh
(
  export GH_HOST=github.com &&
  gh release verify v0.1.6 --repo Generous-Corp/vellum &&
  gh release verify-asset v0.1.6 ./vellum-sdk-0.1.6-darwin-arm64.tar.gz \
    --repo Generous-Corp/vellum
)
```

`release-trust.json` records the exact tag and source commit, the trusted-key
signed-tag/same-run-repeatability/digest/checksum/sterile-install controls, and
the explicit attestation status. The release workflow does not generate GitHub
Actions build artifact attestations, so a release does not claim one. The separately generated immutable
release attestation is required and verified. See
[Immutable releases](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases)
and [GitHub security features](https://docs.github.com/en/code-security/getting-started/github-security-features#artifact-attestations).

These are release gates, not claims that `v0.2.16` exists before the tag workflow
has completed. The local artifact flow exercises the same archive verification
and transactional installation logic but cannot claim hosted release
immutability or GitHub asset digests.

## Install an SDK on Windows

You need Python 3.9 or newer. Download the SDK archive for your machine,
`SHA256SUMS` and `install_core.py` from the release into one folder, then run
this in PowerShell in that folder:

```powershell
python install_core.py unpack --archive vellum-sdk-0.2.16-windows-x64.tar.gz --checksums SHA256SUMS --directory "$HOME\vellum"
```

This checks the archive as `verify-archive` does and unpacks it to
`$HOME\vellum\vellum-sdk-0.2.16-windows-x64`. Nothing is written if the check
fails. A folder that already exists is refused, never changed: versions stay
side by side, and removing one means deleting its folder. Nothing is added to
`PATH`. Put the `sdk` folder in `CMAKE_PREFIX_PATH`, and `sdk\bin` in `PATH`
for the `vellum` command.

The folder's `install-manifest.json` records which archive it came from.
`sdk\bin\vellum` therefore uses the SDK in that folder without `VELLUM_SDK_ROOT`,
and `vellum create` pins the archive in `framework.lock`, as after an install on
macOS. Set `VELLUM_SDK_ROOT` to use another SDK.

In a source checkout, `scripts\install.ps1` does the same:

```powershell
.\scripts\install.ps1 -Archive ARCHIVE -Checksums SHA256SUMS -InstallDir "$HOME\vellum"
```

Without `-InstallDir` it uses `$HOME\.local`.

## iOS SDKs

Releases with iOS support provide `vellum-sdk-<version>-ios-device-arm64.tar.gz`
for devices and `vellum-sdk-<version>-ios-simulator-arm64.tar.gz` for the
simulator on Apple silicon. Both contain static libraries and require iOS 16.3
or later. Download and verify the matching archive before extracting it.

Set `-DVellum_DIR=<extracted>/sdk/lib/cmake/Vellum` so CMake can find the
package outside Apple's SDK. Each package checks the target SDK. An app must
use the bundled Skia and Dawn. The
[installed iOS consumers](../../tools/mirror/consumer/ios-installed/README.md)
show how to link an app and an AUv3 extension.

The release checks link an app and an extension against each archive. They
do not run on a physical device. Editor text input and VoiceOver are unavailable.

## Native plug-in editors that use the GPU

The installed SDK supports a native plug-in editor with two package targets.
Keep editor translation units on the mirror package. Include
`<vellum/platform/gpu_fwd.hpp>` when an editor needs to name a GPU surface and
include `<vellum/view/plugin_view_host.hpp>` for the host. The forward
declaration is the supported boundary and does not require `VELLUM_MIRROR_BUILD`.

Put device creation and GPU work in a separate translation unit. Link the SDK's
`Vellum::Gpu` and `Vellum::DawnHeaders` targets. The shared
`Vellum::SkiaDawnProvider` supplies the static Dawn definitions and the host
registers its versioned bootstrap callback. Use the separately published
`vellum-gpu-runtime-0.2.6-darwin-arm64.tar.gz` artifact only for GPU work
without Vellum, such as an audio plug-in with no UI.

```cmake
cmake_minimum_required(VERSION 3.24)
project(NativeEditor LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

find_package(Vellum 0.2.6 EXACT CONFIG REQUIRED)

add_library(editor_host editor.cpp) # only vellum/platform/gpu_fwd.hpp and view headers
target_link_libraries(editor_host PRIVATE Vellum::MirrorView_core)

add_library(editor_gpu editor_gpu.cpp) # includes Vellum GPU and Dawn headers
target_link_libraries(editor_gpu PRIVATE Vellum::Gpu Vellum::DawnHeaders)

add_executable(my_plugin editor_entry.cpp)
target_link_libraries(my_plugin PRIVATE editor_host editor_gpu)
```

An editor receives the host-owned surface through
`PluginViewHost::observe_gpu_surface()`. Keep the returned subscription alive
while the editor consumes status changes. Treat `pending` as “wait”, use the
surface only in the `ready` callback, and stop using it when the host publishes
`unavailable`. The generation-checked `PluginViewHost::GpuSurfaceLease` from
Vellum PR 703 adds the same teardown fence for worker code. Once that PR lands,
acquire a lease from the ready notification and stop the worker when
`lease.get()` returns null. The host invalidates the lease before it releases or
replaces the surface.

The mirror deliberately rejects a consumer that includes
`<vellum/render/gpu_surface.hpp>` (or another header that reaches that
definition). The exact compiler diagnostic is:

> the render unit's GpuSurface / GpuCompute definitions and the mirrored headers
> that include them (for example render/gpu_surface.hpp, render/skia_surface.hpp)
> are not part of the installed mirror's supported surface.

That diagnostic identifies a mirror-boundary violation in the editor translation
unit. Native editor compilation remains supported when the definition and device
calls live in the runtime translation unit, the editor side uses `gpu_fwd.hpp`,
and the two installed packages are linked as shown above.

The guard is lifted only by `VELLUM_MIRROR_BUILD`, a private definition on the
mirror's own targets. An installed consumer must not define it.

**Which headers are guarded.** `tools/mirror/gpu_surface_guard.py` computes the
guarded set from `framework/`; nobody lists it by hand. The package records it
in `mirror/share/provenance/gpu-guarded-headers.txt`. Every header that reaches
a choke header through its includes is unsupported too.

5 choke headers are guarded: `vellum/render/gpu_surface.hpp`,
`gpu_diagnostics.hpp`, `gpu_render_time.hpp`, `gpu_startup_report.hpp` and
`bench/perf_counters.hpp`. `vellum/render/headless_surface.hpp` and
`skia_surface.hpp` reach them.

These reach the types only through `gpu_fwd.hpp` and are supported:
`vellum/view/plugin_view_host.hpp`, `window_host.hpp`, `window_classes.hpp`,
`window_manager.hpp`, `widget_bridge.hpp`, `scripted_ui.hpp` and
`scripted_editor_session.hpp`.

**What stays byte for byte.** Apart from the one guard line in each choke header,
every installed mirror header equals its `framework/` source. The
`vellum.mirror-install-consumer` test checks this. It checks that a consumer
including `<vellum/render/skia_surface.hpp>` or `<vellum/render/gpu_surface.hpp>`
fails with the guard's message, and that a consumer subclassing `PluginViewHost`
builds, links and runs without `VELLUM_MIRROR_BUILD`.
