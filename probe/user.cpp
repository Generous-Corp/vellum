#include <cstdint>
#include <stdexcept>
#include <string>
std::uintptr_t source = 0;
void user_throw() {
    std::string text(80, 'v');
    source = reinterpret_cast<std::uintptr_t>(text.c_str());
    throw std::runtime_error(text);
}
