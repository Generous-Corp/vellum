# Browser/Wasm proof

This target answers one narrow architecture question with executable evidence:
can ordinary browser JavaScript use Vellum's retained authoring model while the
same C++ runtime, scene, and paint-command traversal used by the native renderer
run as WebAssembly?

The answer for the current bounded primitive set is yes. Exact-pinned SDK
artifacts can now expose this as an installed static application target.

## Build and run

Prerequisites are CMake, Ninja, Python 3.9 or newer, an activated Emscripten SDK,
and Google Chrome for the executable browser test. The known proof environment
uses Emscripten 7.0.0,
the version the locked wasm Skia archives are built with.

```sh
source /path/to/emsdk/emsdk_env.sh
emcmake cmake -S . -B build-web -G Ninja \
  -DVELLUM_ENABLE_WEB=ON \
  -DVELLUM_ENABLE_GPU=OFF \
  -DVELLUM_ENABLE_AUTHORING=OFF \
  -DVELLUM_BUILD_SMOKE_NATIVE=OFF
cmake --build build-web --target vellum-web-core vellum-paint-command-test
ctest --test-dir build-web -R 'vellum\.(paint-command|web\.)' --output-on-failure
python3 -m http.server --directory build-web/web-dist 8000
```

Open `http://127.0.0.1:8000`. The demo runs `@vellum/ui` in browser JavaScript,
starts `vellum::runtime::Kernel` compiled to Wasm, lowers the retained tree into
`vellum::graphics::Scene`, and invokes the shared C++ paint-command traversal.
The target-specific shell presents those commands on one HTML canvas. Clicking
the button dispatches through the versioned authoring bridge and rerenders the
changed state through Wasm.

`vellum.web.browser-smoke` launches real Chrome, waits for an in-page evidence
handshake, and requires a changed shared-core digest after an interaction plus
a nontrivial PNG data result. `vellum.web.no-engine` scans the produced `.wasm`
for known embedded-engine markers. Its negative control proves the detector can
fail when a JavaScriptCore marker is present.

## View tree library

`web/host` builds the framework View tree, its Skia canvas and the browser frame
loop and clipboard as one WebAssembly static library, `vellum-web-view`. It has
no script engine, threads or Dawn. It needs the exact Emscripten release named
above and a local copy of the `wasm32` archive in
`gpu-runtime/renderer-lock.json`; configure refuses anything else.

```sh
emcmake cmake -S . -B build-web-view -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DVELLUM_ENABLE_WEB=ON \
  -DVELLUM_ENABLE_WEB_VIEW=ON \
  -DVELLUM_SKIA_ARCHIVE=/path/to/skia-build-wasm-wasm32-gpu-release.zip \
  -DVELLUM_ENABLE_GPU=OFF \
  -DVELLUM_ENABLE_AUTHORING=OFF \
  -DVELLUM_BUILD_SMOKE_NATIVE=OFF
cmake --build build-web-view --target vellum-web-view-tests
ctest --test-dir build-web-view -R 'vellum\.web\.(page-services|input-router|view-tree)$'
```

These tests run in Node. `vellum.web.input-router` sends pointers, touches and
keys into a View tree as the page listeners do. `vellum.web.view-tree` lays out
and paints with Skia's CPU surface, so it says nothing about WebGL. It also
links every object of the library, which fails if a listed source needs one that
is not. The archive carries its own ICU data, so no `icudtl.dat` is shipped or
loaded.

Three more run in headless Chrome:

- `vellum.web.skia-surface` draws through Skia on WebGL2, and covers resizing,
  two canvases on a page, and context loss and recovery.
- `vellum.web.window-host` runs an editor through `WindowHost` and checks what
  the page shows, when it asks for frames, and what closing it leaves behind.
- `vellum.web.input-web` sends real input to the page listeners, along with
  compositions, pastes and changes of focus, size and pixel ratio.

The last two take the browser from `VELLUM_CHROME_PATH` and skip without it.

