#include <pulp/format/processor.hpp>
#include <pulp/format/standalone.hpp>

#include <cstdio>
#include <memory>

using namespace pulp;

class ConsumerProcessor final : public format::Processor {
  public:
    format::PluginDescriptor descriptor() const override {
        format::PluginDescriptor d;
        d.name = CONSUMER_NAME;
        d.manufacturer = "Pulp";
        d.bundle_id = "dev.pulp.test.consumer-app";
        d.version = "1.0.0";
        return d;
    }
    void define_parameters(state::StateStore& store) override {
        store.add_parameter({.id = 1, .name = "Amount", .range = {0.0f, 1.0f, 0.25f}});
    }
    void prepare(const format::PrepareContext&) override {}
    void process(audio::BufferView<float>& out, const audio::BufferView<const float>&,
                 midi::MidiBuffer&, midi::MidiBuffer&, const format::ProcessContext&) override {
        out.clear();
    }
};

int main() {
    format::StandaloneApp app(
        []() -> std::unique_ptr<format::Processor> { return std::make_unique<ConsumerProcessor>(); });
    format::StandaloneConfig config;
    config.buffer_size = 256;
    app.set_config(config);
    const bool ran = app.run_with_editor(false);
    std::printf("app: buffer %d, value %.4f, ran %s\n", app.config().buffer_size,
                static_cast<double>(app.state().get_value(1)), ran ? "yes" : "no");
    return ran ? 0 : 1;
}
