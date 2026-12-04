#include "detail/dawn_blob_cache.hpp"

#include <atomic>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <system_error>

#if defined(_WIN32)
#include <process.h>
#define GPU_RUNTIME_GETPID _getpid
#else
#include <unistd.h>
#define GPU_RUNTIME_GETPID getpid
#endif

namespace gpu_runtime::detail {
namespace {

namespace fs = std::filesystem;

// File layout: magic, key size, key, value size, value checksum, value. The
// key is stored in full so a file whose name collides with another key's is
// recognised and ignored rather than handed to Dawn.
constexpr char kMagic[8] = {'V', 'D', 'B', 'C', '0', '0', '0', '1'};

std::uint64_t fnv1a(const std::uint8_t* data, std::size_t size,
                    std::uint64_t hash = 1469598103934665603ull) {
    for (std::size_t i = 0; i < size; ++i) {
        hash ^= data[i];
        hash *= 1099511628211ull;
    }
    return hash;
}

void put_u64(std::vector<std::uint8_t>& out, std::uint64_t v) {
    for (int i = 0; i < 8; ++i) out.push_back(static_cast<std::uint8_t>(v >> (8 * i)));
}

bool get_u64(const std::vector<std::uint8_t>& in, std::size_t& at, std::uint64_t& v) {
    if (at > in.size() || in.size() - at < 8) return false;
    v = 0;
    for (int i = 0; i < 8; ++i) v |= static_cast<std::uint64_t>(in[at + i]) << (8 * i);
    at += 8;
    return true;
}

std::string default_directory() {
    if (const char* env = std::getenv("VELLUM_GPU_CACHE_DIR")) {
        const std::string value(env);
        return value == "off" ? std::string() : value;
    }
#if defined(_WIN32)
    if (const char* local = std::getenv("LOCALAPPDATA"))
        return (fs::path(local) / "Vellum" / "gpu-cache" / "dawn").string();
    return {};
#elif defined(__APPLE__)
    if (const char* home = std::getenv("HOME"))
        return (fs::path(home) / "Library" / "Caches" / "Vellum" / "gpu-cache" / "dawn").string();
    return {};
#else
    if (const char* xdg = std::getenv("XDG_CACHE_HOME"); xdg && *xdg)
        return (fs::path(xdg) / "vellum" / "gpu-cache" / "dawn").string();
    if (const char* home = std::getenv("HOME"))
        return (fs::path(home) / ".cache" / "vellum" / "gpu-cache" / "dawn").string();
    return {};
#endif
}

} // namespace

DawnBlobCache::DawnBlobCache(std::string directory, Limits limits)
    : directory_(std::move(directory)), limits_(limits) {
    disk_enabled_.store(!directory_.empty());
}

DawnBlobCache& DawnBlobCache::process() {
    static DawnBlobCache* cache = new DawnBlobCache(default_directory());
    return *cache;
}

std::string DawnBlobCache::file_name(const std::uint8_t* key, std::size_t key_size) {
    static const char* digits = "0123456789abcdef";
    const std::uint64_t a = fnv1a(key, key_size);
    const std::uint64_t b = fnv1a(key, key_size, a ^ 0x9e3779b97f4a7c15ull);
    std::string name;
    name.reserve(36);
    for (std::uint64_t h : {a, b})
        for (int i = 15; i >= 0; --i) name.push_back(digits[(h >> (4 * i)) & 0xf]);
    name += ".bin";
    return name;
}

DawnBlobCache::Value DawnBlobCache::find_locked(const std::string& key) {
    const auto it = entries_.find(key);
    return it == entries_.end() ? nullptr : it->second;
}

void DawnBlobCache::remember_locked(const std::string& key, Value value) {
    if (!value) return;
    if (memory_bytes_ + value->size() > limits_.memory_bytes) return;
    auto [it, inserted] = entries_.emplace(key, value);
    if (inserted) memory_bytes_ += value->size();
}

DawnBlobCache::Value DawnBlobCache::read_file(const std::string& key) {
    if (!disk_enabled_.load()) return nullptr;
    const auto* key_bytes = reinterpret_cast<const std::uint8_t*>(key.data());
    const fs::path path = fs::path(directory_) / file_name(key_bytes, key.size());
    std::ifstream in(path, std::ios::binary);
    if (!in) return nullptr;
    std::vector<std::uint8_t> bytes((std::istreambuf_iterator<char>(in)),
                                    std::istreambuf_iterator<char>());
    std::size_t at = 0;
    std::uint64_t key_size = 0, value_size = 0, checksum = 0;
    const bool ok =
        bytes.size() >= sizeof(kMagic) && std::memcmp(bytes.data(), kMagic, sizeof(kMagic)) == 0 &&
        (at = sizeof(kMagic), get_u64(bytes, at, key_size)) && key_size == key.size() &&
        bytes.size() - at >= key_size &&
        std::memcmp(bytes.data() + at, key.data(), key_size) == 0 &&
        (at += key_size, get_u64(bytes, at, value_size)) && get_u64(bytes, at, checksum) &&
        bytes.size() - at == value_size &&
        fnv1a(bytes.data() + at, value_size) == checksum;
    if (!ok) {
        std::lock_guard<std::mutex> lock(mutex_);
        ++stats_.rejected_files;
        return nullptr;
    }
    return std::make_shared<const std::vector<std::uint8_t>>(bytes.begin() + at, bytes.end());
}

void DawnBlobCache::write_file(const std::string& key, const std::vector<std::uint8_t>& value) {
    if (!disk_enabled_.load()) return;
    std::error_code ec;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!directory_ready_) {
            fs::create_directories(directory_, ec);
            if (ec) {
                disk_enabled_.store(false);
                return;
            }
            // Entries from an older Dawn are never read again (the key carries
            // Dawn's version), so a directory past its budget is started over
            // rather than trimmed.
            std::uintmax_t existing = 0;
            for (const auto& entry : fs::directory_iterator(directory_, ec))
                if (entry.is_regular_file(ec)) existing += entry.file_size(ec);
            if (existing > limits_.disk_bytes) {
                for (const auto& entry : fs::directory_iterator(directory_, ec))
                    fs::remove(entry.path(), ec);
                existing = 0;
            }
            disk_bytes_written_ = static_cast<std::size_t>(existing);
            directory_ready_ = true;
        }
        if (disk_bytes_written_ + value.size() > limits_.disk_bytes) return;
        disk_bytes_written_ += value.size() + key.size();
    }
    std::vector<std::uint8_t> bytes(kMagic, kMagic + sizeof(kMagic));
    put_u64(bytes, key.size());
    bytes.insert(bytes.end(), key.begin(), key.end());
    put_u64(bytes, value.size());
    put_u64(bytes, fnv1a(value.data(), value.size()));
    bytes.insert(bytes.end(), value.begin(), value.end());

    static std::atomic<std::uint64_t> counter{0};
    const auto* key_bytes = reinterpret_cast<const std::uint8_t*>(key.data());
    const fs::path final_path = fs::path(directory_) / file_name(key_bytes, key.size());
    fs::path temp_path = final_path;
    temp_path += ".tmp." + std::to_string(GPU_RUNTIME_GETPID()) + "." +
                 std::to_string(counter.fetch_add(1));
    {
        std::ofstream out(temp_path, std::ios::binary | std::ios::trunc);
        if (!out) return;
        out.write(reinterpret_cast<const char*>(bytes.data()),
                  static_cast<std::streamsize>(bytes.size()));
        if (!out) {
            out.close();
            fs::remove(temp_path, ec);
            return;
        }
    }
    // Rename is atomic on one volume: a reader sees the old file, the new one
    // or none, never a partial write from another process.
    fs::rename(temp_path, final_path, ec);
    if (ec) {
        fs::remove(temp_path, ec);
        return;
    }
    std::lock_guard<std::mutex> lock(mutex_);
    ++stats_.disk_writes;
}

