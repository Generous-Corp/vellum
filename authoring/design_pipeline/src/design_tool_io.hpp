// Checked whole-stream read for the offline design verbs. Header-only with
// standard-library dependencies only, so a test can fault-inject it directly.
#pragma once

#include <cstdio>
#include <string>

namespace vellum::design_tool {

// Reads `fp` to EOF into `out`. Returns true only for a complete read: the
// loop must stop on EOF with no stream error. A read error (ferror), or a stop
// before EOF, returns false and leaves `out` empty, so a caller never mistakes
// partial or empty content for the file's real content. Does not close `fp`.
inline bool read_stream_checked(std::FILE* fp, std::string& out) {
    out.clear();
    if (!fp) return false;
    std::string data;
    char buf[8192];
    for (;;) {
        const std::size_t n = std::fread(buf, 1, sizeof buf, fp);
        data.append(buf, n);
        if (n < sizeof buf) break;
    }
    if (std::ferror(fp) || !std::feof(fp)) return false;
    out = std::move(data);
    return true;
}

}  // namespace vellum::design_tool
