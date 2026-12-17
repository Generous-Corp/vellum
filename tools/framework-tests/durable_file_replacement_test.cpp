// DurableFileReplacement's two durability levels. Both replace the destination
// atomically; only `full` flushes through the drive cache, and a settings
// writer on a UI thread asks for `relaxed` to avoid that cost. The test
// compiles its own copy of durable_file_replacement.cpp so it can read the
// flush counter the implementation keeps for tests.

#include "framework_test.hpp"

#include "durable_file_replacement_test_access.hpp"
#include <vellum/runtime/detail/durable_file_replacement.hpp>

#include <cerrno>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>

#include <unistd.h>

namespace {

namespace fs = std::filesystem;
using vellum::runtime::detail::DurableFileCommitOutcome;
using vellum::runtime::detail::DurableFileDurability;
using vellum::runtime::detail::DurableFileReplacement;
using vellum::runtime::detail::DurableFileReplacementTestAccess;

struct ScratchDirectory {
    fs::path path;
    ScratchDirectory() {
        std::string pattern = (fs::temp_directory_path() / "vellum-durable-file-XXXXXX").string();
        if (::mkdtemp(pattern.data()) == nullptr)
            throw std::runtime_error("mkdtemp failed: " + std::string(std::strerror(errno)));
        path = pattern;
    }
    ~ScratchDirectory() {
        std::error_code ignored;
        fs::remove_all(path, ignored);
    }
};

void write_text(const fs::path& path, const std::string& text) {
    std::ofstream out(path, std::ios::binary);
    out << text;
}

std::string read_text(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}

DurableFileCommitOutcome replace(const fs::path& destination, const std::string& text,
                                 std::optional<DurableFileDurability> durability) {
    auto replacement = DurableFileReplacement::create(destination);
    CHECK(replacement.has_value() && replacement->valid());
    if (!replacement) return DurableFileCommitOutcome::NotReplaced;
    const auto* bytes = reinterpret_cast<const std::uint8_t*>(text.data());
    CHECK(replacement->write_all(std::span<const std::uint8_t>(bytes, text.size())));
    return durability ? replacement->commit(*durability) : replacement->commit();
}

} // namespace

FRAMEWORK_TEST(a_relaxed_commit_replaces_the_file_without_a_drive_cache_flush) {
    ScratchDirectory scratch;
    const fs::path destination = scratch.path / "settings.xml";
    write_text(destination, "old");
    const std::uint64_t before = DurableFileReplacementTestAccess::full_sync_count();
    const auto outcome = replace(destination, "relaxed bytes", DurableFileDurability::relaxed);
    CHECK(outcome != DurableFileCommitOutcome::NotReplaced);
    CHECK(read_text(destination) == "relaxed bytes");
    CHECK(DurableFileReplacementTestAccess::full_sync_count() == before);
}

FRAMEWORK_TEST(a_default_commit_flushes_through_the_drive_cache) {
    ScratchDirectory scratch;
    const fs::path destination = scratch.path / "settings.xml";
    write_text(destination, "old");
    const std::uint64_t before = DurableFileReplacementTestAccess::full_sync_count();
    const auto outcome = replace(destination, "full bytes", std::nullopt);
    CHECK(outcome != DurableFileCommitOutcome::NotReplaced);
    CHECK(read_text(destination) == "full bytes");
    CHECK(DurableFileReplacementTestAccess::full_sync_count() == before + 1);
}

int main() {
    return framework_test::run_all();
}
