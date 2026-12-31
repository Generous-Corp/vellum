// The files of an application host, on whichever script engine and platform it
// uses. CMake builds this file against each of them.
#include "application_files.hpp"
#include "atomic_file.hpp"

#if defined(_WIN32)
#define NOMINMAX
#include <windows.h>
#include <aclapi.h>
#include <sddl.h>
#elif defined(__APPLE__)
#include <sys/acl.h>
#include <sys/stat.h>
#include <unistd.h>
#else
#include <sys/stat.h>
#include <sys/xattr.h>
#include <unistd.h>
#endif

#include <algorithm>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <memory>
#include <random>
#include <string>
#include <string_view>

namespace {

namespace files = vellum::app_host;
namespace fs = std::filesystem;
using vellum::authoring::JsApplication;
using vellum::authoring::JsApplicationOptions;
using vellum::authoring::RenderedApplication;

bool ok = true;

bool expect(bool condition, std::string_view message, std::string_view detail = {}) {
    if (!condition) {
        std::cerr << "FAILED: " << message << (detail.empty() ? "" : ": ") << detail << '\n';
        ok = false;
    }
    return condition;
}

// An application whose state is one text, shown as its only node.
constexpr std::string_view kBundle = R"JS(
let state = "start";
const tree = () => JSON.stringify({ protocol: "vellum.authoring-host.v1", tree: {
  type: "text", id: "state", style: { width: 100, height: 20 }, children: [
    { type: "text-run", id: "state/run", text: state.slice(0, 40), children: [] }] } });
globalThis.__vellum = {
  protocol: "vellum.authoring-host.v1", renderJSON: tree, pumpJSON: tree, isDirty: () => false,
  dispatchJSON(request) { state = JSON.parse(request).payload; return tree(); },
  snapshotStateJSON: () => JSON.stringify({ state }),
  restoreStateJSON(text) { state = JSON.parse(text).state; return tree(); },
};
)JS";

struct App final {
    std::unique_ptr<JsApplication> application;
    RenderedApplication rendered;
    std::string error;

    App() {
        application = JsApplication::create(kBundle, &error);
        expect(application != nullptr && application->render(rendered, &error), "the application starts", error);
    }
    void set(std::string_view state) {
        expect(application->dispatch("set", "\"" + std::string(state) + "\"", rendered, &error),
               "the state changes", error);
    }
    bool persist(const fs::path& path) { return files::persist_state(*application, path, &error); }
    bool restore(const fs::path& path) {
        return files::restore_persisted_state(*application, rendered, path, &error);
    }
    [[nodiscard]] std::string shown() const {
        const auto* node = vellum::graphics::find_node(rendered.scene, "state");
        return node == nullptr ? std::string() : node->text;
    }
    void refused(bool done, std::string_view reason, std::string_view message) const {
        expect(!done && error.find(reason) != std::string::npos, message, error);
    }
};

void write(const fs::path& path, std::string_view contents) {
    std::ofstream(path, std::ios::binary) << contents;
}

std::string read(const fs::path& path) {
    std::string contents;
    return files::read_file(path, contents) ? contents : std::string("unreadable");
}

std::ptrdiff_t entries(const fs::path& directory) {
    return std::distance(fs::directory_iterator(directory), fs::directory_iterator());
}

void state(const fs::path& root) {
    App app;
    expect(app.persist({}) && app.restore({}) && app.shown() == "start", "no path means no file", app.error);
    // Two missing directories, one with a name outside ASCII.
    const auto path = root / "new" / fs::path(u8"\u00e4\u65e5") / "state.json";
    expect(app.restore(path) && app.shown() == "start", "a missing file changes nothing", app.error);
    app.set("one");
    expect(app.persist(path) && read(path) == R"({"state":"one"})", "the state is written", app.error);
    fs::permissions(path, fs::perms::owner_read | fs::perms::owner_write | fs::perms::group_read);
    const auto permissions = fs::status(path).permissions();
    app.set("two");
    expect(app.persist(path) && read(path) == R"({"state":"two"})", "and replaced", app.error);
    expect(fs::status(path).permissions() == permissions, "with the permissions it had");
    expect(entries(path.parent_path()) == 1, "and nothing is left beside it");

    App next;
    expect(next.restore(path) && next.shown() == "two", "another run restores it", next.error);
    write(path, "{");
    expect(!next.restore(path) && !next.error.empty(), "a damaged file is refused");
    write(path, "");
    next.refused(next.restore(path), "could not read persisted state", "and so is an empty one");
    write(path, std::string(16U * 1024U * 1024U + 1U, ' '));
    next.refused(next.restore(path), "not a regular file within 16 MiB", "and one that is too large");

    const auto directory = root / "directory";
    fs::create_directories(directory / "content");
    next.refused(next.restore(directory), "not a regular file", "a directory holds no state");
    next.refused(next.persist(directory), "could not atomically write", "and is not replaced");
    expect(fs::exists(directory / "content"), "nor emptied");
    expect(entries(root) == 2, "and nothing is left beside it either");
    write(root / "file", "x");
    next.refused(next.persist(root / "file" / "state.json"), "could not create", "a file is no directory");
}

