// A plug-in editor that animates by asking for a repaint from its own paint()
// must not paint inside that paint. The host queues one frame on the main run
// loop instead, one display refresh after the paint began, so consecutive
// frames are at least a refresh apart, the animation advances at about the
// display rate, and nothing recurses. A queued frame does nothing once the
// host is gone or its view is detached.
//
// The editor attaches into a borderless window that is never ordered in.
// Frames are driven one run-loop turn at a time.

#include "frame_timing_environment.hpp"
#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <pthread/qos.h>

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <memory>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace {

using namespace vellum::view;

// Counts its paints and how deeply they nest. While `animating`, each paint
// asks for the next frame. The request is made only from an outermost paint,
// so a host that paints synchronously nests exactly once and the depth check
// fails instead of the stack overflowing.
class Animator : public View {
public:
    void paint(vellum::canvas::Canvas&) override {
        ++depth;
        max_depth = std::max(max_depth, depth);
        ++paints;
        if (depth == 1) painted_at.push_back(std::chrono::steady_clock::now());
        if (paint_ms > 0) std::this_thread::sleep_for(std::chrono::milliseconds(paint_ms));
        if (depth == 1) {
            if (animating) request_repaint();
            if (present_from_paint) {
                present_from_paint = false;
                if (PluginViewHost* host = plugin_view_host()) host->present_first_frame();
            }
        }
        --depth;
    }
    int depth = 0;
    int max_depth = 0;
    int paints = 0;
    std::vector<std::chrono::steady_clock::time_point> painted_at;
    bool animating = false;
    bool present_from_paint = false;
    int paint_ms = 0;  // how long each paint takes, as on a slow GPU
};

std::unique_ptr<PluginViewHost> make_host(View& root) {
    PluginViewHost::Options options;
    options.size = {120, 80};
    options.use_gpu = true;
    options.background_rgb = 0x05070A;
    return PluginViewHost::create(root, options);
}

NSWindow* hidden_window() {
    // Never ordered in: nothing reaches the screen.
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 120, 80)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:NO];
    window.releasedWhenClosed = NO;
    return window;
}

bool has_gpu(PluginViewHost* host) {
    CHECK(host != nullptr && host->gpu_surface() != nullptr);
    return host != nullptr && host->gpu_surface() != nullptr;
}

// One run-loop turn. The host queues its frames as run-loop blocks, and a
// block does not end the turn: it runs until its timeout. That timeout is a
// floor, not a length; on a loaded machine a nominal 10 ms turn takes a frame
// or more, and can then hold two correctly paced frames.
void one_turn(double seconds = 0.01) {
    [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                             beforeDate:[NSDate dateWithTimeIntervalSinceNow:seconds]];
}

