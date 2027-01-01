#pragma once

#include <vellum/view/view.hpp>

namespace vellum::view::detail {

// Same order and pivots as View::apply_canvas_transforms. An explicit
// matrix defaults to the top left, scalar transforms to the center.
inline AffineTransform paint_transform(const View& v) {
    if (!v.has_render_transform()) return {};
    const float x = v.bounds().width * v.transform_origin_x();
    const float y = v.bounds().height * v.transform_origin_y();
    AffineTransform result;
    if (v.has_transform_matrix()) {
        v.get_transform_matrix(result.a, result.b, result.c, result.d, result.e, result.f);
        if (v.transform_origin_explicit())
            result = AffineTransform::translation(-x, -y).followed_by(result).translated(x, y);
    }
    if (v.scale() != 1)
        result = result.followed_by(AffineTransform::scaling(v.scale(), v.scale(), x, y));
    if (v.rotation() != 0)
        result = result.rotated(v.rotation() * 3.14159265f / 180.0f, x, y);
    return result.translated(v.translate_x(), v.translate_y());
}

inline AffineTransform to_parent(const View& v) {
    auto step = paint_transform(v);
    if (auto* parent = v.parent()) {
        const Point offset = parent->child_paint_offset(v);
        step = step.translated(v.bounds().x + offset.x, v.bounds().y + offset.y);
    }
    return step;
}

// A menu inserted into an ancestor wants that ancestor's local space.
// A deferred overlay instead paints on the window canvas and includes
// the root transform. The root's frame origin is outside that canvas.
inline AffineTransform to_ancestor(const View& source, const View* ancestor = nullptr) {
    AffineTransform result;
    for (auto* v = &source; v && v != ancestor; v = v->parent())
        result = result.followed_by(to_parent(*v));
    return result;
}

// A full-window overlay is itself a child. Cancel any scroll the root
// will apply to it so its origin stays at the viewport's top left.
inline Rect overlay_bounds(const View& root, const View& overlay) {
    const Point offset = root.child_paint_offset(overlay);
    return {-offset.x, -offset.y, root.bounds().width, root.bounds().height};
}

inline Point map_point(const View& source, Point p, const View* ancestor = nullptr) {
    to_ancestor(source, ancestor).transform_point(p.x, p.y);
    return p;
}

inline Rect map_rect(const AffineTransform& transform, Rect rect) {
    const auto r = transform.transform_rect({rect.x, rect.y, rect.width, rect.height});
    return {r.x, r.y, r.width, r.height};
}

}  // namespace vellum::view::detail
