#define NOMINMAX
#include <windows.h>
#include <pulp/format/processor.hpp>
#include <algorithm>
int loudest(int a, int b) { return std::max(a, b); }
struct Gain : pulp::format::Processor {
  pulp::format::PluginDescriptor descriptor() const override { return {.name = "Gain Demo", .manufacturer = "Acme", .bundle_id = "com.acme.gain", .version = "1.0.0"}; }
  void define_parameters(pulp::state::StateStore&) override {}
  void prepare(const pulp::format::PrepareContext&) override {}
  void process(pulp::audio::BufferView<float>&, const pulp::audio::BufferView<const float>&, pulp::midi::MidiBuffer&, pulp::midi::MidiBuffer&, const pulp::format::ProcessContext&) override {}
};
std::unique_ptr<pulp::format::Processor> make_gain() { return std::make_unique<Gain>(); }