// The shortest refresh interval of any screen, the host's own interval at
// most (it uses its window's screen, or the main screen, or 60 fps).
std::chrono::nanoseconds shortest_refresh_interval() {
    NSInteger fps = 0;
    for (NSScreen* screen in [NSScreen screens])
        fps = std::max(fps, static_cast<NSInteger>(screen.maximumFramesPerSecond));
    if (fps <= 0) fps = 60;
    return std::chrono::nanoseconds(1'000'000'000LL / fps);
}

// Animates for `seconds`, one `turn_seconds` turn at a time, and checks each
// turn against the pacing the host promises: frames start at least a refresh
// apart, so a turn that lasted `elapsed` holds at most 1 + elapsed / refresh
// of them. The bound uses 90% of the shortest refresh so the host's own
// rounding and the gap between its clock reads and these cannot trip it. A
// host that queues the next frame without waiting paints many times a turn.
// With `min_paints`, it keeps going past `seconds` until that many frames
// have painted or `deadline_seconds` have passed: a loaded machine paints
// fewer frames in a fixed window, but an animation that stopped paints none
// before the deadline.
struct Pacing {
    int turns = 0;
    int painted = 0;
    int most_in_one_turn = 0;
    int worst_excess = 0;  // paints in a turn beyond its bound; 0 when paced
    double longest_turn_ms = 0;
};

Pacing animate_in_turns(Animator& root, double seconds, double turn_seconds,
                        int min_paints = 0, double deadline_seconds = 3.0) {
    using clock = std::chrono::steady_clock;
    const auto refresh = shortest_refresh_interval() * 9 / 10;
    Pacing p;
    const int before = root.paints;
    const auto started = clock::now();
    const auto end = started + std::chrono::duration<double>(seconds);
    const auto deadline = started + std::chrono::duration<double>(deadline_seconds);
    while (clock::now() < end || (root.paints - before < min_paints && clock::now() < deadline)) {
        const int start = root.paints;
        const auto began = clock::now();
        one_turn(turn_seconds);
        const auto elapsed = clock::now() - began;
        const int in_turn = root.paints - start;
        const int allowed = 1 + static_cast<int>(elapsed / refresh);
        ++p.turns;
        p.most_in_one_turn = std::max(p.most_in_one_turn, in_turn);
        p.worst_excess = std::max(p.worst_excess, in_turn - allowed);
        p.longest_turn_ms = std::max(
            p.longest_turn_ms, std::chrono::duration<double, std::milli>(elapsed).count());
    }
    p.painted = root.paints - before;
    return p;
}

constexpr int kTurns = 20;

// The shortest time between two consecutive paints from `first` on.
double shortest_gap_ms(const Animator& view, std::size_t first) {
    double shortest = 1e9;
    for (std::size_t i = first + 1; i < view.painted_at.size(); ++i)
        shortest = std::min(shortest, std::chrono::duration<double, std::milli>(
                                          view.painted_at[i] - view.painted_at[i - 1])
                                          .count());
    return shortest;
}

FRAMEWORK_TEST(a_view_that_repaints_from_paint_attaches_without_recursing) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();

    host->attach_to_parent((__bridge void*)window.contentView);
    std::printf("attach: %d paint(s), max depth %d\n", root.paints, root.max_depth);
    CHECK(root.max_depth == 1);
    CHECK(root.paints == 1);

    // Frames stay a refresh apart, never painted back to back, and the
    // animation keeps advancing.
    const std::size_t first = root.painted_at.size() - 1;  // the attach paint
    const Pacing p = animate_in_turns(root, 0.3, 0.01, 5);
    const double refresh_ms =
        std::chrono::duration<double, std::milli>(shortest_refresh_interval()).count();
    const double shortest = shortest_gap_ms(root, first);
    std::printf("%d turns (longest %.1f ms): %d paint(s), at most %d in one turn, "
                "%d over the pacing bound, shortest gap %.2f ms (refresh %.2f ms), "
                "max depth %d\n",
                p.turns, p.longest_turn_ms, p.painted, p.most_in_one_turn, p.worst_excess,
                shortest, refresh_ms, root.max_depth);
    CHECK(root.max_depth == 1);
    CHECK(p.worst_excess <= 0);
    // The host starts the next frame one refresh after the previous frame
    // started. The view paints later in each frame, after the host's own work
    // (focus sync, layout, acquiring a drawable), which takes up to a few
    // milliseconds on a loaded machine, so a gap measured here can fall short
    // of a refresh by that much. Painting back to back leaves well under a
    // millisecond.
    if (framework_test::frame_timing_bound_applies("paints at least half a refresh apart"))
        CHECK(shortest >= 0.5 * refresh_ms);
    CHECK(p.painted >= 5);  // control: the animation advanced, within the deadline

    root.animating = false;
    for (int i = 0; i < 5; ++i) one_turn();
    host->detach();
    host.reset();
    [window close];
}

// The bound above is per elapsed time, not per turn: a turn longer than a
// refresh, as a loaded machine produces, holds more than one paced frame and
// is still within it. Turns here last several refreshes on any machine.
FRAMEWORK_TEST(a_turn_longer_than_a_refresh_holds_paced_frames) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);

    // On a loaded machine one paint can outlast a 50 ms turn. The turns then
    // double, up to 0.4 s, until one holds several frames or 3 s have passed;
    // every turn is still checked against the pacing bound.
    Pacing p;
    double turn = 0.05;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(3);
    while (true) {
        const Pacing part = animate_in_turns(root, 0.4, turn);
        p.turns += part.turns;
        p.painted += part.painted;
        p.most_in_one_turn = std::max(p.most_in_one_turn, part.most_in_one_turn);
        p.worst_excess = std::max(p.worst_excess, part.worst_excess);
        p.longest_turn_ms = std::max(p.longest_turn_ms, part.longest_turn_ms);
        if (p.most_in_one_turn >= 2 || std::chrono::steady_clock::now() >= deadline) break;
        turn = std::min(turn * 2, 0.4);
    }
    std::printf("%d long turns (longest %.1f ms, last %.0f ms): %d paint(s), at most %d in one "
                "turn, %d over the pacing bound, max depth %d\n",
                p.turns, p.longest_turn_ms, turn * 1000, p.painted, p.most_in_one_turn,
                p.worst_excess, root.max_depth);
    CHECK(root.max_depth == 1);
    CHECK(p.worst_excess <= 0);
    CHECK(p.most_in_one_turn >= 2);  // control: a turn did hold several frames

    root.animating = false;
    for (int i = 0; i < 5; ++i) one_turn();
    host->detach();
    host.reset();
    [window close];
}

