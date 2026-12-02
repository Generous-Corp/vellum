#pragma once

// The one reader for files a design names. A design document chooses the
// paths of its own assets, so every such path is judged against the directory
// the document may read from, and the bytes returned are the bytes of a file
// beneath that directory. On macOS and Linux the directory is opened by name
// once and the file is opened through it, one component at a time, never
// checked by name and then opened again by name.

#include <cstdint>
#include <filesystem>
#include <string_view>
#include <vector>

namespace vellum::view {

enum class ContainedAssetStatus {
    ok,        ///< The file lies inside the directory and its bytes were read.
    outside,   ///< The path resolves outside the directory, through any symlink.
    missing,   ///< Inside the directory, but no readable regular file is there.
    too_large, ///< Inside the directory, but larger than the caller's limit.
};

struct ContainedAsset {
    ContainedAssetStatus status = ContainedAssetStatus::missing;
    std::vector<std::uint8_t> bytes;
    /// The symlink-free absolute path of the file read; empty unless ok.
    std::filesystem::path resolved;
    /// `resolved` relative to the symlink-free directory; empty unless ok
    /// and a directory was given.
    std::filesystem::path resolved_relative;
    /// The number of names the file read has (st_nlink), from the descriptor
    /// the bytes came from; 0 unless ok, and 0 where it is not reported. More
    /// than one means another name, possibly outside the directory, holds the
    /// same bytes.
    std::uint64_t link_count = 0;
};

/// The largest design asset read when a caller names no smaller limit.
inline constexpr std::uint64_t kMaxDesignAssetBytes = 256ull * 1024 * 1024;

/// Resolves `path` one component at a time the way the kernel walks it,
/// without needing the target to exist. A symlink is followed through its own
/// text even when it dangles, `..` applies to the resolved directory rather
/// than the spelled one, and components that do not exist are joined as
/// written. An empty result means a symlink loop or an unreadable link.
std::filesystem::path resolve_asset_path_components(const std::filesystem::path& path);

/// True when `resolved` (already free of symlinks) lies strictly inside
/// `real_base`.
bool resolved_path_within(const std::filesystem::path& resolved,
                          const std::filesystem::path& real_base);

/// Reads the file `path` names only when it resolves inside `directory`. A
/// relative `path` or `directory` resolves against the working directory, as
/// the kernel would; `path` is never joined to `directory`, so a caller
/// passes the path already joined. The verdict is reached on the path's
/// text and its symlinks before any read, so an existing and a missing file
/// outside the directory are both `outside`, and a dangling symlink pointing
/// out is `outside` too. A path or directory holding a NUL byte is refused
/// the same way. On macOS and Linux the directory is then opened by name,
/// once, and must be the directory found at that name just before; the judged
/// path is opened beneath that descriptor one component at a time without
/// following any symlink, and the file's kernel path must still lie beneath the
/// directory's. Once the directory is open, a component swapped for a symlink
/// is refused rather than followed, and renaming the directory or its
/// ancestors cannot point the read outside it. The boundary is whatever
/// directory `directory` names when it is opened, so a directory renamed onto
/// that name before the read is read as the design. On Linux and Android the
/// kernel paths come from /proc/self/fd; without /proc mounted every contained
/// read is refused. Other platforms read the
/// judged path by name, so the verdict stands for the read but a component
/// swapped after it is not caught. With an empty `directory` there is nothing
/// to escape: the file is read as named, still through one descriptor.
ContainedAsset read_contained_asset(const std::filesystem::path& path,
                                    const std::filesystem::path& directory,
                                    std::uint64_t max_bytes = kMaxDesignAssetBytes);

/// Reads a file from a host-chosen cache directory. The cache is shared by
/// every design, so a file there is returned only when it lies inside
/// `cache_directory` and its bytes hash to `expected_sha256` (a bare
/// 64-digit hex SHA-256, either case). Every other outcome, a missing file
/// included, is `outside`.
ContainedAsset read_cached_asset(const std::filesystem::path& path,
                                 const std::filesystem::path& cache_directory,
                                 std::string_view expected_sha256,
                                 std::uint64_t max_bytes = kMaxDesignAssetBytes);

/// True when `bytes` hash to `expected_sha256`, a bare 64-digit hex SHA-256 in
/// either case. Anything else as `expected_sha256` never matches.
bool bytes_match_sha256(const std::vector<std::uint8_t>& bytes, std::string_view expected_sha256);

} // namespace vellum::view
