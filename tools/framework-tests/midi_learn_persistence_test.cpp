// Faithful port of the chunk and JSON cases of Pulp's test/test_midi_learn_persistence.cpp.
// The engine and undo cases need the MIDI-learn engine, which is not part of this port.
#include "catch_shim.hpp"

#include <vellum/state/midi_learn_persistence.hpp>

#include <cmath>
#include <cstring>
#include <vector>

using namespace vellum::state;
using Status = MidiMapParseResult::Status;

namespace {

MidiMapping mk(MidiSourceKind kind, uint8_t ch, uint16_t number, ParamID id) {
    MidiMapping m;
    m.source = {kind, ch, number};
    m.id = id;
    return m;
}

std::vector<MidiMapping> sample() {
    std::vector<MidiMapping> v;
    auto a = mk(MidiSourceKind::cc7, 3, 74, 1);
    a.scale = {0.25f, 0.75f};
    a.takeover = TakeoverMode::pickup;
    v.push_back(a);
    auto b = mk(MidiSourceKind::cc7, MidiSource::kOmni, 16, 2);
    b.mode = RelativeMode::signed_bit;
    b.relative = {0.02f, 0.5f};
    v.push_back(b);
    v.push_back(mk(MidiSourceKind::cc14, 0, 7, 3));
    auto d = mk(MidiSourceKind::nrpn, 1, 1155, 4);
    d.feedback = true;
    v.push_back(d);
    v.push_back(mk(MidiSourceKind::rpn, 2, 2, 5));
    v.push_back(mk(MidiSourceKind::pitch_bend, 0, 0, 6));
    v.push_back(mk(MidiSourceKind::channel_pressure, 4, 0, 7));
    v.push_back(mk(MidiSourceKind::poly_pressure, 0, 61, 8));
    auto e = mk(MidiSourceKind::program_change, 0, 12, 9);
    e.scale = {1.0f, 0.0f};
    v.push_back(e);
    return v;
}

void check_same(const std::vector<MidiMapping>& got, const std::vector<MidiMapping>& want) {
    REQUIRE(got.size() == want.size());
    for (std::size_t i = 0; i < want.size(); ++i) {
        auto w = want[i];
        auto g = got[i];
        w.uid = g.uid = 0;
        CHECK(g == w);
    }
}

uint32_t fnv(const uint8_t* p, std::size_t n) {
    uint32_t h = 2166136261u;
    for (std::size_t i = 0; i < n; ++i) {
        h ^= p[i];
        h *= 16777619u;
    }
    return h;
}

} // namespace


TEST_CASE("chunk: every source kind round-trips", "[state][midi-learn][persistence]") {
    const auto in = sample();
    const auto bytes = serialize_midi_mappings(in);
    const auto out = parse_midi_mappings(bytes);
    CHECK(out.status == Status::ok);
    CHECK(out.version == kMidiMapChunkVersion);
    CHECK(out.dropped == 0);
    check_same(out.mappings, in);
}


TEST_CASE("chunk: the wire layout is pinned", "[state][midi-learn][persistence]") {
    MidiMapping m = mk(MidiSourceKind::cc7, 0, 74, 1);
    m.relative = {1.0f / 128.0f, 0.0f};
    const auto bytes = serialize_midi_mappings(std::vector{m});
    REQUIRE(bytes.size() == 16 + 28);
    CHECK(std::memcmp(bytes.data(), "PMLN", 4) == 0);
    CHECK(bytes[4] == 1); // version, little-endian
    CHECK(bytes[5] == 0);
    CHECK(bytes[6] == 28); // record size
    CHECK(bytes[8] == 1);  // count
    const uint8_t record[28] = {0x00, 0x00, 0x4A, 0x00, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00,
                                0x00, 0x00, 0x00, 0x00, 0x80, 0x3F, 0x00, 0x00, 0x00, 0x00,
                                0x00, 0x00, 0x00, 0x3C, 0x00, 0x00, 0x00, 0x00};
    CHECK(std::memcmp(bytes.data() + 16, record, 28) == 0);
    const uint32_t sum = fnv(record, 28);
    CHECK(bytes[12] == (sum & 0xFF));
    CHECK(bytes[15] == (sum >> 24));
}


TEST_CASE("chunk: state saved before mappings existed is an empty ok",
          "[state][midi-learn][persistence]") {
    const auto out = parse_midi_mappings({});
    CHECK(out.status == Status::ok);
    CHECK(out.mappings.empty());
    const auto zero = parse_midi_mappings(serialize_midi_mappings({}));
    CHECK(zero.status == Status::ok);
    CHECK(zero.mappings.empty());
}


