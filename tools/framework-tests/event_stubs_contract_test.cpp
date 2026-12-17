// The no-backend contracts of the non-Apple event stubs, compiled directly from
// framework/core/events/src/{message_loop_pump,plugin_main_thread}_stub.cpp.

#include "framework_test.hpp"

#include <vellum/events/message_loop_integration.hpp>
#include <vellum/events/plugin_main_thread.hpp>

#include <chrono>

namespace {

using namespace vellum::events;

FRAMEWORK_TEST(the_message_loop_pump_reports_unsupported_without_waiting) {
    const auto start = std::chrono::steady_clock::now();
    CHECK(MessageLoopIntegration::pump_main_loop_for(std::chrono::milliseconds(500)) ==
          MainLoopPumpResult::Unsupported);
    CHECK(std::chrono::steady_clock::now() - start < std::chrono::milliseconds(250));
}

FRAMEWORK_TEST(the_plugin_backend_stub_registers_nothing) {
    CHECK(register_plugin_backend() == 0);
    CHECK(!plugin_backend_available());
    CHECK(unregister_plugin_backend(0));
    // A token the stub never issued is rejected, so bookkeeping cannot drift silently.
    CHECK(!unregister_plugin_backend(7));
}

} // namespace

int main() {
    return framework_test::run_all();
}
