// Native materializer behavior, part 4: the baked DesignIR lane that turns a
// captured design into a view tree.

#include "native_materializer_support.hpp"

#include <vellum/view/design_ir_io.hpp>

#include <cstdlib>
#include <sys/stat.h>
#include <optional>
#include <span>
#include <sstream>
#include <string_view>
#include <utility>

// Precedence when a node carries BOTH an explicit margin and a constraint that
// wants an auto margin on the same side.
//
// The script lane's comment asserts this combination "never arises in practice
//, a flowing auto-layout child never carries constraints, and a constrained
// child never carries these margins." That claim is inherited here, not
// verified: nothing in the IR, the ingest normalizers, or the materializer
// prevents a producer from emitting both. So rather than trust it, this pins
// what actually happens. It DOCUMENTS the precedence; it does not endorse the
// combination. If the claim is ever false the behavior is at least specified,
// instead of an authored margin vanishing with nothing said.
FRAMEWORK_TEST(a_resize_constraint_wins_over_an_explicit_margin_on_the_same_side) {
    DesignIR ir;
    ir.root.type = "frame";
    ir.root.stable_anchor_id = "root";
    IRNode child;
    child.type = "frame";
    child.stable_anchor_id = "both";
    child.style.width = 40.0f;
    child.style.height = 20.0f;
    child.layout.margin_left = 12.0f;
    child.layout.margin_right = 12.0f;
    child.layout.h_constraint = "center";
    ir.root.children.push_back(std::move(child));

    auto root = build_native_view_tree(ir, {}, {});
    require(root != nullptr);
    auto* view = root->child_at(0);
    require(view != nullptr);

    // The constraint is applied last and wins on both sides. The float side is
    // cleared to -1 so FlexStyle falls through to the Dimension rather than
    // reading the authored 12.
    CHECK(view->flex().dim_margin_left.unit == DimensionUnit::auto_);
    CHECK(view->flex().dim_margin_right.unit == DimensionUnit::auto_);
    CHECK(view->flex().margin_left == Approx(-1.0f));
    CHECK(view->flex().margin_right == Approx(-1.0f));

    // An authored margin on an axis the constraint does NOT touch survives
    // intact, the constraint must not clear margins it has no opinion about.
    DesignIR vertical = ir;
    vertical.root.children[0].layout.margin_top = 9.0f;
    auto vroot = build_native_view_tree(vertical, {}, {});
    require(vroot != nullptr);
    auto* vview = vroot->child_at(0);
    require(vview != nullptr);
    CHECK(vview->flex().margin_top == Approx(9.0f));
    CHECK(vview->flex().dim_margin_top.unit != DimensionUnit::auto_);
}

