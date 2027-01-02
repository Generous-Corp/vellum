// Fader geometry and captured-art parity: the thumb, the captured indicator and
// the modulation marker travel the content box (border plus padding) a browser
// range thumb travels, and a persisted fader that carries only manifest asset
// identities still materializes its captured art.

#include "native_materializer_support.hpp"

#include <vellum/runtime/crypto.hpp>
#include <vellum/view/design_ir_io.hpp>
#include <vellum/view/sprite_strip.hpp>

#include <climits>
#include <string_view>
#include <tuple>
#include <utility>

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

// The rounded rects painted while the fill colour was `color`.
std::vector<DrawCommand> rects_in_color(const RecordingCanvas& canvas, vellum::canvas::Color color) {
    std::vector<DrawCommand> out;
    bool matching = false;
    for (const auto& command : canvas.commands()) {
        if (command.type == DrawCommand::Type::set_fill_color)
            matching = std::abs(command.color.r - color.r) < 1e-3f &&
                       std::abs(command.color.g - color.g) < 1e-3f &&
                       std::abs(command.color.b - color.b) < 1e-3f;
        else if (matching && command.type == DrawCommand::Type::fill_rounded_rect)
            out.push_back(command);
    }
    return out;
}

// The stock fill colour a fader paints with when no theme or skin sets one.
const vellum::canvas::Color kStockFill = vellum::canvas::Color::rgba8(100, 150, 255);

