#include <pulp/format/clap_entry.hpp>
std::unique_ptr<pulp::format::Processor> make_gain();
PULP_CLAP_PLUGIN(make_gain)
