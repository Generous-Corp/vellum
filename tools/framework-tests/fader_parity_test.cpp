// Fader geometry and captured-art parity: the thumb, the captured indicator and
// the modulation marker travel the content box (border plus padding) a browser
// range thumb travels, and a persisted fader that carries only manifest asset
// identities still materializes its captured art.

#include "native_materializer_support.hpp"

#include <vellum/view/design_ir_io.hpp>
#include <vellum/view/sprite_strip.hpp>

#include <climits>
#include <tuple>

namespace {

using vellum::canvas::DrawCommand;
using vellum::canvas::RecordingCanvas;

std::vector<DrawCommand> commands_of(const RecordingCanvas& canvas, DrawCommand::Type type) {
    std::vector<DrawCommand> out;
    for (const auto& command : canvas.commands())
        if (command.type == type)
            out.push_back(command);
    return out;
}

std::shared_ptr<SpriteStrip> strip(const fs::path& path, int w, int h) {
    auto s = std::make_shared<SpriteStrip>();
    s->load_from_file(path.string(), w, h, 1, SpriteStrip::Orientation::vertical);
    return s;
}

Fader* find_fader(View* view) {
    if (view == nullptr)
        return nullptr;
    if (auto* fader = dynamic_cast<Fader*>(view))
        return fader;
    for (std::size_t i = 0; i < view->child_count(); ++i)
        if (auto* found = find_fader(view->child_at(i)))
            return found;
    return nullptr;
}

} // namespace

FRAMEWORK_TEST(a_stock_rectangle_thumb_travels_inside_the_border) {
    Fader fader;
    fader.set_orientation(Fader::Orientation::horizontal);
    fader.set_bounds({0.0f, 0.0f, 100.0f, 40.0f});
    fader.set_thumb_shape(Fader::ThumbShape::rectangle);
    fader.set_thumb_size(10.0f, 20.0f);
    fader.set_border_width(4.0f);
    fader.flex().padding = 0.0f;

    auto thumb_left = [&](float value) {
        fader.set_value(value);
        RecordingCanvas canvas;
        fader.paint(canvas);
        const auto rects = commands_of(canvas, DrawCommand::Type::fill_rounded_rect);
        require(!rects.empty());
        return rects.back().f[0];
    };
    // The content box runs 4..96, so a 10px thumb's left edge spans 4..86.
    CHECK(thumb_left(0.0f) == Approx(4.0f));
    CHECK(thumb_left(1.0f) == Approx(86.0f));
    CHECK(thumb_left(0.5f) == Approx(45.0f));
}

FRAMEWORK_TEST(a_captured_indicator_travels_the_padded_content_box_and_keeps_its_crop_box_cross) {
    materializer_test::TempDir temp("fader-indicator");
    const auto body = materializer_test::write_asset_file(temp.path / "body.png");
    const auto indicator = materializer_test::write_asset_file(temp.path / "ind.png");

    Fader fader;
    fader.set_orientation(Fader::Orientation::horizontal);
    fader.set_bounds({0.0f, 0.0f, 100.0f, 40.0f});
    fader.set_border_width(4.0f);
    fader.flex().padding = 0.0f;
    fader.flex().padding_left = 6.0f;
    fader.flex().padding_right = 2.0f;
    fader.set_captured_art(strip(body, 100, 40), strip(indicator, 10, 16), 0.25f, 0.0f, 0.0f,
                           100.0f, 40.0f, false);
    require(fader.has_captured_indicator_art());

    auto origin = [&](float value) {
        fader.set_value(value);
        RecordingCanvas canvas;
        fader.paint(canvas);
        const auto images = commands_of(canvas, DrawCommand::Type::draw_image);
        require(!images.empty());
        return std::pair{images.back().f[0], images.back().f[1]};
    };
    // The content box runs 10..94 (border 4 plus padding 6 and 2), so a 10px
    // indicator's left edge spans 10..84 along the value axis.
    CHECK(origin(0.0f).first == Approx(10.0f));
    CHECK(origin(1.0f).first == Approx(84.0f));
    // The captured cross fraction is relative to the full crop box: 0.25 of 40
    // is 10, so the 16px indicator's top edge is 2 whatever the border is.
    CHECK(origin(0.5f).second == Approx(2.0f));
}

