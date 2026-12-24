// Asks the released SDK's platform library to open a link, reveal a folder and
// show an asynchronous file dialog, and prints what each call reported.
#include <pulp/platform/file_dialog.hpp>
#include <pulp/platform/main_thread.hpp>
#include <pulp/platform/open_url.hpp>
#include <pulp/platform/reveal_in_file_manager.hpp>
#include <chrono>
#include <cstdio>
#include <filesystem>
using namespace pulp::platform;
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
}
