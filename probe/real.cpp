#include "dawn/native/DawnNative.h"
#include <string>
// The archive's code as a program uses it: Dawn's native entry points.
std::size_t archive_use(const std::string& text) {
    static dawn::native::Instance instance;
    return text.size() + reinterpret_cast<std::size_t>(&dawn::native::GetProcs()) % 2;
}
