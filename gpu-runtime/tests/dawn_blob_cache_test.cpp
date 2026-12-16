// The shared Dawn blob cache: Dawn's load contract, the in-memory copy a later
// device in the same process reads, the directory a later process reads, the
// files it must refuse (another key's, a truncated or altered one), and, on a
// real device, a second GpuSurface's shader compile served from the first's.

#include "detail/dawn_blob_cache.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <gpu_runtime/gpu_surface.hpp>

#include "webgpu/webgpu_cpp.h"

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <memory>
#include <string>
#include <vector>

#if defined(_WIN32)
#include <process.h>
#else
#include <unistd.h>
#endif

namespace {

using gpu_runtime::detail::DawnBlobCache;
namespace fs = std::filesystem;

int failures = 0;

int process_id() {
#if defined(_WIN32)
    return _getpid();
#else
    return static_cast<int>(::getpid());
#endif
}

void set_env(const char* name, const char* value) {
#if defined(_WIN32)
    _putenv_s(name, value);
#else
    ::setenv(name, value, 1);
#endif
}

void check(bool condition, const char* what) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", what);
        ++failures;
    }
}

std::vector<std::uint8_t> bytes(const std::string& s) { return {s.begin(), s.end()}; }

std::vector<std::uint8_t> load(DawnBlobCache& cache, const std::vector<std::uint8_t>& key) {
    const std::size_t size = cache.load(key.data(), key.size(), nullptr, 0);
    std::vector<std::uint8_t> out(size);
    if (size) cache.load(key.data(), key.size(), out.data(), out.size());
    return out;
}

fs::path fresh_dir(const char* name) {
    fs::path dir = fs::temp_directory_path() / ("gpu-runtime-blob-cache-test-" +
                                                std::to_string(process_id()) + "-" + name);
    std::error_code ec;
    fs::remove_all(dir, ec);
    return dir;
}

void memory_round_trip() {
    DawnBlobCache cache("");
    const auto key = bytes("key-a"), value = bytes("translated shader");
    check(load(cache, key).empty(), "an unknown key loads nothing");
    cache.store(key.data(), key.size(), value.data(), value.size());
    check(cache.load(key.data(), key.size(), nullptr, 0) == value.size(),
          "a size query returns the stored size without copying");
    std::vector<std::uint8_t> small(3, 0);
    check(cache.load(key.data(), key.size(), small.data(), small.size()) == value.size() &&
              small == std::vector<std::uint8_t>(3, 0),
          "a buffer too small is left untouched");
    check(load(cache, key) == value, "a stored value loads back");
    const auto s = cache.stats();
    check(s.misses == 1 && s.memory_hits >= 3 && s.disk_writes == 0,
          "memory-only store counts its hits and writes no file");
}

void disk_survives_a_new_store() {
    const fs::path dir = fresh_dir("disk");
    const auto key = bytes("key-b"), value = bytes("parsed module");
    {
        DawnBlobCache first(dir.string());
        first.store(key.data(), key.size(), value.data(), value.size());
        check(first.stats().disk_writes == 1, "a store writes one file");
    }
    DawnBlobCache second(dir.string());
    check(load(second, key) == value, "a new store (a new process) reads the file");
    check(second.stats().disk_hits == 1, "that load is a disk hit");
    check(load(second, key) == value && second.stats().disk_hits == 1,
          "the next load of it is served from memory");
    std::error_code ec;
    fs::remove_all(dir, ec);
}

