// A small plugin editor: parameters in a StateStore, shown and changed by
// widgets, painted by Skia's CPU surface so that Node can run it.

#include <vellum/runtime/log.hpp>
#include <vellum/state/store.hpp>
#include <vellum/view/screenshot.hpp>
#include <vellum/view/theme.hpp>
#include <vellum/view/theme_presets.hpp>
#include <vellum/web/browser_window_host.hpp>
#include <vellum/view/widgets.hpp>
#include <vellum/view/window_host.hpp>

#include "include/core/SkPaint.h"
#include "include/core/SkShader.h"

#include <cstdint>
#include <cstdio>
#include <exception>
#include <memory>
#include <vector>

using namespace vellum;

namespace {

int failures = 0;

void check(bool ok, const char* what) {
    if (!ok) {
        std::printf("FAIL %s\n", what);
        ++failures;
    }
}

} // namespace

// What the page's module exports. There is no page here, so it is only linked.
extern "C" int page_open() {
    static view::View root;
    web::install_browser_window_host();
    static const auto window = view::WindowHost::create(root, view::WindowOptions{});
    return window != nullptr;
}

int main() {
    constexpr state::ParamID kMix = 1;
    state::StateStore store;
    store.add_parameter({.id = kMix, .name = "Mix", .range = {0, 1, 0.25f}});
    check(store.get_value(kMix) == 0.25f, "a parameter starts at its default");

    view::View root;
    root.set_theme(view::Theme::dark());
    root.flex().direction = view::FlexDirection::column;
    auto label = std::make_unique<view::Label>("Mix");
    label->flex().preferred_height = 30;
    root.add_child(std::move(label));
    auto slider = std::make_unique<view::Fader>();
    slider->flex().preferred_height = 100;
    slider->on_change = [&](float value) { store.set_value(kMix, value); };
    view::Fader* fader = slider.get();
    root.add_child(std::move(slider));

    float heard = -1;
    auto listener = store.add_listener(
        [&](state::ParamID id, float value) {
            if (id == kMix)
                heard = value;
        },
        state::ListenerThread::Main);

    auto paint = [&] {
        std::uint32_t width = 0, height = 0;
        return view::render_to_rgba(root, 200, 140, 1.0f, &width, &height);
    };
    fader->set_value(store.get_value(kMix));
    const auto before = paint();
    const auto bounds = fader->bounds();
    fader->simulate_click({bounds.width / 2, 4});
    store.pump_listeners();
    check(store.get_value(kMix) != 0.25f, "a click on the fader reaches the store");
    check(heard == store.get_value(kMix), "the store tells its main-thread listener");
    const auto after = paint();
    check(before.size() == 200 * 140 * 4 && before.size() == after.size() && before != after,
          "the changed fader is painted");

    // The label is text on a plain background: other colors mean shaped glyphs.
    bool glyphs = false;
    for (std::size_t i = 4; i < 200 * 30 * 4; i += 4)
        glyphs = glyphs || before[i] != before[0];
    check(glyphs, "the label's text is painted");

    // Passes a smart pointer to Skia, which traps unless the package gives this
    // file the calling convention the archive was built with.
    SkPaint skia_paint;
    skia_paint.setShader(SkShaders::Color(SK_ColorRED));
    check(skia_paint.getShader() != nullptr, "Skia keeps a shader passed to it");

    bool caught = false;
    try {
        view::Theme::from_json("{");
    } catch (const std::exception&) {
        caught = true;
    }
    check(caught, "an error the library throws can be caught");

    runtime::log_info("editor finished");
    if (failures == 0)
        std::puts("web view consumer passed");
    return failures == 0 ? 0 : 1;
}
