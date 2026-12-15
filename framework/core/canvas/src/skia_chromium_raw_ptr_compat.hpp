#pragma once

// The one declaration of the Chromium raw_ptr support types that
// skia_chromium_raw_ptr_compat.cpp defines. Skia's Linux and Windows
// prebuilts reference these by name, so their layout and symbol names must stay
// exactly as Skia expects. The shim and its link-level test both include this
// header, so no translation unit in either executable declares them differently;
// the test reads them through the Probe friend, which is declared here so the
// class bodies are identical everywhere.

#include <cstdint>

namespace vellum_raw_ptr_compat {
struct Probe;
}

namespace partition_alloc::internal {

class PartitionAddressSpace {
public:
    struct alignas(64) PoolSetup {
        std::uintptr_t regular_pool_base_address_ = static_cast<std::uintptr_t>(-1);
        std::uintptr_t brp_pool_base_address_ = static_cast<std::uintptr_t>(-1);
        std::uintptr_t configurable_pool_base_address_ = static_cast<std::uintptr_t>(-1);
        std::uintptr_t thread_isolated_pool_base_address_ = static_cast<std::uintptr_t>(-1);
        std::uintptr_t core_pools_base_mask_ = 0;
        std::uintptr_t glued_pools_base_mask_ = 0;
        std::uintptr_t configurable_pool_base_mask_ = 0;
        std::uintptr_t reserved_ = 0;
    };

private:
    friend struct ::vellum_raw_ptr_compat::Probe;
    static PoolSetup setup_;
};

}  // namespace partition_alloc::internal

namespace base::internal {

template <bool AllowDangling>
class RawPtrBackupRefImpl {
    friend struct ::vellum_raw_ptr_compat::Probe;
    static void AcquireInternal(std::uintptr_t address);
    static void ReleaseInternal(std::uintptr_t address);
};

// The explicit specializations the shim defines are declared here, before any
// use, so every translation unit that includes this header sees them and none
// implicitly instantiates the (undefined) primary members.
template <>
void RawPtrBackupRefImpl<false>::AcquireInternal(std::uintptr_t);
template <>
void RawPtrBackupRefImpl<false>::ReleaseInternal(std::uintptr_t);

}  // namespace base::internal