FRAMEWORK_TEST(the_modulation_marker_follows_the_content_box_on_both_axes) {
    Fader fader;
    fader.set_orientation(Fader::Orientation::horizontal);
    fader.set_bounds({0.0f, 0.0f, 100.0f, 40.0f});
    fader.set_border_width(4.0f);
    fader.flex().padding = 0.0f;
    fader.flex().padding_top = 6.0f;
    fader.flex().padding_bottom = 2.0f;
    fader.set_modulated_value(0.3f);

    auto marker = [&](float value) {
        fader.set_value(value);
        RecordingCanvas canvas;
        fader.paint(canvas);
        const auto lines = commands_of(canvas, DrawCommand::Type::stroke_line);
        require(!lines.empty());
        return lines.back();
    };
    // Along the value axis the base travels the border-inset box 4..96.
    CHECK(marker(0.0f).f[0] == Approx(4.0f));
    CHECK(marker(1.0f).f[0] == Approx(96.0f));
    // Across it, the tick centers in the content box 10..34 (center 22) and
    // spans at most 6 each side.
    const auto tick = marker(0.5f);
    CHECK(tick.f[1] == Approx(16.0f));
    CHECK(tick.f[3] == Approx(28.0f));
}

FRAMEWORK_TEST(persisted_split_fader_art_keeps_its_asset_identities) {
    materializer_test::TempDir temp("fader-persist");
    const auto indicator = materializer_test::write_asset_file(temp.path / "fader-indicator.png");
    DesignIR ir;
    ir.root.type = "frame";
    IRNode fader;
    fader.type = "frame";
    fader.audio_widget = AudioWidgetType::fader;
    fader.attributes["fader_indicator_asset_path"] = indicator.string();
    fader.attributes["fader_indicator_natural_w"] = "18";
    fader.attributes["fader_indicator_natural_h"] = "10";
    ir.root.children.push_back(std::move(fader));

    DesignIrAssetOptions options;
    options.base_directory = temp.path;
    refresh_design_ir_asset_manifest(ir, options);
    CHECK(ir.asset_manifest.assets.size() == 1);
    CHECK(ir.root.children.front().attributes.count("fader_indicator_asset_pathAssetId") == 1);

    const auto reparsed = parse_design_ir_json(serialize_design_ir(ir));
    const auto& attrs = reparsed.root.children.front().attributes;
    CHECK(attrs.count("fader_indicator_asset_pathAssetId") == 1);
    CHECK(attrs.at("fader_indicator_natural_w") == "18");
}

FRAMEWORK_TEST(generated_code_resolves_fader_art_from_manifest_identities) {
    DesignIR ir;
    ir.root.type = "frame";
    for (const auto& [id, path, w, h] :
         std::vector<std::tuple<const char*, const char*, int, int>>{
             {"body-1", "/art/body.png", 40, 120}, {"ind-1", "/art/ind.png", 18, 10}}) {
        IRAssetRef asset;
        asset.asset_id = id;
        asset.local_path = path;
        asset.width = w;
        asset.height = h;
        ir.asset_manifest.assets.push_back(asset);
    }
    IRNode fader;
    fader.type = "frame";
    fader.name = "level";
    fader.audio_widget = AudioWidgetType::fader;
    fader.attributes["fader_body_asset_pathAssetId"] = "body-1";
    fader.attributes["fader_indicator_asset_pathAssetId"] = "ind-1";
    ir.root.children.push_back(std::move(fader));

    for (const auto mode : {CodeGenMode::bridge_native_js, CodeGenMode::web_compat}) {
        CodeGenOptions codegen;
        codegen.mode = mode;
        codegen.use_silver_knobs = false;
        const std::string js = generate_pulp_js(ir, codegen);
        CHECK(js.find("setFaderCapturedArt(") != std::string::npos);
        CHECK(js.find("'file:///art/body.png', 40, 120, 'file:///art/ind.png', 18, 10") !=
              std::string::npos);
    }
}

