// Checks that a text button places its label by its own alignment, not by
// whatever the widget painted before it left on the canvas.

#include "framework_test.hpp"

#include <vellum/canvas/recording_canvas.hpp>
#include <vellum/view/buttons.hpp>

#include <vector>

namespace {

using vellum::canvas::DrawCommand;
using vellum::canvas::RecordingCanvas;
using vellum::canvas::TextAlign;
using vellum::view::TextButton;

// The alignment in force at each piece of text the canvas was asked to draw.
std::vector<TextAlign> alignment_of_text(const RecordingCanvas& canvas) {
    TextAlign current = TextAlign::left;
    std::vector<TextAlign> out;
    for (const auto& command : canvas.commands()) {
        if (command.type == DrawCommand::Type::set_text_align)
            current = static_cast<TextAlign>(static_cast<int>(command.f[0]));
        else if (command.type == DrawCommand::Type::fill_text)
            out.push_back(current);
    }
    return out;
}

FRAMEWORK_TEST(a_button_label_ignores_the_alignment_left_on_the_canvas) {
    for (const TextAlign left_behind : {TextAlign::right, TextAlign::center}) {
        TextButton button("Retry");
        button.set_bounds({0, 0, 120, 32});
        RecordingCanvas canvas;
        canvas.set_text_align(left_behind);
        button.paint(canvas);
        const auto drawn = alignment_of_text(canvas);
        CHECK(drawn.size() == 1);
        CHECK(!drawn.empty() && drawn.front() == TextAlign::left);
    }
}

}  // namespace

int main() { return framework_test::run_all(); }
