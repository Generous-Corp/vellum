// The application host for Linux and Windows. macOS builds it for the tests that
// need no window; there it refuses to open one, because the host in main.mm does.
#include "application_files.hpp"
#include "headless.hpp"
#include "packaged_application.hpp"
#if !defined(__APPLE__)
#include "sdl_window.hpp"
#endif

#include <filesystem>
#include <iomanip>
#include <iostream>
#include <optional>
#include <string>
#include <vector>

#if defined(_WIN32)
#include <windows.h>
#include <streambuf>
#endif

namespace {

int run(int argc, const char* argv[]) {
    namespace host = vellum::app_host;
    auto options = host::parse_options(argc, argv);
    if (!options) {
        host::print_usage();
        return 2;
    }
#if defined(__APPLE__)
    if (!host::runs_headless(*options)) {
        std::cerr << "this host has no window on macOS; pass --no-window to run without one\n";
        return 2;
    }
#endif
    std::string error;
    std::optional<host::PackagedApplication> packaged;
    if (options->bundle.empty()) {
        packaged = host::read_packaged_application(host::program_directory(),
                                                   host::user_state_directory(), error);
        if (!error.empty()) {
            std::cerr << error << '\n';
            return 2;
        }
        if (packaged) options->bundle = packaged->bundle;
        if (packaged && options->components.empty()) options->components = packaged->components;
    }
    std::string bundle;
    if (options->bundle.empty() || !host::read_file(options->bundle, bundle)) {
        std::cerr << "could not read application bundle: " << std::quoted(host::path_text(options->bundle)) << '\n';
        return 2;
    }
    vellum::authoring::JsApplicationOptions application_options{.manual_clock = options->manual_clock};
    if (!host::load_bundle_images(options->bundle, application_options, error)) {
        std::cerr << error << '\n';
        return 2;
    }
#if !defined(__APPLE__)
    if (!host::runs_headless(*options)) {
        return host::run_window(*options, bundle, packaged, application_options);
    }
#endif
    return host::run_headless(*options, bundle, application_options);
}

}  // namespace

#if defined(_WIN32)
/// Keeps the end of what is written to it.
struct Tail final : std::streambuf {
    std::string text;
    int overflow(int character) override {
        if (text.size() >= 2000U) {
            // Cut before a character, never inside one.
            std::size_t cut = 1000U;
            while (cut < text.size() && (static_cast<unsigned char>(text[cut]) & 0xC0U) == 0x80U) ++cut;
            text.erase(0, cut);
        }
        text.push_back(static_cast<char>(character));
        return character;
    }
};

// The narrow arguments of Windows lose what its code page lacks.
int wmain(int argc, wchar_t* argv[]) {
    std::vector<std::u8string> arguments;
    for (int index = 0; index < argc; ++index) {
        arguments.push_back(std::filesystem::path(argv[index]).u8string());
    }
    std::vector<const char*> pointers;
    for (const auto& argument : arguments) {
        pointers.push_back(reinterpret_cast<const char*>(argument.c_str()));
    }
    if (GetStdHandle(STD_ERROR_HANDLE) != nullptr) return run(argc, pointers.data());
    // Started from the desktop, where nobody sees what a program writes.
    Tail errors;
    auto* const before = std::cerr.rdbuf(&errors);
    const int status = run(argc, pointers.data());
    std::cerr.rdbuf(before);
    if (status != 0) {
        const std::filesystem::path message(std::u8string(errors.text.begin(), errors.text.end()));
        MessageBoxW(nullptr, message.c_str(), L"The application could not start", MB_ICONERROR | MB_OK);
    }
    return status;
}
#else
int main(int argc, const char* argv[]) { return run(argc, argv); }
#endif
