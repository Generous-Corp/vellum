#include <cstdint>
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
