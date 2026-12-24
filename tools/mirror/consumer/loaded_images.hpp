#pragma once

// The path of every image the loader has mapped into this process.

#include <string>
#include <vector>

#if defined(__APPLE__)
#include <mach-o/dyld.h>
#else
#include <link.h>
#endif

inline std::vector<std::string> loaded_images() {
    std::vector<std::string> images;
#if defined(__APPLE__)
    for (uint32_t i = 0; i < _dyld_image_count(); ++i)
        if (const char* const image = _dyld_get_image_name(i)) images.emplace_back(image);
#else
    dl_iterate_phdr(
        [](dl_phdr_info* info, size_t, void* out) {
            if (info->dlpi_name && *info->dlpi_name)
                static_cast<std::vector<std::string>*>(out)->emplace_back(info->dlpi_name);
            return 0;
        },
        &images);
#endif
    return images;
}
