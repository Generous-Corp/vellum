// Drives the framework's scripted widget bridge headlessly: a script builds
// native widgets, native input reaches the script's handlers, and a failing
// script reports its error and leaves the tree it already built.

#include "framework_test.hpp"

#include "include/core/SkTypeface.h"
#include "../../framework/core/canvas/src/runtime_effect_cache.hpp"
#include <vellum/canvas/bundled_fonts.hpp>
#include <vellum/dataplane/value_channel_set.hpp>
#include <vellum/runtime/log_sink.hpp>
#include <vellum/state/store.hpp>
#include <vellum/view/css_gradient.hpp>
#include <vellum/view/design_codegen.hpp>
#include <vellum/view/design_ir.hpp>
#include <vellum/view/font_container.hpp>
#include <vellum/view/script_engine.hpp>
#include <vellum/view/scripted_ui.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/widget_bridge.hpp>
#include <vellum/view/window_host.hpp>
#include <vellum/view/canvas_widget.hpp>
#include <vellum/canvas/recording_canvas.hpp>
#include <vellum/view/widgets.hpp>
#include <vellum/view/gesture.hpp>

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iterator>
#include <memory>
#include <stdexcept>
#include <string>
#include <system_error>
#include <vector>
#include <utility>
#include <cmath>

#ifdef _WIN32
#include <process.h>
#else
#include <unistd.h>
#endif

// For a thread with little stack.
#ifdef _WIN32
#include <vellum/platform/win32_sane.hpp>
#else
#include <pthread.h>
#endif

namespace {
int current_process_id() {
#ifdef _WIN32
    return _getpid();
#else
    return static_cast<int>(::getpid());
#endif
}
}  // namespace


namespace view = vellum::view;

struct WidgetBridgeReloadTestAccess {
    static view::WidgetBridge* candidate() {
        for (auto* bridge : view::WidgetBridge::registered_bridges())
            if (bridge->parameters_staged()) return bridge;
        return nullptr;
    }
    static void add(view::WidgetBridge& bridge, std::unique_ptr<view::View> child) {
        auto* pointer = child.get();
        bridge.root_view().add_child(std::move(child));
        bridge.widgets_[pointer->id()] = pointer;
    }
    static std::unique_ptr<view::WidgetBridge> staged(view::ScriptEngine& engine, view::View& root,
                                               vellum::state::StateStore& store) {
        return std::unique_ptr<view::WidgetBridge>(new view::WidgetBridge(
            engine, root, &store, nullptr, nullptr, view::CapabilitySet::all(), true));
    }
    static bool accept(view::WidgetBridge& bridge) { return bridge.accept_parameters(); }
    static bool uses(view::WidgetBridge& bridge, view::ScriptEngine* engine) { return &bridge.engine_ == engine; }
    static void evaluate(view::WidgetBridge& bridge, const std::string& code) {
        bridge.engine_.evaluate(code);
    }
    static void seed(view::WidgetBridge& bridge, view::View& candidate) {
        bridge.seed_reload_root(candidate, bridge.root_view().theme());
    }
    static void prepare(view::WidgetBridge& bridge, view::View& destination) {
        bridge.prepare_reload_root(destination);
    }
    static void publish(view::WidgetBridge& bridge, view::View& destination) {
        bridge.publish_reload_root(destination);
    }
};

namespace {

struct Harness {
    view::ScriptEngine engine;
    view::View root;
    vellum::state::StateStore store;
    view::WidgetBridge bridge;

    explicit Harness(view::CapabilitySet capabilities = view::CapabilitySet::all())
        : bridge(engine, root, store, nullptr, capabilities) { root.set_bounds({0, 0, 400, 300}); }

