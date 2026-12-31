#import <Cocoa/Cocoa.h>
#import <Metal/Metal.h>
#import <QuartzCore/CADisplayLink.h>
#import <QuartzCore/CAMetalLayer.h>

#include <vellum/authoring/js_application.hpp>
#include <vellum/graphics/capture_stats.hpp>
#include <vellum/graphics/frame_driver.hpp>
#include <vellum/graphics/hit_test.hpp>
#include <vellum/graphics/image_asset.hpp>
#include <vellum/graphics/pointer_router.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>

#include <vellum/graphics/dawn_native_bootstrap.hpp>

#include <vellum/app_host/application_host.hpp>
#include "component_registry.hpp"
#include "frame_failure_log_policy.hpp"
#include "macos_accessibility.hpp"
#include "options.hpp"
#include "text_semantics.hpp"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <memory>
#include <optional>
#include <sstream>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace {

using vellum::authoring::Interaction;
using vellum::authoring::JsApplication;
using vellum::authoring::RenderedApplication;
using vellum::authoring::TextInputControl;
using vellum::graphics::FrameDriver;
using vellum::graphics::SkiaDawnSurface;
using vellum::app_host::ComponentModuleSpec;
using vellum::app_host::ComponentRegistry;
using vellum::app_host::MacAccessibilityBridge;
using vellum::app_host::AutomationStep;
using vellum::app_host::Options;
using vellum::app_host::parse_options;
using namespace vellum::app_host::text_semantics;

std::string cpp_string(NSString* value) {
    if (value == nil) return {};
    const char* utf8 = value.UTF8String;
    return utf8 == nullptr ? std::string{} : std::string{utf8};
}

// The window's events are Foundation values.
bool dispatch_payload(JsApplication& application, RenderedApplication& rendered,
                      std::string_view action, NSDictionary* payload, std::string* error) {
    NSData* data = [NSJSONSerialization dataWithJSONObject:payload options:0 error:nil];
    if (data == nil || data.length > 68U * 1024U) {
        if (error) *error = "event payload could not be serialized within its bound";
        return false;
    }
    return application.dispatch(
        action, {static_cast<const char*>(data.bytes), data.length}, rendered, error);
}

constexpr std::size_t kMaximumStateBytes = 16U * 1024U * 1024U;
std::filesystem::path bundled_application_script() {
    NSString* resource = [NSBundle.mainBundle pathForResource:@"app" ofType:@"js"];
    return resource == nil ? std::filesystem::path{} :
                             std::filesystem::path(resource.UTF8String);
}

std::vector<ComponentModuleSpec> bundled_component_modules() {
    NSString* plugins = NSBundle.mainBundle.builtInPlugInsPath;
    if (plugins == nil) return {};
    const std::filesystem::path directory =
        std::filesystem::path(plugins.UTF8String) / "VellumComponents";
    std::error_code error;
    if (!std::filesystem::is_directory(directory, error)) return {};
    std::vector<ComponentModuleSpec> output;
    for (const auto& entry : std::filesystem::directory_iterator(directory, error)) {
        if (error) return {};
        if (entry.is_regular_file() && entry.path().extension() == ".dylib") {
            output.push_back({.component_id = entry.path().stem().string(),
                              .path = entry.path()});
        }
    }
    std::sort(output.begin(), output.end(), [](const auto& left, const auto& right) {
        return left.component_id < right.component_id;
    });
    return output;
}

bool read_file(const std::filesystem::path& path, std::string& output) {
    std::ifstream input(path, std::ios::binary);
    std::ostringstream contents;
    contents << input.rdbuf();
    if (!input || contents.str().empty()) return false;
    output = contents.str();
    return true;
}

bool load_bundle_images(const std::filesystem::path& bundle,
                        vellum::authoring::JsApplicationOptions& options, std::string& error) {
    auto sidecar = bundle;
    sidecar += ".images.json";
    std::error_code filesystem_error;
    const auto size = std::filesystem::file_size(sidecar, filesystem_error);
    if (filesystem_error == std::errc::no_such_file_or_directory) return true;
    if (filesystem_error || size > 96U * 1024U * 1024U) {
        error = "could not read native bundle images within the encoded size limit";
        return false;
    }
    NSString* path = [NSString stringWithUTF8String:sidecar.c_str()];
    NSData* data = [NSData dataWithContentsOfFile:path];
    id catalog = data == nil ? nil
        : [NSJSONSerialization JSONObjectWithData:data options:0 error:nullptr];
    if (![catalog isKindOfClass:NSDictionary.class]) {
        error = "native bundle image catalog must be a JSON object";
        return false;
    }
    NSDictionary* images = static_cast<NSDictionary*>(catalog);
    std::size_t decoded_bytes = 0;
    for (NSString* name in [images.allKeys sortedArrayUsingSelector:@selector(compare:)]) {
        id encoded = images[name];
        NSData* bytes = [encoded isKindOfClass:NSString.class]
            ? [[NSData alloc] initWithBase64EncodedString:encoded options:0] : nil;
        if (bytes == nil) {
            error = "native bundle image is not base64";
            return false;
        }
        const std::span<const std::uint8_t> input{
            static_cast<const std::uint8_t*>(bytes.bytes), bytes.length};
        const auto dimensions = vellum::graphics::png_header_dimensions(input);
        if (!dimensions || !vellum::graphics::image_dimensions_fit(
                dimensions->width, dimensions->height) ||
            (decoded_bytes += std::size_t{dimensions->width} * dimensions->height * 4U) >
                vellum::graphics::kMaxImageBytes) {
            error = "native bundle image exceeds the decoded size limit or has an invalid header";
            return false;
        }
        if (!vellum::graphics::normalize_content_hash(name.UTF8String)) {
            error = "native bundle image key must be a SHA-256 content hash";
            return false;
        }
        auto asset = SkiaDawnSurface::decode_image_asset(input, name.UTF8String, &error);
        if (!asset) return false;
        options.images.push_back(std::move(asset));
    }
    return true;
}

CAMetalLayer* make_metal_layer(std::uint32_t width, std::uint32_t height, float scale) {
    CAMetalLayer* layer = [CAMetalLayer layer];
    layer.device = MTLCreateSystemDefaultDevice();
    layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    layer.framebufferOnly = NO;
    layer.contentsScale = scale;
    layer.drawableSize = CGSizeMake(width * scale, height * scale);
    return layer;
}

bool validate_gpu(const SkiaDawnSurface& surface, bool native, std::string* error) {
    const auto& evidence = surface.evidence();
    if (evidence.available && evidence.native_surface == native && !evidence.fallback &&
        evidence.renderer == "Skia Graphite" && evidence.backend == "Metal") {
        return true;
    }
    if (error) *error = "renderer is not native Skia Graphite on Dawn/Metal";
    return false;
}

bool load_components(const std::vector<ComponentModuleSpec>& specs,
                     ComponentRegistry& registry, std::string* error) {
    for (const auto& spec : specs) {
        if (!registry.load(spec, error)) return false;
    }
    return true;
}

bool read_state_file(const std::filesystem::path& path, std::string& output,
                     std::string* error) {
    if (path.empty() || !std::filesystem::exists(path)) return true;
    std::error_code filesystem_error;
    if (!std::filesystem::is_regular_file(path, filesystem_error) || filesystem_error ||
        std::filesystem::file_size(path, filesystem_error) > kMaximumStateBytes ||
        filesystem_error) {
        if (error) *error = "persisted state is not a regular file within 16 MiB";
        return false;
    }
    std::ifstream input(path, std::ios::binary);
    std::ostringstream contents;
    contents << input.rdbuf();
    if (!input || contents.str().empty()) {
        if (error) *error = "could not read persisted state";
        return false;
    }
    output = contents.str();
    return true;
}

