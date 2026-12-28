Choose the package for your platform and architecture. What each column contains is explained below the table.

| Platform | Architecture | Minimum OS | Vellum SDK | GPU runtime | RmlUi SDK |
| --- | --- | --- | --- | --- | --- |
| macOS | arm64 (Apple silicon) | 13.3+ for libraries; 15+ for packaged CLI or apps | [vellum-sdk-0.2.14-darwin-arm64.tar.gz](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-sdk-0.2.14-darwin-arm64.tar.gz) | [vellum-gpu-runtime-0.2.14-darwin-arm64.tar.gz](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-gpu-runtime-0.2.14-darwin-arm64.tar.gz) | [vellum-rmlui-sdk-0.2.14-darwin-arm64.tar.gz](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-rmlui-sdk-0.2.14-darwin-arm64.tar.gz) |
| macOS | x86_64 (Intel) | 13.3+ for libraries; 15+ for packaged CLI or apps | [vellum-sdk-0.2.14-darwin-x64.tar.gz](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-sdk-0.2.14-darwin-x64.tar.gz)\* | [vellum-gpu-runtime-0.2.14-darwin-x64.tar.gz](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-gpu-runtime-0.2.14-darwin-x64.tar.gz) | [vellum-rmlui-sdk-0.2.14-darwin-x64.tar.gz](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-rmlui-sdk-0.2.14-darwin-x64.tar.gz) |
| macOS | Universal (arm64 and x86_64) | 13.3+ for libraries; 15+ for packaged CLI or apps | [vellum-sdk-0.2.14-darwin-universal.tar.gz](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-sdk-0.2.14-darwin-universal.tar.gz)\* | [vellum-gpu-runtime-0.2.14-darwin-universal.tar.gz](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-gpu-runtime-0.2.14-darwin-universal.tar.gz) | [vellum-rmlui-sdk-0.2.14-darwin-universal.tar.gz](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-rmlui-sdk-0.2.14-darwin-universal.tar.gz) |
| Windows | x64 | Windows 10+ | — | — | — |
| Windows | arm64 | Windows 10+ | — | — | — |
| Linux | x64 | Linux toolchain floor not declared | [vellum-sdk-0.2.14-linux-x64.tar.gz](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-sdk-0.2.14-linux-x64.tar.gz)\* | — | — |
| Linux | arm64 | Linux toolchain floor not declared | [vellum-sdk-0.2.14-linux-arm64.tar.gz](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-sdk-0.2.14-linux-arm64.tar.gz)\* | — | — |
| iOS device | arm64 | iOS 16+ | — | — | — |
| iOS simulator | arm64 | iOS 16+ | — | — | — |
| Android | arm64-v8a | API 26+ | — | — | — |
| Android | x86_64 | API 26+ | — | — | — |
| Web/Wasm | wasm32 | WebAssembly-capable browser | — | — | — |

— means not available yet.

What is in each column:

- **Vellum SDK**: the `vellum` CLI, the GPU renderer, the framework libraries that Pulp uses, the authoring, application host and C host libraries, RmlUi editor support, Node, the native design tools and the files for web output.
- **GPU runtime**: Dawn and a small GPU library for surfaces and compute, without the rest of Vellum. It is a separate CMake package.
- **RmlUi SDK**: RmlUi with a Metal renderer, without the rest of Vellum. It is a separate CMake package.

\* This Vellum SDK has fewer parts:

- **macOS Universal**: everything except the files for web output.
- **macOS Intel, Linux x64 and Linux arm64**: only the `vellum` CLI, the GPU renderer and the framework libraries that Pulp uses.

The Vellum SDK for Linux contains the GPU renderer, the framework libraries that Pulp uses and the `vellum` CLI. It has no app host, JavaScript app runtime, `@vellum/ui` or RmlUi, so the CLI cannot build, run, test, capture or package apps there, or import HTML or Claude Design files into a project.

The Vellum SDK for Linux also has no design import tools in this version. There, `vellum import` cannot read Pencil, v0, Stitch or DESIGN.md files, detect a source with `--detect-only`, or write C++ or SwiftUI with `--emit`. `vellum design` commands such as `md-lint` and `scene` do not run.

Not yet available: Windows, iOS, Android.

Use matching versions when combining packages.

Changed behavior:

