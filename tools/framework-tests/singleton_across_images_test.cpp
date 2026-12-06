// Process-wide state a header exposes is one object in every image.
//
// The mirror's unit libraries compile inline member functions with hidden
// visibility (tools/mirror/VellumMirror.cmake), so a function-local static in
// an inline function would be one object per image. That state is instead
// reached through accessors defined out of line in the library that owns it
// (the log sink registry in the runtime, the disabled hit-test depth in the
// view library). Each case sets the state from this image and reads it back
// through code that runs inside a unit library.

#include "framework_test.hpp"

#include <vellum/runtime/log.hpp>
#include <vellum/state/parameter.hpp>
#include <vellum/state/store.hpp>
#include <vellum/view/view.hpp>

#include <memory>
#include <mutex>
#include <string>
#include <vector>

namespace {

using vellum::view::Point;
using vellum::view::Rect;
using vellum::view::View;

// View::DisabledHitTestScope's depth is reached through an accessor defined
// out of line in the view library. The scope is opened here; View::hit_test
// runs in the view library and must see it.
FRAMEWORK_TEST(a_hit_test_scope_opened_here_is_seen_by_the_view_library) {
    View parent;
    parent.set_bounds(Rect{0, 0, 100, 100});
    auto child = std::make_unique<View>();
    child->set_bounds(Rect{10, 10, 50, 50});
    child->set_enabled(false);
    View* disabled = child.get();
    parent.add_child(std::move(child));

    // Control: without the scope the disabled child is skipped.
    CHECK(parent.hit_test(Point{20, 20}) != disabled);
    {
        View::DisabledHitTestScope include_disabled;
        CHECK(View::DisabledHitTestScope::active());
        CHECK(parent.hit_test(Point{20, 20}) == disabled);
    }
    CHECK(parent.hit_test(Point{20, 20}) != disabled);
}

// The log sink registry is reached through an accessor defined out of line in
// the runtime library (<vellum/runtime/log.hpp>, shared build). The sink is
// installed here; the warning is logged inside the state library.
FRAMEWORK_TEST(a_log_sink_installed_here_receives_a_record_from_the_state_library) {
    std::mutex mutex;
    std::vector<std::string> records;
    auto previous = vellum::runtime::set_log_sink(
        [&](vellum::runtime::LogLevel, std::string_view, std::string_view message) {
            std::lock_guard<std::mutex> lock(mutex);
            records.emplace_back(message);
        });

    vellum::state::StateStore store;
    vellum::state::ParamInfo info;
    info.id = 7;
    info.name = "singleton-probe";
    info.range.min = 0.0f;
    info.range.max = 1.0f;
    info.range.default_value = 5.0f; // out of range: the store warns
    store.add_parameter(info);

    vellum::runtime::set_log_sink(std::move(previous));
    bool seen = false;
    {
        std::lock_guard<std::mutex> lock(mutex);
        for (const auto& r : records)
            if (r.find("singleton-probe") != std::string::npos)
                seen = true;
    }
    CHECK(seen);
}

} // namespace

int main() {
    return framework_test::run_all();
}
