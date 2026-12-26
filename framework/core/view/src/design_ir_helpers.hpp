// design_ir_helpers.hpp — PRIVATE shared helpers for the design-import and
// design-codegen translation units.
//
// One definition for the small accessors and pure parsers every design lane
// reads the IR through. Each lane used to carry its own copy, which let the
// copies drift — and a drifted copy means the same IR value lowers differently
// per target by accident rather than by decision.
//
// Scope is deliberately narrow: only helpers whose contract is identical for
// every lane live here. Per-target string escaping, indenting, and number
// formatting stay local to their emitter — those genuinely differ per target.
//
// PRIVATE: lives under core/view/src/, not the public include tree. Not part
// of the installed SDK surface — do not reference from headers outside
// core/view/src/.

#pragma once

#include <vellum/view/design_import.hpp>
#include "design_asset_containment.hpp"
#include <vellum/runtime/crypto.hpp>
#include <vellum/runtime/log.hpp>

#include <algorithm>
#include <array>
#include <cctype>
#include <cerrno>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <locale>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <tuple>
#include <type_traits>
#include <utility>
#include <vector>

#include <locale.h>
#if defined(__APPLE__)
#include <xlocale.h>
#endif

namespace vellum::view {

// ── Numbers, independent of the process locale ───────────────────────────
//
// strtod, std::stod and printf read and write numbers in the C library's
// LC_NUMERIC locale, so a host that sets a decimal-comma locale would read
// "3.5" as 3 and write 3.5 as "3,5", which is two arguments in generated code.
// Design text and generated code always use a '.' decimal, so every lane
// parses and formats numbers through these.

#if defined(_WIN32)
inline _locale_t c_numeric_locale() {
    static const _locale_t locale = _create_locale(LC_NUMERIC, "C");
    return locale;
}
// strtod in the "C" locale.
inline double c_strtod(const char* text, char** end) {
    return _strtod_l(text, end, c_numeric_locale());
}
// strtof in the "C" locale.
inline float c_strtof(const char* text, char** end) {
    return _strtof_l(text, end, c_numeric_locale());
}
#else
inline locale_t c_numeric_locale() {
    static const locale_t locale = newlocale(LC_NUMERIC_MASK, "C", static_cast<locale_t>(0));
    return locale;
}
// strtod in the "C" locale.
inline double c_strtod(const char* text, char** end) {
    return strtod_l(text, end, c_numeric_locale());
}
// strtof in the "C" locale. It parses at float precision, so a value float
// cannot hold sets errno to ERANGE, whether it overflows or underflows,
// rather than narrowing from a double to an infinity or to zero.
inline float c_strtof(const char* text, char** end) {
    return strtof_l(text, end, c_numeric_locale());
}
#endif

// std::stod in the "C" locale: the number at the start of `text` (after
// leading whitespace), with the count of characters read in `consumed`.
// Throws std::invalid_argument when there is no number and std::out_of_range
// when it overflows, as std::stod does.
inline double c_stod(const std::string& text, std::size_t* consumed = nullptr) {
    char* end = nullptr;
    errno = 0;
    const double value = c_strtod(text.c_str(), &end);
    if (end == text.c_str()) throw std::invalid_argument("c_stod: no number");
    if (errno == ERANGE && std::isinf(value)) throw std::out_of_range("c_stod: out of range");
    if (consumed) *consumed = static_cast<std::size_t>(end - text.c_str());
    return value;
}

// std::stof in the "C" locale: like c_stod, but parsed at float precision, so
// a value float cannot hold (an overflow or an underflow) throws
// std::out_of_range as std::stof does instead of narrowing to infinity or zero.
inline float c_stof(const std::string& text, std::size_t* consumed = nullptr) {
    char* end = nullptr;
    errno = 0;
    const float value = c_strtof(text.c_str(), &end);
    if (end == text.c_str()) throw std::invalid_argument("c_stof: no number");
    if (errno == ERANGE) throw std::out_of_range("c_stof: out of range");
    if (consumed) *consumed = static_cast<std::size_t>(end - text.c_str());
    return value;
}

// `value` in printf notation without the locale: `general` with `precision`
// significant digits is %.<precision>g, `fixed` is %.<precision>f. A value
// that does not fit (a fixed rendering of a huge number) yields "0"; callers
// pass finite values.
inline std::string format_number(double value, std::chars_format format, int precision) {
    char buffer[512];
    const auto result = std::to_chars(buffer, buffer + sizeof(buffer), value, format, precision);
    if (result.ec != std::errc{}) return "0";
    return std::string(buffer, result.ptr);
}


// ── Semantic IR accessors ────────────────────────────────────────────────

// A node attribute by key, or nullopt when the node does not carry it.
inline std::optional<std::string> attr(const IRNode& node, std::string_view key) {
    auto it = node.attributes.find(std::string(key));
    if (it == node.attributes.end()) return std::nullopt;
    return it->second;
}

// A node attribute read as a boolean. Accepts the spellings design sources
// emit for both polarities (case-insensitive); anything else — including an
// absent attribute — yields `fallback`.
inline bool attr_bool(const IRNode& node, std::string_view key, bool fallback = false) {
    auto value = attr(node, key);
    if (!value) return fallback;
    std::string lower;
    lower.reserve(value->size());
    for (unsigned char c : *value) lower += static_cast<char>(std::tolower(c));
    if (lower == "true" || lower == "1" || lower == "yes" || lower == "on") return true;
    if (lower == "false" || lower == "0" || lower == "no" || lower == "off") return false;
    return fallback;
}

// Earlier browser captures measured and snapped a run in CSS pixels before
// scaling the raster. A capture measured on the device grid names that scale
// next to its paint geometry. Hand-authored lines have no browser paint grid.
inline bool captured_text_uses_css_grid(const IRNode& node) {
    const auto scale = [&](std::string_view key) {
        const auto value = attr(node, key);
        if (!value)
            return 0.0f;
        char* end = nullptr;
        const float result = c_strtof(value->c_str(), &end);
        if (end != value->data() + value->size() || !std::isfinite(result) || result <= 0.0f)
            return 0.0f;
        return result;
    };
    const float dpr = scale("browser_box_paint_dpr");
    return dpr > 0.0f && dpr != scale("browser_text_metrics_dpr");
}

// The asset a node references: the explicit src / background / href / ref keys
// in priority order, then any other `*AssetId` attribute. The fallback scan is
// sorted by key so a node with several asset attributes resolves the same way
// on every run and every platform.
inline std::optional<std::string> first_asset_id(const IRNode& node) {
    for (std::string_view key : {"srcAssetId", "backgroundImageAssetId", "hrefAssetId", "asset_ref"}) {
        auto value = attr(node, key);
        if (value && !value->empty()) return value;
    }
    std::vector<std::pair<std::string, std::string>> candidates;
    for (const auto& [key, value] : node.attributes) {
        constexpr std::string_view kSuffix = "AssetId";
        if (key.size() >= kSuffix.size() &&
            key.compare(key.size() - kSuffix.size(), kSuffix.size(), kSuffix) == 0 &&
            !value.empty()) {
            candidates.emplace_back(key, value);
        }
    }
    std::sort(candidates.begin(), candidates.end());
    if (!candidates.empty()) return candidates.front().second;
    return std::nullopt;
}

// A loadable URI for a manifest asset: a materialized local file wins, else an
// already-self-contained original URI (data / resource / memory). A remote URI
// is NOT returned — nothing downstream fetches it — so the caller sees "" and
// treats the asset as unresolved.
inline std::string asset_uri(
    const IRAssetRef& asset,
    const std::filesystem::path& asset_base_directory = {}) {
    if (asset.local_path && !asset.local_path->empty()) {
        auto path = std::filesystem::path(*asset.local_path);
        if (path.is_relative() && !asset_base_directory.empty())
            path = asset_base_directory / path;
        return "file://" + path.lexically_normal().generic_string();
    }
    if (!asset.original_uri.empty() &&
        (asset.original_uri.rfind("data:", 0) == 0 ||
         asset.original_uri.rfind("resource:", 0) == 0 ||
         asset.original_uri.rfind("memory:", 0) == 0)) {
        return asset.original_uri;
    }
    return {};
}

// The largest sprite dimension a document may declare for fader art. The size
// comes from the document, so it is bounded before it becomes an int.
inline constexpr int kMaxFaderArtDimension = 1 << 16;

// A fader art dimension the document declares. `refused` means the art must
// not load: the text names a number that is not finite or exceeds the bound.
// Otherwise `pixels` holds the whole-pixel size, or is empty when nothing
// usable was declared (no text, text that is not a number, or a size below
// one pixel), in which case the asset's own size applies. Native
// materialization and generated lowering both read declarations through it.
struct DeclaredFaderArtDimension {
    bool refused = false;
    std::optional<int> pixels;
};

inline DeclaredFaderArtDimension declared_fader_art_dimension(
    std::optional<std::string_view> text) {
    DeclaredFaderArtDimension out;
    if (!text)
        return out;
    const std::string value(*text);
    char* end = nullptr;
    const float parsed = c_strtof(value.c_str(), &end);
    if (end == value.c_str())
        return out;
    for (; *end != '\0'; ++end)
        if (!std::isspace(static_cast<unsigned char>(*end)))
            return out;
    if (!std::isfinite(parsed) || parsed > static_cast<float>(kMaxFaderArtDimension)) {
        out.refused = true;
        return out;
    }
    if (parsed >= 1.0f)
        out.pixels = static_cast<int>(std::lround(parsed));
    return out;
}

// A manifest asset's own size as a fader art dimension, when it is in range.
inline std::optional<int> fader_art_dimension(std::optional<int> declared) {
    if (!declared || *declared < 1 || *declared > kMaxFaderArtDimension)
        return std::nullopt;
    return *declared;
}

// Persisted DesignIR has no importer scratch path. Resolve manifest-backed
// image identities into the self-contained URI contract consumed by emitters.
inline void materialize_manifest_image_uris(
    IRNode& node, const IRAssetManifest& manifest) {
    const bool is_image = node.type == "image" || node.type == "img";
    if (is_image && !node.attributes.contains("asset_path")) {
        if (const auto id = first_asset_id(node)) {
            if (const auto* asset = manifest.resolve(*id)) {
                const auto uri = asset_uri(*asset);
                if (!uri.empty()) node.attributes["asset_path"] = uri;
            }
        }
    }
    // A captured fader carries its body and indicator art as two identities,
    // each with the natural size its sprite is cut at. An identity wins over a
    // raw path left beside it, the same precedence the native materializer
    // uses, and an identity the manifest cannot resolve leaves no path at all.
    // Declared sizes follow the native rules too: an out-of-range declaration
    // drops the art, a usable one is rounded to whole pixels, and a missing,
    // empty or sub-pixel one takes the asset's own size.
    if (node.audio_widget == AudioWidgetType::fader) {
        struct FaderArtKeys {
            const char* path;
            const char* natural_w;
            const char* natural_h;
        };
        for (const auto& keys :
             {FaderArtKeys{"fader_body_asset_path", "fader_body_natural_w", "fader_body_natural_h"},
              FaderArtKeys{"fader_indicator_asset_path", "fader_indicator_natural_w",
                           "fader_indicator_natural_h"}}) {
            const auto id = node.attributes.find(std::string(keys.path) + "AssetId");
            if (id == node.attributes.end())
                continue;
            const auto* asset = manifest.resolve(id->second);
            const auto uri = asset == nullptr ? std::string{} : asset_uri(*asset);
            if (uri.empty()) {
                node.attributes.erase(keys.path);
                continue;
            }
            const auto declared = [&](const char* key) {
                const auto found = node.attributes.find(key);
                return declared_fader_art_dimension(
                    found == node.attributes.end()
                        ? std::nullopt
                        : std::optional<std::string_view>(found->second));
            };
            const auto declared_w = declared(keys.natural_w);
            const auto declared_h = declared(keys.natural_h);
            if (declared_w.refused || declared_h.refused) {
                node.attributes.erase(keys.path);
                continue;
            }
            node.attributes[keys.path] = uri;
            for (const auto& [key, value, fallback] :
                 {std::tuple{keys.natural_w, declared_w, asset->width},
                  std::tuple{keys.natural_h, declared_h, asset->height}}) {
                // A usable declaration is written back in whole pixels, as
                // the native loader cuts the sprite at.
                if (value.pixels) {
                    node.attributes[key] = std::to_string(*value.pixels);
                    continue;
                }
                if (const auto size = fader_art_dimension(fallback))
                    node.attributes[key] = std::to_string(*size);
            }
        }
    }
    for (auto& child : node.children)
        materialize_manifest_image_uris(child, manifest);
    for (auto& frame : node.alternate_frames)
        materialize_manifest_image_uris(frame, manifest);
}

// ── On-disk asset resolution ─────────────────────────────────────────────
//
// asset_uri() above is the compile-time lowering: it names where the bytes are
// supposed to be, for a generated program that will run somewhere else. The
// functions below are the runtime counterpart. They return the bytes of a file
// that is readable now, read once through the contained reader
// (design_asset_containment.hpp), together with the path those bytes came
// from. Nothing here returns a path for a caller to open later, because a path
// checked now and opened later can name a different file by then.
//
// They also recover from a manifest whose local_path is wrong. A writer that
// stores a bare `<content_hash>.<ext>` filename produces an entry that
// resolves against the document's own directory, while the bytes were
// materialized into a shared, content-addressed asset folder alongside it.
// Assets are content-addressed, so the hash is enough to find them again.

// The bytes of a design asset and the path they were read from, as the
// document spelled it with `.` and `..` folded.
struct ResolvedAssetFile {
    std::filesystem::path path;
    std::vector<std::uint8_t> bytes;
    /// The file has more than one name and lies outside the host's asset
    /// cache, so its bytes may belong to a file outside the design (see
    /// contained_read_is_hard_linked).
    bool hard_linked = false;
};

inline std::filesystem::path design_import_asset_cache_directory();

// True when a successful contained read returned a file with more than one
// name (st_nlink > 1, from the descriptor read) that lies outside the host's
// asset cache. A hard link inside the design to a file outside it has an
// inside path and an inside descriptor, so no containment check can tell it
// from an ordinary file; deduplicated asset trees use hard links legitimately,
// so the read is kept and the caller warns. The cache is exempt: it is chosen
// by the host, and what it holds is read under a verified digest.
inline bool contained_read_is_hard_linked(const ContainedAsset& read) {
    if (read.status != ContainedAssetStatus::ok || read.link_count <= 1) return false;
    const auto cache = resolve_asset_path_components(design_import_asset_cache_directory());
    const auto file = resolve_asset_path_components(read.resolved);
    return cache.empty() || file.empty() || !resolved_path_within(file, cache);
}

// The `asset-hard-linked` warning for the asset or file `what`, at `path`.
inline ImportDiagnostic hard_linked_asset_diagnostic(std::string_view what,
                                                     std::string_view path = {}) {
    ImportDiagnostic d;
    d.severity = ImportDiagnosticSeverity::warning;
    d.kind = ImportDiagnosticKind::unresolved_asset;
    d.code = "asset-hard-linked";
    d.path = std::string(path.empty() ? what : path);
    d.message = "asset '" + std::string(what) +
                "' is a file with other hard links; its bytes may belong to a file outside "
                "the design";
    return d;
}

// The bare digest of a content hash: `sha256:abc…` and `abc…` both yield
// `abc…`, which is the stem content-addressed writers name files by.
inline std::string asset_content_hash_stem(const IRAssetRef& asset) {
    const auto separator = asset.content_hash.find_last_of(':');
    return separator == std::string::npos
        ? asset.content_hash
        : asset.content_hash.substr(separator + 1);
}

inline bool is_sha256_hex(std::string_view value) {
    return value.size() == 64 &&
        std::all_of(value.begin(), value.end(), [](unsigned char c) {
            return std::isxdigit(c) != 0;
        });
}

// True when `bytes` hash to the asset's declared SHA-256. An asset without a
// SHA-256 declaration never matches.
inline bool asset_bytes_match_declared_sha256(const IRAssetRef& asset,
                                              const std::vector<std::uint8_t>& bytes) {
    return bytes_match_sha256(bytes, asset_content_hash_stem(asset));
}

// True when `path` lies inside `root` once symlinks in both are resolved. It
// opens nothing, so it suits only a decision that reads no file, such as
// leaving a reference unresolved for the consumer to supply.
inline bool asset_path_within(const std::filesystem::path& path,
                              const std::filesystem::path& root) {
    const auto real_root = resolve_asset_path_components(root);
    const auto real_path = resolve_asset_path_components(path);
    return !real_root.empty() && !real_path.empty() && resolved_path_within(real_path, real_root);
}

inline std::optional<ResolvedAssetFile> resolved_asset_file(ContainedAsset&& read,
                                                            std::filesystem::path spelled) {
    if (read.status != ContainedAssetStatus::ok)
        return std::nullopt;
    const bool hard_linked = contained_read_is_hard_linked(read);
    return ResolvedAssetFile{std::move(spelled), std::move(read.bytes), hard_linked};
}

// A packaged archive may carry an old producer-host local_path even though it
// correctly includes the referenced bytes under its own assets/ directory.
// Recovering by leaf name alone would let an unrelated same-name file satisfy
// the manifest, so this fallback is available only for a declared SHA-256 and
// only when the package-local bytes hash to that exact digest. A symlink in the
// package pointing out is refused even when the declared hash matches, because
// the document controls that hash.
inline std::optional<ResolvedAssetFile> read_verified_packaged_asset(
    const IRAssetRef& asset,
    const std::filesystem::path& asset_base_directory) {
    if (asset_base_directory.empty() || !asset.local_path || asset.local_path->empty())
        return std::nullopt;
    const auto leaf = std::filesystem::path(*asset.local_path).filename();
    if (leaf.empty() || leaf == "." || leaf == "..") return std::nullopt;
    const auto spelled = (asset_base_directory / "assets" / leaf).lexically_normal();
    auto read = read_contained_asset(spelled, asset_base_directory);
    if (read.status != ContainedAssetStatus::ok ||
        !asset_bytes_match_declared_sha256(asset, read.bytes))
        return std::nullopt;
    return resolved_asset_file(std::move(read), spelled);
}

// Pulp's own asset cache: where the importer stores network-fetched assets
// (content-addressed under by-hash/) and derived art. It is chosen by the host
// (PULP_IMPORT_ASSET_CACHE, else the per-user cache), never by a document.
inline std::filesystem::path design_import_asset_cache_directory() {
    if (const char* env = std::getenv("PULP_IMPORT_ASSET_CACHE"); env && *env)
        return std::filesystem::path(env);
#ifdef _WIN32
    if (const char* local = std::getenv("LOCALAPPDATA"); local && *local)
        return std::filesystem::path(local) / "Pulp" / "import-assets";
#endif
    if (const char* home = std::getenv("HOME"); home && *home)
        return std::filesystem::path(home) / ".pulp" / "import-assets";
    return std::filesystem::temp_directory_path() / "pulp-import-assets";
}

// True when a manifest path names a location by a root this platform does not
// share with the document: a drive letter (`C:x`, `C:\x`) or a UNC / network
// prefix (`\\server`, `//server`). Checked on the raw text because a POSIX
// filesystem path would otherwise read `C:x` as an ordinary file name. On
// Windows `C:\x` is an ordinary absolute path, judged against the document's
// directory as `/x` is elsewhere; `C:x` depends on that drive's current
// directory, so it stays foreign.
inline bool asset_path_names_foreign_root(std::string_view raw) {
    bool drive = raw.size() >= 2 && raw[1] == ':' &&
                 ((raw[0] >= 'A' && raw[0] <= 'Z') || (raw[0] >= 'a' && raw[0] <= 'z'));
#ifdef _WIN32
    if (raw.size() >= 3 && (raw[2] == '\\' || raw[2] == '/')) drive = false;
#endif
    const bool unc =
        raw.size() >= 2 && (raw[0] == '\\' || raw[0] == '/') && (raw[1] == '\\' || raw[1] == '/');
    return drive || unc;
}

// True when `raw`, resolved against `root` by text alone, stays inside it:
// backslashes are read as separators, `.` and `..` are folded, and no
// filesystem lookup happens, so the answer cannot depend on whether a file
// exists or appears later.
inline bool asset_path_lexically_within(std::string_view raw, const std::filesystem::path& root) {
    if (asset_path_names_foreign_root(raw))
        return false;
    std::string text(raw);
    std::replace(text.begin(), text.end(), '\\', '/');
    std::filesystem::path path(text);
    const auto base = root.lexically_normal();
    const auto joined = (path.is_absolute() ? path : base / path).lexically_normal();
    const auto relative = joined.lexically_relative(base);
    return !relative.empty() && relative.is_relative() && *relative.begin() != "..";
}

// What reading a design-named path came to.
// `too_large` is a file inside the allowed directory that exceeds the caller's
// size limit.
enum class DesignPathRead { ok, refused, missing, too_large };

// Reads the file a document names by the text `raw`. A document names its
// assets relative to its own directory. A path that leaves it (`..`, an
// absolute path, a drive or UNC root, or a symlink pointing out, dangling or
// not) is refused, and the refusal is identical whether or not a file is
// there. A declared SHA-256 alone does not admit an escaping path, because the
// document controls that hash and could name a well-known file to read or
// probe for. The one root outside the document that may be read is Pulp's own
// asset cache, chosen by the host: an absolute path inside it is read only
// when its bytes hash to `cache_sha256`, so a saved document that names a
// network asset or derived art at its cache path keeps working. Without a
// document directory there is nothing to escape, and the file is read as
// named. The text is folded (`.` and `..` against the spelled directories)
// before the walk, so `link/../a.svg` names the document's own `a.svg`
// whatever `link` points at.
inline DesignPathRead read_design_named_path(std::string_view raw,
                                             const std::filesystem::path& asset_base_directory,
                                             std::string_view cache_sha256,
                                             ResolvedAssetFile& out,
                                             std::uint64_t max_bytes = kMaxDesignAssetBytes) {
    if (raw.empty())
        return DesignPathRead::missing;
    const std::filesystem::path named{std::string(raw)};
    if (asset_base_directory.empty()) {
        auto read = read_contained_asset(named, std::filesystem::path{}, max_bytes);
        if (read.status == ContainedAssetStatus::too_large)
            return DesignPathRead::too_large;
        if (read.status != ContainedAssetStatus::ok)
            return DesignPathRead::missing;
        const bool hard_linked = contained_read_is_hard_linked(read);
        out = {named.lexically_normal(), std::move(read.bytes), hard_linked};
        return DesignPathRead::ok;
    }
    if (asset_path_names_foreign_root(raw))
        return DesignPathRead::refused;
    const auto spelled =
        (named.is_relative() ? asset_base_directory / named : named).lexically_normal();
    auto read = read_contained_asset(spelled, asset_base_directory, max_bytes);
    if (read.status == ContainedAssetStatus::ok) {
        const bool hard_linked = contained_read_is_hard_linked(read);
        out = {spelled, std::move(read.bytes), hard_linked};
        return DesignPathRead::ok;
    }
    if (read.status == ContainedAssetStatus::missing)
        return DesignPathRead::missing;
    if (read.status == ContainedAssetStatus::too_large)
        return DesignPathRead::too_large;
    // Only an absolute path may name the cache; a document-relative path that
    // climbs into it is refused like any other escape.
    if (read.status == ContainedAssetStatus::outside && named.is_absolute()) {
        auto cached = read_cached_asset(spelled, design_import_asset_cache_directory(),
                                        cache_sha256, max_bytes);
        if (cached.status == ContainedAssetStatus::ok) {
            out = {spelled, std::move(cached.bytes), contained_read_is_hard_linked(cached)};
            return DesignPathRead::ok;
        }
    }
    return DesignPathRead::refused;
}

// Logs why a design-named path loaded nothing, when the reason is a refusal
// or the size limit; a missing file logs nothing here.
inline void log_design_path_read(DesignPathRead result, std::string_view what,
                                 std::string_view field, std::string_view raw,
                                 const std::filesystem::path& asset_base_directory) {
    if (result == DesignPathRead::refused)
        runtime::log_warn("design-import: {} refused: {} '{}' resolves outside the document "
                          "directory '{}'",
                          std::string(what), std::string(field), std::string(raw),
                          asset_base_directory.generic_string());
    else if (result == DesignPathRead::too_large)
        runtime::log_warn("design-import: {} refused: {} '{}' is larger than its size limit",
                          std::string(what), std::string(field), std::string(raw));
}

// read_design_named_path for a manifest field, logging a refusal once.
inline std::optional<ResolvedAssetFile>
read_manifest_asset_path(const IRAssetRef& asset, std::string_view raw,
                         const std::filesystem::path& asset_base_directory,
                         std::string_view field) {
    ResolvedAssetFile file;
    const auto result =
        read_design_named_path(raw, asset_base_directory, asset_content_hash_stem(asset), file);
    if (result == DesignPathRead::ok)
        return file;
    log_design_path_read(result, "asset '" + asset.asset_id + "'", field, raw,
                         asset_base_directory);
    return std::nullopt;
}

// The extension (including the dot) of a URI or path, ignoring any query or
// fragment; "" when there is none.
inline std::string asset_uri_extension(std::string_view uri) {
    const auto cut = uri.find_first_of("?#");
    if (cut != std::string_view::npos) uri = uri.substr(0, cut);
    const auto slash = uri.find_last_of("/\\");
    if (slash != std::string_view::npos) uri = uri.substr(slash + 1);
    const auto dot = uri.find_last_of('.');
    if (dot == std::string_view::npos || dot + 1 == uri.size()) return {};
    return std::string(uri.substr(dot));
}

// Directories a content-addressed asset may have been materialized into,
// given the directory the DesignIR document was loaded from: the document
// directory itself, a `design-assets/` folder inside it, and a
// `design-assets/` folder beside it (assets shared across sibling documents).
inline std::vector<std::filesystem::path> asset_search_roots(
    const std::filesystem::path& asset_base_directory) {
    std::vector<std::filesystem::path> roots;
    if (asset_base_directory.empty()) return roots;
    roots.push_back(asset_base_directory);
    roots.push_back(asset_base_directory / "design-assets");
    const auto parent = asset_base_directory.parent_path();
    if (!parent.empty() && parent != asset_base_directory)
        roots.push_back(parent / "design-assets");
    return roots;
}

// True when the search root `root` resolves to the place `asset_search_roots`
// names it for: the canonical document directory, a `design-assets/` folder
// inside it, or one beside it. A recovery root that is itself a symlink to
// anywhere else is refused before any file under it is looked at, so the
// containment check on a candidate can never be judged against an outside
// root. A root that does not exist resolves to its expected path and simply
// holds nothing.
inline bool asset_search_root_in_place(const std::filesystem::path& root,
                                       const std::filesystem::path& expected) {
    std::error_code ec;
    const auto real_root = std::filesystem::weakly_canonical(root, ec);
    if (ec)
        return false;
    return real_root.lexically_normal() == expected.lexically_normal();
}

// The bytes backing a manifest asset, or nullopt when no candidate yields
// them. Order: the recorded local_path (absolute, or relative to the document
// directory), then a `file://` original_uri, each confined to the document
// directory (see read_design_named_path); then a verified package-local copy;
// then the content-addressed `<hash><ext>` under each search root. Recovering
// by hash is logged: a manifest path that no longer points at its bytes is a
// defect upstream, and one diagnosable line is what keeps it from reading as a
// rendering bug.
inline std::optional<ResolvedAssetFile> read_asset_file(
    const IRAssetRef& asset,
    const std::filesystem::path& asset_base_directory = {}) {
    if (asset.local_path && !asset.local_path->empty()) {
        if (auto found =
                read_manifest_asset_path(asset, *asset.local_path, asset_base_directory, "local_path"))
            return found;
    }
    if (asset.original_uri.rfind("file://", 0) == 0) {
        if (auto found = read_manifest_asset_path(
                asset, std::string_view(asset.original_uri).substr(7), asset_base_directory,
                "original_uri"))
            return found;
    }

    if (auto found = read_verified_packaged_asset(asset, asset_base_directory)) {
        runtime::log_warn(
            "design-import: asset '{}' recovered from verified package asset '{}'; "
            "manifest local_path '{}' does not resolve under '{}'",
            asset.asset_id,
            found->path.generic_string(),
            asset.local_path.value_or(std::string{}),
            asset_base_directory.generic_string());
        return found;
    }

    // The stem becomes a file name, and the document wrote it: anything but a
    // bare SHA-256 digest could carry a separator or `..` out of the search
    // root, so nothing else is looked up by hash.
    const auto stem = asset_content_hash_stem(asset);
    if (!is_sha256_hex(stem))
        return std::nullopt;

    std::vector<std::string> extensions;
    for (std::string_view candidate :
         {asset.local_path ? std::string_view(*asset.local_path) : std::string_view{},
          std::string_view(asset.original_uri)}) {
        auto extension = asset_uri_extension(candidate);
        if (!extension.empty() &&
            std::find(extensions.begin(), extensions.end(), extension) == extensions.end()) {
            extensions.push_back(std::move(extension));
        }
    }
    extensions.emplace_back();  // a hash-named file with no extension

    // Each search root must sit where it is expected relative to the canonical
    // document directory; without one, nothing is recovered by hash.
    std::error_code canonical_error;
    const auto canonical_base =
        std::filesystem::canonical(asset_base_directory, canonical_error);
    if (canonical_error)
        return std::nullopt;
    const auto expected_roots = asset_search_roots(canonical_base);
    const auto roots = asset_search_roots(asset_base_directory);
    for (std::size_t index = 0; index < roots.size(); ++index) {
        const auto& root = roots[index];
        if (index >= expected_roots.size() ||
            !asset_search_root_in_place(root, expected_roots[index])) {
            runtime::log_warn("design-import: asset '{}' not recovered under '{}': the search "
                              "root resolves outside its expected location",
                              asset.asset_id, root.generic_string());
            continue;
        }
        for (const auto& extension : extensions) {
            const auto name = std::filesystem::path(stem + extension);
            const auto spelled = (root / name).lexically_normal();
            auto read = read_contained_asset(spelled, root);
            if (read.status == ContainedAssetStatus::missing)
                continue;
            // A hash-named file is admitted only when its bytes carry that
            // hash and it lies inside the root it was found under, so neither
            // a mislabelled file nor a symlink pointing out can satisfy it.
            if (read.status != ContainedAssetStatus::ok ||
                !asset_bytes_match_declared_sha256(asset, read.bytes)) {
                runtime::log_warn("design-import: asset '{}' refused: content-addressed file "
                                  "'{}' does not match declared hash '{}' inside '{}'",
                                  asset.asset_id, name.generic_string(), asset.content_hash,
                                  root.generic_string());
                continue;
            }
            runtime::log_warn(
                "design-import: asset '{}' recovered by content hash at '{}'; "
                "manifest local_path '{}' does not resolve under '{}'",
                asset.asset_id,
                spelled.generic_string(),
                asset.local_path.value_or(std::string{}),
                asset_base_directory.generic_string());
            return resolved_asset_file(std::move(read), spelled);
        }
    }
    return std::nullopt;
}

// One diagnosable line for an asset that named a file and reached none of them.
// A recorded-but-absent path is the interesting case: an asset with no
// local_path at all was never materialized and is not a defect.
inline void log_unresolvable_asset(const IRAssetRef& asset,
                                   const std::filesystem::path& asset_base_directory) {
    if (!asset.local_path || asset.local_path->empty()) return;
    runtime::log_warn(
        "design-import: asset '{}' is unresolvable: manifest local_path '{}' "
        "does not exist under '{}', and no content-addressed file matched hash '{}'",
        asset.asset_id,
        *asset.local_path,
        asset_base_directory.generic_string(),
        asset.content_hash);
}

// The backing file's bytes as text, or "" plus a logged line when nothing
// resolves. Host-side / codegen-time only: it does file I/O, so never on the
// audio or render thread.
inline std::string read_asset_text(
    const IRAssetRef& asset,
    const std::filesystem::path& asset_base_directory = {}) {
    auto file = read_asset_file(asset, asset_base_directory);
    if (!file) {
        log_unresolvable_asset(asset, asset_base_directory);
        return {};
    }
    return std::string(file->bytes.begin(), file->bytes.end());
}

// ── Pure helpers ─────────────────────────────────────────────────────────

// ── Writing document values into generated code ──────────────────────────
//
// Names, IDs, labels, colors, paths and numbers in a design document are
// untrusted text, and never reach generated code unencoded:
//   emit_comment     document text in a `//` line comment, in all three
//                    targets; the comment is always a line comment
//   emit_cpp_string  a C++ string literal (the C++ emitter's
//                    cpp_string_literal)
//   emit_js_string   a JavaScript string literal
//   emit_js_number   a JavaScript numeric operand
// Swift string literals go through the Swift emitter's swift_string_literal,
// and C++ and Swift numbers through each emitter's format_float, which also
// refuses non-finite values. Every emitter writes through CodeStream, which
// does not accept a raw float.

// Document text made safe inside a generated `//` line comment, in C++, Swift
// or JavaScript. Printable ASCII passes through. Everything else is written as
// `\xNN`: control characters and every line terminator (`\n`, `\r`, and
// U+2028/U+2029 as their UTF-8 bytes), so the text cannot end the comment's
// line, and a backslash, so a trailing one cannot splice the next generated
// line into a C++ comment. The second `?` of a `??` is escaped too, so no
// trigraph (`??/` is a backslash before C++17) can do the same, and so is the
// `/` of a `*/`. The output is for line comments only: it is not inert inside
// a block comment, since a `/*` passes through and Swift nests block
// comments. Ordinary names stay readable.
inline std::string emit_comment(std::string_view text) {
    static constexpr char kHex[] = "0123456789ABCDEF";
    std::string out;
    out.reserve(text.size());
    char previous = 0;
    for (const char ch : text) {
        const auto c = static_cast<unsigned char>(ch);
        const bool closes_block = c == '/' && previous == '*';
        const bool trigraph = c == '?' && previous == '?';
        if (c < 0x20 || c >= 0x7F || c == '\\' || closes_block || trigraph) {
            out += "\\x";
            out += kHex[c >> 4];
            out += kHex[c & 0xF];
            previous = 0;
        } else {
            out += ch;
            previous = ch;
        }
    }
    return out;
}

// The escaped body of a C++ string literal: backslash, double quote and every
// control byte escaped (named escapes, else three-digit octal, which cannot
// absorb a following digit).
inline std::string cpp_string_escape_text(std::string_view input) {
    std::string out;
    out.reserve(input.size() + 8);
    for (unsigned char c : input) {
        switch (c) {
            case '\\': out += "\\\\"; break;
            case '"': out += "\\\""; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            default:
                if (c < 0x20 || c == 0x7F) {
                    static constexpr char kOctal[] = "01234567";
                    out += "\\";
                    out += kOctal[(c >> 6) & 0x7];
                    out += kOctal[(c >> 3) & 0x7];
                    out += kOctal[c & 0x7];
                } else {
                    out += static_cast<char>(c);
                }
                break;
        }
    }
    return out;
}

// `text` as a complete C++ string literal, quotes included.
inline std::string emit_cpp_string(std::string_view text) {
    return "\"" + cpp_string_escape_text(text) + "\"";
}

// The escaped body of a JavaScript single-quoted string literal: backslash,
// both quotes and every control byte escaped, and U+2028 and U+2029 written as
// `\u2028` and `\u2029`. Those two are legal in a string literal since
// ES2019 but end the line in earlier engines, so they never reach the output
// raw.
inline std::string js_string_escape_text(std::string_view input) {
    std::string out;
    out.reserve(input.size() + 4);
    for (std::size_t i = 0; i < input.size(); ++i) {
        const auto c = static_cast<unsigned char>(input[i]);
        if (c == 0xE2 && i + 2 < input.size() && static_cast<unsigned char>(input[i + 1]) == 0x80 &&
            (static_cast<unsigned char>(input[i + 2]) == 0xA8 ||
             static_cast<unsigned char>(input[i + 2]) == 0xA9)) {
            out += static_cast<unsigned char>(input[i + 2]) == 0xA8 ? "\\u2028" : "\\u2029";
            i += 2;
            continue;
        }
        switch (c) {
            case '\\': out += "\\\\"; break;
            case '\'': out += "\\'"; break;
            case '"': out += "\\\""; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            default:
                if (c < 0x20 || c == 0x7F) {
                    static constexpr char kHex[] = "0123456789abcdef";
                    out += "\\x";
                    out += kHex[c >> 4];
                    out += kHex[c & 0xF];
                } else {
                    out += static_cast<char>(c);
                }
                break;
        }
    }
    return out;
}

// `text` as a complete JavaScript string literal, single quotes included.
inline std::string emit_js_string(std::string_view text) {
    return "'" + js_string_escape_text(text) + "'";
}

// A finite number as a numeric operand; "0" for NaN or an infinity, which
// would otherwise reach the output as `nan` or `inf`. Six significant digits
// (%g), with a '.' decimal whatever the locale.
inline std::string emit_js_number(double value) {
    if (!std::isfinite(value)) return "0";
    return format_number(value, std::chars_format::general, 6);
}

// A text stream for generated code that refuses floating-point operands. A
// stream writes NaN and the infinities as `nan` and `inf`, which no target
// reads as a number, so a float reaches the output only through a formatter
// that checks it is finite (emit_js_number). Everything else streams as it
// would into a std::ostringstream in the classic locale, so an integer never
// gains a host's digit grouping.
class CodeStream {
public:
    CodeStream() { out_.imbue(std::locale::classic()); }

