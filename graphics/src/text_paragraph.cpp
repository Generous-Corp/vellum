#include "text_paragraph.hpp"

#include "utf8_text.hpp"

#include "include/core/SkFontMgr.h"
#include "include/core/SkFontStyle.h"
#include "include/core/SkPaint.h"
#include "include/core/SkString.h"
#include "include/core/SkTypeface.h"
#if defined(__APPLE__)
#include "include/ports/SkFontMgr_mac_ct.h"
#elif defined(_WIN32)
#include "include/ports/SkTypeface_win.h"
#elif defined(__ANDROID__)
#include "include/ports/SkFontMgr_android.h"
#include "include/ports/SkFontScanner_FreeType.h"
#elif defined(__linux__)
#include "include/ports/SkFontMgr_fontconfig.h"
#include "include/ports/SkFontScanner_FreeType.h"
#endif
#include "modules/skparagraph/include/FontCollection.h"
#include "modules/skparagraph/include/ParagraphBuilder.h"
#include "modules/skparagraph/include/ParagraphStyle.h"
#include "modules/skparagraph/include/TextStyle.h"
#include "modules/skparagraph/include/TypefaceFontProvider.h"
#include "modules/skunicode/include/SkUnicode_icu.h"

#if !defined(_WIN32)
#include <dlfcn.h>
#else
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#endif

#include <algorithm>
#include <array>
#include <cmath>
#include <cctype>
#include <cstddef>
#include <filesystem>
#include <mutex>
#include <string>
#include <unordered_map>
#include <utility>