// Pixel comparison remains the acceptance test for these patterns, but the
// pre-push coverage configuration intentionally uses the portable recording
// canvas rather than Skia. Exercise the same shared View paint contract here:
// CSS list values keep their declared image index through `none`, px tile
// stops normalize against the tile, and a captured paint rect adjusts only the
// element's own outer paint geometry.
FRAMEWORK_TEST(native_background_layers_retain_css_list_pairing_in_portable_paint) {
    View layered;
    layered.set_bounds({0.0f, 0.0f, 16.0f, 12.0f});
    layered.set_background_color(Color::rgba8(16, 20, 24, 255));
    layered.set_background_size("3px 4px, 8px 6px");
    layered.set_background_repeat("no-repeat, repeat");
    layered.set_background_position("1px 2px, 2px 1px");
    require(apply_css_background_gradient(
        layered,
        "none, linear-gradient(to right, #ff0000 1px, transparent 1px)"));

    vellum::canvas::RecordingCanvas layer_canvas;
    layered.paint_all(layer_canvas);

    int linear_shaders = 0;
    int tiled_fills = 0;
    bool saw_second_layer_origin = false;
    for (const auto& command : layer_canvas.commands()) {
        if (command.type == vellum::canvas::DrawCommand::Type::set_fill_gradient_linear)
            ++linear_shaders;
        if (command.type == vellum::canvas::DrawCommand::Type::fill_rect &&
            command.f[2] == 8.0f && command.f[3] == 6.0f) {
            ++tiled_fills;
            saw_second_layer_origin = saw_second_layer_origin ||
                (command.f[0] == -6.0f && command.f[1] == -5.0f);
        }
    }
    // The first declared image is `none`; the visible gradient must instead
    // pair with size/repeat/position entry 1 and fill its 8x6 repeated tile.
    CHECK(linear_shaders == 9);
    CHECK(tiled_fills == 9);
    CHECK(saw_second_layer_origin);

    View dots;
    dots.set_bounds({0.0f, 0.0f, 16.0f, 16.0f});
    dots.set_background_size("8px 8px");
    dots.set_background_repeat("repeat");
    require(apply_css_background_gradient(
        dots, "radial-gradient(circle, #ffffff 1px, transparent 1px)"));

    vellum::canvas::RecordingCanvas dot_canvas;
    dots.paint_all(dot_canvas);
    int radial_shaders = 0;
    for (const auto& command : dot_canvas.commands()) {
        if (command.type == vellum::canvas::DrawCommand::Type::set_fill_gradient_radial)
            ++radial_shaders;
    }
    // One shader per 8px tile proves radial px stops enter the shared tiled
    // gradient paint path rather than collapsing to an untiled solid fill.
    CHECK(radial_shaders == 4);

    View snapped;
    snapped.set_bounds({0.0f, 0.0f, 10.0f, 10.5f});
    snapped.set_background_color(Color::rgba8(0, 255, 0, 255));
    snapped.set_border(Color::rgba8(255, 0, 0, 255), 1.0f);
    snapped.set_overflow(View::Overflow::hidden);
    snapped.set_captured_box_paint_rect(0.0f, 0.0f, 10.0f, 11.0f, 2.0f);

    vellum::canvas::RecordingCanvas snap_canvas;
    snapped.paint_all(snap_canvas);
    bool saw_snapped_fill = false;
    bool saw_deferred_overflow = false;
    for (const auto& command : snap_canvas.commands()) {
        if (command.type == vellum::canvas::DrawCommand::Type::fill_rect &&
            command.f[2] == 10.0f && command.f[3] == 11.0f)
            saw_snapped_fill = true;
        if (command.type == vellum::canvas::DrawCommand::Type::clip_rect &&
            command.f[2] == 10.0f && command.f[3] == 10.5f)
            saw_deferred_overflow = true;
    }
    CHECK(saw_snapped_fill);
    CHECK(saw_deferred_overflow);

    View equal_size;
    equal_size.set_bounds({0.0f, 0.0f, 16.0f, 12.0f});
    equal_size.set_background_size("16px 12px");
    equal_size.set_background_repeat("repeat");
    equal_size.set_background_position("2px 0");
    require(apply_css_background_gradient(
        equal_size, "linear-gradient(to right, #ff0000, #0000ff)"));
    vellum::canvas::RecordingCanvas equal_canvas;
    equal_size.paint_all(equal_canvas);
    bool saw_equal_phase = false;
    for (const auto& command : equal_canvas.commands()) {
        if (command.type == vellum::canvas::DrawCommand::Type::fill_rect &&
            command.f[0] == 2.0f && command.f[1] == 0.0f &&
            command.f[2] == 16.0f && command.f[3] == 12.0f)
            saw_equal_phase = true;
    }
    CHECK(saw_equal_phase);

    View oversized;
    oversized.set_bounds({0.0f, 0.0f, 16.0f, 12.0f});
    oversized.set_background_size("24px 18px");
    oversized.set_background_repeat("repeat");
    oversized.set_background_position("2px 3px");
    require(apply_css_background_gradient(
        oversized, "linear-gradient(to right, #ff0000, #0000ff)"));
    vellum::canvas::RecordingCanvas oversized_canvas;
    oversized.paint_all(oversized_canvas);
    bool saw_oversized_phase = false;
    for (const auto& command : oversized_canvas.commands()) {
        if (command.type == vellum::canvas::DrawCommand::Type::fill_rect &&
            command.f[0] == 2.0f && command.f[1] == 3.0f &&
            command.f[2] == 24.0f && command.f[3] == 18.0f)
            saw_oversized_phase = true;
    }
    CHECK(saw_oversized_phase);

    const auto has_no_repeat_tile = [](std::string_view position,
                                       float wanted_x, float wanted_y) {
        View view;
        view.set_bounds({0.0f, 0.0f, 16.0f, 12.0f});
        view.set_background_size("8px 6px");
        view.set_background_repeat("no-repeat");
        view.set_background_position(std::string(position));
        require(apply_css_background_gradient(
            view, "linear-gradient(to right, #ff0000, #0000ff)"));
        vellum::canvas::RecordingCanvas canvas;
        view.paint_all(canvas);
        for (const auto& command : canvas.commands()) {
            if (command.type == vellum::canvas::DrawCommand::Type::fill_rect &&
                command.f[0] == wanted_x && command.f[1] == wanted_y &&
                command.f[2] == 8.0f && command.f[3] == 6.0f)
                return true;
        }
        return false;
    };
    CHECK(has_no_repeat_tile("right 2px bottom 3px", 6.0f, 3.0f));
    CHECK(has_no_repeat_tile("calc(100% - 2px) calc(100% - 3px)", 6.0f, 3.0f));
    CHECK(has_no_repeat_tile("calc(100% - 1px - 1px) calc(100% - 1px - 2px)",
                             6.0f, 3.0f));
    CHECK(has_no_repeat_tile("top", 4.0f, 0.0f));
    CHECK(has_no_repeat_tile("bottom right", 8.0f, 6.0f));
    CHECK(has_no_repeat_tile("left 10px center", 10.0f, 3.0f));
    CHECK(has_no_repeat_tile("center top 10px", 4.0f, 10.0f));
    // Two-value syntax is ordered x then y: a horizontal keyword followed by
    // a length sets the vertical axis. A vertical-first keyword + length is
    // not a valid two-value position.
    CHECK(has_no_repeat_tile("left 10px", 0.0f, 10.0f));
    CHECK(has_no_repeat_tile("right 10px", 8.0f, 10.0f));
    CHECK(has_no_repeat_tile("center left", 0.0f, 3.0f));
    CHECK(has_no_repeat_tile("top center", 4.0f, 0.0f));
    CHECK(has_no_repeat_tile("center right", 8.0f, 3.0f));
    CHECK(has_no_repeat_tile("bottom center", 4.0f, 6.0f));

    View unsupported;
    unsupported.set_bounds({0.0f, 0.0f, 16.0f, 12.0f});
    unsupported.set_background_size("4px 4px");
    require(apply_css_background_gradient(
        unsupported, "linear-gradient(to right, #ff0000, #0000ff)"));
    const auto shader_count = [&](View& view) {
        vellum::canvas::RecordingCanvas canvas;
        view.paint_all(canvas);
        int count = 0;
        for (const auto& command : canvas.commands())
            if (command.type == vellum::canvas::DrawCommand::Type::set_fill_gradient_linear)
                ++count;
        return count;
    };
    unsupported.set_background_repeat("no-repeat");
    unsupported.set_background_position("right 2px left 3px");
    CHECK(shader_count(unsupported) == 0);
    unsupported.set_background_position("calc(100%-2px) 0");
    CHECK(shader_count(unsupported) == 0);
    unsupported.set_background_position("calc(100% -2px) 0");
    CHECK(shader_count(unsupported) == 0);
    unsupported.set_background_position("top 20px");
    CHECK(shader_count(unsupported) == 0);
    unsupported.set_background_position("bottom 20px");
    CHECK(shader_count(unsupported) == 0);
    unsupported.set_background_position(". 0");
    CHECK(shader_count(unsupported) == 0);
    unsupported.set_background_position("1. 0");
    CHECK(shader_count(unsupported) == 0);
    unsupported.set_background_position(
        "999999999999999999999999999999999999999999999999px 0");
    CHECK(shader_count(unsupported) == 0);

    View overflow_size;
    overflow_size.set_bounds({0.0f, 0.0f, std::numeric_limits<float>::max(), 12.0f});
    overflow_size.set_background_size("1000% 6px");
    overflow_size.set_background_repeat("no-repeat");
    require(apply_css_background_gradient(
        overflow_size, "linear-gradient(to right, #ff0000, #0000ff)"));
    CHECK(shader_count(overflow_size) == 0);

    View overflow_position;
    overflow_position.set_bounds({0.0f, 0.0f, std::numeric_limits<float>::max(), 12.0f});
    overflow_position.set_background_size("1px 6px");
    overflow_position.set_background_repeat("no-repeat");
    overflow_position.set_background_position("1000% 0");
    require(apply_css_background_gradient(
        overflow_position, "linear-gradient(to right, #ff0000, #0000ff)"));
    CHECK(shader_count(overflow_position) == 0);
}

