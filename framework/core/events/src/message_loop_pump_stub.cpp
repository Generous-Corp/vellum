#include <vellum/events/message_loop_integration.hpp>

namespace vellum::events {

MainLoopPumpResult MessageLoopIntegration::pump_main_loop_for(
    std::chrono::milliseconds) {
    return MainLoopPumpResult::Unsupported;
}

} // namespace vellum::events
