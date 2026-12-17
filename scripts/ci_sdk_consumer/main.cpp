#include <vellum/runtime/kernel.hpp>

int main() {
    vellum::runtime::Kernel kernel({.application_id = "dev.vellum.ci-sdk-consumer"});
    return kernel.stop() ? 0 : 1;
}
