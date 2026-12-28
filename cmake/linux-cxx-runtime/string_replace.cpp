// std::string::_M_replace_cold (GLIBCXX_3.4.31): GCC 13 moved the rare case of
// std::string::replace out of line, where the new text is part of the string
// that changes. GCC 12's library has no such function.
//
// The capacity is already checked. `at` is the first replaced character, `text`
// may point anywhere into the string, and `tail` characters follow the
// replaced ones. The caller sets the new length.
#include <cstddef>
#include <cstring>

extern "C" void vellum_string_replace_cold(void* self, char* at, std::size_t old_length, const char* text,
                                           std::size_t new_length, std::size_t tail) noexcept
    __asm__("_ZNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEE15_M_replace_coldEPcmPKcmm");

extern "C" __attribute__((visibility("hidden"))) void vellum_string_replace_cold(
    void*, char* at, std::size_t old_length, const char* text, std::size_t new_length, std::size_t tail) noexcept {
    // Text that shrinks or keeps its length is copied before the tail moves over it.
    if (new_length != 0 && new_length <= old_length) std::memmove(at, text, new_length);
    if (tail != 0 && new_length != old_length) std::memmove(at + new_length, at + old_length, tail);
    if (new_length <= old_length) return;

    char* const old_end = at + old_length;
    const std::size_t shift = new_length - old_length;
    if (text >= old_end) {  // the text moved with the tail
        std::memmove(at, text + shift, new_length);
    } else if (text + new_length <= old_end) {  // the text did not move
        std::memmove(at, text, new_length);
    } else {  // the text began before the tail and ended in it
        const std::size_t before = static_cast<std::size_t>(old_end - text);
        std::memmove(at, text, before);
        std::memcpy(at + before, at + new_length, new_length - before);
    }
}
