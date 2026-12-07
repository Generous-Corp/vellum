// A macOS plug-in editor that asks for no GPU paints on the CPU, and one whose
// GPU cannot be initialized falls back to the same path instead of staying
// blank.
//
// The CPU path draws the scene with Skia's raster backend into an image the
// host's layer shows. These tests check that it makes no GPU surface, that its
// frames carry the scene, that a failed GPU initialization lands on it (and
// says so once, and in the view tree when the editor needs the GPU), and that
// a CPU frame matches the GPU frame of the same scene within tolerance. No
// window is ordered on screen; the one window used sits at (-30000, -30000).

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/canvas/canvas.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/runtime/log.hpp>
#include <vellum/runtime/trace.hpp>
#include <vellum/runtime/trace_session.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/widgets.hpp>

#import <AppKit/AppKit.h>
#import <ImageIO/ImageIO.h>
#import <QuartzCore/QuartzCore.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <optional>
#include <memory>
#include <string>
#include <vector>

// A window whose backing scale the test can change, as moving it to a screen
// of another scale does.
@interface ControlledWindow : NSWindow
@property(nonatomic) CGFloat fakeScale;
@end
@implementation ControlledWindow
- (CGFloat)backingScaleFactor {
    return self.fakeScale > 0 ? self.fakeScale : [super backingScaleFactor];
}
@end

namespace {

using namespace vellum::view;

// Anti-aliased edges, a stroke, text and flat fills: what an editor draws.
class SceneRoot : public View {
  public:
    explicit SceneRoot(uint32_t accent = 0xD24A5C) : accent_(accent) {}
    int paints = 0;
    void paint(vellum::canvas::Canvas& c) override {
        ++paints;
        c.set_fill_color(vellum::canvas::Color::hex(0xF4F2EC));
        c.fill_rect(0, 0, 160, 100);
        c.set_fill_color(vellum::canvas::Color::hex(accent_));
        c.fill_circle(40, 50, 26);
        c.set_fill_color(vellum::canvas::Color::hex(0x2E7D8C));
        c.fill_rect(80, 20, 60, 24);
        c.set_stroke_color(vellum::canvas::Color::hex(0x1A1A1A));
        c.set_line_width(2);
        c.stroke_circle(110, 70, 18);
        c.set_fill_color(vellum::canvas::Color::hex(0x1A1A1A));
        c.set_font("Helvetica", 12);
        c.fill_text("Level", 76, 96);
    }

  private:
    uint32_t accent_;
};

std::unique_ptr<PluginViewHost> make_host(View& root, bool use_gpu) {
    PluginViewHost::Options options;
    options.size = {160, 100};
    options.use_gpu = use_gpu;
    options.background_rgb = 0x05070A;
    root.set_bounds({0, 0, 160, 100});
    return PluginViewHost::create(root, options);
}

NSWindow* shown_window() {
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(-30000, -30000, 160, 100)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:NO];
    window.releasedWhenClosed = NO;
    window.animationBehavior = NSWindowAnimationBehaviorNone;
    [window orderFrontRegardless];
    return window;
}

struct Pixels {
    std::vector<uint8_t> rgba;
    size_t width = 0, height = 0;
    bool empty() const { return rgba.empty(); }
};

Pixels pixels_of(CGImageRef image) {
    Pixels p;
    if (!image) return p;
    p.width = CGImageGetWidth(image);
    p.height = CGImageGetHeight(image);
    p.rgba.assign(p.width * p.height * 4, 0);
    CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGContextRef ctx = CGBitmapContextCreate(p.rgba.data(), p.width, p.height, 8, p.width * 4, cs,
                                             kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big);
    CGColorSpaceRelease(cs);
    if (!ctx) return {};
    CGContextDrawImage(ctx, CGRectMake(0, 0, p.width, p.height), image);
    CGContextRelease(ctx);
    return p;
}

Pixels decode_png(const std::vector<uint8_t>& png) {
    if (png.empty()) return {};
    CFDataRef data = CFDataCreate(nullptr, png.data(), static_cast<CFIndex>(png.size()));
    CGImageSourceRef source = CGImageSourceCreateWithData(data, nullptr);
    CFRelease(data);
    if (!source) return {};
    CGImageRef image = CGImageSourceCreateImageAtIndex(source, 0, nullptr);
    CFRelease(source);
    Pixels p = pixels_of(image);
    if (image) CGImageRelease(image);
    return p;
}

