#include "application_json.hpp"

#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <cstdlib>
#include <locale.h>
#include <unordered_set>
#if defined(__APPLE__)
#include <xlocale.h>
#endif

namespace vellum::authoring::application_json {

// strtod reads the process locale's decimal point, and the standard library's
// from_chars for double is missing from some supported toolchains.
double read_double(const std::string& text, char** end) {
#if defined(_WIN32)
    static const _locale_t locale = _create_locale(LC_ALL, "C");
    return _strtod_l(text.c_str(), end, locale);
#else
    static const locale_t locale = newlocale(LC_ALL_MASK, "C", static_cast<locale_t>(nullptr));
    return strtod_l(text.c_str(), end, locale);
#endif
}

namespace {

bool is_digit(char character) { return character >= '0' && character <= '9'; }

void append_utf8(std::string& output, std::uint32_t code) {
    if (code < 0x80U) {
        output.push_back(static_cast<char>(code));
    } else if (code < 0x800U) {
        output.push_back(static_cast<char>(0xC0U | (code >> 6U)));
        output.push_back(static_cast<char>(0x80U | (code & 0x3FU)));
    } else if (code < 0x10000U) {
        output.push_back(static_cast<char>(0xE0U | (code >> 12U)));
        output.push_back(static_cast<char>(0x80U | ((code >> 6U) & 0x3FU)));
        output.push_back(static_cast<char>(0x80U | (code & 0x3FU)));
    } else {
        output.push_back(static_cast<char>(0xF0U | (code >> 18U)));
        output.push_back(static_cast<char>(0x80U | ((code >> 12U) & 0x3FU)));
        output.push_back(static_cast<char>(0x80U | ((code >> 6U) & 0x3FU)));
        output.push_back(static_cast<char>(0x80U | (code & 0x3FU)));
    }
}

/// The length of the well-formed UTF-8 sequence at the start of `text`, or 0.
std::size_t utf8_length(std::string_view text) {
    const auto byte = [&](std::size_t index) { return static_cast<unsigned char>(text[index]); };
    const unsigned char lead = byte(0);
    if (lead < 0x80U) return 1U;
    const std::size_t length = lead >= 0xC2U && lead <= 0xDFU ? 2U
                             : lead >= 0xE0U && lead <= 0xEFU ? 3U
                             : lead >= 0xF0U && lead <= 0xF4U ? 4U
                                                              : 0U;
    if (length == 0U || length > text.size()) return 0U;
    // The second byte's range excludes overlong forms, surrogates and values
    // above U+10FFFF.
    const unsigned char low = lead == 0xE0U ? 0xA0U : lead == 0xF0U ? 0x90U : 0x80U;
    const unsigned char high = lead == 0xEDU ? 0x9FU : lead == 0xF4U ? 0x8FU : 0xBFU;
    if (byte(1) < low || byte(1) > high) return 0U;
    for (std::size_t index = 2; index < length; ++index) {
        if (byte(index) < 0x80U || byte(index) > 0xBFU) return 0U;
    }
    return length;
}

/// An array or object that is still being read. Open containers are kept on
/// the heap, so a deeply nested document does not use the call stack.
struct Open final {
    bool object = false;
    Array items;
    Object members;
    std::string key;
    /// Filled once an object is large enough for a linear search to cost more.
    std::unordered_set<std::string> keys;

    bool has(const std::string& name) {
        constexpr std::size_t kLinearSearchLimit = 32U;
        if (members.size() < kLinearSearchLimit) {
            return std::any_of(members.begin(), members.end(),
                               [&](const Member& member) { return member.key == name; });
        }
        if (keys.empty()) {
            for (const auto& member : members) keys.insert(member.key);
        }
        return keys.contains(name);
    }

    void add(Value value) {
        if (!object) {
            items.push_back(std::move(value));
        } else if (!has(key)) {
            if (!keys.empty()) keys.insert(key);
            members.push_back({std::move(key), std::move(value)});
        }
    }