namespace vellum::graphics::detail {
namespace {

void set_error(std::string* destination, std::string message) {
    if (destination != nullptr) *destination = std::move(message);
}

std::filesystem::path font_directory(std::string_view requested) {
    if (!requested.empty()) return std::filesystem::path(requested);
#if !defined(_WIN32)
    Dl_info info{};
    if (dladdr(reinterpret_cast<const void*>(&font_directory), &info) != 0 &&
        info.dli_fname != nullptr) {
        const auto library_directory = std::filesystem::path(info.dli_fname).parent_path();
        const auto bundled = library_directory.parent_path() /
            "Resources" / "vellum" / "fonts";
        if (std::filesystem::is_directory(bundled)) return bundled;
        const auto installed = library_directory /
            VELLUM_DATADIR_FROM_LIBDIR / "vellum" / "fonts";
        if (std::filesystem::is_directory(installed)) return installed;
        const auto build_tree = library_directory /
            VELLUM_BUILD_DATADIR_FROM_PROVIDER_DIR / "vellum" / "fonts";
        if (std::filesystem::is_directory(build_tree)) return build_tree;
    }
#else
    // Windows has no dladdr and tests run from any working directory, so the
    // fonts are found from the running image: beside it, or in a `share`
    // directory of one of its parents (the build tree and the install layout).
    HMODULE module = nullptr;
    if (GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                               GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                           reinterpret_cast<LPCWSTR>(&font_directory), &module) != 0) {
        std::wstring image(MAX_PATH, L'\0');
        for (;;) {
            const DWORD length = GetModuleFileNameW(module, image.data(),
                                                    static_cast<DWORD>(image.size()));
            if (length == 0) {
                image.clear();
                break;
            }
            if (length < image.size()) {
                image.resize(length);
                break;
            }
            image.resize(image.size() * 2U);
        }
        if (!image.empty()) {
            auto directory = std::filesystem::path(image).parent_path();
            for (int depth = 0; depth < 5 && !directory.empty(); ++depth) {
                const auto fonts = directory / "share" / "vellum" / "fonts";
                if (std::filesystem::is_directory(fonts)) return fonts;
                directory = directory.parent_path();
            }
        }
    }
    const auto installed = std::filesystem::current_path() /
        VELLUM_DATADIR_FROM_LIBDIR / "vellum" / "fonts";
    if (std::filesystem::is_directory(installed)) return installed;
#endif
    return {};
}

SkFontStyle font_style(const ParagraphRunStyle& style) {
    return {std::clamp(style.font_weight, 100, 900),
            SkFontStyle::kNormal_Width,
            style.italic ? SkFontStyle::kItalic_Slant : SkFontStyle::kUpright_Slant};
}

struct PackagedFontSet {
    sk_sp<skia::textlayout::FontCollection> collection;
    sk_sp<skia::textlayout::TypefaceFontProvider> provider;
    sk_sp<SkFontMgr> platform;
    std::vector<sk_sp<SkTypeface>> typefaces;
    /// The family name of each of `typefaces`.
    std::vector<SkString> families;
    std::vector<SkString> local_families;
    /// The code points each run text was found to miss, by policy, family and
    /// text, so an unchanged text is not scanned again every frame.
    std::unordered_map<std::string, std::vector<std::uint32_t>> missing;
    std::size_t missing_bytes = 0;
};

bool is_nonrendering_code_point(std::uint32_t code_point) {
    return code_point <= 0x1FU || (code_point >= 0x7FU && code_point <= 0x9FU) ||
        (code_point >= 0x200BU && code_point <= 0x200FU) || code_point == 0x2060U ||
        (code_point >= 0x202AU && code_point <= 0x202EU) ||
        (code_point >= 0x2066U && code_point <= 0x2069U) ||
        (code_point >= 0xFE00U && code_point <= 0xFE0FU) ||
        (code_point >= 0xE0100U && code_point <= 0xE01EFU);
}

bool has_packaged_glyph(
    std::uint32_t code_point,
    const std::vector<sk_sp<SkTypeface>>& typefaces) {
    if (is_nonrendering_code_point(code_point)) return true;
    return std::any_of(typefaces.begin(), typefaces.end(), [code_point](const auto& face) {
        return face->unicharToGlyph(static_cast<SkUnichar>(code_point)) != 0U;
    });
}

std::mutex& text_mutex() {
    static std::mutex mutex;
    return mutex;
}

// The segmenter every paragraph is shaped with. The caller holds `text_mutex`.
const sk_sp<SkUnicode>& text_unicode() {
    static const sk_sp<SkUnicode> unicode = SkUnicodes::ICU::Make();
    return unicode;
}

// The packaged faces in `directory`, loaded once per directory. The caller
// holds `text_mutex`.
PackagedFontSet* packaged_fonts(const std::filesystem::path& directory,
                                std::string* error) {
    static const sk_sp<SkFontMgr> manager = [] {
#if defined(__APPLE__)
        return SkFontMgr_New_CoreText(nullptr);
#elif defined(_WIN32)
        return SkFontMgr_New_DirectWrite();
#elif defined(__ANDROID__)
        return SkFontMgr_New_Android(nullptr, SkFontScanner_Make_FreeType());
#elif defined(__linux__)
        return SkFontMgr_New_FontConfig(nullptr, SkFontScanner_Make_FreeType());
#else
        return sk_sp<SkFontMgr>{};
#endif
    }();
    static std::unordered_map<std::string, PackagedFontSet> font_cache;
    if (!manager || directory.empty() || !std::filesystem::is_directory(directory)) {
        set_error(error, "Vellum packaged font directory is unavailable: " + directory.string());
        return nullptr;
    }
    const auto cache_key = directory.lexically_normal().string();
    auto cached = font_cache.find(cache_key);
    if (cached == font_cache.end()) {
        PackagedFontSet loaded;
        auto provider = sk_make_sp<skia::textlayout::TypefaceFontProvider>();
        constexpr std::array<std::string_view, 8> packaged_fonts{
            "Inter-Regular.ttf", "JetBrainsMono-Regular.ttf", "Jost-Regular.ttf", "Jost-Medium.ttf",
            "Jost-SemiBold.ttf", "Jost-Bold.ttf", "NotoSansJP[wght].ttf",
            "NotoSansArabic[wdth,wght].ttf",
        };
        for (const auto filename : packaged_fonts) {
            const auto path = directory / filename;
            auto typeface = manager->makeFromFile(path.string().c_str());
            if (!typeface) {
                set_error(error, "Vellum packaged font is unavailable: " + path.string());
                return nullptr;
            }
            SkString family;
            typeface->getFamilyName(&family);
            loaded.families.push_back(std::move(family));
            loaded.typefaces.push_back(typeface);
            provider->registerTypeface(typeface);

            // SkParagraph matches a provider's faces by SkFontStyle and does
            // not instance a variable face's wght axis itself. Register the
            // common CSS weight steps as clones so direct and fallback runs
            // select the requested design position. The axis range belongs to
            // each face, so out-of-range requests are clamped to its endpoint.
            const int axis_count = typeface->getVariationDesignParameters(
                SkSpan<SkFontParameters::Variation::Axis>{});
            if (axis_count <= 0) continue;
            std::vector<SkFontParameters::Variation::Axis> axes(
                static_cast<std::size_t>(axis_count));
            if (typeface->getVariationDesignParameters(SkSpan(axes)) != axis_count) continue;
            constexpr SkFourByteTag kWght = SkSetFourByteTag('w', 'g', 'h', 't');
            const auto axis = std::find_if(axes.begin(), axes.end(),
                                           [](const auto& candidate) {
                                               return candidate.tag == kWght;
                                           });
            if (axis == axes.end()) continue;
            float last = -1.0F;
            for (const float requested : {100.0F, 200.0F, 300.0F, 400.0F, 500.0F,
                                          600.0F, 700.0F, 800.0F, 900.0F}) {
                const float weight = std::clamp(requested, axis->min, axis->max);
                if (weight == last) continue;
                last = weight;
                const SkFontArguments::VariationPosition::Coordinate coordinate{kWght, weight};
                SkFontArguments arguments;
                arguments.setVariationDesignPosition({&coordinate, 1});
                if (auto clone = typeface->makeClone(arguments)) {
                    provider->registerTypeface(std::move(clone));
                }
            }
        }
        if (!has_packaged_glyph(static_cast<std::uint32_t>('?'), loaded.typefaces)) {
            set_error(error, "Vellum packaged fonts have no unsupported-text placeholder");
            return nullptr;
        }
        loaded.collection = sk_make_sp<skia::textlayout::FontCollection>();
        loaded.collection->setAssetFontManager(provider);
        loaded.provider = provider;
        loaded.platform = manager;
        loaded.collection->setDefaultFontManager(provider, std::vector<SkString>{
            SkString("Inter"), SkString("Noto Sans JP"), SkString("Noto Sans Arabic")});
        loaded.collection->disableFontFallback();
        cached = font_cache.emplace(cache_key, std::move(loaded)).first;
    }
    return &cached->second;
}

// The families a run is shaped with, in the order the shaper tries them for
// each character: its own, then the packaged fallbacks.
std::vector<SkString> run_families(std::string_view font_family) {
    std::vector<SkString> families;
    std::string name;
    char quote = 0;
    bool escaped = false;
    const auto append = [&] {
        const auto first = name.find_first_not_of(" \t\n\r\f");
        if (first != std::string::npos) {
            const auto last = name.find_last_not_of(" \t\n\r\f");
            std::string family = name.substr(first, last - first + 1U);
            std::string lower = family;
            std::transform(lower.begin(), lower.end(), lower.begin(), [](unsigned char character) {
                return static_cast<char>(std::tolower(character));
            });
            if (lower == "monospace" || lower == "ui-monospace" || lower == "jetbrains mono") {
                family = "JetBrains Mono";
            } else if (lower == "sans-serif" || lower == "system-ui" || lower == "inter") {
                family = "Inter";
            }
            families.emplace_back(family.c_str());
        }
        name.clear();
    };
    for (const char character : font_family) {
        if (escaped) {
            name += character;
            escaped = false;
        } else if (character == '\\') {
            escaped = true;
        } else if (quote != 0) {
            if (character == quote) quote = 0;
            else name += character;
        } else if (character == '\'' || character == '"') {
            quote = character;
        } else if (character == ',') {
            append();
        } else {
            name += character;
        }
    }
    append();
    if (families.empty()) families.emplace_back("Inter");
    families.emplace_back("Noto Sans Arabic");
    families.emplace_back("Noto Sans JP");
    families.emplace_back("Inter");
    return families;
}

// SkParagraph applies the asset families first. Register exact local CSS
// families in that same provider so a packaged fallback cannot outrank them.
void register_local_families(const std::vector<SkString>& families, PackagedFontSet& fonts) {
    const auto same_family = [](const SkString& a, const SkString& b) {
        return std::equal(a.c_str(), a.c_str() + a.size(), b.c_str(), b.c_str() + b.size(),
            [](unsigned char x, unsigned char y) { return std::tolower(x) == std::tolower(y); });
    };
    bool added = false;
    for (const auto& family : families) {
        const auto named = [&](const SkString& known) { return same_family(family, known); };
        if (std::any_of(fonts.families.begin(), fonts.families.end(), named) ||
            std::any_of(fonts.local_families.begin(), fonts.local_families.end(), named))
            continue;
        auto styles = fonts.platform->matchFamily(family.c_str());
        if (!styles) continue;
        bool registered = false;
        for (int index = 0; index < styles->count(); ++index) {
            auto face = styles->createTypeface(index);
            if (!face) continue;
            SkString actual;
            face->getFamilyName(&actual);
            if (!same_family(family, actual)) continue;
            fonts.provider->registerTypeface(std::move(face), family);
            registered = true;
        }
        if (registered) {
            fonts.local_families.push_back(family);
            added = true;
        }
    }
    if (added) fonts.collection->clearCaches();
}

// Whether a face of one of `families` has a glyph for `code_point`.
bool families_cover(std::uint32_t code_point, const std::vector<SkString>& families,
                    const PackagedFontSet& fonts) {
    if (is_nonrendering_code_point(code_point)) return true;
    for (std::size_t index = 0; index < fonts.typefaces.size(); ++index) {
        const bool listed = std::any_of(families.begin(), families.end(),
            [&](const SkString& family) { return family.equals(fonts.families[index]); });
        if (listed &&
            fonts.typefaces[index]->unicharToGlyph(static_cast<SkUnichar>(code_point)) != 0U) {
            return true;
        }
    }
    return false;
}

// The code points of `query` that `shape_paragraph` cannot draw under
// `policy`, remembered per text in `fonts`. The caller holds `text_mutex`.
void collect_missing_glyphs(const GlyphQuery& query, MissingGlyphs policy,
                            PackagedFontSet& fonts, std::vector<std::uint32_t>& missing) {
    const auto text = query.text;
    if (std::all_of(text.begin(), text.end(),
                    [](char byte) { return static_cast<unsigned char>(byte) < 0x80U; })) {
        return;
    }
    const bool box = policy == MissingGlyphs::notdef_box;
    const auto family = query.font_family;
    std::string key = (box ? "b" : "q") + std::to_string(family.size()) + ":";
    key += family;
    key += text;
    if (const auto found = fonts.missing.find(key); found != fonts.missing.end()) {
        missing.insert(missing.end(), found->second.begin(), found->second.end());
        return;
    }
    const auto families = run_families(family);
    register_local_families(families, fonts);
    const auto named_faces = fonts.collection->findTypefaces(families, SkFontStyle::Normal());
    const auto& unicode = text_unicode();
    std::vector<std::uint32_t> found;
    for (std::size_t offset = 0U; offset < text.size();) {
        const auto decoded = decode_utf8(text, offset);
        offset = decoded.end;
        if (!decoded.valid) continue;
        const bool covered = box
            ? families_cover(decoded.code_point, families, fonts) ||
                  (unicode && unicode->isDefaultIgnorable(static_cast<SkUnichar>(decoded.code_point)))
            : has_packaged_glyph(decoded.code_point, fonts.typefaces);
        if (!covered && !has_packaged_glyph(decoded.code_point, named_faces))
            found.push_back(decoded.code_point);
    }
    constexpr std::size_t kMissingBudget = 8U * 1024U * 1024U;
    const std::size_t bytes = key.size() + found.size() * sizeof(std::uint32_t) + 64U;
    if (fonts.missing_bytes + bytes > kMissingBudget) {
        fonts.missing.clear();
        fonts.missing_bytes = 0;
    }
    missing.insert(missing.end(), found.begin(), found.end());
    fonts.missing.emplace(std::move(key), std::move(found));
    fonts.missing_bytes += bytes;
}

skia::textlayout::TextAlign skia_text_align(ParagraphAlign align) {
    switch (align) {
    case ParagraphAlign::start: return skia::textlayout::TextAlign::kStart;
    case ParagraphAlign::center: return skia::textlayout::TextAlign::kCenter;
    case ParagraphAlign::end: return skia::textlayout::TextAlign::kEnd;
    case ParagraphAlign::justify: return skia::textlayout::TextAlign::kJustify;
    }
    return skia::textlayout::TextAlign::kStart;
}

}  // namespace

