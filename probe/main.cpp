#include <cstdint>
#include <cstdio>
#include <exception>
#include <string>
std::size_t archive_use(const std::string&);
void user_throw();
extern std::uintptr_t source;
int main() {
    archive_use("archive");
    try { user_throw(); } catch (const std::exception& e) {
        const bool shares = reinterpret_cast<std::uintptr_t>(e.what()) == source;
        std::puts(shares ? "SHARES the caller's buffer" : "owns its message");
        return shares ? 3 : 0;
    }
    return 1;
}