void refuses_altered_files() {
    const fs::path dir = fresh_dir("altered");
    const auto key = bytes("key-c"), value = bytes("0123456789");
    {
        DawnBlobCache writer(dir.string());
        writer.store(key.data(), key.size(), value.data(), value.size());
    }
    const fs::path file = dir / DawnBlobCache::file_name(key.data(), key.size());
    check(fs::exists(file), "the entry's file exists");
    std::vector<char> raw;
    {
        std::ifstream in(file, std::ios::binary);
        raw.assign(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
    }
    {
        auto flipped = raw;
        flipped.back() ^= 0x5a;
        std::ofstream(file, std::ios::binary | std::ios::trunc).write(flipped.data(), flipped.size());
        DawnBlobCache reader(dir.string());
        check(load(reader, key).empty() && reader.stats().rejected_files == 1,
              "a file whose value no longer matches its checksum is refused");
    }
    {
        std::ofstream(file, std::ios::binary | std::ios::trunc).write(raw.data(), raw.size() / 2);
        DawnBlobCache reader(dir.string());
        check(load(reader, key).empty() && reader.stats().rejected_files == 1,
              "a truncated file is refused");
    }
    {
        // Another key's entry under this key's name: the key stored inside
        // differs, so it is not handed out.
        std::ofstream(file, std::ios::binary | std::ios::trunc).write(raw.data(), raw.size());
        const auto other = bytes("key-d");
        const fs::path other_file = dir / DawnBlobCache::file_name(other.data(), other.size());
        fs::copy_file(file, other_file, fs::copy_options::overwrite_existing);
        DawnBlobCache reader(dir.string());
        check(load(reader, other).empty() && reader.stats().rejected_files == 1,
              "a file holding another key is refused");
        check(load(reader, key) == value, "the intact file still loads");
    }
    std::error_code ec;
    fs::remove_all(dir, ec);
}

void unwritable_directory_falls_back_to_memory() {
    const fs::path blocker = fresh_dir("blocker");
    std::ofstream(blocker) << "a file where the directory would go";
    DawnBlobCache cache((blocker / "sub").string());
    const auto key = bytes("key-e"), value = bytes("v");
    cache.store(key.data(), key.size(), value.data(), value.size());
    check(load(cache, key) == value && cache.stats().disk_writes == 0,
          "a directory that cannot be made leaves a working memory store");
    std::error_code ec;
    fs::remove(blocker, ec);
}

void namespaces_name_every_producer_field() {
    gpu_runtime::detail::DawnCacheIdentity base{"1.1", "158", "5", "apple:0", "m5:0",
                                                "metal-3", "driver 1", "26B131"};
    const std::string reference = gpu_runtime::detail::dawn_cache_namespace(base);
    std::string gpu_runtime::detail::DawnCacheIdentity::* fields[] = {
        &gpu_runtime::detail::DawnCacheIdentity::dawn_version,
        &gpu_runtime::detail::DawnCacheIdentity::skia_milestone,
        &gpu_runtime::detail::DawnCacheIdentity::backend,
        &gpu_runtime::detail::DawnCacheIdentity::vendor,
        &gpu_runtime::detail::DawnCacheIdentity::device,
        &gpu_runtime::detail::DawnCacheIdentity::architecture,
        &gpu_runtime::detail::DawnCacheIdentity::driver,
        &gpu_runtime::detail::DawnCacheIdentity::os_build};
    int distinct = 0;
    for (auto field : fields) {
        auto changed = base;
        changed.*field += "x";
        if (gpu_runtime::detail::dawn_cache_namespace(changed) != reference) ++distinct;
    }
    check(distinct == 8, "a change to any producer field changes the namespace");
    check(!gpu_runtime::detail::os_build_identity().empty(), "the OS build is known");
}

void namespaces_never_share_entries() {
    DawnBlobCache cache("");
    auto* old_driver = cache.scope("driver-1");
    auto* new_driver = cache.scope("driver-2");
    check(cache.scope("driver-1") == old_driver, "a namespace keeps one scope");
    const auto key = bytes("same dawn key"), value = bytes("msl from driver 1");
    old_driver->store(key.data(), key.size(), value.data(), value.size());
    check(new_driver->load(key.data(), key.size(), nullptr, 0) == 0,
          "another namespace does not see the entry under the same Dawn key");
    check(old_driver->load(key.data(), key.size(), nullptr, 0) == value.size(),
          "its own namespace does");
}

void an_oversized_file_is_refused_unread() {
    const fs::path dir = fresh_dir("oversized");
    fs::create_directories(dir);
    const auto key = bytes("key-big");
    const fs::path file = dir / DawnBlobCache::file_name(key.data(), key.size());
    {
        std::ofstream out(file, std::ios::binary);
        out.seekp(static_cast<std::streamoff>(DawnBlobCache::kMaxValueBytes + 4096));
        out.put('x');
    }
    DawnBlobCache cache(dir.string());
    check(load(cache, key).empty() && cache.stats().oversized_files == 1,
          "a file larger than any entry is refused before it is read");
    std::error_code ec;
    fs::remove_all(dir, ec);
}

void an_oversized_value_is_refused_before_allocation() {
    DawnBlobCache cache("");
    const auto key = bytes("key-huge");
    const std::uint8_t one = 1;
    // The size is a lie: store must refuse on size alone, never reading or copying it.
    cache.store(key.data(), key.size(), &one, DawnBlobCache::kMaxValueBytes + 1);
    check(cache.load(key.data(), key.size(), nullptr, 0) == 0,
          "a value over the entry limit is not stored");
}

void an_oversized_key_is_refused_before_allocation() {
    DawnBlobCache cache("");
    const std::uint8_t one = 1;
    cache.store(&one, DawnBlobCache::kMaxKeyBytes + 1, &one, 1);
    check(cache.load(&one, DawnBlobCache::kMaxKeyBytes + 1, nullptr, 0) == 0,
          "a key over the limit is neither stored nor loaded");
}

void tiny_entries_are_charged_their_overhead() {
    // A budget of 2 KB holds 2048 one-byte values by payload alone, but only
    // a handful once each entry pays for its key and map node.
    DawnBlobCache cache("", {2048, 1u << 20});
    int kept = 0;
    for (int i = 0; i < 100; ++i) {
        char k[9];
        std::snprintf(k, sizeof k, "key%05d", i);
        const std::uint8_t v = 1;
        cache.store(reinterpret_cast<const std::uint8_t*>(k), 8, &v, 1);
        if (cache.load(reinterpret_cast<const std::uint8_t*>(k), 8, nullptr, 0) == 1) ++kept;
    }
    check(kept > 0 && kept <= 2048 / 64,
          "one-byte entries stop well short of the payload count once overhead is charged");
}

void the_directory_is_private_and_left_tidy() {
    const fs::path dir = fresh_dir("tidy");
    fs::create_directories(dir);
    const fs::path stale = dir / "abc.bin.tmp.1.0";
    const fs::path fresh = dir / "abc.bin.tmp.2.0";
    std::ofstream(stale) << "left by a killed writer";
    std::ofstream(fresh) << "a writer still working";
    fs::last_write_time(stale, fs::file_time_type::clock::now() - std::chrono::hours(1));
    DawnBlobCache cache(dir.string());
    const auto key = bytes("key-tidy"), value = bytes("v");
    cache.store(key.data(), key.size(), value.data(), value.size());
    check(!fs::exists(stale), "an old temporary file is removed");
    check(fs::exists(fresh), "a recent one is left for its writer");
#if !defined(_WIN32)
    // POSIX permission bits. Windows reports every bit set whatever the ACL
    // says, so this check cannot tell a private directory from a public one
    // there.
    const auto perms = fs::status(dir).permissions();
    check((perms & (fs::perms::group_all | fs::perms::others_all)) == fs::perms::none,
          "the directory is closed to other users");
#endif
    std::error_code ec;
    fs::remove_all(dir, ec);
}

void the_first_stored_value_is_kept() {
    const fs::path dir = fresh_dir("first");
    const auto key = bytes("key-first"), first = bytes("first"), second = bytes("second");
    {
        DawnBlobCache one(dir.string());
        one.store(key.data(), key.size(), first.data(), first.size());
    }
    {
        DawnBlobCache other(dir.string());
        other.store(key.data(), key.size(), second.data(), second.size());
        check(other.stats().disk_writes == 0, "a second process does not replace the file");
    }
    DawnBlobCache reader(dir.string());
    check(load(reader, key) == first, "the first value is the one on disk");
    std::error_code ec;
    fs::remove_all(dir, ec);
}

// The same WGSL compiled on two devices: the first device stores Dawn's parse,
// and the second loads it instead of parsing again.
constexpr const char* kShader = R"(
@vertex fn vs(@builtin(vertex_index) i : u32) -> @builtin(position) vec4f {
    let p = array(vec2f(-1.0, -1.0), vec2f(3.0, -1.0), vec2f(-1.0, 3.0));
    return vec4f(p[i], 0.0, 1.0);
}
@fragment fn fs() -> @location(0) vec4f { return vec4f(0.25, 0.5, 0.75, 1.0); }
)";