bool persist_state(JsApplication& application, const std::filesystem::path& path,
                   std::string* error) {
    if (path.empty()) return true;
    std::string snapshot;
    if (!application.snapshot_state(snapshot, error) || snapshot.size() > kMaximumStateBytes) {
        if (error && error->empty()) *error = "state snapshot exceeds 16 MiB";
        return false;
    }
    std::error_code filesystem_error;
    if (!path.parent_path().empty()) {
        std::filesystem::create_directories(path.parent_path(), filesystem_error);
    }
    if (filesystem_error) {
        if (error) *error = "could not create persisted state directory";
        return false;
    }
    NSData* data = [NSData dataWithBytes:snapshot.data() length:snapshot.size()];
    NSURL* url = [NSURL fileURLWithPath:
        [[NSString alloc] initWithUTF8String:path.string().c_str()]];
    NSError* write_error = nil;
    if (![data writeToURL:url options:NSDataWritingAtomic error:&write_error]) {
        if (error) *error = "could not atomically write persisted state";
        return false;
    }
    return true;
}

bool restore_persisted_state(JsApplication& application, RenderedApplication& rendered,
                             const std::filesystem::path& path, std::string* error) {
    std::string snapshot;
    if (!read_state_file(path, snapshot, error)) return false;
    return snapshot.empty() || application.restore_state(snapshot, rendered, error);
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
    std::filesystem::create_directories(output.parent_path(), filesystem_error);
    if (filesystem_error) {
        if (error) *error = "could not create capture directory";
        return false;
    }
    std::ofstream file(output, std::ios::binary);
    file.write(reinterpret_cast<const char*>(png.data()),
               static_cast<std::streamsize>(png.size()));
    if (!file) {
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
};

std::unique_ptr<SkiaDawnSurface> render_offscreen(
    const RenderedApplication& rendered, std::uint32_t scale, std::string* error) {
    if (!vellum::app_host::register_native_dawn_bootstrap(error)) return {};
    auto surface = SkiaDawnSurface::create(
        {.width = static_cast<std::uint32_t>(rendered.scene.width),
         .height = static_cast<std::uint32_t>(rendered.scene.height),
         .scale = static_cast<float>(scale)},
        error);
    if (!surface || !validate_gpu(*surface, false, error) ||
        !surface->render(rendered.scene, error)) return {};
    return surface;
}

bool capture_frame(const RenderedApplication& rendered,
                   const std::filesystem::path& png_path,
                   std::uint32_t scale, FrameInfo& frame,
                   std::optional<std::size_t> reference_content,
                   std::string* error) {
    auto surface = render_offscreen(rendered, scale, error);
    if (!surface) return false;
    std::vector<std::uint8_t> rgba;
    if (!surface->capture_rgba(rgba, frame.pixel_width, frame.pixel_height, error)) {
        return false;
    }
    const auto stats = vellum::graphics::analyze_capture_rgba(
        rgba, frame.pixel_width, frame.pixel_height);
    if (!vellum::graphics::passes_content_floor(stats, reference_content)) {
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
            RenderedApplication& rendered, vellum::authoring::PumpResult& idle,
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
    vellum::authoring::PumpResult result;
    while (milliseconds > 0U) {
        const std::uint64_t step = std::min(milliseconds, kStepMilliseconds);
        if (!application.pump(step, 4096, rendered, result, error)) return false;
        milliseconds -= step;
    }
    return true;
}

std::string key_action(const RenderedApplication& rendered, std::string_view node,
                       std::string_view event) {
    const auto interaction = std::find_if(rendered.interactions.begin(), rendered.interactions.end(),
        [&](const Interaction& item) { return item.node_id == node && item.event == event; });
    return interaction == rendered.interactions.end() ? std::string{} : interaction->action;
}

bool keyboard_step(JsApplication& application, RenderedApplication& rendered,
                   const AutomationStep& step, std::string* error) {
    const auto event = step.kind == AutomationStep::Kind::key_down ? "keyDown" : "keyUp";
    const auto action = key_action(rendered, step.node_id, event);
    if (action.empty()) {
        *error = "scenario target has no " + std::string(event) + " binding: " + step.node_id;
        return false;
    }
    return dispatch_payload(application, rendered, action,
        @{@"key": [NSString stringWithUTF8String:step.value.c_str()],
          @"source": @"scenario", @"repeat": @NO}, error);
}

bool drag_node(JsApplication& application, RenderedApplication& rendered,
               const AutomationStep& step, std::string* error);

int run_headless(const Options& options, std::string_view bundle,
                 const vellum::authoring::JsApplicationOptions& application_options) {
    @autoreleasepool {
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
        vellum::authoring::PumpResult idle;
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
                if (!capture_frame(rendered, directory / (pending_capture + ".png"),
                                   options.capture_scale,
                                   step_frame, std::nullopt, &error)) {
                    std::cerr << error << '\n';
                    return 1;
                }
            }
        }
        if (!options.dump_tree.empty()) {
            std::ofstream dump(options.dump_tree, std::ios::binary | std::ios::trunc);
            dump << vellum::authoring::tree_dump_json(rendered) << '\n';
            if (!dump) {
                std::cerr << "could not write tree dump: " << options.dump_tree << '\n';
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
        std::cout << "vellum-app-host: renderer=Skia Graphite backend=Metal "
                  << "fallback=false width=" << pixel_width
                  << " height=" << pixel_height
                  << " interactions=" << rendered.interactions.size()
                  << " text_inputs=" << rendered.text_inputs.size()
                  << " components=" << components.size()
                  << " png_bytes=" << png_bytes << '\n';
    }
    return 0;
}

std::filesystem::path packaged_state_path() {
    id capability = NSBundle.mainBundle.infoDictionary[@"VellumPersistence"];
    if (![capability isKindOfClass:NSString.class] ||
        ![static_cast<NSString*>(capability) isEqualToString:@"state-v1"]) {
        return {};
    }
    NSString* identifier = NSBundle.mainBundle.bundleIdentifier;
    if (identifier.length == 0U) return {};
    NSURL* root = [NSFileManager.defaultManager
        URLForDirectory:NSApplicationSupportDirectory
               inDomain:NSUserDomainMask
      appropriateForURL:nil
                 create:NO
                  error:nil];
    if (root == nil) return {};
    NSURL* state = [[root URLByAppendingPathComponent:identifier isDirectory:YES]
        URLByAppendingPathComponent:@"vellum-state-v1.json" isDirectory:NO];
    return std::filesystem::path(state.path.UTF8String);
}

std::vector<ComponentModuleSpec> interactive_component_specs;
vellum::authoring::JsApplicationOptions interactive_application_options;

using vellum::graphics::PointerEvent;
using vellum::graphics::PointerModifiers;
using vellum::graphics::PointerTarget;

PointerModifiers pointer_modifiers(NSEvent* event) {
    const NSEventModifierFlags flags = event.modifierFlags;
    return {
        .shift = (flags & NSEventModifierFlagShift) != 0,
        .control = (flags & NSEventModifierFlagControl) != 0,
        .alt = (flags & NSEventModifierFlagOption) != 0,
        .meta = (flags & NSEventModifierFlagCommand) != 0,
    };
}

const char* pointer_event_name(PointerEvent::Kind kind) {
    switch (kind) {
    case PointerEvent::Kind::press: return "press";
    case PointerEvent::Kind::release: return "release";
    case PointerEvent::Kind::click: return "click";
    case PointerEvent::Kind::drag: return "drag";
    case PointerEvent::Kind::cancel: return "cancel";
    case PointerEvent::Kind::hover_enter: return "hoverEnter";
    case PointerEvent::Kind::hover_leave: return "hoverLeave";
    case PointerEvent::Kind::wheel: return "wheel";
    }
    return "";
}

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

NSDictionary* pointer_payload(const PointerEvent& event) {
    return @{
        @"pointerType": @"mouse",
        @"x": @(event.position.x),
        @"y": @(event.position.y),
        @"startX": @(event.start.x),
        @"startY": @(event.start.y),
        @"deltaX": @(event.delta.x),
        @"deltaY": @(event.delta.y),
        @"over": @(event.over),
        @"shift": @(event.modifiers.shift),
        @"control": @(event.modifiers.control),
        @"alt": @(event.modifiers.alt),
        @"meta": @(event.modifiers.meta),
    };
}

std::optional<std::string> pick_pointer_target(
    const RenderedApplication& rendered, vellum::graphics::Point point, PointerTarget target) {
    const auto ids = interactive_nodes(rendered, target);
    if (ids.empty()) return std::nullopt;
    const auto& ignored = rendered.pointer_transparent_nodes;
    return vellum::graphics::pick(rendered.scene, point, {
        .interactive = &ids,
        .ignore_subtrees = ignored.empty() ? nullptr : &ignored,
    });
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
    const vellum::graphics::Point start{bounds.x + bounds.width / 2, bounds.y + bounds.height / 2};
    const vellum::graphics::Point end{start.x + step.dx, start.y + step.dy};
    vellum::graphics::PointerRouter router([&](auto point, auto target) {
        return pick_pointer_target(rendered, point, target);
    });
    constexpr auto primary = vellum::graphics::PointerButton::primary;
    auto down = router.down(start, primary);
    if (router.captured() != step.node_id) {
        *error = "scenario drag hit a different target or missed: " + step.node_id;
        return false;
    }
    bool delivered_drag = false;
    const auto deliver = [&](const std::vector<PointerEvent>& events) {
        for (const auto& event : events) {
            const auto action = std::find_if(
                rendered.interactions.begin(), rendered.interactions.end(),
                [&](const Interaction& item) {
                    return item.node_id == event.node_id && item.event == pointer_event_name(event.kind);
                });
            if (action == rendered.interactions.end()) continue;
            const auto name = action->action;
            const bool dispatched =
                dispatch_payload(application, rendered, name, pointer_payload(event), error);
            if (!dispatched) return false;
            delivered_drag |= event.kind == PointerEvent::Kind::drag && event.node_id == step.node_id;
        }
        return true;
    };
    if (!deliver(down) || !deliver(router.move(end)) || !deliver(router.up(end, primary))) return false;
    if (!delivered_drag) *error = "scenario drag produced no bound drag event: " + step.node_id;
    return delivered_drag;
}

}  // namespace

@interface VellumApplicationView : NSView <NSTextInputClient> {
@private
    std::unique_ptr<JsApplication> _application;
    std::unique_ptr<ComponentRegistry> _components;
    RenderedApplication _rendered;
    std::unique_ptr<SkiaDawnSurface> _surface;
    std::unique_ptr<FrameDriver> _driver;
    id _displayLink;
    NSTimer* _frameTimer;
    vellum::app_host::FrameFailureLogPolicy _failedFrameLog;
    id _motionObserver;
    std::filesystem::path _persistencePath;
    std::string _focusedInputId;
    NSRange _selectedTextRange;
    NSRange _markedTextRange;
    NSMutableAttributedString* _markedText;
    std::unique_ptr<MacAccessibilityBridge> _accessibility;
    NSTimer* _asyncTimer;
    std::unique_ptr<vellum::graphics::PointerRouter> _pointer;
    NSTrackingArea* _trackingArea;
    std::unordered_map<unsigned short, std::pair<std::string, std::string>> _heldKeys;
    vellum::app_host::StateObserver _stateObserver;
    std::string _publishedState;
    BOOL _embedded;
    std::uint64_t _applicationGeneration;
    BOOL _publishingState;
}
- (instancetype)initWithFrame:(NSRect)frame
                     embedded:(BOOL)embedded
                       bundle:(const std::string&)bundle
                   components:(const std::vector<ComponentModuleSpec>&)components
                       options:(const vellum::authoring::JsApplicationOptions&)options
              persistencePath:(const std::filesystem::path&)persistencePath
                 initialState:(std::string_view)initialState
                     observer:(vellum::app_host::StateObserver)observer;
- (BOOL)capturePng:(std::vector<std::uint8_t>&)png error:(std::string&)error;
- (BOOL)dispatchPointer:(vellum::app_host::PointerPhase)phase
                     at:(vellum::graphics::Point)point error:(std::string&)error;
- (BOOL)dispatchHostAction:(std::string_view)action payload:(std::string_view)payload
                     error:(std::string*)error;
- (BOOL)resizeSurfaceForCurrentBounds:(std::string*)error;
- (BOOL)reloadBundle:(const std::string&)bundle
             options:(const vellum::authoring::JsApplicationOptions&)options
        initialState:(std::string_view)initialState
            observer:(vellum::app_host::StateObserver)observer
               error:(std::string*)error;
- (BOOL)installBundle:(const std::string&)bundle
           components:(const std::vector<ComponentModuleSpec>&)components
              options:(const vellum::authoring::JsApplicationOptions&)options
         initialState:(std::string_view)initialState
             observer:(vellum::app_host::StateObserver)observer
                error:(std::string*)error;
@end

@implementation VellumApplicationView
- (instancetype)initWithFrame:(NSRect)frame
                     embedded:(BOOL)embedded
                       bundle:(const std::string&)bundle
                   components:(const std::vector<ComponentModuleSpec>&)components
                       options:(const vellum::authoring::JsApplicationOptions&)options
              persistencePath:(const std::filesystem::path&)persistencePath
                 initialState:(std::string_view)initialState
                     observer:(vellum::app_host::StateObserver)observer {
    self = [super initWithFrame:frame];
    if (self) {
        _embedded = embedded;
        _persistencePath = persistencePath;
        std::string error;
        if (![self installBundle:bundle components:components options:options
                    initialState:initialState observer:std::move(observer) error:&error]) {
            NSLog(@"Vellum application initialization failed: %s", error.c_str());
            return nil;
        }
        self.wantsLayer = YES;
        self.layer = make_metal_layer(
            static_cast<std::uint32_t>(frame.size.width),
            static_cast<std::uint32_t>(frame.size.height), 1.0F);
        __weak VellumApplicationView* weakSelf = self;
        _pointer = std::make_unique<vellum::graphics::PointerRouter>(
            [weakSelf](vellum::graphics::Point point, PointerTarget target) {
                VellumApplicationView* owner = weakSelf;
                return owner == nil ? std::optional<std::string>{}
                                    : [owner pickAt:point target:target];
            });
    }
    return self;
}

- (BOOL)reloadBundle:(const std::string&)bundle
             options:(const vellum::authoring::JsApplicationOptions&)options
        initialState:(std::string_view)initialState
            observer:(vellum::app_host::StateObserver)observer
               error:(std::string*)error {
    if (!_embedded || _publishingState) {
        *error = "reload requires an embedded application outside its state observer";
        return NO;
    }
    return [self installBundle:bundle components:{} options:options initialState:initialState
                      observer:std::move(observer) error:error];
}

- (BOOL)installBundle:(const std::string&)bundle
           components:(const std::vector<ComponentModuleSpec>&)components
              options:(const vellum::authoring::JsApplicationOptions&)options
         initialState:(std::string_view)initialState
             observer:(vellum::app_host::StateObserver)observer
                error:(std::string*)error {
    // Prepare the complete replacement before disturbing any live input.
    auto registry = std::make_unique<ComponentRegistry>();
    auto application = JsApplication::create(bundle, options, error);
    RenderedApplication rendered;
    std::string published;
    if (!application || !load_components(components, *registry, error) ||
        !application->render(rendered, error) ||
        (!initialState.empty() && !application->restore_state(initialState, rendered, error)) ||
        !restore_persisted_state(*application, rendered, _persistencePath, error) ||
        !registry->expand(rendered.scene, error) ||
        ![self publishModel:*application observer:observer previous:published error:error]) {
        return NO;
    }

    if (_application) {
        [self releaseApplicationKeys];
        [self deliverPointerEvents:_pointer->leave()];
        _focusedInputId.clear();
        if (_markedTextRange.location != NSNotFound) [self.inputContext discardMarkedText];
    }
    _rendered = std::move(rendered);
    _application = std::move(application);
    _components = std::move(registry);
    _stateObserver = std::move(observer);
    _publishedState = std::move(published);
    _selectedTextRange = NSMakeRange(NSNotFound, 0);
    _markedTextRange = NSMakeRange(NSNotFound, 0);
    _markedText = [[NSMutableAttributedString alloc] init];
    // An accessibility client can retain an old action after a reload.
    // Node IDs are local to each application, even when the names match.
    const auto generation = ++_applicationGeneration;
    __weak VellumApplicationView* weakOwner = self;
    _accessibility = std::make_unique<MacAccessibilityBridge>(
        self,
        [weakOwner, generation](std::string_view nodeId) {
            VellumApplicationView* owner = weakOwner;
            if (owner == nil || owner->_applicationGeneration != generation) return false;
            return [owner performSemanticPress:std::string(nodeId)] == YES;
        },
        [weakOwner, generation](std::string_view nodeId) {
            VellumApplicationView* owner = weakOwner;
            if (owner == nil || owner->_applicationGeneration != generation) return false;
            return [owner focusSemanticInput:std::string(nodeId)] == YES;
        },
        [weakOwner, generation](std::string_view nodeId, std::string_view value) {
            VellumApplicationView* owner = weakOwner;
            if (owner == nil || owner->_applicationGeneration != generation) return false;
            return [owner setSemanticInput:std::string(nodeId)
                                     value:std::string(value)] == YES;
        });
    _accessibility->sync(_rendered.accessibility_nodes);
    if (!_asyncTimer.valid) {
        __weak VellumApplicationView* weakSelf = self;
        _asyncTimer = [NSTimer scheduledTimerWithTimeInterval:0.016
                                                       repeats:YES
                                                         block:^(NSTimer* timer) {
            [weakSelf pumpAsyncWork:timer];
        }];
    }
    // Keep the current drawable on screen until the replacement presents.
    // Reset retained damage and the animation clock even for reused node IDs.
    if (_surface && _driver) {
        _surface->invalidate(vellum::graphics::InvalidationReason::reload);
        _driver->suspend();
        _driver->set_clock(0.0);
        [self startFramesAfterAttachment];
    }
    return YES;
}

- (BOOL)capturePng:(std::vector<std::uint8_t>&)png error:(std::string&)error {
    auto surface = render_offscreen(_rendered, 1, &error);
    return surface && surface->capture_png(png, &error);
}

- (BOOL)isFlipped { return YES; }
- (BOOL)acceptsFirstResponder { return YES; }
- (BOOL)acceptsFirstMouse:(NSEvent*)event {
    // A host can keep a different window key while an editor is visible.
    // Let the activating press start the gesture in an embedded editor.
    if (_embedded && event.type == NSEventTypeLeftMouseDown) return YES;
    return [super acceptsFirstMouse:event];
}
- (BOOL)isAccessibilityElement { return NO; }
- (NSArray*)accessibilityChildren {
    return _accessibility == nullptr ? @[] : _accessibility->children();
}

- (void)dealloc {
    [NSNotificationCenter.defaultCenter removeObserver:self];
    [_asyncTimer invalidate];
    [self stopFrames];
    if (_motionObserver != nil) {
        [NSWorkspace.sharedWorkspace.notificationCenter removeObserver:_motionObserver];
    }
}

- (void)startFrames {
    if (_driver == nullptr || self.window == nil) return;
    if (@available(macOS 14.0, *)) {
        if (_displayLink == nil) {
            _displayLink = [self displayLinkWithTarget:self selector:@selector(frameTick:)];
            [_displayLink addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];
        }
        ((CADisplayLink*)_displayLink).paused = NO;
        return;
    }
    if (_frameTimer == nil) {
        __weak VellumApplicationView* weakSelf = self;
        _frameTimer = [NSTimer scheduledTimerWithTimeInterval:1.0 / 60.0
                                                      repeats:YES
                                                        block:^(NSTimer* timer) {
            (void)timer;
            [weakSelf frameTick:nil];
        }];
    }
}

- (BOOL)resizeSurfaceForCurrentBounds:(std::string*)error {
    if (_surface == nullptr || self.window == nil) return YES;
    CAMetalLayer* layer = static_cast<CAMetalLayer*>(self.layer);
    if (layer == nil) {
        if (error != nullptr) *error = "embedded view has no Metal layer";
        return NO;
    }
    const float scale = static_cast<float>(self.window.backingScaleFactor);
    layer.contentsScale = scale;
    layer.drawableSize = CGSizeMake(self.bounds.size.width * scale,
                                    self.bounds.size.height * scale);
    return _surface->resize(
        static_cast<std::uint32_t>(self.bounds.size.width),
        static_cast<std::uint32_t>(self.bounds.size.height), scale, error);
}

- (void)updateSurfaceForGeometryChange {
    if (_surface == nullptr) return;
    std::string error;
    if (![self resizeSurfaceForCurrentBounds:&error])
        NSLog(@"Vellum embedded surface resize failed: %s", error.c_str());
    [self requestFrame];
}

- (void)setFrameSize:(NSSize)frameSize {
    [super setFrameSize:frameSize];
    [self updateSurfaceForGeometryChange];
}

- (void)viewDidChangeBackingProperties {
    [super viewDidChangeBackingProperties];
    [self updateSurfaceForGeometryChange];
}

- (void)pauseFrames {
    if (_driver != nullptr) _driver->suspend();
    if (@available(macOS 14.0, *)) {
        if (_displayLink != nil) ((CADisplayLink*)_displayLink).paused = YES;
    }
    [_frameTimer invalidate];
    _frameTimer = nil;
}

- (void)stopFrames {
    if (_driver != nullptr) _driver->suspend();
    if (@available(macOS 14.0, *)) {
        [(CADisplayLink*)_displayLink invalidate];
    }
    _displayLink = nil;
    [_frameTimer invalidate];
    _frameTimer = nil;
}

- (void)frameTick:(id)link {
    if (_driver == nullptr || !_surface) return;
    double now = CACurrentMediaTime();
    if (@available(macOS 14.0, *)) {
        if ([link isKindOfClass:CADisplayLink.class]) {
            const double target = ((CADisplayLink*)link).targetTimestamp;
            if (target > 0.0) now = target;
        }
    }
    const auto report = _driver->frame(_rendered.scene, now);
    if (!report.render_ok) {
        // A frame that keeps failing comes back at every refresh.
        const auto decision = _failedFrameLog.observe(CACurrentMediaTime());
        if (decision.write)
            NSLog(@"Vellum frame failed: %s (%u more since the last report)", report.error.c_str(),
                  decision.suppressed);
    }
    if (!report.needs_next_frame) [self pauseFrames];
}

- (void)requestFrame {
    if (_driver != nullptr) _driver->request_frame();
}

- (void)pumpAsyncWork:(NSTimer*)timer {
    (void)timer;
    if (!_application || _publishingState) return;
    std::string error;
    vellum::authoring::PumpResult result;
    if (!_application->pump(16, 1024, _rendered, result, &error)) {
        [_asyncTimer invalidate];
        NSLog(@"Vellum asynchronous work failed: %s", error.c_str());
        return;
    }
    if (result.rendered && ![self finishMutation:&error]) {
        NSLog(@"Vellum asynchronous render failed: %s", error.c_str());
    }
}

- (BOOL)publishModel:(JsApplication&)application
            observer:(const vellum::app_host::StateObserver&)observer
            previous:(std::string&)previous
               error:(std::string*)error {
    if (!observer) return YES;
    std::string next;
    if (!application.snapshot_model(next, error)) return NO;
    if (previous == next) return YES;
    _publishingState = YES;
    try {
        observer(next);
    } catch (const std::exception& exception) {
        _publishingState = NO;
        *error = exception.what();
        return NO;
    } catch (...) {
        _publishingState = NO;
        *error = "state observer rejected the model";
        return NO;
    }
    _publishingState = NO;
    previous = std::move(next);
    return YES;
}

- (BOOL)finishMutation:(std::string*)error {
    if (!_components->expand(_rendered.scene, error)) return NO;
    if (!persist_state(*_application, _persistencePath, error)) return NO;
    if (![self publishModel:*_application observer:_stateObserver
                  previous:_publishedState error:error]) return NO;
    [self requestFrame];
    _accessibility->sync(_rendered.accessibility_nodes);
    return YES;
}

- (BOOL)dispatchHostAction:(std::string_view)action payload:(std::string_view)payload
                     error:(std::string*)error {
    if (_publishingState) {
        *error = "cannot dispatch an action from a state observer";
        return NO;
    }
    return _application->dispatch(action, payload, _rendered, error) &&
           [self finishMutation:error];
}

- (BOOL)performSemanticPress:(const std::string&)nodeId {
    std::string error;
    if (!press_node(*_application, _rendered, nodeId, &error) ||
        ![self finishMutation:&error]) {
        NSLog(@"Vellum accessibility press failed: %s", error.c_str());
        return NO;
    }
    return YES;
}

- (BOOL)prepareInputFocus:(const std::string&)nodeId resetSelection:(BOOL)resetSelection {
    if (!find_text_input(_rendered, nodeId)) return NO;
    // A key-up action can replace the rendered tree, including this input.
    [self releaseApplicationKeys];
    const TextInputControl* input = find_text_input(_rendered, nodeId);
    if (!input) return NO;
    if (resetSelection || _focusedInputId != nodeId) {
        _selectedTextRange = NSMakeRange(
            input->selection_start, input->selection_end - input->selection_start);
        _markedTextRange = NSMakeRange(NSNotFound, 0);
        [_markedText setAttributedString:[[NSAttributedString alloc] initWithString:@""]];
    }
    _focusedInputId = nodeId;
    return YES;
}

- (BOOL)focusSemanticInput:(const std::string&)nodeId {
    if (![self prepareInputFocus:nodeId resetSelection:YES]) return NO;
    return [self.window makeFirstResponder:self];
}

- (BOOL)setSemanticInput:(const std::string&)nodeId
                   value:(const std::string&)value {
    std::string error;
    if (!input_node(
            *_application, _rendered, nodeId, value, "accessibility", &error) ||
        ![self finishMutation:&error]) {
        NSLog(@"Vellum accessibility value change failed: %s", error.c_str());
        return NO;
    }
    return YES;
}

- (void)startFramesAfterAttachment {
    [self startFrames];
    // A host can replace a view in an already visible window. Submit the
    // new layer's first frame before AppKit commits that replacement. The
    // normal tick handles idle suspension, animation and failed-frame retries.
    if (_embedded && self.window.isVisible &&
        (self.window.occlusionState & NSWindowOcclusionStateVisible) &&
        !self.isHiddenOrHasHiddenAncestor && !NSIsEmptyRect(self.bounds)) {
        [self frameTick:nil];
    }
}

- (void)viewDidMoveToWindow {
    [super viewDidMoveToWindow];
    [NSNotificationCenter.defaultCenter removeObserver:self
        name:NSWindowDidResignKeyNotification object:nil];
    if (self.window == nil) {
        [self releaseApplicationKeys];
        if (_pointer != nullptr) [self deliverPointerEvents:_pointer->leave()];
        [self stopFrames];
        return;
    }
    [NSNotificationCenter.defaultCenter addObserver:self selector:@selector(windowResignedKey:)
        name:NSWindowDidResignKeyNotification object:self.window];
    self.window.acceptsMouseMovedEvents = YES;
    if (_surface) {
        [self updateSurfaceForGeometryChange];
        [self startFramesAfterAttachment];
        return;
    }
    CAMetalLayer* layer = static_cast<CAMetalLayer*>(self.layer);
    const float scale = static_cast<float>(self.window.backingScaleFactor);
    layer.contentsScale = scale;
    layer.drawableSize = CGSizeMake(self.bounds.size.width * scale,
                                    self.bounds.size.height * scale);
    std::string error;
    if (!vellum::app_host::register_native_dawn_bootstrap(&error)) {
        NSLog(@"Vellum Dawn bootstrap failed: %s", error.c_str());
        return;
    }
    _surface = SkiaDawnSurface::create(
        {.width = static_cast<std::uint32_t>(self.bounds.size.width),
         .height = static_cast<std::uint32_t>(self.bounds.size.height),
         .scale = scale,
         .native_surface_handle = (__bridge void*)layer},
        &error);
    if (!_surface || !validate_gpu(*_surface, true, &error)) {
        NSLog(@"Vellum GPU initialization failed: %s", error.c_str());
        return;
    }
    SkiaDawnSurface* surface = _surface.get();
    _driver = std::make_unique<FrameDriver>(
        [surface](const vellum::graphics::Scene& scene, std::string* failure) {
            return surface->render_incremental(scene, failure);
        });
    __weak VellumApplicationView* weakSelf = self;
    _driver->set_wake([weakSelf] {
        dispatch_async(dispatch_get_main_queue(), ^{
            VellumApplicationView* owner = weakSelf;
            // Attachment may already have consumed this wake.
            if (owner != nil && owner->_driver && owner->_driver->frame_requested()) {
                [owner startFrames];
            }
        });
    });
    _driver->set_reduced_motion(
        NSWorkspace.sharedWorkspace.accessibilityDisplayShouldReduceMotion);
    _motionObserver = [NSWorkspace.sharedWorkspace.notificationCenter
        addObserverForName:NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification
                    object:nil
                     queue:NSOperationQueue.mainQueue
                usingBlock:^(NSNotification* note) {
        (void)note;
        VellumApplicationView* owner = weakSelf;
        if (owner == nil || owner->_driver == nullptr) return;
        owner->_driver->set_reduced_motion(
            NSWorkspace.sharedWorkspace.accessibilityDisplayShouldReduceMotion);
    }];
    [self startFramesAfterAttachment];
}

- (void)mouseDown:(NSEvent*)event {
    const NSPoint point = [self convertPoint:event.locationInWindow fromView:nil];
    const auto input = std::find_if(
        _rendered.text_inputs.begin(), _rendered.text_inputs.end(),
        [point](const TextInputControl& item) {
            return point.x >= item.bounds.x && point.y >= item.bounds.y &&
                   point.x <= item.bounds.x + item.bounds.width &&
                   point.y <= item.bounds.y + item.bounds.height;
        });
    if (input != _rendered.text_inputs.end()) {
        const std::string nodeId = input->node_id;
        if ([self prepareInputFocus:nodeId resetSelection:NO]) {
            [self.window makeFirstResponder:self];
            NSAccessibilityPostNotification(self, NSAccessibilityFocusedUIElementChangedNotification);
        }
        return;
    }
    _focusedInputId.clear();
    [self deliverPointerEvents:_pointer->down(
        [self pointerLocation:event], vellum::graphics::PointerButton::primary,
        pointer_modifiers(event))];
}

- (void)mouseUp:(NSEvent*)event {
    [self deliverPointerEvents:_pointer->up(
        [self pointerLocation:event], vellum::graphics::PointerButton::primary,
        pointer_modifiers(event))];
}

- (void)mouseDragged:(NSEvent*)event {
    [self deliverPointerEvents:_pointer->move(
        [self pointerLocation:event], pointer_modifiers(event))];
}

- (void)mouseMoved:(NSEvent*)event {
    // AppKit delivers held-button motion through mouseDragged:. A queued
    // hover event must not advance the captured pointer's delta origin.
    if (_pointer->captured()) return;
    [self deliverPointerEvents:_pointer->move(
        [self pointerLocation:event], pointer_modifiers(event))];
}

- (void)mouseExited:(NSEvent*)event {
    if (_pointer->captured()) return;
    [self deliverPointerEvents:_pointer->leave(pointer_modifiers(event))];
}

- (void)scrollWheel:(NSEvent*)event {
    const CGFloat scale = event.hasPreciseScrollingDeltas ? 1.0 : 10.0;
    const auto events = _pointer->wheel(
        [self pointerLocation:event],
        {static_cast<float>(event.scrollingDeltaX * scale),
         static_cast<float>(event.scrollingDeltaY * scale)},
        pointer_modifiers(event));
    if (events.empty()) {
        [super scrollWheel:event];
        return;
    }
    [self deliverPointerEvents:events];
}

- (void)updateTrackingAreas {
    if (_trackingArea != nil) [self removeTrackingArea:_trackingArea];
    _trackingArea = [[NSTrackingArea alloc]
        initWithRect:self.bounds
             options:NSTrackingMouseMoved | NSTrackingMouseEnteredAndExited |
                     NSTrackingActiveInKeyWindow | NSTrackingInVisibleRect
               owner:self
            userInfo:nil];
    [self addTrackingArea:_trackingArea];
    [super updateTrackingAreas];
}

- (vellum::graphics::Point)pointerLocation:(NSEvent*)event {
    const NSPoint point = [self convertPoint:event.locationInWindow fromView:nil];
    return {static_cast<float>(point.x), static_cast<float>(point.y)};
}

- (std::optional<std::string>)pickAt:(vellum::graphics::Point)point
                              target:(PointerTarget)target {
    return pick_pointer_target(_rendered, point, target);
}

- (BOOL)applyPointerEvents:(const std::vector<PointerEvent>&)events
                      error:(std::string*)error {
    for (const auto& event : events) {
        const std::string name = pointer_event_name(event.kind);
        const auto action = std::find_if(_rendered.interactions.begin(), _rendered.interactions.end(),
            [&](const auto& item) { return item.node_id == event.node_id && item.event == name; });
        if (action == _rendered.interactions.end()) continue;
        const std::string binding = action->action;
        if (!dispatch_payload(*_application, _rendered, binding, pointer_payload(event), error) ||
            ![self finishMutation:error]) return NO;
    }
    return YES;
}

- (void)deliverPointerEvents:(const std::vector<PointerEvent>&)events {
    std::string error;
    if (![self applyPointerEvents:events error:&error])
        NSLog(@"Vellum interaction failed: %s", error.c_str());
}

- (BOOL)dispatchPointer:(vellum::app_host::PointerPhase)phase
                     at:(vellum::graphics::Point)point error:(std::string&)error {
    if (_publishingState) {
        error = "cannot dispatch a pointer event from a state observer";
        return NO;
    }
    using vellum::app_host::PointerPhase;
    constexpr auto button = vellum::graphics::PointerButton::primary;
    switch (phase) {
    case PointerPhase::down: {
        auto events = _pointer->down(point, button);
        if (!_pointer->captured()) {
            (void)_pointer->up(point, button);
            error = "pointer did not hit a bound control";
            return NO;
        }
        return [self applyPointerEvents:events error:&error];
    }
    case PointerPhase::move: return [self applyPointerEvents:_pointer->move(point) error:&error];
    case PointerPhase::up: return [self applyPointerEvents:_pointer->up(point, button) error:&error];
    case PointerPhase::cancel: return [self applyPointerEvents:_pointer->cancel() error:&error];
    }
    return NO;
}

- (void)releaseApplicationKeys {
    auto keys = std::move(_heldKeys);
    _heldKeys.clear();
    for (const auto& [code, binding] : keys) {
        (void)code;
        const auto& [key, action] = binding;
        [self dispatchTextAction:action payload:@{
            @"key": [NSString stringWithUTF8String:key.c_str()],
            @"source": @"keyboard", @"repeat": @NO,
        }];
    }
}

- (void)windowResignedKey:(NSNotification*)notification {
    (void)notification;
    if (_pointer != nullptr && _pointer->captured())
        [self deliverPointerEvents:_pointer->cancel()];
    [self releaseApplicationKeys];
}

- (BOOL)resignFirstResponder {
    if (![super resignFirstResponder]) return NO;
    [self releaseApplicationKeys];
    return YES;
}

- (void)keyDown:(NSEvent*)event {
    if (!_focusedInputId.empty()) {
        [self interpretKeyEvents:@[event]];
        return;
    }
    if (_heldKeys.contains(event.keyCode)) return;
    const auto key = cpp_string(event.charactersIgnoringModifiers);
    const auto& root = _rendered.scene.root.id;
    const auto down = key_action(_rendered, root, "keyDown");
    const auto up = key_action(_rendered, root, "keyUp");
    constexpr NSEventModifierFlags shortcuts =
        NSEventModifierFlagCommand | NSEventModifierFlagControl | NSEventModifierFlagOption;
    if ((down.empty() && up.empty()) || key.size() != 1 ||
        key.front() < ' ' || key.front() > '~' || (event.modifierFlags & shortcuts) != 0) {
        [super keyDown:event];
        return;
    }
    if (event.isARepeat) return;
    _heldKeys.emplace(event.keyCode, std::make_pair(key, up));
    [self dispatchTextAction:down payload:@{
        @"key": [NSString stringWithUTF8String:key.c_str()],
        @"source": @"keyboard", @"repeat": @NO,
    }];
}

- (void)keyUp:(NSEvent*)event {
    const auto found = _heldKeys.find(event.keyCode);
    if (found == _heldKeys.end()) {
        [super keyUp:event];
        return;
    }
    auto [key, action] = found->second;
    _heldKeys.erase(found);
    [self dispatchTextAction:action payload:@{
        @"key": [NSString stringWithUTF8String:key.c_str()],
        @"source": @"keyboard", @"repeat": @NO,
    }];
}

- (const TextInputControl*)focusedTextInput {
    return _focusedInputId.empty() ? nullptr :
        find_text_input(_rendered, _focusedInputId);
}

- (BOOL)dispatchTextAction:(const std::string&)action payload:(NSDictionary*)payload {
    if (action.empty()) return YES;
    std::string error;
    if (!dispatch_payload(*_application, _rendered, action, payload, &error) ||
        ![self finishMutation:&error]) {
        NSLog(@"Vellum text interaction failed: %s", error.c_str());
        return NO;
    }
    return YES;
}

- (void)publishSelection {
    const TextInputControl* input = [self focusedTextInput];
    if (input == nullptr || _selectedTextRange.location == NSNotFound) return;
    [self dispatchTextAction:input->selection_change_action payload:@{
        @"selection": @{
            @"start": @(_selectedTextRange.location),
            @"end": @(NSMaxRange(_selectedTextRange)),
        },
    }];
    NSAccessibilityPostNotification(self, NSAccessibilitySelectedTextChangedNotification);
}

- (void)insertText:(id)value replacementRange:(NSRange)replacementRange {
    const TextInputControl* input = [self focusedTextInput];
    if (input == nullptr) return;
    NSString* inserted = [value isKindOfClass:NSAttributedString.class]
        ? [static_cast<NSAttributedString*>(value) string]
        : ([value isKindOfClass:NSString.class] ? value : [value description]);
    NSString* existing = [NSString stringWithUTF8String:input->value.c_str()] ?: @"";
    NSRange target = replacementRange.location != NSNotFound
        ? replacementRange
        : (_markedTextRange.location != NSNotFound ? _markedTextRange : _selectedTextRange);
    if (target.location == NSNotFound || NSMaxRange(target) > existing.length) {
        target = NSMakeRange(existing.length, 0);
    }
    NSString* next = [existing stringByReplacingCharactersInRange:target withString:inserted];
    _selectedTextRange = NSMakeRange(target.location + inserted.length, 0);
    const bool endingComposition = _markedTextRange.location != NSNotFound;
    _markedTextRange = NSMakeRange(NSNotFound, 0);
    [_markedText setAttributedString:[[NSAttributedString alloc] initWithString:@""]];
    const std::string changeAction = input->change_action;
    if (![self dispatchTextAction:changeAction payload:@{
            @"value": next,
            @"inputType": endingComposition ? @"insertCompositionText" : @"insertText",
            @"selection": @{
                @"start": @(_selectedTextRange.location),
                @"end": @(NSMaxRange(_selectedTextRange)),
            },
        }]) return;
    input = [self focusedTextInput];
    if (endingComposition && input != nullptr) {
        [self dispatchTextAction:input->composition_end_action payload:@{
            @"text": inserted,
            @"value": next,
            @"selection": @{
                @"start": @(_selectedTextRange.location),
                @"end": @(NSMaxRange(_selectedTextRange)),
            },
        }];
    }
    [self publishSelection];
}

- (void)setMarkedText:(id)value
        selectedRange:(NSRange)selectedRange
      replacementRange:(NSRange)replacementRange {
    const TextInputControl* input = [self focusedTextInput];
    if (input == nullptr) return;
    NSAttributedString* attributed = [value isKindOfClass:NSAttributedString.class]
        ? value : [[NSAttributedString alloc] initWithString:
            ([value isKindOfClass:NSString.class] ? value : [value description])];
    NSString* text = attributed.string;
    NSString* existing = [NSString stringWithUTF8String:input->value.c_str()] ?: @"";
    const bool starting = _markedTextRange.location == NSNotFound;
    NSRange target = replacementRange.location != NSNotFound
        ? replacementRange
        : (starting ? _selectedTextRange : _markedTextRange);
    if (target.location == NSNotFound || NSMaxRange(target) > existing.length) {
        target = NSMakeRange(existing.length, 0);
    }
    NSString* next = [existing stringByReplacingCharactersInRange:target withString:text];
    _markedTextRange = NSMakeRange(target.location, text.length);
    const NSUInteger selectionOffset =
        std::min(selectedRange.location, text.length);
    const NSUInteger selectionLength =
        std::min(selectedRange.length, text.length - selectionOffset);
    _selectedTextRange = NSMakeRange(
        target.location + selectionOffset, selectionLength);
    [_markedText setAttributedString:attributed];
    const std::string startAction = input->composition_start_action;
    const std::string updateAction = input->composition_update_action;
    const std::string changeAction = input->change_action;
    if (starting && ![self dispatchTextAction:startAction payload:@{
            @"text": @"", @"value": existing,
            @"selection": @{
                @"start": @(target.location), @"end": @(NSMaxRange(target)),
            },
        }]) return;
    if (![self dispatchTextAction:changeAction payload:@{
            @"value": next, @"inputType": @"insertCompositionText",
            @"selection": @{
                @"start": @(_selectedTextRange.location),
                @"end": @(NSMaxRange(_selectedTextRange)),
            },
        }]) return;
    input = [self focusedTextInput];
    if (input != nullptr) {
        [self dispatchTextAction:updateAction payload:@{
            @"text": text, @"value": next,
            @"selection": @{
                @"start": @(_selectedTextRange.location),
                @"end": @(NSMaxRange(_selectedTextRange)),
            },
        }];
    }
}

- (void)unmarkText {
    if (_markedTextRange.location == NSNotFound) return;
    [self insertText:_markedText replacementRange:_markedTextRange];
}

- (NSRange)selectedRange { return _selectedTextRange; }
- (NSRange)markedRange { return _markedTextRange; }
- (BOOL)hasMarkedText { return _markedTextRange.location != NSNotFound; }
- (NSArray<NSAttributedStringKey>*)validAttributesForMarkedText { return @[]; }

- (NSAttributedString*)attributedSubstringForProposedRange:(NSRange)range
                                               actualRange:(NSRangePointer)actualRange {
    const TextInputControl* input = [self focusedTextInput];
    if (input == nullptr) return nil;
    NSString* value = [NSString stringWithUTF8String:input->value.c_str()] ?: @"";
    const NSRange bounded = NSIntersectionRange(range, NSMakeRange(0, value.length));
    if (actualRange != nullptr) *actualRange = bounded;
    return [[NSAttributedString alloc] initWithString:
        [value substringWithRange:bounded]];
}

- (NSUInteger)characterIndexForPoint:(NSPoint)point {
    (void)point;
    return _selectedTextRange.location == NSNotFound ? 0 : _selectedTextRange.location;
}

- (NSRect)firstRectForCharacterRange:(NSRange)range actualRange:(NSRangePointer)actualRange {
    (void)range;
    if (actualRange != nullptr) *actualRange = NSMakeRange(
        _selectedTextRange.location == NSNotFound ? 0 : _selectedTextRange.location, 0);
    const TextInputControl* input = [self focusedTextInput];
    if (input == nullptr || self.window == nil) return NSZeroRect;
    const NSRect local = NSMakeRect(
        input->bounds.x, input->bounds.y,
        input->bounds.width, input->bounds.height);
    return [self.window convertRectToScreen:[self convertRect:local toView:nil]];
}

- (void)doCommandBySelector:(SEL)selector {
    const TextInputControl* input = [self focusedTextInput];
    if (input == nullptr) return;
    NSString* key = nil;
    if (selector == @selector(insertNewline:)) key = @"Enter";
    else if (selector == @selector(deleteBackward:)) key = @"Backspace";
    else if (selector == @selector(deleteForward:)) key = @"Delete";
    else if (selector == @selector(moveLeft:)) key = @"ArrowLeft";
    else if (selector == @selector(moveRight:)) key = @"ArrowRight";
    else if (selector == @selector(moveUp:)) key = @"ArrowUp";
    else if (selector == @selector(moveDown:)) key = @"ArrowDown";
    else if (selector == @selector(moveToBeginningOfLine:)) key = @"Home";
    else if (selector == @selector(moveToEndOfLine:)) key = @"End";
    else if (selector == @selector(cancelOperation:)) key = @"Escape";
    if (key == nil) return;

    NSString* value = [NSString stringWithUTF8String:input->value.c_str()] ?: @"";
    if ([key isEqualToString:@"Backspace"]) {
        NSRange removal = _selectedTextRange;
        if (removal.length == 0 && removal.location > 0) {
            removal = [value rangeOfComposedCharacterSequenceAtIndex:removal.location - 1];
        }
        if (removal.length > 0) [self insertText:@"" replacementRange:removal];
    } else if ([key isEqualToString:@"Delete"]) {
        NSRange removal = _selectedTextRange;
        if (removal.length == 0 && removal.location < value.length) {
            removal = [value rangeOfComposedCharacterSequenceAtIndex:removal.location];
        }
        if (removal.length > 0) [self insertText:@"" replacementRange:removal];
    } else if ([key isEqualToString:@"ArrowLeft"] && _selectedTextRange.location > 0) {
        const NSRange previous =
            [value rangeOfComposedCharacterSequenceAtIndex:_selectedTextRange.location - 1];
        _selectedTextRange = NSMakeRange(previous.location, 0);
        [self publishSelection];
    } else if ([key isEqualToString:@"ArrowRight"]) {
        NSUInteger next = NSMaxRange(_selectedTextRange);
        if (next < value.length) {
            next = NSMaxRange([value rangeOfComposedCharacterSequenceAtIndex:next]);
        }
        _selectedTextRange = NSMakeRange(next, 0);
        [self publishSelection];
    } else if ([key isEqualToString:@"Home"]) {
        _selectedTextRange = NSMakeRange(0, 0);
        [self publishSelection];
    } else if ([key isEqualToString:@"End"]) {
        _selectedTextRange = NSMakeRange(value.length, 0);
        [self publishSelection];
    } else {
        std::string error;
        if (key_node(*_application, _rendered, _focusedInputId,
                     cpp_string(key), "keyboard", &error) &&
            [self finishMutation:&error]) {
            const TextInputControl* current = [self focusedTextInput];
            if (current != nullptr) {
                NSString* currentValue =
                    [NSString stringWithUTF8String:current->value.c_str()] ?: @"";
                _selectedTextRange = NSMakeRange(
                    currentValue.length, 0);
            }
        } else if (!error.empty()) {
            NSLog(@"Vellum key command failed: %s", error.c_str());
        }
    }
}
@end

@interface VellumApplicationDelegate : NSObject <NSApplicationDelegate>
@property(nonatomic, strong) NSWindow* window;
@property(nonatomic, copy) NSData* bundleData;
@end

@implementation VellumApplicationDelegate
- (void)applicationDidFinishLaunching:(NSNotification*)notification {
    (void)notification;
    const std::string bundle(
        static_cast<const char*>(self.bundleData.bytes), self.bundleData.length);
    std::string error;
    ComponentRegistry components;
    auto probe = JsApplication::create(bundle, interactive_application_options, &error);
    RenderedApplication rendered;
    if (!load_components(interactive_component_specs, components, &error) ||
        !probe || !probe->render(rendered, &error) ||
        !components.expand(rendered.scene, &error)) {
        NSLog(@"Vellum application failed: %s", error.c_str());
        [NSApp terminate:nil];
        return;
    }
    const NSRect frame = NSMakeRect(0, 0, rendered.scene.width, rendered.scene.height);
    self.window = [[NSWindow alloc]
        initWithContentRect:frame
                  styleMask:(NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                             NSWindowStyleMaskMiniaturizable)
                    backing:NSBackingStoreBuffered
                      defer:NO];
    self.window.title = NSBundle.mainBundle.infoDictionary[@"CFBundleDisplayName"]
        ?: @"Vellum Application";
    const std::filesystem::path persistence_path = packaged_state_path();
    self.window.contentView = [[VellumApplicationView alloc]
        initWithFrame:frame
             embedded:NO
               bundle:bundle
           components:interactive_component_specs
               options:interactive_application_options
      persistencePath:persistence_path
         initialState:{} observer:{}];
    if (self.window.contentView == nil) {
        [NSApp terminate:nil];
        return;
    }
    [self.window center];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication*)sender {
    (void)sender;
    return YES;
}
@end

static bool read_embedded_bundle(
    const std::filesystem::path& path, std::string& bundle,
    vellum::authoring::JsApplicationOptions& options, std::string& error) {
    if (!read_file(path, bundle)) {
        error = "could not read embedded application bundle";
        return false;
    }
    return load_bundle_images(path, options, error);
}

NSView* vellum::app_host::create_application_view(
    NSRect frame, const std::filesystem::path& bundle_path,
    std::string_view initial_state, StateObserver observer, std::string& error) {
    std::string bundle;
    vellum::authoring::JsApplicationOptions options;
    if (!read_embedded_bundle(bundle_path, bundle, options, error)) return nil;
    NSView* view = [[VellumApplicationView alloc]
        initWithFrame:frame embedded:YES bundle:bundle components:{} options:options
        persistencePath:{} initialState:initial_state observer:std::move(observer)];
    if (view == nil) error = "could not initialize embedded Vellum application view";
    return view;
}

bool vellum::app_host::reload_application_view(
    NSView* view, const std::filesystem::path& bundle_path,
    std::string_view initial_state, StateObserver observer, std::string& error) {
    if (!NSThread.isMainThread || ![view isKindOfClass:VellumApplicationView.class]) {
        error = "reload requires a Vellum application view on the main thread";
        return false;
    }
    std::string bundle;
    vellum::authoring::JsApplicationOptions options;
    if (!read_embedded_bundle(bundle_path, bundle, options, error)) return false;
    return [static_cast<VellumApplicationView*>(view)
        reloadBundle:bundle options:options initialState:initial_state
            observer:std::move(observer) error:&error];
}

bool vellum::app_host::capture_application_view(
    NSView* view, std::vector<std::uint8_t>& png, std::string& error) {
    if (![view isKindOfClass:VellumApplicationView.class]) {
        error = "capture requires a Vellum application view";
        return false;
    }
    return [static_cast<VellumApplicationView*>(view) capturePng:png error:error];
}

bool vellum::app_host::dispatch_application_action(
    NSView* view, std::string_view action, std::string_view payload_json, std::string& error) {
    if (![NSThread isMainThread] || ![view isKindOfClass:VellumApplicationView.class] || action.empty()) {
        error = "action dispatch requires a Vellum application view, a named action and the UI thread";
        return false;
    }
    return [static_cast<VellumApplicationView*>(view) dispatchHostAction:action
                                                               payload:payload_json error:&error];
}

bool vellum::app_host::dispatch_application_pointer(
    NSView* view, PointerPhase phase, float x, float y, std::string& error) {
    if (!NSThread.isMainThread || ![view isKindOfClass:VellumApplicationView.class] ||
        !std::isfinite(x) || !std::isfinite(y)) {
        error = "pointer automation requires an application view and finite coordinates on the UI thread";
        return false;
    }
    return [static_cast<VellumApplicationView*>(view) dispatchPointer:phase at:{x, y} error:error];
}

int vellum::app_host::run_host(int argc, const char* argv[]) {
    const auto parsed = parse_options(argc, argv);
    if (!parsed) {
        vellum::app_host::print_usage();
        return 2;
    }
    Options options = *parsed;
    if (options.bundle.empty()) options.bundle = bundled_application_script();
    if (options.components.empty()) options.components = bundled_component_modules();
    std::string bundle;
    if (options.bundle.empty() || !read_file(options.bundle, bundle)) {
        std::cerr << "could not read application bundle: " << options.bundle << '\n';
        return 2;
    }
    vellum::authoring::JsApplicationOptions application_options{.manual_clock = options.manual_clock};
    std::string error;
    if (!load_bundle_images(options.bundle, application_options, error)) {
        std::cerr << error << '\n';
        return 2;
    }
    if (options.no_window || options.manual_clock || !options.dump_tree.empty() ||
        !options.capture.empty() || !options.steps.empty() ||
        !options.state_file.empty()) {
        return run_headless(options, bundle, application_options);
    }
    interactive_component_specs = options.components;
    interactive_application_options = std::move(application_options);
    @autoreleasepool {
        NSApplication* application = NSApplication.sharedApplication;
        application.activationPolicy = NSApplicationActivationPolicyRegular;
        VellumApplicationDelegate* delegate = [[VellumApplicationDelegate alloc] init];
        delegate.bundleData = [NSData dataWithBytes:bundle.data() length:bundle.size()];
        application.delegate = delegate;
        [application run];
    }
    return 0;
}
