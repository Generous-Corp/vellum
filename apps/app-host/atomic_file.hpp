#pragma once

#include <cstdint>
#include <filesystem>
#include <functional>
#include <string_view>

namespace vellum::app_host {

/// Gives `path` new contents. The file then holds either all of the old
/// contents or all of the new, also when the program is stopped in between.
///
/// The contents are first written to a new file beside it, which never has a
/// name that is already taken, and is never more accessible than the file it
/// replaces: it gets that file's permissions and access control list before
/// the contents. When that is not possible, nothing is replaced.
///
/// `number` names the new file; a test passes its own.
[[nodiscard]] bool replace_file(const std::filesystem::path& path, std::string_view contents,
                                const std::function<std::uint32_t()>& number = {});

}  // namespace vellum::app_host
