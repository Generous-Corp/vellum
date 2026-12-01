// Fader geometry and captured-art parity: the thumb, the captured indicator and
// the modulation marker travel the content box (border plus padding) a browser
// range thumb travels, and a persisted fader that carries only manifest asset
// identities still materializes its captured art.

#include "native_materializer_support.hpp"

#include <vellum/view/design_ir_io.hpp>
#include <vellum/view/sprite_strip.hpp>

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

int main() { return framework_test::run_all(); }
