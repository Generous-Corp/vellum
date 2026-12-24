# Changelog

## 0.2.13

- `on()` handlers in a script that uses strict mode now see `this` as
  `undefined`, not `null`. Other scripts are unchanged: `this` is still the
  global object.
- 32 nested event dispatches now fit in a 1MB Windows thread. A script that
  recurses without end, or runs on a thread with little stack left, gets a
  "stack overflow" error on Windows instead of ending the process.
- Plug-in editors on Windows now take mouse, wheel, keyboard and file drop
  input, run animations, follow the display scale, and are painted by the CPU
  when the GPU does not start. When a driver reset or update takes the GPU away
  while an editor is open, the editor starts it again. An editor that the
  program hides gives back the GPU memory it keeps between frames. GPU painting in these editors was tested on
  Microsoft's software D3D12 adapter only, not on a hardware GPU. Not supported
  yet: embedded web views, and inline text from an input method.
- In windows and plug-in editors on macOS, and in plug-in editors on Windows, a
  classic mouse wheel now scrolls as far as in Chromium: 40 pixels for each line
  on macOS, and on Windows 100/3 pixels for each line that the user has set
  there, which is 100 pixels a notch by default. Native views and scripts get the
  same value. Trackpads are unchanged there.
- Standalone SDL windows now scroll as far as those windows and editors do on
  macOS and Windows, and 120 pixels a notch under X11, as in Chromium. They took
  SDL's count of notches for pixels, so a notch moved 1 pixel, and a trackpad on
  macOS a tenth of a pixel for each point. Trackpads therefore scroll faster in
  these windows than before. With natural scrolling on, they also no longer
  scroll the wrong way. Under Wayland the distance is unchanged, because SDL does
  not say which device was used.
- Scripts in all these windows and editors now get `wheel` events in pixels, as in a
  browser. For a classic mouse wheel, `deltaX` and `deltaY` change from a count
  of lines to pixels. A script that multiplied the old line count itself must
  stop doing so, or read `deltaMode`: 0 is pixels, and 2 is pages, for a Windows
  user who scrolls a page at a time.
- Horizontal scrolling in windows and plug-in editors on macOS now goes the same
  way as in Chromium and on the other platforms: a positive `scroll_delta_x` or
  `deltaX` means to the right. It was reversed, so lists scrolled against the
  fingers. A view or script that turned the value over itself must stop doing so.
- Closing or detaching a plug-in editor while the user holds a control now calls
  the control's `on_mouse_cancel()`, on macOS and Windows, so that it can end its
  automation gesture. The call can come from inside the `PluginViewHost`
  destructor, so the view tree, and whatever `on_mouse_cancel()` uses, must
  outlive the host: destroy the host first.
- On macOS, a view may close its plug-in editor from a mouse release, a gesture
  or a key. The editor's window code used the closed editor afterwards.
- New: `PluginViewHost::stop_input()` ends all input to an editor's views, from
  any thread and without waiting. It is for a plug-in whose processor goes away
  while its editor is still open. No view hears of the input that this cuts off,
  keys go to the host application, and a screen reader can read but no longer
  change anything. The macOS and Windows editors support it;
  other hosts return false. The header says what can still run afterwards.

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