FRAMEWORK_TEST(captured_backing_preserves_png_row_orientation) {
    if (!raw_rgba_render_available())
        SKIP("Skia raw RGBA raster backend unavailable");

    // Two PNGs with distinct top and bottom rows, encoded independently of the renderer.
    constexpr uint8_t upright_png[] = {
        0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d,
        0x49, 0x48, 0x44, 0x52, 0x00, 0x00, 0x00, 0x02, 0x00, 0x00, 0x00, 0x02,
        0x08, 0x06, 0x00, 0x00, 0x00, 0x72, 0xb6, 0x0d, 0x24, 0x00, 0x00, 0x00,
        0x14, 0x49, 0x44, 0x41, 0x54, 0x78, 0x9c, 0x63, 0xf8, 0xcf, 0xc0, 0xf0,
        0x1f, 0x04, 0x99, 0x18, 0xc1, 0x34, 0x03, 0x03, 0x00, 0x3e, 0xed, 0x05,
        0xfe, 0x35, 0x7f, 0xc4, 0x06, 0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4e,
        0x44, 0xae, 0x42, 0x60, 0x82,
    };
    constexpr uint8_t inverted_png[] = {
        0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d,
        0x49, 0x48, 0x44, 0x52, 0x00, 0x00, 0x00, 0x02, 0x00, 0x00, 0x00, 0x02,
        0x08, 0x06, 0x00, 0x00, 0x00, 0x72, 0xb6, 0x0d, 0x24, 0x00, 0x00, 0x00,
        0x18, 0x49, 0x44, 0x41, 0x54, 0x78, 0x9c, 0x05, 0xc1, 0x01, 0x01, 0x00,
        0x00, 0x08, 0xc3, 0x20, 0x6e, 0xff, 0xce, 0x13, 0x50, 0xa5, 0xcb, 0x0c,
        0x0f, 0x47, 0xe6, 0x05, 0xff, 0x40, 0xce, 0xa3, 0x36, 0x00, 0x00, 0x00,
        0x00, 0x49, 0x45, 0x4e, 0x44, 0xae, 0x42, 0x60, 0x82,
    };
    const std::vector<uint8_t> upright{
        255, 0, 0, 255, 0, 255, 0, 255,
        0, 0, 255, 255, 255, 255, 0, 255,
    };
    auto inverted = upright;
    std::rotate(inverted.begin(), inverted.begin() + 8, inverted.end());
    const TempDir document("captured-backing");
    const auto render = [&](std::span<const uint8_t> png, const char* name) {
        const auto path = document.path / name;
        {
            std::ofstream stream(path, std::ios::binary);
            stream.write(reinterpret_cast<const char*>(png.data()), png.size());
            require(stream.good());
        }

        DesignIR ir;
        ir.root.type = "frame";
        ir.root.render_mode = NodeRenderMode::faithful_capture;
        ir.root.style.width = 2;
        ir.root.style.height = 2;
        ir.root.capture_asset_id = "reference:browser-static";
        ir.root.attributes["asset_ref"] = *ir.root.capture_asset_id;
        ir.root.attributes["asset_path"] = name;
        IRAssetRef asset;
        asset.asset_id = *ir.root.capture_asset_id;
        asset.original_uri = "pulp-capture:///browser-static.png";
        asset.local_path = name;
        asset.mime = "image/png";
        asset.content_hash = vellum::runtime::sha256_hex(std::string_view(
            reinterpret_cast<const char*>(png.data()), png.size()));
        asset.width = 2;
        asset.height = 2;
        ir.asset_manifest.assets.push_back(asset);

        auto root = build_native_view_tree(
            ir, ir.asset_manifest, {.asset_base_directory = document.path});
        require(root != nullptr);
        root->set_bounds({0, 0, 2, 2});
        uint32_t width = 0, height = 0;
        auto result = render_to_rgba(*root, 2, 2, 1.0f, &width, &height);
        require(width == 2);
        require(height == 2);
        return result;
    };
    CHECK(render(upright_png, "upright.png") == upright);
    CHECK(render(inverted_png, "inverted.png") == inverted);
}