    Value close() { return object ? Value(std::move(members)) : Value(std::move(items)); }
};

class Parser final {
public:
    explicit Parser(std::string_view input) : input_(input) {}

    bool parse(Value& output, bool any_type) {
        if (input_.starts_with("\xEF\xBB\xBF")) position_ = 3U;
        skip_space();
        if (!at('[') && !at('{')) {
            if (!any_type) return fail("the document must be an array or an object");
            Value value;
            if (!scalar(value)) return false;
            skip_space();
            if (position_ != input_.size()) return fail("text follows the document");
            output = std::move(value);
            return true;
        }
        std::vector<Open> open;
        for (;;) {
            // Here a value, a member or the end of the innermost container is due.
            skip_space();
            if (!open.empty() && at(open.back().object ? '}' : ']')) {
                ++position_;
                Value value = open.back().close();
                open.pop_back();
                if (open.empty()) {
                    skip_space();
                    if (position_ != input_.size()) return fail("text follows the document");
                    output = std::move(value);
                    return true;
                }
                open.back().add(std::move(value));
                if (!separator(open.back())) return false;
                continue;
            }
            if (!open.empty() && open.back().object && !member_name(open.back().key)) return false;
            if (at('[') || at('{')) {
                if (open.size() == kMaximumNesting) return fail("too many nested values");
                open.emplace_back().object = at('{');
                ++position_;
                continue;
            }
            Value value;
            if (!scalar(value)) return false;
            open.back().add(std::move(value));
            if (!separator(open.back())) return false;
        }
    }

    [[nodiscard]] std::string error() const {
        return std::string(message_) + " at byte " + std::to_string(position_);
    }

private:
    bool fail(std::string_view message) {
        if (message_.empty()) message_ = message;
        return false;
    }

    [[nodiscard]] bool at(char character) const {
        return position_ < input_.size() && input_[position_] == character;
    }

    void skip_space() {
        while (at(' ') || at('\t') || at('\n') || at('\r')) ++position_;
    }

    /// Reads the comma after a value, or leaves the closing bracket in place.
    bool separator(const Open& container) {
        skip_space();
        if (at(',')) {
            ++position_;
            return true;
        }
        return at(container.object ? '}' : ']') || fail("expected a comma or a closing bracket");
    }

    bool member_name(std::string& key) {
        if (!at('"')) return fail("expected a member name");
        if (!string(key)) return false;
        skip_space();
        if (!at(':')) return fail("expected a colon");
        ++position_;
        skip_space();
        return true;
    }

    bool scalar(Value& output) {
        if (at('"')) {
            std::string text;
            if (!string(text)) return false;
            output = Value(std::move(text));
            return true;
        }
        if (literal("true")) output = Value(true);
        else if (literal("false")) output = Value(false);
        else if (literal("null")) output = Value(Value::Null{});
        else return number(output);
        return true;
    }

    bool literal(std::string_view word) {
        if (!input_.substr(position_).starts_with(word)) return false;
        position_ += word.size();
        return true;
    }

    bool digits() {
        const std::size_t start = position_;
        while (position_ < input_.size() && is_digit(input_[position_])) ++position_;
        return position_ > start || fail("expected a digit");
    }

