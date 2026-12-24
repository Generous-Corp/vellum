# What Vellum includes

This page lists the main features with links to their source and guides. For
import routes and their status, see [import and reimport](cli/import-reimport.md).

## Build UIs

[Baked import](cli/import-reimport.md#baked-c-and-swiftui-views) emits C++
or SwiftUI for supported sources. Reimport preserves authored files, reapplies
overlays and bindings, and reports conflicts before replacing generated output.

Use [flex layout](../framework/core/view/include/vellum/view/geometry.hpp) and
[controls](../framework/core/view/include/vellum/view/ui_components.hpp) such as
combo boxes. `PluginViewHost` embeds editors in plug-in host windows.
On Linux, [files and text dropped on an editor](../framework/core/view/platform/linux/x11_drop_target.hpp)
reach its views. GTK applications can drop there only if the DAW's own window
accepts drops and passes them on, because they look at no window inside it.
Opt-in [RmlUi packages](../rmlui/README.md) cover Vellum and host-owned rendering.

For scripted UIs, use [`@vellum/ui`](../packages/vellum-ui/README.md). The
macOS app host runs JavaScriptCore through `Vellum::Authoring`.
Mirror builds can use [Three.js](../assets/threejs/README.md) and opt into
[V8](../DEPENDENCIES.md#optional-v8-provider) via CMake.

## Draw

Use the [canvas API](../framework/core/canvas/include/vellum/canvas/canvas.hpp)
for paths, gradients and layers, or render
[SVGs](../framework/core/canvas/include/vellum/canvas/svg.hpp). SkiaCanvas has
[GPU post-effects](../framework/core/canvas/src/named_shader_effects.hpp) such as
bloom, grain and vignette. The
[GPU API](../framework/core/render/include/vellum/render/gpu_capabilities.hpp)
describes limits, features and texture format support.
[`pick_tier()`](../tools/framework-tests/gpu_capabilities_test.cpp) selects a tier
from device facts without a live device.

The [native Skia canvas](../DEPENDENCIES.md#active-renderer-dependency) uses
HarfBuzz for [shaping and bidirectional text](../framework/core/canvas/src/skia_canvas_text.cpp)
and supports [color emoji fallback](../framework/core/canvas/include/vellum/canvas/emoji_segmenter.hpp).
It bundles [Inter and Jost](../framework/core/canvas/include/vellum/canvas/bundled_fonts.hpp)
and offers [deterministic or system font fallback](../framework/core/canvas/include/vellum/canvas/font_options.hpp).

## Check

Replay scenarios and [capture PNGs](cli/capture.md). Compare renders to
reference screenshots with the source-built [`vellum-design-ab`](../tools/fidelity/README.md).
[`vellum design diff`](cli/import-reimport.md#generated-file-drift)
reports deterministic generated-file drift. Use Git diffs to review code changes.
Measure time to first paint with content, frame counts and memory
[on the host you ship](plugin-editor-performance.md#measuring).
Pulp's [video tooling](https://github.com/Generous-Corp/pulp/blob/6b15ff0b5db9c3c38179f0993ecfc6cf025f168d/docs/reference/desktop-video-proofs.md#remotion-composition)
can compose optional Remotion review clips outside the Vellum SDK.
