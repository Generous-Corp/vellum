#include <cstdint>
#include <sstream>
#include <stdexcept>
#include <string>

// Where the thrown text was, for comparison with where the message is.
std::uintptr_t thrown_text = 0;

void throw_string() {
    const std::string text(80, 'v');
    thrown_text = reinterpret_cast<std::uintptr_t>(text.c_str());
    throw std::runtime_error(text);
}

void throw_c_string() {
    const std::string text(80, 'v');
    thrown_text = reinterpret_cast<std::uintptr_t>(text.c_str());
    throw std::runtime_error(text.c_str());
}

void throw_stream_failure() {
    throw std::ios_base::failure("text", std::make_error_code(std::errc::io_error));
}

void fail_stream() {
    std::ostringstream stream;
    stream.exceptions(std::ios_base::badbit);
    stream.setstate(std::ios_base::badbit);
}