    bool number(Value& output) {
        const std::size_t start = position_;
        const bool negative = at('-');
        if (negative) ++position_;
        const std::size_t first = position_;
        if (first >= input_.size() || !is_digit(input_[first])) return fail("expected a value");
        if (!digits()) return false;
        if (input_[first] == '0' && position_ > first + 1U) return fail("a number has a leading zero");
        const std::size_t integer_end = position_;
        if (at('.')) {
            ++position_;
            if (!digits()) return false;
        }
        if (at('e') || at('E')) {
            ++position_;
            if (at('+') || at('-')) ++position_;
            if (!digits()) return false;
        }
        Number parsed;
        if (position_ == integer_end) {
            const auto result = std::from_chars(
                input_.data() + first, input_.data() + integer_end, parsed.magnitude);
            constexpr std::uint64_t kNegativeLimit = std::uint64_t{1} << 63U;
            parsed.integral = result.ec == std::errc{} &&
                              (!negative || parsed.magnitude <= kNegativeLimit);
        }
        if (parsed.integral) {
            // An integer has no negative zero.
            parsed.negative = negative && parsed.magnitude != 0U;
            parsed.value = static_cast<double>(parsed.magnitude);
            if (parsed.negative) parsed.value = -parsed.value;
        } else {
            parsed.magnitude = 0U;
            parsed.value = read_double(std::string(input_.substr(start, position_ - start)));
            parsed.negative = std::signbit(parsed.value);
            if (!std::isfinite(parsed.value)) return fail("a number is out of range");
        }
        output = Value(parsed);
        return true;
    }

    bool hex_unit(std::uint32_t& output) {
        output = 0U;
        if (input_.size() - position_ < 4U) return fail("an escape is cut off");
        const char* begin = input_.data() + position_;
        const auto result = std::from_chars(begin, begin + 4, output, 16);
        if (result.ptr != begin + 4) return fail("an escape is not hexadecimal");
        position_ += 4U;
        return true;
    }

    bool escape(std::string& output) {
        ++position_;
        if (position_ >= input_.size()) return fail("a string is not closed");
        const char character = input_[position_++];
        switch (character) {
        case '"': case '\\': case '/': output.push_back(character); return true;
        case 'b': output.push_back('\b'); return true;
        case 'f': output.push_back('\f'); return true;
        case 'n': output.push_back('\n'); return true;
        case 'r': output.push_back('\r'); return true;
        case 't': output.push_back('\t'); return true;
        case 'u': break;
        default: return fail("unknown escape");
        }
        std::uint32_t code = 0U;
        if (!hex_unit(code)) return false;
        if (code >= 0xD800U && code <= 0xDFFFU) {
            std::uint32_t low = 0U;
            if (code >= 0xDC00U || !literal("\\u")) return fail("a surrogate has no partner");
            if (!hex_unit(low)) return false;
            if (low < 0xDC00U || low > 0xDFFFU) return fail("a surrogate has no partner");
            code = 0x10000U + ((code - 0xD800U) << 10U) + (low - 0xDC00U);
        }
        append_utf8(output, code);
        return true;
    }

    bool string(std::string& output) {
        output.clear();
        ++position_;
        while (position_ < input_.size()) {
            const char character = input_[position_];
            if (character == '"') {
                ++position_;
                return true;
            }
            if (character == '\\') {
                if (!escape(output)) return false;
                continue;
            }
            if (static_cast<unsigned char>(character) < 0x20U) {
                return fail("a string has an unescaped control character");
            }
            const std::size_t length = utf8_length(input_.substr(position_));
            if (length == 0U) return fail("a string is not valid UTF-8");
            output.append(input_.substr(position_, length));
            position_ += length;
        }
        return fail("a string is not closed");
    }

