#include <cstdint>
#include <cstdio>
#include <exception>
#define DECLARE(n) void own_##n(); void own_calls_##n();
extern std::uintptr_t own_text, own_calls_text;
DECLARE(string)
DECLARE(c_string)
DECLARE(optional)
DECLARE(variant)
DECLARE(system)
DECLARE(array)
DECLARE(stream)
extern "C" __declspec(dllexport) int check_exceptions(int which) {
    struct Case { const char* what; void (*thrower)(); const std::uintptr_t* text; };
    static const Case cases[] = {
        {"string, default flags", own_string, &own_text},
        {"string, no inlining", own_calls_string, &own_calls_text},
        {"c_string, default flags", own_c_string, &own_text},
        {"c_string, no inlining", own_calls_c_string, &own_calls_text},
        {"optional, default flags", own_optional, nullptr},
        {"optional, no inlining", own_calls_optional, nullptr},
        {"variant, default flags", own_variant, nullptr},
        {"variant, no inlining", own_calls_variant, nullptr},
        {"system, default flags", own_system, nullptr},
        {"system, no inlining", own_calls_system, nullptr},
        {"array, default flags", own_array, nullptr},
        {"array, no inlining", own_calls_array, nullptr},
        {"stream, default flags", own_stream, nullptr},
        {"stream, no inlining", own_calls_stream, nullptr},
    };
    if (which >= static_cast<int>(sizeof(cases) / sizeof(cases[0]))) return 99;
    const auto& one = cases[which];
    std::printf("PROBE   %s: ", one.what); std::fflush(stdout);
    try { one.thrower(); } catch (const std::exception& error) {
        const bool lost = one.text && reinterpret_cast<std::uintptr_t>(error.what()) == *one.text;
        std::printf("%s\n", lost ? "MESSAGE LOST (points at freed text)" : one.text ? "message kept" : "caught");
        std::fflush(stdout);
        return lost ? 3 : 0;
    }
    std::printf("NOTHING THROWN\n");
    return 4;
}
