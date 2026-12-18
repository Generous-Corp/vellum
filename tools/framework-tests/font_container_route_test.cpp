// Parser spies exercise the production routing policy without a platform parser.
#include "framework_test.hpp"
#include <vellum/view/font_container.hpp>
#include <array>

#if defined(__ANDROID__)
#include <vellum/canvas/bundled_fonts.hpp>
#include <vellum/canvas/font_resolver.hpp>
#include "include/core/SkFontMgr.h"
#include "include/core/SkFontStyle.h"
#include "include/core/SkString.h"
#endif

namespace {
bool decoder_available = true;
bool decoder_accepts = false;
int decoder_calls = 0;
int parser_calls = 0;
bool spy_decoder_available() noexcept { return decoder_available; }
bool spy_decode_woff2(const std::uint8_t*, std::size_t, const std::string&) {
    ++decoder_calls;
    return decoder_accepts;
}
bool spy_validate(const std::uint8_t*, std::size_t) { return true; }
bool spy_register_raw(const std::uint8_t*, std::size_t, const std::string&) {
    ++parser_calls;
    return true;
}
}

FRAMEWORK_TEST(decoder_rejection_never_falls_through_to_platform_parser) {
    const vellum::view::detail::FontContainerParsers parsers{
        spy_decoder_available, spy_decode_woff2, spy_validate, spy_register_raw};
    const auto register_container = [&](const auto& bytes, const std::string& family) {
        return vellum::view::detail::register_font_container_with(
            bytes.data(), bytes.size(), family, parsers);
    };
    std::array<std::uint8_t, 48> bytes{};
    bytes[0] = 'w'; bytes[1] = 'O'; bytes[2] = 'F'; bytes[3] = '2';
    bytes[18] = 0x10; // Declares 4096 bytes, inside the raw fallback bound.
    decoder_available = true;
    decoder_accepts = false;
    decoder_calls = parser_calls = 0;
    CHECK(!register_container(bytes, "rejected"));
    CHECK(decoder_calls == 1);
    CHECK(parser_calls == 0);

    decoder_accepts = true;
    CHECK(register_container(bytes, "decoded"));
    CHECK(decoder_calls == 2);
    CHECK(parser_calls == 0);

    // Without a decoder, compressed WOFF2 cannot reach the sfnt-only registrar.
    decoder_available = false;
    CHECK(!register_container(bytes, "no-decoder"));
    CHECK(parser_calls == 0);
    bytes[16] = 0x7f;
    CHECK(!register_container(bytes, "oversized"));
    CHECK(parser_calls == 0);
}

#if defined(__ANDROID__)
FRAMEWORK_TEST(android_system_alias_preserves_family_and_locale_fallback) {
    auto manager = vellum::canvas::platform_font_manager();
    if (!manager) {
        CHECK(manager);
        return;
    }
    auto raw = manager->matchFamilyStyle("sans-serif", SkFontStyle::Normal());
    if (!raw) {
        CHECK(raw);
        return;
    }

    SkString reported;
    raw->getFamilyName(&reported);
    // This is the real alias mismatch that enables the M161 behavior. If a
    // platform stops exposing it, the test must be revisited with new evidence.
    CHECK(std::string(reported.c_str()) != "sans-serif");

    const auto wrapped = vellum::canvas::wrap_android_system_typeface(
        sk_ref_sp(raw.get()), "sans-serif");
    if (!wrapped) {
        CHECK(wrapped);
        return;
    }
    wrapped->getFamilyName(&reported);
    CHECK(std::string(reported.c_str()) == "sans-serif");
    CHECK(wrapped->unicharToGlyph('A') == raw->unicharToGlyph('A'));

    vellum::canvas::FontOptions options;
    options.family_stack = {"sans-serif"};
    const auto resolved = vellum::canvas::FontResolver::instance().resolve_family_list(options);
    CHECK(resolved.has_typeface());
    CHECK(resolved.actual_family == "sans-serif");
    CHECK(resolved.typeface->unicharToGlyph('A') == raw->unicharToGlyph('A'));

    options.family_stack = {"__vellum_unknown_android_family__"};
    const auto negative = vellum::canvas::FontResolver::instance().resolve_family_list(options);
    CHECK(negative.actual_family != "__vellum_unknown_android_family__");

    const char* locale[] = {"ja"};
    auto locale_face = manager->matchFamilyStyleCharacter(
        "sans-serif", SkFontStyle::Normal(), locale, 1, 0x3042);
    if (!locale_face) {
        CHECK(locale_face);
        return;
    }
    CHECK(locale_face->unicharToGlyph(0x3042) != 0);
}
#endif

int main() { return framework_test::run_all(); }
