// The functions of the private C++ runtime archive, called the way GCC's
// headers call them. The test itself links that archive.
#include <charconv>
#include <format>
#include <iostream>
#include <stdexcept>
#include <string>

std::string vellum_test_throw(std::string text);
// <format> declares it like this; <charconv> offers it only from C++23 on.
std::to_chars_result float128_to_chars(char*, char*, _Float128) noexcept
    __asm__("_ZSt8to_charsPcS_DF128_");

namespace {
// Printed before main(), which needs the streams that ios_init.cpp sets up.
struct Early {
    Early() { std::cout << "streams ready\n"; }
} early;

template <typename String>
String letters(std::size_t length) {
    String text;
    for (std::size_t i = 0; i < length; ++i) text += static_cast<typename String::value_type>('a' + i % 26);
    return text;
}

// Every way to replace a part of a string by another part of itself.
template <typename String>
bool replaces_within_itself(std::size_t length, std::size_t room) {
    const auto start = letters<String>(length);
    for (std::size_t at = 0; at <= length; ++at)
        for (std::size_t old_length = 0; at + old_length <= length; ++old_length)
            for (std::size_t from = 0; from <= length; ++from)
                for (std::size_t count = 0; from + count <= length; ++count) {
                    String text = start;
                    text.reserve(room);
                    text.replace(at, old_length, text.data() + from, count);
                    const String want = start.substr(0, at) + start.substr(from, count) + start.substr(at + old_length);
                    if (text != want) {
                        std::cerr << "replace(" << at << ", " << old_length << ", +" << from << ", " << count << ") of " << length
                                  << " characters is wrong\n";
                        return false;
                    }
                }
    return true;
}
}  // namespace

int main() {
    for (std::size_t length = 0; length <= 12; ++length)
        if (!replaces_within_itself<std::string>(length, 64) || !replaces_within_itself<std::wstring>(length, 64)) return 1;
    if (std::format("{:.3f} {}", 1.5, 0.1) != "1.500 0.1") return 2;
    char out[64];
    const auto end = float128_to_chars(out, out + sizeof out, static_cast<_Float128>(0.5)).ptr;
    if (std::string(out, end) != "0.5") return 3;
    // Strings and exceptions cross from a library with its own copy of the archive.
    if (vellum_test_throw("ab") != "abab") return 5;
    try {
        vellum_test_throw("abc");
        return 6;
    } catch (const std::runtime_error& error) {
        if (std::string(error.what()) != "abcabc") return 7;
    }
    std::cout << "ok\n";
    return std::cout.good() ? 0 : 4;
}
