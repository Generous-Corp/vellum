#include <vellum/runtime/kernel.hpp>
#include <vellum/runtime/reload_autocaps.hpp>
#include <vellum/runtime/reload_capabilities.hpp>

#include <iostream>
#include <string>
#include <vector>

int main() {
    using vellum::runtime::Kernel;
    using vellum::runtime::KernelConfiguration;
    using vellum::runtime::KernelState;
    using vellum::runtime::ReloadCapability;
    using vellum::runtime::CapabilitySet;

    auto explicit_capabilities = CapabilitySet::all();
    explicit_capabilities.grant(ReloadCapability::Exec);
    if (explicit_capabilities.is_legacy_default()) {
        std::cerr << "an explicit grant retained the legacy default state\n";
        return 1;
    }

    const auto inferred = vellum::runtime::infer_capability_names_from_js(
        "exec(); readClipboard();");
    if (inferred != std::vector<std::string>{"clipboard", "exec"}) {
        std::cerr << "inferred capabilities were not sorted\n";
        return 1;
    }

    Kernel first(KernelConfiguration{.application_id = "dev.vellum.first"});
    Kernel second(KernelConfiguration{.application_id = "dev.vellum.second"});

    if (!first.start() || first.state() != KernelState::running) {
        std::cerr << "first kernel did not start\n";
        return 1;
    }
    if (second.state() != KernelState::created) {
        std::cerr << "kernel lifecycle leaked across instances\n";
        return 1;
    }
    if (!second.start() || !first.stop()) {
        std::cerr << "independent lifecycle transition failed\n";
        return 1;
    }
    if (first.state() != KernelState::stopped ||
        second.state() != KernelState::running) {
        std::cerr << "kernel instances are not independent\n";
        return 1;
    }
    if (first.start()) {
        std::cerr << "a stopped kernel unexpectedly restarted\n";
        return 1;
    }

    Kernel invalid(KernelConfiguration{});
    const auto invalid_status = invalid.start();
    if (invalid_status || invalid_status.message().empty()) {
        std::cerr << "invalid configuration was not diagnosed\n";
        return 1;
    }
    return 0;
}
