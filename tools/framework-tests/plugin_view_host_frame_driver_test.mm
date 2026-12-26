// A plug-in editor's frames are paced by the display. The host gives the
// editor a FrameClock and, while something subscribes to it or animates, a
// display link bound to the editor's screen ticks the clock once per refresh
// and composites at most once per refresh, only when something is dirty. A
// repaint requested while the link runs waits for the next refresh instead of
// queuing a frame of its own, so a second source of repaints (an embedding's
// idle timer) adds no frames. Nothing subscribed or animating stops the link.
//
// The editor attaches into a borderless window that is never ordered in.

#include "frame_spacing.hpp"
#include "frame_timing_environment.hpp"
#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>
#include <malloc/malloc.h>
#include <objc/runtime.h>
#include <pthread/qos.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <initializer_list>
#include <memory>
#include <mutex>
#include <new>
#include <string>
#include <thread>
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

// While armed, C++ deletes neither free nor reuse their storage: each block
// is filled with 0x55 bytes and held until disarmed. A read of an object
// deleted meanwhile then crashes, rather than finding stale data or another
// object that reused the block. The replacements below take every image's
// new and delete, the framework's included.
// Any thread may delete: the lock keeps a block that another thread is adding
// apart from the ones disarm() frees.
namespace quarantine {
constexpr std::size_t kCapacity = 1 << 16;
std::atomic<bool> g_armed{false};
std::mutex g_mutex;  // guards the two below
std::size_t g_count = 0;
void* g_blocks[kCapacity];

void release(void* block) noexcept {
    if (block == nullptr) return;
    if (g_armed.load(std::memory_order_acquire)) {
        const std::lock_guard lock(g_mutex);
        if (g_armed.load(std::memory_order_relaxed) && g_count < kCapacity) {
            std::memset(block, 0x55, malloc_size(block));
            g_blocks[g_count++] = block;
            return;
        }
    }
    std::free(block);
}

bool holds(const void* block) {
    const std::lock_guard lock(g_mutex);
    return std::find(g_blocks, g_blocks + g_count, block) != g_blocks + g_count;
}

void arm() { g_armed.store(true, std::memory_order_release); }

void disarm() {
    const std::lock_guard lock(g_mutex);
    g_armed.store(false, std::memory_order_release);
    while (g_count > 0) std::free(g_blocks[--g_count]);
}
}  // namespace quarantine

void* operator new(std::size_t size) {
    if (void* block = std::malloc(size == 0 ? 1 : size)) return block;
    throw std::bad_alloc();
}
void* operator new[](std::size_t size) { return ::operator new(size); }
void operator delete(void* block) noexcept { quarantine::release(block); }
void operator delete[](void* block) noexcept { quarantine::release(block); }
void operator delete(void* block, std::size_t) noexcept { quarantine::release(block); }
void operator delete[](void* block, std::size_t) noexcept { quarantine::release(block); }

namespace {

using namespace vellum::view;

class Counter : public View {
public:
    void paint(vellum::canvas::Canvas&) override { ++paints; }
    int paints = 0;
};

constexpr float kWidth = 200;
constexpr float kHeight = 100;

// Calls to -setNeedsDisplay: on the host's own view: every one is an AppKit
// invalidation.
int g_invalidations = 0;

void count_invalidations(NSView* view) {
    Class cls = object_getClass(view);
    static Class counted = nil;
    if (counted == cls) return;
    counted = cls;
    Class parent = class_getSuperclass(cls);
    IMP inherited = class_getMethodImplementation(parent, @selector(setNeedsDisplay:));
    id block = ^(NSView* self_view, BOOL needs) {
        ++g_invalidations;
        reinterpret_cast<void (*)(id, SEL, BOOL)>(inherited)(self_view, @selector(setNeedsDisplay:),
                                                            needs);
    };
    const std::string types = std::string("v@:") + @encode(BOOL);
    if (!class_addMethod(cls, @selector(setNeedsDisplay:), imp_implementationWithBlock(block),
                         types.c_str()))
        method_setImplementation(class_getInstanceMethod(cls, @selector(setNeedsDisplay:)),
                                 imp_implementationWithBlock(block));
}

struct Editor {
    std::unique_ptr<PluginViewHost> host;
    NSView* view = nil;
    ControlledWindow* window = nil;
    bool defer_presentation = false;
    bool use_gpu = true;

    // A second window for the editor to move to.
    static ControlledWindow* make_window() {
        ControlledWindow* w =
            [[ControlledWindow alloc] initWithContentRect:NSMakeRect(0, 0, kWidth, kHeight)
                                                styleMask:NSWindowStyleMaskBorderless
                                                  backing:NSBackingStoreBuffered
                                                    defer:NO];
        w.releasedWhenClosed = NO;
        return w;
    }

    bool open(View& root) {
        PluginViewHost::Options options;
        options.size = {static_cast<uint32_t>(kWidth), static_cast<uint32_t>(kHeight)};
        options.use_gpu = use_gpu;
        options.background_rgb = 0x05070A;
        options.defer_presentation = defer_presentation;
        host = PluginViewHost::create(root, options);
        CHECK(host != nullptr && (host->gpu_surface() != nullptr) == use_gpu);
        if (!host || (host->gpu_surface() != nullptr) != use_gpu) return false;
        // Never ordered in: nothing reaches the screen.
        window = make_window();
        view = (__bridge NSView*)host->native_handle();
        count_invalidations(view);
        host->attach_to_parent((__bridge void*)window.contentView);
        CHECK(!window.visible);
        return true;
    }

    void click(CGFloat x, CGFloat y_from_top) {
        [view mouseDown:mouse_at(NSEventTypeLeftMouseDown, x, y_from_top)];
        [view mouseUp:mouse_at(NSEventTypeLeftMouseUp, x, y_from_top)];
    }

    NSEvent* mouse_at(NSEventType type, CGFloat x, CGFloat y_from_top) {
        const NSPoint in_view = NSMakePoint(x, view.bounds.size.height - y_from_top);
        const NSPoint in_window = [view convertPoint:in_view toView:nil];
        return [NSEvent mouseEventWithType:type
                                  location:in_window
                             modifierFlags:0
                                 timestamp:0
                              windowNumber:window.windowNumber
                                   context:nil
                               eventNumber:0
                                clickCount:1
                                  pressure:type == NSEventTypeLeftMouseDown ? 1.0f : 0.0f];
    }

    std::size_t presents() const { return host->presented_frame_count(); }

