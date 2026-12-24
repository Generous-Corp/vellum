#include <cstdint>
#include <cstdio>
#include <exception>

extern std::uintptr_t thrown_text;
void throw_string();
void throw_c_string();
bool use_dawn();

namespace {
// Compares addresses only: the text itself may already be freed.
bool keeps_message(const char* what, void (*thrower)()) {
    try {
        thrower();
    } catch (const std::exception& error) {
        const bool kept = reinterpret_cast<std::uintptr_t>(error.what()) != thrown_text;
        std::printf("%s: %s\n", what, kept ? "owns its message" : "points at the caller's text");
        return kept;
    }
    return false;
}
} // namespace

int main() {
    if (!use_dawn()) {
        std::puts("Dawn did not register");
        return 1;
    }
    const bool string = keeps_message("std::string", throw_string);
    const bool c_string = keeps_message("const char*", throw_c_string);
    return string && c_string ? 0 : 3;
}
