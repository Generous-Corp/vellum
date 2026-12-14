#include "framework_test.hpp"

#include <vellum/view/design_import.hpp>
#include <vellum/view/design_ir.hpp>
#include <vellum/view/design_ir_io.hpp>

#include <clocale>
#include <string>

using namespace vellum::view;

namespace {

// Sets LC_NUMERIC for the scope. `ok` is false when the locale is not
// installed, in which case nothing changed.
class NumericLocale {
  public:
    explicit NumericLocale(const char* name) {
        const char* previous = std::setlocale(LC_NUMERIC, nullptr);
        previous_ = previous ? previous : "C";
        ok_ = std::setlocale(LC_NUMERIC, name) != nullptr;
    }
    ~NumericLocale() { std::setlocale(LC_NUMERIC, previous_.c_str()); }
    bool ok() const { return ok_; }

  private:
    std::string previous_;
    bool ok_ = false;
};

struct Parsed {
    float border_width = 0.0f;
    IRBoxShadow shadow;
};

Parsed import_css() {
    IRNode node;
    node.style.border = "3.5px solid #ffffff";
    normalize_border_shorthand(node);
    Parsed parsed;
    parsed.border_width = node.style.border_width.value_or(-1.0f);
    const auto shadows = parse_css_box_shadow("0.5px 1.5px 3.5px 0.25px rgba(0,0,0,0.5)");
    if (!shadows.empty()) parsed.shadow = shadows.front();
    return parsed;
}

} // namespace

// A decimal-comma locale in the host process must not change what a design's
// CSS lengths mean: "3.5px" stays 3.5, not 3.
FRAMEWORK_TEST(css_lengths_parse_the_same_under_a_decimal_comma_locale) {
    const Parsed in_c = import_css();
    CHECK(in_c.border_width == 3.5f);
    CHECK(in_c.shadow.blur == 3.5f);

    NumericLocale german("de_DE.UTF-8");
    if (!german.ok()) {
        framework_test::skip_case("de_DE.UTF-8 is not installed");
        return;
    }
    const Parsed in_german = import_css();
    CHECK(in_german.border_width == in_c.border_width);
    CHECK(in_german.shadow.offset_x == in_c.shadow.offset_x);
    CHECK(in_german.shadow.offset_y == in_c.shadow.offset_y);
    CHECK(in_german.shadow.blur == in_c.shadow.blur);
    CHECK(in_german.shadow.spread == in_c.shadow.spread);
}

int main() { return framework_test::run_all(); }
