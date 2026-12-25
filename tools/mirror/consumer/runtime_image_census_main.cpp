// Enumerate the images the loader actually mapped after loading installed
// frontends through their raw/intermediate dylib paths.

#include "loaded_images.hpp"

#include <dlfcn.h>

#include <cstddef>
#include <cstdio>
#include <filesystem>
#include <system_error>

namespace {

int fail(const char* what) {
    std::fprintf(stderr, "runtime image census: %s\n", what);
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 3) {
        return fail(
            "usage: runtime-image-census <expected-provider> <installed-image> [...]");
    }

    for (int index = 2; index < argc; ++index) {
        void* const image = dlopen(argv[index], RTLD_NOW | RTLD_LOCAL);
        if (image == nullptr) return fail(dlerror());
    }

    std::size_t provider_count = 0;
    std::string provider_image;
    for (const std::string& image : loaded_images()) {
        if (image.find("libvellum-") != std::string::npos) {
            std::printf("runtime image: %s\n", image.c_str());
        }
        if (image.find("libvellum-skia-dawn-provider") != std::string::npos) {
            ++provider_count;
            provider_image = image;
        }
    }
    if (provider_count != 1) {
        std::fprintf(stderr,
                     "runtime image census: expected one provider image, found %zu\n",
                     provider_count);
        return 1;
    }
    // glibc names an image by the path it was found under, run path and all, so
    // the same file can read .../mirror/lib/../../lib/<provider>.
    std::error_code error;
    if (!std::filesystem::equivalent(provider_image, argv[1], error)) {
        std::fprintf(stderr,
                     "runtime image census: provider image was %s, expected %s\n",
                     provider_image.c_str(), argv[1]);
        return 1;
    }
    std::printf("runtime image census: one provider image: %s\n", provider_image.c_str());
    return 0;
}