FRAMEWORK_TEST(the_native_materializer_resolves_persisted_fader_art_identities) {
    materializer_test::TempDir temp("fader-identity");
    const auto body = materializer_test::write_asset_file(temp.path / "art" / "body.png");
    const auto indicator = materializer_test::write_asset_file(temp.path / "art" / "ind.png");

    DesignIR ir;
    ir.root.type = "frame";
    ir.root.style.width = 200.0f;
    ir.root.style.height = 200.0f;
    IRNode node;
    node.type = "frame";
    node.name = "level";
    node.audio_widget = AudioWidgetType::fader;
    node.style.width = 40.0f;
    node.style.height = 120.0f;
    node.attributes["fader_body_asset_pathAssetId"] = "body-1";
    node.attributes["fader_indicator_asset_pathAssetId"] = "ind-1";
    ir.root.children.push_back(std::move(node));

    IRAssetManifest manifest;
    for (const auto& [id, path, w, h] : std::vector<std::tuple<const char*, const char*, int, int>>{
             {"body-1", "art/body.png", 40, 120}, {"ind-1", "art/ind.png", 18, 10}}) {
        IRAssetRef asset;
        asset.asset_id = id;
        asset.local_path = path;
        asset.width = w;
        asset.height = h;
        manifest.assets.push_back(asset);
    }

    auto indicator_path = [&](const DesignIR& design, const IRAssetManifest& assets,
                              const fs::path& base) -> std::string {
        NativeMaterializeOptions options;
        options.asset_base_directory = base;
        auto root = build_native_view_tree(design, assets, options);
        require(root != nullptr);
        auto* fader = find_fader(root.get());
        require(fader != nullptr);
        if (!fader->has_captured_indicator_art())
            return {};
        fader->set_bounds({0.0f, 0.0f, 40.0f, 120.0f});
        RecordingCanvas canvas;
        fader->paint(canvas);
        const auto images = commands_of(canvas, DrawCommand::Type::draw_image);
        return images.empty() ? std::string("<none>") : images.back().text;
    };

    // Identities only: the persisted shape, with no importer scratch path.
    const auto resolved = indicator_path(ir, manifest, temp.path);
    CHECK(!resolved.empty());
    CHECK(fs::path(resolved).filename() == "ind.png");

    // A stale scratch path beside a valid identity does not shadow it.
    for (const char* key : {"fader_body_asset_path", "fader_indicator_asset_path"})
        ir.root.children.front().attributes[key] = (temp.path / "gone" / "missing.png").string();
    const auto preferred = indicator_path(ir, manifest, temp.path);
    CHECK(preferred.find("missing.png") == std::string::npos);
    CHECK(fs::path(preferred).filename() == "ind.png");
    for (const char* key : {"fader_body_asset_path", "fader_indicator_asset_path"})
        ir.root.children.front().attributes.erase(key);

    // An identity whose path escapes the document directory never loads.
    materializer_test::write_asset_file(temp.path / "escape.png");
    manifest.assets[0].local_path = "body.png";
    manifest.assets[1].local_path = "../escape.png";
    CHECK(indicator_path(ir, manifest, temp.path / "art").empty());
    // Control: the same identities with the indicator back inside resolve.
    manifest.assets[1].local_path = "ind.png";
    CHECK(fs::path(indicator_path(ir, manifest, temp.path / "art")).filename() == "ind.png");
    (void)body;
    (void)indicator;
}

// Builds a design with one fader whose art keys the caller fills in, and
// reports the indicator file the materialized fader paints, or "" when it
// loads no captured art.
struct FaderDesign {
    DesignIR ir;
    IRAssetManifest manifest;
    IRNode& node() { return ir.root.children.front(); }

    FaderDesign() {
        ir.root.type = "frame";
        IRNode fader;
        fader.type = "frame";
        fader.name = "level";
        fader.audio_widget = AudioWidgetType::fader;
        fader.style.width = 40.0f;
        fader.style.height = 120.0f;
        ir.root.children.push_back(std::move(fader));
    }

