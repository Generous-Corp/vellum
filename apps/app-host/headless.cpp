#include "headless.hpp"

#include "application_files.hpp"
#include "application_json.hpp"
#include "atomic_file.hpp"
#include "pointer_events.hpp"
#include "text_semantics.hpp"

#include <vellum/graphics/capture_stats.hpp>
#include <vellum/graphics/dawn_native_bootstrap.hpp>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <optional>
#include <utility>

namespace vellum::app_host {

using authoring::Interaction;
using authoring::JsApplication;
using authoring::RenderedApplication;
using graphics::PointerEvent;
using graphics::SkiaDawnSurface;
using namespace text_semantics;

#if defined(__APPLE__)
constexpr const char* kBackend = "Metal";
#elif defined(_WIN32)
constexpr const char* kBackend = "D3D12";
#else
constexpr const char* kBackend = "Vulkan";
#endif

bool load_components(const std::vector<ComponentModuleSpec>& specs,
                     ComponentRegistry& registry, std::string* error) {
    for (const auto& spec : specs) {
        if (!registry.load(spec, error)) return false;
    }
    return true;
}

bool validate_gpu(const SkiaDawnSurface& surface, bool native, std::string* error) {
    const auto& evidence = surface.evidence();
    if (evidence.available && evidence.native_surface == native && !evidence.fallback &&
        evidence.renderer == "Skia Graphite" && evidence.backend == kBackend) {
        return true;
    }
    if (error) *error = std::string("renderer is not native Skia Graphite on Dawn/") + kBackend;
    return false;
}

std::unique_ptr<SkiaDawnSurface> render_offscreen(
    const RenderedApplication& rendered, std::uint32_t scale, std::string* error) {
    if (!register_native_dawn_bootstrap(error)) return {};
    auto surface = SkiaDawnSurface::create(
        {.width = static_cast<std::uint32_t>(rendered.scene.width),
         .height = static_cast<std::uint32_t>(rendered.scene.height),
         .scale = static_cast<float>(scale)},
        error);
    if (!surface || !validate_gpu(*surface, false, error) ||
        !surface->render(rendered.scene, error)) return {};
    return surface;
}

namespace {

/// Writes a result file whole, or leaves the old one and fails. What is not a
/// file, such as a pipe or anything in /dev, is written to directly.
bool write_output(std::filesystem::path path, std::string_view contents) {
    std::error_code failure;
    const auto status = std::filesystem::status(path, failure);
    if ((std::filesystem::exists(status) && !std::filesystem::is_regular_file(status)) ||
        path.generic_u8string().starts_with(u8"/dev/")) {
        std::ofstream file(path, std::ios::binary | std::ios::trunc);
        file.write(contents.data(), static_cast<std::streamsize>(contents.size()));
        file.close();
        return bool(file);
    }
    if (std::filesystem::is_symlink(std::filesystem::symlink_status(path, failure))) {
        path = std::filesystem::canonical(path, failure);
        if (failure) return false;
    }
    return replace_file(path, contents);
}

bool write_png(SkiaDawnSurface& surface, const std::filesystem::path& output,
               std::size_t& byte_count, std::string* error) {
    std::vector<std::uint8_t> png;
    if (!surface.capture_png(png, error) || png.size() < 8U ||
        png[0] != 0x89U || png[1] != 0x50U || png[2] != 0x4EU || png[3] != 0x47U) {
        if (error && error->empty()) *error = "GPU capture did not produce a PNG";
        return false;
    }
    std::error_code filesystem_error;
    if (!output.parent_path().empty()) {
        std::filesystem::create_directories(output.parent_path(), filesystem_error);
    }
    if (filesystem_error) {
        if (error) *error = "could not create capture directory";
        return false;
    }
    if (!write_output(output, {reinterpret_cast<const char*>(png.data()), png.size()})) {
        if (error) *error = "could not write capture";
        return false;
    }
    byte_count = png.size();
    return true;
}

struct FrameInfo final {
    std::uint32_t pixel_width = 0;
    std::uint32_t pixel_height = 0;
    std::size_t png_bytes = 0;
    std::string backend;
};

bool capture_frame(const RenderedApplication& rendered,
                   const std::filesystem::path& png_path,
                   std::uint32_t scale, FrameInfo& frame,
                   std::optional<std::size_t> reference_content,
                   std::string* error) {
    auto surface = render_offscreen(rendered, scale, error);
    if (!surface) return false;
    frame.backend = surface->evidence().backend;
    std::vector<std::uint8_t> rgba;
    if (!surface->capture_rgba(rgba, frame.pixel_width, frame.pixel_height, error)) {
        return false;
    }
    const auto stats = graphics::analyze_capture_rgba(
        rgba, frame.pixel_width, frame.pixel_height);
    if (!graphics::passes_content_floor(stats, reference_content)) {
        if (error) {
            *error = "rendered frame failed content floor: colors=" +
                     std::to_string(stats.unique_colors) + " stddev=" +
                     std::to_string(stats.luminance_standard_deviation) +
                     " content=" + std::to_string(stats.non_background_pixels);
        }
        return false;
    }
    frame.png_bytes = 0;
    return png_path.empty() || write_png(*surface, png_path, frame.png_bytes, error);
}

// Under the manual clock only ready work runs, so time stays where the
// scenario put it. Otherwise the clock jumps to each next deadline until idle.
bool settle(JsApplication& application, const Options& options,
            RenderedApplication& rendered, authoring::PumpResult& idle,
            std::string* error) {
    return options.manual_clock
        ? application.pump(0, 4096, rendered, idle, error)
        : application.wait_for_idle(4096, rendered, idle, error);
}

// Advances script time in fixed 16 ms increments, then the remainder, so the
// work that runs between two captures does not depend on host speed.
bool advance_clock(JsApplication& application, std::uint64_t milliseconds,
                   RenderedApplication& rendered, std::string* error) {
    constexpr std::uint64_t kStepMilliseconds = 16U;
    authoring::PumpResult result;
    while (milliseconds > 0U) {
        const std::uint64_t step = std::min(milliseconds, kStepMilliseconds);
        if (!application.pump(step, 4096, rendered, result, error)) return false;
        milliseconds -= step;
    }
    return true;
}

bool keyboard_step(JsApplication& application, RenderedApplication& rendered,
                   const AutomationStep& step, std::string* error) {
    const auto event = step.kind == AutomationStep::Kind::key_down ? "keyDown" : "keyUp";
    const auto action = bound_action(rendered, step.node_id, event);
    if (action.empty()) {
        *error = "scenario target has no " + std::string(event) + " binding: " + step.node_id;
        return false;
    }
    namespace json = authoring::application_json;
    return application.dispatch(action, json::write_sorted(json::Value(json::Object{
        {"key", json::Value(step.value)},
        {"source", json::Value(std::string("scenario"))},
        {"repeat", json::Value(false)},
    })), rendered, error);
}

bool drag_node(JsApplication& application, RenderedApplication& rendered,
               const AutomationStep& step, std::string* error) {
    const auto binding = std::find_if(
        rendered.interactions.begin(), rendered.interactions.end(),
        [&](const Interaction& item) { return item.node_id == step.node_id && item.event == "drag"; });
    if (binding == rendered.interactions.end()) {
        *error = "scenario drag target has no drag binding: " + step.node_id;
        return false;
    }
    const auto bounds = binding->bounds;
    const graphics::Point start{bounds.x + bounds.width / 2, bounds.y + bounds.height / 2};
    const graphics::Point end{start.x + step.dx, start.y + step.dy};
    graphics::PointerRouter router([&](auto point, auto target) {
        return pick_pointer_target(rendered, point, target);
    });
    constexpr auto primary = graphics::PointerButton::primary;
    auto down = router.down(start, primary);
    if (router.captured() != step.node_id) {
        *error = "scenario drag hit a different target or missed: " + step.node_id;
        return false;
    }
    bool delivered_drag = false;
    const auto deliver = [&](const std::vector<PointerEvent>& events) {
        for (const auto& event : events) {
            const auto action = bound_action(rendered, event.node_id, pointer_event_name(event.kind));
            if (action.empty()) continue;
            if (!application.dispatch(action, pointer_payload(event), rendered, error)) return false;
            delivered_drag |= event.kind == PointerEvent::Kind::drag && event.node_id == step.node_id;
        }
        return true;
    };
    if (!deliver(down) || !deliver(router.move(end)) || !deliver(router.up(end, primary))) return false;
    if (!delivered_drag) *error = "scenario drag produced no bound drag event: " + step.node_id;
    return delivered_drag;
}

}  // namespace

bool runs_headless(const Options& options) {
    return options.no_window || options.manual_clock || !options.dump_tree.empty() ||
           !options.capture.empty() || !options.steps.empty() || !options.state_file.empty();
}

int run_headless(const Options& options, std::string_view bundle,
                 const authoring::JsApplicationOptions& application_options) {
    std::string error;
    ComponentRegistry components;
    if (!load_components(options.components, components, &error)) {
        std::cerr << error << '\n';
        return 1;
    }
    auto application = JsApplication::create(
        bundle, application_options, &error);
    RenderedApplication rendered;
    if (!application ||
        (!options.service_capabilities.empty() &&
         !application->configure_service_host(
             options.service_capabilities, &error)) ||
        !application->render(rendered, &error)) {
        std::cerr << error << '\n';
        return 1;
    }
    if (!restore_persisted_state(*application, rendered, options.state_file, &error)) {
        std::cerr << error << '\n';
        return 1;
    }
    authoring::PumpResult idle;
    if (!settle(*application, options, rendered, idle, &error)) {
        std::cerr << error << '\n';
        return 1;
    }
    if (!components.expand(rendered.scene, &error)) {
        std::cerr << error << '\n';
        return 1;
    }
    for (const auto& step : options.steps) {
        bool succeeded = false;
        std::string pending_capture;
        switch (step.kind) {
            case AutomationStep::Kind::press:
                succeeded = press_node(*application, rendered, step.node_id, &error);
                break;
            case AutomationStep::Kind::input:
                succeeded = input_node(
                    *application, rendered, step.node_id, step.value,
                    "scenario", &error);
                break;
            case AutomationStep::Kind::key:
                succeeded = key_node(
                    *application, rendered, step.node_id, step.value,
                    "scenario", &error);
                break;
            case AutomationStep::Kind::key_down:
            case AutomationStep::Kind::key_up:
                succeeded = keyboard_step(*application, rendered, step, &error);
                break;
            case AutomationStep::Kind::focus:
                succeeded = focus_node(rendered, step.node_id, &error);
                break;
            case AutomationStep::Kind::compose:
                succeeded = compose_node(
                    *application, rendered, step.node_id, step.value, &error);
                break;
            case AutomationStep::Kind::assert_accessibility:
                succeeded = assert_accessibility_node(
                    rendered, step.node_id, step.value, &error);
                break;
            case AutomationStep::Kind::assert_text:
                succeeded = assert_node_text(
                    rendered, step.node_id, step.value, &error);
                break;
            case AutomationStep::Kind::drag:
                succeeded = drag_node(*application, rendered, step, &error);
                break;
            case AutomationStep::Kind::touch:
                succeeded = touch_node(
                    *application, rendered, step.node_id, step.value, &error);
                break;
            case AutomationStep::Kind::command: {
                // A command step passes only when the command is defined,
                // its handler ran, and the rendered tree changed.
                bool present = false;
                bool changed = false;
                if (!application->has_command(step.node_id, present, &error)) break;
                if (!present) {
                    error = "scenario command is not defined: " + step.node_id;
                    break;
                }
                if (!application->invoke_command(
                        step.node_id, rendered, changed, &error)) {
                    if (error.empty()) {
                        error = "scenario command did not run: " + step.node_id;
                    }
                    break;
                }
                if (!changed) {
                    error = "scenario command had no rendered effect: " + step.node_id;
                    break;
                }
                succeeded = true;
                std::cout << "command=" << step.node_id << " invoked=1 changed=1\n";
                break;
            }
            case AutomationStep::Kind::service_result: {
                succeeded =
                    application->enqueue_service_response(step.value, &error) &&
                    press_node(
                        *application, rendered, step.node_id, &error);
                bool empty = false;
                if (succeeded) {
                    succeeded = application->service_response_queue_empty(
                        empty, &error) && empty;
                    if (!succeeded && error.empty()) {
                        error = "scenario service response was not consumed by " +
                                step.node_id;
                    }
                }
                break;
            }
            case AutomationStep::Kind::capture:
                succeeded = true;
                pending_capture = step.value;
                break;
            case AutomationStep::Kind::advance:
                succeeded = options.manual_clock &&
                    advance_clock(*application, std::stoull(step.value),
                                  rendered, &error);
                if (!succeeded && error.empty()) {
                    error = "scenario advance requires --manual-clock";
                }
                break;
            case AutomationStep::Kind::expected_throw: {
                const bool dispatched = press_node(
                    *application, rendered, step.node_id, &error);
                std::string comparable = error;
                for (std::size_t position = 0;
                     (position = comparable.find("\\/", position)) !=
                         std::string::npos;) {
                    comparable.replace(position, 2U, "/");
                    ++position;
                }
                succeeded =
                    !dispatched &&
                    comparable.find(step.value) != std::string::npos;
                if (succeeded) {
                    error.clear();
                } else if (dispatched) {
                    error = "scenario expected mapped throw from " + step.node_id;
                }
                break;
            }
        }
        if (!succeeded ||
            !settle(*application, options, rendered, idle, &error) ||
            !components.expand(rendered.scene, &error) ||
            !persist_state(*application, options.state_file, &error)) {
            std::cerr << error << '\n';
            return 1;
        }
        if (!pending_capture.empty()) {
            FrameInfo step_frame;
            const auto directory = options.capture_dir.empty()
                ? std::filesystem::path(".") : options.capture_dir;
            const auto capture = directory / (pending_capture + ".png");
            if (!capture_frame(rendered, capture, options.capture_scale,
                               step_frame, std::nullopt, &error)) {
                std::cerr << error << '\n';
                return 1;
            }
            std::error_code failure;
            if (!std::filesystem::is_regular_file(capture, failure)) {
                std::cerr << "scenario capture is not a file: " << std::quoted(path_text(capture)) << '\n';
                return 1;
            }
        }
    }
    if (!options.dump_tree.empty()) {
        if (!write_output(options.dump_tree, authoring::tree_dump_json(rendered) + '\n')) {
            std::cerr << "could not write tree dump: " << std::quoted(path_text(options.dump_tree)) << '\n';
            return 1;
        }
    }
    const auto width = static_cast<std::uint32_t>(rendered.scene.width);
    const auto height = static_cast<std::uint32_t>(rendered.scene.height);
    if ((options.expected_width && *options.expected_width != width) ||
        (options.expected_height && *options.expected_height != height)) {
        std::cerr << "rendered viewport " << width << 'x' << height
                  << " does not match scenario viewport\n";
        return 1;
    }
    FrameInfo frame;
    if (!capture_frame(rendered, options.capture, options.capture_scale, frame,
                       options.capture_reference_content, &error)) {
        std::cerr << error << '\n';
        return 1;
    }
    const std::uint32_t pixel_width = frame.pixel_width;
    const std::uint32_t pixel_height = frame.pixel_height;
    const std::size_t png_bytes = frame.png_bytes;
    std::cout << "vellum-app-host: renderer=Skia Graphite backend=" << frame.backend << ' '
              << "fallback=false width=" << pixel_width
              << " height=" << pixel_height
              << " interactions=" << rendered.interactions.size()
              << " text_inputs=" << rendered.text_inputs.size()
              << " components=" << components.size()
              << " png_bytes=" << png_bytes << '\n';
    return 0;
}

}  // namespace vellum::app_host
