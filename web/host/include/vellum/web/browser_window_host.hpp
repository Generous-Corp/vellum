#pragma once

// WindowHost for a page: a View tree in a <canvas>. This version draws with
// WebGL2; a later one may draw another way.
//
// The canvas belongs to the window. The page must not call getContext() on it,
// listen for its WebGL events or read its pixels. capture_png() gives a picture,
// or nothing when the browser cannot give one at that moment.
//
// The page gives the canvas its size in CSS, and the tree follows it. A canvas
// whose CSS leaves the size open keeps the one it has when the host is created,
// and one that has only its proportions from the width and height attributes
// keeps those. When the host is destroyed the page gets the canvas back empty,
// with the attributes and styles it had.
// run_event_loop() returns at once, since the page owns the event loop: keep
// the host and the tree alive, and clean up in the close callback.

#include <string>

namespace vellum::web {

/// Makes WindowHost::create() put its window in the canvas `canvas_selector`
/// finds. Creation fails, with the reason in the log, when there is no such
/// canvas, another window still has it, or the browser has no WebGL2.
void install_browser_window_host(std::string canvas_selector = "#canvas");

} // namespace vellum::web