TEST_CASE("chunk: a newer version loads its known fields", "[state][midi-learn][persistence]") {
    const auto in = sample();
    auto bytes = serialize_midi_mappings(in);
    // Rewrite as version 2 with 4 extra bytes per record, which an older
    // reader must skip.
    const std::size_t n = in.size();
    std::vector<uint8_t> v2(bytes.begin(), bytes.begin() + 16);
    v2[4] = 2;
    v2[6] = 32;
    for (std::size_t i = 0; i < n; ++i) {
        v2.insert(v2.end(), bytes.begin() + 16 + i * 28, bytes.begin() + 16 + (i + 1) * 28);
        for (int k = 0; k < 4; ++k)
            v2.push_back(0xEE);
    }
    const auto out = parse_midi_mappings(v2);
    CHECK(out.status == Status::newer_version);
    CHECK(out.version == 2);
    check_same(out.mappings, in);

    // A newer record smaller than the fields we need is unusable.
    auto small = v2;
    small[6] = 20;
    CHECK(parse_midi_mappings(small).status == Status::corrupt);
}


TEST_CASE("chunk: damaged data is rejected without partial results",
          "[state][midi-learn][persistence]") {
    const auto good = serialize_midi_mappings(sample());

    auto bad_magic = good;
    bad_magic[0] = 'X';
    CHECK(parse_midi_mappings(bad_magic).status == Status::corrupt);

    CHECK(parse_midi_mappings(std::span<const uint8_t>(good.data(), 10)).status == Status::corrupt);
    CHECK(parse_midi_mappings(std::span<const uint8_t>(good.data(), good.size() - 1)).status ==
          Status::corrupt);

    auto flipped = good;
    flipped[16 + 30] ^= 0x01;
    const auto r = parse_midi_mappings(flipped);
    CHECK(r.status == Status::corrupt);
    CHECK(r.mappings.empty());

    // A count that claims more records than the buffer holds must not allocate or read past it.
    auto huge = good;
    huge[8] = huge[9] = huge[10] = huge[11] = 0xFF;
    CHECK(parse_midi_mappings(huge).status == Status::corrupt);

    auto zero_version = good;
    zero_version[4] = zero_version[5] = 0;
    CHECK(parse_midi_mappings(zero_version).status == Status::corrupt);
}


TEST_CASE("chunk: invalid records are dropped and counted", "[state][midi-learn][persistence]") {
    auto in = sample();
    auto bytes = serialize_midi_mappings(in);
    // Record 0: source kind out of range. Record 1: channel 20. Record 2: cc14 number 40.
    bytes[16 + 0 * 28 + 0] = 99;
    bytes[16 + 1 * 28 + 1] = 20;
    bytes[16 + 2 * 28 + 2] = 40;
    // Fix the checksum so only the field validation is exercised.
    const uint32_t sum = fnv(bytes.data() + 16, bytes.size() - 16);
    for (int i = 0; i < 4; ++i)
        bytes[12 + i] = static_cast<uint8_t>(sum >> (8 * i));
    const auto out = parse_midi_mappings(bytes);
    CHECK(out.status == Status::ok);
    CHECK(out.dropped == 3);
    CHECK(out.mappings.size() == in.size() - 3);
}


TEST_CASE("chunk: capacity is enforced on both sides", "[state][midi-learn][persistence]") {
    std::vector<MidiMapping> many;
    for (uint32_t i = 0; i < kMaxMidiMappings + 10; ++i)
        many.push_back(mk(MidiSourceKind::poly_pressure, static_cast<uint8_t>(i % 16),
                          static_cast<uint16_t>(i % 128), 1));
    const auto out = parse_midi_mappings(serialize_midi_mappings(many));
    CHECK(out.mappings.size() == kMaxMidiMappings);
    CHECK(out.status == Status::ok);
}