    // Safe after an open that failed part way, so its assertion is what
    // reports the failure.
    void close() {
        if (host) host->detach();
        host.reset();
        [window close];
        window = nil;
    }
};

void run_main_loop_for(double seconds) {
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:seconds];
    while ([end timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
}

double display_fps() {
    NSScreen* screen = [NSScreen mainScreen];
    return screen && screen.maximumFramesPerSecond > 0
               ? static_cast<double>(screen.maximumFramesPerSecond)
               : 60.0;
}

constexpr double kSeconds = 0.5;

// A subscriber with new data every tick, as an analyser with signal: it asks
// for a repaint from its tick.
int subscribe_dirtying(FrameClock& clock, View& view, int& ticks) {
    View* target = &view;
    int* counter = &ticks;
    return clock.subscribe([target, counter](float) {
        ++*counter;
        target->request_repaint();
        return true;
    });
}

// What one stretch of a running display link did: the subscriber's ticks and
// the presents, and how long the stretch really lasted.
struct Stretch {
    int ticks = 0;
    std::size_t presents = 0;
    double seconds = 0;
};

// Runs the main run loop until the subscriber has ticked `ticks` more times
// and the editor has presented as often, or the deadline passes. A link that
// keeps running gets there on any machine, later on a loaded one; a stopped
// link stays short of it.
Stretch run_until_ticked(Editor& editor, const int& counter, int ticks) {
    const int start_ticks = counter;
    const std::size_t start = editor.presents();
    const framework_test::Stopwatch watch;
    framework_test::run_main_loop_until([&] {
        return counter - start_ticks >= ticks &&
               editor.presents() - start >= static_cast<std::size_t>(ticks);
    });
    return {counter - start_ticks, editor.presents() - start, watch.seconds()};
}

// The subscriber ticks and presents at most once per refresh that passed.
void check_paced(const Stretch& s) {
    const int limit = framework_test::paced_frame_limit(s.seconds);
    CHECK(s.ticks <= limit);
    CHECK(static_cast<int>(s.presents) <= limit);
}

constexpr int kTicks = 15;

FRAMEWORK_TEST(the_host_gives_the_editor_a_frame_clock_and_ticks_its_subscribers) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);

    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int ticks = 0;
    const int id = subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();  // a new subscriber kicks one frame

    const Stretch before = run_until_ticked(editor, ticks, kTicks);
    editor.click(150, 50);
    const Stretch after = run_until_ticked(editor, ticks, kTicks);
    clock->unsubscribe(id);
    std::printf("subscribed: %d tick(s) %zu present(s) in %.2f s before a click, "
                "%d tick(s) %zu present(s) in %.2f s after it (display %.0f fps)\n",
                before.ticks, before.presents, before.seconds, after.ticks, after.presents,
                after.seconds, display_fps());
    // The link keeps ticking and presenting, before a click and after it.
    CHECK(before.ticks >= kTicks && static_cast<int>(before.presents) >= kTicks);
    CHECK(after.ticks >= kTicks && static_cast<int>(after.presents) >= kTicks);
    check_paced(before);
    check_paced(after);
    run_main_loop_for(0.1);
    editor.close();
}

// Records when each frame's paint ran.
class TimedRoot : public View {
public:
    void paint(vellum::canvas::Canvas&) override {
        paints.push_back(std::chrono::steady_clock::now());
    }
    std::vector<std::chrono::steady_clock::time_point> paints;
};

// The refresh rate the host is told its display has, so repaint spacing is
// judged at rates this machine's screen does not run at.
double g_injected_hz = 60;

bool resolve_paced_display(void*, std::uint32_t& display) {
    display = 0x7e57'0003;
    return true;
}

bool paced_display_interval(std::uint32_t, float& nominal_dt) {
    nominal_dt = static_cast<float>(1.0 / g_injected_hz);
    return true;
}

struct InjectedRefresh {
    InjectedRefresh() {
        vellum::view::detail::set_plugin_editor_display_seam(&resolve_paced_display,
                                                             &paced_display_interval);
    }
    ~InjectedRefresh() {
        vellum::view::detail::set_plugin_editor_display_seam(nullptr, nullptr);
    }
};

// A frame presented now (an open's frame) and a repaint asked for right after
// it: the repaint waits one refresh instead of replacing that frame within the
// same one. Each rate in turn applies to the same open editor.
//
// The CPU editor is where a rate is judged: a repaint painted at once follows
// in about a millisecond there. A GPU frame can also wait for the screen's next
// drawable, so it is told apart only from a refresh longer than the screen's.
void check_repaint_waits_a_refresh(std::initializer_list<int> rates, bool use_gpu = false) {
    const InjectedRefresh seam;
    g_injected_hz = *rates.begin();
    TimedRoot root;
    Editor editor;
    editor.use_gpu = use_gpu;
    if (!editor.open(root)) return;
    // How long after `ask` began the `expected`th paint did. Timed from the
    // ask, not from the first paint: the host spaces from when a frame's paint
    // started, and a loaded machine can put milliseconds between that and the
    // paint() the test sees.
    const auto paint_after = [&root](std::size_t expected, const std::function<void()>& ask) {
        root.paints.clear();
        const auto asked = std::chrono::steady_clock::now();
        ask();
        run_main_loop_for(0.08);
        if (root.paints.size() < expected) return 1e9;
        return std::chrono::duration<double, std::milli>(root.paints[expected - 1] - asked).count();
    };
    for (const int hz : rates) {
        g_injected_hz = hz;
        const double refresh_ms = 1000.0 / hz;
        constexpr int kCycles = 5;
        double closest_ms = 1e9;
        double at_once_ms = 1e9;
        int pairs = 0;
        int judged = 0;
        for (int cycle = 0; cycle < kCycles; ++cycle) {
            // With no recent frame, a repaint paints at once.
            run_main_loop_for(0.08);
            at_once_ms = std::min(at_once_ms, paint_after(1, [&] { root.request_repaint(); }));
            run_main_loop_for(0.08);
            double asked_ms = 0;
            const double gap = paint_after(2, [&] {
                const framework_test::Stopwatch asking;
                editor.host->present_first_frame();
                root.request_repaint();
                asked_ms = asking.seconds() * 1000.0;
            });
            if (gap < 1e9) ++pairs;
            // Half a refresh after a frame the host rightly paints at once, so
            // a machine that took that long to ask shows nothing either way.
            if (asked_ms >= refresh_ms / 2) {
                std::printf("at %d Hz: cycle %d not judged, the frame and the request took "
                            "%.2f ms\n",
                            hz, cycle, asked_ms);
                continue;
            }
            ++judged;
            closest_ms = std::min(closest_ms, gap);
        }
        std::printf("at %d Hz (%s): %d of %d cycle(s) painted the frame and the repaint, %d judged; "
                    "closest %.2f ms after the frame (a refresh %.2f ms); painted at once after "
                    "%.2f ms\n",
                    hz, use_gpu ? "GPU" : "CPU", pairs, kCycles, judged, closest_ms, refresh_ms,
                    at_once_ms);
        CHECK(pairs == kCycles);  // control: both frames were painted every cycle
        CHECK(judged > 0);
        // Control: painting at once is well short of a refresh, so the gap
        // below can only come from waiting.
        CHECK(at_once_ms < refresh_ms - 3.0);
        CHECK(closest_ms >= refresh_ms - 2.0);
        // Not a slower rate's refresh either: a host still using an earlier
        // rate waits too long here.
        CHECK(closest_ms <= refresh_ms + 4.0);
    }
    editor.close();
}

FRAMEWORK_TEST(a_repaint_right_after_a_frame_waits_for_the_next_refresh_at_60_hz) {
    check_repaint_waits_a_refresh({60});
}