// A list no directory hands down: it lets one more account read the file.
#if defined(_WIN32)
bool restrict_access(const fs::path& path) {
    PSECURITY_DESCRIPTOR rules = nullptr;
    PACL list = nullptr;
    BOOL present = FALSE;
    BOOL defaulted = FALSE;
    const bool set =
        ConvertStringSecurityDescriptorToSecurityDescriptorW(L"D:P(A;;FA;;;WD)(A;;FR;;;LG)", SDDL_REVISION_1, &rules,
                                                             nullptr) != 0 &&
        GetSecurityDescriptorDacl(rules, &present, &list, &defaulted) != 0 &&
        SetNamedSecurityInfoW(const_cast<wchar_t*>(path.c_str()), SE_FILE_OBJECT,
                              DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION, nullptr, nullptr,
                              list, nullptr) == ERROR_SUCCESS;
    LocalFree(rules);
    return set;
}
std::string access_list(const fs::path& path) {
    PSECURITY_DESCRIPTOR rules = nullptr;
    LPSTR text = nullptr;
    if (GetNamedSecurityInfoW(path.c_str(), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION, nullptr, nullptr, nullptr,
                              nullptr, &rules) != ERROR_SUCCESS ||
        ConvertSecurityDescriptorToStringSecurityDescriptorA(rules, SDDL_REVISION_1, DACL_SECURITY_INFORMATION, &text,
                                                             nullptr) == 0) {
        return {};
    }
    std::string result(text);
    LocalFree(text);
    LocalFree(rules);
    // Whether Windows worked the list out itself is no rule.
    if (const auto automatic = result.find("AI("); automatic != std::string::npos) result.erase(automatic, 2U);
    return result;
}
#elif defined(__APPLE__)
bool restrict_access(const fs::path& path) {
    acl_t list = acl_from_text("!#acl 1\ngroup:ABCDEFAB-CDEF-ABCD-EFAB-CDEF0000000C:everyone:12:deny:execute\n");
    const bool set = list != nullptr && acl_set_file(path.c_str(), ACL_TYPE_EXTENDED, list) == 0;
    acl_free(list);
    return set;
}
std::string access_list(const fs::path& path) {
    acl_t list = acl_get_file(path.c_str(), ACL_TYPE_EXTENDED);
    if (list == nullptr) return {};
    char* text = acl_to_text(list, nullptr);
    std::string result(text == nullptr ? "" : text);
    acl_free(text);
    acl_free(list);
    return result;
}
#else
// The owner may read and write, account 12345 may read, nobody else anything.
bool restrict_access(const fs::path& path) {
    const unsigned char list[] = {2, 0, 0, 0,  //
                                  1, 0, 6, 0, 0xFF, 0xFF, 0xFF, 0xFF, 2, 0, 4, 0, 0x39, 0x30, 0, 0,
                                  4, 0, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF, 16, 0, 4, 0, 0xFF, 0xFF, 0xFF, 0xFF,
                                  32, 0, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF};
    return setxattr(path.c_str(), "system.posix_acl_access", list, sizeof(list), 0) == 0;
}
std::string access_list(const fs::path& path) {
    std::string list(4096U, '\0');
    const auto size = getxattr(path.c_str(), "system.posix_acl_access", list.data(), list.size());
    list.resize(size < 0 ? 0U : static_cast<std::size_t>(size));
    return list;
}
#endif