TEST_CASE("json: round trip and tolerant parsing", "[state][midi-learn][persistence][json]") {
    const auto in = sample();
    const auto text = midi_mappings_to_json(in);
    const auto out = midi_mappings_from_json(text);
    CHECK(out.status == Status::ok);
    CHECK(out.dropped == 0);
    check_same(out.mappings, in);

    // Unknown kind and out-of-range fields drop only that entry.
    const auto mixed = midi_mappings_from_json(R"({"version":1,"mappings":[
        {"source":{"kind":"cc7","channel":"omni","number":10},"param":1},
        {"source":{"kind":"theremin","channel":0,"number":1},"param":2},
        {"source":{"kind":"cc7","channel":16,"number":1},"param":3},
        {"source":{"kind":"cc7","channel":0,"number":200},"param":4},
        {"source":{"kind":"cc7","channel":0,"number":11},"param":5,"mode":"sideways"},
        7,
        {"source":{"kind":"pitch_bend","channel":2,"number":0},"param":6,"min":1.0,"max":0.0}]})");
    CHECK(mixed.status == Status::ok);
    CHECK(mixed.dropped == 5);
    REQUIRE(mixed.mappings.size() == 2);
    CHECK(mixed.mappings[0].source.channel == MidiSource::kOmni);
    CHECK(std::fabs((mixed.mappings[1].scale.min) - 1.0f) <= 1e-6f);
    CHECK(std::fabs((mixed.mappings[1].scale.max) - 0.0f) <= 1e-6f);

    CHECK(midi_mappings_from_json("not json").status == Status::corrupt);
    CHECK(midi_mappings_from_json("[]").status == Status::corrupt);
    CHECK(midi_mappings_from_json(R"({"mappings":[]})").status == Status::corrupt);
    CHECK(midi_mappings_from_json(R"({"version":1})").status == Status::corrupt);
    CHECK(midi_mappings_from_json(R"({"version":7,"mappings":[]})").status ==
          Status::newer_version);
}


TEST_CASE("json: out-of-range numbers drop the entry without a narrowing cast",
          "[state][midi-learn][persistence][json]") {
    // Each bad entry sits between two good ones: neighbours are kept, the bad one is counted.
    const auto out = midi_mappings_from_json(R"({"version":1,"mappings":[
        {"source":{"kind":"cc7","channel":0,"number":1},"param":1},
        {"source":{"kind":"cc7","channel":0,"number":1e30},"param":2},
        {"source":{"kind":"cc7","channel":0,"number":-1},"param":3},
        {"source":{"kind":"cc7","channel":0,"number":2},"param":-5},
        {"source":{"kind":"cc7","channel":0,"number":3},"param":1e30},
        {"source":{"kind":"cc7","channel":0,"number":4},"param":4294967296},
        {"source":{"kind":"cc7","channel":1e30,"number":5},"param":6},
        {"source":{"kind":"cc7","channel":0,"number":6},"param":7}]})");
    CHECK(out.status == Status::ok);
    CHECK(out.dropped == 6);
    REQUIRE(out.mappings.size() == 2);
    CHECK(out.mappings[0].id == 1);
    CHECK(out.mappings[0].source.number == 1);
    CHECK(out.mappings[1].id == 7);
    CHECK(out.mappings[1].source.number == 6);
}


TEST_CASE("json: float fields beyond float range are limited, not undefined",
          "[state][midi-learn][persistence][json]") {
    const auto out = midi_mappings_from_json(R"({"version":1,"mappings":[
        {"source":{"kind":"cc7","channel":0,"number":1},"param":1,"min":-1e300,"max":1e300,
         "relative":{"step":1e300,"acceleration":-1e300}},
        {"source":{"kind":"cc7","channel":0,"number":2},"param":2,"min":1e300,"max":-1e300}]})");
    CHECK(out.status == Status::ok);
    REQUIRE(out.mappings.size() == 2);
    CHECK(std::fabs((out.mappings[0].scale.min) - 0.0f) <= 1e-6f);
    CHECK(std::fabs((out.mappings[0].scale.max) - 1.0f) <= 1e-6f);
    CHECK(std::isfinite(out.mappings[0].relative.step));
    CHECK(std::isfinite(out.mappings[0].relative.acceleration));
    CHECK(std::fabs((out.mappings[1].scale.min) - 1.0f) <= 1e-6f);
    CHECK(std::fabs((out.mappings[1].scale.max) - 0.0f) <= 1e-6f);
}


TEST_CASE("chunk and json: corrupt input never yields partial or invalid records",
          "[state][midi-learn][persistence]") {
    const auto in = sample();
    const auto good = serialize_midi_mappings(in);
    { // Bad magic
        auto bytes = good;
        bytes[0] ^= 0xFF;
        const auto out = parse_midi_mappings(bytes);
        CHECK(out.status == Status::corrupt);
        CHECK(out.mappings.empty());
    }
    { // Bad checksum with intact records
        auto bytes = good;
        bytes.back() ^= 0x55;
        const auto out = parse_midi_mappings(bytes);
        CHECK(out.status == Status::corrupt);
        CHECK(out.mappings.empty());
    }
    { // Truncated mid-record
        auto bytes = good;
        bytes.resize(bytes.size() - 5);
        const auto out = parse_midi_mappings(bytes);
        CHECK(out.status == Status::corrupt);
        CHECK(out.mappings.empty());
    }
    { // A round trip through both forms keeps every valid record
        check_same(parse_midi_mappings(good).mappings, in);
        check_same(midi_mappings_from_json(midi_mappings_to_json(in)).mappings, in);
    }
}


int main() { return framework_test::run_all(); }