FRAMEWORK_TEST(a_repaint_right_after_a_frame_waits_for_the_next_refresh_at_90_hz) {
    check_repaint_waits_a_refresh({90});
}

FRAMEWORK_TEST(a_repaint_right_after_a_frame_waits_for_the_next_refresh_at_120_hz) {
    check_repaint_waits_a_refresh({120});
}

// A window moved between screens, or a screen whose rate is changed, while the
// editor is open.
FRAMEWORK_TEST(repaint_spacing_follows_a_refresh_rate_that_changes) {
    check_repaint_waits_a_refresh({60, 120, 60, 90});
}

// The GPU frame path records its frames separately, so it is checked too.
FRAMEWORK_TEST(a_gpu_repaint_right_after_a_frame_waits_for_the_next_refresh) {
    check_repaint_waits_a_refresh({30}, true);
}

// An animating editor whose paint now and then holds the main thread for most
// of two refreshes: the refresh it overran runs late, and the next one lands a
// few milliseconds after it. The host keeps those two frames at least half a
// refresh apart instead of presenting one the window server replaces unseen.
class StallingRoot : public View {
public:
    void paint(vellum::canvas::Canvas&) override {
        const auto now = std::chrono::steady_clock::now();
        paints.push_back(now);
        // Stalls of 1.55 to 1.95 refreshes, so the late refresh lands at
        // several offsets from the next one rather than one lucky phase.
        if (refresh_ms > 0 && paints.size() % 5 == 2) {
            const double stall = refresh_ms * (1.55 + 0.1 * static_cast<double>(stalls % 5));
            ++stalls;
            std::this_thread::sleep_for(std::chrono::duration<double, std::milli>(stall));
            paints_after_stall = 0;
            return;
        }
        ++paints_after_stall;
    }
    std::vector<std::chrono::steady_clock::time_point> paints;
    double refresh_ms = 0;
    int stalls = 0;
    int paints_after_stall = 0;  // paints since the latest stall's own paint
};

FRAMEWORK_TEST(a_late_refresh_and_the_next_stay_half_a_refresh_apart) {
    NSScreen* screen = [NSScreen mainScreen];
    const NSInteger reported = screen ? screen.maximumFramesPerSecond : 0;
    const double fps = reported > 0 ? static_cast<double>(reported) : 60.0;
    StallingRoot root;
    Editor editor;
    if (!editor.open(root)) return;
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    const double refresh_ms = 1000.0 / fps;
    root.refresh_ms = refresh_ms;
    int ticks = 0;
    const int id = subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();
    // Run until enough stalls have been followed by a paint, within a deadline.
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(15);
    const auto completed = [&root] {
        return framework_test::completed_stalls(root.stalls, root.paints_after_stall);
    };
    while (completed() < framework_test::kMinFrameSpacingStalls &&
           std::chrono::steady_clock::now() < deadline)
        run_main_loop_for(0.25);
    clock->unsubscribe(id);
    run_main_loop_for(0.1);
    const int stalls = completed();
    const framework_test::FrameSpacing spacing =
        framework_test::judge_frame_spacing(root.paints, refresh_ms / 2 - 2.0, stalls);
    std::printf("%zu frame(s), %d stall(s) of 1.55-1.95 refreshes; closest two %.2f ms apart (half "
                "a refresh %.2f ms); %d gap(s) under the floor, %d allowed\n",
                root.paints.size(), stalls, spacing.closest_ms, refresh_ms / 2,
                spacing.short_gaps, spacing.allowed);
    // control: the editor animated through every stall length, enough times
    // that one stall length in five without the skip exceeds the allowance.
    if (!spacing.enough)
        std::printf("FAIL: only %d of the %d stall(s) needed completed before the deadline\n",
                    stalls, framework_test::kMinFrameSpacingStalls);
    CHECK(spacing.enough);
    // Main-run-loop wakeups can land a little after the half-refresh boundary
    // when the preceding paint held the thread across two refreshes, and a
    // paravirtual runner descheduling the main thread there leaves a gap that
    // is short with no fault in the host. Such a gap is allowed once, and once
    // more per ten stalls; a host that does not skip leaves one after most.
    if (spacing.ok && spacing.short_gaps > 0)
        std::printf("note: %d short gap(s) tolerated as scheduling jitter\n", spacing.short_gaps);
    CHECK(spacing.ok);
    editor.close();
}

// The judgement itself, on timestamps: one hiccup passes, a host that stopped
// skipping fails. No editor or display is involved.
FRAMEWORK_TEST(frame_spacing_tolerates_one_hiccup_and_fails_a_missing_skip) {
    using clock = std::chrono::steady_clock;
    const auto at = [](double ms) {
        return clock::time_point{} + std::chrono::duration_cast<clock::duration>(
                                         std::chrono::duration<double, std::milli>(ms));
    };
    constexpr double kRefresh = 1000.0 / 60.0;
    constexpr double kFloor = kRefresh / 2 - 2.0;
    // A correct host follows each late frame a refresh later.
    const auto build = [&](int short_every, int stalls = 20, int phase = 0) {
        std::vector<clock::time_point> paints;
        double now = 0;
        for (int i = 0; i < stalls; ++i) {
            paints.push_back(at(now));
            now += 1.75 * kRefresh;  // the late frame
            paints.push_back(at(now));
            const bool follows_closely = short_every > 0 && i % short_every == phase;
            now += follows_closely ? 2.6 : kRefresh;
        }
        paints.push_back(at(now));  // the frame after the last late one
        return paints;
    };
    const auto clean = framework_test::judge_frame_spacing(build(0), kFloor, 20);
    CHECK(clean.ok);
    CHECK(clean.short_gaps == 0);
    const auto one = framework_test::judge_frame_spacing(build(20), kFloor, 20);
    CHECK(one.short_gaps == 1);
    CHECK(one.ok);  // the 2.61 ms gap a paravirtual runner produced
    const auto missing = framework_test::judge_frame_spacing(build(1), kFloor, 20);
    CHECK(missing.short_gaps == 20);
    CHECK(!missing.ok);  // control: a skip that never happens still fails
    const auto some = framework_test::judge_frame_spacing(build(5), kFloor, 20);
    CHECK(some.short_gaps == 4);
    CHECK(!some.ok);  // one stall length in five without the skip fails too
    // At the minimum sample size the one-in-five regression is still caught.
    constexpr int kMin = framework_test::kMinFrameSpacingStalls;
    const auto at_min = framework_test::judge_frame_spacing(build(5, kMin), kFloor, kMin);
    CHECK(at_min.enough);
    CHECK(at_min.short_gaps > at_min.allowed);
    CHECK(!at_min.ok);
    // A stall completes only once two paints follow it: the late frame, then
    // the paint whose gap to it is the one measured. With one paint after the
    // last stall its gap does not exist yet, so it must not count.
    CHECK(framework_test::completed_stalls(kMin, 2) == kMin);
    CHECK(framework_test::completed_stalls(kMin, 1) == kMin - 1);
    CHECK(framework_test::completed_stalls(kMin, 0) == kMin - 1);
    CHECK(framework_test::completed_stalls(0, 0) == 0);
    // The last stall length of the five, one-in-five regression, 20 stalls:
    // the final stall's gap is the 4th short gap. Judged on 19 completed
    // stalls (one paint after the last) it would be absent and seen as 3.
    const auto full = build(5, kMin, 4);  // the fifth stall length, ending on the 20th stall
    CHECK(framework_test::judge_frame_spacing(full, kFloor, kMin).short_gaps == 4);
    auto without_second = full;
    without_second.pop_back();  // the paint after the last late frame
    CHECK(framework_test::judge_frame_spacing(without_second, kFloor, kMin).short_gaps == 3);
    CHECK(!framework_test::judge_frame_spacing(
               full, kFloor, framework_test::completed_stalls(kMin, 2)).ok);
    CHECK(!framework_test::judge_frame_spacing(
               full, kFloor, framework_test::completed_stalls(kMin, 1)).enough);
    // Ten stalls leave two short gaps, within the allowance of two, so such a
    // run is refused rather than passed.
    const auto ten = framework_test::judge_frame_spacing(build(5, 10), kFloor, 10);
    CHECK(ten.short_gaps == ten.allowed);
    CHECK(!ten.enough);
    CHECK(!ten.ok);
    const auto ten_clean = framework_test::judge_frame_spacing(build(0, 10), kFloor, 10);
    CHECK(!ten_clean.ok);  // too few samples is never a pass
}

