#include "atomic_file.hpp"

#if defined(_WIN32)
#define NOMINMAX
#include <windows.h>
#include <aclapi.h>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#if defined(__APPLE__)
#include <sys/acl.h>
#else
#include <sys/xattr.h>
#include <vector>
#endif
#endif

#include <algorithm>
#include <random>
#include <string>
#include <system_error>
#include <utility>

namespace vellum::app_host {
namespace {

enum class Created { yes, taken, failed };

#if defined(_WIN32)

/// A new file that only this object writes.
class NewFile final {
public:
    ~NewFile() { static_cast<void>(close()); }

    /// `replaced` is the file whose access rules the new one gets, if it exists.
    Created create(const std::filesystem::path& path, const std::filesystem::path& replaced) {
        PSECURITY_DESCRIPTOR rules = nullptr;
        const DWORD read = GetNamedSecurityInfoW(replaced.c_str(), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
                                                 nullptr, nullptr, nullptr, nullptr, &rules);
        if (read != ERROR_SUCCESS && read != ERROR_FILE_NOT_FOUND) return Created::failed;
        SECURITY_ATTRIBUTES attributes{sizeof(attributes), rules, FALSE};
        handle_ = CreateFileW(path.c_str(), GENERIC_WRITE, 0, rules == nullptr ? nullptr : &attributes,
                              CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
        const DWORD reason = GetLastError();
        LocalFree(rules);
        if (handle_ != INVALID_HANDLE_VALUE) return Created::yes;
        return reason == ERROR_FILE_EXISTS ? Created::taken : Created::failed;
    }

    bool write(std::string_view contents) {
        while (!contents.empty()) {
            const auto size = static_cast<DWORD>(std::min<std::size_t>(contents.size(), 1U << 30U));
            DWORD written = 0;
            if (WriteFile(handle_, contents.data(), size, &written, nullptr) == 0 || written == 0) return false;
            contents.remove_prefix(written);
        }
        return true;
    }

    bool close() {
        const HANDLE handle = std::exchange(handle_, INVALID_HANDLE_VALUE);
        return handle == INVALID_HANDLE_VALUE || CloseHandle(handle) != 0;
    }

private:
    HANDLE handle_ = INVALID_HANDLE_VALUE;
};

#else

#if defined(__APPLE__)
/// Gives `file` the access control list of `path`, also when that is none.
bool copy_access_list(const char* path, int file) {
    acl_t list = acl_get_file(path, ACL_TYPE_EXTENDED);
    if (list == nullptr) {
        if (errno != ENOENT && errno != ENOTSUP) return false;
        // The directory may have given the new file one.
        acl_t inherited = acl_get_fd_np(file, ACL_TYPE_EXTENDED);
        if (inherited == nullptr) return errno == ENOENT || errno == ENOTSUP;
        acl_free(inherited);
        list = acl_init(0);
        if (list == nullptr) return false;
    }
    const bool copied = acl_set_fd_np(file, list, ACL_TYPE_EXTENDED) == 0;
    acl_free(list);
    return copied;
}
#else
/// Gives `file` the access control list of `path`, also when that is none.
bool copy_access_list(const char* path, int file) {
    constexpr const char* kList = "system.posix_acl_access";
    std::vector<char> list(65536U);
    const auto size = getxattr(path, kList, list.data(), list.size());
    if (size >= 0) return fsetxattr(file, kList, list.data(), static_cast<std::size_t>(size), 0) == 0;
    if (errno != ENODATA && errno != ENOTSUP) return false;
    // The directory may have given the new file one.
    return fremovexattr(file, kList) == 0 || errno == ENODATA || errno == ENOTSUP;
}
#endif

/// A new file that only this object writes.
class NewFile final {
public:
    ~NewFile() { static_cast<void>(close()); }

    /// `replaced` is the file whose access rules the new one gets, if it exists.
    Created create(const std::filesystem::path& path, const std::filesystem::path& replaced) {
        struct stat old {};
        const bool exists = ::stat(replaced.c_str(), &old) == 0;
        if (!exists && errno != ENOENT) return Created::failed;
        // Closed to everyone else until it has the old file's rules.
        file_ = ::open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, exists ? 0600 : 0666);
        if (file_ < 0) return errno == EEXIST ? Created::taken : Created::failed;
        copied_ = !exists || copy_rules(replaced.c_str(), old);
        return Created::yes;
    }

    bool write(std::string_view contents) {
        if (!copied_) return false;
        while (!contents.empty()) {
            const auto written = ::write(file_, contents.data(), contents.size());
            if (written < 0 && errno == EINTR) continue;
            if (written <= 0) return false;
            contents.remove_prefix(static_cast<std::size_t>(written));
        }
        return true;
    }

    bool close() {
        const int file = std::exchange(file_, -1);
        return file < 0 || ::close(file) == 0;
    }

private:
    bool copy_rules(const char* replaced, const struct stat& old) const {
        struct stat created {};
        if (::fstat(file_, &created) != 0) return false;
        // The group's permissions mean something else for another group.
        if (created.st_gid != old.st_gid && ::fchown(file_, static_cast<uid_t>(-1), old.st_gid) != 0) return false;
        return copy_access_list(replaced, file_) && ::fchmod(file_, old.st_mode & 07777) == 0;
    }

    int file_ = -1;
    bool copied_ = false;
};

#endif

}  // namespace

bool replace_file(const std::filesystem::path& path, std::string_view contents,
                  const std::function<std::uint32_t()>& number) {
    std::random_device random;
    for (int attempt = 0; attempt < 16; ++attempt) {
        auto temporary = path;
        temporary += "." + std::to_string(number ? number() : random()) + ".tmp";
        NewFile file;
        const Created created = file.create(temporary, path);
        if (created == Created::taken) continue;
        if (created == Created::failed) return false;
        // Closing reports a write that the system had put off.
        const bool written = file.write(contents);
        std::error_code failure;
        if (file.close() && written) {
            std::filesystem::rename(temporary, path, failure);
            if (!failure) return true;
        }
        std::filesystem::remove(temporary, failure);
        return false;
    }
    return false;
}

}  // namespace vellum::app_host
