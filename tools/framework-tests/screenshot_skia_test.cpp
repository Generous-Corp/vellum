// The built-in Skia raster screenshot backend on Linux and Windows. With no host provider
// registered, render_to_png / render_to_file / render_to_rgba must produce a real frame of a
// known view, a registered provider must still win for PNG, and degenerate sizes must be
// refused rather than cast to integers. Without screenshot_skia.cpp in the view-core closure
// these entry points return nothing and every check below fails.
#include <vellum/canvas/canvas.hpp>
#include <vellum/view/screenshot.hpp>
#include <vellum/view/screenshot_compare.hpp>
#include <vellum/view/view.hpp>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <limits>
#include <random>
#include <system_error>
#include <string>
#include <vector>

#if defined(_WIN32)
#include <windows.h>
#include <aclapi.h>
#else
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace {

namespace canvas = vellum::canvas;
namespace view = vellum::view;

constexpr uint32_t kSize = 32;
constexpr uint32_t kMark = 8;

// Red marker in the top-left corner only, on the backend's dark background.
class CornerMark final : public view::View {
public:
    void paint(canvas::Canvas& target) override {
        target.set_fill_color(canvas::Color::rgba8(255, 0, 0));
        target.fill_rect(0, 0, static_cast<float>(kMark), static_cast<float>(kMark));
    }
};

class Blank final : public view::View {};

int failures = 0;

void expect(bool ok, const std::string& what) {
    if (!ok) {
        std::fprintf(stderr, "FAIL: %s\n", what.c_str());
        ++failures;
    }
}

struct Pixel {
    uint8_t r, g, b, a;
};

Pixel at(const std::vector<uint8_t>& px, uint32_t w, uint32_t x, uint32_t y) {
    const uint8_t* p = &px[(static_cast<size_t>(y) * w + x) * 4];
    return {p[0], p[1], p[2], p[3]};
}

bool is_red(Pixel p) { return p.r > 200 && p.g < 60 && p.b < 60; }
bool is_background(Pixel p) { return p.r == 30 && p.g == 30 && p.b == 46 && p.a == 255; }

void check_rgba(float scale) {
    const uint32_t side = static_cast<uint32_t>(kSize * scale);
    const std::string tag = "rgba scale " + std::to_string(scale) + ": ";
    CornerMark mark;
    uint32_t w = 0, h = 0;
    const auto px = view::render_to_rgba(mark, kSize, kSize, scale, &w, &h);
    expect(w == side && h == side, tag + "reports the scaled dimensions");
    expect(px.size() == static_cast<size_t>(side) * side * 4, tag + "buffer is width*height*4");
    if (px.size() != static_cast<size_t>(side) * side * 4) return;
    const uint32_t inset = static_cast<uint32_t>(2 * scale);
    expect(is_red(at(px, side, inset, inset)), tag + "the marker is in the top-left corner");
    expect(is_background(at(px, side, side - inset - 1, side - inset - 1)),
           tag + "the opposite corner is the background");
    expect(is_background(at(px, side, inset, side - inset - 1)),
           tag + "the bottom-left corner is the background");
    expect(is_background(at(px, side, side - inset - 1, inset)),
           tag + "the top-right corner is the background");
}

void check_png() {
    CornerMark mark;
    const auto png = view::render_to_png(mark, kSize, kSize, 1.0f);
    const auto meta = view::inspect_png_metadata(png);
    expect(meta.valid && meta.width == kSize && meta.height == kSize,
           "png: a valid PNG of the requested dimensions");
    const auto stats = view::analyze_screenshot_content(png);
    expect(stats.valid && stats.width == kSize && stats.height == kSize,
           "png: the pixels decode at the requested dimensions");
    // 64 marked pixels of 1024, over one background color.
    const double expected = static_cast<double>(kMark * kMark) / (kSize * kSize);
    expect(stats.valid && stats.unique_colors == 2, "png: exactly the marker and the background");
    expect(stats.valid && std::fabs(stats.non_background_coverage - expected) < 1e-6,
           "png: the marker covers its share of the frame");

    Blank blank;
    const auto blank_stats =
        view::analyze_screenshot_content(view::render_to_png(blank, kSize, kSize, 1.0f));
    expect(blank_stats.valid && blank_stats.unique_colors == 1 &&
               blank_stats.non_background_coverage == 0.0,
           "png: a blank view is one flat color (control)");

    const auto again = view::render_to_png(mark, kSize, kSize, 1.0f);
    expect(again == png, "png: the same view encodes to the same bytes");

    const auto scaled = view::inspect_png_metadata(view::render_to_png(mark, kSize, kSize, 2.0f));
    expect(scaled.valid && scaled.width == kSize * 2 && scaled.height == kSize * 2,
           "png: scale 2 doubles the dimensions");
}

// ---- BEGIN fixture directory ----
// Root directory the fixtures are created under. CTest passes the test's own build-tree
// directory as argv[1]; the system temp directory is never used.
std::filesystem::path fixture_root;

// Stops the run at once: a fixture that cannot be made private must not be written to.
[[noreturn]] void fatal(const std::string& what) {
    std::fprintf(stderr, "FATAL: %s\n", what.c_str());
    std::fflush(stderr);
    std::exit(2);
}

std::string random_suffix() {
    static std::random_device device;
    static std::mt19937_64 rng((static_cast<uint64_t>(device()) << 32) ^ device());
    return std::to_string(rng());
}

#if defined(_WIN32)

// The current user's SID (TokenUser), used both as the owner we set and the owner we verify.
struct UserSid {
    std::vector<unsigned char> buffer;
    PSID sid = nullptr;
    UserSid() {
        HANDLE token = nullptr;
        if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) fatal("OpenProcessToken failed");
        DWORD size = 0;
        GetTokenInformation(token, TokenUser, nullptr, 0, &size);
        buffer.resize(size);
        const BOOL got = GetTokenInformation(token, TokenUser, buffer.data(), size, &size);
        CloseHandle(token);
        if (!got) fatal("GetTokenInformation failed");
        sid = reinterpret_cast<TOKEN_USER*>(buffer.data())->User.Sid;
    }
};