FRAMEWORK_TEST(a_static_editor_and_an_unchanged_subscriber_present_nothing) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);

    std::size_t start = editor.presents();
    run_main_loop_for(kSeconds);
    const auto static_presents = editor.presents() - start;

    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int ticks = 0;
    bool live = true;
    clock->subscribe([&ticks, &live](float) { ++ticks; return live; });  // never dirties
    start = editor.presents();
    root.request_repaint();
    framework_test::run_main_loop_until([&] { return editor.presents() > start; });  // the kick
    run_main_loop_for(0.1);

    start = editor.presents();
    int start_ticks = ticks;
    framework_test::run_main_loop_until([&] { return ticks - start_ticks >= kTicks; });
    const auto unchanged_presents = editor.presents() - start;
    const int ticked = ticks - start_ticks;
    // The subscriber is called once more, says it is done, and is dropped.
    live = false;
    start_ticks = ticks;
    framework_test::run_main_loop_until([&] { return ticks > start_ticks; });
    run_main_loop_for(0.1);
    start_ticks = ticks;
    start = editor.presents();
    run_main_loop_for(kSeconds);
    const int ticked_after_done = ticks - start_ticks;
    const auto presents_after_done = editor.presents() - start;
    std::printf("static %.1f s: %zu present(s); unchanged subscriber: %d tick(s), %zu "
                "present(s); after it finished: %d tick(s), %zu present(s)\n",
                kSeconds, static_presents, ticked, unchanged_presents, ticked_after_done,
                presents_after_done);
    CHECK(static_presents == 0);
    CHECK(ticked >= kTicks);  // control: it ticked
    CHECK(unchanged_presents == 0);
    CHECK(ticked_after_done == 0);
    CHECK(presents_after_done == 0);
    editor.close();
}

// An activity probe alone (a view that looks each refresh and wakes itself
// when it has something to show) keeps the editor ticking without painting.
FRAMEWORK_TEST(an_activity_probe_is_pumped_each_refresh_without_painting) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int looks = 0;
    const int id = clock->subscribe_activity([&looks](float) { ++looks; });
    const std::size_t before_kick = editor.presents();
    root.request_repaint();
    framework_test::run_main_loop_until([&] { return editor.presents() > before_kick; });
    run_main_loop_for(0.1);
    const int start = looks;
    const std::size_t presents = editor.presents();
    const framework_test::Stopwatch watch;
    framework_test::run_main_loop_until([&] { return looks - start >= kTicks; });
    const double seconds = watch.seconds();
    const int looked = looks - start;
    const auto painted = editor.presents() - presents;
    clock->unsubscribe_activity(id);
    run_main_loop_for(0.1);
    const int after = looks;
    run_main_loop_for(0.2);
    std::printf("activity probe %.2f s: %d look(s), %zu present(s); %d after it left\n",
                seconds, looked, painted, looks - after);
    // Looked each refresh, and no more often.
    CHECK(looked >= kTicks);
    CHECK(looked <= framework_test::paced_frame_limit(seconds));
    CHECK(painted == 0);
    CHECK(looks == after);
    editor.close();
}

// The case an analyser in a plug-in meets: its subscriber dirties the editor
// every tick while the format's idle timer also asks for repaints, on its own
// unaligned period. The two sources together still present at most once per
// display refresh and leave AppKit's invalidation alone.
FRAMEWORK_TEST(a_second_repaint_source_adds_no_frames_while_a_subscriber_animates) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }

    int ticks = 0;
    const int id = subscribe_dirtying(*clock, root, ticks);
    Counter* counter = &root;
    __block int timer_fires = 0;
    NSTimer* idle = [NSTimer timerWithTimeInterval:0.016
                                           repeats:YES
                                             block:^(NSTimer*) {
                                                 ++timer_fires;
                                                 counter->request_repaint();
                                             }];
    [[NSRunLoop currentRunLoop] addTimer:idle forMode:NSRunLoopCommonModes];
    const std::size_t before_kick = editor.presents();
    root.request_repaint();
    framework_test::run_main_loop_until([&] { return editor.presents() > before_kick; });
    run_main_loop_for(0.1);

    // Both sources run until each has asked for kTicks * 2 repaints.
    const int wanted = 2 * kTicks;
    const std::size_t start = editor.presents();
    const int start_ticks = ticks;
    const int start_fires = timer_fires;
    const int start_invalidations = g_invalidations;
    const int* fires = &timer_fires;  // the timer has its copy of `timer_fires` already
    const framework_test::Stopwatch watch;
    // A run-loop timer fires far slower than its period on a loaded host;
    // the deadline only ends a host that stopped, so it is long.
    framework_test::run_main_loop_until(
        [&] { return ticks - start_ticks >= wanted && *fires - start_fires >= wanted; },
        6 * framework_test::kEventDeadlineSeconds);
    const double seconds = watch.seconds();
    const auto presents = editor.presents() - start;
    const int ticked = ticks - start_ticks;
    const int fired = timer_fires - start_fires;
    const int invalidations = g_invalidations - start_invalidations;
    [idle invalidate];
    clock->unsubscribe(id);
    std::printf("%.2f s (display %.0f fps) with %d tick(s) and %d idle repaint(s): %zu "
                "present(s), %d invalidation(s)\n",
                seconds, display_fps(), ticked, fired, presents, invalidations);
    CHECK(fired >= wanted && ticked >= wanted && presents >= 1);  // control: both ran
    // Every present is a refresh's: the link ticks the subscriber before each
    // frame it composites, so the idle timer's requests added none. One more
    // allows a frame already in flight when the stretch began.
    CHECK(static_cast<int>(presents) <= ticked + 1);
    // And refreshes come no faster than the display.
    CHECK(ticked <= framework_test::paced_frame_limit(seconds));
    CHECK(static_cast<int>(presents) <= framework_test::paced_frame_limit(seconds));
    CHECK(invalidations <= 2);
    run_main_loop_for(0.1);
    editor.close();
}

