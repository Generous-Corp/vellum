#include <windows.h>
#include <cstdio>
int main(int, char** argv) {
    const HMODULE module = LoadLibraryA(argv[1]);
    if (!module) { std::printf("PROBE cannot load: %lu\n", GetLastError()); return 100; }
    const auto check = reinterpret_cast<int (*)()>(GetProcAddress(module, "check_exceptions"));
    return check ? check() : 101;
}