// Security attributes with the TokenUser SID as explicit owner and an owner-only DACL that is
// protected from inheritance. Not copyable: the attributes point into this object.
struct OwnerOnlyDacl {
    std::vector<unsigned char> acl_buffer;
    SECURITY_DESCRIPTOR descriptor{};
    SECURITY_ATTRIBUTES attributes{};

    explicit OwnerOnlyDacl(PSID sid) {
        const DWORD acl_size = sizeof(ACL) + sizeof(ACCESS_ALLOWED_ACE) + GetLengthSid(sid);
        acl_buffer.resize(acl_size);
        auto* acl = reinterpret_cast<PACL>(acl_buffer.data());
        if (!InitializeAcl(acl, acl_size, ACL_REVISION)) fatal("InitializeAcl failed");
        if (!AddAccessAllowedAceEx(acl, ACL_REVISION, CONTAINER_INHERIT_ACE | OBJECT_INHERIT_ACE,
                                   FILE_ALL_ACCESS, sid)) {
            fatal("AddAccessAllowedAceEx failed");
        }
        if (!InitializeSecurityDescriptor(&descriptor, SECURITY_DESCRIPTOR_REVISION) ||
            !SetSecurityDescriptorOwner(&descriptor, sid, FALSE) ||
            !SetSecurityDescriptorDacl(&descriptor, TRUE, acl, FALSE) ||
            !SetSecurityDescriptorControl(&descriptor, SE_DACL_PROTECTED, SE_DACL_PROTECTED)) {
            fatal("could not build the owner-only security descriptor");
        }
        attributes.nLength = sizeof(attributes);
        attributes.lpSecurityDescriptor = &descriptor;
        attributes.bInheritHandle = FALSE;
    }
    OwnerOnlyDacl(const OwnerOnlyDacl&) = delete;
    OwnerOnlyDacl& operator=(const OwnerOnlyDacl&) = delete;
};

struct FileId {
    DWORD volume = 0, index_high = 0, index_low = 0;
    bool operator==(const FileId& o) const {
        return volume == o.volume && index_high == o.index_high && index_low == o.index_low;
    }
};

