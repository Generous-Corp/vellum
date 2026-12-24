#include <cstdint>
#include <cstdio>
#include <exception>
#include <ios>
#include <system_error>

extern std::uintptr_t thrown_text;
void throw_string();
void throw_c_string();
void throw_stream_failure();
void fail_stream();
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

bool keeps_code(const char* what, void (*thrower)(), const std::error_code& code) {
    try {
        thrower();
    } catch (const std::ios_base::failure& error) {
        std::printf("%s: %s (%d)\n", what, error.what(), error.code().value());
        return error.code() == code;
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
    // First, because the archives' stream functions end the process.
    if (!string || !c_string) {
        return 3;
    }
    const bool failure = keeps_code("ios_base::failure", throw_stream_failure,
                                    std::make_error_code(std::errc::io_error));
    const bool stream = keeps_code("failed stream", fail_stream,
                                   std::make_error_code(std::io_errc::stream));
    return failure && stream ? 0 : 4;
}
