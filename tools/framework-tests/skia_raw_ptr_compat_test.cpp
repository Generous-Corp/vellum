// Link-level contract of the Skia raw_ptr compatibility shim: every symbol the
// shim defines is referenced here, so removing or renaming one leaves this
// executable unlinkable. The types come from the shim's own header, so the test
// and the shim never declare them differently; the Probe friend reaches the
// private members without a second declaration. The layout itself is pinned to
// literal constants below, independent of that header.

#include "framework_test.hpp"

#include "../../framework/core/canvas/src/skia_chromium_raw_ptr_compat.hpp"

#include <cstddef>
#include <cstdint>

namespace {

// Layout of the shim's PoolSetup storage, as literals rather than values taken
// from the shim's declaration: if a field moves, is added or is removed there,
// this stops compiling even though every by-name check would still pass.
// Linux and Windows 64-bit, one 8-byte slot per field in declaration order.
//
// Provenance of the pin: the packaged Skia/Dawn assets locked in
// gpu-runtime/renderer-lock.json (chrome/m158-attested.2, windows-x64 sha256
// 6ce4bc02..., windows-arm64 sha256 b66098dd...) ship no Chromium
// partition_alloc header, and none of their .lib files reference
// PartitionAddressSpace, PoolSetup or RawPtrBackupRefImpl (checked by scanning
// every archive in both assets). Dawn's raw_ptr in them is the non-BRP
// flavor. So no packaged layout exists to compare against: these constants
// pin the shim's own storage contract, and the shim is only needed if a future
// pin starts referencing these symbols, at which point the layout must be
// re-derived from that asset. Packaged-Windows-consumer linkage is verified by
// the Windows CI lane.
constexpr std::size_t kPinnedPoolSetupSize = 64;
constexpr std::size_t kPinnedPoolSetupAlign = 64;
constexpr std::size_t kPinnedRegularPoolBaseOffset = 0;
constexpr std::size_t kPinnedBrpPoolBaseOffset = 8;
constexpr std::size_t kPinnedConfigurablePoolBaseOffset = 16;
constexpr std::size_t kPinnedThreadIsolatedPoolBaseOffset = 24;
constexpr std::size_t kPinnedCorePoolsMaskOffset = 32;
constexpr std::size_t kPinnedGluedPoolsMaskOffset = 40;
constexpr std::size_t kPinnedConfigurablePoolMaskOffset = 48;
constexpr std::size_t kPinnedReservedOffset = 56;

using PinnedPoolSetup = partition_alloc::internal::PartitionAddressSpace::PoolSetup;

static_assert(sizeof(std::uintptr_t) == 8, "the pinned layout is the 64-bit one");
static_assert(sizeof(PinnedPoolSetup) == kPinnedPoolSetupSize, "PoolSetup size drifted");
static_assert(alignof(PinnedPoolSetup) == kPinnedPoolSetupAlign, "PoolSetup alignment drifted");
static_assert(offsetof(PinnedPoolSetup, regular_pool_base_address_) == kPinnedRegularPoolBaseOffset);
static_assert(offsetof(PinnedPoolSetup, brp_pool_base_address_) == kPinnedBrpPoolBaseOffset);
static_assert(offsetof(PinnedPoolSetup, configurable_pool_base_address_) ==
              kPinnedConfigurablePoolBaseOffset);
static_assert(offsetof(PinnedPoolSetup, thread_isolated_pool_base_address_) ==
              kPinnedThreadIsolatedPoolBaseOffset);
static_assert(offsetof(PinnedPoolSetup, core_pools_base_mask_) == kPinnedCorePoolsMaskOffset);
static_assert(offsetof(PinnedPoolSetup, glued_pools_base_mask_) == kPinnedGluedPoolsMaskOffset);
static_assert(offsetof(PinnedPoolSetup, configurable_pool_base_mask_) ==
              kPinnedConfigurablePoolMaskOffset);
static_assert(offsetof(PinnedPoolSetup, reserved_) == kPinnedReservedOffset);

}  // namespace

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
    // The same layout, checked at run time as well as by the static_asserts above.
    CHECK(sizeof(PinnedPoolSetup) == kPinnedPoolSetupSize);
    CHECK(alignof(PinnedPoolSetup) == kPinnedPoolSetupAlign);
    const auto* base = reinterpret_cast<const unsigned char*>(&setup);
    CHECK(reinterpret_cast<const unsigned char*>(&setup.reserved_) - base ==
          static_cast<std::ptrdiff_t>(kPinnedReservedOffset));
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