// The file a byte-backed draw came from, read from the bytes that
// write_asset_file names it in; a path-backed draw's text is its path.
std::string drawn_art(const std::string& text) {
    constexpr std::string_view kPrefix = "test-asset-bytes:";
    return text.rfind(kPrefix, 0) == 0 ? text.substr(kPrefix.size()) : text;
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

FRAMEWORK_TEST(an_external_caption_keeps_the_fader_named_without_painting_a_second_label) {
    DesignIR ir;
    ir.root.type = "frame";
    ir.root.style.width = 280.0f;
    ir.root.style.height = 120.0f;
    IRNode control;
    control.type = "frame";
    control.audio_widget = AudioWidgetType::fader;
    control.audio_label = "Release";
    control.style.width = 220.0f;
    control.style.height = 44.0f;
    ir.root.children.push_back(control);

    const auto check_label = [&](const char* setting, bool visible) {
        auto& attrs = ir.root.children[0].attributes;
        if (setting)
            attrs["pulpShowInternalLabel"] = setting;
        else
            attrs.erase("pulpShowInternalLabel");
        auto root = build_native_view_tree(ir, ir.asset_manifest, {});
        auto* fader = find_fader(root.get());
        require(fader != nullptr);
        CHECK(fader->access_label() == "Release");
        CHECK(fader->label() == (visible ? "Release" : ""));
        fader->set_bounds({0.f, 0.f, 220.f, 44.f});
        for (float value : {0.f, .5f, 1.f}) {
            fader->set_value(value);
            RecordingCanvas canvas;
            fader->paint(canvas);
            int captions = 0;
            for (const auto& cmd : commands_of(canvas, DrawCommand::Type::fill_text))
                if (cmd.text == "Release") ++captions;
            CHECK(captions == (visible ? 1 : 0));
        }
        const auto cpp = generate_pulp_cpp(ir, ir.asset_manifest, {}).source;
        CHECK(cpp.find("->set_access_label(\"Release\")") != std::string::npos);
        CHECK((cpp.find("->set_label(\"Release\")") != std::string::npos) == visible);
    };
    check_label(nullptr, true);
    check_label("true", true);
    check_label("false", false);
    check_label("False", false);
}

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
        return images.empty() ? std::string("<none>") : drawn_art(images.back().text);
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
        return images.empty() ? std::string("<none>") : drawn_art(images.back().text);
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

FRAMEWORK_TEST(hash_recovery_skips_a_design_assets_root_that_is_a_symlink_out) {
    materializer_test::TempDir temp("fader-recovery-root");
    const auto doc = temp.path / "doc";
    materializer_test::write_asset_file(doc / "body.png");
    const auto source = materializer_test::write_asset_file(temp.path / "source.png");
    const auto hash = vellum::runtime::sha256_file_hex(source, 1u << 20);
    require(hash.has_value());
    // The outside file carries the declared hash in both its name and bytes.
    const auto outside = temp.path / "outside";
    fs::create_directories(outside);
    fs::copy_file(source, outside / (*hash + ".png"));

    FaderDesign design;
    design.add_asset("body-1", "body.png", 40, 120);
    // A local_path that resolves nowhere, so only recovery by hash can find it.
    design.add_asset("ind-1", "missing/ind.png", 18, 10);
    design.manifest.assets[1].content_hash = "sha256:" + *hash;
    design.node().attributes["fader_body_asset_pathAssetId"] = "body-1";
    design.node().attributes["fader_indicator_asset_pathAssetId"] = "ind-1";

    // design-assets inside the document, linked outside it.
    fs::create_directory_symlink(outside, doc / "design-assets");
    CHECK(design.painted_indicator(doc).empty());
    fs::remove(doc / "design-assets");
    // design-assets beside the document, linked outside it.
    fs::create_directory_symlink(outside, temp.path / "design-assets");
    CHECK(design.painted_indicator(doc).empty());
    fs::remove(temp.path / "design-assets");

    // Controls: real design-assets directories in either place recover it.
    // The recovered copy carries the source's bytes, which name source.png.
    fs::create_directories(doc / "design-assets");
    fs::copy_file(source, doc / "design-assets" / (*hash + ".png"));
    CHECK(design.painted_indicator(doc) == "source.png");
    fs::remove_all(doc / "design-assets");
    fs::create_directories(temp.path / "design-assets");
    fs::copy_file(source, temp.path / "design-assets" / (*hash + ".png"));
    CHECK(design.painted_indicator(doc) == "source.png");
}

// Native materialization and generated lowering keep the same fader art: an
// invalid declared size drops only the piece that declares it, never the
// other, whether the art is named by manifest identity or by raw path.
FRAMEWORK_TEST(native_and_generated_lanes_keep_the_same_fader_art) {
    materializer_test::TempDir temp("fader-lane-parity");
    const auto body_file = materializer_test::write_asset_file(temp.path / "art" / "body.png");
    const auto indicator_file = materializer_test::write_asset_file(temp.path / "art" / "ind.png");

    struct Survivors {
        bool body = false;
        bool indicator = false;
        bool operator==(const Survivors&) const = default;
    };
    const auto design = [&](bool by_identity, const char* body_w, const char* indicator_w) {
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
        node.attributes["fader_body_natural_w"] = body_w;
        node.attributes["fader_body_natural_h"] = "120";
        node.attributes["fader_indicator_natural_w"] = indicator_w;
        node.attributes["fader_indicator_natural_h"] = "10";
        if (by_identity) {
            for (const auto& [id, file] :
                 {std::pair{"body-1", body_file}, std::pair{"ind-1", indicator_file}}) {
                IRAssetRef asset;
                asset.asset_id = id;
                asset.local_path = file.string();
                asset.width = 40;
                asset.height = 120;
                ir.asset_manifest.assets.push_back(asset);
            }
            node.attributes["fader_body_asset_pathAssetId"] = "body-1";
            node.attributes["fader_indicator_asset_pathAssetId"] = "ind-1";
        } else {
            node.attributes["fader_body_asset_path"] = body_file.string();
            node.attributes["fader_indicator_asset_path"] = indicator_file.string();
        }
        ir.root.children.push_back(std::move(node));
        return ir;
    };
    const auto native = [&](const DesignIR& ir) {
        NativeMaterializeOptions options;
        options.asset_base_directory = temp.path;
        auto root = build_native_view_tree(ir, ir.asset_manifest, options);
        require(root != nullptr);
        auto* fader = find_fader(root.get());
        require(fader != nullptr);
        return Survivors{fader->has_captured_body_art(), fader->has_captured_indicator_art()};
    };
    const auto generated = [&](const DesignIR& ir, CodeGenMode mode) {
        CodeGenOptions codegen;
        codegen.mode = mode;
        codegen.use_silver_knobs = false;
        const std::string js = generate_pulp_js(ir, codegen);
        const auto call = js.find("setFaderCapturedArt(");
        if (call == std::string::npos)
            return Survivors{};
        auto line = js.substr(call, js.find('\n', call) - call);
        // A Windows path given as text keeps its separators, escaped for JS.
        for (auto at = line.find(R"(\\)"); at != std::string::npos; at = line.find(R"(\\)", at))
            line.replace(at, 2, "/");
        return Survivors{line.find(body_file.generic_string()) != std::string::npos,
                         line.find(indicator_file.generic_string()) != std::string::npos};
    };

    for (const bool by_identity : {true, false}) {
        for (const auto& [body_w, indicator_w, expected] :
             {std::tuple{"40", "inf", Survivors{true, false}},
              std::tuple{"1e30", "18", Survivors{false, true}},
              std::tuple{"40", "18", Survivors{true, true}}}) {
            const auto ir = design(by_identity, body_w, indicator_w);
            CHECK(native(ir) == expected);
            for (const auto mode : {CodeGenMode::bridge_native_js, CodeGenMode::web_compat})
                CHECK(generated(ir, mode) == expected);
        }
    }
}

FRAMEWORK_TEST(generated_code_takes_the_asset_size_for_an_unset_declared_fader_dimension) {
    auto design = [](const char* declared_w, const char* declared_h) {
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
        fader.attributes["fader_indicator_natural_w"] = declared_w;
        fader.attributes["fader_indicator_natural_h"] = declared_h;
        ir.root.children.push_back(std::move(fader));
        return ir;
    };
    for (const auto mode : {CodeGenMode::bridge_native_js, CodeGenMode::web_compat}) {
        CodeGenOptions codegen;
        codegen.mode = mode;
        codegen.use_silver_knobs = false;
        // Present but unset, as the native loader reads it: the asset's size.
        for (const auto& [w, h] : std::vector<std::pair<const char*, const char*>>{
                 {"", "0"}, {"0", ""}, {"abc", "0.4"}}) {
            const std::string js = generate_pulp_js(design(w, h), codegen);
            CHECK(js.find("'file:///art/body.png', 40, 120, 'file:///art/ind.png', 18, 10") !=
                  std::string::npos);
        }
        // A usable declaration still wins over the asset's size.
        CHECK(generate_pulp_js(design("24", "12"), codegen)
                  .find("'file:///art/ind.png', 24, 12") != std::string::npos);
        // A fractional declaration is cut at whole pixels, as the native loader rounds it.
        CHECK(generate_pulp_js(design("24.6", "12"), codegen)
                  .find("'file:///art/ind.png', 25, 12") != std::string::npos);
        // An out-of-range declaration drops the art, as the native loader does.
        CHECK(generate_pulp_js(design("inf", "10"), codegen).find("file:///art/ind.png") ==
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
        for (const float value : {0.0f, 0.4f, 1.0f}) {
            Fader fader;
            configure_padded_slab(fader, orientation);
            fader.set_value(value);
            RecordingCanvas canvas;
            fader.paint(canvas);
            const auto rects = commands_of(canvas, DrawCommand::Type::fill_rounded_rect);
            require(!rects.empty());
            const auto& thumb = rects.back();
            const auto fills = rects_in_color(canvas, kStockFill);
            // At minimum there is no active segment at all.
            if (value == 0.0f) {
                CHECK(fills.empty());
                continue;
            }
            require(fills.size() == 1);
            const auto& fill = fills.front();
            // The fill's value end is its right edge (horizontal) or its top
            // edge (vertical, filling up from the bottom).
            const float fill_end = vert ? fill.f[1] : fill.f[0] + fill.f[2];
            const float thumb_lo = vert ? thumb.f[1] : thumb.f[0];
            const float thumb_hi = thumb_lo + (vert ? thumb.f[3] : thumb.f[2]);
            CHECK(fill_end >= thumb_lo - 1e-3f);
            CHECK(fill_end <= thumb_hi + 1e-3f);
            // Its other end is the thumb's center at minimum: 10 + 5 = 15 from
            // the left, or 100 - 6 - 5 = 89 from the top.
            const float fill_start = vert ? fill.f[1] + fill.f[3] : fill.f[0];
            CHECK(fill_start == Approx(vert ? 89.0f : 15.0f));
        }
    }
}

FRAMEWORK_TEST(pressing_a_snapped_captured_indicator_keeps_its_value) {
    materializer_test::TempDir temp("fader-snapped");
    const auto body = materializer_test::write_asset_file(temp.path / "body.png");
    const auto indicator = materializer_test::write_asset_file(temp.path / "ind.png");

    for (const auto orientation : {Fader::Orientation::horizontal, Fader::Orientation::vertical}) {
        const bool vert = orientation == Fader::Orientation::vertical;
        for (const float value : {0.2f, 0.5f, 0.8f}) {
            Fader fader;
            fader.set_orientation(orientation);
            const float w = vert ? 40.0f : 100.0f;
            const float h = vert ? 100.0f : 40.0f;
            fader.set_bounds({0.0f, 0.0f, w, h});
            fader.flex().padding = 0.0f;
            fader.set_captured_art(strip(body, static_cast<int>(w), static_cast<int>(h)),
                                   strip(indicator, vert ? 16 : 10, vert ? 10 : 16), 0.5f, 0.0f,
                                   0.0f, w, h, false);
            require(fader.has_captured_indicator_art());
            // Distinct snap offsets on each axis, so a swapped axis shows.
            fader.set_captured_raster_origin(3.5f, 7.25f, 2.0f);
            fader.set_value(value);

            RecordingCanvas canvas;
            fader.paint(canvas);
            const auto& commands = canvas.commands();
            float shift = 0.0f;
            const DrawCommand* image = nullptr;
            for (const auto& command : commands) {
                if (command.type == DrawCommand::Type::translate)
                    shift = vert ? command.f[1] : command.f[0];
                else if (command.type == DrawCommand::Type::draw_image)
                    image = &command;
            }
            require(image != nullptr);
            CHECK(shift == Approx(vert ? 7.25f : 3.5f));
            const float axis = (vert ? image->f[1] + image->f[3] * 0.5f
                                     : image->f[0] + image->f[2] * 0.5f) +
                               shift;
            const Point center = vert ? Point{w * 0.5f, axis} : Point{axis, h * 0.5f};
            fader.on_mouse_down(center);
            CHECK(fader.value() == Approx(value).margin(1e-4));
            fader.on_mouse_up({});
        }
    }
}

FRAMEWORK_TEST(a_drag_keeps_its_value_while_the_hover_animation_grows_the_thumb) {
    Fader fader;
    fader.set_orientation(Fader::Orientation::horizontal);
    fader.set_bounds({0.0f, 0.0f, 30.0f, 40.0f});
    fader.set_thumb_shape(Fader::ThumbShape::rectangle);
    fader.set_thumb_size(20.0f, 20.0f);
    fader.set_border_width(4.0f);
    fader.flex().padding = 0.0f;

    // The content box is 4..26 and the 20px thumb leaves 2px of travel, so
    // x = 14.5 maps to (14.5 - 4 - 10) / 2 = 0.25 at the start of the gesture.
    fader.on_mouse_enter();
    require(fader.hover_scale() == Approx(1.0f));
    fader.on_mouse_down({14.5f, 20.0f});
    CHECK(fader.value() == Approx(0.25f).margin(1e-4));
    // The hover grows the thumb through small travel to none at all; the axis
    // coordinate never moves, so the value must not either.
    for (int step = 0; step < 20; ++step) {
        fader.advance_animations(0.01f);
        fader.on_mouse_drag({14.5f, 20.0f});
        CHECK(fader.value() == Approx(0.25f).margin(1e-4));
    }
    require(fader.hover_scale() > 1.2f);
    fader.on_mouse_up({});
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
