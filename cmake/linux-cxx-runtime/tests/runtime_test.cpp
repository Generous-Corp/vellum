// The functions of the private C++ runtime archive, called the way GCC's
// headers call them. The test itself links that archive.
#include <charconv>
#include <cstdlib>
#include <dlfcn.h>
#include <format>
#include <iostream>
#include <stdexcept>
#include <string>

std::string vellum_test_throw(std::string text);
// <format> declares it like this; <charconv> offers it only from C++23 on.
std::to_chars_result float128_to_chars(char*, char*, _Float128) noexcept
    __asm__("_ZSt8to_charsPcS_DF128_");
std::to_chars_result float128_to_chars(char*, char*, _Float128, std::chars_format) noexcept
    __asm__("_ZSt8to_charsPcS_DF128_St12chars_format");
std::to_chars_result float128_to_chars(char*, char*, _Float128, std::chars_format, int) noexcept
    __asm__("_ZSt8to_charsPcS_DF128_St12chars_formati");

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

// Every way to replace a part of a string by another part of itself, which may
// include its terminating zero.
template <typename String>
bool replaces_within_itself(std::size_t length, std::size_t room) {
    const auto start = letters<String>(length);
    String with_zero = start;
    with_zero += typename String::value_type();
    for (std::size_t at = 0; at <= length; ++at)
        for (std::size_t old_length = 0; at + old_length <= length; ++old_length)
            for (std::size_t from = 0; from <= length; ++from)
                for (std::size_t count = 0; from + count <= length + 1; ++count) {
                    String text = start;
                    text.reserve(room);
                    text.replace(at, old_length, text.data() + from, count);
                    const String want = start.substr(0, at) + with_zero.substr(from, count) + start.substr(at + old_length);
                    if (text != want) {
                        std::cerr << "replace(" << at << ", " << old_length << ", +" << from << ", " << count << ") of " << length
                                  << " characters is wrong\n";
                        return false;
                    }
                }
    return true;
}

// A third needs every digit of a _Float128. The C++ library's own function
// prints them all, so with one they must be there. Without one, as on Ubuntu
// 22.04, they are those of a long double.
bool prints_float128() {
    const _Float128 third = static_cast<_Float128>(1) / 3;
    const bool all = dlvsym(RTLD_DEFAULT, "_ZSt8to_charsPcS_DF128_", "GLIBCXX_3.4.31") != nullptr;
    std::cout << (all ? "the C++ library prints _Float128\n" : "no _Float128 in the C++ library\n");
    char text[3][128];
    const std::to_chars_result ends[] = {
        float128_to_chars(text[0], text[0] + 127, third),
        float128_to_chars(text[1], text[1] + 127, third, std::chars_format::scientific),
        float128_to_chars(text[2], text[2] + 127, third, std::chars_format::fixed, 40)};
    for (int i = 0; i < 3; ++i) {
        if (ends[i].ec != std::errc()) return false;
        *ends[i].ptr = '\0';
        const _Float128 read = strtof128(text[i], nullptr);
        std::cout << text[i] << '\n';
        if (static_cast<long double>(read) != static_cast<long double>(third) || (all && read != third)) return false;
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
    if (std::string(out, end) != "0.5" || !prints_float128()) return 3;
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