    void add_asset(const char* id, const std::string& local_path, std::optional<int> w,
                   std::optional<int> h) {
        IRAssetRef asset;
        asset.asset_id = id;
        asset.local_path = local_path;
        asset.width = w;
        asset.height = h;
        manifest.assets.push_back(asset);
    }

    std::string painted_indicator(const fs::path& base) const {
        NativeMaterializeOptions options;
        options.asset_base_directory = base;
        auto root = build_native_view_tree(ir, manifest, options);
        require(root != nullptr);
        auto* fader = find_fader(root.get());
        require(fader != nullptr);
        if (!fader->has_captured_indicator_art())
            return {};
        fader->set_bounds({0.0f, 0.0f, 40.0f, 120.0f});
        RecordingCanvas canvas;
        fader->paint(canvas);
        const auto images = commands_of(canvas, DrawCommand::Type::draw_image);
        return images.empty() ? std::string("<none>") : images.back().text;
    }
};

FRAMEWORK_TEST(a_rejected_fader_art_identity_does_not_fall_back_to_its_raw_path) {
    materializer_test::TempDir temp("fader-rejected");
    const auto doc = temp.path / "doc";
    materializer_test::write_asset_file(doc / "body.png");
    const auto outside = materializer_test::write_asset_file(temp.path / "outside.png");

    FaderDesign design;
    design.add_asset("body-1", "body.png", 40, 120);
    design.add_asset("ind-1", "../outside.png", 18, 10);
    design.node().attributes["fader_body_asset_pathAssetId"] = "body-1";
    design.node().attributes["fader_indicator_asset_pathAssetId"] = "ind-1";
    // The resolver refuses the escaping identity; the raw path beside it names
    // the same outside file and must not be read instead.
    design.node().attributes["fader_indicator_asset_path"] = outside.string();
    design.node().attributes["fader_indicator_natural_w"] = "18";
    design.node().attributes["fader_indicator_natural_h"] = "10";
    CHECK(design.painted_indicator(doc).empty());

    // Control: the same identity pointing inside the document loads.
    materializer_test::write_asset_file(doc / "ind.png");
    design.manifest.assets[1].local_path = "ind.png";
    CHECK(fs::path(design.painted_indicator(doc)).filename() == "ind.png");
}

FRAMEWORK_TEST(a_raw_fader_art_path_is_held_to_the_document_directory) {
    materializer_test::TempDir temp("fader-raw");
    const auto doc = temp.path / "doc";
    const auto body = materializer_test::write_asset_file(doc / "body.png");
    const auto inside = materializer_test::write_asset_file(doc / "ind.png");
    const auto outside = materializer_test::write_asset_file(temp.path / "outside.png");

    FaderDesign design;
    auto& attrs = design.node().attributes;
    attrs["fader_body_asset_path"] = body.string();
    attrs["fader_body_natural_w"] = "40";
    attrs["fader_body_natural_h"] = "120";
    attrs["fader_indicator_natural_w"] = "18";
    attrs["fader_indicator_natural_h"] = "10";

    attrs["fader_indicator_asset_path"] = outside.string();
    CHECK(design.painted_indicator(doc).empty());
    attrs["fader_indicator_asset_path"] = "../outside.png";
    CHECK(design.painted_indicator(doc).empty());

    // Control: the same raw keys inside the document load.
    attrs["fader_indicator_asset_path"] = inside.string();
    CHECK(fs::path(design.painted_indicator(doc)).filename() == "ind.png");
    attrs["fader_indicator_asset_path"] = "ind.png";
    CHECK(fs::path(design.painted_indicator(doc)).filename() == "ind.png");
}

