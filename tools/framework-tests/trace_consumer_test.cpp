// An image other than the foundation library traces through the foundation's
// Perfetto. Built only with VELLUM_ENABLE_TRACING.
//
// A Pulp plug-in with a Vellum UI compiles the trace macros into its own image,
// and every Perfetto symbol they reference must resolve to the one runtime the
// foundation library carries. This executable is such an image: it links the
// foundation and nothing else that holds Perfetto, so if the foundation stops
// exporting the track-event registry, the muxer or the session API, this test
// fails to link. check_tracing.py requires that it defines no Perfetto runtime
// state of its own. At run time it starts the foundation's session, emits a
// slice in every category, an annotated slice, an instant and a counter from
// its own code, stops the session and reads them back from the trace file.

#include <vellum/runtime/trace.hpp>
#include <vellum/runtime/trace_session.hpp>

#include "trace_shape.hpp"

#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>

#include <unistd.h>

namespace {

using vellum::runtime::Tracing;
using trace_shape::read_shape;
using trace_shape::TraceShape;

int failures = 0;

void expect(bool condition, const std::string& what, const std::string& detail = {}) {
    std::cout << (condition ? "PASS " : "FAIL ") << what;
    if (!detail.empty()) std::cout << ": " << detail;
    std::cout << '\n';
    if (!condition) ++failures;
}

bool named(const TraceShape& shape, const std::string& name) {
    return shape.slice_names.count(name) == 1 || shape.interned_names.count(name) == 1 ||
           shape.instant_names.count(name) == 1;
}

// One slice in every category trace.hpp declares. Returns how many it emitted.
int emit_every_category() {
    int emitted = 0;
    { VELLUM_TRACE_SPAN("dsp", "consumer.dsp"); ++emitted; }
    { VELLUM_TRACE_SPAN("dsp.node", "consumer.dsp.node"); ++emitted; }
    { VELLUM_TRACE_SPAN("render", "consumer.render"); ++emitted; }
    { VELLUM_TRACE_SPAN("layout", "consumer.layout"); ++emitted; }
    { VELLUM_TRACE_SPAN("canvas", "consumer.canvas"); ++emitted; }
    { VELLUM_TRACE_SPAN("text", "consumer.text"); ++emitted; }
    { VELLUM_TRACE_SPAN("js", "consumer.js"); ++emitted; }
    { VELLUM_TRACE_SPAN("gpu", "consumer.gpu"); ++emitted; }
    { VELLUM_TRACE_SPAN("state", "consumer.state"); ++emitted; }
    { VELLUM_TRACE_SPAN("io", "consumer.io"); ++emitted; }
    { VELLUM_TRACE_SPAN("lifecycle", "consumer.lifecycle"); ++emitted; }
    { VELLUM_TRACE_SPAN_ARGS("lifecycle", "consumer.annotated", "instance", 7); }
    TRACE_EVENT_INSTANT("lifecycle", "consumer.instant");
    TRACE_COUNTER("state", "consumer.counter", 42);
    return emitted;
}

}  // namespace

int main() {
    if (!vellum::runtime::kTracingEnabled) {
        std::cerr << "FAIL this test is built only with VELLUM_ENABLE_TRACING, but the runtime "
                     "was compiled with its trace macros off\n";
        return 1;
    }
    const auto path = std::filesystem::temp_directory_path() /
                      ("vellum-trace-consumer-" + std::to_string(::getpid()) + ".pftrace");
    std::filesystem::remove(path);

    expect(!Tracing::active(), "no session is active at start");
    expect(Tracing::start({}, path.string(), 16u * 1024u), "the foundation's session starts");
    const std::uint64_t generation = Tracing::session_generation();
    expect(generation != 0, "the session has a generation");

    // The attachment a plug-in takes on editor open joins the running session.
    Tracing::attach();
    expect(Tracing::attachment_count() == 1, "an attachment is counted");
    expect(Tracing::active() && Tracing::session_generation() == generation,
           "attaching joins the running session rather than starting another");

    const int emitted = emit_every_category();
    expect(emitted == 11, "one slice per category was emitted", std::to_string(emitted));
    Tracing::detach();
    expect(Tracing::active(), "detaching from a session it did not start leaves it running");

    const auto stopped = Tracing::stop();
    expect(stopped.ok, "the session stops and writes a file", stopped.path);
    std::ifstream in(stopped.path, std::ios::binary);
    const std::string bytes((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    const TraceShape shape = read_shape(bytes);
    expect(shape.well_formed, "every packet and track event parses as protobuf");

    for (const char* category : {"dsp", "dsp.node", "render", "layout", "canvas", "text", "js",
                                 "gpu", "state", "io", "lifecycle"}) {
        expect(named(shape, std::string("consumer.") + category),
               std::string("the ") + category + " slice is in the trace");
    }
    expect(named(shape, "consumer.annotated"), "the annotated slice is in the trace");
    expect(named(shape, "consumer.instant"), "the instant is in the trace");
    expect(shape.counter_tracks.count("consumer.counter") == 1, "the counter track is in the trace");

    std::filesystem::remove(stopped.path);
    std::cout << (failures == 0 ? "trace consumer checks passed" : "trace consumer checks failed")
              << '\n';
    return failures == 0 ? 0 : 1;
}
