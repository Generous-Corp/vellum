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

inline int run_all() {
    int failed = 0;
    int skipped = 0;
    for (const auto& test : cases()) {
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
    std::printf("%zu cases, %d failed, %d skipped\n", cases().size(), failed, skipped);
    if (cases().empty() || failed != 0) return 1;
    return skipped != 0 ? 77 : 0;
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
