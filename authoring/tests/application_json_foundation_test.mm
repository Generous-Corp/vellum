// Compares the portable JSON reader and writer with Foundation's, which the
// Mac application host has used so far, on generated documents.

#include "application_json.hpp"

#import <Foundation/Foundation.h>

#include <cmath>
#include <iostream>
#include <random>
#include <string>
#include <string_view>
#include <vector>

namespace json = vellum::authoring::application_json;

namespace {

constexpr int kDocuments = 20000;
constexpr const char* kNote =
    "Foundation is the reference here. A macOS update can change what it accepts, such as one\n"
    "trailing comma. If this began with a new macOS and no change to application_json, Foundation\n"
    "changed: decide whether to follow it.\n";

bool same(id expected, const json::Value& actual) {
    if ([expected isKindOfClass:NSNull.class]) return actual.is_null();
    if ([expected isKindOfClass:NSNumber.class]) {
        if (CFGetTypeID((__bridge CFTypeRef)expected) == CFBooleanGetTypeID()) {
            return actual.is_bool() && actual.boolean() == [expected boolValue];
        }
        const double value = [expected doubleValue];
        return actual.is_number() && actual.number() == value &&
               std::signbit(actual.number()) == std::signbit(value);
    }
    if ([expected isKindOfClass:NSString.class]) {
        NSData* bytes = [expected dataUsingEncoding:NSUTF8StringEncoding];
        return actual.is_string() &&
               actual.string() == std::string_view(static_cast<const char*>(bytes.bytes), bytes.length);
    }
    if ([expected isKindOfClass:NSArray.class]) {
        NSArray* items = expected;
        if (!actual.is_array() || actual.array().size() != items.count) return false;
        for (NSUInteger index = 0; index < items.count; ++index) {
            if (!same(items[index], actual.array()[index])) return false;
        }
        return true;
    }
    NSDictionary* members = expected;
    if (!actual.is_object() || actual.object().size() != members.count) return false;
    for (NSString* key in members) {
        NSData* bytes = [key dataUsingEncoding:NSUTF8StringEncoding];
        if (!same(members[key], actual[std::string_view(
                static_cast<const char*>(bytes.bytes), bytes.length)])) return false;
    }
    return true;
}

class Generator final {
public:
    std::string document() {
        std::string text = container(0);
        // Half of the documents are damaged, so refusals are compared too.
        if (pick(2) == 0) {
            static const std::string kDamage = "{}[]\",:\\0-+.eEu \x01\x7F\xC3";
            const std::size_t position = pick(text.size());
            switch (pick(3)) {
            case 0: text.erase(position, 1); break;
            case 1: text.insert(position, 1, kDamage[pick(kDamage.size())]); break;
            default: text[position] = kDamage[pick(kDamage.size())]; break;
            }
        }
        return text;
    }

private:
    std::size_t pick(std::size_t count) { return engine_() % count; }

    std::string number() {
        // No very long, large or small numbers: Foundation refuses or misrounds
        // some of them.
        static const std::vector<std::string> kNumbers{
            "0", "-0", "-0.0", "1", "-1", "44", "0.5", "0.1", "1e3", "2E-7", "12.75", "1e21",
            "123456789.125", "65536"};
        if (pick(2) == 0) return kNumbers[pick(kNumbers.size())];
        return std::to_string(pick(100000)) + "." + std::to_string(pick(1000));
    }

    std::string string(bool key) {
        static const std::vector<std::string> kPieces{
            "a", "b", "Z", "B", "0", "7", "10", "007", "_", "-", ".", "/", "$", " ", "width", "Color",
            "\\n", "\\\"", "\\/", "\\u00e9", "\\uD83D\\uDE00", "\\u001f"};
        // Keys leave out the last three pieces: the writers order those differently.
        const std::size_t pieces = kPieces.size() - (key ? 3U : 0U);
        std::string text = "\"";
        for (std::size_t count = pick(5); count > 0; --count) text += kPieces[pick(pieces)];
        return text + "\"";
    }

    std::string container(int depth) {
        const bool object = pick(3) != 0;
        std::string text = object ? "{" : "[";
        const std::size_t count = pick(6);
        for (std::size_t index = 0; index < count; ++index) {
            if (index > 0) text += pick(4) == 0 ? " , " : ",";
            if (object) text += string(true) + ":";
            const std::size_t kind = depth < 4 ? pick(7) : pick(5);
            text += kind == 0   ? "true"
                    : kind == 1 ? "null"
                    : kind == 2 ? string(false)
                    : kind < 5  ? number()
                                : container(depth + 1);
        }
        return text + (object ? "}" : "]");
    }

    // A fixed seed, and a raw engine rather than a distribution, so every run
    // and every standard library generate the same documents.
    std::mt19937 engine_{20261231U};
};

}  // namespace

int main() {
    @autoreleasepool {
        Generator generator;
        int accepted = 0;
        for (int index = 0; index < kDocuments; ++index) {
            @autoreleasepool {
                const std::string text = generator.document();
                NSData* data = [NSData dataWithBytes:text.data() length:text.size()];
                id expected = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
                json::Value actual;
                std::string error;
                const bool parsed = json::parse(text, actual, &error);
                if (parsed != (expected != nil) || (parsed && !same(expected, actual))) {
                    std::cerr << kNote << "FAILED: the readers differ on document " << index << ": " << text
                              << "\nportable: " << (parsed ? "accepted" : error) << '\n';
                    return 1;
                }
                if (!parsed) continue;
                ++accepted;
                NSData* sorted = [NSJSONSerialization dataWithJSONObject:expected
                                                                 options:NSJSONWritingSortedKeys
                                                                   error:nil];
                const std::string written = json::write_sorted(actual);
                if (written != std::string_view(static_cast<const char*>(sorted.bytes), sorted.length)) {
                    std::cerr << kNote << "FAILED: the writers differ on document " << index << ": " << text
                              << "\nportable:   " << written << "\nFoundation: "
                              << std::string(static_cast<const char*>(sorted.bytes), sorted.length)
                              << '\n';
                    return 1;
                }
            }
        }
        std::cout << kDocuments << " documents compared, " << accepted << " accepted by both\n";
        // Both outcomes have to be common for the comparison to mean anything.
        return accepted > kDocuments / 2 && accepted < kDocuments * 9 / 10 ? 0 : 1;
    }
}