FRAMEWORK_TEST(native_background_size_repeat_and_position_retain_browser_pixels) {
    if (!raw_rgba_render_available())
        SKIP("Skia raw RGBA raster backend unavailable");

    struct Frame {
        std::vector<uint8_t> rgba;
        uint32_t width = 0, height = 0;
        const uint8_t* at(uint32_t x, uint32_t y) const {
            return &rgba[(static_cast<size_t>(y) * width + x) * 4];
        }
        bool red(uint32_t x, uint32_t y) const {
            const auto* p = at(x, y);
            return p[0] > 200 && p[2] < 50;
        }
        bool blue(uint32_t x, uint32_t y) const {
            const auto* p = at(x, y);
            return p[2] > 200 && p[0] < 50;
        }
        bool green(uint32_t x, uint32_t y) const {
            const auto* p = at(x, y);
            return p[1] > 200 && p[0] < 50 && p[2] < 50;
        }
    };
    const auto render = [](std::string_view size, std::string_view repeat,
                           std::string_view position) -> Frame {
        View view;
        view.set_bounds({0.0f, 0.0f, 16.0f, 12.0f});
        view.set_background_color(Color::rgba8(0, 255, 0, 255));
        view.set_background_size(std::string(size));
        view.set_background_repeat(std::string(repeat));
        view.set_background_position(std::string(position));
        require(apply_css_background_gradient(
            view, "linear-gradient(to right, #ff0000 50%, #0000ff 50%)"));
        Frame frame;
        frame.rgba = render_to_rgba(view, 16, 12, 1.0f,
                                    &frame.width, &frame.height);
        require(!frame.rgba.empty());
        require(frame.width == 16);
        require(frame.height == 12);
        return frame;
    };

    const Frame equal = render("16px 12px", "repeat", "2px 0");
    CHECK(equal.blue(0, 6));
    CHECK(equal.red(3, 6));

    const Frame oversized = render("24px 18px", "repeat", "2px 3px");
    CHECK(oversized.blue(0, 6));
    CHECK(oversized.red(3, 6));

    const Frame edge = render("8px 6px", "no-repeat", "right 2px bottom 3px");
    const Frame calc = render("8px 6px", "no-repeat",
                              "calc(100% - 2px) calc(100% - 3px)");
    CHECK(edge.rgba == calc.rgba);
    CHECK(edge.green(0, 0));
    CHECK(edge.red(7, 4));

    // Level-3 edge/offset permutations must match their two-component
    // equivalents, not be rejected and disappear at the paint boundary.
    CHECK(render("8px 6px", "no-repeat", "left 2px center").rgba ==
          render("8px 6px", "no-repeat", "2px center").rgba);
    CHECK(render("8px 6px", "no-repeat", "center top 2px").rgba ==
          render("8px 6px", "no-repeat", "center 2px").rgba);
    // In two-value syntax a horizontal keyword is x and the length is y.
    CHECK(render("8px 6px", "no-repeat", "left 2px").rgba ==
          render("8px 6px", "no-repeat", "0 2px").rgba);
    CHECK(render("8px 6px", "no-repeat", "right 2px").rgba ==
          render("8px 6px", "no-repeat", "100% 2px").rgba);
    // Reversed pairs involving `center` are valid two-keyword forms and
    // resolve by axis, not textual order.
    CHECK(render("8px 6px", "no-repeat", "center left").rgba ==
          render("8px 6px", "no-repeat", "left center").rgba);
    CHECK(render("8px 6px", "no-repeat", "top center").rgba ==
          render("8px 6px", "no-repeat", "center top").rgba);
    CHECK(render("8px 6px", "no-repeat", "center right").rgba ==
          render("8px 6px", "no-repeat", "right center").rgba);
    CHECK(render("8px 6px", "no-repeat", "bottom center").rgba ==
          render("8px 6px", "no-repeat", "center bottom").rgba);
    // Leading decimal fractions are valid CSS numbers; their canonical forms
    // must paint identically through the real Skia raster path.
    CHECK(render("8px 6px", "no-repeat", ".5px 0").rgba ==
          render("8px 6px", "no-repeat", "0.5px 0").rgba);
    CHECK(render("8px 6px", "no-repeat", ".5% 0").rgba ==
          render("8px 6px", "no-repeat", "0.5% 0").rgba);
    // Invalid vertical-first keyword + length fails closed rather than using
    // a guessed axis ordering.
    const Frame invalid_vertical_first = render("8px 6px", "no-repeat", "top 2px");
    CHECK(invalid_vertical_first.green(0, 0));
    CHECK(invalid_vertical_first.green(15, 11));

    const Frame repeat_x = render("4px 6px", "repeat-x", "0 0");
    CHECK(repeat_x.red(1, 2));
    CHECK(repeat_x.red(5, 2));
    CHECK(repeat_x.green(1, 8));
    const Frame repeat_y = render("4px 6px", "repeat-y", "0 0");
    CHECK(repeat_y.red(1, 2));
    CHECK(repeat_y.green(5, 2));
    CHECK(repeat_y.red(1, 8));
}

FRAMEWORK_TEST(a_captured_antialiased_text_node_materializes_as_an_antialiased_label) {
    DesignIR ir;
    ir.root.type = "frame";
    ir.root.style.width = 240.0f;
    ir.root.style.height = 60.0f;
    for (const char* text : {"Antialiased", "Default"}) {
        IRNode node;
        node.type = "text";
        node.text_content = text;
        node.style.font_size = 15.0f;
        node.style.width = 120.0f;
        node.style.height = 20.0f;
        if (std::string_view(text) == "Antialiased")
            node.attributes["font_smoothing"] = "antialiased";
        ir.root.children.push_back(node);
    }
    auto root = build_native_view_tree(ir, ir.asset_manifest);
    require(root);
    const auto find = [&](const std::string& text) -> Label* {
        const auto walk = [&](auto&& self, View& view) -> Label* {
            if (auto* label = dynamic_cast<Label*>(&view); label && label->text() == text)
                return label;
            for (std::size_t i = 0; i < view.child_count(); ++i)
                if (auto* child = view.child_at(i))
                    if (auto* found = self(self, *child))
                        return found;
            return nullptr;
        };
        return walk(walk, *root);
    };
    auto* smooth = find("Antialiased");
    auto* plain = find("Default");
    require(smooth != nullptr);
    require(plain != nullptr);
    CHECK(smooth->font_smoothing() == vellum::canvas::FontSmoothing::antialiased);
    CHECK(plain->font_smoothing() == vellum::canvas::FontSmoothing::auto_smoothing);
    CHECK(design_ir_text_raster_policy(ir) == vellum::canvas::TextRasterPolicy::chromium);
}

