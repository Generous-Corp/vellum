#include <cstdint>
#include <cstdio>
#include <exception>
extern std::uintptr_t own_text, own_calls_text;
void own_string(); void own_c_string(); void own_calls_string(); void own_calls_c_string();
extern "C" __declspec(dllexport) int check_exceptions() {
    int lost = 0;
    const auto one = [&](const char* what, void (*thrower)(), const std::uintptr_t& text) {
        std::printf("PROBE %s: ", what); std::fflush(stdout);
        try { thrower(); } catch (const std::exception& error) {
            const bool kept = reinterpret_cast<std::uintptr_t>(error.what()) != text;
            std::printf("%s\n", kept ? "message kept" : "MESSAGE LOST (points at freed text)");
            lost += kept ? 0 : 1;
        }
        std::fflush(stdout);
    };
    one("default flags, std::string", own_string, own_text);
    one("default flags, const char*", own_c_string, own_text);
    one("no inlining, std::string", own_calls_string, own_calls_text);
    one("no inlining, const char*", own_calls_c_string, own_calls_text);
    return lost;
}
