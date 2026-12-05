#include "detail/dawn_blob_cache.hpp"

#include <atomic>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <system_error>

#if defined(_WIN32)
#include <process.h>
#define GPU_RUNTIME_GETPID _getpid
#else
#include <sys/stat.h>
#include <unistd.h>
#define GPU_RUNTIME_GETPID getpid
#if defined(__APPLE__)
#include <sys/sysctl.h>
#else
#include <sys/utsname.h>
#endif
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

bool DawnBlobCache::prepare_directory_locked() {
    std::error_code ec;
    fs::create_directories(directory_, ec);
    if (ec) return false;
#if !defined(_WIN32)
    // The directory holds shader translations Dawn will run: it must be this
    // user's own and closed to everyone else, as the rest of their cache is.
    struct stat st {};
    if (::stat(directory_.c_str(), &st) != 0 || st.st_uid != ::getuid()) return false;
    fs::permissions(directory_, fs::perms::owner_all, fs::perm_options::replace, ec);
    if (ec) return false;
#endif
    // Temporary files a killed writer left behind are removed; only entry
    // files count against the budget. Entries from another Dawn or driver are
    // never read again, so a directory past its budget is started over.
    const auto now = fs::file_time_type::clock::now();
    std::uintmax_t existing = 0;
    for (const auto& entry : fs::directory_iterator(directory_, ec)) {
        if (!entry.is_regular_file(ec)) continue;
        const std::string name = entry.path().filename().string();
        if (name.find(".tmp.") != std::string::npos) {
            const auto age = now - entry.last_write_time(ec);
            if (!ec && age > std::chrono::minutes(10)) fs::remove(entry.path(), ec);
            continue;
        }
        if (entry.path().extension() == ".bin") existing += entry.file_size(ec);
    }
    if (existing > limits_.disk_bytes) {
        for (const auto& entry : fs::directory_iterator(directory_, ec))
            if (entry.path().extension() == ".bin") fs::remove(entry.path(), ec);
        existing = 0;
    }
    disk_bytes_written_ = static_cast<std::size_t>(existing);
    return true;
}

std::string dawn_cache_namespace(const DawnCacheIdentity& id) {
    std::string out = "vellum.gpu-runtime";
    auto field = [&out](const char* name, const std::string& value) {
        out += '|';
        out += name;
        out += '=';
        out += value;
    };
    field("dawn", id.dawn_version);
    field("skia", id.skia_milestone);
    field("backend", id.backend);
    field("vendor", id.vendor);
    field("device", id.device);
    field("architecture", id.architecture);
    field("driver", id.driver);
    field("os", id.os_build);
    return out;
}

std::string os_build_identity() {
#if defined(__APPLE__)
    char build[64] = {};
    std::size_t len = sizeof(build);
    if (::sysctlbyname("kern.osversion", build, &len, nullptr, 0) == 0) return build;
    return "unknown";
#elif defined(_WIN32)
    return "windows";
#else
    struct utsname u {};
    if (::uname(&u) == 0) return std::string(u.sysname) + "-" + u.release;
    return "unknown";
#endif
}

DawnBlobCache::Value DawnBlobCache::find_locked(const std::string& key) {
    const auto it = entries_.find(key);
    return it == entries_.end() ? nullptr : it->second;
}

void DawnBlobCache::remember_locked(const std::string& key, Value value) {
    if (!value) return;
    // An entry costs its key, its value and the map node around them, so many
    // tiny entries cannot grow the store past its budget.
    const std::size_t cost = entry_cost(key.size(), value->size());
    if (memory_bytes_ + cost > limits_.memory_bytes || entries_.size() >= kMaxEntries) return;
    auto [it, inserted] = entries_.emplace(key, value);
    if (inserted) memory_bytes_ += cost;
}

DawnBlobCache::Value DawnBlobCache::read_file(const std::string& key) {
    if (!disk_enabled_.load()) return nullptr;
    const auto* key_bytes = reinterpret_cast<const std::uint8_t*>(key.data());
    const fs::path path = fs::path(directory_) / file_name(key_bytes, key.size());
    // Bounded before anything is read: a file larger than any entry this
    // store writes is refused unread.
    std::error_code ec;
    const auto size = fs::file_size(path, ec);
    if (ec) return nullptr;
    if (size > file_size_for(key.size(), kMaxValueBytes)) {
        std::lock_guard<std::mutex> lock(mutex_);
        ++stats_.rejected_files;
        ++stats_.oversized_files;
        return nullptr;
    }
    std::ifstream in(path, std::ios::binary);
    if (!in) return nullptr;
    std::vector<std::uint8_t> bytes(static_cast<std::size_t>(size));
    in.read(reinterpret_cast<char*>(bytes.data()), static_cast<std::streamsize>(bytes.size()));
    bytes.resize(static_cast<std::size_t>(in.gcount()));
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
            if (!prepare_directory_locked()) {
                disk_enabled_.store(false);
                return;
            }
            directory_ready_ = true;
        }
        // Best effort across processes: two processes starting together each
        // count the directory once, so together they can pass the budget by
        // what each writes before its next start.
        const std::size_t file_bytes = file_size_for(key.size(), value.size());
        if (value.size() > kMaxValueBytes ||
            disk_bytes_written_ + file_bytes > limits_.disk_bytes)
            return;
        disk_bytes_written_ += file_bytes;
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
    // Another process may have stored the same key meanwhile. The key names
    // the producing Dawn, adapter, driver and OS (see dawn_cache_namespace),
    // so its value is the one this process would write: keep the first.
    if (fs::exists(final_path, ec)) return;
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
    if (key_size > kMaxKeyBytes) return 0;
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
    // Refuse before allocating: a huge blob must not reach the vector below.
    if (value_size > kMaxValueBytes || key_size > kMaxKeyBytes) return;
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

DawnBlobCache::Scope* DawnBlobCache::scope(const std::string& name) {
    std::lock_guard<std::mutex> lock(mutex_);
    auto& slot = scopes_[name];
    if (!slot) {
        slot = std::make_unique<Scope>();
        slot->cache = this;
        slot->prefix = name;
        slot->prefix.push_back('\0');
    }
    return slot.get();
}

std::size_t DawnBlobCache::Scope::load(const std::uint8_t* key, std::size_t key_size,
                                       std::uint8_t* value, std::size_t value_size) {
    std::string k = prefix;
    k.append(reinterpret_cast<const char*>(key), key_size);
    return cache->load(reinterpret_cast<const std::uint8_t*>(k.data()), k.size(), value,
                       value_size);
}

void DawnBlobCache::Scope::store(const std::uint8_t* key, std::size_t key_size,
                                 const std::uint8_t* value, std::size_t value_size) {
    std::string k = prefix;
    k.append(reinterpret_cast<const char*>(key), key_size);
    cache->store(reinterpret_cast<const std::uint8_t*>(k.data()), k.size(), value, value_size);
}

std::size_t DawnBlobCache::file_size_for(std::size_t key_size, std::size_t value_size) {
    return sizeof(kMagic) + 3 * sizeof(std::uint64_t) + key_size + value_size;
}

std::size_t DawnBlobCache::entry_cost(std::size_t key_size, std::size_t value_size) {
    return key_size + value_size + kEntryOverhead;
}

DawnBlobCache::Stats DawnBlobCache::stats() const {
    std::lock_guard<std::mutex> lock(mutex_);
    Stats s = stats_;
    s.memory_bytes = memory_bytes_;
    return s;
}


} // namespace gpu_runtime::detail
