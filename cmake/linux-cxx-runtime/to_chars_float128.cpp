// std::to_chars for _Float128 (GLIBCXX_3.4.31). std::format names these three
// functions whatever it prints; nothing in Vellum prints a _Float128. A program
// that does gets the digits of a long double, the widest type GCC 12's library
// can print.
#include <charconv>

#define VELLUM_HIDDEN __attribute__((visibility("hidden")))

using std::chars_format;
using std::to_chars_result;

VELLUM_HIDDEN to_chars_result vellum_to_chars(char*, char*, _Float128) noexcept
    __asm__("_ZSt8to_charsPcS_DF128_");
VELLUM_HIDDEN to_chars_result vellum_to_chars(char*, char*, _Float128, chars_format) noexcept
    __asm__("_ZSt8to_charsPcS_DF128_St12chars_format");
VELLUM_HIDDEN to_chars_result vellum_to_chars(char*, char*, _Float128, chars_format, int) noexcept
    __asm__("_ZSt8to_charsPcS_DF128_St12chars_formati");

to_chars_result vellum_to_chars(char* first, char* last, _Float128 value) noexcept {
    return std::to_chars(first, last, static_cast<long double>(value));
}
to_chars_result vellum_to_chars(char* first, char* last, _Float128 value, chars_format format) noexcept {
    return std::to_chars(first, last, static_cast<long double>(value), format);
}
to_chars_result vellum_to_chars(char* first, char* last, _Float128 value, chars_format format,
                                int precision) noexcept {
    return std::to_chars(first, last, static_cast<long double>(value), format, precision);
}
