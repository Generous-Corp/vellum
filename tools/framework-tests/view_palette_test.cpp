// Inspect the recorded paint before a backend can clamp out-of-range channels.
#include "framework_test.hpp"

#include <vellum/canvas/attributed_string.hpp>
#include <vellum/canvas/recording_canvas.hpp>
#include <vellum/view/code_editor.hpp>
#include <vellum/view/concertina_panel.hpp>
#include <vellum/view/file_browser.hpp>
#include <vellum/view/live_constant_editor.hpp>
#include <vellum/view/splash_screen.hpp>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <initializer_list>
#include <memory>
#include <stdexcept>
#include <string>

namespace {

using vellum::canvas::Color;
using vellum::canvas::DrawCommand;
using vellum::canvas::RecordingCanvas;

bool recorded(const RecordingCanvas& canvas, Color expected) {
    for (const auto& cmd : canvas.commands()) {
        if ((cmd.type == DrawCommand::Type::set_fill_color ||
             cmd.type == DrawCommand::Type::set_stroke_color) &&
            cmd.color.r == expected.r && cmd.color.g == expected.g &&
            cmd.color.b == expected.b && cmd.color.a == expected.a)
            return true;
    }
    return false;
}

void check_palette(bool light) {
    vellum::view::CodeEditor editor;
    vellum::view::CodeEditorConfig config;
    config.language = vellum::view::CodeLanguage::Cpp;
    config.theme = light ? "vs-light" : "vs-dark";
    editor.configure(config);
    editor.set_bounds({0, 0, 420, 160});
    editor.set_text("#define SIZE 7\nint n = 42; // count\nreturn \"text\";");
    RecordingCanvas canvas;
    editor.paint(canvas);

    CHECK(recorded(canvas, light ? Color::rgba8(255, 255, 255) : Color::rgba8(30, 30, 35)));
    CHECK(recorded(canvas, Color::rgba8(25, 25, 30)));
    CHECK(recorded(canvas, light ? Color::rgba8(30, 30, 30) : Color::rgba8(204, 204, 214)));
    CHECK(recorded(canvas, Color::rgba8(100, 100, 110)));
    CHECK(recorded(canvas, light ? Color::rgba8(0, 0, 200) : Color::rgba8(86, 156, 214)));
    CHECK(recorded(canvas, light ? Color::rgba8(38, 127, 153) : Color::rgba8(78, 201, 176)));
    CHECK(recorded(canvas, light ? Color::rgba8(9, 134, 88) : Color::rgba8(181, 206, 168)));
    CHECK(recorded(canvas, light ? Color::rgba8(175, 0, 219) : Color::rgba8(197, 134, 192)));
    CHECK(recorded(canvas, Color::rgba8(106, 153, 85)));
    CHECK(recorded(canvas, Color::rgba8(206, 145, 120)));
    CHECK(recorded(canvas, Color::rgba8(40, 40, 50)));
}

FRAMEWORK_TEST(code_editor_dark_palette) { check_palette(false); }
FRAMEWORK_TEST(code_editor_light_palette) { check_palette(true); }

using vellum::view::View;

void check_paint(View& view, std::initializer_list<Color> colors) {
    RecordingCanvas canvas;
    view.set_bounds({0, 0, 460, 300});
    view.paint_all(canvas);
    for (Color color : colors)
        CHECK(recorded(canvas, color));
}

FRAMEWORK_TEST(concertina_palette) {
    vellum::view::ConcertinaPanel panel;
    panel.add_section("Panel", std::make_unique<View>(), true);
    check_paint(panel, {Color::rgba8(50, 50, 60), Color::rgba8(160, 160, 175),
                        Color::rgba8(210, 210, 225), Color::rgba8(65, 65, 75),
                        Color::rgba8(35, 35, 42)});
}

// Give the browser and tree exactly one file and one folder to paint.
struct Entries {
    std::filesystem::path root = std::filesystem::temp_directory_path() /
        ("palette-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
    Entries() {
        if (!std::filesystem::create_directory(root))
            throw std::runtime_error("could not create palette fixture");
        std::filesystem::create_directory(root / "folder");
        std::ofstream(root / "note.txt") << "fixture";
    }
    ~Entries() {
        std::error_code error;
        std::filesystem::remove(root / "note.txt", error);
        std::filesystem::remove(root / "folder", error);
        std::filesystem::remove(root, error);
    }
};

FRAMEWORK_TEST(file_browser_palette) {
    vellum::view::FileBrowser browser;
    Entries entries;
    browser.set_root(entries.root);
    check_paint(browser, {Color::rgba8(30, 30, 40), Color::rgba8(100, 150, 255),
                          Color::rgba8(200, 200, 210)});
}

FRAMEWORK_TEST(file_tree_palette) {
    vellum::view::FileTree tree;
    Entries entries;
    tree.set_root(entries.root);
    check_paint(tree, {Color::rgba8(30, 30, 40), Color::rgba8(200, 180, 80),
                       Color::rgba8(150, 170, 200), Color::rgba8(210, 210, 220)});
}

FRAMEWORK_TEST(document_tab_palette) {
    vellum::view::MultiDocumentPanel panel;
    panel.add_document("One", std::make_unique<View>());
    panel.add_document("Two", std::make_unique<View>());
    check_paint(panel, {Color::rgba8(25, 25, 35), Color::rgba8(50, 50, 65),
                        Color::rgba8(35, 35, 45), Color::rgba8(220, 220, 230),
                        Color::rgba8(150, 150, 160)});
}

FRAMEWORK_TEST(live_constant_palette) {
    auto& registry = vellum::view::LiveConstantRegistry::instance();
    registry.register_constant("amount", "palette", 1, 0.5f, 0, 1);
    vellum::view::LiveConstantEditor editor;
    editor.set_visible(true);
    check_paint(editor, {Color::rgba8(20, 20, 28, 230), Color::rgba8(255, 200, 50),
                         Color::rgba8(180, 180, 195), Color::rgba8(50, 50, 60),
                         Color::rgba8(100, 160, 255), Color::rgba8(220, 220, 230)});
}

FRAMEWORK_TEST(splash_palette) {
    vellum::view::SplashScreen splash;
    splash.show();
    check_paint(splash, {Color::rgba8(20, 20, 25), Color::rgba8(200, 200, 210)});
}

FRAMEWORK_TEST(attributed_text_palette) {
    const vellum::canvas::AttributedString text("sample");
    const auto& span = text.spans().front();
    for (Color color : {span.color, span.decoration_color}) {
        RecordingCanvas canvas;
        canvas.set_fill_color(color);
        CHECK(recorded(canvas, Color::rgba8(255, 255, 255)));
    }
}

} // namespace

int main() { return framework_test::run_all(); }
