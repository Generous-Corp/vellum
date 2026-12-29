// _M_replace_cold of std::string and std::wstring (GLIBCXX_3.4.31): GCC 13 moved
// the rare case of replace() out of line, where the new text is part of the
// string that changes. GCC 12's library has no such function.
//
// GCC's headers call it only when `text` points into the string itself, so its
// addresses can be compared with the string's. The capacity is already checked.
// `at` is the first replaced character, and `tail` characters follow the
// replaced ones. The caller sets the new length. Written from that description;
// not copied from GCC's library sources.
#include <algorithm>
#include <cstddef>
#include <cstring>

#define VELLUM_HIDDEN __attribute__((visibility("hidden")))

extern "C" {
void vellum_string_replace_cold(void*, char* at, std::size_t old_length, const char* text, std::size_t new_length,
                                std::size_t tail) noexcept
    __asm__("_ZNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEE15_M_replace_coldEPcmPKcmm");
void vellum_wstring_replace_cold(void*, wchar_t* at, std::size_t old_length, const wchar_t* text,
                                 std::size_t new_length, std::size_t tail) noexcept
    __asm__("_ZNSt7__cxx1112basic_stringIwSt11char_traitsIwESaIwEE15_M_replace_coldEPwmPKwmm");

// The lengths are in bytes for std::string, whose characters are bytes.
VELLUM_HIDDEN void vellum_string_replace_cold(void*, char* at, std::size_t old_length, const char* text,
                                              std::size_t new_length, std::size_t tail) noexcept {
    // Text that shrinks or keeps its length is copied before the tail moves over it.
    if (new_length != 0 && new_length <= old_length) std::memmove(at, text, new_length);
    if (tail != 0 && new_length != old_length) std::memmove(at + new_length, at + old_length, tail);
    if (new_length <= old_length) return;

    // The text up to the end of the replaced characters is still in place. The
    // rest of it moved with the tail.
    const char* const old_end = at + old_length;
    const std::size_t in_place = text < old_end ? std::min<std::size_t>(old_end - text, new_length) : 0;
    std::memmove(at, text, in_place);
    std::memmove(at + in_place, text + in_place + (new_length - old_length), new_length - in_place);
}

VELLUM_HIDDEN void vellum_wstring_replace_cold(void* self, wchar_t* at, std::size_t old_length, const wchar_t* text,
                                               std::size_t new_length, std::size_t tail) noexcept {
    vellum_string_replace_cold(self, reinterpret_cast<char*>(at), old_length * sizeof(wchar_t),
                               reinterpret_cast<const char*>(text), new_length * sizeof(wchar_t),
                               tail * sizeof(wchar_t));
}
}
