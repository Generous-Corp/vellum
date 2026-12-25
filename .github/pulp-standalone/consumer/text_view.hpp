// A Vellum editor with one text field that reports what is typed into it.
#pragma once
#include <pulp/format/processor.hpp>
#include <pulp/vellum/editor_env.hpp>

#include <vellum/view/text_editor.hpp>
#include <vellum/view/view.hpp>

#include <cstdio>
#include <memory>
#include <string>

namespace consumer {
class TextView final : public ::vellum::view::View {
  public:
    explicit TextView(::pulp::vellum::EditorEnv&) {
        flex().direction = ::vellum::view::FlexDirection::column;
        auto field = std::make_unique<::vellum::view::TextEditor>();
        field->flex().flex_grow = 1;
        field->on_change = [](const std::string& text) {
            std::printf("text field: [%s]\n", text.c_str());
            std::fflush(stdout);
        };
        add_child(std::move(field));
    }
    ::pulp::format::ViewSize editor_view_size() const {
        return ::pulp::format::view_size_from_design(320, 120);
    }
};
} // namespace consumer
