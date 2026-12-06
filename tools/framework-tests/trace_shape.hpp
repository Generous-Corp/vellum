// A minimal reader of a Perfetto trace file for the framework's trace tests.
// It walks the TracePacket protobuf without Perfetto's own decoder.
// read_shape() records the slice, instant, counter-track and interned event
// names it finds; read_events() resolves each track event's interned name,
// categories and debug annotations on its packet sequence and ties a counter
// sample to its track's name.

#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <map>
#include <set>
#include <string>
#include <utility>
#include <vector>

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
            value = 0;
            for (int i = 0; i < 8; ++i)
                value |= static_cast<std::uint64_t>(data[at + i]) << (8 * i);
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


// One decoded track event. type is TrackEvent.Type (1 slice begin, 2 slice
// end, 3 instant, 4 counter). name and categories are resolved from interning
// on the event's packet sequence when the event carries iids.
struct Event final {
    std::uint64_t type = 0;
    std::string name;
    std::vector<std::string> categories;
    std::uint64_t track_uuid = 0;
    bool has_counter = false;
    double counter = 0.0;
    std::map<std::string, std::int64_t> int_annotations;
};

struct Events final {
    bool well_formed = true;
    std::vector<Event> events;
    std::map<std::uint64_t, std::string> track_names; // track uuid -> name
};

namespace detail {

// An interned entry (EventName, EventCategory, DebugAnnotationName): iid 1, name 2.
inline bool interned_entry(Reader entry, std::uint64_t& iid, std::string& name) {
    while (!entry.done()) {
        std::uint64_t number = 0, wire = 0, value = 0;
        Reader inner{nullptr, 0};
        if (!entry.field(number, wire, value, inner)) return false;
        if (number == 1 && wire == 0) iid = value;
        if (number == 2 && wire == 2) name = text(inner);
    }
    return true;
}

using Table = std::map<std::uint64_t, std::string>;

struct Interning final {
    Table names;       // InternedData.event_names (2)
    Table categories;  // InternedData.event_categories (1)
    Table annotations; // InternedData.debug_annotation_names (3)
};

inline bool intern(Reader data, Interning& interning) {
    while (!data.done()) {
        std::uint64_t number = 0, wire = 0, value = 0;
        Reader entry{nullptr, 0};
        if (!data.field(number, wire, value, entry)) return false;
        if (wire != 2) continue;
        Table* table = number == 2   ? &interning.names
                       : number == 1 ? &interning.categories
                       : number == 3 ? &interning.annotations
                                     : nullptr;
        if (!table) continue;
        std::uint64_t iid = 0;
        std::string name;
        if (!interned_entry(entry, iid, name)) return false;
        (*table)[iid] = name;
    }
    return true;
}

// A DebugAnnotation: name_iid 1 or name 10, int_value 4 or uint_value 3.
inline bool annotation(Reader body, const Interning& interning, Event& event) {
    std::string name;
    bool has_int = false;
    std::int64_t int_value = 0;
    while (!body.done()) {
        std::uint64_t number = 0, wire = 0, value = 0;
        Reader inner{nullptr, 0};
        if (!body.field(number, wire, value, inner)) return false;
        if (number == 1 && wire == 0) {
            auto it = interning.annotations.find(value);
            if (it != interning.annotations.end()) name = it->second;
        }
        if (number == 10 && wire == 2) name = text(inner);
        if ((number == 4 || number == 3) && wire == 0) {
            has_int = true;
            int_value = static_cast<std::int64_t>(value);
        }
    }
    if (has_int && !name.empty()) event.int_annotations[name] = int_value;
    return true;
}

inline bool track_event(Reader body, const Interning& interning, Event& event) {
    while (!body.done()) {
        std::uint64_t number = 0, wire = 0, value = 0;
        Reader inner{nullptr, 0};
        if (!body.field(number, wire, value, inner)) return false;
        if (number == 9 && wire == 0) event.type = value;
        if (number == 10 && wire == 0) {
            auto it = interning.names.find(value);
            if (it != interning.names.end()) event.name = it->second;
        }
        if (number == 23 && wire == 2) event.name = text(inner);
        if (number == 3 && wire == 0) {
            auto it = interning.categories.find(value);
            if (it != interning.categories.end()) event.categories.push_back(it->second);
        }
        if (number == 22 && wire == 2) event.categories.push_back(text(inner));
        if (number == 11 && wire == 0) event.track_uuid = value;
        if (number == 30 && wire == 0) {
            event.has_counter = true;
            event.counter = static_cast<double>(static_cast<std::int64_t>(value));
        }
        if (number == 44 && wire == 1) {
            event.has_counter = true;
            std::memcpy(&event.counter, &value, sizeof(double));
        }
        if (number == 4 && wire == 2 && !annotation(inner, interning, event)) return false;
    }
    return true;
}

} // namespace detail

