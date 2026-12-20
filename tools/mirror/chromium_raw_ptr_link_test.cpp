#include <cstdint>

namespace partition_alloc::internal {
class PartitionAddressSpace {
public:
    struct alignas(64) PoolSetup {
        std::uintptr_t regular_pool_base_address_;
        std::uintptr_t brp_pool_base_address_;
        std::uintptr_t configurable_pool_base_address_;
        std::uintptr_t thread_isolated_pool_base_address_;
        std::uintptr_t core_pools_base_mask_;
        std::uintptr_t glued_pools_base_mask_;
        std::uintptr_t configurable_pool_base_mask_;
        std::uintptr_t reserved_;
    };
    static PoolSetup setup_;
};
}

namespace base::internal {
template <bool AllowDangling>
class RawPtrBackupRefImpl {
public:
    static void AcquireInternal(std::uintptr_t);
    static void ReleaseInternal(std::uintptr_t);
};
}

int main() {
    auto address = reinterpret_cast<std::uintptr_t>(
        &partition_alloc::internal::PartitionAddressSpace::setup_);
    base::internal::RawPtrBackupRefImpl<false>::AcquireInternal(address);
    base::internal::RawPtrBackupRefImpl<false>::ReleaseInternal(address);
    return 0;
}
