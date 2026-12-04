#include <vellum/view/plugin_view_host.hpp>

#include <vellum/canvas/paragraph_cache.hpp>

#include <atomic>
#include <mutex>
#include <utility>

namespace vellum::view {
namespace detail {
std::unique_ptr<PluginViewHost> make_platform_plugin_view_host(
    View&, const PluginViewHost::Options&);
}
namespace {
std::mutex& factory_mutex() { static std::mutex m; return m; }
std::atomic<int>& open_editor_hosts() { static std::atomic<int> n{0}; return n; }
PluginViewHost::Factory& factory_slot() { static PluginViewHost::Factory f; return f; }
}

void PluginViewHost::set_factory(Factory f) { std::lock_guard lock(factory_mutex()); factory_slot() = std::move(f); }
void PluginViewHost::clear_factory() { std::lock_guard lock(factory_mutex()); factory_slot() = {}; }
bool PluginViewHost::has_factory() { std::lock_guard lock(factory_mutex()); return static_cast<bool>(factory_slot()); }
void register_platform_plugin_view_host() {}

std::unique_ptr<PluginViewHost> PluginViewHost::create(View& root, Size size) {
    Options options;
    options.size = size;
    return create(root, options);
}

std::unique_ptr<PluginViewHost> PluginViewHost::create(View& root, const Options& options) {
    Factory f;
    { std::lock_guard lock(factory_mutex()); f = factory_slot(); }
    auto host = f ? f(root, options) : detail::make_platform_plugin_view_host(root, options);
    if (host) {
        root.set_plugin_view_host(host.get());
        host->root_view_ = &root;
        host->presentation_deferred_ = options.defer_presentation;
        host->counted_editor_ = true;
        open_editor_hosts().fetch_add(1, std::memory_order_relaxed);
    }
    return host;
}

namespace detail {
// A closed editor leaves no text behind: the paragraphs only it drew are
// dropped, and when the last editor host in the process closes, the cache is
// cleared. The next editor builds what it draws again.
void release_editor_caches(bool counted) {
    if (!counted)
        return;
    const bool last = open_editor_hosts().fetch_sub(1, std::memory_order_relaxed) == 1;
    canvas::release_editor_text_caches(last);
}
} // namespace detail
} // namespace vellum::view