// Every track event in file order, with interning resolved per packet
// sequence (TracePacket.trusted_packet_sequence_id, 10), interned data applied
// from the packet that carries it (12), and a sequence's tables cleared when a
// packet marks its incremental state cleared (sequence_flags 13, bit 1).
inline Events read_events(const std::string& bytes) {
    Events out;
    std::map<std::uint64_t, detail::Interning> sequences;
    Reader file{reinterpret_cast<const std::uint8_t*>(bytes.data()), bytes.size()};
    while (!file.done()) {
        std::uint64_t number = 0, wire = 0, value = 0;
        Reader packet{nullptr, 0};
        if (!file.field(number, wire, value, packet) || number != 1 || wire != 2) {
            out.well_formed = false;
            return out;
        }
        std::uint64_t sequence = 0, flags = 0;
        std::vector<Reader> interned, events, descriptors;
        while (!packet.done()) {
            Reader body{nullptr, 0};
            if (!packet.field(number, wire, value, body)) {
                out.well_formed = false;
                return out;
            }
            if (number == 10 && wire == 0) sequence = value;
            if (number == 13 && wire == 0) flags = value;
            if (wire != 2) continue;
            if (number == 12) interned.push_back(body);
            if (number == 11) events.push_back(body);
            if (number == 60) descriptors.push_back(body);
        }
        auto& interning = sequences[sequence];
        if (flags & 1u) interning = {};
        for (const auto& data : interned) {
            if (!detail::intern(data, interning)) {
                out.well_formed = false;
                return out;
            }
        }
        for (const auto& body : events) {
            Event event;
            if (!detail::track_event(body, interning, event)) {
                out.well_formed = false;
                return out;
            }
            out.events.push_back(std::move(event));
        }
        for (Reader descriptor : descriptors) {
            std::uint64_t uuid = 0;
            std::string name;
            while (!descriptor.done()) {
                Reader inner{nullptr, 0};
                if (!descriptor.field(number, wire, value, inner)) {
                    out.well_formed = false;
                    return out;
                }
                if (number == 1 && wire == 0) uuid = value;
                if ((number == 2 || number == 10) && wire == 2) name = text(inner);
            }
            if (uuid != 0 && !name.empty()) out.track_names[uuid] = name;
        }
    }
    return out;
}

// The first event of @p type named @p name whose only category is @p category.
inline const Event* find_event(const Events& trace, std::uint64_t type, const std::string& name,
                               const std::string& category) {
    for (const auto& event : trace.events) {
        if (event.type == type && event.name == name && event.categories.size() == 1 &&
            event.categories.front() == category)
            return &event;
    }
    return nullptr;
}

// The value of the first counter sample on the track named @p track, or
// false when no sample is on it (a descriptor alone is not one).
inline bool counter_sample(const Events& trace, const std::string& track, double& value) {
    for (const auto& event : trace.events) {
        if (event.type != 4 || !event.has_counter) continue;
        auto it = trace.track_names.find(event.track_uuid);
        if (it != trace.track_names.end() && it->second == track) {
            value = event.counter;
            return true;
        }
    }
    return false;
}

}  // namespace trace_shape
