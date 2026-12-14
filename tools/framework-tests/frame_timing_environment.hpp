#pragma once

// Frame-timing checks that hold on a loaded machine.
//
// A plug-in editor's frames are paced by the display, and its tests check two
// kinds of bound. An upper bound ("at most one frame per refresh") is checked
// against the time that actually passed, measured around the counters, never
// against the nominal length of the window: a loaded machine runs a window
// long, and a window that ran long legitimately holds more paced frames. A
// lower bound ("it keeps ticking") waits for a number of events with a
// deadline many times longer than they need on any machine, so a slow machine
// takes longer to pass and a host that stopped fails at the deadline.
//
// The scheduling the process started with (its nice value and its main
// thread's QoS) is printed once per run, so a log shows what the checks ran
// under. It is captured before main() runs, so a test that raises its main
// thread's QoS later cannot change what was seen.

#import <AppKit/AppKit.h>
#include <CoreVideo/CoreVideo.h>
#include <pthread/qos.h>
#include <sys/resource.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdio>

namespace framework_test {

inline const char* qos_class_name(qos_class_t qos) {
    switch (qos) {
    case QOS_CLASS_USER_INTERACTIVE: return "user-interactive";
    case QOS_CLASS_USER_INITIATED: return "user-initiated";
    case QOS_CLASS_DEFAULT: return "default";
    case QOS_CLASS_UTILITY: return "utility";
    case QOS_CLASS_BACKGROUND: return "background";
    default: return "unspecified";
    }
}

struct FrameTimingEnvironment {
    int nice = 0;
    qos_class_t qos = QOS_CLASS_UNSPECIFIED;
};

inline FrameTimingEnvironment& startup_environment_slot() {
    static FrameTimingEnvironment environment;
    return environment;
}

// Runs before main(), on the main thread.
[[gnu::constructor]] static void capture_frame_timing_environment() {
    FrameTimingEnvironment& environment = startup_environment_slot();
    errno = 0;
    const int nice = getpriority(PRIO_PROCESS, 0);
    environment.nice = errno == 0 ? nice : 0;
    environment.qos = qos_class_self();
}

inline const FrameTimingEnvironment& startup_environment() {
    return startup_environment_slot();
}

// The shortest refresh interval any active display offers, by AppKit's count
// and by CoreVideo's (a virtual display's link can run faster than its screen
// reports). A host paces by one of these displays, so its refresh is never
// shorter. 60 Hz when nothing reports a rate.
inline double shortest_refresh_seconds() {
    double shortest = 1.0 / 60.0;
    bool found = false;
    const auto consider = [&](double seconds) {
        if (!(seconds > 0.0)) return;
        shortest = found ? std::min(shortest, seconds) : seconds;
        found = true;
    };
    for (NSScreen* screen in [NSScreen screens])
        if (screen.maximumFramesPerSecond > 0)
            consider(1.0 / static_cast<double>(screen.maximumFramesPerSecond));
    CGDirectDisplayID displays[16];
    uint32_t count = 0;
    if (CGGetActiveDisplayList(16, displays, &count) == kCGErrorSuccess) {
        for (uint32_t i = 0; i < count; ++i) {
            CVDisplayLinkRef link = nullptr;
            if (CVDisplayLinkCreateWithCGDisplay(displays[i], &link) != kCVReturnSuccess) continue;
            const CVTime period = CVDisplayLinkGetNominalOutputVideoRefreshPeriod(link);
            if (!(period.flags & kCVTimeIsIndefinite) && period.timeScale > 0)
                consider(static_cast<double>(period.timeValue) / period.timeScale);
            CVDisplayLinkRelease(link);
        }
    }
    return shortest;
}

// The most frames a host that starts frames at least a refresh apart can
// start in `elapsed_seconds`: one at the start, then one per refresh. The
// refresh counts at 90% so the host's own rounding, and the gap between its
// clock reads and the test's, cannot trip it.
inline int paced_frame_limit(double elapsed_seconds) {
    return 1 + static_cast<int>(elapsed_seconds / (0.9 * shortest_refresh_seconds()));
}

// Wall time since construction, for measuring what a window really lasted.
struct Stopwatch {
    std::chrono::steady_clock::time_point started = std::chrono::steady_clock::now();
    double seconds() const {
        return std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    }
};

// How long a lower bound waits for its events before calling the host
// stopped. Each event takes a refresh or so; this is hundreds of refreshes.
constexpr double kEventDeadlineSeconds = 5.0;

// Runs the main run loop, 5 ms passes, until `done()` or `deadline_seconds`
// have passed. Returns whether `done()` held.
template <class Done>
bool run_main_loop_until(Done done, double deadline_seconds = kEventDeadlineSeconds) {
    const Stopwatch watch;
    while (!done()) {
        if (watch.seconds() >= deadline_seconds) return done();
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
    }
    return true;
}

// For a check that is judged only when the process is scheduled as an app:
// true when the process started un-niced at default QoS or above. Otherwise
// prints "SKIP timing bound: <what>: <why>" and returns false; the case still
// runs its other checks.
inline bool frame_timing_bound_applies(const char* what) {
    const FrameTimingEnvironment& environment = startup_environment();
    if (environment.nice <= 0 && environment.qos != QOS_CLASS_UTILITY &&
        environment.qos != QOS_CLASS_BACKGROUND)
        return true;
    std::printf("SKIP timing bound: %s: frame-timing bounds need an un-niced, default-QoS "
                "process; nice=%d qos=%s\n",
                what, environment.nice, qos_class_name(environment.qos));
    return false;
}

// Printed once per run, so a log shows what the timing checks ran under.
inline void print_frame_timing_environment() {
    std::printf("frame-timing environment: nice=%d qos=%s shortest refresh %.2f ms\n",
                startup_environment().nice, qos_class_name(startup_environment().qos),
                1000.0 * shortest_refresh_seconds());
}

} // namespace framework_test