// An embedding may run its event loop from inside a block on the main dispatch
// queue; the display link must still reach the editor.
FRAMEWORK_TEST(a_subscriber_ticks_while_the_loop_runs_inside_a_main_queue_block) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int counted = 0;
    const int id = subscribe_dirtying(*clock, root, counted);
    // The block owns what it reports. It reaches the test's stack objects only
    // while `live` holds: if the deadline passes before the block starts, it
    // stays queued past this case and must then do nothing.
    struct Shared {
        bool live = true;
        bool done = false;
        std::size_t presents = 0;
        int ticked = 0;
    };
    const auto shared = std::make_shared<Shared>();
    Editor* e = &editor;
    int* counted_ptr = &counted;
    Counter* counter = &root;
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!shared->live) return;
        counter->request_repaint();
        const std::size_t start = e->presents();
        const int start_ticks = *counted_ptr;
        framework_test::run_main_loop_until([&] {
            return *counted_ptr - start_ticks >= kTicks &&
                   e->presents() - start >= static_cast<std::size_t>(kTicks);
        });
        shared->presents = e->presents() - start;
        shared->ticked = *counted_ptr - start_ticks;
        shared->done = true;
    });
    framework_test::run_main_loop_until([&] { return shared->done; },
                                        2 * framework_test::kEventDeadlineSeconds);
    // Either the block ran to the end or it has not started; it may not start
    // once this case returns.
    shared->live = false;
    const bool done = shared->done;
    const int ticked = shared->ticked;
    const std::size_t presents = shared->presents;
    clock->unsubscribe(id);
    std::printf("inside a main-queue block: %d tick(s), %zu present(s)\n", ticked, presents);
    CHECK(done);
    CHECK(ticked >= kTicks && static_cast<int>(presents) >= kTicks);
    run_main_loop_for(0.1);
    editor.close();
}

class DragCounter : public Counter {
public:
    void on_mouse_event(const MouseEvent& e) override {
        if (e.phase == MousePhase::drag) ++drags;
    }
    int drags = 0;
};

// While the link runs, drag motion is held and delivered once per refresh, so
// a burst of samples between two refreshes reaches the editor once.
FRAMEWORK_TEST(drag_motion_is_delivered_once_per_refresh_while_the_link_runs) {
    DragCounter root;
    root.set_bounds({0, 0, kWidth, kHeight});
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int ticks = 0;
    const int id = subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();
    // Only the link ticks the subscriber: two ticks mean it runs.
    framework_test::run_main_loop_until([&] { return ticks >= 2; });

    [editor.view mouseDown:editor.mouse_at(NSEventTypeLeftMouseDown, 20, 50)];
    for (int i = 0; i < 10; ++i)
        [editor.view mouseDragged:editor.mouse_at(NSEventTypeLeftMouseDragged, 21 + i, 50)];
    const int delivered_at_once = root.drags;
    // The next refresh delivers the held motion; a few more deliver nothing.
    framework_test::run_main_loop_until([&] { return root.drags > delivered_at_once; });
    const int ticks_at_delivery = ticks;
    framework_test::run_main_loop_until([&] { return ticks - ticks_at_delivery >= 3; });
    const int delivered = root.drags;
    [editor.view mouseUp:editor.mouse_at(NSEventTypeLeftMouseUp, 31, 50)];
    clock->unsubscribe(id);
    std::printf("10 drag samples: %d delivered at once, %d by the next refreshes\n",
                delivered_at_once, delivered);
    CHECK(delivered_at_once == 0);
    CHECK(delivered >= 1 && delivered <= 2);
    run_main_loop_for(0.1);
    editor.close();
}

// An AU host closes an editor by taking the editor's container out of its
// window: the editor's view keeps its superview, and the editor lives until the
// container is released. Nothing it paints there is composited, so an editor
// that animates stops painting, and paints again once it is back in a window.
FRAMEWORK_TEST(an_editor_taken_out_of_its_window_with_its_container_stops_painting) {
    Counter root;
    PluginViewHost::Options options;
    options.size = {static_cast<uint32_t>(kWidth), static_cast<uint32_t>(kHeight)};
    options.use_gpu = true;
    options.background_rgb = 0x05070A;
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr && host->gpu_surface() != nullptr);
    if (!host || !host->gpu_surface()) return;
    // Never ordered in: nothing reaches the screen.
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, kWidth, kHeight)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:NO];
    window.releasedWhenClosed = NO;
    NSView* container = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, kWidth, kHeight)];
    [window.contentView addSubview:container];
    host->attach_to_parent((__bridge void*)container);
    run_main_loop_for(0.1);

    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) return;
    int ticks = 0;
    const int id = subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();
    run_main_loop_for(0.1);
    const int floor = static_cast<int>(display_fps() * kSeconds / 3);

    std::size_t start = host->presented_frame_count();
    {
        const auto t0 = std::chrono::steady_clock::now();
        while (static_cast<int>(host->presented_frame_count() - start) < floor &&
               std::chrono::steady_clock::now() - t0 < std::chrono::seconds(5))
            run_main_loop_for(0.05);
    }
    const auto animating = host->presented_frame_count() - start;

    [container removeFromSuperview];
    NSView* view = (__bridge NSView*)host->native_handle();
    CHECK(view.superview == container && view.window == nil);
    run_main_loop_for(0.1);
    start = host->presented_frame_count();
    const int ticks_out = ticks;
    run_main_loop_for(1.0);
    const auto out_of_window = host->presented_frame_count() - start;
    const int ticked_out = ticks - ticks_out;

    [window.contentView addSubview:container];
    run_main_loop_for(0.1);
    start = host->presented_frame_count();
    {
        const auto t0 = std::chrono::steady_clock::now();
        while (static_cast<int>(host->presented_frame_count() - start) < floor &&
               std::chrono::steady_clock::now() - t0 < std::chrono::seconds(5))
            run_main_loop_for(0.05);
    }
    const auto back = host->presented_frame_count() - start;
    std::printf("animating %.1f s: %zu present(s); out of the window 1 s: %zu present(s), "
                "%d tick(s); back in it %.1f s: %zu present(s)\n",
                kSeconds, animating, out_of_window, ticked_out, kSeconds, back);
    CHECK(static_cast<int>(animating) >= floor);  // control: it animates
    CHECK(out_of_window == 0);
    CHECK(ticked_out == 0);
    CHECK(static_cast<int>(back) >= floor);

    clock->unsubscribe(id);
    host->detach();
    host.reset();
    [window close];
}

