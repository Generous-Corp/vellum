#pragma once

// The one reader for files a design names. A design document chooses the
// paths of its own assets, so every such path is judged against the directory
// the document may read from, and the bytes returned are the bytes of a file
// beneath that directory. On macOS and Linux the directory is opened once,
// when the design is opened or else by name for the one read, and the file is
// opened through it, one component at a time, never checked by name and then
// opened again by name.

#include <vellum/view/design_ir.hpp>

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
    /// With status missing: the read opened something at the path through the
    /// directory, but not a readable regular file (a directory, a FIFO, a file
    /// whose read failed). False when nothing could be opened there.
    bool present = false;
    /// The number of names the file read has (st_nlink), from the descriptor
    /// the bytes came from; 0 unless ok, and 0 where it is not reported. More
    /// than one means another name, possibly outside the directory, holds the
    /// same bytes.
    std::uint64_t link_count = 0;
};

/// A design's directory, opened once (open_design_directory()). On macOS and
/// Linux it holds the directory open and records its device and inode; every
/// read through it opens beneath that descriptor and is refused unless the
/// directory's path still names it. Elsewhere it records the path, and reads
/// go by name.
struct DesignDirectory {
    /// The symlink-free absolute path the directory was opened at.
    std::filesystem::path resolved;
    /// Whether the directory opened. When not, every read is `failure`.
    bool opened = false;
    ContainedAssetStatus failure = ContainedAssetStatus::outside;
    int fd = -1;
    std::uint64_t device = 0;
    std::uint64_t inode = 0;

    // Explicit, so `{}` passed as a directory still means an empty path.
    explicit DesignDirectory() = default;
    DesignDirectory(const DesignDirectory&) = delete;
    DesignDirectory& operator=(const DesignDirectory&) = delete;
    ~DesignDirectory();
};

/// Whether reads beneath a design directory are confined by the kernel here
/// (O_RESOLVE_BENEATH on macOS, openat2 RESOLVE_BENEATH on Linux), as probed
/// once per process. When not, the reader walks one component at a time.
bool contained_read_kernel_beneath();

/// The largest design asset read when a caller names no smaller limit.
inline constexpr std::uint64_t kMaxDesignAssetBytes = 256ull * 1024 * 1024;

/// Resolves `path` one component at a time the way the kernel walks it,
/// without needing the target to exist. A symlink (on Windows also a directory
/// junction) is followed through its own text even when it dangles, `..`
/// applies to the resolved directory rather than the spelled one, and
/// components that do not exist are joined as written. An empty result means a
/// link loop or an unreadable link.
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
/// the same way. The directory is opened by name for this one read, as with
/// open_design_directory(), and read through as the overload below reads; it
/// must be the directory found at that name just before it is opened. The
/// boundary is therefore whatever directory `directory` names when this read
/// opens it; a caller that opened the design earlier passes its
/// DesignDirectory instead, which binds the read to that directory. On Linux
/// and Android the kernel paths come from /proc/self/fd; without /proc mounted
/// every contained read is refused. Other platforms read the judged path by
/// name, so the verdict stands for the read but a component swapped after it
/// is not caught. With an empty `directory` there is nothing to escape: the
/// file is read as named, still through one descriptor.
ContainedAsset read_contained_asset(const std::filesystem::path& path,
                                    const std::filesystem::path& directory,
                                    std::uint64_t max_bytes = kMaxDesignAssetBytes);

/// Reads the file `path` names only when it resolves inside `directory`, the
/// design's directory as opened. The path is judged against the path the
/// directory was opened at, as above, whether or not the directory opened;
/// a directory that did not open then refuses the read. On macOS and Linux the
/// read requires that path to still name the opened directory (same device
/// and inode) and opens the file beneath the held descriptor:
///  - where the kernel confines the lookup (contained_read_kernel_beneath():
///    O_RESOLVE_BENEATH on macOS, openat2 RESOLVE_BENEATH on Linux other than
///    Android), in one call the kernel keeps inside the directory's tree, so a
///    component renamed or swapped during the lookup cannot lead out;
///  - elsewhere, one component at a time without following a symlink. That
///    walk is best effort against a concurrent rename inside the tree: a
///    directory moved out and back between the checks below is not seen. A
///    static design package cannot race the walk, and a process of the same
///    user that can rename inside the tree already has that user's access to
///    the files it could point the read at.
///    Unsupported setup: an importer that reads a design directory a
///    lower-trust process (a sandboxed lane, CI or PR code, a downloaded
///    package's scripts) can write, on a platform where the kernel does not
///    confine the lookup. There the walk gives no guarantee against a
///    concurrent rename. Where the kernel confines the lookup, that setup is
///    covered.
/// Either way, as defence in depth, the file's kernel path must lie strictly
/// beneath the directory's current kernel path, and the directory must still
/// be at its path, before the read and after it; a check that fails discards
/// what was read and the result is `outside`. Without a kernel path for a
/// descriptor the read is refused. Other platforms read the judged path by
/// name and do not check the directory's identity.
ContainedAsset read_contained_asset(const std::filesystem::path& path,
                                    const DesignDirectory& directory,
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
