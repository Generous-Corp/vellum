// Link-level contract of the Skia raw_ptr compatibility shim: every symbol the
// shim defines is referenced here, so removing or renaming one leaves this
// executable unlinkable. The types come from the shim's own header, so the test
// and the shim never declare them differently; the Probe friend reaches the
// private members without a second declaration.

#include "framework_test.hpp"

#include "../../framework/core/canvas/src/skia_chromium_raw_ptr_compat.hpp"

#include <cstdint>

namespace vellum_raw_ptr_compat {

struct Probe {
    using Space = partition_alloc::internal::PartitionAddressSpace;
    using Impl = base::internal::RawPtrBackupRefImpl<false>;
    static const Space::PoolSetup& setup() { return Space::setup_; }
    static void acquire(std::uintptr_t address) { Impl::AcquireInternal(address); }
    static void release(std::uintptr_t address) { Impl::ReleaseInternal(address); }
};

}  // namespace vellum_raw_ptr_compat

namespace {

FRAMEWORK_TEST(the_pool_setup_reports_every_pool_as_uninitialized) {
    const auto& setup = vellum_raw_ptr_compat::Probe::setup();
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
    using vellum_raw_ptr_compat::Probe;
    Probe::acquire(0);
    Probe::acquire(0x1000);
    Probe::release(0x1000);
    Probe::release(0);
    CHECK(true);
}

}  // namespace

int main() {
    return framework_test::run_all();
}
