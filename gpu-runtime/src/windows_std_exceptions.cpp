// The locked Skia and Dawn archives are built with _HAS_EXCEPTIONS=0. MSVC's
// standard library then compiles the same exception classes differently: a
// std::runtime_error keeps the caller's pointer instead of copying the message.
// These inline functions have the same names in every image, and the linker keeps
// the first copy it reads. Code that comes after the archives on the link line
// then throws exceptions whose message is freed before a handler can read it.
//
// This file emits the copies built with exceptions, without inlining, so each
// one exists to be kept. It is linked as an object file, not a library: the
// linker reads objects before any library, whole-archive ones included.
// VellumGpuRuntime::Dawn carries it (cmake/GpuRuntimeDawn.cmake).
//
// Rule: all members of one class must come from the same side. The two layouts
// differ, and a constructor from here with a destructor from an archive crashes.
// A class added below needs every constructor and helper the archives define.
// tests/check_windows_std_exceptions.cmake refuses any member from an archive.

#if defined(_HAS_EXCEPTIONS) && !_HAS_EXCEPTIONS
#error "This file must be compiled with exceptions"
#endif

#include <cstddef>
#include <format>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <system_error>
#include <variant>
#include <vector>

namespace gpu_runtime::detail {

void use_std_exceptions(int which) {
    const std::string text = "text";
    const auto code = std::make_error_code(std::errc::invalid_argument);
    switch (which) {
    case 0: throw std::runtime_error(text);
    case 1: throw std::runtime_error("text");
    case 2: throw std::system_error(code);
    case 3: throw std::system_error(code, "text");
    case 4: throw std::system_error(code, text);
    case 5: throw std::bad_optional_access();
    case 6: throw std::bad_variant_access();
    case 7: throw std::format_error("text");
    case 8: std::_Throw_bad_optional_access();
    case 9: std::_Throw_bad_variant_access();
    case 10: std::_Throw_bad_array_new_length();
    case 11: std::_Throw_tree_length_error();
    case 12: std::_Throw_format_error("text");
    case 13: std::_Throw_system_error(std::errc::invalid_argument);
    default: break;
    }
}

} // namespace gpu_runtime::detail
