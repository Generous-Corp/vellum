#pragma once

// The page side of input: listens to a canvas and hands its events to a
// WebInputRouter, keeps a hidden text field where the caret is so that the
// browser types, composes and pastes into the focused editor, and shows the
// cursor the view tree asks for.

#include "input_router.hpp"

#include <vellum/view/hover_cursor.hpp>

#include <functional>
#include <memory>
#include <string>

namespace vellum::view::web {

/// The canvas as the page lays it out. Width and height are CSS pixels, and
/// zero when there is no such canvas or it is not visible. The canvas must
/// have no border or padding: input is placed as if its content filled its box.
struct CanvasBox {
    float width = 0;
    float height = 0;
    float device_pixel_ratio = 1;
};
CanvasBox measure_canvas(const std::string& selector);

/// Makes Module.vellumStyles(element), which sets inline styles on an element of
/// the page and gives back what the page had.
void install_style_claims();

/// Where the root view sits in the canvas: canvas = root * scale + (left, top).
struct RootPlacement {
    float scale = 1;
    float left = 0;
    float top = 0;
};

class WebInputListeners {
public:
    /// `placement` is asked for on every event. `resized` runs when the box or
    /// the device pixel ratio changes, and once after construction. `router`
    /// and `root` must outlive this object.
    WebInputListeners(const std::string& selector, View& root, WebInputRouter& router,
                      std::function<RootPlacement()> placement,
                      std::function<void(CanvasBox)> resized);
    ~WebInputListeners();
    WebInputListeners(const WebInputListeners&) = delete;
    WebInputListeners& operator=(const WebInputListeners&) = delete;

    /// Matches the page to the tree: the text field to the focused editor and
    /// its caret, the cursor to what is under the pointer. Runs after every
    /// event. The host also calls it once per frame, because the tree can
    /// change either without one.
    void sync();
    /// Calls `resized` with the canvas as it is now.
    void measure();
    /// Takes the keyboard from the text field.
    void leave();

    struct State;

private:
    std::unique_ptr<State> state_;
};

} // namespace vellum::view::web
