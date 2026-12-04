#include <dlfcn.h>
#include <cstring>
#include <mach-o/dyld.h>
#include <string>
#include <string_view>

#if __has_include(<vellum/runtime/log.hpp>)
#include <vellum/runtime/log.hpp>
namespace mirror_runtime = vellum::runtime;
#define VELLUM_MIRROR_LOG_REGISTRY_SYMBOL "_ZN6vellum7runtime16log_shared_state10log_detail17log_sink_registryEv"
#elif __has_include(<pulp/runtime/log.hpp>)
#include <pulp/runtime/log.hpp>
namespace mirror_runtime = pulp::runtime;
#define VELLUM_MIRROR_LOG_REGISTRY_SYMBOL "_ZN4pulp7runtime16log_shared_state10log_detail17log_sink_registryEv"
#else
#error "the installed mirror SDK must provide a runtime/log.hpp header"
#endif
#define VELLUM_MIRROR_CHECK_LOG_REGISTRY 1

#if __has_include(<vellum/state/store.hpp>)
#include <vellum/state/store.hpp>
namespace mirror_state = vellum::state;
#else
#include <pulp/state/store.hpp>
namespace mirror_state = pulp::state;
#endif

namespace {

// True when a record the installed library logs reaches a sink installed here.
// StateStore::add_parameter runs in the installed library and warns, through
// its logging, about a default outside the parameter's range.
bool library_log_reaches_this_sink() {
    static bool seen = false;
    auto previous = mirror_runtime::set_log_sink(
        [](mirror_runtime::LogLevel, std::string_view, std::string_view message) {
            if (message.find("mirror-log-delivery-probe") != std::string_view::npos)
                seen = true;
        });
    mirror_state::StateStore store;
    mirror_state::ParamInfo info;
    info.id = 7;
    info.name = "mirror-log-delivery-probe";
    info.range.min = 0.0f;
    info.range.max = 1.0f;
    info.range.default_value = 5.0f;
    store.add_parameter(info);
    mirror_runtime::set_log_sink(std::move(previous));
    return seen;
}

} // namespace

// The units are spelled vellum after the framework transfer and pulp before
// it; the consumer builds against whichever the install carries.
#if __has_include(<vellum/canvas/canvas.hpp>)
#include <vellum/canvas/canvas.hpp>
namespace units = vellum;
#define VELLUM_MIRROR_FROM_HSV_SYMBOL "_ZN6vellum6canvas5Color8from_hsvENS1_3HSVEf"
#else
#include <pulp/canvas/canvas.hpp>
namespace units = pulp;
#define VELLUM_MIRROR_FROM_HSV_SYMBOL "_ZN4pulp6canvas5Color8from_hsvENS1_3HSVEf"
#endif

int main(int argc, char** argv) {
    if (argc != 3)
        return 2;
    void* const frontend = dlopen(argv[1], RTLD_NOW | RTLD_GLOBAL);
    if (frontend == nullptr)
        return 2;

    using FromHsv = units::canvas::Color (*)(units::canvas::Color::HSV, float);
    constexpr char symbol[] = VELLUM_MIRROR_FROM_HSV_SYMBOL;
    const char* provider_path = nullptr;
    for (uint32_t i = 0; i < _dyld_image_count(); ++i) {
        const char* const image = _dyld_get_image_name(i);
        if (image != nullptr &&
            std::strstr(image, argv[2]) != nullptr) {
            provider_path = image;
            break;
        }
    }
    if (provider_path == nullptr)
        return 3;

    void* const provider = dlopen(provider_path, RTLD_NOLOAD | RTLD_GLOBAL);
    if (provider == nullptr)
        return 4;
    auto const from_hsv = reinterpret_cast<FromHsv>(dlsym(provider, symbol));
    if (from_hsv == nullptr)
        return 5;

    Dl_info provider_info{};
    if (dladdr(reinterpret_cast<void*>(from_hsv), &provider_info) == 0 ||
        provider_info.dli_fname == nullptr ||
        std::strcmp(provider_info.dli_fname, provider_path) != 0)
        return 6;

    const auto color = from_hsv({210.0f, 1.0f, 1.0f}, 1.0f);
    if (!(color.r8() == 0 && color.g8() == 128 && color.b8() == 255))
        return 1;

#if defined(VELLUM_MIRROR_CHECK_LOG_REGISTRY)
    // Built with runtime-images.json's compile_definitions, this consumer's
    // logging reaches the registry the unit libraries log to, so a sink it
    // installs receives their records. Checked by delivery first: a sink
    // installed here must receive a record the installed library logs.
    if (!library_log_reaches_this_sink())
        return 9;
    void* const shared = dlsym(provider, VELLUM_MIRROR_LOG_REGISTRY_SYMBOL);
    if (shared == nullptr)
        return 7;
    // Compare addresses without calling a function pointer whose return type
    // could differ if a negative control omits the shared-state definition.
    using RegistryAccessor = mirror_runtime::log_detail::LogSinkRegistry& (*)();
    auto const local = reinterpret_cast<void*>(
        static_cast<RegistryAccessor>(&mirror_runtime::log_detail::log_sink_registry));
    if (shared != local)
        return 8;
#endif
    return 0;
}