    std::string js_string(const std::string& expression) {
        return engine.evaluate("String(" + expression + ")").toString();
    }
};

class ThrowingAttachment final : public view::View {
public:
    void set_window_host(view::WindowHost*) override {
        if (fail) throw std::runtime_error("attachment refused");
    }
    bool fail = true;
};

FRAMEWORK_TEST(candidate_attachment_failure_keeps_the_old_bridge_usable) {
    Harness live;
    live.bridge.load_script("createLabel('old', 0, 0, 100, 20); setText('old', 'before');");
    auto* old = live.bridge.widget("old");
    view::View candidate;
    WidgetBridgeReloadTestAccess::seed(live.bridge, candidate);
    view::ScriptEngine engine;
    view::WidgetBridge bridge(engine, candidate, live.store);
    // Insert before enabling the failure so ordinary insertion can attach.
    auto child = std::make_unique<ThrowingAttachment>();
    auto* throwing = child.get();
    throwing->fail = false;
    candidate.add_child(std::move(child));
    throwing->fail = true;
    bool rejected = false;
    try { WidgetBridgeReloadTestAccess::prepare(bridge, live.root); }
    catch (const std::runtime_error&) { rejected = true; }
    CHECK(rejected);
    CHECK(live.bridge.widget("old") == old);
    CHECK(live.root.child_at(0) == old);
    live.bridge.load_script("setText('old', 'still usable');");
    CHECK(dynamic_cast<view::Label*>(old)->text() == "still usable");
    throwing->fail = false;
}

FRAMEWORK_TEST(a_retained_canvas_relays_the_drawn_menu_point_to_its_owner) {
    Harness h;
    h.bridge.load_script(R"(
        createCanvas('target', ''); setAnchor('target', 'surface');
        createCanvas('source', '');
        if (!bindCanvasBehaviorAt('surface', 'source', 0, 'source'))
            throw Error('relay did not bind');
    )");
    auto* source = h.bridge.widget("source");
    auto* target = h.bridge.widget("target");
    source->set_bounds({10, 20, 100, 100});
    source->set_transform_origin(0, 0);
    source->set_scale(0.5f);
    target->set_bounds({20, 30, 100, 100});
    target->set_transform_origin(0, 0);
    target->set_scale(1.5f);
    view::Point received{};
    source->on_context_menu = [&](view::Point p) { received = p; };
    target->on_context_menu({12, 20});
    CHECK(std::abs(received.x - 56) < 0.01f);
    CHECK(std::abs(received.y - 80) < 0.01f);
}

FRAMEWORK_TEST(a_tap_reports_where_it_landed_in_the_window_through_scroll_and_scale) {
    Harness h;
    h.bridge.load_script(R"(
        createCol('pane', ''); createCol('target', 'pane'); createCol('tail', 'pane');
        var tap = null;
        registerTapGesture('target');
        on('target', 'tap', function(e) { tap = [e.clientX, e.clientY, e.offsetX, e.offsetY].map(Math.round); });
    )");
    auto* pane = h.bridge.widget("pane");
    pane->set_bounds({30, 50, 200, 150});
    pane->set_transform_origin(0, 0);
    pane->set_scale(1.5f);
    pane->set_overflow(view::View::Overflow::scroll);
    h.bridge.widget("target")->set_bounds({40, 60, 100, 50});
    h.bridge.widget("tail")->set_bounds({0, 300, 10, 10});
    CHECK(pane->set_scroll_offset(0, 20));
    // (10, 8) in the target: x is 30 + 1.5 * (40 + 10), y is 50 + 1.5 * (60 - 20 + 8).
    const view::Point at{105, 122};
    view::HostPointerSession session(h.root);
    session.press(at, view::MouseButton::left, 0, 1);
    session.release(at, view::MouseButton::left, 0);
    CHECK(h.js_string("tap") == "105,122,10,8");
}

FRAMEWORK_TEST(published_named_root_keeps_frame_callbacks_and_canvas_input_routes) {
    Harness live;
    live.root.set_id("editor");
    view::ScriptEngine engine;
    std::unique_ptr<view::WidgetBridge> candidate_bridge;
    {
        view::View candidate;
        WidgetBridgeReloadTestAccess::seed(live.bridge, candidate);
        candidate_bridge = std::make_unique<view::WidgetBridge>(engine, candidate, live.store);
        candidate_bridge->service_frame_callbacks();
        candidate_bridge->load_script(R"JS(
            setOpacity('editor', 0.8);
            setAccessibilityLabel('editor', 'Reloaded editor');
            createCanvas('target', 'editor'); setAnchor('target', 'surface');
            createCanvas('source', 'editor');
            if (!bindCanvasBehaviorAt('surface', 'source', 0, 'source'))
                throw Error('relay did not bind');
            registerPointer('editor');
            on('editor', 'pointerdown', function() { setOpacity('editor', 0.4); });
            requestAnimationFrame(function() { setOpacity('editor', 0.6); });
        )JS");
        candidate.set_focusable(true);
        candidate_bridge->load_script("if (!setFocus('editor')) throw Error('focus refused');");
        auto* source = candidate_bridge->widget("source");
        CHECK(source != nullptr);
        WidgetBridgeReloadTestAccess::prepare(*candidate_bridge, live.root);
        live.bridge.clear_for_realm_replacement();
        WidgetBridgeReloadTestAccess::publish(*candidate_bridge, live.root);
    }
    CHECK(candidate_bridge->widget("editor") == &live.root);
    CHECK(view::focused_input_under_root(live.root) == &live.root);
    CHECK(live.root.access_label() == "Reloaded editor");
    candidate_bridge->service_frame_callbacks();
    CHECK(std::abs(live.root.opacity() - 0.6f) < 1e-5f);
    view::MouseEvent event;
    event.phase = view::MousePhase::press;
    event.is_down = true;
    if (live.root.on_pointer_event) live.root.on_pointer_event(event);
    CHECK(std::abs(live.root.opacity() - 0.4f) < 1e-5f);
    auto* source = candidate_bridge->widget("source");
    auto* target = candidate_bridge->widget("target");
    int pointer = 0, move = 0, wheel = 0, click = 0, menu = 0;
    source->on_dom_pointer_event = [&](const auto&, bool) { ++pointer; };
    source->on_dom_pointer_move_event = [&](const auto&, bool) { ++move; };
    source->on_dom_wheel_event = [&](const auto&, bool) { ++wheel; };
    source->on_click = [&] { ++click; };
    source->on_context_menu = [&](auto) { ++menu; };
    target->on_dom_pointer_event(event, true);
    target->on_dom_pointer_move_event(event, true);
    target->on_dom_wheel_event(event, true);
    target->on_click();
    target->on_context_menu({});
    CHECK(pointer == 1 && move == 1 && wheel == 1 && click == 1 && menu == 1);
    candidate_bridge->clear_for_realm_replacement();
}

FRAMEWORK_TEST(reload_rejects_effectful_groups_even_when_the_script_catches_the_error) {
    vellum::state::StateStore store;
    view::View root;
    view::ScriptedUiOptions options;
    options.script_source = "if (typeof reloadState === 'function') {"
                            "try { storageSetItem('', 'value'); } catch (e) {} }";
    options.enable_hot_reload = false;
    options.enable_theme_reload = false;
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    const auto query = [](std::string_view) { return std::string("{}"); };
    session.attach_native_message_handler("reloadState", query, query);
    auto* old = session.bridge();
    CHECK(!session.reload(&error));
    CHECK(error.find("effectful capability: storage") != std::string::npos);
    CHECK(session.bridge() == old);
}

FRAMEWORK_TEST(canvas_replay_accepts_the_save_depth_limit) {
    view::CanvasWidget widget;
    widget.set_bounds({0, 0, 0, 0});
    for (int i = 0; i < view::CanvasWidget::kMaxReplaySaveDepth; ++i) {
        vellum::view::CanvasDrawCmd cmd;
        cmd.type = vellum::view::CanvasDrawCmd::Type::save;
        widget.add_command(cmd);
    }
    vellum::view::CanvasDrawCmd draw;
    draw.type = vellum::view::CanvasDrawCmd::Type::fill_rect;
    draw.w = 10.0f;
    draw.h = 10.0f;
    widget.add_command(draw);
    for (int i = 0; i < view::CanvasWidget::kMaxReplaySaveDepth; ++i) {
        vellum::view::CanvasDrawCmd cmd;
        cmd.type = vellum::view::CanvasDrawCmd::Type::restore;
        widget.add_command(cmd);
    }

    vellum::canvas::RecordingCanvas recorder;
    widget.paint(recorder);
    CHECK(recorder.count(vellum::canvas::DrawCommand::Type::save) ==
          static_cast<std::size_t>(view::CanvasWidget::kMaxReplaySaveDepth));
    CHECK(recorder.count(vellum::canvas::DrawCommand::Type::fill_rect) == 1);
    CHECK(recorder.save_count() == 0);
}

FRAMEWORK_TEST(canvas_replay_rejects_save_overflow_with_balanced_state) {
    view::CanvasWidget widget;
    widget.set_bounds({0, 0, 0, 0});
    vellum::view::CanvasDrawCmd translate;
    translate.type = vellum::view::CanvasDrawCmd::Type::translate;
    translate.x = 12.0f;
    translate.y = 7.0f;
    widget.add_command(translate);
    for (int i = 0; i < view::CanvasWidget::kMaxReplaySaveDepth + 1; ++i) {
        vellum::view::CanvasDrawCmd cmd;
        cmd.type = vellum::view::CanvasDrawCmd::Type::save;
        widget.add_command(cmd);
    }
    vellum::view::CanvasDrawCmd rejected_transform;
    rejected_transform.type = vellum::view::CanvasDrawCmd::Type::translate;
    rejected_transform.x = 100.0f;
    rejected_transform.y = 100.0f;
    widget.add_command(rejected_transform);
    for (int i = 0; i < view::CanvasWidget::kMaxReplaySaveDepth + 1; ++i) {
        vellum::view::CanvasDrawCmd cmd;
        cmd.type = vellum::view::CanvasDrawCmd::Type::restore;
        widget.add_command(cmd);
    }
    vellum::view::CanvasDrawCmd draw;
    draw.type = vellum::view::CanvasDrawCmd::Type::fill_rect;
    draw.w = 10.0f;
    draw.h = 10.0f;
    widget.add_command(draw);

    vellum::canvas::RecordingCanvas recorder;
    widget.paint(recorder);
    const auto transform = recorder.current_transform();
    CHECK(transform.e == 12.0f && transform.f == 7.0f);
    CHECK(recorder.count(vellum::canvas::DrawCommand::Type::save) ==
          static_cast<std::size_t>(view::CanvasWidget::kMaxReplaySaveDepth));
    CHECK(recorder.count(vellum::canvas::DrawCommand::Type::fill_rect) == 1);
    CHECK(recorder.save_count() == 0);
}

FRAMEWORK_TEST(canvas_group_replay_counts_its_wrapper_save) {
    view::CanvasWidget widget;
    widget.set_bounds({0, 0, 0, 0});
    CHECK(widget.begin_group("depth"));
    for (int i = 0; i < view::CanvasWidget::kMaxReplaySaveDepth - 1; ++i) {
        vellum::view::CanvasDrawCmd cmd;
        cmd.type = vellum::view::CanvasDrawCmd::Type::save;
        widget.add_command(cmd);
    }
    vellum::view::CanvasDrawCmd grouped_draw;
    grouped_draw.type = vellum::view::CanvasDrawCmd::Type::fill_rect;
    grouped_draw.w = 10.0f;
    grouped_draw.h = 10.0f;
    widget.add_command(grouped_draw);
    for (int i = 0; i < view::CanvasWidget::kMaxReplaySaveDepth - 1; ++i) {
        vellum::view::CanvasDrawCmd cmd;
        cmd.type = vellum::view::CanvasDrawCmd::Type::restore;
        widget.add_command(cmd);
    }
    CHECK(widget.end_group());

    vellum::canvas::RecordingCanvas recorder;
    widget.paint(recorder);
    CHECK(recorder.count(vellum::canvas::DrawCommand::Type::save) ==
          static_cast<std::size_t>(view::CanvasWidget::kMaxReplaySaveDepth));
    CHECK(recorder.count(vellum::canvas::DrawCommand::Type::fill_rect) == 1);
    CHECK(recorder.save_count() == 0);
}

FRAMEWORK_TEST(reload_publishes_root_disabled_state) {
    vellum::state::StateStore store;
    view::View root;
    root.set_bounds({0, 0, 300, 200});
    view::ScriptedUiOptions options;
    options.script_source = "if (typeof reloadState === 'function') {"
                            "reloadState('{}'); setEnabled('', 0); }";
    options.enable_hot_reload = false;
    options.enable_theme_reload = false;
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    CHECK(root.enabled());
    const auto query = [](std::string_view) { return std::string("{}"); };
    session.attach_native_message_handler("reloadState", query, query);
    CHECK(session.reload(&error));
    CHECK(!root.enabled());
}

FRAMEWORK_TEST(script_creates_a_label_and_sets_its_text) {
    Harness h;
    h.bridge.load_script("createLabel('title', 10, 10, 120, 20);"
                         "setText('title', 'hello');");

    CHECK(h.root.child_count() == 1);
    auto* label = dynamic_cast<view::Label*>(h.bridge.widget("title"));
    CHECK(label != nullptr);
    CHECK(label->parent() == &h.root);
    CHECK(label->text() == "hello");
    CHECK(h.js_string("getText('title')") == "hello");
}

// The bridge uses its default color, white, for a color it cannot read.
FRAMEWORK_TEST(malformed_script_colors_use_the_default) {
    for (const char* color : {"#zzzzzz", "#zzz", "#112233zz", "#-1-1-1", "#+1+1+1ff", "#ff0000-", "#ff0000ff0",
                              "rgb(x,0,0)", "rgb(1,,3)", "rgb(0,255,inf)", "rgb(255px,0,0)",
                              "rgb(255,0)", "rgb(255,0,0,)", "rgb(255,0,0,1,1)", "rgb(0xff,0,0)",
                              "hsl(x,100%,50%)", "hsl(0,,50%)"}) {
        Harness h;
        bool threw = false;
        try {
            h.bridge.load_script(std::string("createPanel('panel', ''); setBackground('panel', '") + color +
                                 "'); createLabel('after', 0, 0, 10, 10);");
        } catch (const std::exception&) {
            threw = true;
        }
        if (threw)
            std::fprintf(stderr, "  %s threw\n", color);
        CHECK(!threw);
        CHECK(h.bridge.widget("after") != nullptr);
        auto* panel = h.bridge.widget("panel");
        CHECK(panel != nullptr);
        if (panel) {
            const auto background = panel->background_color();
            CHECK(background.r == 1.0f && background.g == 1.0f && background.b == 1.0f && background.a == 1.0f);
        }
    }
}

FRAMEWORK_TEST(gradient_colors_use_the_default_for_malformed_hex) {
    for (const char* color : {"#-1-1-1", "#+1+1+1ff", "#1122zz", "#zzz", "#ff0000-", "#ff0000ff0"}) {
        const auto parsed = view::parse_css_color(color);
        CHECK(parsed.r == 1.0f && parsed.g == 1.0f && parsed.b == 1.0f && parsed.a == 1.0f);
    }
    const auto clear_green = view::parse_css_color("#00ff0000");
    CHECK(clear_green.r == 0.0f && clear_green.g == 1.0f && clear_green.a == 0.0f);
}

FRAMEWORK_TEST(malformed_hover_values_are_ignored) {
    const auto hovered = [](const std::string& property, const std::string& value) {
        Harness h;
        try {
            h.bridge.load_script("createPanel('panel', ''); setStateStyle('panel', 'hover', '" + property + "', '" +
                                 value + "');");
        } catch (const std::exception&) {
            return -1.0f;
        }
        auto* panel = h.bridge.widget("panel");
        if (!panel) return -1.0f;
        if (panel->on_hover_enter) panel->on_hover_enter();
        return property == "scale" ? panel->scale() : panel->opacity();
    };
    for (const char* value : {"", "x", ".", "nan", "inf"}) {
        CHECK(hovered("scale", value) == 1.0f);
        CHECK(hovered("opacity", value) == 1.0f);
    }
    CHECK(hovered("scale", "1.5") == 1.5f);
    CHECK(hovered("opacity", "0.5") == 0.5f);
}

FRAMEWORK_TEST(sealed_font_api_is_available_without_filesystem) {
    Harness h(view::CapabilitySet{});
    h.bridge.load_script("globalThis.embeddedType = typeof registerEmbeddedFont; globalThis.pathType = typeof registerFont;");
    CHECK(h.js_string("embeddedType") == "function");
    CHECK(h.js_string("pathType") == "undefined");
    CHECK(h.js_string("registerEmbeddedFont('sealed-family', '/etc/hosts')") == "false");
}

// Font registration is process-global and every case here shares one process,
// so each probe registers under a family name nothing else uses.
std::string probe_family(const std::string& label) {
    static int counter = 0;
    return "SealedProbe-" + label + "-" + std::to_string(current_process_id()) + "-" +
           std::to_string(++counter);
}

std::filesystem::path fresh_temp_dir(const std::string& label) {
    const auto dir = std::filesystem::temp_directory_path() /
                     ("vellum-sealed-fonts-" + label + "-" + std::to_string(current_process_id()));
    std::error_code ec;
    std::filesystem::remove_all(dir, ec);
    std::filesystem::create_directories(dir);
    return dir;
}

std::vector<unsigned char> read_test_font() {
    std::ifstream input(VELLUM_TEST_FONT_PATH, std::ios::binary);
    std::vector<unsigned char> bytes((std::istreambuf_iterator<char>(input)), {});
    return bytes;
}

void write_file(const std::filesystem::path& path, const std::string& text) {
    std::ofstream out(path, std::ios::binary);
    out << text;
}

bool register_embedded(Harness& h, const std::string& family, const std::string& name) {
    return h.js_string("registerEmbeddedFont('" + family + "', '" + name + "', 400, 700)") ==
           "true";
}

// A WOFF2 header (48 bytes) followed by a body no decoder can read, declaring
// `sfnt_size` decompressed bytes.
std::vector<unsigned char> synthetic_woff2(std::uint32_t sfnt_size, std::size_t body = 64) {
    std::vector<unsigned char> bytes(48 + body, 0x5a);
    bytes[0] = 'w';
    bytes[1] = 'O';
    bytes[2] = 'F';
    bytes[3] = '2';
    bytes[4] = 0x00; // flavor 0x00010000
    bytes[5] = 0x01;
    bytes[6] = 0x00;
    bytes[7] = 0x00;
    const auto length = static_cast<std::uint32_t>(bytes.size());
    for (int i = 0; i < 4; ++i)
        bytes[8 + i] = static_cast<unsigned char>(length >> (24 - 8 * i));
    bytes[12] = 0x00; // numTables 1
    bytes[13] = 0x01;
    for (int i = 0; i < 4; ++i)
        bytes[16 + i] = static_cast<unsigned char>(sfnt_size >> (24 - 8 * i));
    return bytes;
}

FRAMEWORK_TEST(empty_grant_registers_only_sealed_embedded_fonts) {
    const auto bytes = read_test_font();
    CHECK(bytes.size() > 1024);
    // Bytes that carry a font signature but do not parse, a container over the
    // shipped-font limit, and plain text: none may reach the registry.
    const std::vector<unsigned char> malformed{'O', 'T', 'T', 'O', 'n', 'o', 't',
                                               ' ', 'a', ' ', 'f', 'o', 'n', 't'};
    std::vector<unsigned char> oversized(view::kMaxShippedFontBytes + 1, 0);
    std::copy(bytes.begin(), bytes.end(), oversized.begin());
    static const char text[] = "plain text, not a font";
    // A real face whose last table record claims bytes past the end of the
    // file: the structural check refuses it whatever the platform parser does.
    auto overrun = bytes;
    if (overrun.size() > 12) {
        const std::size_t tables = (std::size_t(overrun[4]) << 8) | overrun[5];
        const std::size_t record = 12 + (tables - 1) * 16;
        for (std::size_t i = 0; i < 4 && record + 15 < overrun.size(); ++i)
            overrun[record + 12 + i] = 0x7f;
    }

    const auto script_dir = fresh_temp_dir("bridge");
    std::filesystem::create_directories(script_dir / "assets");
    // A real font beside the script that the panel did not seal.
    std::filesystem::copy_file(VELLUM_TEST_FONT_PATH, script_dir / "assets" / "unsealed.ttf");
    std::filesystem::copy_file(VELLUM_TEST_FONT_PATH, script_dir / "userfont-1");

    Harness h(view::CapabilitySet{});
    h.bridge.set_script_base_dir(script_dir);
    h.bridge.set_embedded_assets({
        view::WidgetBridge::EmbeddedAsset{"assets/sealed.ttf", bytes.data(), bytes.size()},
        view::WidgetBridge::EmbeddedAsset{"assets/malformed.ttf", malformed.data(),
                                          malformed.size()},
        view::WidgetBridge::EmbeddedAsset{"assets/oversized.ttf", oversized.data(),
                                          oversized.size()},
        view::WidgetBridge::EmbeddedAsset{"assets/overrun.ttf", overrun.data(), overrun.size()},
        view::WidgetBridge::EmbeddedAsset{"assets/text.ttf",
                                          reinterpret_cast<const unsigned char*>(text),
                                          sizeof(text) - 1},
    });
    CHECK(h.js_string("typeof registerEmbeddedFont") == "function");
    CHECK(h.js_string("typeof registerFont") == "undefined");

    const auto sealed = probe_family("sealed");
    CHECK(register_embedded(h, sealed, "assets/sealed.ttf"));
    CHECK(vellum::canvas::is_font_registered(sealed));
    const auto dotted = probe_family("dotted");
    CHECK(register_embedded(h, dotted, "./assets/sealed.ttf"));
    CHECK(vellum::canvas::is_font_registered(dotted));

    // Nothing outside the sealed set resolves: not a real font on disk beside
    // the script, a bare id, a climb out of it or back into it, an absolute
    // path or a file:// URL. Sealed bytes that are not a usable font never
    // reach the registry either.
    const auto disk_font = (script_dir / "assets" / "unsealed.ttf").generic_string();
    for (const auto& name : std::vector<std::string>{
             "assets/unsealed.ttf", "userfont-1", "../userfont-1", "assets/../assets/sealed.ttf",
             "assets/../../assets/sealed.ttf", "/etc/hosts", disk_font, "file://" + disk_font,
             "file://assets/sealed.ttf", "assets/malformed.ttf", "assets/oversized.ttf",
             "assets/overrun.ttf", "assets/text.ttf"}) {
        const auto family = probe_family("refused");
        const bool registered = register_embedded(h, family, name);
        if (registered || vellum::canvas::is_font_registered(family))
            std::fprintf(stderr, "  registered from '%s'\n", name.c_str());
        CHECK(!registered);
        CHECK(!vellum::canvas::is_font_registered(family));
    }
    std::error_code ec;
    std::filesystem::remove_all(script_dir, ec);
}

FRAMEWORK_TEST(font_validation_rejects_signature_only_containers) {
    const std::vector<std::uint8_t> signature_only{'O', 'T', 'T', 'O', 'n', 'o', 't',
                                                    ' ', 'a', ' ', 'f', 'o', 'n', 't'};
    CHECK(!vellum::canvas::validate_font_bytes(signature_only.data(), signature_only.size()));
    CHECK(!vellum::canvas::validate_font_bytes(nullptr, 0));
    const std::uint8_t woff[] = {'w', 'O', 'F', 'F'};
    CHECK(!view::has_font_container_signature(woff, sizeof(woff)));
}

FRAMEWORK_TEST(sealed_woff2_that_the_decoder_rejects_is_refused) {
    CHECK(vellum::canvas::woff2_decoder_available());
    // A decompression bomb declares a face far over the decoder's bound; a
    // malformed container declares a plausible size over a body that is not
    // WOFF2, declares none, or is cut short.
    const auto bomb = synthetic_woff2(512u * 1024u * 1024u);
    const auto garbage = synthetic_woff2(4096);
    const auto undeclared = synthetic_woff2(0);
    const std::vector<unsigned char> truncated(garbage.begin(), garbage.begin() + 18);

    Harness h(view::CapabilitySet{});
    h.bridge.set_embedded_assets({
        view::WidgetBridge::EmbeddedAsset{"assets/bomb.woff2", bomb.data(), bomb.size()},
        view::WidgetBridge::EmbeddedAsset{"assets/garbage.woff2", garbage.data(), garbage.size()},
        view::WidgetBridge::EmbeddedAsset{"assets/undeclared.woff2", undeclared.data(),
                                          undeclared.size()},
        view::WidgetBridge::EmbeddedAsset{"assets/truncated.woff2", truncated.data(),
                                          truncated.size()},
    });
    for (const char* name : {"assets/bomb.woff2", "assets/garbage.woff2",
                             "assets/undeclared.woff2", "assets/truncated.woff2"}) {
        const auto family = probe_family("woff2");
        const bool registered = register_embedded(h, family, name);
        if (registered)
            std::fprintf(stderr, "  registered from '%s'\n", name);
        CHECK(!registered);
        CHECK(!vellum::canvas::is_font_registered(family));
    }
}

FRAMEWORK_TEST(a_panel_cannot_rebind_a_family_another_owner_registered) {
    const auto bytes = read_test_font();
    const std::vector<view::WidgetBridge::EmbeddedAsset> sealed{
        view::WidgetBridge::EmbeddedAsset{"assets/face.ttf", bytes.data(), bytes.size()}};
    Harness a(view::CapabilitySet{}), b(view::CapabilitySet{}), a2(view::CapabilitySet{});
    const auto first_owner = probe_family("owner-a");
    a.bridge.set_storage_identity(first_owner);
    b.bridge.set_storage_identity(probe_family("owner-b"));
    a2.bridge.set_storage_identity(first_owner);
    for (auto* h : {&a, &b, &a2})
        h->bridge.set_embedded_assets(sealed);

    const auto family = probe_family("shared");
    CHECK(register_embedded(a, family, "assets/face.ttf"));
    // Another panel may not take the family over.
    CHECK(!register_embedded(b, family, "assets/face.ttf"));

    const auto case_variant = probe_family("case-variant");
    CHECK(register_embedded(a, case_variant, "assets/face.ttf"));
    bool sealed_display_name_preserved = false;
    for (const auto& registered : vellum::canvas::registered_typefaces_snapshot())
        sealed_display_name_preserved |= registered.family == case_variant;
    CHECK(sealed_display_name_preserved);
    auto lower_case_variant = case_variant;
    for (auto& character : lower_case_variant)
        character = static_cast<char>(std::tolower(static_cast<unsigned char>(character)));
    CHECK(!register_embedded(b, lower_case_variant, "assets/face.ttf"));

    const auto host_case_variant = probe_family("host-case-variant");
    CHECK(vellum::canvas::register_font(bytes.data(), bytes.size(), host_case_variant));
    bool host_display_name_preserved = false;
    for (const auto& registered : vellum::canvas::registered_typefaces_snapshot())
        host_display_name_preserved |= registered.family == host_case_variant;
    CHECK(host_display_name_preserved);
    auto host_lower_case_variant = host_case_variant;
    for (auto& character : host_lower_case_variant)
        character = static_cast<char>(std::tolower(static_cast<unsigned char>(character)));
    CHECK(!register_embedded(a, host_lower_case_variant, "assets/face.ttf"));

    // The owning panel adds faces, and another instance of it shares them.
    CHECK(register_embedded(a, family, "assets/face.ttf"));
    CHECK(register_embedded(a2, family, "assets/face.ttf"));

    // A family host code registered is not a panel's to rebind either.
    const auto host_family = probe_family("host");
    CHECK(vellum::canvas::register_font(bytes.data(), bytes.size(), host_family));
    CHECK(!register_embedded(a, host_family, "assets/face.ttf"));
}

FRAMEWORK_TEST(declared_font_weights_match_family_case_insensitively) {
    const auto scope = "widget-bridge-case-weight-" + std::to_string(current_process_id());
    vellum::canvas::declare_font_face_weight_range("MiXeD Family", 400, 400, scope);
    CHECK(vellum::canvas::declared_face_synthesizes_bold("mixed family", 700).value_or(false));
    CHECK(vellum::canvas::declared_face_synthesizes_bold("MIXED FAMILY", 700).value_or(false));
    vellum::canvas::clear_declared_font_face_weight_ranges(scope);
}

FRAMEWORK_TEST(anonymous_bridges_cannot_share_sealed_font_ownership) {
    const auto bytes = read_test_font();
    Harness a(view::CapabilitySet{}), b(view::CapabilitySet{});
    for (auto* h : {&a, &b})
        h->bridge.set_embedded_assets({{"face.ttf", bytes.data(), bytes.size()}});
    CHECK(a.bridge.storage_identity().empty());
    CHECK(b.bridge.storage_identity().empty());
    const auto family = probe_family("anonymous");
    CHECK(register_embedded(a, family, "face.ttf"));
    CHECK(!register_embedded(b, family, "face.ttf"));
    CHECK(register_embedded(a, family, "face.ttf"));
}

FRAMEWORK_TEST(anonymous_sessions_keep_private_font_ownership_across_reload) {
    const auto bytes = read_test_font();
    const auto family = probe_family("anonymous-session");
    view::ScriptedUiOptions options;
    options.script_source = "if (!registerEmbeddedFont('" + family +
        "', 'face.ttf')) throw new Error('owner lost');";
    options.embedded_assets = {{"face.ttf", bytes.data(), bytes.size()}};
    options.granted_capabilities = view::CapabilitySet{};
    options.enable_hot_reload = options.enable_theme_reload = false;
    view::View root_a, root_b;
    vellum::state::StateStore store_a, store_b;
    view::ScriptedUiSession a(root_a, store_a, options);
    std::string error;
    CHECK(a.load(&error));
    CHECK(a.reload(&error));
    options.script_source = "if (registerEmbeddedFont('" + family +
        "', 'face.ttf')) throw new Error('another owner accepted');";
    view::ScriptedUiSession b(root_b, store_b, options);
    CHECK(b.load(&error));
    CHECK(a.reload(&error));
}

class ReentrantDetach final : public view::View {
public:
    std::function<void()> detached;
    bool* destroyed = nullptr;
    ~ReentrantDetach() override { if (destroyed) *destroyed = true; }
    void on_detached() override { if (detached) detached(); }
};

FRAMEWORK_TEST(retired_native_detach_cannot_reenter_reload_or_destroy_its_bridge) {
    view::View root, other_root;
    vellum::state::StateStore store, other_store;
    view::ScriptedUiOptions options;
    options.script_source = "createLabel('label', 0, 0, 100, 20);";
    options.enable_theme_reload = false;
    view::ScriptedUiSession session(root, store, options), other(other_root, other_store, options);
    std::string error;
    CHECK(session.load(&error));
    CHECK(other.load(&error));
    bool destroyed = false, visited = false;
    auto native = std::make_unique<ReentrantDetach>();
    native->destroyed = &destroyed;
    native->detached = [&] {
        visited = true;
        CHECK(!session.poll(&error));
        CHECK(!session.reload(&error));
        CHECK(error.find("already active") != std::string::npos);
        CHECK(!destroyed);
        CHECK(other.reload(&error));
        CHECK(!destroyed);
    };
    root.add_child(std::move(native));
    CHECK(session.reload(&error));
    CHECK(visited && !destroyed);
    session.poll(&error);
    CHECK(destroyed);
    CHECK(session.reload(&error));
}

FRAMEWORK_TEST(rejected_candidate_focus_does_not_replace_another_editors_global_input) {
    Harness live, other;
    other.root.claim_input_focus();
    CHECK(view::View::global_input_focus() == &other.root);
    {
        view::View candidate;
        WidgetBridgeReloadTestAccess::seed(live.bridge, candidate);
        candidate.claim_input_focus();
        CHECK(view::View::global_input_focus() == &other.root);
    }
    CHECK(view::View::global_input_focus() == &other.root);
    view::View accepted;
    WidgetBridgeReloadTestAccess::seed(live.bridge, accepted);
    view::ScriptEngine engine;
    view::WidgetBridge bridge(engine, accepted, live.store);
    accepted.claim_input_focus();
    WidgetBridgeReloadTestAccess::prepare(bridge, live.root);
    live.bridge.clear_for_realm_replacement();
    WidgetBridgeReloadTestAccess::publish(bridge, live.root);
    CHECK(view::View::global_input_focus() == &live.root);
}

FRAMEWORK_TEST(root_host_callbacks_and_gestures_survive_script_handler_replacement) {
    Harness live;
    live.root.set_id("editor");
    int clicks = 0, focus = 0;
    live.root.on_click = [&] { ++clicks; };
    live.root.on_focus_event = [&](bool, auto) { ++focus; };
    live.root.add_gesture_recognizer(std::make_unique<view::TapRecognizer>());
    auto* host_gesture = live.root.gesture_recognizer_at(0);
    view::View candidate;
    WidgetBridgeReloadTestAccess::seed(live.bridge, candidate);
    view::ScriptEngine engine;
    view::WidgetBridge bridge(engine, candidate, live.store);
    bridge.load_script("registerTapGesture('editor'); registerGesture('editor');"
                       "on('editor', 'gesturestart', function() { setOpacity('editor', 0.3); });");
    CHECK(candidate.gesture_recognizer_count() == 1);
    WidgetBridgeReloadTestAccess::prepare(bridge, live.root);
    live.root.on_click();
    CHECK(clicks == 1);
    live.bridge.clear_for_realm_replacement();
    WidgetBridgeReloadTestAccess::publish(bridge, live.root);
    live.root.on_click();
    live.root.on_focus_event(true, view::FocusCause::programmatic);
    CHECK(clicks == 2 && focus == 1);
    CHECK(live.root.gesture_recognizer_count() == 2);
    CHECK(live.root.gesture_recognizer_at(0) == host_gesture);
    view::GestureEvent event;
    event.phase = view::GesturePhase::began;
    live.root.on_gesture_cb(event);
    CHECK(std::abs(live.root.opacity() - 0.3f) < 1e-5f);
    bridge.clear_for_realm_replacement();
    CHECK(live.root.gesture_recognizer_count() == 1);
    CHECK(live.root.gesture_recognizer_at(0) == host_gesture);
}

FRAMEWORK_TEST(candidate_fonts_register_only_after_acceptance_and_menu_calls_reject) {
    const auto bytes = read_test_font();
    const auto rejected_family = probe_family("rejected-candidate");
    const auto accepted_family = probe_family("accepted-candidate");
    view::View root;
    vellum::state::StateStore store;
    view::ScriptedUiOptions options;
    options.enable_theme_reload = false;
    options.embedded_assets = {{"face.ttf", bytes.data(), bytes.size()}};
    options.script_source =
        "createLabel('label', 0, 0, 100, 20); var mode = fontMode('');"
        "if (mode === 'reject') { registerEmbeddedFont('" + rejected_family +
        "', 'face.ttf'); throw Error('reject font'); }"
        "if (mode === 'accept') registerEmbeddedFont('" + accepted_family + "', 'face.ttf');"
        "if (mode === 'menu') { try { showContextMenu('[]', 0, 0); } catch (_) {} }";
    view::ScriptedUiSession session(root, store, options);
    std::string mode = "initial", error;
    auto query = [&](std::string_view) { return mode; };
    session.attach_native_message_handler("fontMode", query, query);
    CHECK(session.load(&error));
    auto* old = session.bridge();
    mode = "reject";
    CHECK(!session.reload(&error));
    CHECK(session.bridge() == old);
    CHECK(!vellum::canvas::is_font_registered(rejected_family));
    Harness other(view::CapabilitySet{});
    other.bridge.set_embedded_assets({{"face.ttf", bytes.data(), bytes.size()}});
    CHECK(register_embedded(other, rejected_family, "face.ttf"));
    mode = "menu";
    CHECK(!session.reload(&error));
    CHECK(error.find("native context menu") != std::string::npos);
    CHECK(session.bridge() == old);
    mode = "accept";
    CHECK(session.reload(&error));
    CHECK(vellum::canvas::is_font_registered(accepted_family));
    CHECK(!register_embedded(other, accepted_family, "face.ttf"));
}

class ResetTestPort final : public view::ScriptInspectorPort {
public:
    static inline std::function<std::string(EvaluationDeadline)> reset;
    void attach(view::ScriptEngine*) override {}
    void detach() override {}
    bool pump() override { return false; }
    void set_post_evaluation_reset(std::function<std::string(EvaluationDeadline)> cb) override {
        reset = std::move(cb);
    }
    std::string run_pending_post_evaluation_reset() override { return {}; }
};

std::unique_ptr<view::ScriptInspectorPort> make_reset_test_port() {
    return std::make_unique<ResetTestPort>();
}

class ThrowingInspectorPort final : public view::ScriptInspectorPort {
public:
    static inline bool reject_next = false;
    static inline int reject_count = 0;
    static inline std::function<void(view::ScriptEngine*)> during_attach;
    static inline view::ScriptEngine* attached = nullptr;
    void attach(view::ScriptEngine* engine) override {
        if (reject_count == 1) {
            --reject_count;
            throw std::runtime_error("inspector restoration refused");
        }
        attached = engine;
        if (reject_count > 1) {
            --reject_count;
            throw std::runtime_error("inspector candidate refused");
        }
        if (std::exchange(reject_next, false)) throw std::runtime_error("inspector refused");
        if (during_attach) during_attach(engine);
    }
    void detach() override { attached = nullptr; }
    bool pump() override { return false; }
    void set_post_evaluation_reset(std::function<std::string(EvaluationDeadline)>) override {}
    std::string run_pending_post_evaluation_reset() override { return {}; }
};

std::unique_ptr<view::ScriptInspectorPort> make_throwing_inspector_port() {
    return std::make_unique<ThrowingInspectorPort>();
}

FRAMEWORK_TEST(reload_restores_the_old_inspector_after_attachment_throws) {
    struct FactoryGuard {
        view::ScriptInspectorPortFactory previous = view::script_inspector_port_factory();
        ~FactoryGuard() { view::set_script_inspector_port_factory(previous); }
    } guard;
    view::set_script_inspector_port_factory(make_throwing_inspector_port);
    vellum::state::StateStore store;
    store.add_parameter({.id = 3, .name = "Gain", .range = {0.0f, 1.0f, 0.5f}});
    view::View root;
    root.set_bounds({0, 0, 300, 200});
    view::ScriptedUiOptions options;
    options.script_source = "createLabel('old', 0, 0, 100, 20);"
                            "setParam('Gain', 0.75);"
                            "if (getParam('Gain') !== 0.75) throw Error('overlay read failed');";
    options.enable_hot_reload = false;
    options.enable_theme_reload = false;
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    store.set_normalized(3, 0.25f);
    auto* old = session.bridge();
    auto* engine = ThrowingInspectorPort::attached;
    auto* label = old->widget("old");
    ThrowingInspectorPort::reject_next = true;
    CHECK(!session.reload(&error));
    CHECK(error.find("inspector refused") != std::string::npos);
    CHECK(session.bridge() == old && old->widget("old") == label);
    CHECK(ThrowingInspectorPort::attached == engine);
    CHECK(std::abs(store.get_normalized(3) - 0.25f) < 1e-5f);
    old->load_script("setText('old', 'usable');");
    CHECK(dynamic_cast<view::Label*>(label)->text() == "usable");
    ThrowingInspectorPort::reject_count = 2;
    CHECK(!session.reload(&error));
    CHECK(ThrowingInspectorPort::attached == nullptr);
    CHECK(session.bridge() == old);
    CHECK(session.reload(&error));
    CHECK(std::abs(store.get_normalized(3) - 0.75f) < 1e-5f);
}

FRAMEWORK_TEST(deadline_recovery_reuses_last_good_sealed_fonts) {
    const auto dir = fresh_temp_dir("recovery");
    std::filesystem::copy_file(VELLUM_TEST_FONT_PATH, dir / "face.ttf");
    const auto family = probe_family("recovery");
    write_file(dir / "ui.js", "if (!registerEmbeddedFont('" + family +
        "', 'face.ttf')) throw new Error('last good font lost');");
    view::ScriptedUiOptions options;
    options.script_path = dir / "ui.js";
    options.granted_capabilities = view::CapabilitySet{};
    options.enable_hot_reload = options.enable_theme_reload = false;
    view::View root;
    vellum::state::StateStore store;
    struct FactoryGuard {
        view::ScriptInspectorPortFactory previous = view::script_inspector_port_factory();
        FactoryGuard() {
            view::set_script_inspector_port_factory(make_reset_test_port);
        }
        ~FactoryGuard() {
            view::set_script_inspector_port_factory(previous);
            ResetTestPort::reset = {};
        }
    } guard;
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    CHECK(vellum::canvas::is_font_registered(family));
    // An ordinary failed reload must not replace the successful asset snapshot.
    std::filesystem::remove(dir / "face.ttf");
    CHECK(!session.reload(&error));
    CHECK(static_cast<bool>(ResetTestPort::reset));
    if (ResetTestPort::reset) {
        const auto reset_error = ResetTestPort::reset(
            std::chrono::steady_clock::now() + std::chrono::seconds(2));
        if (!reset_error.empty()) std::fprintf(stderr, "  reset error: %s\n", reset_error.c_str());
        CHECK(reset_error.empty());
    }
    std::filesystem::remove_all(dir);
}

FRAMEWORK_TEST(basename_script_path_seals_fonts_from_current_directory) {
    const auto dir = fresh_temp_dir("basename");
    std::filesystem::copy_file(VELLUM_TEST_FONT_PATH, dir / "face.ttf");
    const auto family = probe_family("basename");
    write_file(dir / "ui.js", "if (!registerEmbeddedFont('" + family +
        "', 'face.ttf')) throw new Error('sibling font missing');");
    struct CurrentDirectoryGuard {
        std::filesystem::path previous = std::filesystem::current_path();
        ~CurrentDirectoryGuard() { std::filesystem::current_path(previous); }
    } guard;
    std::filesystem::current_path(dir);
    view::ScriptedUiOptions options;
    options.script_path = "ui.js";
    options.granted_capabilities = view::CapabilitySet{};
    options.enable_hot_reload = options.enable_theme_reload = false;
    view::View root;
    vellum::state::StateStore store;
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    CHECK(vellum::canvas::is_font_registered(family));
    std::filesystem::current_path(guard.previous);
    std::filesystem::remove_all(dir);
}

constexpr auto kGoodBodyShader = "half4 main(float2 p) { return half4(1, 0, 0, 1); }";

FRAMEWORK_TEST(path_shader_validation_precedes_command_recording) {
    Harness h;
    h.bridge.load_script("createCanvas('panel', '');");
    auto* widget = dynamic_cast<view::CanvasWidget*>(h.bridge.widget("panel"));
    if (!widget) throw std::runtime_error("Missing script canvas");
    const auto count = widget->command_count();
    const auto refusal = [&](const std::string& source, const std::string& uniforms) {
        return h.js_string("canvasFillPathWithShader('panel', 0, " + source + ", " + uniforms + ").error");
    };
    CHECK(refusal("'x'.repeat(65537)", "{}") == "path-shader-source-too-large");
    CHECK(refusal("'é'.repeat(32769)", "{}") == "path-shader-source-too-large");
    CHECK(refusal("'bad'", "{['x'.repeat(65)]:1}") == "path-shader-uniform-name-too-long");
    CHECK(refusal("'bad'", "{first:1, ['x'.repeat(65)]:1}") == "path-shader-uniform-name-too-long");
    CHECK(refusal("'bad'", "{first:1, resolution:[1,2]}") == "path-shader-resolution-reserved");
    CHECK(refusal("'bad'", "{first:1, later:[1,'bad']}") == "Expected numeric path shader uniform later");
    CHECK(refusal("'bad'", "(() => {let u={}; for(let i=0;i<65;i++)u['u'+i]=1; return u;})()")
          == "path-shader-too-many-uniforms");
    CHECK(refusal("'uniform float2 resolution; half4 main(float2 p){return half4(resolution,0,1);}'",
                  "{resolution:[1,2]}") == "path-shader-resolution-reserved");
    CHECK(h.js_string("canvasFillPathWithShader('panel', 0, 'invalid', {}).success") == "false");
    const std::string shader = "uniform float3 tint; half4 main(float2 p) { return half4(tint, 1); }";
    const auto fill = [&](const std::string& uniforms) {
        return h.js_string("canvasFillPathWithShader('panel', 1, '" + shader + "', " + uniforms + ").success");
    };
    CHECK(fill("{tint:[1,0]}") == "false");
    CHECK(fill("{typo:[1,0,0]}") == "false");
    CHECK(fill("{tint:[1,'zero',0]}") == "false");
    CHECK(widget->command_count() == count);
    CHECK(fill("{tint:[1,0,0]}") == "true");
    if (widget->command_count() != count + 1) throw std::runtime_error("Missing path command");
    const auto& cmd = widget->commands().back();
    CHECK(cmd.type == view::CanvasDrawCmd::Type::fill_path);
    CHECK(cmd.int_val == 1);
    CHECK(cmd.shader_sksl == shader);
    CHECK(cmd.shader_uniforms.size() == 1 && cmd.shader_uniforms.front().count == 3);

    const std::string path = "uniform float2 value; half4 main(float2 p) { return half4(value,0,1); }";
    CHECK(h.js_string("canvasFillPathWithShader('panel', 0, '" + path + "', {value:1}).success") == "false");
    CHECK(widget->command_count() == count + 1);
    CHECK(h.js_string("canvasFillPathWithShader('panel', 0, '" + path + "', {value:[0.25,0.75]}).success") == "true");
    CHECK(widget->command_count() == count + 2);
    const auto& values = widget->commands().back().shader_uniforms;
    CHECK(values.size() == 1 && values.front().name == "value" && values.front().count == 2 &&
          values.front().v[0] == .25f && values.front().v[1] == .75f);
}

FRAMEWORK_TEST(shader_replacements_validate_before_publishing) {
    Harness h;
    h.bridge.load_script("createKnob('dial', 0, 0, 100, 80);");
    auto* widget = h.bridge.widget("dial");
    auto* host = dynamic_cast<view::CustomShaderHost*>(widget);
    if (!host) throw std::runtime_error("Expected a shader-capable knob");
    CHECK(h.js_string(std::string("setWidgetShader('dial', `") + kGoodBodyShader +
                      "`).success") == "true");
    CHECK(host->custom_shader() == kGoodBodyShader);

    struct Rejection {
        const char* sksl;
        const char* diagnostic;
    };
    for (const auto& rejection : {
             Rejection{"half4 main(float2 p) { return ; }", "error"},
             Rejection{"uniform float4 resolution; half4 main(float2 p) { return half4(resolution); }",
                       "wrong type or size"},
             Rejection{"uniform int value; half4 main(float2 p) { return half4(float(value)); }",
                       "wrong type or size"},
             Rejection{"uniform float value[1]; half4 main(float2 p) { return half4(value[0]); }",
                       "wrong type or size"},
             Rejection{"uniform shader missing; half4 main(float2 p) { return missing.eval(p); }",
                       "Missing or incompatible"},
             Rejection{"uniform float4 huge[4097]; half4 main(float2 p) { return half4(huge[4096]); }",
                       "exceeds 64 KiB"},
         }) {
        const auto call = std::string("setWidgetShader('dial', `") + rejection.sksl +
                          "`, {reach: 7})";
        CHECK(h.js_string(call + ".error").find(rejection.diagnostic) != std::string::npos);
        CHECK(host->custom_shader() == kGoodBodyShader);
        CHECK(host->shader_reach() == 0);
    }

    const std::string set_effect = R"(spec => setViewEffect('dial', JSON.stringify({
        type: 'sksl', ...spec
    })))";
    const auto call = [&](const std::string& spec) { return "(" + set_effect + ")(" + spec + ")"; };
    CHECK(h.js_string(call(R"({source: `uniform shader content; uniform float2 offset;
        half4 main(float2 p) { return content.eval(p + offset); }`, uniforms: {offset: [1, 0]}})") +
        ".success") == "true");
    const auto good_effect = widget->effect();
    CHECK(good_effect != nullptr);
    CHECK(h.js_string(call(R"({source: `uniform shader content; uniform shader other;
        half4 main(float2 p) { return content.eval(p) * other.eval(p); }`})") +
        ".error").find("exactly one child") != std::string::npos);
    CHECK(h.js_string(call(R"({source: `half4 main(float2 p) { return half4(1); }`})") +
        ".error").find("named 'content'") != std::string::npos);
    CHECK(h.js_string(call(R"({source: `uniform shader content; uniform float2 offset;
        half4 main(float2 p) { return content.eval(p + offset); }`, uniforms: {offset: 1}})") +
        ".error").find("wrong type or size") != std::string::npos);
    CHECK(h.js_string(call(R"({source: `uniform shader content; uniform float4 tint;
        half4 main(float2 p) { return content.eval(p) * tint; }`, uniforms: {tint: [1,1,1,1,1]}})") +
        ".error").find("1 to 4 values") != std::string::npos);
    CHECK(widget->effect() == good_effect);
}

FRAMEWORK_TEST(runtime_effect_cache_bounds_compiled_sources_before_binding) {
    vellum::canvas::RuntimeEffectCacheStorage<std::shared_ptr<int>> cache;
    const auto retained = std::make_shared<int>(1);
    CHECK(cache.retain("original", retained) == retained);
    CHECK(cache.retain("original", std::make_shared<int>(2)) == retained);

    // Successful compiles occupy the cache before any binding is attempted.
    for (int i = 0; i < 64; ++i)
        cache.retain("unique source " + std::to_string(i), retained);
    CHECK(!cache.find("original"));
    CHECK(cache.find("unique source 63") == retained);

    // Exhaust the byte budget without approaching the entry limit.
    const std::string padding(768 * 1024, ' ');
    for (int i = 0; i < 3; ++i)
        cache.retain(padding + std::to_string(i), retained);
    CHECK(!cache.find(padding + "0"));
    CHECK(cache.find(padding + "2") == retained);
    const std::string too_large(2 * 1024 * 1024 + 1, ' ');
    CHECK(cache.retain(too_large, retained) == retained);
    CHECK(!cache.find(too_large));
}

class ReloadHook final : public view::View {
public:
    std::function<void()> restore, attach;
    bool save_reload_state(std::string& blob) const override { blob = "saved"; return true; }
    bool restore_reload_state(std::string_view) override { if (restore) restore(); return true; }
    void set_window_host(view::WindowHost* host) override {
        view::View::set_window_host(host);
        if (attach) attach();
    }
};

FRAMEWORK_TEST(candidate_attachment_gestures_keep_symmetric_store_leases) {
    Harness live;
    live.store.add_parameter({.id = 1, .name = "Gain", .range = {0, 1, 0.5f}});
    int begins = 0, ends = 0;
    live.store.set_gesture_callbacks([&](auto) { ++begins; }, [&](auto) { ++ends; });
    view::View candidate;
    WidgetBridgeReloadTestAccess::seed(live.bridge, candidate);
    view::ScriptEngine engine;
    auto bridge = WidgetBridgeReloadTestAccess::staged(engine, candidate, live.store);
    bridge->load_script("createKnob('a', 0, 0, 40, 40); bindWidgetToParam('a', 'Gain');"
                        "createKnob('b', 40, 0, 40, 40); bindWidgetToParam('b', 'Gain');");
    auto* a = dynamic_cast<view::Knob*>(bridge->widget("a"));
    auto* b = dynamic_cast<view::Knob*>(bridge->widget("b"));
    CHECK(a != nullptr && b != nullptr);
    if (!a || !b) return;
    auto hook = std::make_unique<ReloadHook>();
    auto* attachment = hook.get();
    candidate.add_child(std::move(hook));
    attachment->attach = [&] { a->on_gesture_begin(); b->on_gesture_begin(); };
    WidgetBridgeReloadTestAccess::prepare(*bridge, live.root);
    CHECK(begins == 0 && ends == 0 && live.store.open_gesture_count() == 0);
    attachment->attach = {};
    live.bridge.clear_for_realm_replacement();
    WidgetBridgeReloadTestAccess::publish(*bridge, live.root);
    CHECK(WidgetBridgeReloadTestAccess::accept(*bridge));
    CHECK(begins == 1 && ends == 0 && live.store.open_gesture_count() == 1);
    a->on_gesture_end();
    CHECK(ends == 0 && live.store.open_gesture_count() == 1);
    b->on_gesture_end();
    CHECK(ends == 1 && live.store.open_gesture_count() == 0);
    a->on_gesture_begin();
    a->on_gesture_end();
    CHECK(begins == 2 && ends == 2 && live.store.open_gesture_count() == 0);
}

FRAMEWORK_TEST(rejected_attachment_gestures_cannot_release_a_live_knob) {
    Harness live;
    live.store.add_parameter({.id = 1, .name = "Gain", .range = {0, 1, 0.5f}});
    int begins = 0, ends = 0;
    live.store.set_gesture_callbacks([&](auto) { ++begins; }, [&](auto) { ++ends; });
    live.bridge.load_script("createKnob('live', 0, 0, 40, 40); bindWidgetToParam('live', 'Gain');");
    auto* knob = dynamic_cast<view::Knob*>(live.bridge.widget("live"));
    CHECK(knob != nullptr);
    if (!knob) return;
    knob->on_gesture_begin();
    for (bool retire : {false, true}) {
        view::View candidate;
        WidgetBridgeReloadTestAccess::seed(live.bridge, candidate);
        view::ScriptEngine engine;
        auto bridge = WidgetBridgeReloadTestAccess::staged(engine, candidate, live.store);
        bridge->load_script("createKnob('rejected', 0, 0, 40, 40); bindWidgetToParam('rejected', 'Gain');");
        auto* rejected = dynamic_cast<view::Knob*>(bridge->widget("rejected"));
        CHECK(rejected != nullptr);
        if (!rejected) return;
        auto hook = std::make_unique<ReloadHook>();
        auto* attachment = hook.get();
        candidate.add_child(std::move(hook));
        attachment->attach = [&] {
            rejected->on_gesture_begin();
            throw std::runtime_error("gesture attachment rejected");
        };
        bool failed = false;
        try { WidgetBridgeReloadTestAccess::prepare(*bridge, live.root); }
        catch (const std::runtime_error&) { failed = true; }
        CHECK(failed);
        CHECK(begins == 1 && ends == 0);
        attachment->attach = {};
        if (retire) bridge->clear_for_realm_replacement();
        bridge.reset();
        live.store.flush_deferred_gesture_releases();
        CHECK(begins == 1 && ends == 0 && live.store.open_gesture_count() == 1);
        CHECK(live.bridge.widget("live") == knob);
    }
    knob->on_gesture_end();
    CHECK(ends == 1 && live.store.open_gesture_count() == 0);
}

FRAMEWORK_TEST(empty_candidate_focus_is_private_and_publishes_to_the_empty_root) {
    view::View detached;
    detached.claim_input_focus();
    Harness live;
    live.root.set_id("editor");
    live.root.set_focusable(true);
    for (bool accept : {false, true}) {
        view::View candidate;
        WidgetBridgeReloadTestAccess::seed(live.bridge, candidate);
        view::ScriptEngine engine;
        auto bridge = WidgetBridgeReloadTestAccess::staged(engine, candidate, live.store);
        bridge->load_script("if (!setFocus('editor')) throw Error('empty root focus refused');");
        CHECK(candidate.child_count() == 0);
        CHECK(candidate.interaction().focused_input == &candidate);
        CHECK(detached.interaction().focused_input == &detached);
        CHECK(view::View::global_input_focus() == &detached);
        if (accept) {
            WidgetBridgeReloadTestAccess::prepare(*bridge, live.root);
            live.bridge.clear_for_realm_replacement();
            WidgetBridgeReloadTestAccess::publish(*bridge, live.root);
            CHECK(live.root.child_count() == 0);
            CHECK(live.root.interaction().focused_input == &live.root);
            CHECK(view::focused_input_under_root(live.root) == &live.root);
            CHECK(view::View::global_input_focus() == &live.root);
        }
    }
    CHECK(detached.interaction().focused_input == &detached);
    detached.release_input_focus();
}

FRAMEWORK_TEST(root_pointer_capture_replaces_old_ids_and_preserves_moved_children) {
    Harness live;
    live.root.set_pointer_capture(7);
    for (bool accept : {false, true}) {
        view::View candidate;
        WidgetBridgeReloadTestAccess::seed(live.bridge, candidate);
        view::ScriptEngine engine;
        auto bridge = WidgetBridgeReloadTestAccess::staged(engine, candidate, live.store);
        candidate.set_pointer_capture(9);
        bridge->load_script("createPanel('child', '');");
        auto* child = bridge->widget("child");
        CHECK(child != nullptr);
        if (!child) return;
        child->set_pointer_capture(11);
        WidgetBridgeReloadTestAccess::prepare(*bridge, live.root);
        CHECK(live.root.has_pointer_capture(7));
        CHECK(!live.root.has_pointer_capture(9));
        CHECK(!candidate.has_pointer_capture(7));
        CHECK(candidate.has_pointer_capture(9));
        if (accept) {
            live.bridge.clear_for_realm_replacement();
            WidgetBridgeReloadTestAccess::publish(*bridge, live.root);
            CHECK(!live.root.has_pointer_capture(7));
            CHECK(live.root.has_pointer_capture(9));
            CHECK(child->parent() == &live.root && child->has_pointer_capture(11));
            live.root.release_pointer_capture(9);
            child->release_pointer_capture(11);
            CHECK(!live.root.has_pointer_capture(9) && !child->has_pointer_capture(11));
        }
    }
}

FRAMEWORK_TEST(shader_errors_remain_sticky_through_restore_attachment_and_inspector) {
    struct FactoryGuard {
        view::ScriptInspectorPortFactory previous = view::script_inspector_port_factory();
        ~FactoryGuard() {
            ThrowingInspectorPort::during_attach = {};
            view::set_script_inspector_port_factory(previous);
        }
    } guard;
    view::set_script_inspector_port_factory(make_throwing_inspector_port);
    view::View root;
    vellum::state::StateStore store;
    view::ScriptedUiOptions options;
    options.enable_theme_reload = false;
    options.script_source = "createKnob('dial', 0, 0, 100, 80); installHook('');";
    view::ScriptedUiSession session(root, store, options);
    int phase = 0;
    const auto invalid_then_valid = std::string("setWidgetShader('dial', 'not a shader');") +
        "setWidgetShader('dial', `" + kGoodBodyShader + "`);";
    auto install = [&](std::string_view) {
        if (auto* bridge = WidgetBridgeReloadTestAccess::candidate()) {
            auto hook = std::make_unique<ReloadHook>();
            auto* pointer = hook.get();
            hook->set_id("hook");
            WidgetBridgeReloadTestAccess::add(*bridge, std::move(hook));
            auto fail = [bridge, invalid_then_valid] {
                WidgetBridgeReloadTestAccess::evaluate(*bridge, invalid_then_valid);
            };
            if (phase == 1) pointer->restore = fail;
            if (phase == 2) pointer->attach = fail;
        }
        return std::string("ok");
    };
    session.attach_native_message_handler("installHook", install, install);
    std::string error;
    CHECK(session.load(&error));
    auto hook = std::make_unique<ReloadHook>();
    hook->set_id("hook");
    WidgetBridgeReloadTestAccess::add(*session.bridge(), std::move(hook));
    auto* old = session.bridge();
    for (phase = 1; phase <= 3; ++phase) {
        ThrowingInspectorPort::during_attach = phase == 3
            ? std::function<void(view::ScriptEngine*)>([&](auto* engine) {
                auto* candidate = WidgetBridgeReloadTestAccess::candidate();
                if (candidate && WidgetBridgeReloadTestAccess::uses(*candidate, engine))
                    engine->evaluate(invalid_then_valid);
            }) : std::function<void(view::ScriptEngine*)>{};
        CHECK(!session.reload(&error));
        CHECK(!error.empty());
        CHECK(session.bridge() == old);
        old->load_script("setOpacity('dial', 0.7);");
        CHECK(std::abs(old->widget("dial")->opacity() - 0.7f) < 1e-5f);
    }
    phase = 0;
    ThrowingInspectorPort::during_attach = {};
    CHECK(session.reload(&error));
    CHECK(session.bridge() != old);
}

FRAMEWORK_TEST(shader_reload_storm_keeps_submitting_the_last_good_shader) {
    namespace canvas = vellum::canvas;
    const auto dir = fresh_temp_dir("shader-reload");
    const auto path = dir / "ui.js";
    const std::string prefix = "createKnob('dial', 0, 0, 100, 80); setWidgetShader('dial', `";
    auto write_shader = [&](const std::string& shader) { write_file(path, prefix + shader + "`);"); };
    write_shader(kGoodBodyShader);

    vellum::dataplane::ValueChannelSet channels;
    CHECK(channels.declare_vector("scope", {}, 0.25f) != nullptr);
    CHECK(channels.declare_vector("otherScope", {}, 0.0f) != nullptr);
    CHECK(channels.declare_scalar("level", {}, 0.5f) != nullptr);
    view::ScriptedUiOptions options;
    options.value_channels = &channels;
    options.script_path = path;
    options.enable_hot_reload = options.enable_theme_reload = false;
    view::View root;
    root.set_bounds({0, 0, 100, 80});
    vellum::state::StateStore store;
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    if (!session.load(&error)) throw std::runtime_error(error);
    const auto shader_query = [](std::string_view) { return std::string(R"({"ok":true})"); };
    session.attach_native_message_handler("shaderHost", shader_query, shader_query);

    auto check_draw = [&](const std::string& shader) {
        if (!session.bridge()) throw std::runtime_error("Reload lost the live widget bridge");
        auto* widget = session.bridge()->widget("dial");
        auto* host = dynamic_cast<view::CustomShaderHost*>(widget);
        if (!host) throw std::runtime_error("Reload lost the live knob");
        CHECK(host->custom_shader() == shader);
        canvas::RecordingCanvas recorder;
        widget->paint_all(recorder);
        const auto& commands = recorder.commands();
        CHECK(std::any_of(commands.begin(), commands.end(), [&](const auto& command) {
            return command.type == canvas::DrawCommand::Type::draw_sksl && command.text == shader;
        }));
    };

    std::string last_good = kGoodBodyShader;
    check_draw(last_good);
    for (int i = 0; i < 12; ++i) {
        auto* live_bridge = session.bridge();
        write_shader("uniform float3 resolution; half4 main(float2 p) { return half4(resolution, 1); }");
        error.clear();
        CHECK(!session.reload(&error));
        CHECK(error.find("wrong type or size") != std::string::npos);
        CHECK(session.bridge() == live_bridge);
        check_draw(last_good);

        write_shader("half4 main(float2 p) { return unknown_" + std::to_string(i) + "; }");
        error.clear();
        CHECK(!session.reload(&error));
        CHECK(error.find("unknown_" + std::to_string(i)) != std::string::npos);
        CHECK(session.bridge() == live_bridge);
        check_draw(last_good);

        last_good = "half4 main(float2 p) { return half4(0, 0." + std::to_string(i + 1) +
                    ", 0, 1); }";
        write_shader(last_good);
        error.clear();
        CHECK(session.reload(&error));
        check_draw(last_good);
    }
    auto* live_bridge = session.bridge();
    auto* live_knob = live_bridge->widget("dial");
    for (const auto& condition : {"getRootSize().width > 0", "JSON.parse(shaderHost('{}')).ok"}) {
        write_file(path, std::string("createKnob('dial', 0, 0, 100, 80); if (") +
                         condition + ") { setOpacity('', 0.25);"
                         "setWidgetShader('dial', `half4 main(float2 p) { return live_only; }`); }");
        error.clear();
        CHECK(!session.reload(&error));
        CHECK(error.find("live_only") != std::string::npos);
        CHECK(session.bridge() == live_bridge);
        CHECK(root.child_count() == 1 && root.child_at(0) == live_knob);
        CHECK(root.opacity() == 1.0f);
        check_draw(last_good);
    }

    const std::string uniform_shader =
        "uniform float level; half4 main(float2 p) { return half4(level); }";
    const std::string setup = prefix + uniform_shader + "`);";
    const std::string valid_binding = "bindWidgetShaderUniform('dial', 'level', 'value:level');";
    write_file(path, setup + valid_binding);
    CHECK(session.reload(&error));
    check_draw(uniform_shader);
    live_bridge = session.bridge();
    for (const auto& api : {"bindWidgetShaderUniform", "bindShaderUniform"}) {
        write_file(path, setup + api + "('dial', 'level', 'value:absent');");
        error.clear();
        CHECK(!session.reload(&error));
        CHECK(!error.empty());
        CHECK(session.bridge() == live_bridge);
        const auto* host = dynamic_cast<view::CustomShaderHost*>(session.bridge()->widget("dial"));
        CHECK(host && host->shader_uniform_bound("level"));
    }

    const std::string scope_shader =
        "uniform shader otherScope; half4 main(float2 p) { return otherScope.eval(p); }";
    const std::string create = "createKnob('dial', 0, 0, 100, 80);";
    const std::string setter = "if (!setWidgetShader('dial', `" + scope_shader +
                               "`).success) throw Error('setter failed');";
    const std::string bind = "if (!bindWidgetShaderScope('dial', 'value:otherScope').success)"
                             " throw Error('binding failed');";
    for (const auto& calls : {bind + setter, setter + bind}) {
        write_file(path, create + calls + "setOpacity('', 0.5);");
        error.clear();
        CHECK(session.reload(&error));
        check_draw(scope_shader);
        CHECK(root.opacity() == 0.5f);
    }

    live_bridge = session.bridge();
    write_file(path, create + setter);
    error.clear();
    CHECK(!session.reload(&error));
    CHECK(error.find("requires a scope binding") != std::string::npos);
    CHECK(session.bridge() == live_bridge);
    check_draw(scope_shader);
    std::filesystem::remove_all(dir);
}

FRAMEWORK_TEST(directory_switch_does_not_reuse_same_timestamp_font_bytes) {
    const auto first = fresh_temp_dir("cache-first");
    const auto second = fresh_temp_dir("cache-second");
    std::filesystem::copy_file(VELLUM_TEST_FONT_PATH, first / "face.ttf");
    write_file(second / "face.ttf", "not a font");
    std::filesystem::last_write_time(second / "face.ttf",
                                    std::filesystem::last_write_time(first / "face.ttf"));
    const auto family_a = probe_family("cache-first");
    const auto family_b = probe_family("cache-second");
    write_file(first / "ui.js", "if (!registerEmbeddedFont('" + family_a +
        "', 'face.ttf')) throw new Error('positive control failed');");
    write_file(second / "ui.js", "if (registerEmbeddedFont('" + family_b +
        "', 'face.ttf')) throw new Error('stale bytes reused');");
    view::ScriptedUiOptions options;
    options.script_path = first / "ui.js";
    options.granted_capabilities = view::CapabilitySet{};
    options.enable_hot_reload = options.enable_theme_reload = false;
    view::View root;
    vellum::state::StateStore store;
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    CHECK(vellum::canvas::is_font_registered(family_a));
    CHECK(session.reload_from(second / "ui.js", &error));
    CHECK(!vellum::canvas::is_font_registered(family_b));
    std::filesystem::remove_all(first);
    std::filesystem::remove_all(second);
}

FRAMEWORK_TEST(in_place_font_change_with_same_timestamp_is_reloaded) {
    const auto dir = fresh_temp_dir("cache-content");
    std::filesystem::copy_file(VELLUM_TEST_FONT_PATH, dir / "face.ttf");
    const auto first = probe_family("cache-content-first");
    const auto second = probe_family("cache-content-second");
    write_file(dir / "ui.js", "if (!registerEmbeddedFont('" + first +
        "', 'face.ttf')) throw new Error('positive control failed');");
    view::ScriptedUiOptions options;
    options.script_path = dir / "ui.js";
    options.granted_capabilities = view::CapabilitySet{};
    options.enable_hot_reload = options.enable_theme_reload = false;
    view::View root;
    vellum::state::StateStore store;
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    CHECK(vellum::canvas::is_font_registered(first));

    const auto stamp = std::filesystem::last_write_time(dir / "face.ttf");
    auto replacement = read_test_font();
    replacement[0] = 'x';
    {
        std::ofstream out(dir / "face.ttf", std::ios::binary | std::ios::trunc);
        out.write(reinterpret_cast<const char*>(replacement.data()),
                  static_cast<std::streamsize>(replacement.size()));
    }
    std::filesystem::last_write_time(dir / "face.ttf", stamp);
    write_file(dir / "ui.js", "if (registerEmbeddedFont('" + second +
        "', 'face.ttf')) throw new Error('stale bytes reused');");
    CHECK(session.reload(&error));
    CHECK(!vellum::canvas::is_font_registered(second));
    std::filesystem::remove_all(dir);
}

FRAMEWORK_TEST(font_snapshots_release_obsolete_revisions_after_realm_retirement) {
    const auto dir = fresh_temp_dir("snapshot-lifetime");
    std::filesystem::copy_file(VELLUM_TEST_FONT_PATH, dir / "face.ttf");
    write_file(dir / "ui.js", ";");
    view::ScriptedUiOptions options;
    options.script_path = dir / "ui.js";
    options.enable_hot_reload = options.enable_theme_reload = false;
    view::View root;
    vellum::state::StateStore store;
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    if (!session.bridge()) return;
    const auto* asset = session.bridge()->embedded_asset("face.ttf");
    CHECK(asset && asset->owned_bytes);
    if (!asset || !asset->owned_bytes) return;
    std::weak_ptr<const std::vector<unsigned char>> previous = asset->owned_bytes;
    // An external snapshot has the same ownership behavior as a retained bridge.
    auto retained = *asset;
    CHECK(session.reload(&error));
    CHECK(session.bridge()->embedded_asset("face.ttf")->owned_bytes == previous.lock());
    auto stamp = std::filesystem::last_write_time(dir / "face.ttf");
    for (int revision = 0; revision < 3; ++revision) {
        stamp += std::chrono::seconds(1);
        std::filesystem::last_write_time(dir / "face.ttf", stamp);
        CHECK(session.reload(&error));
        session.poll(&error);
        if (revision == 0) {
            CHECK(!previous.expired());
            CHECK(retained.data[0] == retained.owned_bytes->at(0));
            retained = {};
        }
        CHECK(previous.expired());
        previous = session.bridge()->embedded_asset("face.ttf")->owned_bytes;
        CHECK(!previous.expired());
    }
    std::filesystem::remove_all(dir);
}

FRAMEWORK_TEST(ordinary_font_sealing_bounds_entries_that_fail_font_filters) {
    const auto dir = fresh_temp_dir("enumeration-budget");
    write_file(dir / "ui.js", "");
    // Empty candidates do not count against the accepted-font count or byte
    // limits. The entry budget must stop the walk even when these are skipped.
    for (int i = 0; i < 5000; ++i)
        write_file(dir / (std::to_string(i) + ".ttf"), "");
    const auto entries = [&] {
        std::vector<std::string> names;
        for (const auto& entry : std::filesystem::directory_iterator(dir))
            if (entry.path().extension() == ".ttf")
                names.push_back(entry.path().filename().generic_string());
        return names;
    };
    const auto names = entries();
    CHECK(names.size() == 5000);
    if (names.size() != 5000)
        return;
    const auto bytes = read_test_font();
    for (const auto& name : {names.front(), names.back()}) {
        std::ofstream out(dir / name, std::ios::binary);
        out.write(reinterpret_cast<const char*>(bytes.data()), bytes.size());
    }
    const auto first = probe_family("bounded-first");
    const auto last = probe_family("bounded-last");
    write_file(dir / "ui.js", "if (!registerEmbeddedFont('" + first + "', '" +
        names.front() + "')) throw new Error('positive control missing');" +
        "if (registerEmbeddedFont('" + last + "', '" + names.back() +
        "')) throw new Error('entry budget exceeded');");
    // Updating existing files leaves the fixture's observed directory order
    // intact; no particular filesystem sort order is assumed.
    CHECK(entries() == names);
    view::ScriptedUiOptions options;
    options.script_path = dir / "ui.js";
    options.granted_capabilities = view::CapabilitySet{};
    options.enable_hot_reload = options.enable_theme_reload = false;
    view::View root;
    vellum::state::StateStore store;
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    CHECK(vellum::canvas::is_font_registered(first));
    CHECK(!vellum::canvas::is_font_registered(last));
    std::filesystem::remove_all(dir);
}

FRAMEWORK_TEST(a_path_backed_session_seals_the_fonts_beside_its_script) {
    const auto dir = fresh_temp_dir("session");
    const auto outside = fresh_temp_dir("session-outside");
    std::filesystem::create_directories(dir / "assets");
    std::filesystem::create_directories(dir / "build");
    std::filesystem::copy_file(VELLUM_TEST_FONT_PATH, dir / "assets" / "face.ttf");
    std::filesystem::copy_file(VELLUM_TEST_FONT_PATH, outside / "elsewhere.ttf");
    // A build tree beside the script is not part of the panel.
    write_file(dir / "build" / "CMakeCache.txt", "");
    std::filesystem::copy_file(VELLUM_TEST_FONT_PATH, dir / "build" / "face.ttf");
    std::error_code ec;
    std::filesystem::create_symlink(outside / "elsewhere.ttf", dir / "assets" / "escape.ttf", ec);
    CHECK(!ec);

    const auto sealed = probe_family("path-sealed");
    const auto marker = probe_family("path-no-fs");
    const auto escaped = probe_family("path-escaped");
    const auto built = probe_family("path-build");
    const auto script = [&](const std::string& family) {
        return "registerEmbeddedFont('" + family + "', 'assets/face.ttf', 400, 400);\n"
               "registerEmbeddedFont('" + escaped + "', 'assets/escape.ttf', 400, 400);\n"
               "registerEmbeddedFont('" + built + "', 'build/face.ttf', 400, 400);\n"
               "if (typeof registerFont === 'undefined') registerEmbeddedFont('" + marker +
               "', 'assets/face.ttf', 400, 400);\n";
    };
    write_file(dir / "ui.js", script(sealed));

    view::View root;
    root.set_bounds({0, 0, 320, 240});
    vellum::state::StateStore store;
    view::ScriptedUiOptions options;
    options.script_path = dir / "ui.js";
    options.enable_hot_reload = false;
    options.enable_theme_reload = false;
    options.granted_capabilities = view::CapabilitySet{};
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    if (!error.empty())
        std::fprintf(stderr, "  load error: %s\n", error.c_str());
    // No Filesystem grant and no registerFont: the face came from sealed bytes.
    CHECK(vellum::canvas::is_font_registered(sealed));
    CHECK(vellum::canvas::is_font_registered(marker));
    // A symlink that leaves the directory and a build tree are not sealed.
    CHECK(!vellum::canvas::is_font_registered(escaped));
    CHECK(!vellum::canvas::is_font_registered(built));

    // A reload seals the files again for the new realm.
    const auto reloaded = probe_family("path-reloaded");
    write_file(dir / "ui.js", script(reloaded));
    CHECK(session.reload(&error));
    CHECK(vellum::canvas::is_font_registered(reloaded));
    CHECK(!vellum::canvas::is_font_registered(escaped));

    std::filesystem::remove_all(dir, ec);
    std::filesystem::remove_all(outside, ec);
}

FRAMEWORK_TEST(codegen_registers_a_font_beside_the_script_by_its_sealed_name) {
    view::DesignIR ir;
    ir.root.type = "frame";
    view::IRAssetRef asset;
    asset.asset_id = "userfont-1";
    asset.local_path = "assets/0123abcd.ttf";
    ir.asset_manifest.assets.push_back(asset);
    view::IRFontAsset fa;
    fa.family = "Sealed Grotesk";
    fa.weight = 400;
    fa.weight_max = 700;
    fa.asset_id = "userfont-1";
    fa.resolved_path = "assets/0123abcd.ttf";
    ir.font_family_assets.push_back(fa);

    CHECK(view::sealed_font_asset_name(ir, fa) == "assets/0123abcd.ttf");
    const auto js = view::generate_pulp_js(ir);
    CHECK(js.find("if (typeof registerEmbeddedFont === 'function') registerEmbeddedFont("
                  "'Sealed Grotesk', 'assets/0123abcd.ttf', 400, 700);") != std::string::npos);
    // The manifest id is not an embedded file name and never reaches the call.
    CHECK(js.find("'userfont-1'") == std::string::npos);
    // A sealed face emits no Filesystem-gated call.
    CHECK(js.find("registerFont") == std::string::npos);

    // A face reachable only by an absolute path keeps the gated fallback.
#ifdef _WIN32
    const std::string face = "C:/design/pack/clash.ttf";  // Not absolute without a drive.
#else
    const std::string face = "/design/pack/clash.ttf";
#endif
    auto absolute = ir;
    absolute.asset_manifest.assets[0].local_path = face;
    absolute.font_family_assets[0].resolved_path = face;
    CHECK(view::sealed_font_asset_name(absolute, absolute.font_family_assets[0]).empty());
    const auto absolute_js = view::generate_pulp_js(absolute);
    CHECK(absolute_js.find("registerEmbeddedFont") == std::string::npos);
    CHECK(absolute_js.find("if (typeof registerFont === 'function') registerFont('Sealed "
                           "Grotesk', '" + face + "', 400, 700);") !=
          std::string::npos);

    // Names that are not script-relative are never offered as sealed.
    for (const char* unsafe : {"../assets/0123abcd.ttf", "assets/../../x.ttf",
                               "file://assets/x.ttf", "/etc/hosts", "C:/fonts/x.ttf"}) {
        auto probe = ir;
        probe.asset_manifest.assets.clear();
        probe.font_family_assets[0].resolved_path = unsafe;
        const bool offered = !view::sealed_font_asset_name(probe, probe.font_family_assets[0]).empty();
        if (offered)
            std::fprintf(stderr, "  sealed name offered for '%s'\n", unsafe);
        CHECK(!offered);
    }
    // A leading ./ normalizes to the embedded name.
    auto dotted = ir;
    dotted.asset_manifest.assets[0].local_path = "./assets/0123abcd.ttf";
    CHECK(view::sealed_font_asset_name(dotted, dotted.font_family_assets[0]) ==
          "assets/0123abcd.ttf");

    auto woff = ir;
    woff.asset_manifest.assets[0].local_path = "assets/0123abcd.woff";
    woff.font_family_assets[0].resolved_path = "assets/0123abcd.woff";
    CHECK(view::sealed_font_asset_name(woff, woff.font_family_assets[0]).empty());
    const auto woff_js = view::generate_pulp_js(woff);
    CHECK(woff_js.find("registerEmbeddedFont") == std::string::npos);
    CHECK(woff_js.find("registerFont") == std::string::npos);
}

FRAMEWORK_TEST(reloadable_reads_still_require_their_capabilities) {
    Harness h(view::CapabilitySet{});
    CHECK(h.js_string("typeof storageGetItem") == "undefined");
    CHECK(h.js_string("typeof __loadAssetSync__") == "undefined");
    CHECK(h.js_string("typeof loadFont") == "undefined");
}

FRAMEWORK_TEST(top_level_read_apis_survive_script_reload) {
    const auto dir = fresh_temp_dir("reload-reads");
    write_file(dir / "asset.txt", "reload asset");
    const std::string script =
        "if (__loadAssetSync__('asset.txt').text !== 'reload asset' || "
        "    storageGetItem('answer') !== '' || !loadFont('asset.txt') || loadFont('missing.ttf'))"
        "    throw new Error('unexpected read result');";
    write_file(dir / "ui.js", script);

    view::View root;
    vellum::state::StateStore store;
    view::ScriptedUiOptions options;
    options.script_path = dir / "ui.js";
    options.granted_capabilities = view::CapabilitySet::all();
    options.enable_hot_reload = options.enable_theme_reload = false;
    view::ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    write_file(dir / "ui.js", script + "setOpacity('', 0.5);");
    CHECK(session.reload(&error));
    CHECK(root.opacity() == 0.5f);

    for (const auto* effect : {"storageSetItem('answer', 'changed')", "storageRemoveItem('answer')",
                               "registerFont('test', 'asset.txt')"}) {
        write_file(dir / "ui.js", script + "try { " + effect + "; } catch (e) {}");
        CHECK(!session.reload(&error));
        CHECK(error.find("effectful capability") != std::string::npos);
        CHECK(root.opacity() == 0.5f);
    }
    std::filesystem::remove_all(dir);
}

FRAMEWORK_TEST(native_click_reaches_the_script_toggle_handler) {
    Harness h;
    h.bridge.load_script("globalThis.flips = [];"
                         "createToggle('mute', 20, 40, 60, 30);"
                         "on('mute', 'toggle', function (on) { flips.push(on); });");

    auto* toggle = dynamic_cast<view::Toggle*>(h.bridge.widget("mute"));
    CHECK(toggle != nullptr);
    CHECK(!toggle->is_on());

    h.root.simulate_click({50, 55});
    CHECK(toggle->is_on());
    CHECK(h.js_string("flips.join(',')") == "1");

    h.root.simulate_click({50, 55});
    CHECK(!toggle->is_on());
    CHECK(h.js_string("flips.join(',')") == "1,0");
}

FRAMEWORK_TEST(parameter_callback_repaints_an_unmarked_style_change_once) {
    int repaints = 0;
    view::ScriptEngine engine;
    view::View root;
    vellum::state::StateStore store;
    store.add_parameter({.id = 7, .name = "Gain", .range = {0.0f, 1.0f, 0.5f}});
    view::WidgetBridge bridge(engine, root, store);
    bridge.load_script("onParamChanged('Gain', function() { setOpacity('', 0.25); });");
    bridge.set_repaint_callback([&] { ++repaints; });
    store.set_value(7, 0.75f);
    store.pump_listeners();
    bridge.service_frame_callbacks();
    CHECK(root.opacity() == 0.25f);
    CHECK(repaints == 1);
    bridge.service_frame_callbacks();
    CHECK(repaints == 1);
}

FRAMEWORK_TEST(event_callback_repaints_once_per_publication) {
    int repaints = 0;
    vellum::dataplane::ValueChannelSet channels;
    auto* events = channels.declare_events("changes");
    CHECK(events != nullptr);
    if (!events) return;
    Harness h;
    h.bridge.set_value_channels(&channels);
    h.bridge.load_script("bindEvents('value:changes', function() { setOpacity('', 0.75); });");
    h.bridge.set_repaint_callback([&] { ++repaints; });
    const vellum::dataplane::ValueEvent event{};
    events->publish(&event, 1);
    h.bridge.service_frame_callbacks();
    CHECK(h.root.opacity() == 0.75f);
    CHECK(repaints == 1);
    h.bridge.service_frame_callbacks();
    CHECK(repaints == 1);
}

FRAMEWORK_TEST(timer_repaints_once_and_idle_frames_stay_quiet) {
    int repaints = 0;
    Harness h;
    h.bridge.load_script("setTimeout(function() { setOpacity('', 0.5); }, 0);");
    h.bridge.set_repaint_callback([&] { ++repaints; });
    h.bridge.service_frame_callbacks();
    CHECK(h.root.opacity() == 0.5f);
    CHECK(repaints == 1);
    h.bridge.service_frame_callbacks();
    CHECK(repaints == 1);
}

FRAMEWORK_TEST(a_frame_request_does_not_cover_an_unmarked_change_on_another_widget) {
    struct Host final : view::WindowHost {
        void show() override {}
        void hide() override {}
        bool is_visible() const override { return false; }
        void repaint() override {}
        void set_close_callback(std::function<void()>) override {}
        void run_event_loop() override {}
    } host;
    Harness h;
    h.root.set_window_host(&host);
    h.bridge.load_script(R"(
        createLabel('second', 120, 30, 50, 20);
        globalThis.ran = false;
        setTimeout(function() {
            setOpacity('second', 0.5);
            requestAnimationFrame(function() { ran = true; });
        }, 0);
    )");
    host.clear_pending_dirty();
    host.mark_dirty({0, 0, 20, 20});
    CHECK(!host.pending_repaint_is_full());
    h.bridge.service_frame_callbacks();
    CHECK(h.js_string("ran") == "true");
    CHECK(h.bridge.widget("second")->opacity() == 0.5f);
    CHECK(host.pending_repaint_is_full());

    // A frame alone must still preserve bounded damage.
    host.clear_pending_dirty();
    host.mark_dirty({0, 0, 20, 20});
    h.engine.evaluate("requestAnimationFrame(function() {});");
    h.bridge.service_frame_callbacks();
    CHECK(!host.pending_repaint_is_full());
    CHECK(host.has_pending_dirty_bounds());
    h.root.set_window_host(nullptr);
}

FRAMEWORK_TEST(timer_closing_the_editor_does_not_request_a_repaint) {
    int repaints = 0;
    Harness h;
    h.engine.register_function("closeEditor", [&](choc::javascript::ArgumentList) {
        h.engine.close();
        return choc::value::Value();
    });
    h.bridge.load_script("setTimeout(function() { setOpacity('', 0.5); closeEditor(); }, 0);");
    h.bridge.set_repaint_callback([&] { ++repaints; });
    h.bridge.service_frame_callbacks();
    CHECK(h.engine.closed());
    CHECK(repaints == 0);
}

FRAMEWORK_TEST(click_outside_the_toggle_does_not_reach_the_handler) {
    Harness h;
    h.bridge.load_script("globalThis.flips = [];"
                         "createToggle('mute', 20, 40, 60, 30);"
                         "on('mute', 'toggle', function (on) { flips.push(on); });");

    h.root.simulate_click({300, 250});
    CHECK(h.js_string("flips.length") == "0");
}

FRAMEWORK_TEST(an_unsized_script_toggle_takes_its_own_size) {
    Harness h;
    h.root.flex().direction = view::FlexDirection::column;
    h.bridge.load_script("createRow('row', '');"
                         "setFlex('row', 'align_items', 'center');"
                         "createToggle('plain', 'row');"
                         "createToggle('captioned', 'row');"
                         "setLabel('captioned', 'Bypass');"
                         "createToggle('sized', 'row');"
                         "setFlex('sized', 'width', 54);"
                         "setFlex('sized', 'height', 30);");
    h.root.layout_children();

    // Unsized, a toggle used to lay out at 0x0 and paint as a dot.
    auto* plain = h.bridge.widget("plain");
    CHECK(plain != nullptr);
    CHECK(plain->bounds().width == 36.0f);
    CHECK(plain->bounds().height == 20.0f);
    auto* captioned = h.bridge.widget("captioned");
    CHECK(captioned != nullptr);
    CHECK(captioned->bounds().width == 36.0f);
    CHECK(captioned->bounds().height == 20.0f + view::Toggle::kCaptionStrip);
    auto* sized = h.bridge.widget("sized");
    CHECK(sized != nullptr);
    CHECK(sized->bounds().width == 54.0f);
    CHECK(sized->bounds().height == 30.0f);
}

FRAMEWORK_TEST(native_focus_transfer_notifies_target_and_ancestors) {
    view::View root;
    root.set_bounds({0, 0, 200, 100});
    auto child = std::make_unique<view::View>();
    child->set_id("focus-target");
    child->set_focusable(true);
    auto* target = child.get();
    root.add_child(std::move(child));
    int focus = 0;
    int focusin = 0;
    int blur = 0;
    int focusout = 0;
    target->on_focus_event = [&](bool gained, view::FocusCause) {
        gained ? ++focus : ++blur;
    };
    root.on_descendant_focus_event = [&](view::View&, bool gained, view::FocusCause) {
        gained ? ++focusin : ++focusout;
    };
    CHECK(view::transfer_input_focus(root, target, view::FocusCause::keyboard));
    CHECK(target->focus_visible());
    CHECK(focus == 1);
    CHECK(focusin == 1);
    CHECK(view::transfer_input_focus(root, nullptr, view::FocusCause::keyboard) == false);
    CHECK(blur == 1);
    CHECK(focusout == 1);
}

FRAMEWORK_TEST(native_focus_transfer_reaches_real_widget_bridge) {
    Harness h;
    h.bridge.load_script(
        "globalThis.focusSeen = []; globalThis.focusInSeen = [];"
        "globalThis.blurSeen = []; globalThis.focusOutSeen = [];"
        "var parent = document.createElement('div'); parent.id = 'focus-parent';"
        "var target = document.createElement('input'); target.id = 'focus-target';"
        "target.addEventListener('focus', function () {"
            "focusSeen.push({visible: target._focusVisible, cause: target._focusCause});"
        "});"
        "target.addEventListener('focusin', function () { focusInSeen.push(1); });"
        "target.addEventListener('blur', function () { blurSeen.push(1); });"
        "target.addEventListener('focusout', function () { focusOutSeen.push(1); });"
        "document.body.appendChild(parent); parent.appendChild(target);"
        "var style = document.createElement('style');"
        "style.textContent = '#focus-parent:focus-within { color: red; }';"
        "document.body.appendChild(style);");

    auto* target = h.bridge.widget(h.js_string("target._id"));
    auto* parent = h.bridge.widget(h.js_string("parent._id"));
    CHECK(target != nullptr);
    CHECK(parent != nullptr);

    CHECK(view::transfer_input_focus(h.root, target, view::FocusCause::keyboard));
    CHECK(h.js_string("focusSeen.length") == "1");
    CHECK(h.js_string("focusInSeen.length") == "1");
    CHECK(h.js_string("focusSeen[0].visible") == "true");
    CHECK(h.js_string("focusSeen[0].cause") == "keyboard");
    CHECK(h.js_string("document.querySelector('#focus-parent:focus-within') === parent") == "true");
    CHECK(h.js_string("document.getElementById('focus-parent').style.color") == "red");

    CHECK(!view::transfer_input_focus(h.root, nullptr, view::FocusCause::programmatic));
    CHECK(h.js_string("blurSeen.length") == "1");
    CHECK(h.js_string("focusOutSeen.length") == "1");
    CHECK(h.js_string("document.querySelector('#focus-parent:focus-within') === null") == "true");

    CHECK(view::transfer_input_focus(h.root, target, view::FocusCause::pointer));
    CHECK(h.js_string("focusSeen.length") == "2");
    CHECK(h.js_string("focusInSeen.length") == "2");
    CHECK(h.js_string("focusSeen[1].visible") == "false");
    CHECK(h.js_string("focusSeen[1].cause") == "pointer");
    CHECK(!view::transfer_input_focus(h.root, nullptr, view::FocusCause::pointer));
    CHECK(h.js_string("blurSeen.length") == "2");
    CHECK(h.js_string("focusOutSeen.length") == "2");
}

FRAMEWORK_TEST(element_focus_and_blur_cover_native_and_fallback_paths) {
    Harness h;
    h.bridge.load_script(
        "globalThis.nativeFocus = 0; globalThis.nativeBlur = 0;"
        "globalThis.fallbackFocus = 0; globalThis.fallbackBlur = 0;"
        "var nativeEl = document.createElement('input'); nativeEl.id = 'native-focus';"
        "nativeEl.addEventListener('focus', function () { nativeFocus++; });"
        "nativeEl.addEventListener('blur', function () { nativeBlur++; });"
        "var disabledEl = document.createElement('input'); disabledEl.id = 'disabled-focus';"
        "disabledEl.disabled = true;"
        "disabledEl.addEventListener('focus', function () { fallbackFocus++; });"
        "disabledEl.addEventListener('blur', function () { fallbackBlur++; });"
        "document.body.appendChild(nativeEl); document.body.appendChild(disabledEl);");

    h.engine.evaluate("nativeEl.focus()");
    CHECK(h.js_string("nativeFocus") == "1");
    h.engine.evaluate("nativeEl.blur()");
    CHECK(h.js_string("nativeBlur") == "1");

    h.engine.evaluate("disabledEl.focus()");
    CHECK(h.js_string("fallbackFocus") == "1");
    h.engine.evaluate("disabledEl.blur()");
    CHECK(h.js_string("fallbackBlur") == "1");
}

FRAMEWORK_TEST(disabled_focus_target_leaves_existing_focus_unchanged) {
    view::View root;
    root.set_bounds({0, 0, 200, 100});
    auto focused = std::make_unique<view::View>();
    focused->set_focusable(true);
    auto* focused_ptr = focused.get();
    auto disabled = std::make_unique<view::View>();
    disabled->set_focusable(true);
    disabled->set_enabled(false);
    auto* disabled_ptr = disabled.get();
    root.add_child(std::move(focused));
    root.add_child(std::move(disabled));

    CHECK(view::transfer_input_focus(root, focused_ptr));
    CHECK(view::focused_input_under_root(root) == focused_ptr);
    CHECK(view::transfer_input_focus(root, disabled_ptr));
    CHECK(view::focused_input_under_root(root) == focused_ptr);
}

FRAMEWORK_TEST(failing_script_throws_and_keeps_the_built_tree) {
    Harness h;
    h.bridge.load_script("createLabel('kept', 0, 0, 50, 20);");

    bool threw = false;
    try {
        h.bridge.load_script("createLabel('partial', 0, 30, 50, 20); missingFunction();");
    } catch (const std::runtime_error& error) {
        threw = std::string(error.what()).find("missingFunction") != std::string::npos;
    }
    CHECK(threw);
    CHECK(h.bridge.widget("kept") != nullptr);
    CHECK(h.bridge.widget("partial") != nullptr);
    CHECK(h.root.child_count() == 2);
}

FRAMEWORK_TEST(sealed_font_registration_has_a_process_quota) {
    const auto bytes = read_test_font();
    Harness h(view::CapabilitySet{});
    h.bridge.set_embedded_assets({{"assets/face.ttf", bytes.data(), bytes.size()}});
    bool refused = false;
    for (int i = 0; i < 300; ++i) {
        if (!register_embedded(h, probe_family("quota-" + std::to_string(i)),
                               "assets/face.ttf")) {
            refused = true;
            break;
        }
    }
    CHECK(refused);
}

FRAMEWORK_TEST(endless_script_recursion_is_a_script_error) {
    // The engine has to stop before the thread's own stack ends. A Windows
    // thread has 1MB by default, so a limit of 1MB crashed the process there.
    Harness h;
    bool threw = false;
    try {
        h.engine.evaluate("(function again() { return again() + 1; })()");
    } catch (const std::exception&) {
        threw = true;
    }
    CHECK(threw);
    CHECK(h.js_string("1 + 1") == "2");
}

FRAMEWORK_TEST(a_dispatch_nested_past_the_depth_cap_is_refused_and_reported) {
    Harness h;
    h.bridge.load_script(R"(
        globalThis.runs = 0;
        globalThis.errors_before = __pulpDispatchErrorCount__;
        on('w1', 'click', function () {
            runs += 1;
            __dispatch__('w1', 'click', {});
        });
    )");

    // The handler re-dispatches its own event, so without a cap it recurses
    // until the engine's stack check stops it, or, where that check is not
    // compiled in, until the C stack is exhausted.
    h.engine.evaluate("__dispatch__('w1', 'click', {})");

    CHECK(h.js_string("typeof __pulpMaxDispatchDepth__") == "number");
    CHECK(h.js_string("runs") == "32");
    CHECK(h.js_string("__pulpDispatchErrorCount__ - errors_before") == "1");
    CHECK(h.js_string("__pulpLastDispatchError__.indexOf('dispatch nested more than') >= 0") ==
          "true");
    CHECK(h.js_string("__pulpDispatchDepth__") == "0");
}

FRAMEWORK_TEST(dispatch_on_callbacks_preserve_their_strictness_receiver) {
    Harness h;
    h.bridge.load_script(R"(
        globalThis.strictReceiver = 'unset';
        globalThis.sloppyReceiver = 'unset';
        on('w1', 'strict', function () {
            'use strict';
            strictReceiver = this;
        });
        on('w1', 'sloppy', function () {
            sloppyReceiver = this;
        });
    )");

    h.engine.evaluate("__dispatch__('w1', 'strict', {})");
    h.engine.evaluate("__dispatch__('w1', 'sloppy', {})");

    CHECK(h.js_string("strictReceiver === undefined") == "true");
    CHECK(h.js_string("sloppyReceiver === globalThis") == "true");
}

#if defined(_MSC_VER)
#define FRAMEWORK_TEST_NOINLINE __declspec(noinline)
#else
#define FRAMEWORK_TEST_NOINLINE __attribute__((noinline))
#endif

// ASan's frames are several times larger.
#if defined(__SANITIZE_ADDRESS__)
constexpr std::size_t kSmallStack = 1024 * 1024;
#elif defined(__has_feature)
#if __has_feature(address_sanitizer)
constexpr std::size_t kSmallStack = 1024 * 1024;
#else
constexpr std::size_t kSmallStack = 256 * 1024;
#endif
#else
constexpr std::size_t kSmallStack = 256 * 1024;
#endif

// Runs `body` with at least `bytes` of this thread's stack already in use.
template <typename Body>
FRAMEWORK_TEST_NOINLINE void with_stack_used(std::size_t bytes, const Body& body) {
    volatile char used[16 * 1024];
    used[0] = 1;
    if (bytes > sizeof(used)) with_stack_used(bytes - sizeof(used), body);
    else body();
    used[sizeof(used) - 1] = used[0];
}

FRAMEWORK_TEST(nested_dispatches_fit_after_the_host_used_part_of_the_stack) {
    // A plug-in host chooses the thread and calls in from its own frames. A
    // Windows thread has 1MB by default; a quarter of that is gone here.
    with_stack_used(256 * 1024, [] {
        Harness h;
        h.bridge.load_script(R"(
            globalThis.runs = 0;
            globalThis.errors_before = __pulpDispatchErrorCount__;
            on('w1', 'click', function () {
                runs += 1;
                __dispatch__('w1', 'click', {});
            });
        )");
        h.engine.evaluate("__dispatch__('w1', 'click', {})");
        CHECK(h.js_string("runs") == "32");
        CHECK(h.js_string("__pulpDispatchErrorCount__ - errors_before") == "1");
        CHECK(h.js_string("__pulpLastDispatchError__.indexOf('dispatch nested more than') >= 0") ==
              "true");

        bool threw = false;
        try {
            h.engine.evaluate("(function again() { return again() + 1; })()");
        } catch (const std::exception&) {
            threw = true;
        }
        CHECK(threw);
    });
}

// Runs `body` on a thread with `bytes` of stack and waits for it. `body` must
// not throw.
void on_thread_with_stack(std::size_t bytes, std::function<void()> body) {
#if defined(_WIN32)
    const auto entry = [](void* context) -> DWORD {
        (*static_cast<std::function<void()>*>(context))();
        return 0;
    };
    HANDLE thread = CreateThread(nullptr, bytes, entry, &body, STACK_SIZE_PARAM_IS_A_RESERVATION,
                                 nullptr);
    CHECK(thread != nullptr);
    if (thread == nullptr) return;
    CHECK(WaitForSingleObject(thread, INFINITE) == WAIT_OBJECT_0);
    CloseHandle(thread);
#else
    pthread_attr_t attributes;
    pthread_t thread;
    CHECK(pthread_attr_init(&attributes) == 0);
    CHECK(pthread_attr_setstacksize(&attributes, bytes) == 0);
    const auto entry = [](void* context) -> void* {
        (*static_cast<std::function<void()>*>(context))();
        return nullptr;
    };
    const bool started = pthread_create(&thread, &attributes, entry, &body) == 0;
    CHECK(started);
    if (started) CHECK(pthread_join(thread, nullptr) == 0);
    pthread_attr_destroy(&attributes);
#endif
}

FRAMEWORK_TEST(a_thread_with_little_stack_gets_a_script_error) {
    // An early script error is right where the stack is this small. Ending the
    // process is not.
    const auto recurse = [] {
        bool threw = false;
        try {
            view::ScriptEngine engine;
            engine.evaluate("(function again() { return again() + 1; })()");
        } catch (const std::exception&) {
            threw = true;
        }
        CHECK(threw);
    };
    on_thread_with_stack(kSmallStack, recurse);
    on_thread_with_stack(kSmallStack, [&] { with_stack_used(kSmallStack / 4, recurse); });
    on_thread_with_stack(kSmallStack, [&] { with_stack_used(kSmallStack / 8 * 5, recurse); });

    // The dispatch may stop before its cap of 32 here, but it has to report why
    // and leave the engine usable.
    on_thread_with_stack(kSmallStack, [] {
        try {
            Harness h;
            h.bridge.load_script(R"(
                globalThis.runs = 0;
                on('w1', 'click', function () {
                    runs += 1;
                    __dispatch__('w1', 'click', {});
                });
            )");
            h.engine.evaluate("__dispatch__('w1', 'click', {})");
            CHECK(h.js_string("runs > 0 && runs <= 32") == "true");
            CHECK(h.js_string("__pulpDispatchErrorCount__ > 0") == "true");
            CHECK(h.js_string("__pulpDispatchDepth__") == "0");
            CHECK(h.js_string("1 + 1") == "2");
        } catch (const std::exception& error) {
            // Setting up the bridge has to fit, or nothing above was checked.
            std::printf("  the bridge failed on a small stack: %s\n", error.what());
            CHECK(false);
        }
    });
}

FRAMEWORK_TEST(a_nested_callback_only_dispatch_past_the_depth_cap_is_refused) {
    Harness h;
    h.bridge.load_script(R"(
        globalThis.runs = 0;
        globalThis.errors_before = __pulpDispatchErrorCount__;
        on('w1', 'click', function () {
            runs += 1;
            __dispatchCallbackOnly__('w1', 'click', {});
        });
    )");

    h.engine.evaluate("__dispatchCallbackOnly__('w1', 'click', {})");

    CHECK(h.js_string("runs") == "32");
    CHECK(h.js_string("__pulpDispatchErrorCount__ - errors_before") == "1");
    CHECK(h.js_string("__pulpDispatchDepth__") == "0");
}

FRAMEWORK_TEST(an_error_hook_that_dispatches_cannot_reenter_the_depth_cap) {
    Harness h;
    h.bridge.load_script(R"(
        globalThis.runs = 0;
        globalThis.hook_calls = 0;
        globalThis.errors_before = __pulpDispatchErrorCount__;
        globalThis.__dispatchError__ = function (id, eventName, text) {
            hook_calls += 1;
            __dispatch__('w1', 'click', {});
        };
        on('w1', 'click', function () {
            runs += 1;
            __dispatch__('w1', 'click', {});
        });
    )");

    // The refusal reports through the hook while the depth is still at the
    // cap, so a hook that dispatches must not be able to start another report.
    h.engine.evaluate("__dispatch__('w1', 'click', {})");

    CHECK(h.js_string("runs") == "32");
    CHECK(h.js_string("hook_calls") == "1");
    CHECK(h.js_string("__pulpDispatchErrorCount__ - errors_before") == "1");
    CHECK(h.js_string("__pulpDispatchDepth__") == "0");

    // The guard is released once the report returns: a later overflow reports
    // again.
    h.engine.evaluate("__dispatch__('w1', 'click', {})");
    CHECK(h.js_string("hook_calls") == "2");
}

FRAMEWORK_TEST(shallow_nested_dispatch_still_runs_every_level) {
    Harness h;
    h.bridge.load_script(R"(
        globalThis.runs = 0;
        globalThis.errors_before = __pulpDispatchErrorCount__;
        on('w1', 'click', function () {
            runs += 1;
            if (runs < 4) __dispatch__('w1', 'click', {});
        });
    )");

    h.engine.evaluate("__dispatch__('w1', 'click', {})");

    CHECK(h.js_string("runs") == "4");
    CHECK(h.js_string("__pulpDispatchErrorCount__ - errors_before") == "0");
}

// An open dropdown keeps its popup rectangle while its combo, or an ancestor,
// is hidden. Hosts route input to the popup only through
// enabled_open_popup_in, which must apply the same visibility rule hit testing
// does, so a hidden combo's popup takes no clicks or wheel events.
struct OpenCombo {
    view::View root;
    view::View* group = nullptr;
    view::ComboBox* combo = nullptr;

    OpenCombo() {
        root.set_bounds({0, 0, 200, 100});
        auto owned_group = std::make_unique<view::View>();
        group = owned_group.get();
        group->set_bounds({0, 0, 200, 100});
        auto owned = std::make_unique<view::ComboBox>();
        combo = owned.get();
        combo->set_bounds({0, 0, 120, 24});
        combo->set_items({"Item0", "Item1", "Item2", "Item3"});
        combo->set_selected(0);
        group->add_child(std::move(owned));
        root.add_child(std::move(owned_group));
        view::MouseEvent open_click;
        open_click.position = {60, 12};
        open_click.is_down = true;
        combo->on_mouse_event(open_click);
    }
};

FRAMEWORK_TEST(hosts_skip_an_open_dropdown_whose_combo_is_hidden) {
    OpenCombo open;
    CHECK(open.combo->is_open());
    CHECK(view::enabled_open_popup_in(open.root) == open.combo);

    open.combo->set_visible(false);
    CHECK(view::ComboBox::active_popup_in(open.root) == open.combo); // control: still open
    CHECK(view::enabled_open_popup_in(open.root) == nullptr);

    open.combo->set_visible(true);
    CHECK(view::enabled_open_popup_in(open.root) == open.combo);
}

FRAMEWORK_TEST(hosts_skip_an_open_dropdown_under_a_hidden_ancestor) {
    OpenCombo open;
    CHECK(view::enabled_open_popup_in(open.root) == open.combo);

    open.group->set_visible(false);
    CHECK(view::ComboBox::active_popup_in(open.root) == open.combo); // control: still open
    CHECK(view::enabled_open_popup_in(open.root) == nullptr);

    open.group->set_visible(true);
    open.root.set_visible(false);
    CHECK(view::enabled_open_popup_in(open.root) == nullptr);
}

// A native wheel tick over a scroll view moves its offset; the bridge reads that
// native offset back and a per-axis write moves only its own axis.
FRAMEWORK_TEST(per_axis_scroll_offsets_read_back_the_native_offset) {
    Harness h;
    h.bridge.load_script("createScrollView('s', '');"
                         "setScrollContentSize('s', 400, 1000);");
    auto* sv = dynamic_cast<view::ScrollView*>(h.bridge.widget("s"));
    CHECK(sv != nullptr);
    sv->set_bounds({0, 0, 100, 100});

    view::MouseEvent wheel;
    wheel.is_wheel = true;
    wheel.scroll_delta_y = 50.0f;
    CHECK(sv->handle_scroll_wheel(wheel));
    CHECK(h.js_string("getScrollOffset('s').y") == "50");
    CHECK(h.js_string("getScrollOffset('s').x") == "0");
    CHECK(sv->scroll_offset_y() == 50.0f);

    // One axis at a time: the wheel-scrolled axis survives the other write.
    h.bridge.load_script("scrollToX('s', 30);");
    CHECK(sv->scroll_offset_x() == 30.0f);
    CHECK(sv->scroll_offset_y() == 50.0f);
    h.bridge.load_script("scrollToY('s', 10);");
    CHECK(sv->scroll_offset_x() == 30.0f);
    CHECK(sv->scroll_offset_y() == 10.0f);
    // A write past the end stops at the end of the content.
    h.bridge.load_script("scrollToX('s', 99999);");
    CHECK(sv->scroll_offset_x() == 300.0f);
    CHECK(sv->scroll_offset_y() == 10.0f);
    h.bridge.load_script("scrollToX('s', 30);");

    // Absolute and relative scrolling still move both axes.
    h.bridge.load_script("scrollTo('s', 5, 6);");
    CHECK(sv->scroll_offset_x() == 5.0f);
    CHECK(sv->scroll_offset_y() == 6.0f);
    h.bridge.load_script("scrollBy('s', 1, 2, false);");
    CHECK(sv->scroll_offset_x() == 6.0f);
    CHECK(sv->scroll_offset_y() == 8.0f);

    CHECK(h.js_string("typeof getScrollOffset('nope')") == "undefined");
}

// The DOM scrollTop / scrollLeft read the native offset and write one axis.
FRAMEWORK_TEST(dom_scroll_top_and_left_are_backed_by_the_native_scroll_view) {
    Harness h;
    h.bridge.load_script("globalThis.d = document.createElement('div');"
                         "d.style.overflow = 'scroll';"
                         "d._ensureNative();"
                         "setScrollContentSize(d._id, 400, 1000);");
    auto* sv = dynamic_cast<view::ScrollView*>(h.bridge.widget(h.js_string("d._id")));
    CHECK(sv != nullptr);
    if (!sv) return;
    sv->set_bounds({0, 0, 100, 100});

    view::MouseEvent wheel;
    wheel.is_wheel = true;
    wheel.scroll_delta_y = 50.0f;
    CHECK(sv->handle_scroll_wheel(wheel));
    CHECK(h.js_string("d.scrollTop") == "50");
    CHECK(h.js_string("d.scrollLeft") == "0");

    h.bridge.load_script("d.scrollLeft = 30;");
    CHECK(sv->scroll_offset_x() == 30.0f);
    CHECK(h.js_string("d.scrollTop") == "50");
    CHECK(h.js_string("d.scrollLeft") == "30");

    h.bridge.load_script("d.scrollTo({ top: 20 });");
    CHECK(h.js_string("d.scrollTop + ',' + d.scrollLeft") == "20,30");
    h.bridge.load_script("d.scrollBy(0, 5);");
    CHECK(h.js_string("d.scrollTop + ',' + d.scrollLeft") == "25,30");
}

// Script authors coming from CSS or React write camelCase. Those spellings of
// the setFlex keys reach the same fields as the snake_case ones.
FRAMEWORK_TEST(set_flex_accepts_camel_case_and_kebab_case_keys) {
    Harness h;
    h.bridge.load_script("createRow('r', '');"
                         "setFlex('r', 'flexGrow', 2);"
                         "setFlex('r', 'row-gap', 7);"
                         "setFlex('r', 'justifyContent', 'center');"
                         "setFlex('r', 'flexDirection', 'row');");
    auto* r = h.bridge.widget("r");
    CHECK(r != nullptr);
    CHECK(r->flex().flex_grow == 2.0f);
    CHECK(r->flex().row_gap == 7.0f);
    CHECK(r->flex().justify_content == view::FlexJustify::center);
    CHECK(r->flex().direction == view::FlexDirection::row);
}

FRAMEWORK_TEST(set_grid_accepts_camel_case_and_grid_prefixed_keys) {
    Harness h;
    h.bridge.load_script("createRow('g', '');"
                         "setGrid('g', 'gridTemplateColumns', '1fr 1fr');"
                         "setGrid('g', 'columnGap', 5);");
    auto* g = h.bridge.widget("g");
    CHECK(g != nullptr);
    CHECK(g->grid().template_columns.size() == 2);
    CHECK(g->grid().column_gap == 5.0f);
}

// A key nothing understands is reported, once, naming the key and the element,
// instead of passing silently.
FRAMEWORK_TEST(set_flex_and_set_grid_report_an_unknown_key_once) {
    vellum::runtime::CaptureLogSink capture;
    vellum::runtime::ScopedLogSink scope(capture.sink());
    Harness h;
    h.bridge.load_script("createRow('r', '');"
                         "setFlex('r', 'flexGrowth', 1);"
                         "setFlex('r', 'flexGrowth', 1);"
                         "setGrid('r', 'templateColumnz', '1fr');");
    int flex_reports = 0;
    int grid_reports = 0;
    for (const auto& record : capture.records_at_least(vellum::runtime::LogLevel::Warning)) {
        if (record.message.find("setFlex('r', 'flex_growth'") != std::string::npos) ++flex_reports;
        if (record.message.find("setGrid('r', 'template_columnz'") != std::string::npos) ++grid_reports;
    }
    CHECK(flex_reports == 1);
    CHECK(grid_reports == 1);
}

} // namespace

int main() { return framework_test::run_all(); }
