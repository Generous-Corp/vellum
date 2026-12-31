#include "text_semantics.hpp"

#include "application_json.hpp"
#include "grapheme.hpp"

#include <algorithm>
#include <initializer_list>
#include <iterator>
#include <optional>
#include <utility>

namespace vellum::app_host::text_semantics {
namespace {

namespace json = authoring::application_json;

constexpr std::size_t kMaximumInputBytes = 64U * 1024U;

bool valid_key(std::string_view value) {
    constexpr std::string_view supported[] = {
        "Enter", "Escape", "Backspace", "Tab", "ArrowUp", "ArrowDown",
        "ArrowLeft", "ArrowRight", "Home", "End", "Delete",
    };
    return std::find(std::begin(supported), std::end(supported), value) !=
           std::end(supported);
}

json::Value text(std::string_view value) { return json::Value(std::string(value)); }

json::Value object(std::initializer_list<json::Member> members) {
    return json::Value(json::Object(members));
}

json::Value selection(std::size_t start, std::size_t end) {
    const auto offset = [](std::size_t value) {
        return json::Value(json::Number{static_cast<double>(value), value, true, false});
    };
    return object({{"start", offset(start)}, {"end", offset(end)}});
}

bool dispatch_payload(
    authoring::JsApplication& application,
    authoring::RenderedApplication& rendered,
    std::string_view action,
    const json::Value& payload,
    std::string* error) {
    const std::string encoded = json::write_sorted(payload);
    if (encoded.size() > kMaximumInputBytes + 4096U) {
        if (error) *error = "event payload could not be serialized within its bound";
        return false;
    }
    return application.dispatch(action, encoded, rendered, error);
}

/// The byte at which UTF-16 unit `offset` of valid UTF-8 `value` starts, or
/// nothing past the end or between the two units of one character.
std::optional<std::size_t> byte_offset(std::string_view value, std::size_t offset) {
    std::size_t units = 0;
    for (std::size_t index = 0; index < value.size(); ++index) {
        const auto byte = static_cast<unsigned char>(value[index]);
        if ((byte & 0xC0U) == 0x80U) continue;
        if (units >= offset) return units == offset ? std::optional(index) : std::nullopt;
        units += byte >= 0xF0U ? 2U : 1U;
    }
    return units == offset ? std::optional(value.size()) : std::nullopt;
}

}  // namespace

const authoring::TextInputControl* find_text_input(
    const authoring::RenderedApplication& rendered, std::string_view node_id) {
    const auto input = std::find_if(
        rendered.text_inputs.begin(), rendered.text_inputs.end(),
        [node_id](const authoring::TextInputControl& item) {
            return item.node_id == node_id;
        });
    return input == rendered.text_inputs.end() ? nullptr : &*input;
}

bool press_node(
    authoring::JsApplication& application,
    authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string* error) {
    const auto interaction = std::find_if(
        rendered.interactions.begin(), rendered.interactions.end(),
        [node_id](const authoring::Interaction& item) {
            return item.node_id == node_id && item.event == "press";
        });
    if (interaction == rendered.interactions.end()) {
        if (error) {
            *error = "scenario press target is missing or not pressable: " +
                     std::string(node_id);
        }
        return false;
    }
    return application.dispatch(
        interaction->action, R"({"pointerType":"automation"})", rendered, error);
}

bool input_node(
    authoring::JsApplication& application,
    authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view value,
    std::string_view source,
    std::string* error) {
    const authoring::TextInputControl* input = find_text_input(rendered, node_id);
    if (input == nullptr || input->change_action.empty()) {
        if (error) {
            *error = "scenario input target is missing or not editable: " +
                     std::string(node_id);
        }
        return false;
    }
    if (value.size() > kMaximumInputBytes || !json::valid_utf8(value)) {
        if (error) *error = "text input value is invalid UTF-8 or exceeds 64 KiB";
        return false;
    }
    const std::string action = input->change_action;
    return dispatch_payload(
        application, rendered, action,
        object({{"value", text(value)}, {"inputType", text(source)}}), error);
}

bool key_node(
    authoring::JsApplication& application,
    authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view key,
    std::string_view source,
    std::string* error) {
    const authoring::TextInputControl* input = find_text_input(rendered, node_id);
    if (input == nullptr) {
        if (error) {
            *error = "scenario key target is missing or not a text input: " +
                     std::string(node_id);
        }
        return false;
    }
    if (!valid_key(key)) {
        if (error) *error = "unsupported semantic key: " + std::string(key);
        return false;
    }
    bool dispatched = false;
    if (!input->key_down_action.empty()) {
        const std::string action = input->key_down_action;
        if (!dispatch_payload(
                application, rendered, action,
                object({{"key", text(key)}, {"repeat", json::Value(false)}, {"source", text(source)}}),
                error)) {
            return false;
        }
        dispatched = true;
        input = find_text_input(rendered, node_id);
        if (input == nullptr) {
            if (error) *error = "key handler removed its text input target";
            return false;
        }
    }
    if (key == "Enter" && !input->submit_action.empty()) {
        const std::string action = input->submit_action;
        if (!dispatch_payload(
                application, rendered, action,
                object({{"value", text(input->value)}, {"source", text(source)}}), error)) {
            return false;
        }
        dispatched = true;
    }
    if (key == "Backspace" && !input->change_action.empty()) {
        const std::string next_value = input->value.substr(0, last_grapheme_start(input->value));
        if (!input_node(
                application, rendered, node_id, next_value, source, error)) {
            return false;
        }
        dispatched = true;
    }
    if (!dispatched &&
        (key == "ArrowLeft" || key == "ArrowRight" || key == "ArrowUp" ||
         key == "ArrowDown" || key == "Home" || key == "End" ||
         key == "Escape" || key == "Tab" || key == "Delete")) {
        return true;
    }
    if (!dispatched) {
        if (error) {
            *error =
                "text input has no handler for semantic key: " + std::string(key);
        }
        return false;
    }
    return true;
}

bool focus_node(
    const authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string* error) {
    if (find_text_input(rendered, node_id) != nullptr) return true;
    if (error) {
        *error =
            "scenario focus target is missing or not editable: " + std::string(node_id);
    }
    return false;
}

bool compose_node(
    authoring::JsApplication& application,
    authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view composition,
    std::string* error) {
    const authoring::TextInputControl* input = find_text_input(rendered, node_id);
    if (input == nullptr || input->change_action.empty() ||
        input->composition_start_action.empty() ||
        input->composition_update_action.empty() ||
        input->composition_end_action.empty()) {
        if (error) {
            *error = "scenario composition target lacks the complete IME contract: " +
                     std::string(node_id);
        }
        return false;
    }
    const std::string current = input->value;
    const auto start = byte_offset(current, input->selection_start);
    const auto end = byte_offset(current, input->selection_end);
    if (!json::valid_utf8(composition) || !start || !end || *start > *end) {
        if (error) *error = "scenario composition contains invalid UTF-8 or selection";
        return false;
    }
    const std::string next =
        current.substr(0, *start) + std::string(composition) + current.substr(*end);
    const std::size_t caret = input->selection_start + json::utf16_length(composition);
    const std::string start_action = input->composition_start_action;
    const std::string update_action = input->composition_update_action;
    const std::string change_action = input->change_action;
    const std::string end_action = input->composition_end_action;
    const json::Value prior_payload = object({
        {"text", text("")}, {"value", text(current)},
        {"selection", selection(input->selection_start, input->selection_end)},
    });
    const json::Value composed_payload = object({
        {"text", text(composition)}, {"value", text(next)}, {"selection", selection(caret, caret)},
    });
    const json::Value change_payload = object({
        {"value", text(next)}, {"inputType", text("insertCompositionText")},
        {"selection", selection(caret, caret)},
    });
    return dispatch_payload(application, rendered, start_action, prior_payload, error) &&
           dispatch_payload(application, rendered, update_action, composed_payload, error) &&
           dispatch_payload(application, rendered, change_action, change_payload, error) &&
           dispatch_payload(application, rendered, end_action, composed_payload, error);
}

bool assert_accessibility_node(
    const authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view expected_json,
    std::string* error) {
    json::Value expected;
    if (!json::parse(expected_json, expected) || !expected.is_object()) {
        if (error) *error = "accessibility assertion must be a JSON object";
        return false;
    }
    const auto found = std::find_if(
        rendered.accessibility_nodes.begin(), rendered.accessibility_nodes.end(),
        [node_id](const authoring::AccessibilityNode& node) {
            return node.node_id == node_id;
        });
    if (found == rendered.accessibility_nodes.end()) {
        if (error) {
            *error = "accessibility target is missing: " + std::string(node_id);
        }
        return false;
    }
    const auto matches = [&](std::string_view key, const std::string& actual) {
        const json::Value& value = expected[key];
        return !value.present() || (value.is_string() && value.string() == actual);
    };
    if (!matches("label", found->label) || !matches("role", found->role) ||
        !matches("value", found->value)) {
        if (error) {
            *error = "accessibility assertion mismatch for " +
                     std::string(node_id) + ": role=" + found->role +
                     " label=" + found->label + " value=" + found->value;
        }
        return false;
    }
    return true;
}

bool assert_node_text(
    const authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view expected,
    std::string* error) {
    const auto* node = vellum::graphics::find_node(rendered.scene, node_id);
    if (node == nullptr) {
        if (error) *error = "text assertion target is missing: " + std::string(node_id);
        return false;
    }
    std::string actual;
    const auto append =
        [&](const auto& self, const vellum::graphics::SceneNode& item) -> void {
            actual += item.text;
            for (const auto& child : item.children) self(self, child);
        };
    append(append, *node);
    if (actual.find(expected) == std::string::npos) {
        if (error) {
            *error = "scenario text assertion failed for " + std::string(node_id) +
                     ": " + actual;
        }
        return false;
    }
    return true;
}

bool touch_node(
    authoring::JsApplication& application,
    authoring::RenderedApplication& rendered,
    std::string_view node_id,
    std::string_view event_json,
    std::string* error) {
    const auto interaction = std::find_if(
        rendered.interactions.begin(), rendered.interactions.end(),
        [node_id](const authoring::Interaction& item) {
            return item.node_id == node_id && item.event == "press";
        });
    if (interaction == rendered.interactions.end()) {
        if (error) {
            *error = "scenario touch target is missing or not pressable: " +
                     std::string(node_id);
        }
        return false;
    }
    std::string before;
    if (!application.snapshot_state(before, error) ||
        !application.dispatch(
            interaction->action, event_json, rendered, error)) {
        return false;
    }
    std::string after;
    if (!application.snapshot_state(after, error)) return false;
    if (before == after) {
        if (error) {
            *error = "scenario touch did not change application state: " +
                     std::string(node_id);
        }
        return false;
    }
    return true;
}

}  // namespace vellum::app_host::text_semantics
