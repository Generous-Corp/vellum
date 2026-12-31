#pragma once

#include "application_json.hpp"

#include <vellum/authoring/js_application.hpp>

#include <cstddef>
#include <optional>
#include <string>
#include <string_view>

/// The JSON a text field's events carry, and its UTF-16 offsets in UTF-8 text.
namespace vellum::app_host::text_payload {

namespace json = authoring::application_json;

inline constexpr std::size_t kMaximumInputBytes = 64U * 1024U;

[[nodiscard]] inline json::Value text(std::string_view value) {
    return json::Value(std::string(value));
}

[[nodiscard]] inline json::Value object(std::initializer_list<json::Member> members) {
    return json::Value(json::Object(members));
}

[[nodiscard]] inline json::Value selection(std::size_t start, std::size_t end) {
    const auto offset = [](std::size_t value) {
        return json::Value(json::Number{static_cast<double>(value), value, true, false});
    };
    return object({{"start", offset(start)}, {"end", offset(end)}});
}

[[nodiscard]] inline bool dispatch(authoring::JsApplication& application,
                                   authoring::RenderedApplication& rendered,
                                   std::string_view action, const json::Value& payload,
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
[[nodiscard]] inline std::optional<std::size_t> byte_offset(std::string_view value,
                                                            std::size_t offset) {
    std::size_t units = 0;
    for (std::size_t index = 0; index < value.size(); ++index) {
        const auto byte = static_cast<unsigned char>(value[index]);
        if ((byte & 0xC0U) == 0x80U) continue;
        if (units >= offset) return units == offset ? std::optional(index) : std::nullopt;
        units += byte >= 0xF0U ? 2U : 1U;
    }
    return units == offset ? std::optional(value.size()) : std::nullopt;
}

}  // namespace vellum::app_host::text_payload