std::size_t DawnBlobCache::load(const std::uint8_t* key, std::size_t key_size,
                                std::uint8_t* value, std::size_t value_size) {
    const std::string k(reinterpret_cast<const char*>(key), key_size);
    Value found;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        found = find_locked(k);
        if (found) ++stats_.memory_hits;
    }
    if (!found) {
        found = read_file(k);
        std::lock_guard<std::mutex> lock(mutex_);
        if (found) {
            ++stats_.disk_hits;
            remember_locked(k, found);
        } else {
            ++stats_.misses;
        }
    }
    if (!found) return 0;
    if (value && value_size >= found->size())
        std::memcpy(value, found->data(), found->size());
    return found->size();
}

void DawnBlobCache::store(const std::uint8_t* key, std::size_t key_size,
                          const std::uint8_t* value, std::size_t value_size) {
    if (!key || key_size == 0 || !value || value_size == 0) return;
    const std::string k(reinterpret_cast<const char*>(key), key_size);
    auto v = std::make_shared<const std::vector<std::uint8_t>>(value, value + value_size);
    {
        std::lock_guard<std::mutex> lock(mutex_);
        ++stats_.stores;
        if (find_locked(k)) return;
        remember_locked(k, v);
    }
    write_file(k, *v);
}

DawnBlobCache::Stats DawnBlobCache::stats() const {
    std::lock_guard<std::mutex> lock(mutex_);
    Stats s = stats_;
    s.memory_bytes = memory_bytes_;
    return s;
}


} // namespace gpu_runtime::detail
