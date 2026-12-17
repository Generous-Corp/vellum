// The backup an unreadable XmlPropertiesFile makes is written to a file this
// code creates itself: a link planted at the backup name or at the scratch name
// the backup used to be staged under is never written through, an existing
// backup is kept, and no scratch file is left behind.

#include "framework_test.hpp"

#include <vellum/state/xml_properties_file.hpp>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

namespace {

using vellum::state::XmlPropertiesError;
using vellum::state::XmlPropertiesFile;
namespace fs = std::filesystem;

constexpr const char* kBroken = "<PROPERTIES><VALUE name=\"a\"";

struct TempDir {
    fs::path path;
    TempDir() {
        static std::atomic<int> counter{0};
        path = fs::temp_directory_path() /
               ("vellum-xml-backup-" +
                std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()) + "-" +
                std::to_string(counter++));
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

void write(const fs::path& p, const std::string& s) {
    std::ofstream(p, std::ios::binary) << s;
}

std::string slurp(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}

std::size_t partial_files(const fs::path& dir) {
    std::size_t n = 0;
    for (const auto& e : fs::directory_iterator(dir))
        if (e.path().extension() == ".partial")
            ++n;
    return n;
}

FRAMEWORK_TEST(an_unreadable_file_is_backed_up_once_and_leaves_no_scratch_file) {
    TempDir dir;
    const auto file = dir.path / "settings.xml";
    write(file, kBroken);
    XmlPropertiesError error;
    CHECK(!XmlPropertiesFile::load(file, &error).has_value());
    CHECK(error.backup_path == XmlPropertiesFile::backup_path_for(file));
    CHECK(slurp(error.backup_path) == kBroken);
    CHECK(partial_files(dir.path) == 0);
}

FRAMEWORK_TEST(an_existing_backup_is_kept) {
    TempDir dir;
    const auto file = dir.path / "settings.xml";
    write(file, kBroken);
    write(XmlPropertiesFile::backup_path_for(file), "first backup");
    XmlPropertiesError error;
    CHECK(!XmlPropertiesFile::load(file, &error).has_value());
    CHECK(slurp(XmlPropertiesFile::backup_path_for(file)) == "first backup");
    CHECK(partial_files(dir.path) == 0);
}

FRAMEWORK_TEST(a_nul_byte_in_a_name_or_value_is_written_as_a_replacement_character) {
    using Entries = std::vector<XmlPropertiesFile::Entry>;
    const Entries entries = {{std::string("a\0b", 3), std::string("x\0y", 3)}};
    const auto bytes = XmlPropertiesFile::serialize(entries);
    CHECK(bytes.find("name=\"a&#65533;b\"") != std::string::npos);
    CHECK(bytes.find("val=\"x&#65533;y\"") != std::string::npos);
    CHECK(bytes.find("&#0;") == std::string::npos);
    // Reloading keeps the text after the replacement character, in the name and the value.
    const auto back = XmlPropertiesFile::parse(bytes);
    CHECK(back.has_value());
    if (!back)
        return;
    CHECK(back->size() == 1);
    CHECK(back->at(0).first == "a\xEF\xBF\xBD" "b");
    CHECK(back->at(0).second == "x\xEF\xBF\xBD" "y");
}

#ifndef _WIN32
FRAMEWORK_TEST(a_link_at_the_old_scratch_name_is_not_written_through) {
    TempDir dir;
    const auto file = dir.path / "settings.xml";
    const auto victim = dir.path / "victim.txt";
    write(file, kBroken);
    write(victim, "precious");
    auto old_scratch = XmlPropertiesFile::backup_path_for(file);
    old_scratch += ".partial";
    fs::create_symlink(victim, old_scratch);
    XmlPropertiesError error;
    CHECK(!XmlPropertiesFile::load(file, &error).has_value());
    CHECK(slurp(victim) == "precious");
    CHECK(slurp(XmlPropertiesFile::backup_path_for(file)) == kBroken);
}

FRAMEWORK_TEST(a_link_at_the_backup_name_is_not_written_through) {
    TempDir dir;
    const auto file = dir.path / "settings.xml";
    const auto victim = dir.path / "victim.txt";
    write(file, kBroken);
    write(victim, "precious");
    fs::create_symlink(victim, XmlPropertiesFile::backup_path_for(file));
    XmlPropertiesError error;
    CHECK(!XmlPropertiesFile::load(file, &error).has_value());
    CHECK(slurp(victim) == "precious");
    CHECK(error.backup_path.empty());
}

FRAMEWORK_TEST(a_dangling_link_at_the_backup_name_does_not_create_its_target) {
    TempDir dir;
    const auto file = dir.path / "settings.xml";
    const auto target = dir.path / "not-there.txt";
    write(file, kBroken);
    fs::create_symlink(target, XmlPropertiesFile::backup_path_for(file));
    XmlPropertiesError error;
    CHECK(!XmlPropertiesFile::load(file, &error).has_value());
    CHECK(!fs::exists(target));
    CHECK(error.backup_path.empty());
}
#endif

} // namespace

int main() { return framework_test::run_all(); }