FRAMEWORK_TEST(fader_art_refuses_out_of_range_dimensions) {
    materializer_test::TempDir temp("fader-dimensions");
    materializer_test::write_asset_file(temp.path / "body.png");
    materializer_test::write_asset_file(temp.path / "ind.png");

    auto design_with = [&](std::optional<int> asset_w) {
        FaderDesign design;
        design.add_asset("body-1", "body.png", 40, 120);
        design.add_asset("ind-1", "ind.png", asset_w, 10);
        design.node().attributes["fader_body_asset_pathAssetId"] = "body-1";
        design.node().attributes["fader_indicator_asset_pathAssetId"] = "ind-1";
        return design;
    };
    // Control: a sane identity loads.
    CHECK(fs::path(design_with(18).painted_indicator(temp.path)).filename() == "ind.png");

    CHECK(design_with(INT_MAX).painted_indicator(temp.path).empty());
    for (const char* declared : {"inf", "nan", "1e30", "2147483647"}) {
        auto design = design_with(18);
        design.node().attributes["fader_indicator_natural_w"] = declared;
        CHECK(design.painted_indicator(temp.path).empty());
    }
}

FRAMEWORK_TEST(generated_code_prefers_a_fader_art_identity_over_a_raw_path) {
    DesignIR ir;
    ir.root.type = "frame";
    for (const auto& [id, path, w, h] :
         std::vector<std::tuple<const char*, const char*, int, int>>{
             {"body-1", "/art/body.png", 40, 120}, {"ind-1", "/art/ind.png", 18, 10}}) {
        IRAssetRef asset;
        asset.asset_id = id;
        asset.local_path = path;
        asset.width = w;
        asset.height = h;
        ir.asset_manifest.assets.push_back(asset);
    }
    IRNode fader;
    fader.type = "frame";
    fader.name = "level";
    fader.audio_widget = AudioWidgetType::fader;
    fader.attributes["fader_body_asset_pathAssetId"] = "body-1";
    fader.attributes["fader_indicator_asset_pathAssetId"] = "ind-1";
    fader.attributes["fader_body_asset_path"] = "/stale/body.png";
    fader.attributes["fader_indicator_asset_path"] = "";
    ir.root.children.push_back(std::move(fader));

    for (const auto mode : {CodeGenMode::bridge_native_js, CodeGenMode::web_compat}) {
        CodeGenOptions codegen;
        codegen.mode = mode;
        codegen.use_silver_knobs = false;
        const std::string js = generate_pulp_js(ir, codegen);
        CHECK(js.find("/stale/body.png") == std::string::npos);
        CHECK(js.find("'file:///art/body.png', 40, 120, 'file:///art/ind.png', 18, 10") !=
              std::string::npos);
    }
}

// A slab fader with asymmetric padding, so whole-box and content-box mappings
// disagree everywhere except at one point.
static void configure_padded_slab(Fader& fader, Fader::Orientation orientation) {
    fader.set_orientation(orientation);
    const bool vert = orientation == Fader::Orientation::vertical;
    fader.set_bounds(vert ? Rect{0.0f, 0.0f, 40.0f, 100.0f} : Rect{0.0f, 0.0f, 100.0f, 40.0f});
    fader.set_thumb_shape(Fader::ThumbShape::rectangle);
    fader.set_thumb_size(vert ? 20.0f : 10.0f, vert ? 10.0f : 20.0f);
    fader.set_border_width(4.0f);
    fader.flex().padding = 0.0f;
    if (vert) {
        fader.flex().padding_top = 6.0f;
        fader.flex().padding_bottom = 2.0f;
    } else {
        fader.flex().padding_left = 6.0f;
        fader.flex().padding_right = 2.0f;
    }
}

static Point painted_thumb_center(Fader& fader, bool circle) {
    RecordingCanvas canvas;
    fader.paint(canvas);
    if (circle) {
        const auto circles = commands_of(canvas, DrawCommand::Type::fill_circle);
        require(!circles.empty());
        return {circles.back().f[0], circles.back().f[1]};
    }
    const auto rects = commands_of(canvas, DrawCommand::Type::fill_rounded_rect);
    require(!rects.empty());
    const auto& r = rects.back();
    return {r.f[0] + r.f[2] * 0.5f, r.f[1] + r.f[3] * 0.5f};
}

