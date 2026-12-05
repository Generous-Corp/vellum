#pragma once

// Frame-timing bounds (how far apart paints land, the longest gap between
// presents) hold for a process the scheduler treats as an app: un-niced, at
// default QoS or above. A niced or utility-QoS process, which is how a
// background build lease runs a test, is scheduled behind other work, and its
// measurements show the scheduler rather than the host. A test checks a
// timing bound only when frame_timing_bound_applies() says so; otherwise that
// one bound is reported as skipped, with the reason, and every other check in
// the case still runs. The case itself is not skipped: a GPU-lane test must
// not exit 77, which that lane treats as a failure.

#include <pthread/qos.h>
#include <sys/resource.h>

#include <cerrno>
#include <cstdio>
#include <string>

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

// The scheduling the process started with: its nice value and its main
// thread's QoS. It is captured before main() runs, so a test that raises its
// main thread's QoS later (as these tests do) cannot change what was seen.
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

// Empty when frame-timing bounds can be judged here; otherwise why not.
inline std::string frame_timing_skip_reason() {
    const int nice = startup_environment().nice;
    const qos_class_t qos = startup_environment().qos;
    if (nice <= 0 && qos != QOS_CLASS_UTILITY && qos != QOS_CLASS_BACKGROUND) return {};
    return "frame-timing bounds need an un-niced, default-QoS process; nice=" +
           std::to_string(nice) + " qos=" + qos_class_name(qos);
}

// True when timing bounds can be judged here. Otherwise prints
// "SKIP timing bound: <what>: <why>" and returns false.
inline bool frame_timing_bound_applies(const char* what) {
    const std::string reason = frame_timing_skip_reason();
    if (reason.empty()) return true;
    std::printf("SKIP timing bound: %s: %s\n", what, reason.c_str());
    return false;
}

// Printed once per run, so a log shows what the timing checks ran under.
inline void print_frame_timing_environment() {
    std::printf("frame-timing environment: nice=%d qos=%s\n", startup_environment().nice,
                qos_class_name(startup_environment().qos));
}

} // namespace framework_test
