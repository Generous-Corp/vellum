// The public logging header remains usable without linking the runtime library
// when the consumer opts in with VELLUM_RUNTIME_LOG_HEADER_ONLY.

#include <vellum/runtime/log.hpp>

int main() {
    vellum::runtime::log_info("standalone consumer {}", 42);
    return 0;
}