FRAMEWORK_TEST(pressing_the_painted_thumb_center_keeps_its_value) {
    for (const auto orientation : {Fader::Orientation::horizontal, Fader::Orientation::vertical}) {
        for (const float value : {0.0f, 0.3f, 0.5f, 0.85f, 1.0f}) {
            Fader fader;
            configure_padded_slab(fader, orientation);
            fader.set_value(value);
            fader.on_mouse_down(painted_thumb_center(fader, false));
            CHECK(fader.value() == Approx(value).margin(1e-4));
            fader.on_mouse_drag(painted_thumb_center(fader, false));
            CHECK(fader.value() == Approx(value).margin(1e-4));
            fader.on_mouse_up({});
        }
    }
    // The stock circle thumb shares the same travel.
    for (const float value : {0.2f, 0.7f}) {
        Fader fader;
        fader.set_orientation(Fader::Orientation::vertical);
        fader.set_bounds({0.0f, 0.0f, 24.0f, 160.0f});
        fader.set_thumb_shape(Fader::ThumbShape::circle);
        fader.set_border_width(3.0f);
        fader.flex().padding = 0.0f;
        fader.flex().padding_top = 9.0f;
        fader.set_value(value);
        fader.on_mouse_down(painted_thumb_center(fader, true));
        CHECK(fader.value() == Approx(value).margin(1e-4));
        fader.on_mouse_up({});
    }
}

FRAMEWORK_TEST(the_stock_fill_ends_under_the_thumb_at_both_ends) {
    for (const auto orientation : {Fader::Orientation::horizontal, Fader::Orientation::vertical}) {
        const bool vert = orientation == Fader::Orientation::vertical;
        for (const float value : {0.0f, 1.0f}) {
            Fader fader;
            configure_padded_slab(fader, orientation);
            fader.set_value(value);
            RecordingCanvas canvas;
            fader.paint(canvas);
            const auto rects = commands_of(canvas, DrawCommand::Type::fill_rounded_rect);
            require(rects.size() >= 3);
            const auto& thumb = rects[rects.size() - 1];
            const auto& fill = rects[rects.size() - 2];
            // The fill's value end is its right edge (horizontal) or its top
            // edge (vertical, filling up from the bottom).
            const float fill_end = vert ? fill.f[1] : fill.f[0] + fill.f[2];
            const float thumb_lo = vert ? thumb.f[1] : thumb.f[0];
            const float thumb_hi = thumb_lo + (vert ? thumb.f[3] : thumb.f[2]);
            CHECK(fill_end >= thumb_lo - 1e-3f);
            CHECK(fill_end <= thumb_hi + 1e-3f);
        }
    }
}

FRAMEWORK_TEST(a_thumb_grown_past_the_content_box_on_hover_stays_inside_it) {
    Fader fader;
    fader.set_orientation(Fader::Orientation::horizontal);
    fader.set_bounds({0.0f, 0.0f, 30.0f, 40.0f});
    fader.set_thumb_shape(Fader::ThumbShape::rectangle);
    fader.set_thumb_size(20.0f, 20.0f);
    fader.set_border_width(4.0f);
    fader.flex().padding = 0.0f;

    auto thumb_span = [&](float value) {
        fader.set_value(value);
        RecordingCanvas canvas;
        fader.paint(canvas);
        const auto rects = commands_of(canvas, DrawCommand::Type::fill_rounded_rect);
        require(!rects.empty());
        return std::pair{rects.back().f[0], rects.back().f[0] + rects.back().f[2]};
    };
    // At rest the 20px thumb fits the 22px content box 4..26.
    CHECK(thumb_span(1.0f).second <= 26.0f + 1e-3f);

    fader.on_mouse_enter();
    fader.advance_animations(10.0f);
    require(fader.hover_scale() > 1.2f);
    for (const float value : {0.0f, 0.5f, 1.0f}) {
        const auto [lo, hi] = thumb_span(value);
        CHECK(lo >= 4.0f - 1e-3f);
        CHECK(hi <= 26.0f + 1e-3f);
    }
}

int main() { return framework_test::run_all(); }
