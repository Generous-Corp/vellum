#include "loaded_images.hpp"

#include <dlfcn.h>
#include <cstring>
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
#if !defined(__APPLE__)
#include <vellum/view/accessibility.hpp>
#endif

namespace {

constexpr char kProviderLogProbeSymbol[] = "vellum_gpu_runtime_log_delivery_probe";
// The exact record both probes log (gpu_runtime_hooks.cpp in the provider and
// local_provider_log_probe.cpp in the control).
constexpr std::string_view kProviderLogProbeMessage = "mirror-provider-log-delivery-probe";

// Makes provider code log one record. Only the macOS provider compiles
// gpu_runtime_hooks.cpp and its probe. Elsewhere the public announcement
// function, which logs its text while no sink is set, does the same.
#if defined(__APPLE__)
constexpr char kProviderLogSymbol[] = "vellum_gpu_runtime_log_delivery_probe";
constexpr std::string_view kProviderLogRecord = kProviderLogProbeMessage;
void log_from_provider(void* function) { reinterpret_cast<void (*)()>(function)(); }
#else
constexpr char kProviderLogSymbol[] =
    "_ZN6vellum4view22announce_accessibilityESt17basic_string_viewIcSt11char_traitsIcEE"
    "NS0_20AnnouncementPriorityE";
constexpr std::string_view kProviderLogRecord =
    "a11y announce (polite): mirror-provider-log-delivery-probe";
void log_from_provider(void* function) {
    using Announce = decltype(&vellum::view::announce_accessibility);
    reinterpret_cast<Announce>(function)(kProviderLogProbeMessage,
                                         vellum::view::AnnouncementPriority::Polite);
}
#endif

// Whether `function` is defined by the image loaded from `image_path`. dlsym on
// a library handle also searches that library's dependencies, so a handle alone
// does not say which image defines a symbol.
bool defined_by(void* function, const char* image_path) {
    Dl_info info{};
    return dladdr(function, &info) != 0 && info.dli_fname != nullptr &&
           std::strcmp(info.dli_fname, image_path) == 0;
}

// Result codes: 0 the provider's own record reached this sink; 1 it did not;
// 2 the function resolved from the provider handle is defined by another image;
// 3 the defining-image check accepted a probe another image defines; 4 setup;
// 5 the provider has no function to call.
int provider_log_reaches_this_sink(void* provider, const char* provider_path,
                                   bool* local_control_seen, const char* local_control_path) {
    static bool seen = false;
    auto previous = mirror_runtime::set_log_sink(
        [](mirror_runtime::LogLevel, std::string_view, std::string_view message) {
            if (message == kProviderLogProbeMessage || message == kProviderLogRecord)
                seen = true;
        });

    // This image is compiled without the shared-state definition. Its probe
    // must not reach this consumer's shared sink.
    void* const local_control = dlopen(local_control_path, RTLD_NOW | RTLD_LOCAL);
    if (local_control == nullptr)
        return 4;
    using LogProbe = void (*)();
    auto const local_probe = reinterpret_cast<LogProbe>(
        dlsym(local_control, kProviderLogProbeSymbol));
    if (local_probe == nullptr)
        return 4;
    // Control for the check below: a probe that another image defines is
    // rejected as the provider's.
    if (defined_by(reinterpret_cast<void*>(local_probe), provider_path))
        return 3;
    local_probe();
    *local_control_seen = seen;
    seen = false;

    void* const provider_probe = dlsym(provider, kProviderLogSymbol);
    if (provider_probe == nullptr)
        return 5;
    // The record must come from provider code, not from a dependency the
    // handle search reached that also logs through the shared registry.
    if (!defined_by(provider_probe, provider_path))
        return 2;
    log_from_provider(provider_probe);
    mirror_runtime::set_log_sink(std::move(previous));
    return seen ? 0 : 1;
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
    if (argc != 4)
        return 2;
    void* const frontend = dlopen(argv[1], RTLD_NOW | RTLD_GLOBAL);
    if (frontend == nullptr)
        return 2;

    using FromHsv = units::canvas::Color (*)(units::canvas::Color::HSV, float);
    constexpr char symbol[] = VELLUM_MIRROR_FROM_HSV_SYMBOL;
    std::string provider_image;
    for (const std::string& image : loaded_images()) {
        if (image.find(argv[2]) != std::string::npos) {
            provider_image = image;
            break;
        }
    }
    if (provider_image.empty())
        return 3;
    const char* const provider_path = provider_image.c_str();

    // glibc refuses a mode without RTLD_NOW or RTLD_LAZY.
    void* const provider = dlopen(provider_path, RTLD_NOW | RTLD_NOLOAD | RTLD_GLOBAL);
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
    // Resolve the probe from the provider handle itself. A dependency's
    // accessor cannot make this check pass without provider-originated delivery.
    bool local_control_seen = false;
    switch (provider_log_reaches_this_sink(provider, provider_path, &local_control_seen, argv[3])) {
    case 0: break;
    case 2: return 11;
    case 3: return 12;
    case 5: return 13;
    default: return 9;
    }
    if (local_control_seen)
        return 10;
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