// Set when the device part found no adapter. The rest of the test still runs,
// and the process then exits with the skip code (CTest SKIP_RETURN_CODE), so a
// machine with no adapter reports Skipped and never Passed.
bool device_part_skipped = false;
constexpr int kSkipExitCode = 77;

bool adapter_required() {
    return std::getenv("VELLUM_REQUIRE_GPU") != nullptr ||
           std::getenv("GPU_RUNTIME_REQUIRE_ADAPTER") != nullptr;
}

// Why offscreen_device() produced no device. Only NoAdapter may become a skip:
// a failure to set up a device on a machine that has an adapter is a real
// failure, and a skip would hide it.
enum class DeviceOutcome { Ready, NoAdapter, SetupFailed };

std::unique_ptr<gpu_runtime::GpuSurface> offscreen_device(DeviceOutcome& outcome) {
    outcome = DeviceOutcome::SetupFailed;
    // Test hooks: pretend the machine has no adapter, or has one whose setup
    // fails, so every outcome can be proven on a machine that has an adapter.
    if (std::getenv("VELLUM_TEST_NO_GPU_ADAPTER") != nullptr) {
        outcome = DeviceOutcome::NoAdapter;
        return nullptr;
    }
    if (std::getenv("VELLUM_TEST_GPU_SETUP_FAILURE") != nullptr) return nullptr;
#if defined(GPU_RUNTIME_HOST_OWNS_DAWN_PROCS)
    // A host-owned build installs no Dawn procs by itself; this test is the host.
    static const bool bootstrapped = [] {
        std::string error;
        const bool ok = gpu_runtime::register_native_dawn_bootstrap("com.example.blob-cache-test", &error);
        if (!ok) std::fprintf(stderr, "FAIL: the host's Dawn bootstrap failed: %s\n", error.c_str());
        return ok;
    }();
    if (!bootstrapped) {
        ++failures;
        return nullptr;
    }
#endif
    auto surface = gpu_runtime::GpuSurface::create_dawn();
    gpu_runtime::GpuSurface::Config config{};
    config.width = 64;
    config.height = 64;
    config.native_surface_handle = nullptr;
    if (!surface) return nullptr;
    if (!surface->initialize(config)) {
        // The surface records how far initialize() got: the instance exists
        // and the adapter request is the stage that never completed.
        const auto timings = surface->startup_timings();
        if (timings.instance_ms >= 0.0 && timings.adapter_ms < 0.0) {
            outcome = DeviceOutcome::NoAdapter;
        }
        return nullptr;
    }
    outcome = DeviceOutcome::Ready;
    return surface;
}

