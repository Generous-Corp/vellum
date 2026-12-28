#pragma once
#include <pulp/format/processor.hpp>
namespace trial {
class Plug : public pulp::format::Processor {
public:
    pulp::format::PluginDescriptor descriptor() const override {
        return {.name = "StaticPlug", .manufacturer = "Trial", .bundle_id = "invalid.example.staticplug", .version = "1.0.0",
                .category = pulp::format::PluginCategory::Effect,
                .supported_bus_layouts = {{.inputs = {2}, .outputs = {2}, .name = ""}}};
    }
    void define_parameters(pulp::state::StateStore& s) override {
        s.add_parameter({.id = 1, .name = "Mix", .unit = "%", .range = {0.0f, 100.0f, 100.0f}});
    }
    void prepare(const pulp::format::PrepareContext&) override {}
    void process(pulp::audio::BufferView<float>&, const pulp::audio::BufferView<const float>&, pulp::midi::MidiBuffer&,
                 pulp::midi::MidiBuffer&, const pulp::format::ProcessContext&) override;
};
inline std::unique_ptr<pulp::format::Processor> create_plug() { return std::make_unique<Plug>(); }
}
