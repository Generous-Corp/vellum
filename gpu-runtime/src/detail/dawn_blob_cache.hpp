#pragma once

// A process-wide store for Dawn's blob cache.
//
// Dawn caches the results of its expensive shader work (the parsed WGSL module
// and the WGSL-to-MSL translation) through two callbacks on the device
// descriptor. Without them every new device starts cold, and every plug-in
// editor creates a new device, so each open re-parses and re-translates every
// Graphite shader. This store keeps the entries for the life of the process,
// so a reopened editor finds them, and mirrors them into a directory so the
// next process finds them too.
//
// The callbacks run on any thread: the parse on the thread that creates the
// shader module, the translation on Dawn's pipeline workers.

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

namespace gpu_runtime::detail {

class DawnBlobCache {
public:
    struct Limits {
        std::size_t memory_bytes;
        std::size_t disk_bytes;
    };
    static constexpr Limits kDefaultLimits{64u << 20, 64u << 20};

    struct Stats {
        std::uint64_t memory_hits = 0;
        std::uint64_t disk_hits = 0;
        std::uint64_t misses = 0;
        std::uint64_t stores = 0;
        std::uint64_t disk_writes = 0;
        std::uint64_t rejected_files = 0;
        std::size_t memory_bytes = 0;
    };

    // An empty directory keeps entries in memory only.
    explicit DawnBlobCache(std::string directory, Limits limits = kDefaultLimits);

    // The store every device in this process shares. Its directory is
    // VELLUM_GPU_CACHE_DIR when set ("off" disables the disk copy), else the
    // user's cache directory. Never destroyed: devices may outlive static
    // destruction order in a host that unloads late.
    static DawnBlobCache& process();

    // Dawn's load contract: returns the stored size; copies the value only when
    // `value_size` is at least that size. Returns 0 when the key is unknown.
    std::size_t load(const std::uint8_t* key, std::size_t key_size,
                     std::uint8_t* value, std::size_t value_size);
    void store(const std::uint8_t* key, std::size_t key_size,
               const std::uint8_t* value, std::size_t value_size);

    Stats stats() const;
    const std::string& directory() const { return directory_; }

    // The file an entry for `key` is kept in, relative to directory().
    static std::string file_name(const std::uint8_t* key, std::size_t key_size);

private:
    using Value = std::shared_ptr<const std::vector<std::uint8_t>>;
    Value find_locked(const std::string& key);
    Value read_file(const std::string& key);
    void write_file(const std::string& key, const std::vector<std::uint8_t>& value);
    void remember_locked(const std::string& key, Value value);

    std::string directory_;
    Limits limits_;
    mutable std::mutex mutex_;
    std::unordered_map<std::string, Value> entries_;
    std::size_t memory_bytes_ = 0;
    std::size_t disk_bytes_written_ = 0;
    std::atomic<bool> disk_enabled_{true};
    bool directory_ready_ = false;
    Stats stats_;
};

} // namespace gpu_runtime::detail
