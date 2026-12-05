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
        std::uint64_t oversized_files = 0;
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

    // Entries one namespace stores and loads: the key Dawn passes is
    // prefixed with the namespace, so namespaces never see each other's
    // entries. The pointer stays valid for the store's life.
    struct Scope {
        DawnBlobCache* cache = nullptr;
        std::string prefix;
        std::size_t load(const std::uint8_t* key, std::size_t key_size,
                         std::uint8_t* value, std::size_t value_size);
        void store(const std::uint8_t* key, std::size_t key_size,
                   const std::uint8_t* value, std::size_t value_size);
    };
    Scope* scope(const std::string& name);

    Stats stats() const;
    const std::string& directory() const { return directory_; }

    // The file an entry for `key` is kept in, relative to directory().
    static std::string file_name(const std::uint8_t* key, std::size_t key_size);
    // The size of that file for a key and value of these sizes.
    static std::size_t file_size_for(std::size_t key_size, std::size_t value_size);
    // What an entry is charged against the memory budget: its key, its value
    // and a fixed allowance for the map node and allocations around them.
    static std::size_t entry_cost(std::size_t key_size, std::size_t value_size);

    // No one Dawn blob is this large; anything larger is refused, on disk
    // unread.
    static constexpr std::size_t kMaxValueBytes = 8u << 20;
    // Dawn keys are small; a larger one is refused before any copy.
    static constexpr std::size_t kMaxKeyBytes = 64u << 10;
    static constexpr std::size_t kEntryOverhead = 128;
    static constexpr std::size_t kMaxEntries = 16384;

private:
    using Value = std::shared_ptr<const std::vector<std::uint8_t>>;
    Value find_locked(const std::string& key);
    bool prepare_directory_locked();
    Value read_file(const std::string& key);
    void write_file(const std::string& key, const std::vector<std::uint8_t>& value);
    void remember_locked(const std::string& key, Value value);

    std::string directory_;
    Limits limits_;
    mutable std::mutex mutex_;
    std::unordered_map<std::string, Value> entries_;
    std::unordered_map<std::string, std::unique_ptr<Scope>> scopes_;
    std::size_t memory_bytes_ = 0;
    std::size_t disk_bytes_written_ = 0;
    std::atomic<bool> disk_enabled_{true};
    bool directory_ready_ = false;
    Stats stats_;
};

// What produced a cache entry. Two devices share entries only when every
// field matches, so a blob from another Dawn, Skia, backend, adapter, driver
// or OS build is never handed to a device; their entries simply miss.
struct DawnCacheIdentity {
    std::string dawn_version;
    std::string skia_milestone;
    std::string backend;
    std::string vendor;
    std::string device;
    std::string architecture;
    std::string driver;
    std::string os_build;
};

// The isolation key for `id`: Dawn folds it into every cache key, and the
// store prefixes its own keys with it as well, so the separation does not
// rest on what Dawn's key happens to cover.
std::string dawn_cache_namespace(const DawnCacheIdentity& id);

// This OS build: kern.osversion on Apple platforms, the kernel release
// elsewhere.
std::string os_build_identity();

} // namespace gpu_runtime::detail