### What the window host does

`install_browser_window_host("#canvas")` makes `WindowHost::create()` open its
window in that canvas. The page sizes the canvas in CSS and the tree follows.
Frames are requested only while something needs one and the page displays the
canvas. `run_event_loop()` returns
at once, because the page owns the event loop.

Known limits:

- Tested with Chrome on macOS.
- An Android keyboard deletes text without sending a key, which is not handled.
- Files and text cannot be dropped on the canvas.
- A page can read the system clipboard only during a paste. A paste the program
  starts itself, such as from a menu it draws, gets the text last copied or
  pasted in the page.
- The tree is not exposed to screen readers.
- The canvas must be in the document itself, not in a shadow root.
- The canvas must have no border or padding, and a CSS transform on it may only
  move and scale it.

### Using it from an SDK

An SDK with the web payload carries the library in `web/view/`, with its
headers, the Skia, Yoga and font archives it links, and a CMake package. Point
CMake at the folder:

```cmake
find_package(VellumWebView CONFIG REQUIRED
    PATHS "/path/to/sdk/web/view" NO_DEFAULT_PATH NO_CMAKE_FIND_ROOT_PATH)
vellum_add_web_editor(editor
    SOURCES editor.cpp
    EXPORTED_FUNCTIONS editor_open
    ASSETS impulse.wav)
```

This builds `editor.js`, `editor.wasm` and `editor.data`. The page imports the
first, and calls the functions named, which must be `extern "C"`:

```js
const { default: create } = await import("./editor.js");
const editor = await create();
editor.ccall("editor_open", null, ["string"], ["#canvas"]);
```

`create()` fails in a browser that cannot run the module. The error's message is
written for a reader, so catch it and show it in the page; otherwise the canvas
stays empty. The SDK's example does this, and also says when the browser cannot
draw the editor.

The canvas belongs to the window until the host is destroyed. How the window
draws may change between releases, and so may single pixels. A page must not:

- call `getContext()` on the canvas, or listen for its WebGL events;
- read pixels from the canvas, for example with `toBlob()` or `drawImage()`.

For a picture, the editor calls `WindowHost::capture_png()`. The result is empty
when the browser cannot give one at that moment, so check it before using it.

Which files a build writes besides `editor.js` may change between releases, so
publish them all. They must stay in one folder, which need not be the page's. A
page that keeps them apart passes its own `locateFile` to `create`. The module's
`HEAPU8`, `HEAP32` and `HEAPF32` are views of memory that any call may replace:
read them again from the module after each call instead of keeping them.

Each asset opens as `/<file name>`. An editor is single-threaded, with a 512 KB stack
that `-sSTACK_SIZE` in its own link options changes. SDKs carry only
Skia's scalar build, so an editor cannot be built against its SIMD one. To link the
library into some other kind of target, use `Vellum::WebView` directly.

The folder also carries Skia's headers, because the canvas headers need them.
Those for its GPU backends (`include/gpu`) are not a stable interface: an editor
that uses them may not build with the next release.

`web/host/tests/consumer` is a complete example. `scripts/build_web_payload.py`
builds it against the folder it is about to ship and runs it in Node, so a
missing header or symbol fails the payload. The package refuses other Emscripten
releases.

Not in the folder: headers of the Dawn device (`render/gpu_surface.hpp`,
`render/skia_surface.hpp` and those around them), the script engine's headers (`js_engine.hpp`,
`js_engine_recommend.hpp`, `script_engine.hpp`, `scripted_ui.hpp`,
`widget_bridge.hpp`, `hot_reload.hpp`), `parameter_binding.hpp`,
`param_json.hpp`, the two `value_channel_json.hpp` files, and two headers for
iOS and Android. Some shipped headers declare services a page does not have, such as
sockets and child processes; using one is a link error.

## Installed application lane

Release assembly is deliberately split into two toolchains. First build a
source-commit-bound Wasm payload with an activated Emscripten SDK. Then compose
that payload and an explicit pinned Node executable into the host SDK artifact:

