#pragma once

// Internal hook exposed by permissions.cpp for platform backends. Not part
// of the public API — the override registry lives in permissions.cpp so the
// PermissionsOverride guard works on every platform, and backends call
// override_lookup() before dispatching a real OS query/prompt.

#include <vellum/platform/permissions.hpp>
#include <optional>

namespace vellum::platform::detail {

std::optional<PermissionState> override_lookup(Permission p);

}  // namespace vellum::platform::detail