// Opens an existing directory without following a reparse point and without
// FILE_SHARE_DELETE, so while the handle is open nobody can rename or delete the directory.
// Returns INVALID_HANDLE_VALUE when it does not exist; a reparse point or non-directory is fatal.
HANDLE open_pinned(const std::filesystem::path& dir, FileId* id) {
    HANDLE h = CreateFileW(dir.c_str(), FILE_LIST_DIRECTORY | READ_CONTROL,
                           FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING,
                           FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (h == INVALID_HANDLE_VALUE) return h;
    BY_HANDLE_FILE_INFORMATION info{};
    if (!GetFileInformationByHandle(h, &info)) fatal("GetFileInformationByHandle failed");
    if ((info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 ||
        (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) == 0) {
        fatal("reparse point or non-directory in fixture path: " + dir.string());
    }
    if (id) *id = {info.dwVolumeSerialNumber, info.nFileIndexHigh, info.nFileIndexLow};
    return h;
}

// Fatal unless the directory behind the handle is owned by `user`.
void require_owner(HANDLE h, PSID user) {
    PSID owner = nullptr;
    PSECURITY_DESCRIPTOR sd = nullptr;
    const DWORD rc = GetSecurityInfo(h, SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION, &owner, nullptr,
                                     nullptr, nullptr, &sd);
    const bool same = rc == ERROR_SUCCESS && owner && EqualSid(owner, user);
    if (sd) LocalFree(sd);
    if (!same) fatal("fixture directory is not owned by the current user");
}

// Reads the DACL of the directory behind `h` and fails unless every ACCESS_ALLOWED ACE that
// grants a write-class right (add file or subdirectory, delete child or self, change the DACL
// or owner, generic write or all) goes to a trusted SID: the current user, LocalSystem or
// BUILTIN\Administrators. A NULL DACL fails. With `owner_only` the only allowed trustee is the
// current user and the DACL must be protected from inheritance.
void require_trusted_dacl(HANDLE h, PSID user, bool owner_only) {
    PACL acl = nullptr;
    PSECURITY_DESCRIPTOR sd = nullptr;
    if (GetSecurityInfo(h, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION, nullptr, nullptr, &acl, nullptr,
                        &sd) != ERROR_SUCCESS) {
        fatal("cannot read the fixture directory DACL");
    }
    if (!acl) fatal("fixture directory has a NULL DACL");
    unsigned char system_sid[SECURITY_MAX_SID_SIZE], admins_sid[SECURITY_MAX_SID_SIZE];
    DWORD system_len = sizeof(system_sid), admins_len = sizeof(admins_sid);
    if (!CreateWellKnownSid(WinLocalSystemSid, nullptr, system_sid, &system_len) ||
        !CreateWellKnownSid(WinBuiltinAdministratorsSid, nullptr, admins_sid, &admins_len)) {
        fatal("CreateWellKnownSid failed");
    }
    constexpr DWORD kWriteRights = FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY | FILE_DELETE_CHILD | DELETE |
                                   WRITE_DAC | WRITE_OWNER | GENERIC_WRITE | GENERIC_ALL;
    for (DWORD i = 0; i < acl->AceCount; ++i) {
        void* raw = nullptr;
        if (!GetAce(acl, i, &raw)) fatal("GetAce failed");
        const auto* header = static_cast<const ACE_HEADER*>(raw);
        if (header->AceType == ACCESS_DENIED_ACE_TYPE) continue;
        if (header->AceType != ACCESS_ALLOWED_ACE_TYPE) fatal("unexpected ACE type in the fixture DACL");
        const auto* ace = static_cast<const ACCESS_ALLOWED_ACE*>(raw);
        PSID trustee = const_cast<DWORD*>(&ace->SidStart);
        const bool is_user = EqualSid(trustee, user) != 0;
        if (owner_only) {
            if (!is_user) fatal("fixture directory DACL grants access to another trustee");
        } else if ((ace->Mask & kWriteRights) != 0 && !is_user && !EqualSid(trustee, system_sid) &&
                   !EqualSid(trustee, admins_sid)) {
            fatal("fixture root grants write access to an untrusted SID");
        }
    }
    if (owner_only) {
        SECURITY_DESCRIPTOR_CONTROL control = 0;
        DWORD revision = 0;
        if (!GetSecurityDescriptorControl(sd, &control, &revision) || (control & SE_DACL_PROTECTED) == 0) {
            fatal("fixture directory DACL is not protected from inheritance");
        }
    }
    LocalFree(sd);
}

// Opens `dir` pinned, creating it first (owner-only) when it does not exist.
HANDLE open_or_create_pinned(const std::filesystem::path& dir, OwnerOnlyDacl& dacl, FileId* id) {
    HANDLE h = open_pinned(dir, id);
    if (h != INVALID_HANDLE_VALUE) return h;
    if (!CreateDirectoryW(dir.c_str(), &dacl.attributes) && GetLastError() != ERROR_ALREADY_EXISTS) {
        fatal("could not create " + dir.string());
    }
    h = open_pinned(dir, id);
    if (h == INVALID_HANDLE_VALUE) fatal("could not open " + dir.string());
    return h;
}

// Every directory from the drive root to the child stays open (no FILE_SHARE_DELETE) for the
// whole test; verify() re-opens the child by path and compares volume serial and file index.
struct PrivateDir {
    std::filesystem::path path;
    std::vector<HANDLE> held;
    FileId child_id;
    UserSid user;

    void verify() const {
        FileId now;
        HANDLE h = open_pinned(path, &now);
        if (h == INVALID_HANDLE_VALUE) fatal("fixture directory disappeared");
        require_owner(h, user.sid);
        CloseHandle(h);
        if (!(now == child_id)) fatal("fixture directory was replaced");
    }
    // Closes the child handle, removes the (empty) child while every parent is still held, then
    // closes the parents last. Returns false when the removal failed.
    bool cleanup() {
        bool removed = true;
        if (!held.empty()) {
            CloseHandle(held.back());
            held.pop_back();
            removed = RemoveDirectoryW(path.c_str()) != 0;
        }
        for (auto it = held.rbegin(); it != held.rend(); ++it) CloseHandle(*it);
        held.clear();
        return removed;
    }
};

PrivateDir make_private_dir() {
    PrivateDir out;
    OwnerOnlyDacl dacl(out.user.sid);
    const std::filesystem::path root = fixture_root;
    if (!root.is_absolute() || !root.has_root_directory()) fatal("fixture root is not an absolute path");
    std::filesystem::path cur = root.root_path();
    HANDLE h = open_pinned(cur, nullptr);
    if (h == INVALID_HANDLE_VALUE) fatal("cannot open the drive root");
    out.held.push_back(h);
    const auto rest = root.relative_path();
    for (const auto& part : rest) {
        if (part.empty() || part == ".") continue;
        if (part == "..") fatal("fixture root contains '..'");
        cur /= part;
        out.held.push_back(open_or_create_pinned(cur, dacl, nullptr));
    }
    require_owner(out.held.back(), out.user.sid);
    require_trusted_dacl(out.held.back(), out.user.sid, false);
    for (int attempt = 0; attempt < 100; ++attempt) {
        const auto dir = root / ("vellum-skia-screenshot-" + random_suffix());
        if (CreateDirectoryW(dir.c_str(), &dacl.attributes)) {
            HANDLE child = open_pinned(dir, &out.child_id);
            if (child == INVALID_HANDLE_VALUE) fatal("could not open the fixture directory");
            out.held.push_back(child);
            require_owner(child, out.user.sid);
            require_trusted_dacl(child, out.user.sid, true);
            out.path = dir;
            out.verify();
            return out;
        }
        if (GetLastError() != ERROR_ALREADY_EXISTS) fatal("could not create the fixture directory");
    }
    fatal("could not create a fixture directory");
}

#else

// True when `st` describes a directory the OpenSSH secure_path rules accept as an ancestor:
// owned by the current user or root, and not writable by group or others unless it is
// sticky and root-owned.
bool acceptable_ancestor(const struct stat& st) {
    if (!S_ISDIR(st.st_mode)) return false;
    if (st.st_uid != ::geteuid() && st.st_uid != 0) return false;
    if ((st.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
        return (st.st_mode & S_ISVTX) != 0 && st.st_uid == 0;
    }
    return true;
}

// Audits every component of the absolute path with lstat, from "/" down to and including the
// last one: no symlinks, and every directory passes acceptable_ancestor. The last component is
// created (mode 0700) when missing and must additionally be owned by the current user and not
// writable by group or others. Any failure is fatal. Returns the lstat of the last component.
struct stat audit_path(const std::filesystem::path& absolute_path, bool create_last) {
    if (!absolute_path.is_absolute()) fatal("fixture root is not an absolute path");
    std::filesystem::path cur = absolute_path.root_path();
    std::vector<std::filesystem::path> parts;
    for (const auto& part : absolute_path.relative_path()) {
        if (part.empty() || part == ".") continue;
        if (part == "..") fatal("fixture root contains '..'");
        parts.push_back(part);
    }
    struct stat st {};
    if (::lstat(cur.c_str(), &st) != 0 || !acceptable_ancestor(st)) fatal("'/' failed the path audit");
    for (size_t i = 0; i < parts.size(); ++i) {
        cur /= parts[i];
        const bool last = i + 1 == parts.size();
        if (::lstat(cur.c_str(), &st) != 0) {
            if (errno != ENOENT || !last || !create_last) fatal("cannot lstat " + cur.string());
            if (::mkdir(cur.c_str(), 0700) != 0 && errno != EEXIST) fatal("cannot create " + cur.string());
            if (::lstat(cur.c_str(), &st) != 0) fatal("cannot lstat " + cur.string());
        }
        if (S_ISLNK(st.st_mode)) fatal("symlink in fixture path: " + cur.string());
        if (!acceptable_ancestor(st)) fatal("unsafe directory in fixture path: " + cur.string());
        if (last && (st.st_uid != ::geteuid() || (st.st_mode & (S_IWGRP | S_IWOTH)) != 0)) {
            fatal("fixture root must be owned by the current user and not writable by others");
        }
    }
    return st;
}

bool same_inode(const struct stat& a, const struct stat& b) {
    return a.st_dev == b.st_dev && a.st_ino == b.st_ino;
}

// A private child directory, held open by descriptor so a swap of the root or the child is
// detected: verify() re-checks both against the descriptors taken at creation.
struct PrivateDir {
    std::filesystem::path path;
    std::string name;
    std::filesystem::path root;
    int root_fd = -1;
    int child_fd = -1;
    struct stat root_st {};
    struct stat child_st {};

    void verify() const {
        struct stat now {};
        if (::fstat(root_fd, &now) != 0 || !same_inode(now, root_st) || now.st_uid != ::geteuid() ||
            (now.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
            fatal("fixture root changed");
        }
        struct stat by_path {};
        if (::lstat(root.c_str(), &by_path) != 0 || S_ISLNK(by_path.st_mode) || !same_inode(by_path, root_st)) {
            fatal("fixture root path no longer names the audited directory");
        }
        if (::fstat(child_fd, &now) != 0 || !same_inode(now, child_st) || now.st_uid != ::geteuid() ||
            (now.st_mode & 07777) != 0700) {
            fatal("fixture directory changed");
        }
        if (::fstatat(root_fd, name.c_str(), &by_path, AT_SYMLINK_NOFOLLOW) != 0 ||
            S_ISLNK(by_path.st_mode) || !same_inode(by_path, child_st)) {
            fatal("fixture directory entry no longer names the created directory");
        }
    }
    // Removes the child (and anything left in it), then closes the descriptors. Returns false
    // when the directory is still there.
    bool cleanup() {
        std::error_code ignored;
        std::filesystem::remove_all(path, ignored);
        const bool removed = !std::filesystem::exists(path, ignored);
        if (child_fd >= 0) ::close(child_fd);
        if (root_fd >= 0) ::close(root_fd);
        child_fd = root_fd = -1;
        return removed;
    }
};

// Audits the root path, opens it without following links, and creates the child with mkdirat
// (mode 0700, never reusing a name). Every failure is fatal.
PrivateDir make_private_dir_in(const std::filesystem::path& root) {
    PrivateDir dir;
    dir.root = root;
    const struct stat audited = audit_path(root, true);
    dir.root_fd = ::open(root.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (dir.root_fd < 0) fatal("cannot open the fixture root without following links");
    if (::fstat(dir.root_fd, &dir.root_st) != 0 || !same_inode(dir.root_st, audited)) {
        fatal("fixture root changed while it was opened");
    }
    for (int attempt = 0; attempt < 100; ++attempt) {
        dir.name = "vellum-skia-screenshot-" + random_suffix();
        if (::mkdirat(dir.root_fd, dir.name.c_str(), 0700) == 0) break;
        if (errno != EEXIST) fatal("mkdirat failed");
        dir.name.clear();
    }
    if (dir.name.empty()) fatal("could not create a fixture directory");
    dir.child_fd = ::openat(dir.root_fd, dir.name.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (dir.child_fd < 0 || ::fstat(dir.child_fd, &dir.child_st) != 0) fatal("cannot open the fixture directory");
    dir.path = root / dir.name;
    dir.verify();
    return dir;
}

PrivateDir make_private_dir() { return make_private_dir_in(fixture_root); }

#endif
// ---- END fixture directory ----

void check_file() {
    CornerMark mark;
    const auto expected = view::render_to_png(mark, kSize, kSize, 1.0f);
    PrivateDir fixture = make_private_dir();
    const auto dir = fixture.path;
    const auto path = dir / "frame.png";
    // The product API writes by path, so the descriptor checks bracket every write: a swap of
    // the root or the directory is caught before and after the file is opened for writing.
    fixture.verify();
    const bool wrote = view::render_to_file(mark, kSize, kSize, path.string(), 1.0f);
    fixture.verify();
    expect(wrote, "file: render_to_file reports success");
    std::vector<uint8_t> on_disk;
    {
        std::ifstream in(path, std::ios::binary);
        on_disk.assign(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
    }
    std::error_code ignored;
    std::filesystem::remove(path, ignored);
    expect(!expected.empty() && on_disk == expected, "file: the file holds the PNG render_to_png makes");

    // The parent is a subdirectory of the private directory that is never created.
    const auto missing = dir / "no-such-dir" / "frame.png";
    expect(!view::render_to_file(mark, kSize, kSize, missing.string(), 1.0f),
           "file: an unwritable path reports failure");
    fixture.verify();
    expect(!std::filesystem::exists(dir / "no-such-dir"),
           "file: a failed write does not create the missing parent");
#if defined(__linux__)
    // /dev/full accepts the open and refuses the write, which a buffered stream only reports
    // when it is closed.
    if (std::filesystem::exists("/dev/full")) {
        expect(!view::render_to_file(mark, kSize, kSize, "/dev/full", 1.0f),
               "file: a write error found when the stream closes reports failure");
    }
#endif
    fixture.verify();
    expect(fixture.cleanup(), "file: the fixture directory was removed");
}

std::vector<uint8_t> fixed_provider(view::View&, uint32_t, uint32_t, float, view::ScreenshotBackend) {
    return std::vector<uint8_t>{1, 2, 3};
}

void check_provider_precedence() {
    CornerMark mark;
    view::set_screenshot_provider(fixed_provider);
    expect(view::has_screenshot_provider(), "provider: registration is visible");
    const auto png = view::render_to_png(mark, kSize, kSize, 1.0f);
    expect(png == std::vector<uint8_t>({1, 2, 3}), "provider: a registered provider wins for PNG");
    view::clear_screenshot_provider();
    expect(!view::has_screenshot_provider(), "provider: clearing it takes effect");
    expect(view::inspect_png_metadata(view::render_to_png(mark, kSize, kSize, 1.0f)).valid,
           "provider: with it cleared the built-in backend renders again");
}

void check_degenerate_sizes() {
    CornerMark mark;
    const float nan = std::numeric_limits<float>::quiet_NaN();
    const float inf = std::numeric_limits<float>::infinity();
    uint32_t w = 7, h = 7;
    expect(view::render_to_rgba(mark, 0, kSize, 1.0f, &w, &h).empty() && w == 0 && h == 0,
           "size: zero width is refused and reports 0x0");
    expect(view::render_to_rgba(mark, kSize, kSize, 0.0f, &w, &h).empty(), "size: scale 0 is refused");
    expect(view::render_to_rgba(mark, kSize, kSize, -1.0f, &w, &h).empty(),
           "size: a negative scale is refused");
    expect(view::render_to_rgba(mark, kSize, kSize, nan, &w, &h).empty(), "size: NaN scale is refused");
    expect(view::render_to_rgba(mark, kSize, kSize, inf, &w, &h).empty(),
           "size: infinite scale is refused");
    expect(view::render_to_rgba(mark, kSize, kSize, 1.0e9f, &w, &h).empty(),
           "size: a scale past the signed 32-bit range is refused");
    expect(view::render_to_rgba(mark, kSize, kSize, 0.01f, &w, &h).empty(),
           "size: a scale that rounds a side to zero is refused");
    expect(view::render_to_png(mark, kSize, kSize, nan).empty(), "size: NaN scale gives no PNG");
    expect(view::render_to_png(mark, kSize, kSize, 1.0e9f).empty(),
           "size: an out-of-range scale gives no PNG");
}

}  // namespace

int main(int argc, char** argv) {
    if (argc != 2 || argv[1][0] == '\0') {
        std::fprintf(stderr, "usage: %s <fixture-root-directory>\n", argv[0]);
        return 2;
    }
    fixture_root = std::filesystem::absolute(argv[1]).lexically_normal();
    if (!fixture_root.has_filename()) fixture_root = fixture_root.parent_path();
    view::clear_screenshot_provider();
    expect(!view::has_screenshot_provider(), "no host provider is registered");
    expect(view::raw_rgba_render_available(), "the built-in backend offers raw RGBA");

    check_rgba(1.0f);
    check_rgba(2.0f);
    check_png();
    check_file();
    check_provider_precedence();
    check_degenerate_sizes();

    if (failures != 0) {
        std::fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    return 0;
}
