// One standalone app for both of Pulp's UIs: three views that ask for a cursor
// and a slider for the screen reader. Only the names of the view layer differ.
#include <pulp/format/processor.hpp>
#include <pulp/format/standalone.hpp>

#if PULP_FORMAT_LEGACY_VIEW
#include <pulp/view/accessibility.hpp>
#include <pulp/view/view.hpp>
namespace ui = pulp::view;
using Base = pulp::format::Processor;
#else
#include <pulp/vellum/view_processor.hpp>
#include <vellum/view/accessibility.hpp>
#include <vellum/view/view.hpp>
namespace ui = ::vellum::view;
using Base = pulp::vellum::ViewProcessor<>;
#endif

#include <cstdio>
#include <memory>
#include <utility>

using namespace pulp;

struct Gain final : ui::View, ui::AccessibilityValueInterface {
    double value = 3;
    double get_current_value() const override { return value; }
    void set_current_value(double next) override {
        value = next;
        std::printf("app: gain is now %.1f\n", value);
        std::fflush(stdout);
    }
    double get_minimum_value() const override { return 0; }
    double get_maximum_value() const override { return 10; }
};

// 400x300. The rest of it asks for no cursor.
struct Root final : ui::View {
    ui::View* text;
    ui::View* hand;
    ui::View* cross;
    ui::View* gain;
    Root() {
        text = add(std::make_unique<ui::View>());
        text->set_cursor(ui::View::CursorStyle::text);
        hand = add(std::make_unique<ui::View>());
        hand->set_cursor(ui::View::CursorStyle::pointer);
        cross = add(std::make_unique<ui::View>());
        cross->set_cursor(ui::View::CursorStyle::crosshair);
        gain = add(std::make_unique<Gain>());
        gain->set_access_role(ui::View::AccessRole::slider);
        gain->set_access_label("Gain");
        place();
    }
    void layout_children() override { place(); }

  private:
    ui::View* add(std::unique_ptr<ui::View> view) {
        auto* raw = view.get();
        add_child(std::move(view));
        return raw;
    }
    void place() {
        text->set_bounds({20, 40, 80, 60});
        hand->set_bounds({140, 40, 80, 60});
        cross->set_bounds({260, 40, 80, 60});
        gain->set_bounds({20, 160, 200, 24});
    }
};

class Plugin final : public Base {
  public:
    format::PluginDescriptor descriptor() const override {
        format::PluginDescriptor d;
        d.name = "Cursor App";
        d.manufacturer = "Pulp";
        d.bundle_id = "dev.pulp.test.cursor-app";
        d.version = "1.0.0";
        return d;
    }
    void define_parameters(state::StateStore&) override {}
    void prepare(const format::PrepareContext&) override {}
    void process(audio::BufferView<float>& out, const audio::BufferView<const float>&,
                 midi::MidiBuffer&, midi::MidiBuffer&, const format::ProcessContext&) override {
        out.clear();
    }
    format::ViewSize view_size() const override {
        return {.preferred_width = 400, .preferred_height = 300};
    }
    std::unique_ptr<ui::View> create_view() override { return std::make_unique<Root>(); }
};

int main() {
    format::StandaloneApp app(
        []() -> std::unique_ptr<format::Processor> { return std::make_unique<Plugin>(); });
    format::StandaloneConfig config;
    app.set_config(config);
    const bool ran = app.run_with_editor(false);
    std::printf("app: ran %s\n", ran ? "yes" : "no");
    return ran ? 0 : 1;
}
