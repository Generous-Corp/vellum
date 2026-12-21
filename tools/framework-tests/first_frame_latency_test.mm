#include "first_frame_latency_json.hpp"
#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/canvas/canvas.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <string>

namespace {

using first_frame_latency::json_string;
using vellum::view::PluginViewHost;
using vellum::view::View;

class FixedScene final : public View {
public:
    void paint(vellum::canvas::Canvas& canvas) override {
        canvas.set_fill_color(vellum::canvas::Color::rgba(0.12f, 0.44f, 0.78f, 1.0f));
        canvas.fill_rect(24.0f, 24.0f, 752.0f, 502.0f);
        canvas.set_fill_color(vellum::canvas::Color::rgba(0.96f, 0.72f, 0.18f, 1.0f));
        canvas.fill_circle(400.0f, 275.0f, 96.0f);
    }
};

void write_sample(const char* output) {
    FixedScene root;
    PluginViewHost::Options options;
    options.size = {800, 550};
    options.use_gpu = true;
    options.background_rgb = 0x10151D;
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) return;
    using vellum::render::GpuSurface;
    const auto* surface = host->gpu_surface();
    const auto info = surface ? surface->adapter_info() : GpuSurface::AdapterInfo{};
    if (!host->is_gpu_backed() || !info.available || info.null_backend ||
        info.backend_type == "Unknown" || info.adapter_type == GpuSurface::AdapterType::cpu) {
        framework_test::record_failure("editor has no GPU-backed surface", __FILE__, __LINE__);
        return;
    }

    NSWindow* window = [[NSWindow alloc]
        initWithContentRect:NSMakeRect(-30000, -30000, 800, 550)
                  styleMask:NSWindowStyleMaskBorderless
                    backing:NSBackingStoreBuffered
                      defer:NO];
    window.releasedWhenClosed = NO;
    window.animationBehavior = NSWindowAnimationBehaviorNone;
    [window orderFrontRegardless];
    CHECK(window.visible);

    const auto started = std::chrono::steady_clock::now();
    host->attach_to_parent((__bridge void*)window.contentView);
    const auto attach_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - started).count();
    const auto snapshot = host->gpu_startup_snapshot();
    const auto valid_ms = [](double ms) { return std::isfinite(ms) && ms >= 0.0; };
    const auto adapter_device_ms = snapshot.adapter_ms + snapshot.device_ms;
    const auto first_paint_ms = snapshot.first_gpu_paint_to_present_ms;
    const bool presented = host->presented_frame_count() > 0 &&
                           valid_ms(first_paint_ms) && first_paint_ms <= attach_ms;
    CHECK(presented);
    CHECK(valid_ms(snapshot.adapter_ms) && valid_ms(snapshot.device_ms));
    CHECK(valid_ms(adapter_device_ms));
    CHECK(valid_ms(snapshot.graphite_surface_creation_ms));

    double capture_ms = -1.0;
    if (framework_test::failures_in_case() == 0) {
        const auto capture_started = std::chrono::steady_clock::now();
        const auto png = host->capture_back_buffer_png();
        capture_ms = std::chrono::duration<double, std::milli>(
            std::chrono::steady_clock::now() - capture_started).count();
        CHECK(!png.empty());
    }

    host->detach();
    host.reset();
    [window orderOut:nil];
    [window close];
    if (framework_test::failures_in_case() != 0) return;

    const char* mode = std::getenv("VELLUM_FIRST_FRAME_MODE");
    const std::string mode_name = mode && *mode ? mode : "cold";
    const bool sandboxed = std::getenv("APP_SANDBOX_CONTAINER_ID") != nullptr;

    std::ofstream stream(output);
    CHECK(stream.good());
    stream << "{\n"
           << "  \"schema\": \"vellum.first-frame-latency.v1\",\n"
           << "  \"mode\": " << json_string(mode_name) << ",\n"
           << "  \"presented\": true,\n"
           << "  \"backend\": " << json_string(info.backend_type) << ",\n"
           << "  \"device\": " << json_string(info.name) << ",\n"
           << "  \"sandboxed\": " << (sandboxed ? "true" : "false") << ",\n"
           << "  \"timings_ms\": {\n"
           << "    \"adapter_device_creation\": " << adapter_device_ms << ",\n"
           << "    \"graphite_surface_creation\": " << snapshot.graphite_surface_creation_ms << ",\n"
           << "    \"first_gpu_paint_to_present\": " << first_paint_ms << ",\n"
           << "    \"back_buffer_png_capture\": " << capture_ms << ",\n"
           << "    \"attach\": " << attach_ms << "\n"
           << "  }\n"
           << "}\n";
    stream.close();
    CHECK(stream.good());
}

} // namespace

int main() {
    const char* output = std::getenv("VELLUM_FIRST_FRAME_SAMPLE");
    if (!output || !*output) {
        std::fputs("VELLUM_FIRST_FRAME_SAMPLE must name a sample file\n", stderr);
        return 1;
    }
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("first-frame-latency", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    @autoreleasepool {
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
        write_sample(output);
    }
    return framework_test::failures_in_case() == 0 ? 0 : 1;
}