    template <typename T>
        requires(!std::is_floating_point_v<T>)
    CodeStream& operator<<(const T& value) {
        out_ << value;
        return *this;
    }
    // Deleted, so each place that streams a float fails to compile there:
    // write it through emit_js_number instead.
    CodeStream& operator<<(float) = delete;
    CodeStream& operator<<(double) = delete;
    CodeStream& operator<<(long double) = delete;
    std::string str() const { return out_.str(); }

private:
    std::ostringstream out_;
};

// Document text that should hold a number, as a numeric operand: the parsed
// finite value, or nullopt when the whole text is not one finite number, so
// the caller omits the property. Read with a '.' decimal whatever the locale.
inline std::optional<std::string> emit_js_number(std::string_view text) {
    std::string trimmed(text);
    const auto first = trimmed.find_first_not_of(" \t");
    const auto last = trimmed.find_last_not_of(" \t");
    if (first == std::string::npos) return std::nullopt;
    trimmed = trimmed.substr(first, last - first + 1);
    char* end = nullptr;
    const double value = c_strtod(trimmed.c_str(), &end);
    if (end != trimmed.c_str() + trimmed.size() || !std::isfinite(value))
        return std::nullopt;
    return emit_js_number(value);
}

// ASCII lowercase. Byte-wise, so a UTF-8 multibyte sequence passes through
// unchanged — the design-IR keywords these compare against are all ASCII.
inline std::string lower_copy(std::string_view value) {
    std::string out;
    out.reserve(value.size());
    for (unsigned char c : value) out += static_cast<char>(std::tolower(c));
    return out;
}

// A single hex nibble, or -1 when `c` is not a hex digit.
inline int hex_digit(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

// Parse "#rgb", "#rgba", "#rrggbb", "#rrggbbaa" → [r, g, b, a] in 0..255. The
// short forms expand each nibble to a byte (#abc → #aabbcc); an omitted alpha
// is opaque. Any other shape — including a CSS rgb()/rgba() token or a named
// color — returns nullopt for the caller to handle or skip.
inline std::optional<std::array<unsigned, 4>> parse_hex_color_rgba(std::string_view value) {
    if (value.empty() || value.front() != '#') return std::nullopt;
    auto nibble = [](int v) -> unsigned { return static_cast<unsigned>((v << 4) | v); };
    if (value.size() == 4 || value.size() == 5) {
        const int r = hex_digit(value[1]);
        const int g = hex_digit(value[2]);
        const int b = hex_digit(value[3]);
        const int a = value.size() == 5 ? hex_digit(value[4]) : 15;
        if (r < 0 || g < 0 || b < 0 || a < 0) return std::nullopt;
        return std::array<unsigned, 4>{nibble(r), nibble(g), nibble(b), nibble(a)};
    }
    if (value.size() == 7 || value.size() == 9) {
        auto pair = [&](std::size_t offset) -> std::optional<unsigned> {
            const int hi = hex_digit(value[offset]);
            const int lo = hex_digit(value[offset + 1]);
            if (hi < 0 || lo < 0) return std::nullopt;
            return static_cast<unsigned>((hi << 4) | lo);
        };
        auto r = pair(1);
        auto g = pair(3);
        auto b = pair(5);
        auto a = value.size() == 9 ? pair(7) : std::optional<unsigned>(255);
        if (!r || !g || !b || !a) return std::nullopt;
        return std::array<unsigned, 4>{*r, *g, *b, *a};
    }
    return std::nullopt;
}

// ── Resize constraints ───────────────────────────────────────────────────

// What a Figma-style resize constraint pair lowers to in flex terms.
//
// `IRLayout::h_constraint` / `v_constraint` are declared in design_ir.hpp as a
// codegen-wide contract — "mapped onto flex/position at codegen (margin:auto /
// flex-grow / align-self), never a new layout primitive". The mapping itself
// lives here, once, because a target that re-derives it is free to disagree:
// a right-pinned button that reaches one lane's mapping and not another's is
// pinned in one render of the design and flush-left in the next, and nothing
// reports the difference.
//
// Pure decision only. Each lane applies the result in its own idiom — the
// materializer writes FlexStyle fields, the C++ emitter writes the equivalent
// source lines, the script emitter writes setFlex calls — because only the
// application differs per target, not the meaning.
//
// Takes the two tokens rather than the whole IRLayout on purpose. The
// cross-surface parity test (test/test_design_import_parity.cpp) proves a
// field is lowered by finding a `.field` member access in each surface's own
// source, so a lane that reached the mapping through `resolve(node.layout)`
// would share the logic and go dark to the ledger that tracks it. Naming both
// fields at every call site keeps one definition AND a per-lane signal.
struct ResolvedLayoutConstraints {
    bool margin_left_auto = false;
    bool margin_right_auto = false;
    bool margin_top_auto = false;
    bool margin_bottom_auto = false;
    bool scale_width = false;
    bool scale_height = false;
    bool stretch_width = false;
    bool stretch_height = false;
};

// `left` / `top` need no expression: they are the flex default, anchored start.
// An unrecognized token is left alone for the same reason — the token set is
// normalized at ingest (design_ir_json.cpp), so an unknown value means a
// producer Pulp does not model, and guessing at it would move the node.
//
// `stretch` pins both edges, which is fill-the-cross-axis. It carries min-width
// (or min-height) 100% alongside align-self so it stays effective against a
// node that ALSO has an explicit size: Yoga clamps a final size up to
// min-width, so without it a stretch constraint on a sized node is a no-op.
inline ResolvedLayoutConstraints resolve_layout_constraints(
    const std::optional<std::string>& h_constraint,
    const std::optional<std::string>& v_constraint) {
    ResolvedLayoutConstraints r;
    if (h_constraint) {
        const std::string h = lower_copy(*h_constraint);
        if (h == "center") {
            r.margin_left_auto = true;
            r.margin_right_auto = true;
        } else if (h == "right") {
            r.margin_left_auto = true;
        } else if (h == "scale") {
            r.scale_width = true;
        } else if (h == "stretch") {
            r.stretch_width = true;
        }
    }
    if (v_constraint) {
        const std::string v = lower_copy(*v_constraint);
        if (v == "center") {
            r.margin_top_auto = true;
            r.margin_bottom_auto = true;
        } else if (v == "bottom") {
            r.margin_top_auto = true;
        } else if (v == "scale") {
            r.scale_height = true;
        } else if (v == "stretch") {
            r.stretch_height = true;
        }
    }
    return r;
}

/// A browser-captured fader whose captured body already holds its authored
/// track: the body is painted beneath the control (`designed_body` is
/// `underlay` or `capture`) and the author declared the track static
/// (`fader_body_includes_static_track`). The static-track declaration also
/// promises that nothing on the track moves with the value, so no value fill
/// exists and the live control contributes only its cap. Every lane gates its
/// cap-only fader on this one predicate.
inline bool fader_cap_over_static_capture(const IRNode& node) {
    const auto body = attr(node, "designed_body");
    return body && (*body == "underlay" || *body == "capture") &&
           attr_bool(node, "fader_body_includes_static_track");
}

/// The authored cap of a browser-captured fader in layout units. The capture
/// records the indicator and the control in device pixels, so the indicator's
/// natural size is scaled by the control box over the control's natural size,
/// the same transform `Fader::paint` applies to captured indicator art. Without
/// the control's natural size the capture DPR divides instead. nullopt when the
/// capture recorded no indicator dimensions.
struct CapturedFaderCap {
    float width = 0.0f;
    float height = 0.0f;
};

inline std::optional<CapturedFaderCap> captured_fader_cap_size(const IRNode& node) {
    const auto number = [&](std::string_view key) -> float {
        const auto value = attr(node, key);
        if (!value || value->empty()) return 0.0f;
        char* end = nullptr;
        const float parsed = c_strtof(value->c_str(), &end);
        if (end == value->c_str() || !(parsed > 0.0f) || parsed > 1.0e6f) return 0.0f;
        return parsed;
    };
    const float indicator_w = number("fader_indicator_natural_w");
    const float indicator_h = number("fader_indicator_natural_h");
    if (indicator_w <= 0.0f || indicator_h <= 0.0f) return std::nullopt;
    const float dpr = number("captured_raster_dpr");
    const auto scale = [&](std::optional<float> box, float natural) {
        if (box && *box > 0.0f && natural > 0.0f) return *box / natural;
        return dpr > 0.0f ? 1.0f / dpr : 1.0f;
    };
    return CapturedFaderCap{
        indicator_w * scale(node.style.width, number("fader_control_natural_w")),
        indicator_h * scale(node.style.height, number("fader_control_natural_h"))};
}

/// How an imported text node sits vertically in its slot. The native lowering
/// and the baked C++ lane both read it, and design_codegen.cpp applies the same
/// rule to the JS lanes, so every lane paints the label at one height.
enum class ImportedVerticalAlign { top, center, bottom };

/// An explicit `verticalAlign` is design authority and wins, `top` included: a
/// browser capture records one for a control's value text, and the Figma
/// producers record `textAlignVertical`. Without one, a slot meaningfully
/// taller than its font is centred, because Figma reserves such a slot for
/// centred text and drops the alignment from the IR.
inline ImportedVerticalAlign imported_vertical_align(const IRStyle& style) {
    if (style.vertical_align) {
        if (*style.vertical_align == "middle")
            return ImportedVerticalAlign::center;
        if (*style.vertical_align == "bottom")
            return ImportedVerticalAlign::bottom;
        return ImportedVerticalAlign::top;
    }
    if (style.height && style.font_size && *style.height > *style.font_size * 1.15f)
        return ImportedVerticalAlign::center;
    return ImportedVerticalAlign::top;
}

}  // namespace vellum::view
