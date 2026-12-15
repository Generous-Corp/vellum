#include "skia_chromium_raw_ptr_compat.hpp"

#include <cstdint>
#include <limits>

#if (defined(__linux__) || defined(__ANDROID__) || defined(_WIN32)) && UINTPTR_MAX > 0xffffffffULL

// Skia m151+ Linux and Windows prebuilts can reference Chromium BackupRefPtr and
// PartitionAlloc support symbols even though the standalone bundle does not
// ship PartitionAlloc. Pulp does not use Chromium PartitionAlloc, so these
// definitions make Skia's raw_ptr use behave like ordinary pointer storage.
namespace partition_alloc::internal {

PartitionAddressSpace::PoolSetup PartitionAddressSpace::setup_;

}  // namespace partition_alloc::internal

namespace base::internal {

template <>
void RawPtrBackupRefImpl<false>::AcquireInternal(std::uintptr_t) {}

template <>
void RawPtrBackupRefImpl<false>::ReleaseInternal(std::uintptr_t) {}

}  // namespace base::internal

#endif
