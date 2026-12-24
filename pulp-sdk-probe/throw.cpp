#include <cstdint>
#include <stdexcept>
#include <string>
#define JOIN2(a, b) a##_##b
#define JOIN(a, b) JOIN2(a, b)

std::uintptr_t JOIN(NAME, text) = 0;

void JOIN(NAME, string)() {
    const std::string text(80, 'v');
    JOIN(NAME, text) = reinterpret_cast<std::uintptr_t>(text.c_str());
    throw std::runtime_error(text);
}
void JOIN(NAME, c_string)() {
    const std::string text(80, 'v');
    JOIN(NAME, text) = reinterpret_cast<std::uintptr_t>(text.c_str());
    throw std::runtime_error(text.c_str());
}