bool compile(gpu_runtime::GpuSurface& surface) {
    auto* device = static_cast<wgpu::Device*>(surface.dawn_device_handle());
    if (!device || !*device) return false;
    wgpu::ShaderSourceWGSL wgsl{};
    wgsl.code = kShader;
    wgpu::ShaderModuleDescriptor desc{};
    desc.nextInChain = &wgsl;
    return static_cast<bool>(device->CreateShaderModule(&desc));
}

void a_second_device_reuses_the_first_devices_work() {
    DeviceOutcome outcome = DeviceOutcome::SetupFailed;
    auto first = offscreen_device(outcome);
    if (!first) {
        if (outcome != DeviceOutcome::NoAdapter) {
            check(false, "GPU setup failed with an adapter present");
            return;
        }
        if (adapter_required()) {
            check(false, "no GPU adapter, and an adapter is required "
                         "(VELLUM_REQUIRE_GPU or GPU_RUNTIME_REQUIRE_ADAPTER is set)");
            return;
        }
        std::puts("dawn_blob_cache_test: no GPU adapter; device part skipped");
        device_part_skipped = true;
        return;
    }
    auto& cache = DawnBlobCache::process();
    const auto before = cache.stats();
    check(compile(*first), "the first device compiles the shader");
    const auto stored = cache.stats();
    check(stored.stores > before.stores, "the first device stores its shader work");
    first.reset();

    auto second = offscreen_device(outcome);
    check(second != nullptr, "a second device comes up");
    if (!second) return;
    check(compile(*second), "the second device compiles the shader");
    const auto after = cache.stats();
    check(after.memory_hits > stored.memory_hits, "the second device loads the stored work");
    check(after.misses == stored.misses, "the second device misses nothing the first stored");
}

} // namespace

int main() {
    // The process store reads its directory once; this run keeps it in memory.
    set_env("VELLUM_GPU_CACHE_DIR", "off");
    a_second_device_reuses_the_first_devices_work();
    memory_round_trip();
    namespaces_name_every_producer_field();
    namespaces_never_share_entries();
    an_oversized_file_is_refused_unread();
    an_oversized_value_is_refused_before_allocation();
    an_oversized_key_is_refused_before_allocation();
    tiny_entries_are_charged_their_overhead();
    the_directory_is_private_and_left_tidy();
    the_first_stored_value_is_kept();
    disk_survives_a_new_store();
    refuses_altered_files();
    unwritable_directory_falls_back_to_memory();
    if (failures) {
        std::fprintf(stderr, "dawn_blob_cache_test: %d failure(s)\n", failures);
        return 1;
    }
    if (device_part_skipped) {
        std::printf("dawn_blob_cache_test: skipped the device part\n");
        return kSkipExitCode;
    }
    std::printf("dawn_blob_cache_test: ok\n");
    return 0;
}
