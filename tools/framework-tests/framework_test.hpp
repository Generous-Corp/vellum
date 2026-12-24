// A minimal test runner for the framework tests: each FRAMEWORK_TEST registers
// a case, CHECK records a failure with its location and keeps going, and
// run_all() prints one line per case and returns nonzero if any case failed.
// A case that cannot run here calls skip_case() and returns; it is reported as
// skipped by name, and when nothing failed the run returns 77, which ctest
// reports as skipped for a test with SKIP_RETURN_CODE 77.
#pragma once

#include <cstdio>
#include <exception>
#include <functional>
#include <string>
#include <vector>

#ifdef VELLUM_PROBE_CRASH
void probe_install_crash_handler();
#endif

namespace framework_test {

struct Case {
    const char* name;
    std::function<void()> body;
};

inline std::vector<Case>& cases() {
    static std::vector<Case> registry;
    return registry;
}

inline int& failures_in_case() {
    static int count = 0;
    return count;
}

inline std::string& skip_reason_in_case() {
    static std::string reason;
    return reason;
}

// Marks the running case as skipped, for `reason`. The case returns after.
inline void skip_case(const std::string& reason) {
    skip_reason_in_case() = reason.empty() ? "skipped" : reason;
}

struct Registrar {
    Registrar(const char* name, std::function<void()> body) { cases().push_back({name, std::move(body)}); }
};

inline void record_failure(const char* expression, const char* file, int line) {
    ++failures_in_case();
    std::fprintf(stderr, "  %s:%d: CHECK(%s) failed\n", file, line, expression);
}

// The comma-separated names in `list`.
inline std::vector<std::string> split_case_names(const char* list) {
    std::vector<std::string> names;
    std::string current;
    for (const char* c = list; *c; ++c) {
        if (*c == ',') {
            if (!current.empty()) names.push_back(current);
            current.clear();
        } else {
            current += *c;
        }
    }
    if (!current.empty()) names.push_back(current);
    return names;
}

// Runs the cases `selected` accepts.
template <typename Selected>
int run_selected(Selected selected) {
#ifdef VELLUM_PROBE_CRASH
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    std::setvbuf(stderr, nullptr, _IONBF, 0);
    probe_install_crash_handler();
#endif
    int failed = 0;
    int skipped = 0;
    int ran = 0;
    for (const auto& test : cases()) {
        if (!selected(std::string(test.name))) continue;
        ++ran;
        failures_in_case() = 0;
        skip_reason_in_case().clear();
        try {
            test.body();
        } catch (const std::exception& error) {
            ++failures_in_case();
            std::fprintf(stderr, "  unexpected exception: %s\n", error.what());
        } catch (...) {
            ++failures_in_case();
            std::fprintf(stderr, "  unexpected non-standard exception\n");
        }
        const bool passed = failures_in_case() == 0;
        if (passed && !skip_reason_in_case().empty()) {
            std::printf("SKIP %s: %s\n", test.name, skip_reason_in_case().c_str());
            ++skipped;
            continue;
        }
        std::printf("%s %s\n", passed ? "PASS" : "FAIL", test.name);
        if (!passed)
            ++failed;
    }
    std::printf("%d cases, %d failed, %d skipped\n", ran, failed, skipped);
    if (ran == 0 || failed != 0) return 1;
    return skipped != 0 ? 77 : 0;
}

inline int run_all() {
    return run_selected([](const std::string&) { return true; });
}

// As run_all(), with an optional selection, so one binary can back several
// ctest entries: `--cases a,b` runs only those cases and `--except a,b` runs
// every other. A name that matches no case fails the run.
inline int run_all(int argc, char** argv) {
    // Only no arguments at all runs every case; a lone or malformed selection
    // is an error, never a silent full run.
    if (argc == 1) return run_all();
    const std::string mode = argv[1];
    if (argc != 3 || (mode != "--cases" && mode != "--except")) {
        std::printf("usage: [--cases|--except] name,name\n");
        return 1;
    }
    const auto names = split_case_names(argv[2]);
    // An empty or delimiter-only list names nothing; with --except it would
    // otherwise run every case as if the selection were not there.
    if (names.empty()) {
        std::printf("%s needs at least one case name\n", mode.c_str());
        return 1;
    }
    for (const auto& name : names) {
        bool known = false;
        for (const auto& test : cases()) known = known || name == test.name;
        if (!known) {
            std::printf("no case named %s\n", name.c_str());
            return 1;
        }
    }
    const bool only = mode == "--cases";
    return run_selected([&](const std::string& name) {
        bool listed = false;
        for (const auto& n : names) listed = listed || n == name;
        return listed == only;
    });
}

} // namespace framework_test

#define FRAMEWORK_TEST(name)                                                   \
    static void name();                                                        \
    static const ::framework_test::Registrar name##_registrar{#name, &name};   \
    static void name()

#define CHECK(expression)                                                      \
    do {                                                                       \
        if (!(expression))                                                     \
            ::framework_test::record_failure(#expression, __FILE__, __LINE__); \
    } while (false)
