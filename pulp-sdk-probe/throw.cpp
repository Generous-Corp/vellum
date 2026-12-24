#include <cstdint>
#include <ios>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <variant>
#include <vector>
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
void JOIN(NAME, optional)() { volatile bool set = false; std::optional<int> v; if (set) v = 1; (void)v.value(); }
void JOIN(NAME, variant)() { std::variant<int, std::string> v = 1; (void)std::get<std::string>(v); }
void JOIN(NAME, system)() { throw std::system_error(std::make_error_code(std::errc::io_error), std::string(80, 'v')); }
void JOIN(NAME, array)() { volatile std::size_t n = static_cast<std::size_t>(-1) / 2; std::vector<double> v; v.reserve(4); auto* p = std::allocator<double>().allocate(n); (void)p; }
void JOIN(NAME, stream)() { std::ostringstream s; s.exceptions(std::ios_base::badbit); s.setstate(std::ios_base::badbit); }