    std::string_view input_;
    std::size_t position_ = 0U;
    std::string_view message_;
};

// The order of ASCII characters in the Unicode collation root: white space,
// punctuation and symbols, digits, then letters without regard to case.
constexpr std::string_view kSymbolOrder = "\t\n\v\f\r _-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$";

/// The primary weight of a byte. Other control characters weigh nothing, and text
/// outside ASCII follows it in code point order, which UTF-8 bytes keep.
int primary_weight(unsigned char character) {
    if (character >= 0x80U) return 0x100 + character;
    if (character >= 'A' && character <= 'Z') character = static_cast<unsigned char>(character + 32);
    if (is_digit(static_cast<char>(character)) || (character >= 'a' && character <= 'z')) {
        return 0x40 + character;
    }
    const std::size_t index = kSymbolOrder.find(static_cast<char>(character));
    return index == std::string_view::npos ? 0 : 1 + static_cast<int>(index);
}

/// Whether `left` sorts before `right`. The first difference in case or in the
/// number of leading zeros counts only when nothing else differs.
bool key_less(std::string_view left, std::string_view right) {
    std::size_t l = 0U;
    std::size_t r = 0U;
    int tie = 0;
    for (;;) {
        while (l < left.size() && primary_weight(static_cast<unsigned char>(left[l])) == 0) ++l;
        while (r < right.size() && primary_weight(static_cast<unsigned char>(right[r])) == 0) ++r;
        if (l == left.size() || r == right.size()) {
            if (l != left.size() || r != right.size()) return l == left.size();
            return tie != 0 ? tie < 0 : left < right;
        }
        if (is_digit(left[l]) && is_digit(right[r])) {
            const auto skip_zeros = [](std::string_view text, std::size_t& index) {
                const std::size_t start = index;
                while (index < text.size() && text[index] == '0') ++index;
                return static_cast<int>(index - start);
            };
            const auto digits = [](std::string_view text, std::size_t& index) {
                const std::size_t start = index;
                while (index < text.size() && is_digit(text[index])) ++index;
                return text.substr(start, index - start);
            };
            const int zeros = skip_zeros(left, l) - skip_zeros(right, r);
            const std::string_view a = digits(left, l);
            const std::string_view b = digits(right, r);
            if (a.size() != b.size()) return a.size() < b.size();
            if (a != b) return a < b;
            if (tie == 0) tie = zeros;
            continue;
        }
        const int a = primary_weight(static_cast<unsigned char>(left[l]));
        const int b = primary_weight(static_cast<unsigned char>(right[r]));
        if (a != b) return a < b;
        // Lowercase comes first, and its letters have the higher codes.
        if (tie == 0) tie = right[r] - left[l];
        ++l;
        ++r;
    }
}

void write_string(std::string_view text, std::string& output) {
    constexpr std::string_view kHex = "0123456789abcdef";
    output.push_back('"');
    for (const char character : text) {
        switch (character) {
        case '"': output += "\\\""; break;
        case '\\': output += "\\\\"; break;
        case '/': output += "\\/"; break;
        case '\b': output += "\\b"; break;
        case '\f': output += "\\f"; break;
        case '\n': output += "\\n"; break;
        case '\r': output += "\\r"; break;
        case '\t': output += "\\t"; break;
        default:
            if (static_cast<unsigned char>(character) < 0x20U) {
                output += "\\u00";
                output.push_back(kHex[static_cast<unsigned char>(character) >> 4U]);
                output.push_back(kHex[static_cast<unsigned char>(character) & 0xFU]);
            } else {
                output.push_back(character);
            }
        }
    }
    output.push_back('"');
}

void write_number(const Number& number, std::string& output) {
    if (number.integral) {
        if (number.negative) output.push_back('-');
        output += std::to_string(number.magnitude);
        return;
    }
    std::array<char, 40> buffer{};
    const auto result = std::to_chars(buffer.data(), buffer.data() + buffer.size(), number.value,
                                      std::chars_format::general, 17);
    output.append(buffer.data(), result.ptr);
}

void write(const Value& value, std::string& output) {
    if (value.is_object()) {
        std::vector<const Member*> members;
        members.reserve(value.object().size());
        for (const auto& member : value.object()) members.push_back(&member);
        std::sort(members.begin(), members.end(), [](const Member* left, const Member* right) {
            return key_less(left->key, right->key);
        });
        output.push_back('{');
        for (const Member* member : members) {
            if (member != members.front()) output.push_back(',');
            write_string(member->key, output);
            output.push_back(':');
            write(member->value, output);
        }
        output.push_back('}');
    } else if (value.is_array()) {
        output.push_back('[');
        bool first = true;
        for (const auto& item : value.array()) {
            if (!first) output.push_back(',');
            first = false;
            write(item, output);
        }
        output.push_back(']');
    } else if (value.is_string()) {
        write_string(value.string(), output);
    } else if (const Number* number = value.number_parts()) {
        write_number(*number, output);
    } else {
        output += value.is_bool() ? (value.boolean() ? "true" : "false") : "null";
    }
}

template <typename Type, typename Storage>
const Type& stored_or_empty(const Storage& storage) {
    static const Type empty{};
    const Type* stored = std::get_if<Type>(&storage);
    return stored != nullptr ? *stored : empty;
}

bool read(std::string_view input, Value& output, bool any_type, std::string* error) {
    if (error != nullptr) error->clear();
    Parser parser(input);
    if (parser.parse(output, any_type)) return true;
    if (error != nullptr) *error = parser.error();
    return false;
}

}  // namespace

bool Value::boolean() const { return stored_or_empty<bool>(storage_); }
double Value::number() const { return stored_or_empty<Number>(storage_).value; }
const std::string& Value::string() const { return stored_or_empty<std::string>(storage_); }
const Array& Value::array() const { return stored_or_empty<Array>(storage_); }
const Object& Value::object() const { return stored_or_empty<Object>(storage_); }

const Value& Value::operator[](std::string_view key) const {
    static const Value missing;
    for (const auto& member : object()) {
        if (member.key == key) return member.value;
    }
    return missing;
}

bool equals(const Value& value, std::string_view text) {
    return value.is_string() && value.string() == text;
}

bool bool_value(const Value& value) {
    if (value.is_bool()) return value.boolean();
    if (value.is_number()) return value.number() != 0.0;
    std::string_view text = value.string();
    text.remove_prefix(std::min(text.find_first_not_of(" \t\n\r"), text.size()));
    if (!text.empty() && (text.front() == '+' || text.front() == '-')) text.remove_prefix(1);
    text.remove_prefix(std::min(text.find_first_not_of('0'), text.size()));
    return !text.empty() && std::string_view("123456789YyTt").find(text.front()) !=
                                std::string_view::npos;
}

std::optional<double> number_or_bool(const Value& value) {
    if (value.is_number()) return value.number();
    if (value.is_bool()) return value.boolean() ? 1.0 : 0.0;
    return std::nullopt;
}

std::size_t utf16_length(std::string_view text) {
    std::size_t length = 0;
    for (const char character : text) {
        const auto byte = static_cast<unsigned char>(character);
        if ((byte & 0xC0U) != 0x80U) length += byte >= 0xF0U ? 2U : 1U;
    }
    return length;
}

std::vector<std::string_view> sorted_keys(const Value& object) {
    std::vector<std::string_view> keys;
    keys.reserve(object.object().size());
    for (const auto& member : object.object()) keys.push_back(member.key);
    std::sort(keys.begin(), keys.end());
    return keys;
}

std::optional<std::uint32_t> hex_number(std::string_view text) {
    constexpr std::string_view kSpace = " \t\n\v\f\r";
    text.remove_prefix(std::min(text.find_first_not_of(kSpace), text.size()));
    if (const auto last = text.find_last_not_of(kSpace); last != std::string_view::npos) {
        text = text.substr(0, last + 1U);
    }
    if (text.starts_with("0x") || text.starts_with("0X")) text.remove_prefix(2);
    std::uint32_t number = 0;
    const auto result = std::from_chars(text.data(), text.data() + text.size(), number, 16);
    if (text.empty() || result.ec != std::errc{} || result.ptr != text.data() + text.size()) {
        return std::nullopt;
    }
    return number;
}

bool valid_utf8(std::string_view text) {
    while (!text.empty()) {
        const std::size_t length = utf8_length(text);
        if (length == 0U) return false;
        text.remove_prefix(length);
    }
    return true;
}

bool parse(std::string_view input, Value& output, std::string* error) {
    return read(input, output, false, error);
}

bool parse_any(std::string_view input, Value& output, std::string* error) {
    return read(input, output, true, error);
}

std::string write_sorted(const Value& value) {
    std::string output;
    write(value, output);
    return output;
}

}  // namespace vellum::authoring::application_json