// More than one colour: the frame carries the scene, not a fill.
bool has_content(const Pixels& p) {
    if (p.empty()) return false;
    for (size_t i = 4; i < p.rgba.size(); i += 4)
        if (std::memcmp(&p.rgba[i], &p.rgba[0], 3) != 0) return true;
    return false;
}

// The share of pixels whose largest channel difference exceeds 8, and the
// largest difference anywhere.
struct Diff {
    double over_8 = 1.0;
    int max = 255;
};

Diff diff(const Pixels& a, const Pixels& b) {
    Diff d;
    if (a.empty() || a.width != b.width || a.height != b.height) return d;
    size_t over = 0;
    d.max = 0;
    for (size_t i = 0; i < a.rgba.size(); i += 4) {
        int m = 0;
        for (int c = 0; c < 3; ++c) m = std::max(m, std::abs(int(a.rgba[i + c]) - int(b.rgba[i + c])));
        d.max = std::max(d.max, m);
        if (m > 8) ++over;
    }
    d.over_8 = double(over) / double(a.width * a.height);
    return d;
}

// The tolerance between a CPU frame and the GPU frame of the same scene.
// Skia's raster backend and Graphite place the same shapes, colours and glyphs;
// they differ in edge coverage (Graphite uses analytic coverage for circles and
// rects, the raster backend scanline coverage), which moves edge pixels by up
// to about a quarter of full scale and touches no interior pixel. Measured on
// the Meru editor at 2x: 1.1% of pixels over 8, the largest difference 63 of
// 255. A wrong colour in one shape moves every pixel of it by far more than 8.
constexpr double kMaxShareOver8 = 0.04;

bool matches_gpu(const Diff& d) { return d.over_8 <= kMaxShareOver8; }

struct LogCapture {
    std::shared_ptr<std::atomic<int>> fallbacks = std::make_shared<std::atomic<int>>(0);
    std::shared_ptr<std::atomic<int>> after_surface = std::make_shared<std::atomic<int>>(0);
    vellum::runtime::LogSink previous;
    LogCapture() {
        auto count = fallbacks;
        auto faults = after_surface;
        previous = vellum::runtime::set_log_sink(
            [count, faults](vellum::runtime::LogLevel, std::string_view, std::string_view message) {
                if (message.find("falling_back=cpu-paint") != std::string_view::npos) ++*count;
                if (message.find("test fault reached=after-surface") != std::string_view::npos) ++*faults;
            });
    }
    ~LogCapture() { vellum::runtime::set_log_sink(std::move(previous)); }
};

void run_queued_frames() {
    for (int i = 0; i < 5; ++i)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
}

