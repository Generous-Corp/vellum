#include "design_asset_containment.hpp"

#include <vellum/runtime/crypto.hpp>

#include <algorithm>
#include <cctype>
#include <deque>
#include <fstream>
#include <system_error>

#if defined(__APPLE__) || defined(__linux__)
#include <cerrno>
#include <climits>
#include <fcntl.h>
#include <string>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace vellum::view {
namespace fs = std::filesystem;

fs::path resolve_asset_path_components(const fs::path& path) {
    std::error_code ec;
    const fs::path absolute = path.is_absolute() ? path : fs::absolute(path, ec);
    if (ec) return {};
    fs::path resolved = absolute.root_path();
    const fs::path relative = absolute.relative_path();
    std::deque<fs::path> pending(relative.begin(), relative.end());
    int links = 0;
    while (!pending.empty()) {
        const fs::path part = pending.front();
        pending.pop_front();
        if (part.empty() || part == ".") continue;
        if (part == "..") {
            resolved = resolved.parent_path();
            continue;
        }
        const fs::path next = resolved / part;
        const auto status = fs::symlink_status(next, ec);
        if (ec || !fs::is_symlink(status)) {
            ec.clear();
            resolved = next;
            continue;
        }
        if (++links > 40) return {};
        const fs::path target = fs::read_symlink(next, ec);
        if (ec) return {};
        if (target.is_absolute()) resolved = target.root_path();
        const fs::path target_rest = target.relative_path();
        std::vector<fs::path> target_parts(target_rest.begin(), target_rest.end());
        pending.insert(pending.begin(), target_parts.begin(), target_parts.end());
    }
    return resolved;
}

bool resolved_path_within(const fs::path& resolved, const fs::path& real_base) {
    const auto relative = resolved.lexically_relative(real_base);
    return !relative.empty() && relative.is_relative() && *relative.begin() != "..";
}

bool bytes_match_sha256(const std::vector<std::uint8_t>& bytes, std::string_view expected) {
    if (expected.size() != 64 ||
        !std::all_of(expected.begin(), expected.end(),
                     [](unsigned char c) { return std::isxdigit(c) != 0; }))
        return false;
    const auto actual = runtime::sha256_hex(bytes.data(), bytes.size());
    return actual.size() == expected.size() &&
           std::equal(actual.begin(), actual.end(), expected.begin(),
                      [](unsigned char a, unsigned char b) {
                          return std::tolower(a) == std::tolower(b);
                      });
}

