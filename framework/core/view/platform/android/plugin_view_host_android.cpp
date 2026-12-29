#include <vellum/view/plugin_view_host.hpp>

#include <vellum/runtime/log.hpp>

namespace vellum::view::detail {

// There is no Android editor host yet. Refuse, and say why, instead of
// returning a host that never draws.
std::unique_ptr<PluginViewHost> make_platform_plugin_view_host(
    View&, const PluginViewHost::Options&) {
    runtime::log_error("PluginViewHost::create: Vellum has no plug-in editor host on Android, so no "
                       "editor was created. PluginViewHost::set_factory can supply one.");
    return nullptr;
}

}  // namespace vellum::view::detail
