# Follow-up closures

These follow-ups remain open after the macOS RmlUi PluginView bridge and mirror
link work.

## Package the mirror view on Windows and Linux

Package `Vellum::MirrorView_core` and its public headers for Windows and Linux.
Add an installed-consumer check for each platform and run the native RmlUi CTests
with the mirror enabled.

## Move RmlUi image decoding off the UI thread

`rmlui/src/metal_image_decode.mm` decodes synchronously through ImageIO on its
caller’s thread. Add an explicit decode queue and cancellation tied to host
close before changing the ownership or lifetime of decoded images.

## Prove native-parent-host idle behavior

Run the native-parent-host test and an animation fixture on a GPU-capable macOS
machine. The fixture should cover zero idle presents, one present after a
DOM/data change, and one present per animation tick. Include the installed
native-package consumer check.
