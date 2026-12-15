// Link-level contract of the Skia raw_ptr compatibility shim: every symbol the
// shim defines is referenced here, so removing or renaming one leaves this
// executable unlinkable. The declarations repeat the shim's own, with the
// members made public so the test can name them; the layout and the symbol
// names are identical.

#include "framework_test.hpp"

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

}  // namespace partition_alloc::internal

namespace base::internal {

template <bool AllowDangling>
class RawPtrBackupRefImpl {
public:
    static void AcquireInternal(std::uintptr_t address);
    static void ReleaseInternal(std::uintptr_t address);
};

template <>
void RawPtrBackupRefImpl<false>::AcquireInternal(std::uintptr_t);
template <>
void RawPtrBackupRefImpl<false>::ReleaseInternal(std::uintptr_t);

}  // namespace base::internal

namespace {

FRAMEWORK_TEST(the_pool_setup_reports_every_pool_as_uninitialized) {
    const auto& setup = partition_alloc::internal::PartitionAddressSpace::setup_;
    const auto uninitialized = static_cast<std::uintptr_t>(-1);
    CHECK(setup.regular_pool_base_address_ == uninitialized);
    CHECK(setup.brp_pool_base_address_ == uninitialized);
    CHECK(setup.configurable_pool_base_address_ == uninitialized);
    CHECK(setup.thread_isolated_pool_base_address_ == uninitialized);
    CHECK(setup.core_pools_base_mask_ == 0);
    CHECK(setup.glued_pools_base_mask_ == 0);
    CHECK(setup.configurable_pool_base_mask_ == 0);
    CHECK(setup.reserved_ == 0);
    CHECK(alignof(partition_alloc::internal::PartitionAddressSpace::PoolSetup) == 64);
}

FRAMEWORK_TEST(backup_ref_acquire_and_release_are_no_ops) {
    using Impl = base::internal::RawPtrBackupRefImpl<false>;
    Impl::AcquireInternal(0);
    Impl::AcquireInternal(0x1000);
    Impl::ReleaseInternal(0x1000);
    Impl::ReleaseInternal(0);
    CHECK(true);
}

}  // namespace

int main() {
    return framework_test::run_all();
}
