// The editor's trace slices: a plug-in editor frame, the GPU submit and present
// inside it, and an image decode. The test paints one offscreen frame that
// decodes a PNG and reads the slice names back from the trace file. Without
// VELLUM_ENABLE_TRACING no session can run, so the test instead proves the
// slice names are absent from its own executable. No window is involved.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/render/headless_surface.hpp>
#include <vellum/runtime/trace.hpp>
#include <vellum/runtime/trace_session.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <mach-o/dyld.h>

#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <memory>
#include <string>
#include <vector>

namespace {

using namespace vellum::view;
using vellum::runtime::Tracing;

// Held as fragments so the executable's own literals never spell a slice name:
// the absence check below must find a name only where an instrumented unit put it.
struct SliceName {
    const char* head;
    const char* tail;
    std::string text() const { return std::string(head) + tail; }
};
const SliceName kSlices[] = {
    {"plugin_editor", "_frame"},
    {"gpu_", "submit"},
    {"gpu_", "present"},
    {"image_", "decode"},
};
// A literal the scan must find, so an empty read cannot pass as absence.
const char kScanControl[] = "vellum-editor-trace-slices-scan-control";

std::vector<uint8_t> tiny_png() {
    vellum::render::HeadlessSurface::Rgba rgba;
    rgba.width = 4;
    rgba.height = 4;
    rgba.pixels.assign(4 * 4 * 4, 0xC0);
    return vellum::render::HeadlessSurface::encode_png(rgba);
}

class PngView final : public View {
public:
    explicit PngView(std::vector<uint8_t> png) : png_(std::move(png)) {}
    void paint(vellum::canvas::Canvas& canvas) override {
        canvas.draw_image_from_data(png_.data(), png_.size(), 0, 0, 16, 16);
    }

private:
    std::vector<uint8_t> png_;
};

// One offscreen editor frame whose paint decodes an image.
bool present_one_editor_frame() {
    View root;
    auto png_view = std::make_unique<PngView>(tiny_png());
    png_view->set_bounds({0, 0, 16, 16});
    root.add_child(std::move(png_view));
    PluginViewHost::Options options;
    options.size = {64, 64};
    options.use_gpu = true;
    options.offscreen = true;
    auto host = PluginViewHost::create(root, options);
    return host && host->gpu_surface() != nullptr && host->present_first_frame();
}

std::string read_file(const std::filesystem::path& path) {
    std::ifstream in(path, std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}

FRAMEWORK_TEST(a_traced_editor_frame_emits_the_editor_slices) {
    if (!vellum::runtime::kTracingEnabled) return;
    const auto path = std::filesystem::temp_directory_path() /
                      ("vellum-editor-trace-slices-" + std::to_string(std::rand()) + ".pftrace");
    std::filesystem::remove(path);
    CHECK(Tracing::start({}, path.string(), 16u * 1024u));
    CHECK(present_one_editor_frame());
    const auto stopped = Tracing::stop();
    CHECK(stopped.ok);
    const std::string bytes = read_file(stopped.path);
    CHECK(!bytes.empty());
    for (const auto& slice : kSlices) {
        // A trace stores a name as length-delimited bytes, so the length byte
        // before it keeps a longer name that contains this one from matching.
        const std::string name = slice.text();
        const bool found = bytes.find(std::string(1, static_cast<char>(name.size())) + name) !=
                           std::string::npos;
        if (!found) std::fprintf(stderr, "  slice %s is not in the trace\n", slice.text().c_str());
        CHECK(found);
    }
    std::filesystem::remove(stopped.path);
}

FRAMEWORK_TEST(an_untraced_build_carries_no_editor_slice_names) {
    if (vellum::runtime::kTracingEnabled) return;
    CHECK(!Tracing::active());
    CHECK(present_one_editor_frame());
    CHECK(!Tracing::active());
    // The slice sites live in the framework's dylibs, so scan every loaded
    // image from this build: the test executable and the framework libraries.
    std::string bytes;
    int provider_images = 0;
    for (uint32_t i = 0; i < _dyld_image_count(); ++i) {
        const std::string image = _dyld_get_image_name(i);
        if (image.find("vellum") == std::string::npos) continue;
        if (image.find("libvellum-skia-dawn-provider") != std::string::npos) ++provider_images;
        bytes += read_file(image);
    }
    CHECK(provider_images == 1);
    CHECK(bytes.size() > 4096);
    CHECK(bytes.find(kScanControl) != std::string::npos);
    // A whole string constant, so a longer name that contains a slice name
    // (a counter named for its decodes) is not a hit. The GPU present slice is
    // opened through a runtime hook that is handed its name, so the literal
    // stays in the GPU runtime library and a trace-free build cannot show it
    // absent; the hook's own tracing is what the tracing-off build removes.
    for (const auto& slice : kSlices) {
        if (slice.text() == "gpu_present") continue;
        const bool found = bytes.find(std::string(1, '\0') + slice.text() + '\0') != std::string::npos;
        if (found) std::fprintf(stderr, "  slice %s is in an untraced binary\n", slice.text().c_str());
        CHECK(!found);
    }
}

} // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    @autoreleasepool {
        return framework_test::run_all();
    }
}
