#pragma once

#include "component_registry.hpp"

#include <cstdint>
#include <filesystem>
#include <optional>
#include <string>
#include <vector>

namespace vellum::app_host {

struct AutomationStep final {
    enum class Kind {
        press, input, key, key_down, key_up, focus, compose, assert_accessibility, assert_text,
        touch, drag, command, service_result, expected_throw, advance, capture,
    };
    Kind kind;
    std::string node_id;
    std::string value;
    int dx = 0;
    int dy = 0;
};

struct Options final {
    std::filesystem::path bundle;
    std::filesystem::path capture;
    std::filesystem::path state_file;
    std::filesystem::path dump_tree;
    std::filesystem::path capture_dir;
    std::string service_capabilities;
    std::vector<AutomationStep> steps;
    std::vector<ComponentModuleSpec> components;
    std::optional<std::uint32_t> expected_width;
    std::optional<std::uint32_t> expected_height;
    std::uint32_t capture_scale = 1;
    std::optional<std::size_t> capture_reference_content;
    bool no_window = false;
    /// Script time moves only through `advance` steps.
    bool manual_clock = false;
};

void print_usage();
std::optional<Options> parse_options(int argc, const char* argv[]);

}  // namespace vellum::app_host