// A paint that takes longer than a refresh, as on a loaded machine's GPU, has
// the next frame due before it returns; that frame runs in the same turn. The
// pacing bound still holds, and nothing nests.
FRAMEWORK_TEST(a_paint_slower_than_a_refresh_keeps_frames_paced) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    root.paint_ms = 25;

    const Pacing p = animate_in_turns(root, 0.4, 0.01, 5);
    std::printf("%d turns with slow paints (longest %.1f ms): %d paint(s), at most %d in one "
                "turn, %d over the pacing bound, max depth %d\n",
                p.turns, p.longest_turn_ms, p.painted, p.most_in_one_turn, p.worst_excess,
                root.max_depth);
    CHECK(root.max_depth == 1);
    CHECK(p.worst_excess <= 0);
    CHECK(p.painted >= 5);  // control: the animation advanced, within the deadline

    root.animating = false;
    root.paint_ms = 0;
    for (int i = 0; i < 5; ++i) one_turn();
    host->detach();
    host.reset();
    [window close];
}

// A frame that gets no drawable never reaches the view's paint(), so a view
// that animates by asking for its next frame from paint() never asks. The
// host keeps that frame queued and runs it again a refresh later, so the
// animation picks up once drawables come back, without anything else asking
// the host to paint. Resizing the surface to zero is a miss on every acquire.
FRAMEWORK_TEST(an_animation_survives_frames_that_get_no_drawable) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    for (int i = 0; i < 10; ++i) one_turn();
    CHECK(root.paints > 2);  // control: it animates before the misses

    vellum::render::GpuSurface* gpu = host->gpu_surface();
    const std::uint32_t width = gpu->width();
    const std::uint32_t height = gpu->height();
    gpu->resize(0, 0);
    // Wait for the request in flight to reach a paint that gets no drawable.
    const int before_misses = root.paints;
    for (int i = 0; i < 10; ++i) one_turn();
    const int missed = root.paints;
    CHECK(missed <= before_misses + 1);  // control: the misses stopped painting

    // Drawables come back; nothing asks the host for a frame.
    gpu->resize(width, height);
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:1.0];
    while ([end timeIntervalSinceNow] > 0 && root.paints < missed + 3) one_turn();
    std::printf("no drawable: %d paint(s) before, %d during, %d after\n", before_misses,
                missed - before_misses, root.paints - missed);
    CHECK(root.paints >= missed + 3);
    CHECK(root.max_depth == 1);

    root.animating = false;
    for (int i = 0; i < 5; ++i) one_turn();
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(an_animating_view_paints_about_once_per_display_frame) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    const int before = root.paints;
    const std::size_t presented = host->presented_frame_count();
    NSScreen* screen = [NSScreen mainScreen];
    const double fps = screen && screen.maximumFramesPerSecond > 0
                           ? static_cast<double>(screen.maximumFramesPerSecond)
                           : 60.0;
    // Animates for 0.5 s, then, on a machine too loaded to paint a quarter of
    // the display rate in that time, until it has or 3 s have passed. The
    // upper bound is taken over the time it actually ran.
    const int wanted = static_cast<int>(fps * 0.5 / 4);
    const auto started = std::chrono::steady_clock::now();
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:0.5];
    NSDate* deadline = [NSDate dateWithTimeIntervalSinceNow:3.0];
    while ([end timeIntervalSinceNow] > 0 ||
           (root.paints - before < wanted && [deadline timeIntervalSinceNow] > 0))
        one_turn();
    const double seconds =
        std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    const int painted = root.paints - before;
    std::printf("animating for %.1f s: %d paint(s), %.0f per second, display %.0f fps\n",
                seconds, painted, painted / seconds, fps);
    // Paced by the display, not by how fast the run loop spins.
    CHECK(painted <= static_cast<int>(1.5 * fps * seconds) + 2);
    CHECK(painted >= wanted);  // control: it animated, within the deadline
    // Each paint reached the screen's drawable, not only the canvas.
    CHECK(host->presented_frame_count() - presented >= static_cast<std::size_t>(painted) - 1);
    root.animating = false;
    for (int i = 0; i < 5; ++i) one_turn();
    host->detach();
    host.reset();
    [window close];
}

