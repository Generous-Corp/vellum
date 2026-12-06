// The public logging header remains usable without linking the runtime library,
// with no definition or option from the consumer.

#include <vellum/runtime/log.hpp>

int main() {
    vellum::runtime::log_info("standalone consumer {}", 42);
    return 0;
}