namespace {

#if defined(__APPLE__) || defined(__linux__)

struct FdCloser {
    int fd;
    ~FdCloser() { ::close(fd); }
};

// True when the descriptor's own path has `real_base` as an ancestor. Compared
// by directory identity, not spelling: the descriptor's path can differ in
// case from the base on a case-insensitive volume. The descriptor's path names
// no symlinks, so an ancestor that has become one since the walk is not
// followed back into the base.
bool descriptor_within(int fd, const fs::path& real_base) {
#if defined(__APPLE__)
    char opened[PATH_MAX] = {};
    if (::fcntl(fd, F_GETPATH, opened) != 0) return false;
    const fs::path opened_path(opened);
#else
    std::error_code ec;
    const fs::path opened_path = fs::read_symlink("/proc/self/fd/" + std::to_string(fd), ec);
    if (ec) return false;
#endif
    struct stat base_info {};
    if (::stat(real_base.c_str(), &base_info) != 0) return false;
    for (fs::path dir = opened_path.parent_path(); !dir.empty(); dir = dir.parent_path()) {
        struct stat dir_info {};
        if (::lstat(dir.c_str(), &dir_info) == 0 && S_ISDIR(dir_info.st_mode) &&
            dir_info.st_dev == base_info.st_dev && dir_info.st_ino == base_info.st_ino)
            return true;
        if (dir == dir.root_path()) break;
    }
    return false;
}

// Opens `resolved` without following a final symlink and reads it whole.
// With a non-empty `real_base` the descriptor must lie inside it.
ContainedAssetStatus read_descriptor(const fs::path& resolved, const fs::path& real_base,
                                     bool follow_final_link, std::uint64_t max_bytes,
                                     std::vector<std::uint8_t>& bytes) {
    // O_NONBLOCK keeps a FIFO planted at the path from stalling the open; a
    // regular file reads the same with it.
    const int flags = O_RDONLY | O_CLOEXEC | O_NONBLOCK | (follow_final_link ? 0 : O_NOFOLLOW);
    const int fd = ::open(resolved.c_str(), flags);
    if (fd < 0)
        return !follow_final_link && errno == ELOOP ? ContainedAssetStatus::outside
                                                    : ContainedAssetStatus::missing;
    FdCloser closer{fd};
    if (!real_base.empty() && !descriptor_within(fd, real_base))
        return ContainedAssetStatus::outside;
    struct stat info {};
    if (::fstat(fd, &info) != 0 || !S_ISREG(info.st_mode)) return ContainedAssetStatus::missing;
    if (static_cast<std::uint64_t>(info.st_size) > max_bytes)
        return ContainedAssetStatus::too_large;
    bytes.clear();
    bytes.reserve(static_cast<std::size_t>(info.st_size));
    std::uint8_t buffer[64 * 1024];
    for (;;) {
        const auto count = ::read(fd, buffer, sizeof buffer);
        if (count < 0) {
            if (errno == EINTR) continue;
            bytes.clear();
            return ContainedAssetStatus::missing;
        }
        if (count == 0) break;
        // The file can grow after fstat; the limit holds on what is read.
        if (bytes.size() + static_cast<std::size_t>(count) > max_bytes) {
            bytes.clear();
            return ContainedAssetStatus::too_large;
        }
        bytes.insert(bytes.end(), buffer, buffer + count);
    }
    return ContainedAssetStatus::ok;
}

#else

// No descriptor-path query on this platform: the walk's verdict stands for the
// read, which still happens once.
ContainedAssetStatus read_descriptor(const fs::path& resolved, const fs::path&, bool,
                                     std::uint64_t max_bytes, std::vector<std::uint8_t>& bytes) {
    std::error_code ec;
    if (!fs::is_regular_file(resolved, ec)) return ContainedAssetStatus::missing;
    std::ifstream in(resolved, std::ios::binary);
    if (!in) return ContainedAssetStatus::missing;
    bytes.clear();
    char buffer[64 * 1024];
    while (in.read(buffer, sizeof buffer) || in.gcount() > 0) {
        const auto count = static_cast<std::size_t>(in.gcount());
        if (bytes.size() + count > max_bytes) {
            bytes.clear();
            return ContainedAssetStatus::too_large;
        }
        bytes.insert(bytes.end(), buffer, buffer + count);
    }
    if (in.bad()) {
        bytes.clear();
        return ContainedAssetStatus::missing;
    }
    return ContainedAssetStatus::ok;
}

#endif

} // namespace

ContainedAsset read_contained_asset(const fs::path& path, const fs::path& directory,
                                    std::uint64_t max_bytes) {
    ContainedAsset out;
    if (path.empty()) return out;
    if (directory.empty()) {
        out.status = read_descriptor(path, {}, true, max_bytes, out.bytes);
        if (out.status == ContainedAssetStatus::ok)
            out.resolved = path.lexically_normal();
        return out;
    }
    const fs::path joined = path.is_relative() ? directory / path : path;
    // Judged before anything is opened, on the path's text and its symlinks
    // whether or not their targets exist, so the verdict for a file outside
    // the directory says nothing about whether it exists.
    const auto real_base = resolve_asset_path_components(directory);
    const auto resolved = resolve_asset_path_components(joined);
    if (real_base.empty() || resolved.empty() || !resolved_path_within(resolved, real_base)) {
        out.status = ContainedAssetStatus::outside;
        return out;
    }
    out.status = read_descriptor(resolved, real_base, false, max_bytes, out.bytes);
    if (out.status == ContainedAssetStatus::ok) {
        out.resolved = resolved;
        out.resolved_relative = resolved.lexically_relative(real_base);
    } else {
        out.bytes.clear();
    }
    return out;
}

ContainedAsset read_cached_asset(const fs::path& path, const fs::path& cache_directory,
                                 std::string_view expected_sha256, std::uint64_t max_bytes) {
    ContainedAsset out;
    out.status = ContainedAssetStatus::outside;
    if (cache_directory.empty() || path.empty()) return out;
    auto read = read_contained_asset(path, cache_directory, max_bytes);
    if (read.status != ContainedAssetStatus::ok || !bytes_match_sha256(read.bytes, expected_sha256))
        return out;
    return read;
}

} // namespace vellum::view