// Generated JS and the bridge's registerFont carry each captured @font-face
// rule's declared weight range to the text renderer.
namespace {

DesignIR ir_with_face(std::string family, std::string path, int weight, int weight_max) {
    DesignIR ir;
    ir.root.type = "frame";
    ir.root.stable_anchor_id = "root";
    ir.root.style.width = 100.0f;
    ir.root.style.height = 40.0f;
    IRFontAsset face;
    face.family = std::move(family);
    face.resolved_path = std::move(path);
    face.weight = weight;
    face.weight_max = weight_max;
    ir.font_family_assets.push_back(face);
    return ir;
}

} // namespace


FRAMEWORK_TEST(generated_js_registers_a_captured_face_with_its_declared_weight_range) {
    // An absolute path on this platform: without a drive, Windows reads one as
    // relative to the current drive, and codegen emits no call for it.
#ifdef _WIN32
    const std::string face = "C:/fonts/Jost.ttf";
#else
    const std::string face = "/fonts/Jost.ttf";
#endif
    const std::string call = "typeof registerFont === 'function') registerFont('Probe', '" + face;
    CodeGenOptions opts;
    opts.mode = CodeGenMode::bridge_native_js;
    const auto range = generate_pulp_js(ir_with_face("Probe", face, 400, 700), opts);
    CHECK(range.find(call + "', 400, 700);") != std::string::npos);
    const auto single = generate_pulp_js(ir_with_face("Probe", face, 400, 0), opts);
    CHECK(single.find(call + "', 400, 400);") != std::string::npos);
}


// Every file a design names at materialize time is read through the contained
// reader: a path outside the document directory, an outward symlink and a
// dangling outward symlink load nothing, and a file inside still loads.
namespace {

struct ContainmentFixture {
    TempDir tmp{"materializer-containment"};
    fs::path design = tmp.path / "design";
    fs::path outside = tmp.path / "outside.bin";

    ContainmentFixture() {
        fs::create_directories(design);
        std::ofstream(outside, std::ios::binary) << "outside-secret-bytes";
        fs::create_symlink(outside, design / "link.bin");
        fs::create_symlink(tmp.path / "absent.bin", design / "dangling.bin");
    }

    // Paths a design may not read, each spelled as the design would name it.
    std::vector<std::string> refused() const {
        return {"../outside.bin", outside.string(), "link.bin", "dangling.bin"};
    }
};

std::string file_bytes(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    std::ostringstream bytes;
    bytes << in.rdbuf();
    return bytes.str();
}

Knob* materialized_knob(std::unique_ptr<View>& root, const IRNode& knob,
                        const fs::path& base) {
    DesignIR ir;
    ir.root.type = "frame";
    ir.root.stable_anchor_id = "root";
    ir.root.style.width = 100.0f;
    ir.root.style.height = 100.0f;
    ir.root.children.push_back(knob);
    NativeMaterializeOptions options;
    options.asset_base_directory = base;
    root = build_native_view_tree(ir, {}, options);
    require(root != nullptr && root->child_count() == 1);
    return dynamic_cast<Knob*>(root->child_at(0));
}

IRNode captured_knob(const std::string& asset_path) {
    IRNode knob;
    knob.type = "frame";
    knob.stable_anchor_id = "knob";
    knob.audio_widget = AudioWidgetType::knob;
    knob.style.width = 30.0f;
    knob.style.height = 30.0f;
    knob.attributes["asset_path"] = asset_path;
    knob.attributes["png_natural_w"] = "60";
    knob.attributes["png_natural_h"] = "60";
    return knob;
}

bool knob_holds_bytes(Knob* knob, const std::string& bytes) {
    if (knob == nullptr || !knob->sprite_strip() || !knob->sprite_strip()->loaded())
        return false;
    const auto& strip = *knob->sprite_strip();
    return strip.source() == SpriteStrip::Source::encoded_image && strip.path().empty() &&
           std::string(reinterpret_cast<const char*>(strip.data()), strip.data_size()) == bytes;
}

} // namespace

FRAMEWORK_TEST(captured_knob_art_outside_the_design_is_never_read) {
    ContainmentFixture fixture;
    for (const auto& path : fixture.refused()) {
        std::unique_ptr<View> root;
        auto* knob = materialized_knob(root, captured_knob(path), fixture.design);
        require(knob != nullptr);
        CHECK(!knob->sprite_strip());
    }
}

FRAMEWORK_TEST(captured_knob_art_inside_the_design_loads_as_bytes_read_once) {
    ContainmentFixture fixture;
    const auto disc = write_asset_file(fixture.design / "art" / "disc.png");
    for (const auto& path : {std::string("art/disc.png"), disc.string()}) {
        std::unique_ptr<View> root;
        auto* knob = materialized_knob(root, captured_knob(path), fixture.design);
        CHECK(knob_holds_bytes(knob, file_bytes(disc)));
    }
}

#ifdef _WIN32
// `C:art\disc.png` depends on that drive's current directory. Appended to the
// design's directory it would name a real file, so only the refusal keeps it out.
FRAMEWORK_TEST(captured_knob_art_named_relative_to_a_drive_is_never_read) {
    ContainmentFixture fixture;
    const auto disc = write_asset_file(fixture.design / "art" / "disc.png");
    std::unique_ptr<View> root;
    auto* knob = materialized_knob(
        root, captured_knob(disc.root_name().string() + "art\\disc.png"), fixture.design);
    require(knob != nullptr);
    CHECK(!knob->sprite_strip());
}

