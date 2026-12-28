// GCC 13's <iostream> asks for std::ios_base_library_init() (GLIBCXX_3.4.32), so
// that a program finds out at load time that its C++ library sets up the
// standard streams itself. An older library does that in std::ios_base::Init,
// which GCC 12's <iostream> creates in every file. This does the same, once.
#include <ios>

extern "C" void vellum_ios_base_library_init() __asm__("_ZSt21ios_base_library_initv");
extern "C" __attribute__((visibility("hidden"))) void vellum_ios_base_library_init() {}

namespace {
// Before every constructor of ordinary priority, some of which may print.
__attribute__((init_priority(101))) std::ios_base::Init streams;
}  // namespace