// Runs the loop until `host` has presented `count` frames, for at most 1 s;
// a deadline reached reports what was presented.
void wait_for_presents(PluginViewHost& host, std::size_t count) {
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:1.0];
    while (host.presented_frame_count() < count && [end timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
    if (host.presented_frame_count() < count)
        std::printf("waited 1 s for %zu present(s), saw %zu\n", count,
                    host.presented_frame_count());
}

// A static leaf whose pixels the view keeps (View::set_raster_cached).
class RasterCachedLeaf : public View {
  public:
    RasterCachedLeaf() { set_raster_cached(true); }
    int paints = 0;
    void paint(vellum::canvas::Canvas& c) override {
        ++paints;
        c.set_fill_color(vellum::canvas::Color::hex(0x2E7D8C));
        c.fill_rect(0, 0, 160, 100);
        c.set_fill_color(vellum::canvas::Color::hex(0xD24A5C));
        c.fill_circle(80, 50, 30);
    }
};

class RasterCachedRoot : public View {
  public:
    RasterCachedRoot() {
        auto child = std::make_unique<RasterCachedLeaf>();
        leaf = child.get();
        add_child(std::move(child));
    }
    // A fixed box, so flex layout cannot give the leaf a zero height.
    void layout_children() override { leaf->set_bounds({0, 0, 160, 100}); }
    RasterCachedLeaf* leaf = nullptr;
};

// A root that keeps an expensive layer by handle, the way an editor caches
// static artwork. The handle outlives the root, as a cache an editor keeps for
// the process does. The image's store is shared by every case in this binary;
// that is safe because layer ids are never reused, so a layer another case
// left in the store cannot answer this case's handle.
class LayerCachingRoot : public View {
  public:
    static inline vellum::canvas::Canvas::LayerHandle cached{};
    static inline int records = 0;
    void paint(vellum::canvas::Canvas& c) override {
        c.set_fill_color(vellum::canvas::Color::hex(0xF4F2EC));
        c.fill_rect(0, 0, 160, 100);
        if (!c.layer_valid(cached)) {
            ++records;
            c.begin_layer({0, 0, 160, 100}, /*cacheable=*/true);
            c.set_fill_color(vellum::canvas::Color::hex(0x2E7D8C));
            c.fill_circle(80, 50, 30);
            cached = c.end_layer();
        }
        c.draw_layer(cached);
    }
};

// A root that opens a non-cacheable layer on its first frame and never draws
// it, then asks on the next frame whether that layer is still held.
class AbandonedLayerRoot : public View {
  public:
    vellum::canvas::Canvas::LayerHandle abandoned{};
    int frames = 0;
    bool held_on_next_frame = true;
    void paint(vellum::canvas::Canvas& c) override {
        c.set_fill_color(vellum::canvas::Color::hex(0xF4F2EC));
        c.fill_rect(0, 0, 160, 100);
        if (frames++ == 0) {
            c.begin_layer({0, 0, 160, 100}, /*cacheable=*/false);
            c.fill_circle(80, 50, 30);
            abandoned = c.end_layer();
        } else {
            held_on_next_frame = c.layer_valid(abandoned);
        }
    }
};

Pixels layer_pixels(PluginViewHost& host) {
    NSView* view = (__bridge NSView*)host.native_handle();
    id contents = view.layer.contents;
    if (!contents || CFGetTypeID((__bridge CFTypeRef)contents) != CGImageGetTypeID()) return {};
    return pixels_of((__bridge CGImageRef)contents);
}

FRAMEWORK_TEST(an_editor_that_asks_for_no_gpu_makes_no_gpu_surface_and_paints_on_the_cpu) {
    SceneRoot root;
    auto host = make_host(root, false);
    CHECK(host != nullptr);
    if (!host) return;
    CHECK(host->gpu_surface() == nullptr);
    CHECK(!host->is_gpu_backed());
    // Not even a Metal device: the layer never asked for one.
    NSView* view = (__bridge NSView*)host->native_handle();
    CHECK([view.layer isKindOfClass:[CAMetalLayer class]] &&
          ((CAMetalLayer*)view.layer).device == nil);
    NSWindow* window = shown_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    // Painted inside attach: the image is on the layer before attach returns.
    CHECK(root.paints > 0);
    CHECK(host->presented_frame_count() > 0);
    const Pixels frame = layer_pixels(*host);
    CHECK(has_content(frame));
    CHECK(frame.width == 160 * size_t(window.backingScaleFactor));
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(a_cpu_editor_paints_again_only_when_asked) {
    SceneRoot root;
    auto host = make_host(root, false);
    NSWindow* window = shown_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    run_queued_frames();
    const int settled = root.paints;
    run_queued_frames();
    CHECK(root.paints == settled);
    host->repaint();
    run_queued_frames();
    CHECK(root.paints == settled + 1);
    host->detach();
    host.reset();
    [window close];
}

// A CPU editor keeps the display link running for a FrameClock subscriber, as
// the GPU path does: a subscriber that dirties the view each tick keeps ticking
// and presenting after the first paint.
FRAMEWORK_TEST(a_cpu_editor_keeps_ticking_a_frame_clock_subscriber) {
    SceneRoot root;
    auto host = make_host(root, false);
    NSWindow* window = shown_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    run_queued_frames();
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) {
        host->detach();
        host.reset();
        [window close];
        return;
    }
    int ticks = 0;
    View* target = &root;
    const int id = clock->subscribe([&ticks, target](float) {
        ++ticks;
        target->request_repaint();
        return true;
    });
    root.request_repaint();
    const auto start = host->presented_frame_count();
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:1.0];
    while (ticks < 15 && [end timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
    clock->unsubscribe(id);
    CHECK(ticks >= 15);
    CHECK(host->presented_frame_count() - start >= 15);
    host->detach();
    host.reset();
    [window close];
}

// The bytes of a trace recorded around `run`, or nullopt when tracing is
// compiled out (the marks are then no-ops and no session starts).
template <typename Run> std::optional<std::string> trace_bytes_around(Run&& run) {
    std::string pattern = (std::filesystem::temp_directory_path() /
                           "vellum-cpu-first-present-XXXXXX").string();
    char* directory = ::mkdtemp(pattern.data());
    CHECK(directory != nullptr);
    if (!directory) return std::nullopt;
    const auto path = std::filesystem::path(directory) / "trace.pftrace";
    struct Cleanup {
        std::filesystem::path path;
        ~Cleanup() {
            std::filesystem::remove(path);
            std::filesystem::remove(path.parent_path());
        }
    } cleanup{path};
    const bool started = vellum::runtime::Tracing::start({}, path.string(), 4096u);
    run();
    const auto stopped = vellum::runtime::Tracing::stop();
    if (!vellum::runtime::kTracingEnabled) {
        CHECK(!started);
        return std::nullopt;
    }
    CHECK(started && stopped.ok);
    std::ifstream in(stopped.path, std::ios::binary);
    std::string bytes((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    std::filesystem::remove(path);
    return bytes;
}

// As on the GPU path: a CPU editor's open ends at its first frame that can be
// seen, marked once. A frame presented before the view has a parent is
// composited nowhere and does not mark it.
FRAMEWORK_TEST(a_cpu_editor_marks_editor_first_present_once_in_its_parent) {
    SceneRoot root;
    auto host = make_host(root, false);
    const auto unparented = trace_bytes_around([&] { host->present_first_frame(); });
    // Control: that frame presented, so an absent mark is not an absent frame.
    CHECK(host->presented_frame_count() >= 1);
    if (!unparented) {
        std::printf("SKIP editor_first_present: tracing compiled out\n");
        return;
    }
    CHECK(unparented->find("editor_first_present") == std::string::npos);
    NSWindow* window = shown_window();
    const auto attached = trace_bytes_around(
        [&] { host->attach_to_parent((__bridge void*)window.contentView); });
    CHECK(attached && attached->find("editor_first_present") != std::string::npos);
    const auto before = host->presented_frame_count();
    const auto later = trace_bytes_around([&] { CHECK(host->present_first_frame()); });
    CHECK(host->presented_frame_count() == before + 1); // control: a frame was presented
    CHECK(later && later->find("editor_first_present") == std::string::npos);
    host->detach();
    host.reset();
    [window close];
}

// A repaint request queues a frame; a paint the host makes itself before that
// frame runs answers it. When that paint does not reach output, the queued
// frame still runs and presents, as it does on the GPU path.
FRAMEWORK_TEST(a_queued_repaint_survives_a_cpu_paint_that_does_not_reach_output) {
    SceneRoot root;
    auto host = make_host(root, false);
    NSWindow* window = shown_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    run_queued_frames();

    // Control: a request on its own presents one queued frame.
    std::size_t before = host->presented_frame_count();
    host->repaint();
    run_queued_frames();
    CHECK(host->presented_frame_count() == before + 1);

    // Control: a paint that reaches output answers the queued frame.
    before = host->presented_frame_count();
    host->repaint();
    CHECK(host->present_first_frame());
    run_queued_frames();
    CHECK(host->presented_frame_count() == before + 1);

    before = host->presented_frame_count();
    host->mark_dirty_region({2, 3, 10, 11});
    CHECK(host->has_pending_dirty_bounds());
    ::setenv("VELLUM_TEST_CPU_FRAME_FAILS", "1", 1);
    const bool reached = host->present_first_frame();
    ::unsetenv("VELLUM_TEST_CPU_FRAME_FAILS");
    CHECK(!reached);
    CHECK(host->has_pending_dirty_bounds());
    const auto damage = host->pending_dirty_bounds();
    CHECK(damage.x == 2 && damage.y == 3 && damage.width == 10 && damage.height == 11);
    // The failed frame is retried a refresh later: wait for it, then make sure
    // no second frame follows.
    wait_for_presents(*host, before + 1);
    run_queued_frames();
    CHECK(host->presented_frame_count() == before + 1);
    CHECK(!host->has_pending_dirty_bounds());
    host->detach();
    host.reset();
    [window close];
}

class DestroyingRoot : public SceneRoot {
  public:
    std::function<void()> on_layout;
    std::function<void()> on_paint;
    void layout_children() override {
        if (on_layout) { auto callback = std::move(on_layout); callback(); }
        SceneRoot::layout_children();
    }
    void paint(vellum::canvas::Canvas& canvas) override {
        if (on_paint) { auto callback = std::move(on_paint); callback(); }
        SceneRoot::paint(canvas);
    }
};

FRAMEWORK_TEST(cpu_paint_and_capture_stop_when_a_callback_destroys_the_host) {
    for (bool capture : {false, true}) {
        for (bool layout : {false, true}) {
            for (bool viewport : {false, true}) {
                DestroyingRoot root;
                auto host = make_host(root, false);
                if (viewport) host->set_design_viewport(160, 100);
                NSView* view = (__bridge NSView*)host->native_handle();
                // Establish an empty layer independently of AppKit's initial backing.
                view.layer.contents = nil;
                CHECK(view.layer.contents == nil);
                bool destroyed = false;
                auto destroy = [&] { host.reset(); destroyed = true; };
                if (layout) root.on_layout = destroy;
                else root.on_paint = destroy;
                root.invalidate_layout();
                if (capture) CHECK(host->capture_back_buffer_png().empty());
                else CHECK(!host->present_first_frame());
                CHECK(destroyed && !host);
                CHECK(view.layer.contents == nil);
                run_queued_frames();
            }
        }
    }
}

FRAMEWORK_TEST(a_cpu_editor_reuses_a_raster_cached_view_across_frames) {
    RasterCachedRoot root;
    auto host = make_host(root, false);
    CHECK(!host->is_gpu_backed());
    const Pixels first = decode_png(host->capture_back_buffer_png());
    const int painted = root.leaf->paints;
    const Pixels second = decode_png(host->capture_back_buffer_png());
    CHECK(has_content(first));
    CHECK(painted >= 1);
    CHECK(root.leaf->paints == painted);
    CHECK(diff(first, second).max == 0);
}

FRAMEWORK_TEST(a_cpu_editor_reuses_a_cached_layer_across_editors) {
    LayerCachingRoot::cached = {};
    LayerCachingRoot::records = 0;
    Pixels first;
    {
        LayerCachingRoot root;
        auto host = make_host(root, false);
        first = decode_png(host->capture_back_buffer_png());
        CHECK(LayerCachingRoot::records == 1);
    }
    LayerCachingRoot reopened;
    auto host = make_host(reopened, false);
    const Pixels again = decode_png(host->capture_back_buffer_png());
    CHECK(LayerCachingRoot::records == 1);
    CHECK(has_content(again));
    CHECK(diff(first, again).max == 0);
}

FRAMEWORK_TEST(a_cpu_editor_drops_a_non_cacheable_layer_it_never_drew) {
    AbandonedLayerRoot root;
    auto host = make_host(root, false);
    CHECK(!host->capture_back_buffer_png().empty());
    CHECK(static_cast<bool>(root.abandoned));
    CHECK(!host->capture_back_buffer_png().empty());
    CHECK(root.frames >= 2);
    CHECK(!root.held_on_next_frame);
}

FRAMEWORK_TEST(cpu_offscreen_attach_and_repaint_never_publish_to_the_layer) {
    SceneRoot root;
    PluginViewHost::Options options;
    options.size = {160, 100};
    options.use_gpu = false;
    options.offscreen = true;
    auto host = PluginViewHost::create(root, options);
    NSView* view = (__bridge NSView*)host->native_handle();
    NSWindow* window = shown_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    CHECK(root.paints > 0);
    CHECK(view.layer.contents == nil);
    host->repaint();
    run_queued_frames();
    CHECK(view.layer.contents == nil);
    CHECK(has_content(decode_png(host->capture_back_buffer_png())));
    CHECK(view.layer.contents == nil);
    host.reset();
    [window close];
}

// The first host in this process whose GPU initialization fails: the warning
// is said once for the process, not once per host or per frame.
FRAMEWORK_TEST(a_failed_gpu_initialization_falls_back_to_the_cpu_and_says_so_once) {
    LogCapture log;
    for (int open = 0; open < 2; ++open) {
        ::setenv("VELLUM_TEST_PLUGIN_GPU_INIT_FAILS", "1", 1);
        SceneRoot root;
        auto host = make_host(root, true);
        ::unsetenv("VELLUM_TEST_PLUGIN_GPU_INIT_FAILS");
        CHECK(host != nullptr);
        if (!host) return;
        CHECK(host->gpu_surface() == nullptr);
        NSWindow* window = shown_window();
        host->attach_to_parent((__bridge void*)window.contentView);
        CHECK(has_content(layer_pixels(*host)));
        for (int i = 0; i < 3; ++i) {
            host->repaint();
            run_queued_frames();
        }
        // A view that does not need the GPU gets no notice.
        CHECK(root.child_count() == 0);
        host->detach();
        host.reset();
        [window close];
    }
    CHECK(log.fallbacks->load() == 1);
}

// GPU initialization that fails after Dawn has configured the layer's
// surface: the editor still opens on the CPU, with the scene on the layer.
FRAMEWORK_TEST(a_gpu_initialization_that_fails_after_the_surface_falls_back_too) {
    LogCapture log;
    ::setenv("VELLUM_TEST_PLUGIN_GPU_INIT_FAILS", "after-surface", 1);
    SceneRoot root;
    auto host = make_host(root, true);
    ::unsetenv("VELLUM_TEST_PLUGIN_GPU_INIT_FAILS");
    CHECK(log.after_surface->load() == 1);
    CHECK(host != nullptr && host->gpu_surface() == nullptr);
    if (!host) return;
    NSWindow* window = shown_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    CHECK(has_content(layer_pixels(*host)));
    host->detach();
    host.reset();
    [window close];
}

// A resize and a reopen each put a new frame on the layer at the new size.
FRAMEWORK_TEST(a_cpu_editor_presents_after_a_resize_and_a_reopen) {
    NSWindow* window = shown_window();
    const size_t scale = size_t(window.backingScaleFactor);
    {
        SceneRoot root;
        auto host = make_host(root, false);
        host->attach_to_parent((__bridge void*)window.contentView);
        const auto frames = host->presented_frame_count();
        host->set_size(200, 120);
        CHECK(host->presented_frame_count() > frames);
        const Pixels resized = layer_pixels(*host);
        CHECK(has_content(resized));
        CHECK(resized.width == 200 * scale && resized.height == 120 * scale);
        host->detach();
    }
    SceneRoot root;
    auto reopened = make_host(root, false);
    reopened->attach_to_parent((__bridge void*)window.contentView);
    const Pixels frame = layer_pixels(*reopened);
    CHECK(has_content(frame));
    CHECK(frame.width == 160 * scale);
    reopened->detach();
    reopened.reset();
    [window close];
}

// A CPU editor that has presented a frame paints nothing more for the size it
// already shows, and paints again when the backing scale changes.
FRAMEWORK_TEST(a_cpu_editor_repaints_for_a_new_backing_scale_but_not_for_the_size_it_shows) {
    ControlledWindow* window =
        [[ControlledWindow alloc] initWithContentRect:NSMakeRect(-30000, -30000, 160, 100)
                                            styleMask:NSWindowStyleMaskBorderless
                                              backing:NSBackingStoreBuffered
                                                defer:NO];
    window.releasedWhenClosed = NO;
    window.animationBehavior = NSWindowAnimationBehaviorNone;
    [window orderFrontRegardless];
    SceneRoot root;
    auto host = make_host(root, false);
    CHECK(host != nullptr && host->gpu_surface() == nullptr);
    if (!host) return;
    host->attach_to_parent((__bridge void*)window.contentView);
    run_queued_frames();
    const auto shown = host->presented_frame_count();
    CHECK(shown >= 1);  // control: a frame is out

    host->set_size(160, 100);
    run_queued_frames();
    CHECK(host->presented_frame_count() == shown);  // the size it already shows

    const CGFloat scale = window.backingScaleFactor;
    window.fakeScale = scale == 2 ? 1 : 2;
    NSView* view = (__bridge NSView*)host->native_handle();
    [view viewDidChangeBackingProperties];
    run_queued_frames();
    std::printf("cpu editor: %zu present(s) shown, %zu after a backing scale change\n", shown,
                host->presented_frame_count());
    CHECK(host->presented_frame_count() > shown);

    host->detach();
    host.reset();
    [window close];
}

// A root that needs the GPU but was given a CPU host by default, through
// default Options or the Size overload, says so just the same.
FRAMEWORK_TEST(a_root_that_needs_the_gpu_on_a_default_host_shows_the_notice) {
    {
        SceneRoot root;
        root.set_requires_gpu_host(true);
        auto host = make_host(root, false);
        CHECK(root.child_count() == 1);
    }
    SceneRoot root;
    root.set_requires_gpu_host(true);
    auto host = PluginViewHost::create(root, PluginViewHost::Size{160, 100});
    CHECK(host != nullptr && host->gpu_surface() == nullptr);
    CHECK(root.child_count() == 1);
    host.reset();
    CHECK(root.child_count() == 0);
}

FRAMEWORK_TEST(an_editor_that_needs_the_gpu_shows_a_notice_in_its_view_tree_without_one) {
    ::setenv("VELLUM_TEST_PLUGIN_GPU_INIT_FAILS", "1", 1);
    SceneRoot root;
    root.set_requires_gpu_host(true);
    auto host = make_host(root, true);
    ::unsetenv("VELLUM_TEST_PLUGIN_GPU_INIT_FAILS");
    CHECK(root.child_count() == 1);
    const Label* notice =
        root.child_count() == 1 ? dynamic_cast<const Label*>(root.child_at(0)) : nullptr;
    CHECK(notice != nullptr && notice->text().find("GPU unavailable") != std::string::npos);
    host.reset();
    // The host takes its notice with it.
    CHECK(root.child_count() == 0);
}

FRAMEWORK_TEST(a_cpu_frame_matches_the_gpu_frame_of_the_same_scene) {
    SceneRoot gpu_root, cpu_root, wrong_root(0x3355DD);
    const bool force_reference_failure =
        std::getenv("VELLUM_TEST_CPU_REFERENCE_GPU_FAILS") != nullptr;
    if (force_reference_failure) ::setenv("VELLUM_TEST_PLUGIN_GPU_INIT_FAILS", "1", 1);
    auto gpu = make_host(gpu_root, true);
    if (force_reference_failure) ::unsetenv("VELLUM_TEST_PLUGIN_GPU_INIT_FAILS");
    if (!gpu || gpu->gpu_surface() == nullptr) {
        const int result = framework_test::gpu_unavailable("no GPU for the reference frame");
        if (result == 77) framework_test::skip_case("no GPU for the reference frame");
        else CHECK(false);
        return;
    }
    auto cpu = make_host(cpu_root, false);
    auto wrong = make_host(wrong_root, false);
    const Pixels g = decode_png(gpu->capture_back_buffer_png());
    const Pixels c = decode_png(cpu->capture_back_buffer_png());
    const Pixels w = decode_png(wrong->capture_back_buffer_png());
    CHECK(has_content(g) && has_content(c));
    CHECK(g.width == c.width && g.height == c.height);
    const Diff same = diff(g, c);
    std::printf("cpu vs gpu: %.2f%% of pixels over 8, max %d\n", same.over_8 * 100, same.max);
    CHECK(matches_gpu(same));
    // Control: a shape in the wrong colour must fail the same tolerance.
    CHECK(has_content(w));
    CHECK(g.width == w.width && g.height == w.height);
    const Diff off = diff(g, w);
    std::printf("wrong colour vs gpu: %.2f%% of pixels over 8, max %d\n", off.over_8 * 100, off.max);
    CHECK(!matches_gpu(off));
}

} // namespace

int main(int argc, char** argv) {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    @autoreleasepool {
        [NSApplication sharedApplication];
        return framework_test::run_all(argc, argv);
    }
}
