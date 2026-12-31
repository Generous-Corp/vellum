#pragma once

#include <vellum/authoring/js_application.hpp>
#include <vellum/graphics/pointer_router.hpp>

#include <optional>
#include <string>
#include <string_view>

/// How pointer and key input reaches an application, on every platform.
namespace vellum::app_host {

/// The action `node` binds to `event`, or an empty text.
[[nodiscard]] std::string bound_action(const authoring::RenderedApplication& rendered,
                                       std::string_view node, std::string_view event);

/// The name an application binds this kind of event with.
[[nodiscard]] const char* pointer_event_name(graphics::PointerEvent::Kind kind);

/// The JSON object an application receives with `event`.
[[nodiscard]] std::string pointer_payload(const graphics::PointerEvent& event);

/// The topmost node at `point` that binds an event `target` feeds.
[[nodiscard]] std::optional<std::string> pick_pointer_target(
    const authoring::RenderedApplication& rendered, graphics::Point point,
    graphics::PointerTarget target);

/// The text field at `point`, unless something else is on top of it.
[[nodiscard]] std::optional<std::string> pick_text_input(
    const authoring::RenderedApplication& rendered, graphics::Point point);

}  // namespace vellum::app_host
