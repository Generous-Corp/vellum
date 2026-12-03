// A minimal reader of a Perfetto trace file for the framework's trace tests:
// it walks the TracePacket protobuf without Perfetto's own decoder and records
// the slice, instant, counter-track and interned event names it finds.

#pragma once

#include <cstddef>
#include <cstdint>
#include <set>
#include <string>

namespace trace_shape {

struct Reader final {
    const std::uint8_t* data;
    std::size_t size;
    std::size_t at = 0;

    bool done() const { return at >= size; }

    bool varint(std::uint64_t& out) {
        out = 0;
        for (int shift = 0; shift < 64; shift += 7) {
            if (at >= size) return false;
            const std::uint8_t byte = data[at++];
            out |= static_cast<std::uint64_t>(byte & 0x7F) << shift;
            if ((byte & 0x80) == 0) return true;
        }
        return false;
    }

    // One field: its number, wire type, and the bytes of a length-delimited value.
    bool field(std::uint64_t& number, std::uint64_t& wire, std::uint64_t& value, Reader& body) {
        std::uint64_t key = 0;
        if (!varint(key)) return false;
        number = key >> 3;
        wire = key & 7;
        switch (wire) {
        case 0:
            return varint(value);
        case 1:
            if (size - at < 8) return false;
            at += 8;
            return true;
        case 5:
            if (size - at < 4) return false;
            at += 4;
            return true;
        case 2: {
            std::uint64_t length = 0;
            if (!varint(length) || length > size - at) return false;
            body = Reader{data + at, static_cast<std::size_t>(length)};
            at += static_cast<std::size_t>(length);
            return true;
        }
        default:
            return false;
        }
    }
};

struct TraceShape final {
    bool well_formed = true;
    std::size_t packets = 0;
    std::size_t track_events = 0;
    std::size_t slice_begins = 0;
    std::size_t slice_ends = 0;
    std::size_t instants = 0;
    std::size_t counters = 0;
    std::set<std::string> slice_names;
    std::set<std::string> instant_names;
    std::set<std::string> counter_tracks;
    std::set<std::string> interned_names;
};

inline std::string text(const Reader& body) {
    return std::string(reinterpret_cast<const char*>(body.data), body.size);
}

// A Perfetto trace is a sequence of TracePacket messages (field 1 of the file).
// Packet field 11 is a TrackEvent: field 9 is its type (1 begin, 2 end, 3
// instant, 4 counter) and field 23 a name held in the event itself. Field 12 is
// interned data, whose field 2 lists event names; field 60 is a track
// descriptor, whose field 2 (a dynamic name) or field 10 (a static one) names a
// track; a counter's track is named for the counter.
inline TraceShape read_shape(const std::string& bytes) {
    TraceShape shape;
    Reader file{reinterpret_cast<const std::uint8_t*>(bytes.data()), bytes.size()};
    while (!file.done()) {
        std::uint64_t number = 0, wire = 0, value = 0;
        Reader packet{nullptr, 0};
        if (!file.field(number, wire, value, packet) || number != 1 || wire != 2) {
            shape.well_formed = false;
            return shape;
        }
        ++shape.packets;
        while (!packet.done()) {
            Reader body{nullptr, 0};
            if (!packet.field(number, wire, value, body)) {
                shape.well_formed = false;
                return shape;
            }
            if (wire != 2) continue;
            const auto packet_field = number;
            if (packet_field == 11) {
                ++shape.track_events;
                std::uint64_t type = 0;
                std::string name;
                while (!body.done()) {
                    Reader inner{nullptr, 0};
                    if (!body.field(number, wire, value, inner)) {
                        shape.well_formed = false;
                        return shape;
                    }
                    if (number == 9 && wire == 0) type = value;
                    if (number == 23 && wire == 2) name = text(inner);
                }
                shape.slice_begins += type == 1;
                shape.slice_ends += type == 2;
                shape.instants += type == 3;
                shape.counters += type == 4;
                if (type == 1 && !name.empty()) shape.slice_names.insert(name);
                if (type == 3 && !name.empty()) shape.instant_names.insert(name);
            } else if (packet_field == 12 || packet_field == 60) {
                while (!body.done()) {
                    Reader inner{nullptr, 0};
                    if (!body.field(number, wire, value, inner)) {
                        shape.well_formed = false;
                        return shape;
                    }
                    if (wire != 2) continue;
                    if (packet_field == 60 && (number == 2 || number == 10))
                        shape.counter_tracks.insert(text(inner));
                    if (packet_field == 12 && number == 2) {
                        while (!inner.done()) {
                            Reader event_name{nullptr, 0};
                            if (!inner.field(number, wire, value, event_name)) {
                                shape.well_formed = false;
                                return shape;
                            }
                            if (number == 2 && wire == 2) shape.interned_names.insert(text(event_name));
                        }
                    }
                }
            }
        }
    }
    return shape;
}

}  // namespace trace_shape