// A directory junction needs no privilege to create, and `is_symlink()` does not
// count it as a link.
FRAMEWORK_TEST(captured_knob_art_through_a_directory_junction_stays_inside_the_design) {
    ContainmentFixture fixture;
    const auto disc = write_asset_file(fixture.design / "art" / "disc.png");
    const auto elsewhere = fixture.tmp.path / "elsewhere";
    write_asset_file(elsewhere / "disc.png");
    const auto run = [](const std::string& command, const fs::path& link) {
        require(std::system((command + " > nul").c_str()) == 0);
        require(fs::symlink_status(link).type() == fs::file_type::junction);
    };
    const auto junction = [&](const fs::path& link, const fs::path& target) {
        run("mklink /J \"" + link.string() + "\" \"" + target.string() + "\"", link);
    };
    junction(fixture.design / "alias", fixture.design / "art");
    // PowerShell stores only the kernel's form of the target, `\??\C:\...`.
    const auto bare = fixture.design / "bare";
    run("powershell -NoProfile -Command New-Item -ItemType Junction -Path '" + bare.string() +
            "' -Target '" + (fixture.design / "art").string() + "'", bare);
    junction(fixture.design / "out", elsewhere);
    junction(fixture.design / "first", fixture.design / "second" / "third");
    fs::create_directories(fixture.design / "second" / "third");
    junction(fixture.design / "second" / "third" / "out", elsewhere);
    const auto opened = fixture.tmp.path / "opened";
    junction(opened, fixture.design);

    const auto loads = [&](const std::string& path, const fs::path& base) {
        std::unique_ptr<View> root;
        return knob_holds_bytes(materialized_knob(root, captured_knob(path), base),
                                file_bytes(disc));
    };
    // Each is named relative to the design and by its absolute path.
    for (const fs::path leads_out : {"out/disc.png", "first/out/disc.png"}) {
        CHECK(!loads(leads_out.string(), fixture.design));
        CHECK(!loads((fixture.design / leads_out).string(), fixture.design));
    }
    // A junction that stays inside still works, and so does a design that is
    // itself opened through one.
    CHECK(loads("alias/disc.png", fixture.design));
    // PowerShell stores long names, while the temporary directory may be spelled
    // with short ones (RUNNER~1), so the design is opened by its long name.
    CHECK(loads("bare/disc.png", fs::canonical(fixture.design)));
    CHECK(loads((fixture.design / "alias" / "disc.png").string(), fixture.design));
    CHECK(loads("art/disc.png", opened));
    CHECK(!loads("out/disc.png", opened));
}
#endif

#ifndef _WIN32  // drives the cache location through HOME via setenv
FRAMEWORK_TEST(captured_knob_art_in_the_host_cache_loads_only_under_its_digest) {
    ContainmentFixture fixture;
    // The default cache lives under HOME, so a temporary HOME keeps the test
    // file out of the real one unless the host names another cache.
    const char* prior_home = std::getenv("HOME");
    const std::optional<std::string> saved =
        prior_home ? std::optional<std::string>(prior_home) : std::nullopt;
    fs::create_directories(fixture.tmp.path / "home");
    ::setenv("HOME", (fixture.tmp.path / "home").c_str(), 1);
    const auto cache = effective_asset_cache_directory();
    const auto disc = write_asset_file(cache / "knobclean_containment_probe.png");
    const auto bytes = file_bytes(disc);
    const auto digest = vellum::runtime::sha256_hex(std::string_view(bytes));

    auto with_digest = [&](std::optional<std::string> sha) {
        auto node = captured_knob(disc.string());
        if (sha) node.attributes["asset_sha256"] = *sha;
        std::unique_ptr<View> root;
        return knob_holds_bytes(materialized_knob(root, node, fixture.design), bytes);
    };
    const bool declared = with_digest(digest);
    const bool undeclared = with_digest(std::nullopt);
    const bool wrong = with_digest(std::string(64, 'a'));

    std::error_code ec;
    fs::remove(disc, ec);
    if (saved) ::setenv("HOME", saved->c_str(), 1);
    else ::unsetenv("HOME");
    CHECK(declared);
    CHECK(!undeclared);
    CHECK(!wrong);
}
#endif  // _WIN32

namespace {

Fader* materialized_fader(std::unique_ptr<View>& root, const std::string& body,
                          const std::string& indicator, const fs::path& base) {
    DesignIR ir;
    ir.root.type = "frame";
    ir.root.stable_anchor_id = "root";
    ir.root.style.width = 100.0f;
    ir.root.style.height = 200.0f;
    IRNode fader;
    fader.type = "frame";
    fader.stable_anchor_id = "fader";
    fader.audio_widget = AudioWidgetType::fader;
    fader.style.width = 30.0f;
    fader.style.height = 160.0f;
    fader.attributes["fader_body_asset_path"] = body;
    fader.attributes["fader_indicator_asset_path"] = indicator;
    fader.attributes["fader_body_natural_w"] = "30";
    fader.attributes["fader_body_natural_h"] = "160";
    fader.attributes["fader_indicator_natural_w"] = "30";
    fader.attributes["fader_indicator_natural_h"] = "12";
    ir.root.children.push_back(std::move(fader));
    NativeMaterializeOptions options;
    options.asset_base_directory = base;
    root = build_native_view_tree(ir, {}, options);
    require(root != nullptr && root->child_count() == 1);
    return dynamic_cast<Fader*>(root->child_at(0));
}

} // namespace

FRAMEWORK_TEST(captured_fader_art_outside_the_design_is_never_read) {
    ContainmentFixture fixture;
    write_asset_file(fixture.design / "body.png");
    write_asset_file(fixture.design / "cap.png");
    // The refused piece is dropped; the other piece stands alone and loads.
    for (const auto& path : fixture.refused()) {
        std::unique_ptr<View> body_root;
        auto* body_refused = materialized_fader(body_root, path, "cap.png", fixture.design);
        require(body_refused != nullptr);
        CHECK(!body_refused->has_captured_body_art());
        CHECK(body_refused->has_captured_indicator_art());
        std::unique_ptr<View> indicator_root;
        auto* indicator_refused =
            materialized_fader(indicator_root, "body.png", path, fixture.design);
        require(indicator_refused != nullptr);
        CHECK(indicator_refused->has_captured_body_art());
        CHECK(!indicator_refused->has_captured_indicator_art());
    }
}

FRAMEWORK_TEST(captured_fader_art_inside_the_design_still_loads) {
    ContainmentFixture fixture;
    write_asset_file(fixture.design / "body.png");
    write_asset_file(fixture.design / "cap.png");
    std::unique_ptr<View> root;
    auto* fader = materialized_fader(root, "body.png", "cap.png", fixture.design);
    require(fader != nullptr);
    CHECK(fader->has_captured_body_art());
    CHECK(fader->has_captured_indicator_art());
}

