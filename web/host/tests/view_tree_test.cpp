// Lays out and paints a View tree with Skia's CPU surface, in Node. The
// browser host draws the same tree through the same canvas on WebGL.

#include <vellum/view/screenshot.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/widgets.hpp>

#include <choc/text/choc_JSON.h>

#include "skia_unicode.hpp"

#include <cstdint>
#include <cstdio>
#include <memory>
#include <set>
#include <string>
#include <string_view>
#include <vector>

// Themes, tokens and layouts are parsed with this header. Unpatched, it has no limit.
static_assert(choc::json::maximumNestingDepth == 512);

namespace {

using namespace vellum::view;

int failures = 0;

void check(bool ok, const char* what) {
    if (!ok) {
        std::printf("FAIL %s\n", what);
        ++failures;
    }
}

constexpr std::uint32_t kWidth = 240, kHeight = 160;

struct Editor {
    View root;
    Label* label;
    Fader* fader;
    TextEditor* field;

    template <class T> T* add(std::unique_ptr<T> view, float height) {
        T* raw = view.get();
        raw->flex().preferred_height = height;
        root.add_child(std::move(view));
        return raw;
    }

    Editor() {
        root.flex().direction = FlexDirection::column;
        label = add(std::make_unique<Label>("Mix"), 24);
        fader = add(std::make_unique<Fader>(), 80);
        field = add(std::make_unique<TextEditor>(), 30);
    }

    std::vector<std::uint8_t> paint(float scale = 1.0f) {
        std::uint32_t width = 0, height = 0;
        auto pixels = render_to_rgba(root, kWidth, kHeight, scale, &width, &height);
        check(width == kWidth * scale && height == kHeight * scale &&
                  pixels.size() == std::size_t{4} * width * height,
              "the frame has the requested size and scale");
        return pixels;
    }
};

// Rows of the 1x frame in which two frames differ.
std::set<std::size_t> changed_rows(const std::vector<std::uint8_t>& a,
                                   const std::vector<std::uint8_t>& b) {
    std::set<std::size_t> rows;
    for (std::size_t i = 0; i < a.size() && i < b.size(); ++i)
        if (a[i] != b[i])
            rows.insert(i / (std::size_t{4} * kWidth));
    return rows;
}

bool within(const std::set<std::size_t>& rows, const Rect& bounds) {
    return !rows.empty() && *rows.begin() + 1 >= bounds.y &&
           *rows.rbegin() <= bounds.y + bounds.height + 1;
}

} // namespace

int main() {
    // The locked archive links ICU's data, so no data file is loaded.
    check(vellum::canvas::shared_sk_unicode() != nullptr, "ICU starts without a data file");

    check(choc::json::parse(std::string_view("[1, 2] rest", 6)).size() == 2,
          "the JSON parser stops at the end of its input");

    Editor editor;
    const auto first = editor.paint();
    check(first == editor.paint(), "an unchanged tree paints the same pixels");
    check(editor.fader->bounds().y >= 24 && editor.field->bounds().y >= 104 &&
              editor.label->bounds().width > 0,
          "the column is laid out");

    editor.label->set_text("Gain");
    const auto relabeled = editor.paint();
    check(within(changed_rows(first, relabeled), editor.label->bounds()),
          "new label text changes the label and nothing else");

    editor.fader->set_value(0.9f);
    const auto moved = editor.paint();
    check(within(changed_rows(relabeled, moved), editor.fader->bounds()),
          "a new value changes the fader and nothing else");

    editor.field->set_text("hello");
    check(within(changed_rows(moved, editor.paint()), editor.field->bounds()),
          "typed text changes the field and nothing else");

    editor.paint(2.0f);

    if (failures == 0)
        std::printf("browser view tree: all checks passed\n");
    return failures == 0 ? 0 : 1;
}
