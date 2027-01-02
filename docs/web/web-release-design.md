# Vellum WebAssembly SDK

The web SDK is one archive, `vellum-sdk-<version>-web-wasm32.tar.gz`, on the
release page of its version. It is a direct download and requires no npm
account, package or registry. The `sdk-web-wasm32-release` job of
`sdk-desktop-release.yml` builds it.

## Archive layout

- `web/` contains the prebuilt Vellum WebAssembly core, its JavaScript loader,
  the Canvas2D shell template and the browser component adapter source.
- `web/view/` contains the C++ headers, Emscripten static libraries, bundled
  fonts and the relocatable `VellumWebView` CMake package. Editors built with
  this package use Skia and WebGL2.
- `example/` is a small C++ editor and its HTML page.
- `web/manifest.json` records the Vellum commit, compiler and payload file hashes.
- `LICENSE.md`, `NOTICE.md`, `DEPENDENCIES.md` and `licenses/` carry the
  Vellum terms, third-party notices and dependency inventory. The notices
  cover Skia, its text and codec dependencies, and the bundled fonts.
  `licenses/` adds the supplied choc, Yoga, NanoSVG, Emscripten, musl,
  libc++, libc++abi and compiler-rt texts.

## Build an editor

Download the browser archive and `SHA256SUMS` from the same release.
The list also covers other SDKs and installers. In the download directory,
set `archive` to the filename for your version. This command requires exactly
one matching entry and checks only that archive.

```sh
archive=vellum-sdk-0.2.17-web-wasm32.tar.gz
entry=$(awk -v file="$archive" '
    NF == 2 && $2 == file { row = $0; matches++ }
    END { if (matches != 1) exit 1; print row }
' SHA256SUMS) && printf '%s\n' "$entry" | sha256sum -c -
```

Continue only if the command prints `OK` for your archive. Extract it into
an empty directory. From that directory, with Emscripten 7.0.0
activated and CMake 3.24 or later plus Ninja installed, run:

```sh
emcmake cmake -S example -B page -G Ninja -DVellumWebView_ROOT="$PWD/web/view"
cmake --build page
python3 -m http.server --bind 127.0.0.1 --directory page 8000
```

Visit `http://127.0.0.1:8000/`. For deployment, copy the page and its
generated JavaScript and WebAssembly files together to an HTTP server that
serves `.wasm` as `application/wasm`. Use `Vellum::WebView` and
`vellum_add_web_editor` in another CMake project the same way as the example.

## Qualification and size

Tested with Chrome on macOS. The View library needs WebGL2.

The producer builds the example from the extracted archive and loads it in
headless Chrome 151.0.7922.47 on Ubuntu 24.04. The page must open a WebGL2 window
and paint a frame, or the producer fails.

The existing payload build also links and runs its C++ consumer in Node.
The headless browser check covers the example. Native GPU performance,
mobile browsers and the Canvas2D shell are outside this check.

The producer records the compressed archive size, total file bytes before
compression and core WebAssembly file size in `web-sdk-build.json`. The
release checks the archive, this record and the browser run again without
running anything from the archive, and publishes the result as
`sdk-verification-web-wasm32.json`. The
download includes C++ link libraries. A deployed editor serves only the
files from its own page build.
