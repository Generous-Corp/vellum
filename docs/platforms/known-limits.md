# Known limits by platform

These are the limits of the Vellum version this page belongs to. The release
page names only the main ones.

This version does not claim that Vellum matches Pulp's own UI in every respect: the comparison of the two is not finished.

## macOS

- `pulp ship` in Pulp v1.312.0 and older refuses a plug-in with a scripted editor (`UI_SCRIPT`). This was not tested with a newer Pulp release.
- Plug-ins that use different Vellum versions older than v0.2.13 can mix up each other's graphics code in one host until they are rebuilt with v0.2.13 or later. The GPU editor can be lost, or the host can crash.
- Different Vellum versions in one host were tested with small test plug-ins and with AU plug-ins, not with VST3 or CLAP. They were not tested in a DAW, on an Intel Mac or with editors built with RmlUi. Intel plug-ins were tested only under Rosetta and only beside v0.2.12.
- If the GPU hangs while an editor closes, the host can freeze until the system resets the GPU ([issue 1585](https://github.com/Generous-Corp/vellum/issues/1585)).
- To close a plug-in editor from inside one of its own callbacks, use `PluginViewHost::close()`; do not destroy the host object there, because the program can crash. Close a window after its callback has returned.
- If the host resizes the editor's `NSView` itself, the editor keeps its old size and `set_resize_callback()` is not called. Call `set_size()`.
- `PluginViewHost::set_idle_callback()` does nothing. Use your own timer for periodic work.
- Mouse-move events that a program sends through `-[NSWindow sendEvent:]` do not reach an editor unless the window sets `acceptsMouseMovedEvents`. Real pointer movement is not affected.
- A style changed only in `onParamChanged()`, `bindEvents()` or `setTimeout()` appears only when something else causes a repaint.
- A script that reads an asset, a font or a stored value at its top level opens, but cannot be reloaded.
- A hidden editor keeps GPU memory it no longer needs until it is destroyed, and a closed `WindowHost` window stays in memory until the process ends.
- Plug-ins built with Pulp get the fixes of a Vellum release with the Pulp release that contains it.

## Linux and Windows

These hold for the SDKs of both platforms.

- The SDK has no app host, JavaScript app runtime, `@vellum/ui` or RmlUi, so the CLI cannot build, run, test, capture or package apps there, or import HTML or Claude Design files into a project. It also has no C interface to the app host, packaged Node runtime, design debug runner or timeline editor library.
- The SDK has no design import tools in this version. There, `vellum import` cannot read Pencil, v0, Stitch or DESIGN.md files, detect a source with `--detect-only`, or write C++ or SwiftUI with `--emit`. `vellum design` commands such as `md-lint` and `scene` do not run.

## Linux

- A plug-in editor made with `PluginViewHost` takes mouse, wheel and keyboard input and runs animations, but does not accept dropped files. Text from an input method appears once it is committed, without a preview in the editor. IBus and Fcitx were not tested. In a DAW that never set a locale, dead keys only produce accented letters from Latin-1.
- On a computer without a graphics driver, an editor stops for about two seconds when it draws its first text.
- Plug-in editors were not tested in a DAW or on graphics hardware.
- The x64 SDK needs glibc 2.35 and runs with the C++ library of an untouched Ubuntu 22.04. A plug-in built with GCC 13 against it does too, unless it uses a part of GCC 13's C++ library that 22.04 lacks, such as the time zone database. To build one on Ubuntu 22.04, install GCC 13 from the `ppa:ubuntu-toolchain-r/test` archive. Plug-in editors were tested on Ubuntu 22.04 and 24.04 in containers with software graphics. The ARM64 SDK needs glibc 2.38, so Ubuntu 24.04 or later. It is built and checked on Ubuntu 24.04.
- A plug-in editor uses the display scale its host gives it, or the desktop's `Xft.dpi` setting when the host gives none. Scales other than 1, 1.25, 1.5 and 2 were not tested.
- Accessibility uses the SDK's libdbus-1.so.3 at runtime. A plug-in editor does not start that connection, so accessibility in plug-in editors remains a known limit.
- Plug-ins built with different Vellum versions can run in one host if the host loads them with RTLD_LOCAL, the default of dlopen. If it uses RTLD_GLOBAL, one plug-in can end up running the other's copy of Vellum.
- The SDK contains no color emoji font. Emoji are drawn with a font installed on the system, Noto Color Emoji first. Without a font that has them, they are missing. On Ubuntu, install `fonts-noto-color-emoji`.
- Service discovery (`ServiceBrowser`, `ServicePublisher`) works only while `avahi-daemon` runs. It was tried on ARM64, on one computer.

## Windows

- To install the SDK, download it with `SHA256SUMS` and `install_core.py`, then run `python install_core.py unpack --archive ARCHIVE --checksums SHA256SUMS --directory FOLDER`.
- Build your program with the static release runtime, `/MT`, also in a debug configuration. In CMake, set the target's `MSVC_RUNTIME_LIBRARY` property to `MultiThreaded`. There are no libraries for the dynamic runtime (`/MD`) or for the debug runtime (`/MTd`).
- The SDK cannot decode Draco-compressed meshes.
- Your program needs the SDK's DLLs, its ICU data file and fonts beside it. `vellum_copy_windows_runtime` copies them.
- A plug-in editor made with `PluginViewHost` draws only on the GPU: set `Options::use_gpu`, or it stays white.
- A plug-in editor takes no dropped files and cannot hold a native child window, such as a web view.
- In a plug-in editor, only a `TextEditor` shows text while an input method is composing it. This was tested with simulated input, not with an installed input method.
- `SdlWindowHost` opens windows. `WindowHost::create()` returns null until your program supplies a host with `WindowHost::set_factory()`.
- Service discovery (`ServiceBrowser`, `ServicePublisher`) works only where Apple's Bonjour for Windows is installed. It was tried on x64, on one computer.
- Drawing was tested with Microsoft's software graphics adapter, not on graphics hardware. Plug-in editors were not tested in a DAW.
- x64: The tests ran on Windows Server 2022, not on Windows 10 or 11.
- arm64: The GPU and plug-in editor tests did not run on ARM64. Small programs with the published v0.2.15 SDK did, on a Windows 11 virtual machine: they opened a window and an editor, drew and closed them.

Skia and Dawn are built without C++ exceptions on Windows:

- After certain faults inside Skia or Dawn, an exception can pass through their code without cleaning up. If you catch it, do not go on using Skia or Dawn: they can hang or give wrong results. If nobody catches it, the process ends.
- A C++ stream set to throw on errors, with `exceptions()`, can end the process instead.

## iOS

- An iPhone simulator test read plug-in editor labels and values and adjusted a control through the accessibility API. VoiceOver speech and a physical device were not tested.
- You cannot type into text fields in editors yet.
- Link your app with Xcode 27 or later if you can. An app that brings its own Skia or Dawn then fails to link, as it should. With an older Xcode, CMake warns that it cannot refuse a second copy, the linker prints `duplicate symbol` only as a warning, and the app may mix the two copies.

## Android

- An app cannot take text or key presses from a keyboard yet, and TalkBack does not work yet. A hovering mouse or pen, mouse wheels and mouse buttons other than the first do nothing.
- There are no plug-in editors: creating one is refused with an error in the log.
- Drawing and touch were tested with the x86_64 SDK in an emulator that draws on the CPU. The arm64-v8a SDK was built and linked, but not run. No phone or tablet was tested.
- The SDK has no emoji font. Color emoji need a font from the device. One was found in the emulator; this was not checked on a phone or tablet.
- Your app supplies its own Java classes. The SDK ships native libraries only.

## Web/Wasm

These hold for an editor built with the browser SDK. [Using it from an SDK](../web/browser-wasm-proof.md#using-it-from-an-sdk) says how to build one and which headers the SDK leaves out.

- Tested with Chrome on macOS.
- An Android keyboard deletes text without sending a key, which is not handled.
- Files and text cannot be dropped on the canvas.
- A page can read the system clipboard only during a paste. A paste the program starts itself, such as from a menu it draws, gets the text last copied or pasted in the page.
- The tree is not exposed to screen readers.
- The canvas must be in the document itself, not in a shadow root.
- The canvas must have no border or padding, and a CSS transform on it may only move and scale it.
- An editor is single-threaded, with a 512 KB stack that `-sSTACK_SIZE` in its own link options changes.
- The SDK has only Skia's scalar build, so an editor cannot be built against its SIMD one.
