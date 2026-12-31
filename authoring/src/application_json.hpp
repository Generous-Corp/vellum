#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <string_view>
#include <utility>
#include <variant>
#include <vector>

/// The JSON reader and writer of the authoring bridge. They have no platform
/// dependency, so every application host reads the same documents.
namespace vellum::authoring::application_json {

/// A JSON number. An integer that fits 64 bits keeps its exact digits, so the
/// writer returns it unchanged.
struct Number final {
    double value = 0.0;
    std::uint64_t magnitude = 0;
    bool integral = false;
    bool negative = false;
};

class Value;
struct Member;
using Array = std::vector<Value>;
/// Members in document order. Keys are unique.
using Object = std::vector<Member>;

/// One JSON value, or the absence of one: looking up a key an object does not
/// have returns a value for which `present` is false, which differs from an
/// explicit null. Reading a value as a type it does not have returns that
/// type's empty value.
class Value final {
public:
    struct Missing final {};
    struct Null final {};

    Value();
    explicit Value(Null value);
    explicit Value(bool value);
    explicit Value(Number value);
    explicit Value(std::string value);
    explicit Value(Array value);
    explicit Value(Object value);

    [[nodiscard]] bool present() const;
    [[nodiscard]] bool is_null() const;
    /// A boolean is not a number, and a number is not a boolean.
    [[nodiscard]] bool is_bool() const;
    [[nodiscard]] bool is_number() const;
    [[nodiscard]] bool is_string() const;
    [[nodiscard]] bool is_array() const;
    [[nodiscard]] bool is_object() const;

    [[nodiscard]] bool boolean() const;
    [[nodiscard]] double number() const;
    /// The full number, or null when this is not a number.
    [[nodiscard]] const Number* number_parts() const;
    [[nodiscard]] const std::string& string() const;
    [[nodiscard]] const Array& array() const;
    [[nodiscard]] const Object& object() const;

    /// The member named `key`, or a missing value.
    [[nodiscard]] const Value& operator[](std::string_view key) const;

private:
    std::variant<Missing, Null, bool, Number, std::string, Array, Object> storage_;
};

struct Member final {
    std::string key;
    Value value;
};

// Value is complete only here, because an object's members hold values.
inline Value::Value() = default;
inline Value::Value(Null value) : storage_(value) {}
inline Value::Value(bool value) : storage_(value) {}
inline Value::Value(Number value) : storage_(value) {}
inline Value::Value(std::string value) : storage_(std::move(value)) {}
inline Value::Value(Array value) : storage_(std::move(value)) {}
inline Value::Value(Object value) : storage_(std::move(value)) {}

inline bool Value::present() const { return !std::holds_alternative<Missing>(storage_); }
inline bool Value::is_null() const { return std::holds_alternative<Null>(storage_); }
inline bool Value::is_bool() const { return std::holds_alternative<bool>(storage_); }
inline bool Value::is_number() const { return std::holds_alternative<Number>(storage_); }
inline bool Value::is_string() const { return std::holds_alternative<std::string>(storage_); }
inline bool Value::is_array() const { return std::holds_alternative<Array>(storage_); }
inline bool Value::is_object() const { return std::holds_alternative<Object>(storage_); }
inline const Number* Value::number_parts() const { return std::get_if<Number>(&storage_); }

/// How many arrays and objects may be open at once.
inline constexpr std::size_t kMaximumNesting = 513U;

/// Reads one UTF-8 document whose outermost value is an array or an object.
/// Numbers do not depend on the process locale. It accepts what Foundation's
/// JSON reader accepts, including a leading byte order mark, one trailing comma
/// and a repeated key, whose first value stands. It differs in these ways:
/// - it refuses UTF-16 and UTF-32 input;
/// - it rounds every number to the nearest double and refuses only those too
///   large for one, where Foundation is a last digit off for some long numbers,
///   refuses some spellings of tiny ones and reads -1e999 as an infinity;
/// - it keeps a U+FEFF that starts a string.
/// On failure `output` is unchanged and `error` says what and at which byte.
[[nodiscard]] bool parse(std::string_view input, Value& output, std::string* error = nullptr);

/// Writes `value` without spaces, with the members of each object sorted: by
/// letters without regard to case, digits by the number they spell, then
/// lowercase before uppercase. Numbers that are not integers have 17
/// significant digits, so reading them back returns the same double. This is
/// the output of Foundation's sorted writer, with two exceptions: keys with
/// characters outside ASCII sort after the others, in code point order, and an
/// integer outside 64 bits is written like any other double.
[[nodiscard]] std::string write_sorted(const Value& value);

}  // namespace vellum::authoring::application_json