- In a script that uses strict mode, `this` in an `on()` handler is now `undefined`, not `null`. In other scripts it is still the global object.

Known limits on macOS:

- `pulp ship` in Pulp v1.309.0 still refuses a plug-in with a scripted editor (`UI_SCRIPT`), because of a development hook in Pulp's own code. That needs a newer Pulp release.
- Two plug-ins that use older, different Vellum versions can mix up each other's graphics code in one host until they are rebuilt with this release.
- Different Vellum versions in one host were tested with small test plug-ins and with AU plug-ins, not with VST3 or CLAP. They were not tested in a DAW, on an Intel Mac or with editors built with RmlUi. Intel plug-ins were tested only under Rosetta and only beside v0.2.12.
- If the GPU hangs while an editor closes, the host can freeze until the system resets the GPU ([issue 1585](https://github.com/Generous-Corp/vellum/issues/1585)).
- Do not close an editor or a window from inside one of its own callbacks: the program can crash. Close it after the callback has returned.
- If the host resizes the editor's `NSView` itself, the editor keeps its old size and `set_resize_callback()` is not called. Call `set_size()`.
- `PluginViewHost::set_idle_callback()` does nothing. Use your own timer for periodic work.
- Mouse-move events that a program sends through `-[NSWindow sendEvent:]` do not reach an editor unless the window sets `acceptsMouseMovedEvents`. Real pointer movement is not affected.
- On a canvas that cannot run shaders, a knob or fader that uses one is drawn on a solid block.
- A style changed only in `onParamChanged()`, `bindEvents()` or `setTimeout()` appears only when something else causes a repaint.
- A script that reads an asset, a font or a stored value at its top level opens, but cannot be reloaded.
- A hidden editor keeps GPU memory it no longer needs until it is destroyed, and a closed `WindowHost` window stays in memory until the process ends.

Known limits on Linux:

- The Linux SDK does not declare a toolchain floor beyond the tested Ubuntu runner. Check the producer's glibc and libstdc++ requirements before distributing it to another Linux distribution.
- The SDK has no app host, JavaScript app runtime, @vellum/ui, RmlUi package or design import tools. The `vellum` CLI cannot build, run, test, capture or package apps there, and it cannot import HTML or Claude Design files.
- The SDK also has no C interface to the app host, packaged Node runtime, design debug runner, service discovery library or timeline editor library, and it cannot decode Draco-compressed meshes.
- Linux plug-in editors are supported at display scale 1. Other X11 display scales are not qualified.
- Accessibility uses the SDK's libdbus-1.so.3 at runtime. A plug-in editor does not start that connection, so accessibility in plug-in editors remains a known limit.
- Plug-ins built with different Vellum versions can run in one host if the host loads them with RTLD_LOCAL, the default of dlopen. If it uses RTLD_GLOBAL, one plug-in can end up running the other's copy of Vellum.
- The SDK contains no color emoji font. Emoji are drawn with a font installed on the system, Noto Color Emoji first. Without a font that has them, they are missing. On Ubuntu, install `fonts-noto-color-emoji`.

This release does not claim that Vellum matches Pulp's own UI in every respect: the comparison of the two is not finished.

Use the [macOS installer](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/install.sh) on Apple silicon with macOS 15 or later. See also the [installer helper](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/install_core.py).

Check your downloads with [SHA256SUMS](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/SHA256SUMS), [vellum-gpu-runtime-darwin-universal.sha256](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-gpu-runtime-darwin-universal.sha256), [vellum-gpu-runtime-darwin-x64.sha256](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-gpu-runtime-darwin-x64.sha256), [vellum-gpu-runtime.sha256](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-gpu-runtime.sha256), [vellum-rmlui-sdk-darwin-universal.sha256](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-rmlui-sdk-darwin-universal.sha256), [vellum-rmlui-sdk-darwin-x64.sha256](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-rmlui-sdk-darwin-x64.sha256), [vellum-rmlui-sdk.sha256](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/vellum-rmlui-sdk.sha256).

[Machine-readable verification](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/release-assets-verification.json) records the files checked before publication. Web payload metadata describes the SDK’s browser Wasm proof ([web-payload.json](https://github.com/Generous-Corp/vellum/releases/download/v0.2.14/web-payload.json)).
