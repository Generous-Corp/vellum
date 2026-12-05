// Registers the fonts a DesignIR ships (`fontFamilyAssets`) before its tree is
// materialized, so its text is shaped with them rather than with whatever
// same-named face the host has.
//
// A captured page may split one family across several files by unicode-range
// (Latin, Cyrillic, Greek...) and serve one file at several weights. Each
// unicode-range segment of a family is registered under its own private alias,
// and every font-family stack in the tree that names the family is rewritten
// to list the aliases, last-defined segment first. Text shaping then falls
// through the aliases per glyph, which picks the subset that covers the glyph
// the way CSS unicode-range matching does, and the weight within a segment is
// still chosen by the resolver from the faces registered there. The aliases
// are named from their content (the family, the range, and the bytes of every
// file), so two designs that both ship a "JetBrains Mono" never share a
// registry entry, and a changed file gets a new one.
#include "design_import_native_common.hpp"
#include "design_ir_helpers.hpp"

#include <vellum/canvas/bundled_fonts.hpp>
#include <vellum/view/font_container.hpp>
#include <vellum/canvas/font_resolver.hpp>
#include <vellum/runtime/crypto.hpp>

#include <algorithm>
#include <cctype>
#include <map>
#include <string>
#include <string_view>
#include <vector>

namespace vellum::view {

namespace {

std::string lowered(std::string_view value) {
    std::string out(value);
    for (auto& c : out)
        c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return out;
}

std::string unquoted(std::string_view entry) {
    if (entry.size() >= 2 && (entry.front() == '"' || entry.front() == '\'') &&
        entry.back() == entry.front())
        entry = entry.substr(1, entry.size() - 2);
    return std::string(entry);
}

struct Segment {
    std::string unicode_range;
    std::vector<std::string> asset_ids; // distinct, in definition order
    std::size_t last_rule = 0;          // index of the last rule defining it
    std::string alias;
};

// Reads one shipped font. When it yields nothing, `why` says why, for the
// diagnostic.
std::optional<std::vector<std::uint8_t>> read_font(const IRFontAsset& face,
                                                   const IRAssetManifest& manifest,
                                                   const NativeMaterializeOptions& options,
                                                   std::string& why) {
    const IRAssetRef* asset = manifest.resolve(face.asset_id);
    const std::string path = asset && asset->local_path ? *asset->local_path : face.resolved_path;
    // The design names the font file, so it is read through the contained
    // reader: inside the document directory, or in the host's asset cache
    // under the manifest's digest, and never past the shipped-font limit.
    ResolvedAssetFile file;
    const auto read = read_design_named_path(path, options.asset_base_directory,
                                             asset ? asset_content_hash_stem(*asset) : std::string{},
                                             file, vellum::view::kMaxShippedFontBytes);
    if (read != DesignPathRead::ok) {
        log_design_path_read(read, "font asset '" + face.asset_id + "'", "path", path,
                             options.asset_base_directory);
        why = read == DesignPathRead::refused     ? "its path resolves outside the document"
              : read == DesignPathRead::too_large ? "it is larger than the 32 MB shipped-font limit"
                                                  : "its file was not found";
        return std::nullopt;
    }
    if (file.hard_linked && options.diagnostics_out != nullptr)
        options.diagnostics_out->push_back(hard_linked_asset_diagnostic(face.asset_id, path));
    auto& bytes = file.bytes;
    // A file that no longer holds the bytes the manifest recorded is not the
    // face the design was captured with.
    if (bytes.empty() ||
        !vellum::view::has_font_container_signature(bytes.data(), bytes.size()) ||
        (asset && !asset->content_hash.empty() &&
         vellum::runtime::sha256_hex(bytes.data(), bytes.size()) != asset->content_hash)) {
        why = "its file is not a font or not the bytes the manifest recorded";
        return std::nullopt;
    }
    return std::move(bytes);
}

bool register_face(const std::vector<std::uint8_t>& bytes, const std::string& family) {
    return vellum::view::register_font_container(bytes.data(), bytes.size(), family);
}

void rewrite_stack(std::optional<std::string>& stack,
                   const std::map<std::string, std::string>& aliases) {
    if (!stack || stack->empty())
        return;
    bool changed = false;
    std::string out;
    for (const auto& entry : vellum::canvas::split_css_font_family_list(*stack)) {
        if (!out.empty())
            out += ", ";
        if (const auto it = aliases.find(lowered(unquoted(entry))); it != aliases.end()) {
            out += it->second;
            changed = true;
        } else {
            out += entry;
        }
    }
    if (changed)
        stack = std::move(out);
}

void rewrite_tree(IRNode& node, const std::map<std::string, std::string>& aliases) {
    rewrite_stack(node.style.font_family, aliases);
    for (auto& run : node.text_runs)
        rewrite_stack(run.font_family, aliases);
    for (auto& child : node.children)
        rewrite_tree(child, aliases);
    for (auto& alternate : node.alternate_frames)
        rewrite_tree(alternate, aliases);
}

} // namespace

DesignIR prepare_native_ir_with_fonts(const DesignIR& source, const IRAssetManifest& manifest,
                                      const NativeMaterializeOptions& options) {
    DesignIR ir = prepare_native_design_ir(source);
    if (ir.font_family_assets.empty())
        return ir;

    // family (lowercased) → its unicode-range segments, and the family as written.
    std::map<std::string, std::vector<Segment>> families;
    std::map<std::string, std::string> spelling;
    for (std::size_t i = 0; i < ir.font_family_assets.size(); ++i) {
        const auto& face = ir.font_family_assets[i];
        if (face.family.empty() || face.asset_id.empty())
            continue;
        const auto key = lowered(face.family);
        spelling.emplace(key, face.family);
        auto& segments = families[key];
        auto it = std::find_if(segments.begin(), segments.end(), [&](const Segment& s) {
            return s.unicode_range == face.unicode_range;
        });
        if (it == segments.end()) {
            segments.push_back({face.unicode_range, {}, i, {}});
            it = std::prev(segments.end());
        }
        it->last_rule = i;
        if (std::find(it->asset_ids.begin(), it->asset_ids.end(), face.asset_id) ==
            it->asset_ids.end())
            it->asset_ids.push_back(face.asset_id);
    }

    std::map<std::string, std::string> aliases; // family (lowercased) → alias stack
    for (auto& [key, segments] : families) {
        // CSS checks overlapping unicode-ranges from the last rule defined.
        std::stable_sort(segments.begin(), segments.end(), [](const Segment& a, const Segment& b) {
            return a.last_rule > b.last_rule;
        });
        std::string stack;
        for (auto& segment : segments) {
            std::vector<std::optional<std::vector<std::uint8_t>>> files;
            std::vector<std::string> reasons;
            std::string identity = key + "\n" + segment.unicode_range;
            for (const auto& id : segment.asset_ids) {
                const auto face =
                    std::find_if(ir.font_family_assets.begin(), ir.font_family_assets.end(),
                                 [&](const IRFontAsset& f) { return f.asset_id == id; });
                reasons.emplace_back();
                files.push_back(read_font(*face, manifest, options, reasons.back()));
                identity += "\n" + id;
                if (const auto& bytes = files.back())
                    identity += " " + vellum::runtime::sha256_hex(bytes->data(), bytes->size());
            }
            segment.alias =
                spelling[key] + " [" + vellum::runtime::sha256_hex(identity).substr(0, 12) + "]";
            bool registered = false;
            for (std::size_t i = 0; i < segment.asset_ids.size(); ++i) {
                const auto& id = segment.asset_ids[i];
                const auto face =
                    std::find_if(ir.font_family_assets.begin(), ir.font_family_assets.end(),
                                 [&](const IRFontAsset& f) { return f.asset_id == id; });
                const auto& bytes = files[i];
                if (bytes && register_face(*bytes, segment.alias)) {
                    registered = true;
                    // Each rule's declared weight range decides where Chromium
                    // synthesizes bold, so the alias carries the range of
                    // every rule of this family and segment that names the
                    // file. Another family may bind the same file with a
                    // different range.
                    for (const auto& rule : ir.font_family_assets) {
                        if (rule.asset_id != id || lowered(rule.family) != key ||
                            rule.unicode_range != segment.unicode_range)
                            continue;
                        vellum::canvas::declare_font_face_weight_range(
                            segment.alias, rule.weight,
                            rule.weight_max > 0 ? rule.weight_max : rule.weight);
                    }
                } else if (options.diagnostics_out != nullptr) {
                    ImportDiagnostic d;
                    d.severity = ImportDiagnosticSeverity::warning;
                    d.code = "font-asset-unavailable";
                    d.kind = ImportDiagnosticKind::unresolved_asset;
                    const auto& why = reasons[i].empty() ? std::string("it could not be registered")
                                                          : reasons[i];
                    d.message = "shipped font " + id + " for '" + face->family +
                                "' could not be read or registered (" + why +
                                "); text naming it falls back to the host's faces";
                    options.diagnostics_out->push_back(std::move(d));
                }
            }
            if (!registered)
                continue;
            if (!stack.empty())
                stack += ", ";
            stack += "\"" + segment.alias + "\"";
        }
        if (!stack.empty())
            aliases.emplace(key, std::move(stack));
    }
    if (!aliases.empty())
        rewrite_tree(ir.root, aliases);
    return ir;
}

} // namespace vellum::view
