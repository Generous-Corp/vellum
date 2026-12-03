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
#include <utility>
#include <vector>

#include <unistd.h>

namespace {

using vellum::runtime::Tracing;
using trace_shape::counter_sample;
using trace_shape::Events;
using trace_shape::find_event;
using trace_shape::read_events;

constexpr std::uint64_t kSliceBegin = 1;
constexpr std::uint64_t kInstant = 3;
constexpr std::uint64_t kCounter = 4;

int failures = 0;

void expect(bool condition, const std::string& what, const std::string& detail = {}) {
    std::cout << (condition ? "PASS " : "FAIL ") << what;
    if (!detail.empty()) std::cout << ": " << detail;
    std::cout << '\n';
    if (!condition) ++failures;
}

// A protobuf writer for the synthetic traces the controls below read.
struct Proto final {
    std::string bytes;
    Proto& varint(std::uint64_t v) {
        do {
            std::uint8_t byte = v & 0x7F;
            v >>= 7;
            if (v) byte |= 0x80;
            bytes.push_back(static_cast<char>(byte));
        } while (v);
        return *this;
    }
    Proto& u(std::uint64_t field, std::uint64_t v) { return varint(field << 3).varint(v); }
    Proto& s(std::uint64_t field, const std::string& v) {
        varint((field << 3) | 2).varint(v.size());
        bytes += v;
        return *this;
    }
    Proto& m(std::uint64_t field, const Proto& v) { return s(field, v.bytes); }
};

// A trace of one packet per message, each on sequence @p sequence.
std::string trace_of(const std::vector<std::pair<std::uint64_t, Proto>>& packets) {
    Proto file;
    for (const auto& [sequence, packet] : packets) {
        Proto with = packet;
        with.u(10, sequence);
        file.m(1, with);
    }
    return file.bytes;
}

Proto inline_event(std::uint64_t type, const std::string& name, const std::string& category) {
    return Proto().m(11, Proto().u(9, type).s(23, name).s(22, category));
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
    const Events events = read_events(bytes);
    expect(events.well_formed, "every track event decodes with its interning resolved");
    for (const char* category : {"dsp", "dsp.node", "render", "layout", "canvas", "text", "js",
                                 "gpu", "state", "io", "lifecycle"}) {
        const std::string name = std::string("consumer.") + category;
        expect(find_event(events, kSliceBegin, name, category) != nullptr,
               std::string("the ") + category + " slice begins in its own category");
    }
    const auto* annotated = find_event(events, kSliceBegin, "consumer.annotated", "lifecycle");
    expect(annotated != nullptr, "the annotated slice begins in the lifecycle category");
    expect(annotated && annotated->int_annotations.count("instance") == 1 &&
               annotated->int_annotations.at("instance") == 7,
           "the annotated slice carries instance = 7");
    expect(find_event(events, kInstant, "consumer.instant", "lifecycle") != nullptr,
           "the instant is an instant in the lifecycle category");
    double counter = 0.0;
    expect(counter_sample(events, "consumer.counter", counter) && counter == 42.0,
           "the counter track carries the sample 42", std::to_string(counter));

    std::filesystem::remove(stopped.path);
    // Controls: the matchers above reject a look-alike. Each is a synthetic
    // trace the reader decodes with the same code.
    {
        const Events wrong_type = read_events(trace_of({{1, inline_event(kInstant, "consumer.dsp", "dsp")}}));
        expect(find_event(wrong_type, kSliceBegin, "consumer.dsp", "dsp") == nullptr,
               "control: an instant does not pass as a slice");
        const Events wrong_category =
            read_events(trace_of({{1, inline_event(kSliceBegin, "consumer.dsp", "render")}}));
        expect(find_event(wrong_category, kSliceBegin, "consumer.dsp", "dsp") == nullptr,
               "control: a slice in another category does not pass");
        const Events unannotated =
            read_events(trace_of({{1, inline_event(kSliceBegin, "consumer.annotated", "lifecycle")}}));
        const auto* bare = find_event(unannotated, kSliceBegin, "consumer.annotated", "lifecycle");
        expect(bare && bare->int_annotations.count("instance") == 0,
               "control: a slice without the annotation carries no instance");
        const Proto descriptor = Proto().m(60, Proto().u(1, 9).s(2, "consumer.counter"));
        double ignored = 0.0;
        expect(!counter_sample(read_events(trace_of({{1, descriptor}})), "consumer.counter", ignored),
               "control: a counter track descriptor with no sample is not a sample");
        const Proto sample = Proto().m(11, Proto().u(9, kCounter).u(11, 9).u(30, 42));
        expect(counter_sample(read_events(trace_of({{1, descriptor}, {1, sample}})),
                              "consumer.counter", ignored) && ignored == 42.0,
               "control: the same descriptor with a sample on its track is one");
        // Interning is per sequence: one iid names different events on two sequences.
        const auto interned = [](const std::string& name) {
            return Proto()
                .m(12, Proto().m(2, Proto().u(1, 5).s(2, name)).m(1, Proto().u(1, 6).s(2, "dsp")))
                .m(11, Proto().u(9, kSliceBegin).u(10, 5).u(3, 6));
        };
        const Events sequences =
            read_events(trace_of({{1, interned("consumer.first")}, {2, interned("consumer.second")}}));
        expect(find_event(sequences, kSliceBegin, "consumer.first", "dsp") != nullptr &&
                   find_event(sequences, kSliceBegin, "consumer.second", "dsp") != nullptr,
               "control: interned names resolve on their own sequence");
    }

    std::cout << (failures == 0 ? "trace consumer checks passed" : "trace consumer checks failed")
              << '\n';
    return failures == 0 ? 0 : 1;
}
