// One native Perfetto session carries the framework's slices and the renderer's.
// Built only with VELLUM_ENABLE_TRACING. The test starts the process session,
// installs the frame trace adapter, renders three frames inside a framework
// slice, stops the session, and reads the trace file it wrote.

#include "support/scene_capture_harness.hpp"

#include <vellum/graphics/damage.hpp>
#include <vellum/graphics/frame_trace.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>
#include <vellum/runtime/trace.hpp>
#include <vellum/runtime/trace_session.hpp>

#include "trace_shape.hpp"

#include <perfetto.h>

#include <cstdint>
#include <cstdlib>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>
#include <set>
#include <string_view>
#include <vector>

namespace {

namespace harness = vellum::graphics::capture_harness;
using namespace vellum::graphics;
using vellum::runtime::Tracing;
using trace_shape::read_shape;
using trace_shape::TraceShape;

constexpr int kSkip = 77;
int failures = 0;

void expect(bool condition, const std::string& what, const std::string& detail = {}) {
    std::cout << (condition ? "PASS " : "FAIL ") << what;
    if (!detail.empty()) std::cout << ": " << detail;
    std::cout << '\n';
    if (!condition) ++failures;
}

}  // namespace

int main() {
    if (!vellum::runtime::kTracingEnabled) {
        std::cerr << "FAIL this test is built only with VELLUM_ENABLE_TRACING, but the runtime "
                     "was compiled with its trace macros off\n";
        return 1;
    }
    std::string error;
    if (!harness::prepare_device(&error)) {
        std::cerr << "FAIL device bootstrap: " << error << '\n';
        return 1;
    }
    auto surface = SkiaDawnSurface::create({.width = 400, .height = 300, .scale = 1.0F}, &error);
    if (!surface) return kSkip;

    const auto path = std::filesystem::temp_directory_path() /
                      ("vellum-native-trace-" + std::to_string(std::rand()) + ".pftrace");
    std::filesystem::remove(path);

    expect(!Tracing::active(), "no session is active at start");
    expect(Tracing::start({}, path.string(), 16u * 1024u), "the native session starts");
    expect(install_native_frame_trace(), "the frame trace adapter installs");
    expect(native_frame_trace_installed(), "the adapter's sink is the installed one");

    Scene scene = harness::fixtures::combined(400.0F, 300.0F);
    scene.scene_version = kDamageModelSceneVersion;
    scene.root.children.push_back({
        .id = "mover",
        .kind = SceneNode::Kind::rectangle,
        .bounds = {32.0F, 186.0F, 36.0F, 24.0F},
        .fill = Color::hex(0xF472B6),
    });
    {
        TRACE_EVENT("render", "framework.native_trace_test");
        for (int frame = 0; frame < 3; ++frame) {
            if (frame > 0) scene.root.children.back().bounds.x += 41.0F;
            std::string frame_error;
            if (!surface->render_incremental(scene, &frame_error)) {
                expect(false, "frame renders", frame_error);
                break;
            }
        }
        TRACE_EVENT_INSTANT("render", "framework.native_trace_test.done");
    }

    remove_native_frame_trace();
    expect(!native_frame_trace_installed(), "removing the adapter clears its sink");
    expect(install_native_frame_trace(), "the adapter installs again");
    int host_sink_tag = 0;
    FrameTraceSink host_sink;
    host_sink.context = &host_sink_tag;
    set_frame_trace_sink(host_sink);
    expect(!native_frame_trace_installed(),
           "a sink installed after the adapter replaces it");
    remove_native_frame_trace();
    expect(frame_trace_sink_context() == &host_sink_tag,
           "removing the adapter leaves a host's sink installed");
    clear_frame_trace_sink();

    const auto stopped = Tracing::stop();
    expect(stopped.ok, "the session stops and writes a file", stopped.path);
    expect(stopped.trace_bytes > 0, "the trace file has bytes");
    expect(!Tracing::active(), "no session is active after stop");

    std::ifstream in(stopped.path, std::ios::binary);
    const std::string bytes((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    expect(!bytes.empty(), "the trace file reads back");

    const TraceShape shape = read_shape(bytes);
    expect(shape.well_formed, "every packet and track event parses as protobuf");
    expect(shape.track_events > 0, "the trace holds track events",
           std::to_string(shape.track_events));
    expect(shape.slice_begins > 0 && shape.slice_begins == shape.slice_ends,
           "slice begins and ends pair up",
           std::to_string(shape.slice_begins) + " begins, " + std::to_string(shape.slice_ends) + " ends");
    expect(shape.counters > 0, "the trace holds counter samples", std::to_string(shape.counters));
    expect(shape.instants > 0, "the trace holds instants", std::to_string(shape.instants));

    expect(shape.interned_names.count("framework.native_trace_test") == 1 ||
               shape.slice_names.count("framework.native_trace_test") == 1,
           "the framework slice is in the trace");
    expect(shape.interned_names.count("framework.native_trace_test.done") == 1 ||
               shape.instant_names.count("framework.native_trace_test.done") == 1,
           "the framework instant is in the trace");
    for (const char* name : {"graphics.frame", "graphics.record", "graphics.submit"})
        expect(shape.slice_names.count(name) == 1, std::string("graphics slice ") + name + " is in the trace");
    for (const char* name : {"graphics.damage_pixels", "graphics.cpu_ms", "graphics.layer_count"})
        expect(shape.counter_tracks.count(name) == 1,
               std::string("graphics counter track ") + name + " is in the trace");
    expect(shape.instant_names.count("graphics.full_repaint") == 1,
           "the first frame's full repaint instant is in the trace");

    std::filesystem::remove(stopped.path);
    std::cout << (failures == 0 ? "native trace checks passed" : "native trace checks failed") << '\n';
    return failures == 0 ? 0 : 1;
}