// A host opened with defer_presentation presents nothing until it resumes, but
// its frame callbacks run: the clock ticks its subscribers meanwhile.
FRAMEWORK_TEST(a_deferred_editor_ticks_its_subscribers_and_presents_nothing_until_resumed) {
    Counter root;
    Editor editor;
    editor.defer_presentation = true;
    if (!editor.open(root)) return;
    run_main_loop_for(0.1);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int ticks = 0;
    const int id = subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();
    framework_test::run_main_loop_until([&] { return ticks >= kTicks; });
    std::printf("deferred: %d tick(s), %zu present(s)\n", ticks, editor.presents());
    CHECK(ticks >= kTicks);
    CHECK(editor.presents() == 0);
    CHECK(root.paints == 0);
    editor.host->resume_presentation();
    framework_test::run_main_loop_until([&] { return editor.presents() >= 2; });
    CHECK(editor.presents() >= 2);
    clock->unsubscribe(id);
    run_main_loop_for(0.1);
    editor.close();
}

// Held drag motion is delivered when the driver stops, and the editor it
// reaches may destroy the host. Neither detach nor a reparent, direct or
// through try_attach_to_parent(), may touch the host afterwards. The closed
// host's storage is quarantined until the call returns, so a read of it
// crashes.
class DestroyOnDrag : public Counter {
public:
    void on_mouse_event(const MouseEvent& e) override {
        if (e.phase == MousePhase::drag && on_drag) {
            auto run = std::move(on_drag);
            on_drag = nullptr;
            run();
        }
    }
    std::function<void()> on_drag;
};

enum class Leave { detach, reparent, try_reparent };

void destroy_host_from_held_drag(Leave leave) {
    DestroyOnDrag root;
    root.set_bounds({0, 0, kWidth, kHeight});
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int ticks = 0;
    subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();
    framework_test::run_main_loop_until([&] { return ticks >= 2; });

    [editor.view mouseDown:editor.mouse_at(NSEventTypeLeftMouseDown, 20, 50)];
    for (int i = 0; i < 3; ++i)
        [editor.view mouseDragged:editor.mouse_at(NSEventTypeLeftMouseDragged, 21 + i, 50)];
    Editor* e = &editor;
    bool quarantined = false;
    root.on_drag = [e, &quarantined] {
        void* storage = e->host.get();
        quarantine::arm();
        e->host.reset();
        quarantined = quarantine::holds(storage);
    };
    ControlledWindow* other = Editor::make_window();
    bool attached = false;
    if (leave == Leave::detach)
        editor.host->detach();
    else if (leave == Leave::reparent)
        editor.host->attach_to_parent((__bridge void*)other.contentView);
    else
        attached = editor.host->try_attach_to_parent((__bridge void*)other.contentView);
    quarantine::disarm();
    CHECK(quarantined);  // control: the host was closed and its storage held
    CHECK(!attached);    // a closed host is not attached
    CHECK(editor.host == nullptr);
    CHECK(root.frame_clock() == nullptr);
    // Frames the destroyed host had queued must find nothing to run.
    run_main_loop_for(0.1);
    [other close];
    [editor.window close];
}

FRAMEWORK_TEST(destroying_the_host_from_held_drag_motion_during_detach_is_safe) {
    destroy_host_from_held_drag(Leave::detach);
}

// The GPU's threads delete while a case holds an editor's storage. Together the
// threads here delete less than the quarantine can hold, however late this one
// runs, so its own block always finds a place.
FRAMEWORK_TEST(other_threads_may_delete_while_storage_is_held) {
    constexpr int kThreads = 3;
    constexpr int kDeletes = 20000;
    static_assert(kThreads * kDeletes < quarantine::kCapacity);
    std::atomic<int> running{kThreads};
    std::vector<std::thread> threads;
    for (int t = 0; t < kThreads; ++t)
        threads.emplace_back([&running] {
            for (int i = 0; i < kDeletes; ++i) ::operator delete(::operator new(64));
            --running;
        });
    int rounds = 0;
    int held = 0;
    do {
        ++rounds;
        quarantine::arm();
        void* block = ::operator new(64);
        ::operator delete(block);
        held += quarantine::holds(block);
        quarantine::disarm();
    } while (running.load() > 0);
    for (std::thread& thread : threads) thread.join();
    std::printf("held in %d of %d round(s)\n", held, rounds);
    CHECK(held == rounds);
}

// A view whose clock-change hook closes the editor, as a plug-in that tears
// its editor down when the editor loses or gains its clock.
class ClosingOnClockChange : public Counter {
public:
    void on_frame_clock_changed() override {
        if (!on_change) return;
        const std::function<void()> close = std::move(on_change);
        on_change = nullptr;
        close();
    }
    std::function<void()> on_change;
};

// Removing the clock on detach, or installing it again on reattach, runs the
// views' clock-change hooks. When a hook closes the editor, the host touches
// nothing of itself afterwards. The closed host's storage is quarantined
// until the call returns, so a read of it crashes.
enum class Rejoin { detach, reattach, try_reattach };

void close_editor_from_clock_hook(Rejoin rejoin) {
    const bool on_reattach = rejoin != Rejoin::detach;
    ClosingOnClockChange root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.1);
    if (on_reattach) editor.host->detach();
    bool closed = false;
    bool quarantined = false;
    root.on_change = [&] {
        void* storage = editor.host.get();
        quarantine::arm();
        editor.host.reset();
        closed = true;
        quarantined = quarantine::holds(storage);
    };
    // The test holds the view no longer: only the host keeps it alive.
    editor.view = nil;
    bool attached = false;
    if (rejoin == Rejoin::reattach)
        editor.host->attach_to_parent((__bridge void*)editor.window.contentView);
    else if (rejoin == Rejoin::try_reattach)
        attached = editor.host->try_attach_to_parent((__bridge void*)editor.window.contentView);
    else
        editor.host->detach();
    quarantine::disarm();
    CHECK(!attached);  // a closed host is not attached
    std::printf("%s: closed by the clock-change hook %d, its storage quarantined %d\n",
                on_reattach ? "reattached" : "detached", closed, quarantined);
    CHECK(closed);
    CHECK(quarantined);  // control: the host's own storage held the pattern
    CHECK(editor.host == nullptr);
    CHECK(root.frame_clock() == nullptr);
    run_main_loop_for(0.1);
    [editor.window close];
}

FRAMEWORK_TEST(a_clock_change_hook_may_close_the_editor_while_it_detaches) {
    close_editor_from_clock_hook(Rejoin::detach);
}

FRAMEWORK_TEST(a_clock_change_hook_may_close_the_editor_while_it_reattaches) {
    close_editor_from_clock_hook(Rejoin::reattach);
}

FRAMEWORK_TEST(a_clock_change_hook_may_close_the_editor_while_try_attach_reattaches) {
    close_editor_from_clock_hook(Rejoin::try_reattach);
}

FRAMEWORK_TEST(destroying_the_host_from_held_drag_motion_during_a_reparent_is_safe) {
    destroy_host_from_held_drag(Leave::reparent);
}

FRAMEWORK_TEST(destroying_the_host_from_held_drag_motion_during_try_attach_is_safe) {
    destroy_host_from_held_drag(Leave::try_reparent);
}

