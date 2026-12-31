#include "application_json.hpp"

#include <array>
#include <clocale>
#include <cmath>
#include <iostream>
#include <string>
#include <string_view>
#include <vector>

namespace json = vellum::authoring::application_json;
using namespace std::string_view_literals;

namespace {

bool expect(bool condition, std::string_view message) {
    if (!condition) std::cerr << "FAILED: " << message << '\n';
    return condition;
}

bool refused(std::string_view input, std::string_view reason) {
    json::Value value(true);
    std::string error;
    if (json::parse(input, value, &error)) {
        std::cerr << "FAILED: accepted: " << input << '\n';
        return false;
    }
    if (!error.starts_with(reason) || !value.is_bool()) {
        std::cerr << "FAILED: " << input << " gave: " << error << '\n';
        return false;
    }
    return true;
}

bool rewritten(std::string_view input, std::string_view expected) {
    json::Value value;
    std::string error;
    if (!json::parse(input, value, &error)) {
        std::cerr << "FAILED: refused: " << input << ": " << error << '\n';
        return false;
    }
    const std::string output = json::write_sorted(value);
    if (output != expected) {
        std::cerr << "FAILED: wrote " << output << "\n   expected " << expected << '\n';
        return false;
    }
    return true;
}

bool types_stay_apart() {
    json::Value value;
    bool ok = expect(json::parse(R"({"yes":true,"one":1,"none":null,"text":"1","list":[2]})", value),
                     "a plain object parses");
    ok &= expect(value["yes"].is_bool() && !value["yes"].is_number() && value["yes"].boolean() &&
                     value["yes"].number() == 0.0, "a boolean is not a number");
    ok &= expect(value["one"].is_number() && !value["one"].is_bool() && !value["one"].boolean() &&
                     value["one"].number() == 1.0, "a number is not a boolean");
    ok &= expect(value["none"].present() && value["none"].is_null(), "null is present");
    ok &= expect(!value["absent"].present() && !value["absent"].is_null(), "an absent key is missing");
    ok &= expect(!value["absent"]["deeper"].present() && value["absent"].string().empty(),
                 "a missing value reads as empty");
    ok &= expect(value["text"].is_string() && value["text"].number() == 0.0,
                 "a string is not converted to a number");
    ok &= expect(value["list"].array().size() == 1U && value["list"].object().empty(),
                 "an array is not an object");
    return ok;
}

bool documents() {
    bool ok = refused("", "the document must be an array or an object");
    ok &= refused("  ", "the document must be an array or an object");
    ok &= refused("true", "the document must be an array or an object");
    ok &= refused("{} x", "text follows the document");
    ok &= refused("{}\0"sv, "text follows the document");
    ok &= refused("{\"a\":1", "expected a comma or a closing bracket");
    ok &= refused("[1,,2]", "expected a value");
    ok &= refused("[,]", "expected a value");
    ok &= refused("[1}", "expected a comma or a closing bracket");
    ok &= refused("{1:2}", "expected a member name");
    ok &= refused("{\"a\" 2}", "expected a colon");
    ok &= refused("{\"a\":}", "expected a value");
    ok &= refused("[tru]", "expected a value");
    ok &= rewritten("\xEF\xBB\xBF { \"a\" : [ 1 , 2 , ] , } \n", R"({"a":[1,2]})");
    ok &= rewritten(R"({"a":1,"a":2,"\u0061":3})", R"({"a":1})");
    return ok;
}

bool large_objects_keep_the_first_of_a_repeated_key() {
    std::string text = "{";
    for (int round = 0; round < 2; ++round) {
        for (int index = 0; index < 100; ++index) {
            text += "\"k" + std::to_string(index) + "\":" + std::to_string(round) + ",";
        }
    }
    text += "}";
    json::Value value;
    if (!expect(json::parse(text, value) && value.object().size() == 100U,
                "a large object has unique keys")) return false;
    for (const auto& member : value.object()) {
        if (!expect(member.value.number() == 0.0, "the first value stands")) return false;
    }
    return true;
}

bool numbers() {
    bool ok = true;
    for (const auto text : {"[01]"sv, "[-01]"sv}) ok &= refused(text, "a number has a leading zero");
    for (const auto text : {"[1.]"sv, "[1e]"sv, "[1e+]"sv}) ok &= refused(text, "expected a digit");
    for (const auto text : {"[.5]"sv, "[+1]"sv, "[-]"sv, "[NaN]"sv, "[-Infinity]"sv}) {
        ok &= refused(text, "expected a value");
    }
    ok &= refused("[0x10]", "expected a comma");
    for (const auto text : {"[1e999]"sv, "[-1e999]"sv}) ok &= refused(text, "a number is out of range");
    ok &= rewritten("[-0,-0.0,1e3,1.5,0.1,1e-999]", "[0,-0,1000,1.5,0.10000000000000001,0]");
    ok &= rewritten("[18446744073709551615,-9223372036854775808,9007199254740993]",
                    "[18446744073709551615,-9223372036854775808,9007199254740993]");
    ok &= rewritten("[18446744073709551616,-9223372036854775809,1e16,1e17]",
                    "[1.8446744073709552e+19,-9.2233720368547758e+18,10000000000000000,1e+17]");
    return ok;
}

/// A host may run with a decimal comma. Skipped when the system has no such locale.
bool numbers_ignore_the_locale() {
    bool changed = false;
    for (const char* name : {"de_DE.UTF-8", "de_DE", "German_Germany.1252"}) {
        if (std::setlocale(LC_ALL, name) != nullptr) {
            changed = true;
            break;
        }
    }
    if (!changed) std::cerr << "note: no locale with a decimal comma is installed\n";
    const bool ok = rewritten("[1.5]", "[1.5]");
    std::setlocale(LC_ALL, "C");
    return ok;
}

bool strings() {
    bool ok = refused("[\"a", "a string is not closed");
    ok &= refused("[\"\\", "a string is not closed");
    ok &= refused("[\"\t\"]", "a string has an unescaped control character");
    ok &= refused("[\"\0\"]"sv, "a string has an unescaped control character");
    ok &= refused(R"(["\x"])", "unknown escape");
    ok &= refused(R"(["\u12"])", "an escape is not hexadecimal");
    ok &= refused(R"(["\u1)", "an escape is cut off");
    for (const auto text : {R"(["\uD800"])"sv, R"(["\uDC00"])"sv, R"(["\uD800x"])"sv,
                            R"(["\uD800\uD800"])"sv, R"(["\uD800\n"])"sv}) {
        ok &= refused(text, "a surrogate has no partner");
    }
    // A bad continuation, an overlong form, a surrogate, a value above
    // U+10FFFF, a lone continuation and a sequence the document cuts off.
    for (const auto text : {"[\"\xC3\x28\"]"sv, "[\"\xC0\x80\"]"sv, "[\"\xE0\x80\x80\"]"sv,
                            "[\"\xED\xA0\x80\"]"sv, "[\"\xF4\x90\x80\x80\"]"sv, "[\"\x80\"]"sv,
                            "[\"\xF0\x9F\x98"sv}) {
        ok &= refused(text, "a string is not valid UTF-8");
    }
    json::Value value;
    ok &= expect(json::parse(R"(["x\u0000y"])", value) &&
                     value.array().front().string() == "x\0y"sv, "an escaped NUL is kept");
    ok &= rewritten(R"(["\uD834\uDD1E\u00e9\u20AC\/\b\f\n\r\t\u001F\""])",
                    "[\"\xF0\x9D\x84\x9E\xC3\xA9\xE2\x82\xAC\\/\\b\\f\\n\\r\\t\\u001f\\\"\"]");
    return ok;
}

