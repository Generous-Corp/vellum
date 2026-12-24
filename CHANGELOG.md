# Changelog

## Unreleased

- Scripts now get `wheel` events in pixels, as in a browser. For a classic mouse
  wheel, `deltaX` and `deltaY` change from a count of lines to pixels, 40 for
  each line on macOS. Trackpad values are the same as before. A script that
  multiplied the old line count itself must stop doing so, or read `deltaMode`:
  0 is pixels, and 2 is pages, for a Windows user who scrolls a page at a time.
- Closing or detaching a plug-in editor while the user holds a control now calls
  the control's `on_mouse_cancel()`, on macOS and Windows, so that it can end its
  automation gesture. The call can come from inside the `PluginViewHost`
  destructor: whatever `on_mouse_cancel()` uses must outlive the host.

## 0.2.0

The UI framework units that Vellum used to carry as a copy of Pulp are now
Vellum's own, under the `vellum` name. Their source moved from `mirror/` to
`framework/`.

What a consumer changes:

- C++ namespaces: `pulp::<unit>` is now `vellum::<unit>` (for example
  `pulp::view` becomes `vellum::view`, and `pulp::canvas` becomes
  `vellum::canvas`).
- Headers: `#include <pulp/<unit>/...>` is now `#include <vellum/<unit>/...>`.
- CMake: the aliases `pulp::canvas`, `pulp::runtime` and `pulp::foundation`
  are now `vellum::canvas`, `vellum::runtime` and `vellum::foundation`.

There are no compatibility aliases for the old names. The underlying CMake
target names (`pulp-canvas`, `pulp-runtime` and so on) are unchanged in this
release; link the `vellum::` aliases rather than those names.