namespace {

// The draw_image commands a paint recorded with `bytes` as their image and a
// source rect. RecordingCanvas records a byte-backed draw's encoded bytes as
// its text and a file-backed draw's path, so the text names the branch taken.
int recorded_byte_draws(const vellum::canvas::RecordingCanvas& canvas, const std::string& bytes) {
    int count = 0;
    for (const auto& command : canvas.commands())
        if (command.type == vellum::canvas::DrawCommand::Type::draw_image &&
            command.text == bytes && command.floats.size() == 4)
            ++count;
    return count;
}

} // namespace

FRAMEWORK_TEST(captured_knob_art_paints_from_the_bytes_it_read) {
    ContainmentFixture fixture;
    fs::create_directories(fixture.design / "art");
    std::ofstream(fixture.design / "art" / "disc.png", std::ios::binary) << "knob-disc-bytes";
    std::unique_ptr<View> root;
    auto* knob = materialized_knob(root, captured_knob("art/disc.png"), fixture.design);
    require(knob != nullptr);
    knob->set_bounds({0.0f, 0.0f, 30.0f, 30.0f});
    vellum::canvas::RecordingCanvas canvas;
    knob->paint(canvas);
    CHECK(recorded_byte_draws(canvas, "knob-disc-bytes") == 1);
}

FRAMEWORK_TEST(captured_fader_art_paints_from_the_bytes_it_read) {
    ContainmentFixture fixture;
    std::ofstream(fixture.design / "body.png", std::ios::binary) << "fader-body-bytes";
    std::ofstream(fixture.design / "cap.png", std::ios::binary) << "fader-cap-bytes";
    std::unique_ptr<View> root;
    auto* fader = materialized_fader(root, "body.png", "cap.png", fixture.design);
    require(fader != nullptr);
    fader->set_bounds({0.0f, 0.0f, 30.0f, 160.0f});
    vellum::canvas::RecordingCanvas canvas;
    fader->paint(canvas);
    CHECK(recorded_byte_draws(canvas, "fader-body-bytes") == 1);
    CHECK(recorded_byte_draws(canvas, "fader-cap-bytes") == 1);
}

namespace {

std::vector<ImportDiagnostic> materialize_with_font(const std::string& path, const fs::path& base) {
    DesignIR ir;
    ir.root.type = "text";
    ir.root.stable_anchor_id = "root";
    ir.root.text_content = "Probe";
    ir.root.style.width = 100.0f;
    ir.root.style.height = 40.0f;
    ir.root.style.font_family = "Containment Probe";
    IRFontAsset face;
    face.family = "Containment Probe";
    face.asset_id = "probe-font";
    face.resolved_path = path;
    face.weight = 400;
    ir.font_family_assets.push_back(face);
    std::vector<ImportDiagnostic> diagnostics;
    NativeMaterializeOptions options;
    options.asset_base_directory = base;
    options.diagnostics_out = &diagnostics;
    auto root = build_native_view_tree(ir, {}, options);
    require(root != nullptr);
    return diagnostics;
}

} // namespace

FRAMEWORK_TEST(a_shipped_font_outside_the_design_is_never_read) {
    ContainmentFixture fixture;
    fs::copy_file(VELLUM_TEST_FONT_PATH, fixture.outside, fs::copy_options::overwrite_existing);
    for (const auto& path : fixture.refused())
        CHECK(diagnostics_contain(materialize_with_font(path, fixture.design),
                                  "font-asset-unavailable"));
}

FRAMEWORK_TEST(a_shipped_font_inside_the_design_still_registers) {
    ContainmentFixture fixture;
    fs::create_directories(fixture.design / "fonts");
    fs::copy_file(VELLUM_TEST_FONT_PATH, fixture.design / "fonts" / "probe.ttf");
    CHECK(!diagnostics_contain(materialize_with_font("fonts/probe.ttf", fixture.design),
                               "font-asset-unavailable"));
}

FRAMEWORK_TEST(a_hard_linked_shipped_font_registers_with_a_warning) {
    ContainmentFixture fixture;
    fs::create_directories(fixture.design / "fonts");
    fs::copy_file(VELLUM_TEST_FONT_PATH, fixture.outside, fs::copy_options::overwrite_existing);
    fs::create_hard_link(fixture.outside, fixture.design / "fonts" / "linked.ttf");
    fs::copy_file(VELLUM_TEST_FONT_PATH, fixture.design / "fonts" / "single.ttf");
    const auto linked = materialize_with_font("fonts/linked.ttf", fixture.design);
    CHECK(diagnostics_contain(linked, "asset-hard-linked"));
    CHECK(!diagnostics_contain(linked, "font-asset-unavailable"));
    const auto single = materialize_with_font("fonts/single.ttf", fixture.design);
    CHECK(!diagnostics_contain(single, "asset-hard-linked"));
    CHECK(!diagnostics_contain(single, "font-asset-unavailable"));
}

namespace {

ImageView* materialized_image(std::unique_ptr<View>& root, const std::string& local_path,
                              const fs::path& base,
                              std::vector<ImportDiagnostic>* diagnostics = nullptr) {
    DesignIR ir;
    ir.root.type = "image";
    ir.root.stable_anchor_id = "logo";
    ir.root.attributes["srcAssetId"] = "asset-logo";
    ir.root.style.width = 64.0f;
    ir.root.style.height = 32.0f;
    IRAssetRef asset;
    asset.asset_id = "asset-logo";
    asset.original_uri = "logo.png";
    asset.local_path = local_path;
    asset.mime = "image/png";
    ir.asset_manifest.assets.push_back(asset);
    NativeMaterializeOptions options;
    options.asset_base_directory = base;
    options.diagnostics_out = diagnostics;
    root = build_native_view_tree(ir, {}, options);
    require(root != nullptr);
    return dynamic_cast<ImageView*>(root.get());
}

} // namespace