bool nesting() {
    const auto nested = [](std::size_t depth) {
        return std::string(depth, '[') + std::string(depth, ']');
    };
    json::Value value;
    return expect(json::parse(nested(json::kMaximumNesting), value), "the nesting limit is allowed") &&
           refused(nested(json::kMaximumNesting + 1U), "too many nested values") &&
           refused(std::string(1U << 20U, '['), "too many nested values");
}

bool members_are_sorted() {
    return rewritten(
        R"({"b":1,"a10":2,"B":3,"a9":4,"_":5,"Z":6,"":7,"ab":8,"01":9,"1":10,"2":11,"a":12,"A":13,"B7":14,"b007":15,"00b":16,"0B":17})",
        R"({"":7,"_":5,"0B":17,"00b":16,"1":10,"01":9,"2":11,"a":12,"A":13,"a9":4,"a10":2,"ab":8,"b":1,"B":3,"b007":15,"B7":14,"Z":6})");
}

bool any_document_type() {
    json::Value value;
    std::string error;
    bool ok = expect(json::parse_any(" null ", value) && value.is_null(), "a bare null");
    ok &= expect(json::parse_any("-2.5", value) && value.number() == -2.5, "a bare number");
    ok &= expect(json::parse_any(R"("a")", value) && value.string() == "a", "a bare string");
    ok &= expect(json::parse_any(R"({"a":[1]})", value) && value.is_object(), "an object");
    for (const auto input : {"1,"sv, "1 2"sv, ""sv, "nul"sv, "[1"sv}) {
        ok &= expect(!json::parse_any(input, value, &error) && !error.empty() && value.is_object(),
                     "a malformed document is refused and leaves the output alone");
    }
    return ok;
}