// An embedding may run its event loop from inside a block on the main dispatch
// queue, pumping the run loop by hand. The main queue is serial, so nothing
// else queued there runs until that block returns; the editor must still
// present frames.
FRAMEWORK_TEST(an_animating_view_presents_while_the_loop_runs_inside_a_main_queue_block) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    PluginViewHost* raw = host.get();
    Animator* animator = &root;
    __block std::size_t presented_before = 0;
    __block std::size_t presented_after = 0;
    __block int painted = 0;
    __block bool done = false;
    dispatch_async(dispatch_get_main_queue(), ^{
        raw->attach_to_parent((__bridge void*)window.contentView);
        presented_before = raw->presented_frame_count();
        const int paints = animator->paints;
        // 0.3 s, then until 5 frames are out or 3 s have passed.
        NSDate* end = [NSDate dateWithTimeIntervalSinceNow:0.3];
        NSDate* deadline = [NSDate dateWithTimeIntervalSinceNow:3.0];
        while ([end timeIntervalSinceNow] > 0 ||
               (raw->presented_frame_count() - presented_before < 5 &&
                [deadline timeIntervalSinceNow] > 0))
            one_turn();
        presented_after = raw->presented_frame_count();
        painted = animator->paints - paints;
        animator->animating = false;
        done = true;
    });
    NSDate* limit = [NSDate dateWithTimeIntervalSinceNow:8.0];
    while (!done && [limit timeIntervalSinceNow] > 0) one_turn();
    std::printf("inside a main-queue block: %d paint(s), %zu presented\n", painted,
                presented_after - presented_before);
    CHECK(done);
    CHECK(presented_after - presented_before >= 5);
    for (int i = 0; i < 5; ++i) one_turn();
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(an_idle_view_stops_painting_after_attach) {
    // Control for the test above: with no repaint asked for, the host does not
    // keep painting on its own.
    Animator root;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    for (int i = 0; i < 5; ++i) one_turn();
    const int settled = root.paints;
    for (int i = 0; i < kTurns; ++i) one_turn();
    std::printf("idle: %d paint(s) after attach, %d more over %d turns\n", settled,
                root.paints - settled, kTurns);
    CHECK(settled <= 2);
    CHECK(root.paints == settled);
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(repaint_requests_coalesce_into_one_queued_frame) {
    Animator root;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    for (int i = 0; i < 5; ++i) one_turn();

    const int before = root.paints;
    for (int i = 0; i < 10; ++i) host->repaint();
    CHECK(root.paints == before);  // a request returns without painting
    for (int i = 0; i < 5; ++i) one_turn();
    CHECK(root.paints == before + 1);
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(a_present_from_paint_is_deferred_to_the_next_frame) {
    Animator root;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    for (int i = 0; i < 5; ++i) one_turn();

    const int before = root.paints;
    root.present_from_paint = true;
    host->repaint();
    for (int i = 0; i < 5; ++i) one_turn();
    CHECK(root.max_depth == 1);
    CHECK(root.paints == before + 2);  // the requested frame, then the deferred one
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(a_frame_queued_before_the_host_is_destroyed_does_nothing) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);  // queues the next frame
    const int paints = root.paints;
    host.reset();
    for (int i = 0; i < 5; ++i) one_turn();
    CHECK(root.paints == paints);
    [window close];
}

FRAMEWORK_TEST(a_frame_queued_before_detach_paints_nothing) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);  // queues the next frame
    one_turn();
    const int attached = root.paints;
    CHECK(attached >= 1);
    host->detach();
    const int paints = root.paints;
    for (int i = 0; i < 5; ++i) one_turn();
    CHECK(root.paints == paints);
    root.animating = false;
    host.reset();
    [window close];
}