// A frame callback closes the editor, as one that shuts the plug-in window
// down when its data ends. The refresh that runs it touches neither the host
// nor its clock afterwards; their storage is quarantined to prove it.
void close_editor_from_frame_callback(bool activity) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.1);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    bool closed = false;
    bool quarantined = false;
    int later = 0;
    const auto close = [&] {
        void* storage = editor.host.get();
        quarantine::arm();
        editor.host.reset();
        closed = true;
        quarantined = quarantine::holds(storage);
    };
    // The test holds the view no longer: only the host keeps it alive.
    editor.view = nil;
    if (activity) {
        clock->subscribe_activity([&](float) { close(); });
        clock->subscribe_activity([&](float) { ++later; });
    } else {
        clock->subscribe([&](float) { close(); return true; });
        clock->subscribe([&](float) { ++later; return true; });
    }
    root.request_repaint();
    framework_test::run_main_loop_until([&] { return closed; });
    run_main_loop_for(0.1);
    quarantine::disarm();
    CHECK(closed);
    CHECK(quarantined);  // control: the host's own storage held the pattern
    CHECK(later == 0);
    CHECK(root.frame_clock() == nullptr);
    [editor.window close];
}

FRAMEWORK_TEST(a_frame_subscriber_may_close_the_editor) {
    close_editor_from_frame_callback(/*activity=*/false);
}

FRAMEWORK_TEST(an_activity_probe_may_close_the_editor) {
    close_editor_from_frame_callback(/*activity=*/true);
}

// Records the GPU surface size each frame is painted at.
class SizeRecorder : public Counter {
public:
    void paint(vellum::canvas::Canvas& canvas) override {
        Counter::paint(canvas);
        if (gpu == nullptr) return;
        width = gpu->width();
        height = gpu->height();
    }
    vellum::render::GpuSurface* gpu = nullptr;
    uint32_t width = 0;
    uint32_t height = 0;
};

// An editor that has presented an ordinary frame, with its display link kept
// running by an activity probe that never paints.
struct PresentingEditor {
    SizeRecorder root;
    Editor editor;
    int looks = 0;
    int probe = -1;

    bool open() {
        if (!editor.open(root)) return false;
        root.gpu = editor.host->gpu_surface();
        run_main_loop_for(0.2);
        FrameClock* clock = root.frame_clock();
        CHECK(clock != nullptr);
        if (!clock) return false;
        int* counter = &looks;
        probe = clock->subscribe_activity([counter](float) { ++*counter; });
        const std::size_t before = editor.presents();
        root.request_repaint();
        framework_test::run_main_loop_until(
            [&] { return editor.presents() > before && looks >= 2; });
        run_main_loop_for(0.1);
        CHECK(editor.presents() > before && looks >= 2);
        return editor.presents() > before && looks >= 2;
    }

    // What one change did: whether it presented or resized the GPU surface
    // before returning, and the frames the next refreshes presented.
    struct Outcome {
        bool presented_at_once = false;
        bool resized_at_once = false;
        std::size_t frames = 0;
        uint32_t painted_width = 0;
        uint32_t painted_height = 0;
    };

    template <typename Change>
    Outcome apply(Change change) {
        vellum::render::GpuSurface* gpu = editor.host->gpu_surface();
        const std::size_t before = editor.presents();
        const uint32_t width = gpu->width();
        const uint32_t height = gpu->height();
        change();
        Outcome out;
        out.presented_at_once = editor.presents() != before;
        out.resized_at_once = gpu->width() != width || gpu->height() != height;
        framework_test::run_main_loop_until([&] { return editor.presents() > before; });
        // Long enough for any further frame the change asked for.
        run_main_loop_for(0.2);
        out.frames = editor.presents() - before;
        out.painted_width = root.width;
        out.painted_height = root.height;
        return out;
    }

    void close() {
        if (FrameClock* clock = root.frame_clock(); clock && probe >= 0)
            clock->unsubscribe_activity(probe);
        editor.close();
    }
};

// A live resize of an editor that already presents does no GPU work inside
// the resize call: the next refresh reconfigures the surfaces and presents
// one frame at the new size.
FRAMEWORK_TEST(a_live_resize_is_painted_by_the_next_refresh_at_the_new_size) {
    PresentingEditor e;
    if (!e.open()) { e.close(); return; }
    vellum::render::GpuSurface* gpu = e.editor.host->gpu_surface();
    const uint32_t scale = gpu->width() / static_cast<uint32_t>(kWidth);
    const auto out = e.apply([&] { e.editor.host->set_size(300, 150); });
    std::printf("resize to 300x150 at scale %u: presented at once %d, surface resized at once "
                "%d, %zu frame(s), painted at %ux%u\n",
                scale, out.presented_at_once, out.resized_at_once, out.frames,
                out.painted_width, out.painted_height);
    CHECK(!out.presented_at_once);
    CHECK(!out.resized_at_once);
    CHECK(out.frames == 1);
    CHECK(out.painted_width == 300 * scale);
    CHECK(out.painted_height == 150 * scale);
    e.close();
}

// The same for a backing-scale change, as moving to a screen of another scale
// makes.
FRAMEWORK_TEST(a_backing_scale_change_is_painted_by_the_next_refresh_at_the_new_scale) {
    PresentingEditor e;
    if (!e.open()) { e.close(); return; }
    vellum::render::GpuSurface* gpu = e.editor.host->gpu_surface();
    const uint32_t scale = gpu->width() / static_cast<uint32_t>(kWidth);
    const uint32_t next = scale == 2 ? 1 : 2;
    ControlledWindow* window = e.editor.window;
    NSView* view = e.editor.view;
    const auto out = e.apply([&] {
        window.fakeScale = next;
        [view viewDidChangeBackingProperties];
    });
    std::printf("backing scale %u to %u: presented at once %d, surface resized at once %d, "
                "%zu frame(s), painted at %ux%u\n",
                scale, next, out.presented_at_once, out.resized_at_once, out.frames,
                out.painted_width, out.painted_height);
    CHECK(!out.presented_at_once);
    CHECK(!out.resized_at_once);
    CHECK(out.frames == 1);
    CHECK(out.painted_width == static_cast<uint32_t>(kWidth) * next);
    CHECK(out.painted_height == static_cast<uint32_t>(kHeight) * next);
    e.close();
}

// Two fake displays with different refresh intervals, and the one every
// editor window is on while a case's seam is installed.
constexpr std::uint32_t kFirstDisplay = 0x7e57'0001;
constexpr std::uint32_t kSecondDisplay = 0x7e57'0002;
std::uint32_t g_display = 0;

bool resolve_test_display(void*, std::uint32_t& display) {
    display = g_display;
    return true;
}

// Answers for the display the link was bound to, so an interval reaches the
// editor only through a bind.
bool test_display_interval(std::uint32_t display, float& nominal_dt) {
    if (display == kFirstDisplay) nominal_dt = 1.0f / 60.0f;
    else if (display == kSecondDisplay) nominal_dt = 1.0f / 120.0f;
    else return false;
    return true;
}

struct DisplaySeamScope {
    DisplaySeamScope() {
        vellum::view::detail::set_plugin_editor_display_seam(&resolve_test_display,
                                                             &test_display_interval);
    }
    ~DisplaySeamScope() {
        vellum::view::detail::set_plugin_editor_display_seam(nullptr, nullptr);
    }
};

