#import <AppKit/AppKit.h>

#include <vellum/canvas/canvas.hpp>
#include <vellum/platform/main_thread.hpp>
#include <vellum/view/plugin_view_host.hpp>

#include <cstdio>
#include <tuple>

namespace {
namespace canvas = vellum::canvas;
namespace view = vellum::view;

struct TextRoot : view::View {
    int paints = 0;
    void paint(canvas::Canvas& context) override {
        ++paints;
        context.set_font("JetBrains Mono", 12);
        context.fill_text("Level 123", 2, 17);
    }
};

auto initializations(const view::detail::PluginEditorPrewarmCounters& counts) {
    return std::tuple{counts.text_warms, counts.host_classes, counts.accessibility_installs,
                      counts.cpu_layer_stores, counts.font_managers,
                      counts.bundled_typeface_caches, counts.unicode_initializations};
}

int fail(const char* reason) {
    std::fprintf(stderr, "%s\n", reason);
    return 1;
}
} // namespace

int main() {
    @autoreleasepool {
        [NSApplication sharedApplication];
        const auto cold = view::detail::plugin_editor_prewarm_counters();
        vellum::platform::MainThreadScope load_scope;
        view::prewarm_plugin_editor(&load_scope);
        view::prewarm_plugin_editor(&load_scope);

        // The load-owned main queue should initialize AppKit without an editor.
        bool queue_drained = false;
        load_scope.post([&] { queue_drained = true; });
        const auto deadline = [NSDate dateWithTimeIntervalSinceNow:2.0];
        while (!queue_drained && [deadline timeIntervalSinceNow] > 0)
            [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                    beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
        const auto before_open = view::detail::plugin_editor_prewarm_counters();
        if (!queue_drained || before_open.host_classes != cold.host_classes + 2 ||
            before_open.accessibility_installs != cold.accessibility_installs + 1 ||
            before_open.cpu_layer_stores != cold.cpu_layer_stores + 1) {
            view::wait_for_plugin_editor_prewarm();
            return fail("plug-in load did not warm the main-thread editor state");
        }

        auto expected_host = before_open;
        expected_host.text_warms = cold.text_warms + 1;
        expected_host.font_managers = cold.font_managers + 1;
        expected_host.bundled_typeface_caches = cold.bundled_typeface_caches + 1;
        expected_host.unicode_initializations = cold.unicode_initializations + 1;
        for (int open = 0; open < 2; ++open) {
            TextRoot root;
            root.set_bounds({0, 0, 128, 32});
            view::PluginViewHost::Options options;
            options.size = {128, 32};
            options.use_gpu = false;
            options.offscreen = true;
            auto host = view::PluginViewHost::create(root, options);
            if (!host) return fail("editor host creation failed");

            const auto warm = view::detail::plugin_editor_prewarm_counters();
            if (initializations(warm) != initializations(expected_host) ||
                warm.paragraph_builds <= cold.paragraph_builds)
                return fail("editor host creation did not join the one text warmup");

            if (host->capture_back_buffer_png().empty() || root.paints != 1)
                return fail("CPU editor did not paint text");
            if (initializations(view::detail::plugin_editor_prewarm_counters()) !=
                initializations(warm))
                return fail("editor paint repeated process initialization");
        }
    }
    return 0;
}
