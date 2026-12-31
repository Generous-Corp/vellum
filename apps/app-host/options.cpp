#include "options.hpp"

#include <algorithm>
#include <charconv>
#include <iostream>
#include <cstdint>
#include <iterator>
#include <string_view>

namespace vellum::app_host {
namespace {

constexpr std::size_t kMaximumAutomationSteps = 1000U;
constexpr std::size_t kMaximumNodeIdBytes = 1024U;
constexpr std::size_t kMaximumInputBytes = 64U * 1024U;

/// Arguments are UTF-8, also on Windows, whose narrow paths are not.
std::filesystem::path path_argument(const char* value) {
    return std::filesystem::path(reinterpret_cast<const char8_t*>(value));
}

bool valid_node_id(std::string_view value) {
    return !value.empty() && value.size() <= kMaximumNodeIdBytes &&
           value.find('\0') == std::string_view::npos;
}

bool valid_key(std::string_view value) {
    constexpr std::string_view supported[] = {
        "Enter", "Escape", "Backspace", "Tab", "ArrowUp", "ArrowDown",
        "ArrowLeft", "ArrowRight", "Home", "End", "Delete",
    };
    return std::find(std::begin(supported), std::end(supported), value) !=
           std::end(supported);
}

std::optional<std::uint32_t> positive_dimension(std::string_view text) {
    try {
        const auto value = std::stoul(std::string(text));
        if (value == 0U || value > 16384U) return std::nullopt;
        return static_cast<std::uint32_t>(value);
    } catch (...) {
        return std::nullopt;
    }
}

std::optional<int> drag_offset(std::string_view text) {
    int offset = 0;
    const auto result = std::from_chars(text.data(), text.data() + text.size(), offset);
    if (result.ec != std::errc{} || result.ptr != text.data() + text.size() ||
        offset < -1024 || offset > 1024) return std::nullopt;
    return offset;
}

/// Windows gives these names to devices, whatever extension follows. They are
/// refused everywhere, so that a scenario runs on every system.
bool device_name(std::string_view name) {
    std::string base(name.substr(0, name.find('.')));
    std::transform(base.begin(), base.end(), base.begin(),
                   [](char c) { return c >= 'a' && c <= 'z' ? static_cast<char>(c - 'a' + 'A') : c; });
    if (base == "CON" || base == "PRN" || base == "AUX" || base == "NUL") return true;
    return base.size() == 4U && (base.starts_with("COM") || base.starts_with("LPT")) &&
           base[3] >= '0' && base[3] <= '9';
}

bool valid_frame_name(std::string_view name) {
    if (name.empty() || name.size() > 128U || name.front() == '.' || device_name(name)) return false;
    return std::all_of(name.begin(), name.end(), [](char c) {
        return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
               (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.';
    });
}

std::optional<std::uint64_t> advance_milliseconds(std::string_view text) {
    if (text.empty() || text.size() > 9U) return std::nullopt;
    std::uint64_t value = 0;
    for (const char c : text) {
        if (c < '0' || c > '9') return std::nullopt;
        value = value * 10U + static_cast<std::uint64_t>(c - '0');
    }
    return value;
}

}  // namespace

void print_usage() {
    std::cerr << "usage: vellum-app-host [--bundle FILE] [--self-test|--no-window] "
                 "[--press NODE_ID] [--input NODE_ID TEXT] [--key NODE_ID KEY] "
                 "[--key-down NODE_ID KEY] [--key-up NODE_ID KEY] "
                 "[--focus NODE_ID] [--compose NODE_ID TEXT] "
                 "[--assert-accessibility NODE_ID EXPECTED_JSON] "
                 "[--assert-text NODE_ID EXPECTED_TEXT] "
                 "[--drag NODE_ID DX DY] [--touch NODE_ID EVENT_JSON] [--command COMMAND_ID] "
                 "[--service-result NODE_ID RESPONSE_JSON] "
                 "[--expected-throw NODE_ID EXPECTED_TEXT] "
                 "[--service-capabilities JSON] "
                 "[--manual-clock] [--advance MS] [--capture-step NAME] [--capture-dir DIR] [--dump-tree JSON] "
                 "[--component ID=DYLIB] [--state-file FILE] "
                 "[--expect-width N --expect-height N] [--capture PNG] [--capture-scale 1|2] [--capture-reference-content N]\n";
}

std::optional<Options> parse_options(int argc, const char* argv[]) {
    Options options;
    for (int index = 1; index < argc; ++index) {
        const std::string_view argument = argv[index];
        if (argument == "--self-test" || argument == "--no-window") {
            options.no_window = true;
        } else if (argument == "--manual-clock") {
            options.manual_clock = true;
        } else if (argument == "--advance") {
            if (++index >= argc) return std::nullopt;
            const auto milliseconds = advance_milliseconds(argv[index]);
            if (!milliseconds) return std::nullopt;
            options.steps.push_back({
                AutomationStep::Kind::advance, {}, std::to_string(*milliseconds),
            });
        } else if (argument == "--capture-step") {
            if (++index >= argc || !valid_frame_name(argv[index])) return std::nullopt;
            options.steps.push_back({
                AutomationStep::Kind::capture, {}, argv[index],
            });
        } else if (argument == "--capture-scale") {
            if (++index >= argc) return std::nullopt;
            const std::string_view scale = argv[index];
            if (scale != "1" && scale != "2") return std::nullopt;
            options.capture_scale = scale == "2" ? 2U : 1U;
        } else if (argument == "--capture-reference-content") {
            if (++index >= argc) return std::nullopt;
            const std::string_view value = argv[index];
            std::size_t pixels = 0;
            const auto parsed = std::from_chars(value.data(), value.data() + value.size(), pixels);
            if (parsed.ec != std::errc{} || parsed.ptr != value.data() + value.size() ||
                pixels < 256U || options.capture_reference_content) return std::nullopt;
            options.capture_reference_content = pixels;
        } else if (argument == "--capture-dir") {
            if (++index >= argc || argv[index][0] == '\0') return std::nullopt;
            options.capture_dir = path_argument(argv[index]);
        } else if (argument == "--dump-tree") {
            if (++index >= argc || argv[index][0] == '\0') return std::nullopt;
            options.dump_tree = path_argument(argv[index]);
        } else if (argument == "--bundle" || argument == "--capture" ||
                   argument == "--state-file" || argument == "--press" ||
                   argument == "--command" ||
                   argument == "--service-capabilities" ||
                   argument == "--component" ||
                   argument == "--expect-width" ||
                   argument == "--expect-height") {
            if (++index >= argc) return std::nullopt;
            if (argument == "--bundle") options.bundle = path_argument(argv[index]);
            if (argument == "--capture") options.capture = path_argument(argv[index]);
            if (argument == "--state-file") {
                if (argv[index][0] == '\0') return std::nullopt;
                options.state_file = path_argument(argv[index]);
            }
            if (argument == "--service-capabilities") {
                const std::string value = argv[index];
                if (value.empty() || value.size() > kMaximumInputBytes) {
                    return std::nullopt;
                }
                options.service_capabilities = value;
            }
            if (argument == "--press") {
                const std::string node_id = argv[index];
                if (!valid_node_id(node_id)) return std::nullopt;
                options.steps.push_back({
                    AutomationStep::Kind::press, node_id, {},
                });
            }
            if (argument == "--command") {
                const std::string command = argv[index];
                if (!valid_node_id(command)) return std::nullopt;
                options.steps.push_back({
                    AutomationStep::Kind::command, command, {},
                });
            }
            if (argument == "--component") {
                ComponentModuleSpec spec;
                std::string error;
                if (!parse_component_module_spec(argv[index], spec, &error)) {
                    return std::nullopt;
                }
                options.components.push_back(std::move(spec));
            }
            if (argument == "--expect-width") {
                options.expected_width = positive_dimension(argv[index]);
                if (!options.expected_width) return std::nullopt;
            }
            if (argument == "--expect-height") {
                options.expected_height = positive_dimension(argv[index]);
                if (!options.expected_height) return std::nullopt;
            }
        } else if (argument == "--drag") {
            if (index + 3 >= argc || !valid_node_id(argv[index + 1])) return std::nullopt;
            const auto dx = drag_offset(argv[index + 2]);
            const auto dy = drag_offset(argv[index + 3]);
            if (!dx || !dy || (*dx == 0 && *dy == 0)) return std::nullopt;
            options.steps.push_back({AutomationStep::Kind::drag, argv[index + 1], {}, *dx, *dy});
            index += 3;
        } else if (argument == "--key-down" || argument == "--key-up") {
            if (index + 2 >= argc || !valid_node_id(argv[index + 1])) return std::nullopt;
            const std::string_view key = argv[index + 2];
            if (!valid_key(key) &&
                !(key.size() == 1 && key.front() >= ' ' && key.front() <= '~')) {
                return std::nullopt;
            }
            options.steps.push_back({
                argument == "--key-down" ? AutomationStep::Kind::key_down : AutomationStep::Kind::key_up,
                argv[index + 1], std::string(key),
            });
            index += 2;
        } else if (argument == "--focus") {
            if (++index >= argc || !valid_node_id(argv[index])) return std::nullopt;
            options.steps.push_back({
                AutomationStep::Kind::focus, argv[index], {},
            });
        } else if (argument == "--input" || argument == "--key" ||
                   argument == "--compose" ||
                   argument == "--assert-accessibility" ||
                   argument == "--assert-text" || argument == "--touch" ||
                   argument == "--service-result" ||
                   argument == "--expected-throw") {
            if (index + 2 >= argc) return std::nullopt;
            const std::string node_id = argv[++index];
            const std::string value = argv[++index];
            if (!valid_node_id(node_id) ||
                ((argument == "--input" || argument == "--compose" ||
                  argument == "--assert-accessibility" ||
                  argument == "--assert-text" || argument == "--touch" ||
                  argument == "--service-result" ||
                  argument == "--expected-throw") &&
                 value.size() > kMaximumInputBytes) ||
                (argument == "--key" && !valid_key(value))) {
                return std::nullopt;
            }
            options.steps.push_back({
                argument == "--input" ? AutomationStep::Kind::input :
                argument == "--key" ? AutomationStep::Kind::key :
                argument == "--compose" ? AutomationStep::Kind::compose :
                argument == "--assert-accessibility"
                    ? AutomationStep::Kind::assert_accessibility :
                argument == "--assert-text" ? AutomationStep::Kind::assert_text :
                argument == "--touch" ? AutomationStep::Kind::touch :
                argument == "--service-result"
                    ? AutomationStep::Kind::service_result :
                    AutomationStep::Kind::expected_throw,
                node_id,
                value,
            });
        } else {
            return std::nullopt;
        }
        if (options.steps.size() > kMaximumAutomationSteps) return std::nullopt;
    }
    return options;
}

}  // namespace vellum::app_host