bool value_helpers() {
    json::Value value;
    bool ok = expect(json::parse(
        R"({"on":[true,1,-0.5,"yes"," +01","True"],"off":[false,0,"","no","0"," -00","on",null,[1]],)"
        R"("b":2,"a":3,"B":4})", value), "the fixture parses");
    for (const auto& item : value["on"].array()) ok &= expect(json::bool_value(item), "a switch is on");
    for (const auto& item : value["off"].array()) ok &= expect(!json::bool_value(item), "a switch is off");
    ok &= expect(json::number_or_bool(value["on"].array()[0]) == 1.0 &&
                     json::number_or_bool(value["b"]) == 2.0 &&
                     !json::number_or_bool(value["on"].array()[3]) && !json::number_or_bool(value["none"]),
                 "only a boolean and a number count as a number");
    ok &= expect(json::equals(value["on"].array()[3], "yes") && !json::equals(value["b"], "2") &&
                     !json::equals(value["none"], ""), "only a string equals text");
    ok &= expect(json::sorted_keys(value) ==
                     std::vector<std::string_view>{"B", "a", "b", "off", "on"},
                 "keys are in code point order");
    return ok;
}

bool text_helpers() {
    bool ok = expect(json::utf16_length("") == 0U && json::utf16_length("a\u00e9\u20ac") == 3U &&
                         json::utf16_length("\U0001F600a") == 3U, "UTF-16 units are counted");
    ok &= expect(json::valid_utf8("a\U0001F600") && !json::valid_utf8("a\xC3") &&
                     !json::valid_utf8("\xED\xA0\x80"), "UTF-8 is checked");
    ok &= expect(json::hex_number("0F") == 15U && json::hex_number(" 0xffffffff\n") == 0xFFFFFFFFU,
                 "hexadecimal digits are read");
    for (const auto text : {""sv, " "sv, "0x"sv, "12g"sv, "1 2"sv, "-1"sv, "100000000"sv}) {
        ok &= expect(!json::hex_number(text), "other text is not a hexadecimal number");
    }
    char* end = nullptr;
    const std::string length = "1.5px";
    ok &= expect(json::read_double(length, &end) == 1.5 && end == length.c_str() + 3,
                 "a number's end is reported");
    return ok;
}

}  // namespace

int main() {
    std::array results{types_stay_apart(), documents(),
                       large_objects_keep_the_first_of_a_repeated_key(), numbers(),
                       numbers_ignore_the_locale(), strings(), nesting(), members_are_sorted(),
                       any_document_type(), value_helpers(), text_helpers()};
    for (const bool result : results) {
        if (!result) return 1;
    }
    return 0;
}