// Moving the editor's window to another screen rebinds its frame driver's
// display link to that screen's display and takes that display's refresh
// interval. Both are read from the link's own binding.
FRAMEWORK_TEST(a_screen_change_rebinds_the_frame_driver_to_the_new_display) {
    const DisplaySeamScope seam;
    constexpr std::uint32_t kFirst = kFirstDisplay;
    constexpr std::uint32_t kSecond = kSecondDisplay;
    g_display = kFirst;
    PresentingEditor e;
    if (!e.open()) { e.close(); return; }
    std::uint32_t display = 0;
    float dt = 0.0f;
    const bool bound = vellum::view::detail::plugin_editor_frame_link_binding(
        *e.editor.host, display, dt);
    CHECK(bound && display == kFirst && dt == 1.0f / 60.0f);
    // The window is now on another display, at 120 Hz.
    g_display = kSecond;
    std::uint32_t unmoved = 0;
    float unmoved_dt = 0.0f;
    vellum::view::detail::plugin_editor_frame_link_binding(*e.editor.host, unmoved, unmoved_dt);
    [[NSNotificationCenter defaultCenter]
        postNotificationName:NSWindowDidChangeScreenNotification
                      object:e.editor.window];
    std::uint32_t moved = 0;
    float moved_dt = 0.0f;
    const bool rebound = vellum::view::detail::plugin_editor_frame_link_binding(
        *e.editor.host, moved, moved_dt);
    // The rebound link keeps driving the editor.
    const int looks = e.looks;
    framework_test::run_main_loop_until([&] { return e.looks - looks >= kTicks; });
    std::printf("display 0x%x at %.4f s; before the notification 0x%x; after it 0x%x at "
                "%.4f s, %d look(s) since\n",
                display, dt, unmoved, moved, moved_dt, e.looks - looks);
    CHECK(unmoved == kFirst);  // control: nothing rebinds without the notification
    CHECK(rebound && moved == kSecond && moved_dt == 1.0f / 120.0f);
    CHECK(e.looks - looks >= kTicks);
    e.close();
}

// A tick an old display link queued and the run loop had not yet run when the
// editor was reparented belongs to that link: the host drops it rather than
// running it against the new link. The main thread is held until the running
// link has refreshed twice, so its first refresh in that stretch has queued a
// tick that cannot run before the reparent. The intervals subscribers saw
// after the reparent are printed for diagnosis only; the check is the count
// of dropped ticks.
FRAMEWORK_TEST(a_tick_queued_by_a_stopped_link_does_not_tick_the_new_one) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) { editor.close(); return; }
    run_main_loop_for(0.2);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    std::vector<float> dts;
    View* target = &root;
    std::vector<float>* seen = &dts;
    const int id = clock->subscribe([target, seen](float dt) {
        seen->push_back(dt);
        target->request_repaint();
        return true;
    });
    root.request_repaint();
    framework_test::run_main_loop_until([&] { return dts.size() >= 3; });
    NSView* other = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, kWidth, kHeight)];
    [editor.window.contentView addSubview:other];

    using vellum::view::detail::plugin_editor_frame_link_refreshes;
    using vellum::view::detail::plugin_editor_stale_ticks_dropped;
    const std::uint64_t refreshed = plugin_editor_frame_link_refreshes(*editor.host);
    const framework_test::Stopwatch held;
    while (plugin_editor_frame_link_refreshes(*editor.host) < refreshed + 2 &&
           held.seconds() < framework_test::kEventDeadlineSeconds)
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    const bool queued = plugin_editor_frame_link_refreshes(*editor.host) >= refreshed + 2;
    const std::uint64_t dropped_before = plugin_editor_stale_ticks_dropped(*editor.host);
    const std::size_t first = dts.size();
    editor.host->attach_to_parent((__bridge void*)other);
    framework_test::run_main_loop_until([&] { return dts.size() >= first + 3; });
    clock->unsubscribe(id);
    const std::uint64_t dropped = plugin_editor_stale_ticks_dropped(*editor.host) - dropped_before;
    std::printf("after reparenting: %llu stale tick(s) dropped, %zu tick(s), dt",
                static_cast<unsigned long long>(dropped), dts.size() - first);
    for (std::size_t i = first; i < dts.size() && i < first + 3; ++i) std::printf(" %.3f", dts[i]);
    std::printf(" s\n");
    CHECK(queued);  // the link refreshed while the main thread was held
    CHECK(dropped >= 1);
    CHECK(dts.size() >= first + 3);  // the new link ticks
    run_main_loop_for(0.1);
    editor.close();
}

// A drag the refresh delivers may detach the editor. The rest of that
// refresh belongs to the stopped link: it ticks no subscriber.
FRAMEWORK_TEST(a_refresh_whose_drag_detaches_the_editor_ticks_nothing_after_it) {
    DestroyOnDrag root;
    root.set_bounds({0, 0, kWidth, kHeight});
    Editor editor;
    if (!editor.open(root)) { editor.close(); return; }
    run_main_loop_for(0.2);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int ticks = 0;
    subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();
    // Only the link ticks the subscriber: two ticks mean it runs.
    framework_test::run_main_loop_until([&] { return ticks >= 2; });
    int ticks_at_detach = -1;
    Editor* e = &editor;
    root.on_drag = [e, &ticks, &ticks_at_detach] {
        e->host->detach();
        ticks_at_detach = ticks;
    };
    [editor.view mouseDown:editor.mouse_at(NSEventTypeLeftMouseDown, 20, 50)];
    [editor.view mouseDragged:editor.mouse_at(NSEventTypeLeftMouseDragged, 21, 50)];
    // The next refresh delivers the held drag, which detaches the editor.
    framework_test::run_main_loop_until([&] { return ticks_at_detach >= 0; });
    run_main_loop_for(0.2);
    std::printf("detached by a refresh's drag: %d tick(s) after it\n",
                ticks_at_detach >= 0 ? ticks - ticks_at_detach : -1);
    CHECK(ticks_at_detach >= 0);
    CHECK(ticks == ticks_at_detach);
    editor.close();
}

FRAMEWORK_TEST(the_frame_clock_is_cleared_on_detach_and_restored_on_attach) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.1);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    int ticks = 0;
    if (clock) subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();
    run_main_loop_for(0.1);

    editor.host->detach();
    CHECK(root.frame_clock() == nullptr);
    const int ticks_at_detach = ticks;
    run_main_loop_for(0.2);
    std::printf("detached: %d tick(s) after detach\n", ticks - ticks_at_detach);
    CHECK(ticks == ticks_at_detach);  // a detached editor is not ticked

    editor.host->attach_to_parent((__bridge void*)editor.window.contentView);
    CHECK(root.frame_clock() == clock);
    editor.host.reset();
    CHECK(root.frame_clock() == nullptr);  // and cleared when the host goes
    [editor.window close];
}

} // namespace

int main(int argc, char** argv) {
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
        return framework_test::run_all(argc, argv);
    }
}
