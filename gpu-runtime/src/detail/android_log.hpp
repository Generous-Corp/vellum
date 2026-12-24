#pragma once

// Android's log. A process has no visible stderr there, so both of Vellum's log
// writers (gpu-runtime's and the framework runtime's) send their lines here too.

#include <cstddef>
#include <cstring>
#include <string_view>

#if defined(__ANDROID__)
#include <android/log.h>
#endif

namespace gpu_runtime::detail {

/// logd cuts an entry at 4068 bytes, its priority, tag and terminators included.
inline constexpr std::size_t android_log_limit = 4000;

/// Takes the next piece of `rest` that fits in one entry. It ends at a line break
/// when there is one, which is dropped, and never inside a UTF-8 character.
inline std::string_view next_log_piece(std::string_view& rest,
                                       std::size_t limit = android_log_limit) noexcept {
    std::size_t length = rest.size();
    std::size_t skip = 0;
    if (length > limit) {
        length = rest.rfind('\n', limit);
        if (length != std::string_view::npos && length != 0) {
            skip = 1;
        } else {
            length = limit;
            while (length > limit - 3 && (static_cast<unsigned char>(rest[length]) & 0xC0) == 0x80)
                --length;
        }
    }
    const auto piece = rest.substr(0, length);
    rest.remove_prefix(length + skip);
    return piece;
}

#if defined(__ANDROID__)
/// Writes `message` under the tag "Vellum", in as many entries as it needs. The
/// message is never a format string.
inline void write_android_log(android_LogPriority priority, std::string_view message) noexcept {
    char line[android_log_limit + 1];
    do {
        const auto piece = next_log_piece(message);
        std::memcpy(line, piece.data(), piece.size());
        line[piece.size()] = '\0';
        __android_log_write(priority, "Vellum", line);
    } while (!message.empty());
}
#endif

}  // namespace gpu_runtime::detail
