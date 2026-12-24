// Compiled like the archives: without exceptions, in a library after them.
#include <cstdio>
#include <stdexcept>

int main() {
    std::puts("raising");
    std::fflush(stdout);
    std::runtime_error("text")._Raise();
    std::puts("ran on");
    return 0;
}
