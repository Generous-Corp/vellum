// The application host for Linux and Windows. macOS builds it for the tests that
// need no window; there it refuses to open one, because the host in main.mm does.
#include "application_files.hpp"
#include "headless.hpp"
#if !defined(__APPLE__)
#include "sdl_window.hpp"
#endif

#include <filesystem>
#include <iomanip>
#include <iostream>
#include <string>
#include <vector>

namespace {

int run(int argc, const char* argv[]) {
    namespace host = vellum::app_host;
    const auto options = host::parse_options(argc, argv);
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
    std::string bundle;
    if (options->bundle.empty() || !host::read_file(options->bundle, bundle)) {
        std::cerr << "could not read application bundle: " << std::quoted(host::path_text(options->bundle)) << '\n';
        return 2;
    }
    vellum::authoring::JsApplicationOptions application_options{.manual_clock = options->manual_clock};
    std::string error;
    if (!host::load_bundle_images(options->bundle, application_options, error)) {
        std::cerr << error << '\n';
        return 2;
    }
#if !defined(__APPLE__)
    if (!host::runs_headless(*options)) {
        return host::run_window(*options, bundle, application_options);
    }
#endif
    return host::run_headless(*options, bundle, application_options);
}

}  // namespace

#if defined(_WIN32)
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
    return run(argc, pointers.data());
}
#else
int main(int argc, const char* argv[]) { return run(argc, argv); }
#endif
