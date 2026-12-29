// std::to_chars for _Float128 (GLIBCXX_3.4.31). std::format names these three
// functions whatever it prints; nothing in Vellum prints a _Float128. A program
// that does gets the C++ library's own function wherever there is one, because
// this copy stands in front of it. On Ubuntu 22.04 there is none, and it gets
// the digits of a long double, the widest type GCC 12's library can print.
#include <charconv>
#include <dlfcn.h>

#define VELLUM_HIDDEN __attribute__((visibility("hidden")))

using std::chars_format;
using std::to_chars_result;

VELLUM_HIDDEN to_chars_result vellum_to_chars(char*, char*, _Float128) noexcept
    __asm__("_ZSt8to_charsPcS_DF128_");
VELLUM_HIDDEN to_chars_result vellum_to_chars(char*, char*, _Float128, chars_format) noexcept
    __asm__("_ZSt8to_charsPcS_DF128_St12chars_format");
VELLUM_HIDDEN to_chars_result vellum_to_chars(char*, char*, _Float128, chars_format, int) noexcept
    __asm__("_ZSt8to_charsPcS_DF128_St12chars_formati");

namespace {
// By version, so that no other library's copy of this file answers.
template <typename Function>
Function* library_function(const char* name) noexcept {
    return reinterpret_cast<Function*>(dlvsym(RTLD_DEFAULT, name, "GLIBCXX_3.4.31"));
}
}  // namespace

to_chars_result vellum_to_chars(char* first, char* last, _Float128 value) noexcept {
    static const auto library =
        library_function<to_chars_result(char*, char*, _Float128) noexcept>("_ZSt8to_charsPcS_DF128_");
    if (library) return library(first, last, value);
    return std::to_chars(first, last, static_cast<long double>(value));
}
to_chars_result vellum_to_chars(char* first, char* last, _Float128 value, chars_format format) noexcept {
    static const auto library = library_function<to_chars_result(char*, char*, _Float128, chars_format) noexcept>(
        "_ZSt8to_charsPcS_DF128_St12chars_format");
    if (library) return library(first, last, value, format);
    return std::to_chars(first, last, static_cast<long double>(value), format);
}
to_chars_result vellum_to_chars(char* first, char* last, _Float128 value, chars_format format,
                                int precision) noexcept {
    static const auto library =
        library_function<to_chars_result(char*, char*, _Float128, chars_format, int) noexcept>(
            "_ZSt8to_charsPcS_DF128_St12chars_formati");
    if (library) return library(first, last, value, format, precision);
    return std::to_chars(first, last, static_cast<long double>(value), format, precision);
}