void replacement(const fs::path& root) {
    const auto directory = root / "replacement";
    fs::create_directories(directory);
    const auto path = directory / "state";
    write(path, "old");
    const std::string inherited = access_list(path);
    expect(restrict_access(path), "the file gets an access control list");
    const std::string list = access_list(path);
    expect(!list.empty() && list != inherited, "which is its own", list);
    expect(files::replace_file(path, "new") && read(path) == "new", "a file with a list is replaced");
    expect(access_list(path) == list, "and keeps the list", access_list(path));

    // Somebody else's file has the first name.
    write(directory / "state.1.tmp", "theirs");
    std::uint32_t next = 0;
    expect(files::replace_file(path, "newer", [&next] { return ++next; }) && read(path) == "newer" && next == 2U,
           "a name that is taken is passed over");
    expect(!files::replace_file(path, "newest", [] { return 1U; }) && read(path) == "newer",
           "without a free name nothing is replaced");
    expect(read(directory / "state.1.tmp") == "theirs", "and the other file stays as it was");
    expect(entries(directory) == 2, "and nothing else is left there");

#if !defined(_WIN32)
    // Root may give a file to any group, everybody else only to their own.
    gid_t groups[64];
    const int count = getgroups(64, groups);
    for (int index = 0; index < count; ++index) {
        if (::chown(path.c_str(), static_cast<uid_t>(-1), groups[index]) != 0) continue;
        struct stat old {};
        struct stat now {};
        expect(::stat(path.c_str(), &old) == 0 && files::replace_file(path, "group") &&
                   ::stat(path.c_str(), &now) == 0 && now.st_gid == old.st_gid,
               "the file keeps its group");
    }
#endif
}

// A PNG of two by one pixels and its SHA-256.
constexpr std::string_view kPng =
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAABCAYAAAD0In+KAAAADklEQVR42mNQaPj/H4QBFHsFPaCR9roAAAAASUVORK5CYII=";
constexpr std::string_view kHash = "2857c9301052f39260ca1e40284bac4cd0df8f3d24b826d0a4fc1c994c80abb5";
// The headers of one with 16384 by 16384 pixels and one with 8193 by 1.
constexpr std::string_view kHuge = "iVBORw0KGgoAAAANSUhEUgAAQAAAAEAACAYAAACpyBCE";
constexpr std::string_view kWide = "iVBORw0KGgoAAAANSUhEUgAAIAEAAAABCAYAAACZiUte";

std::string catalog(std::string_view hash, std::string_view png) {
    return "{\"" + std::string(hash) + "\":\"" + std::string(png) + "\"}";
}

void images(const fs::path& root) {
    const auto bundle = root / "app.js";
    const auto sidecar = root / "app.js.images.json";
    JsApplicationOptions options;
    std::string error;
    expect(files::load_bundle_images(bundle, options, error) && options.images.empty(),
           "a bundle needs no images", error);
    write(sidecar, "{}");
    expect(files::load_bundle_images(bundle, options, error) && options.images.empty(),
           "and may name none", error);
    write(sidecar, catalog(kHash, kPng));
    expect(files::load_bundle_images(bundle, options, error) && options.images.size() == 1U &&
               options.images[0] != nullptr,
           "an image is loaded", error);

    const std::string png(kPng);
    const struct { std::string text; std::string_view reason; } refused[] = {
        {"[]", "must be a JSON object"},
        {"{", "must be a JSON object"},
        {"", "must be a JSON object"},
        {"{\"" + std::string(kHash) + "\":1}", "is not base64"},
        {catalog(kHash, png.substr(0, png.size() - 1U)), "is not base64"},
        {catalog(kHash, "\\n" + png.substr(1)), "is not base64"},
        {catalog(kHash, "=" + png.substr(1)), "is not base64"},
        {catalog(kHash, "-" + png.substr(1)), "is not base64"},
        {catalog(kHash, ""), "invalid header"},
        {catalog(kHash, "QUJD"), "invalid header"},
        {catalog(kHash, kHuge), "exceeds the decoded size limit"},
        {catalog(kHash, kWide), "exceeds the decoded size limit"},
        {catalog("name", kPng), "must be a SHA-256 content hash"},
        {catalog(std::string(64, '0'), kPng), "hash to"},
    };
    for (const auto& [text, reason] : refused) {
        options.images.clear();
        write(sidecar, text);
        expect(!files::load_bundle_images(bundle, options, error) && error.find(reason) != std::string::npos,
               reason, error + " for " + text.substr(0, 90));
        expect(options.images.empty(), "a refused image is not kept");
    }
}

}  // namespace

int main() {
    const auto root = fs::temp_directory_path() /
        ("vellum-application-files-" + std::to_string(std::random_device{}()));
    fs::create_directories(root);
    state(root);
    replacement(root);
    images(root);
    std::error_code ignored;
    fs::remove_all(root, ignored);
    return ok ? 0 : 1;
}
