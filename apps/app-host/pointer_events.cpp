#include "pointer_events.hpp"

#include "application_json.hpp"

#include <vellum/graphics/hit_test.hpp>

#include <algorithm>
#include <unordered_set>

namespace vellum::app_host {

using authoring::Interaction;
using authoring::RenderedApplication;
using graphics::PointerTarget;

namespace {

bool event_feeds_target(const std::string& event, PointerTarget target) {
    switch (target) {
    case PointerTarget::press:
        return event == "press" || event == "release" || event == "click" ||
               event == "drag" || event == "cancel";
    case PointerTarget::hover: return event == "hoverEnter" || event == "hoverLeave";
    case PointerTarget::wheel: return event == "wheel";
    }
    return false;
}

std::unordered_set<std::string> interactive_nodes(
    const RenderedApplication& rendered, PointerTarget target) {
    std::unordered_set<std::string> ids;
    for (const auto& item : rendered.interactions) {
        if (event_feeds_target(item.event, target)) ids.insert(item.node_id);
    }
    return ids;
}

std::optional<std::string> pick(const RenderedApplication& rendered, graphics::Point point,
                                const std::unordered_set<std::string>& ids) {
    if (ids.empty()) return std::nullopt;
    const auto& ignored = rendered.pointer_transparent_nodes;
    return graphics::pick(rendered.scene, point, {
        .interactive = &ids,
        .ignore_subtrees = ignored.empty() ? nullptr : &ignored,
    });
}

}  // namespace

std::string bound_action(const RenderedApplication& rendered, std::string_view node,
                         std::string_view event) {
    const auto interaction = std::find_if(rendered.interactions.begin(), rendered.interactions.end(),
        [&](const Interaction& item) { return item.node_id == node && item.event == event; });
    return interaction == rendered.interactions.end() ? std::string{} : interaction->action;
}

const char* pointer_event_name(graphics::PointerEvent::Kind kind) {
    using Kind = graphics::PointerEvent::Kind;
    switch (kind) {
    case Kind::press: return "press";
    case Kind::release: return "release";
    case Kind::click: return "click";
    case Kind::drag: return "drag";
    case Kind::cancel: return "cancel";
    case Kind::hover_enter: return "hoverEnter";
    case Kind::hover_leave: return "hoverLeave";
    case Kind::wheel: return "wheel";
    }
    return "";
}

std::string pointer_payload(const graphics::PointerEvent& event) {
    namespace json = authoring::application_json;
    const auto number = [](float value) { return json::Value(json::Number{.value = value}); };
    return json::write_sorted(json::Value(json::Object{
        {"pointerType", json::Value(std::string("mouse"))},
        {"x", number(event.position.x)},
        {"y", number(event.position.y)},
        {"startX", number(event.start.x)},
        {"startY", number(event.start.y)},
        {"deltaX", number(event.delta.x)},
        {"deltaY", number(event.delta.y)},
        {"over", json::Value(event.over)},
        {"shift", json::Value(event.modifiers.shift)},
        {"control", json::Value(event.modifiers.control)},
        {"alt", json::Value(event.modifiers.alt)},
        {"meta", json::Value(event.modifiers.meta)},
    }));
}

std::optional<std::string> pick_pointer_target(
    const RenderedApplication& rendered, graphics::Point point, PointerTarget target) {
    return pick(rendered, point, interactive_nodes(rendered, target));
}

std::optional<std::string> pick_text_input(const RenderedApplication& rendered,
                                           graphics::Point point) {
    auto ids = interactive_nodes(rendered, PointerTarget::press);
    for (const auto& input : rendered.text_inputs) ids.insert(input.node_id);
    auto picked = pick(rendered, point, ids);
    const auto is_picked = [&](const auto& input) { return input.node_id == picked; };
    return std::ranges::any_of(rendered.text_inputs, is_picked) ? picked : std::nullopt;
}

}  // namespace vellum::app_host