FRAMEWORK_TEST(an_image_asset_outside_the_design_is_never_read) {
    ContainmentFixture fixture;
    for (const auto& path : fixture.refused()) {
        std::unique_ptr<View> root;
        CHECK(materialized_image(root, path, fixture.design) == nullptr);
    }
}

FRAMEWORK_TEST(an_image_asset_inside_the_design_names_the_file_it_read) {
    ContainmentFixture fixture;
    const auto logo = write_asset_file(fixture.design / "art" / "logo.png");
    std::unique_ptr<View> root;
    auto* image = materialized_image(root, "art/logo.png", fixture.design);
    require(image != nullptr);
    CHECK(image->image_source() == "file://" + logo.lexically_normal().generic_string());
}

FRAMEWORK_TEST(a_hard_linked_image_asset_loads_with_a_warning) {
    ContainmentFixture fixture;
    write_asset_file(fixture.design / "art" / "logo.png");
    const auto outside = write_asset_file(fixture.tmp.path / "elsewhere" / "logo.png");
    fs::create_hard_link(outside, fixture.design / "art" / "linked.png");
    for (const auto& [name, warned] : {std::pair{std::string("art/linked.png"), true},
                                       std::pair{std::string("art/logo.png"), false}}) {
        std::vector<ImportDiagnostic> diagnostics;
        std::unique_ptr<View> root;
        CHECK(materialized_image(root, name, fixture.design, &diagnostics) != nullptr);
        CHECK(diagnostics_contain(diagnostics, "asset-hard-linked") == warned);
    }
}

FRAMEWORK_TEST(captured_knob_art_loads_from_a_relative_design_directory) {
    ContainmentFixture fixture;
    fs::create_directories(fixture.design / "art");
    std::ofstream(fixture.design / "art" / "disc.png", std::ios::binary) << "relative-disc";
    const materializer_test::ScopedCurrentPath cwd(fixture.tmp.path);
    std::unique_ptr<View> root;
    auto* knob = materialized_knob(root, captured_knob("art/disc.png"), "design");
    CHECK(knob_holds_bytes(knob, "relative-disc"));
}

FRAMEWORK_TEST(captured_knob_art_through_an_in_design_symlink_still_loads) {
    ContainmentFixture fixture;
    fs::create_directories(fixture.design / "art");
    std::ofstream(fixture.design / "art" / "disc.png", std::ios::binary) << "linked-disc";
    fs::create_symlink(fixture.design / "art" / "disc.png", fixture.design / "disc-link.png");
    std::unique_ptr<View> root;
    auto* knob = materialized_knob(root, captured_knob("disc-link.png"), fixture.design);
    CHECK(knob_holds_bytes(knob, "linked-disc"));
}

#ifndef _WIN32  // mkfifo and setenv have no Windows equivalent
FRAMEWORK_TEST(captured_knob_art_at_a_fifo_or_directory_leaf_loads_nothing) {
    ContainmentFixture fixture;
    fs::create_directories(fixture.design / "folder.png");
    require(::mkfifo((fixture.design / "pipe.png").c_str(), 0600) == 0);
    for (const char* leaf : {"pipe.png", "folder.png"}) {
        std::unique_ptr<View> root;
        auto* knob = materialized_knob(root, captured_knob(leaf), fixture.design);
        require(knob != nullptr);
        CHECK(!knob->sprite_strip());
    }
}

FRAMEWORK_TEST(cleaned_knob_art_with_no_recorded_digest_is_reported) {
    ContainmentFixture fixture;
    const char* prior_home = std::getenv("HOME");
    const std::optional<std::string> saved =
        prior_home ? std::optional<std::string>(prior_home) : std::nullopt;
    fs::create_directories(fixture.tmp.path / "home");
    ::setenv("HOME", (fixture.tmp.path / "home").c_str(), 1);
    const auto cache = effective_asset_cache_directory();
    const auto disc = write_asset_file(cache / "knobclean_digest_probe.png");
    const auto digest = vellum::runtime::sha256_hex(std::string_view(file_bytes(disc)));

    auto diagnostics_for = [&](std::optional<std::string> sha) {
        auto node = captured_knob(disc.string());
        if (sha) node.attributes["asset_sha256"] = *sha;
        DesignIR ir;
        ir.root.type = "frame";
        ir.root.stable_anchor_id = "root";
        ir.root.children.push_back(node);
        std::vector<ImportDiagnostic> diagnostics;
        NativeMaterializeOptions options;
        options.asset_base_directory = fixture.design;
        options.diagnostics_out = &diagnostics;
        auto root = build_native_view_tree(ir, {}, options);
        require(root != nullptr);
        return diagnostics;
    };
    const auto undeclared = diagnostics_for(std::nullopt);
    const auto declared = diagnostics_for(digest);

    std::error_code ec;
    fs::remove(disc, ec);
    if (saved) ::setenv("HOME", saved->c_str(), 1);
    else ::unsetenv("HOME");
    CHECK(diagnostics_contain(undeclared, "captured-art-digest-missing"));
    CHECK(!diagnostics_contain(declared, "captured-art-digest-missing"));
}
#endif  // _WIN32

FRAMEWORK_TEST(a_shipped_font_over_the_size_limit_is_refused_as_too_large) {
    ContainmentFixture fixture;
    const auto font = fixture.design / "fonts" / "huge.ttf";
    fs::create_directories(font.parent_path());
    {
        std::ofstream out(font, std::ios::binary);
        out.write("\0\1\0\0", 4);
    }
    fs::resize_file(font, std::uintmax_t{33} * 1024 * 1024);
    const auto diagnostics = materialize_with_font("fonts/huge.ttf", fixture.design);
    bool too_large = false;
    for (const auto& d : diagnostics)
        too_large = too_large || (d.code == "font-asset-unavailable" &&
                                  d.message.find("larger than the 32 MB") != std::string::npos);
    CHECK(too_large);
}

int main() { return framework_test::run_all(); }
