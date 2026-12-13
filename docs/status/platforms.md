# Platform status

Published SDKs are on the [releases page](https://github.com/Generous-Corp/vellum/releases).
This table is generated from the [capability manifest](capabilities.yaml) by
`scripts/docs_sync.py`.

<!-- docs-sync: capabilities:start -->
| Platform | Status | What ships | Not yet | CI check |
| --- | --- | --- | --- | --- |
| macOS on Apple silicon | shipped | The [Vellum v0.2.6](https://github.com/Generous-Corp/vellum/releases/tag/v0.2.6) SDK archive includes the `vellum` CLI, CMake package, Skia Graphite on Dawn and Metal, `@vellum/ui` runtime, and `.app` packaging. The release also includes separate GPU runtime and `VellumRmlUiNative` archives. Current source's CLI-generated `.app` bundles require macOS 15.0 or later. This table does not claim a host floor for the published installer. | Notarized packages: `vellum package` makes an ad-hoc-signed `.app`. | [`gpu-macos-arm64`](../../.github/workflows/gpu-macos.yml), [`sterile-consumer`](../../.github/workflows/gpu-macos.yml) |
| Browser (WebAssembly) | partial | With web support in the installed SDK, `--target web` builds and packages a static site. `test` requires Chrome. `run` gives local serving instructions. | GPU rendering. Web capture requires an SDK with a web capture backend and a compatible browser. | [`gpu-macos-arm64`](../../.github/workflows/gpu-macos.yml), [`sterile-consumer`](../../.github/workflows/gpu-macos.yml) |
| Windows | in progress | No published SDK. | Renderer, windowing, SDK archive. | [`windows`](../../.github/workflows/windows.yml) |
| Linux | in progress | No published SDK. | Renderer, windowing, SDK archive. | [`linux`](../../.github/workflows/linux.yml) |
| iOS | in progress | Nothing yet. | Build, simulator, device, package. | none yet |
| macOS on Intel | in progress | No published SDK. | An x86_64 or universal SDK archive. | none yet |
| Android | in progress | No published SDK. | Window, GPU surface, input, packaged app. | [`android-framework-arm64`](../../.github/workflows/android.yml) |
<!-- docs-sync: capabilities:end -->

A project's `framework.lock` pins the SDK version, source commit, target and
checksum. See [application projects](../app-project.md) for the pin's scope.

The [web target](../web/browser-wasm-proof.md) uses WebAssembly and Canvas2D
when the installed SDK includes web support.
