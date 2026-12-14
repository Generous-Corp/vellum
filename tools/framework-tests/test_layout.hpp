// Placing a view in a test so that layout agrees with the box the test wants.
#pragma once

#include <vellum/view/view.hpp>

namespace framework_test {

// Gives `view` the box `r` within its parent both directly and through its
// layout style (absolute position, preferred size). A host that lays the tree
// out before it paints, as every painting host does, then keeps it there;
// set_bounds() alone is overwritten by the first layout.
inline void place(vellum::view::View& view, vellum::view::Rect r) {
    view.set_position(vellum::view::View::Position::absolute);
    view.set_left(r.x);
    view.set_top(r.y);
    view.flex().preferred_width = r.width;
    view.flex().preferred_height = r.height;
    view.set_bounds(r);
}

} // namespace framework_test