// A capture paints too, so a view that asks for its next frame while it is
// captured gets it a refresh later, not on the next pass of the run loop. The
// editor paints on the CPU, where a capture takes far less than a refresh. Load
// can only shorten one gap by delaying the capture, so the longest of three
// counts.
FRAMEWORK_TEST(a_repaint_asked_for_in_a_capture_waits_for_the_next_refresh) {
    Animator root;
    PluginViewHost::Options options;
    options.size = {120, 80};
    options.use_gpu = false;
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    double longest = 0;
    for (int attempt = 0; attempt < 3; ++attempt) {
        for (int i = 0; i < 10; ++i) one_turn();  // well after the last paint
        const std::size_t captured = root.painted_at.size();
        root.animating = true;
        CHECK(!host->capture_back_buffer_png().empty());
        root.animating = false;
        CHECK(root.painted_at.size() == captured + 1);
        for (int i = 0; i < 100 && root.painted_at.size() < captured + 2; ++i) one_turn();
        CHECK(root.painted_at.size() >= captured + 2);
        if (root.painted_at.size() < captured + 2) return;
        longest = std::max(longest, std::chrono::duration<double, std::milli>(
                                        root.painted_at[captured + 1] - root.painted_at[captured])
                                        .count());
    }
    const double refresh_ms =
        std::chrono::duration<double, std::milli>(shortest_refresh_interval()).count();
    std::printf("after a capture: next frame %.2f ms later (refresh %.2f ms)\n", longest,
                refresh_ms);
    CHECK(longest >= 0.5 * refresh_ms);
    host.reset();
    [window close];
}

// Runs `next_paint` once from inside a paint, and then draws.
class Closer : public View {
public:
    void paint(vellum::canvas::Canvas& canvas) override {
        ++paints;
        if (const auto call = std::exchange(next_paint, nullptr)) call();
        canvas.set_fill_color(vellum::canvas::Color::hex(0x3050F0));
        canvas.fill_rect(0, 0, 60, 80);
    }
    std::function<void()> next_paint;
    int paints = 0;
};

// A view may detach, move or close the editor from its own paint. The rest of
// the tree still draws in that frame, so what it draws in has to last.
FRAMEWORK_TEST(a_view_may_detach_or_close_the_editor_from_its_paint) {
    for (const bool use_gpu : {false, true}) {
        for (const bool capture : {false, true}) {
            @autoreleasepool {
                Closer root;
                PluginViewHost::Options options;
                options.size = {120, 80};
                options.use_gpu = use_gpu;
                auto host = PluginViewHost::create(root, options);
                CHECK(host != nullptr);
                if (!host || (use_gpu && !has_gpu(host.get()))) return;
                NSWindow* window = hidden_window();
                NSWindow* second = hidden_window();
                void* parent = (__bridge void*)window.contentView;
                const auto paint = [&](PluginViewHost& editor) {
                    if (capture) return !editor.capture_back_buffer_png().empty();
                    return editor.present_first_frame();
                };
                host->attach_to_parent(parent);

                root.next_paint = [&] { host->detach(); };
                paint(*host);
                CHECK(!root.next_paint);
                CHECK(!host->is_attached());
                host->attach_to_parent(parent);
                CHECK(paint(*host));

                root.next_paint = [&] {
                    host->attach_to_parent((__bridge void*)second.contentView);
                };
                paint(*host);
                CHECK(host->is_attached());
                CHECK(second.contentView.subviews.count == 1);
                const int before = root.paints;
                for (int i = 0; i < 100 && root.paints == before; ++i) one_turn();
                CHECK(root.paints > before);  // the new window gets its frame
                CHECK(paint(*host));

                root.next_paint = [&] { host.reset(); };
                CHECK(!paint(*host));
                CHECK(!host);
                CHECK(second.contentView.subviews.count == 0);
                for (int i = 0; i < 5; ++i) one_turn();
                [window close];
                [second close];
            }
        }
    }
}

} // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    framework_test::print_frame_timing_environment();
    // Frame timing is measured at the QoS AppKit gives an app's main thread.
    pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);
    @autoreleasepool {
        [NSApplication sharedApplication];
        return framework_test::run_all();
    }
}