bool shape_paragraph(const ParagraphRequest& request, ShapedParagraph& shaped,
                     std::string* error) {
    const std::scoped_lock lock(text_mutex());
    const auto& unicode = text_unicode();
    if (!unicode) {
        set_error(error, "Vellum could not create the ICU text segmenter");
        return false;
    }
    auto* fonts = packaged_fonts(font_directory(request.font_directory), error);
    if (fonts == nullptr) return false;

    for (const auto& run : request.runs)
        register_local_families(run_families(run.style.font_family), *fonts);
    const auto& wrap = request.wrap;
    skia::textlayout::ParagraphStyle paragraph_style;
    if (wrap) {
        paragraph_style.setTextAlign(skia_text_align(wrap->align));
        if (wrap->max_lines > 0U) paragraph_style.setMaxLines(wrap->max_lines);
        if (wrap->ellipsis) paragraph_style.setEllipsis(SkString("\xE2\x80\xA6"));
    } else {
        paragraph_style.setMaxLines(1U);
        paragraph_style.setTextAlign(skia::textlayout::TextAlign::kLeft);
    }
    auto builder = skia::textlayout::ParagraphBuilder::make(
        paragraph_style, fonts->collection, unicode);
    if (!builder) {
        set_error(error, "Vellum could not create the attributed-text paragraph builder");
        return false;
    }

    const bool box = request.missing_glyphs == MissingGlyphs::notdef_box;
    for (const auto& requested : request.runs) {
        if (requested.text.empty()) continue;
        skia::textlayout::TextStyle style;
        const auto families = run_families(requested.style.font_family);
        const auto face_style = font_style(requested.style);
        style.setFontFamilies(families);
        style.setFontStyle(face_style);
        style.setFontSize(std::max(1.0F, requested.style.font_size));
        style.setLetterSpacing(requested.style.letter_spacing);
        style.setFontEdging(SkFont::Edging::kAntiAlias);
        if (wrap && wrap->line_height > 0.0F) {
            style.setHeight(wrap->line_height);
            style.setHeightOverride(true);
            style.setHalfLeading(true);
        }
        SkPaint foreground;
        foreground.setAntiAlias(true);
        foreground.setColor4f(requested.style.color);
        style.setForegroundPaint(foreground);
        int decoration = skia::textlayout::kNoDecoration;
        if (requested.style.underline) decoration |= skia::textlayout::kUnderline;
        if (requested.style.strikethrough) decoration |= skia::textlayout::kLineThrough;
        style.setDecoration(static_cast<skia::textlayout::TextDecoration>(decoration));
        style.setDecorationColor(foreground.getColor());
        builder->pushStyle(style);
        std::vector<sk_sp<SkTypeface>> named_faces;
        if (!box && std::any_of(requested.text.begin(), requested.text.end(),
                                [](unsigned char byte) { return byte >= 0x80U; })) {
            named_faces = fonts->collection->findTypefaces(families, face_style);
        }
        const auto text = replace_unsupported_text(requested.text, [&](std::uint32_t code_point) {
            return box || has_packaged_glyph(code_point, fonts->typefaces) ||
                has_packaged_glyph(code_point, named_faces);
        });
        builder->addText(text.data(), text.size());
        builder->pop();
    }

    auto paragraph = builder->Build();
    if (!paragraph) {
        set_error(error, "Vellum could not build the attributed-text paragraph");
        return false;
    }
    if (wrap) {
        paragraph->layout(std::isfinite(wrap->width) ? std::max(0.0F, wrap->width)
                                                     : 1000000000.0F);
    } else {
        paragraph->layout(1000000000.0F);
    }
    shaped.width = wrap ? paragraph->getLongestLine() : paragraph->getMaxIntrinsicWidth();
    shaped.ascent = paragraph->getAlphabeticBaseline();
    shaped.descent =
        std::max(0.0F, paragraph->getHeight() - paragraph->getAlphabeticBaseline());
    shaped.baseline = paragraph->getAlphabeticBaseline();
    shaped.lines = wrap ? static_cast<std::uint32_t>(paragraph->lineNumber()) : 1U;
    const auto unresolved = paragraph->unresolvedCodepoints();
    shaped.unresolved.assign(unresolved.begin(), unresolved.end());
    std::sort(shaped.unresolved.begin(), shaped.unresolved.end());
    shaped.paragraph = std::shared_ptr<skia::textlayout::Paragraph>(std::move(paragraph));
    return true;
}

std::vector<std::vector<std::uint32_t>> find_missing_glyphs(
    std::string_view requested_directory, const std::vector<GlyphQuery>& queries,
    MissingGlyphs policy) {
    std::vector<std::vector<std::uint32_t>> output;
    const std::scoped_lock lock(text_mutex());
    auto* fonts = packaged_fonts(font_directory(requested_directory), nullptr);
    if (fonts == nullptr) return output;
    output.resize(queries.size());
    for (std::size_t index = 0; index < queries.size(); ++index) {
        collect_missing_glyphs(queries[index], policy, *fonts, output[index]);
    }
    return output;
}

}  // namespace vellum::graphics::detail