```sh
web_skia="$(python3 scripts/fetch_pinned_renderer.py --platform wasm32)" &&
python3 scripts/build_web_payload.py --skia-archive "$web_skia" \
  --output /tmp/vellum-web-payload --source-commit "$(git rev-parse HEAD)"
python3 scripts/build_sdk_artifact.py \
  --web-payload /tmp/vellum-web-payload \
  --node-binary /path/to/exact/node \
  --node-license /path/to/node-distribution/LICENSE \
  --node-provenance /path/to/node-provenance.json \
  --output-dir dist
```

The web payload manifest records the Vellum commit, Emscripten version, backend
identity, file sizes, and SHA-256 hashes. Artifact construction and verification
reject a partial, modified, or source-mismatched payload. Web-capable artifacts
must include SDK-local Node plus its exact license and source/hash provenance;
generated applications do not contain Node. Installed launchers prefer this
SDK-local runtime. Only an explicit local-development install falls back to a
compatible system Node.

After verified installation, no framework checkout or Emscripten installation
is needed:

```sh
vellum create "Web App" --directory web-app
cd web-app
vellum build --target web
vellum test --target web --scenario smoke
vellum run --target web
vellum package --target web --output dist
```

Build bundles application TypeScript/JavaScript with installed exact tooling,
copies the exact installed Wasm/runtime bytes, and scans the Wasm plus a detector
negative control. Test serves the build temporarily and requires a real Chrome
semantic scenario whose press changes the C++ command digest. Package emits a
reproducible static `.tar.gz`. Run `vellum run --target web` to get the build
directory and URL. Serve that directory on loopback with
`python3 -m http.server 8000 --bind 127.0.0.1 --directory "DIR"`, replacing `DIR`
with the printed path, then open the URL in a browser.

## Exact boundary

What this proves:

- browser JavaScript can run the same dependency-free JSX/state runtime used by
  native authored applications;
- Vellum's process-independent C++ runtime, retained `Scene`, and absolute paint
  command traversal compile and execute as Wasm;
- the native Skia/Dawn renderer and browser shell consume the same C++ command
  semantics rather than maintaining separate retained-tree walkers;
- browser-side state changes can produce different C++ command output;
- the Wasm does not embed JavaScriptCore, QuickJS, or V8 markers.

What this does not prove:

- The browser backend is Canvas2D, not Skia/Dawn/WebGPU and not evidence of GPU
  backend parity. The browser still GPU-accelerates canvas at its discretion,
  but Vellum makes no claim about that here.
- The small browser host currently lowers the supported style subset into scene
  nodes in JavaScript. Native layout materialization is still in the native
  authoring host. Moving that layout/materialization boundary into portable C++
  is required before cross-target layout parity can be claimed.
- There is no arbitrary DOM, CSS, React DOM, HTML import, accessibility tree,
  browser navigation, persistence, deployment automation, or screenshot-driver
  parity in this milestone.
- Static build/test/package is supported. `capture` writes one PNG of the
  settled page after an interaction plan; scenario captures, capture matrices
  and montages are macOS only.
- The 16 MiB fixed Wasm memory is adequate for this bounded proof, not a final
  application memory policy.

## Runtime output

The generated application boundary is `.vellum/build/web/`:

```text
.vellum/build/web/
├── app.js                    # browser JavaScript application bundle
├── index.html                # canvas shell
├── vellum_host.js            # generic retained-tree bridge
├── vellum_web_core.js       # ESM module factory
├── vellum_web_core.wasm     # shared C++ runtime/graphics core
└── build-manifest.json      # exact artifact identity and file hashes
```

## Next decision gates

Extract the retained-tree-to-scene materializer into a
portable C++ authoring-core target and prove identical semantic/layout snapshots
for native and browser fixtures. Then select and prove the intended browser GPU
backend. Only after those gates should Vellum claim layout or GPU parity.
