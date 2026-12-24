// Asks the released SDK's platform library to open a link, reveal a folder and
// show an asynchronous file dialog, and prints what each call reported.
#include <pulp/platform/file_dialog.hpp>
#include <pulp/platform/main_thread.hpp>
#include <pulp/platform/open_url.hpp>
#include <pulp/platform/reveal_in_file_manager.hpp>
#include <chrono>
#include <cstdlib>
#include <cstdio>
#include <filesystem>
#ifdef _WIN32
#include <windows.h>
#endif
using namespace pulp::platform;
#ifdef _WIN32
// Pumps this thread for a while and says whether a dialog window appeared.
static bool dialog_appeared(int ms, const int& calls) {
    const auto end = GetTickCount64() + ms;
    bool seen = false;
    while (GetTickCount64() < end && !seen && calls == 0) {
        MSG msg;
        while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) DispatchMessageW(&msg);
        for (HWND w = nullptr; (w = FindWindowExW(nullptr, w, L"#32770", nullptr)) != nullptr;) {
            DWORD pid = 0;
            GetWindowThreadProcessId(w, &pid);
            seen = seen || (pid == GetCurrentProcessId() && IsWindowVisible(w));
        }
        Sleep(20);
    }
    return seen;
}
#endif
int main(int argc, char** argv) {
    std::printf("open_url: %s\n", to_string(open_url("https://example.com/pulp-probe")));
    if (argc > 1)
        std::printf("reveal: %s\n",
                    to_string(reveal_in_file_manager(std::filesystem::path(argv[1]))));
    std::printf("install_native_backend: %d, has_async_backend: %d\n",
                FileDialog::install_native_backend(), FileDialog::has_async_backend());
    MainThreadScope scope;
    int calls = 0;
    const auto start = std::chrono::steady_clock::now();
    auto session = FileDialog::open_async(scope, nullptr, {}, [&](std::vector<std::string> paths) {
        ++calls;
        std::printf("open_async answered inline, %zu paths\n", paths.size());
    });
    const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - start).count();
    std::printf("open_async returned after %lld ms, session open: %d, calls: %d\n",
                static_cast<long long>(ms), session.open(), calls);
#ifdef _WIN32
    const bool seen = dialog_appeared(10000, calls);
    std::printf("a dialog window appeared: %s, answers so far: %d\n", seen ? "yes" : "no", calls);
#endif
    std::fflush(stdout);
}
