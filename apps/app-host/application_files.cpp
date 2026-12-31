#include "application_files.hpp"

#include "application_json.hpp"

#include <vellum/graphics/image_asset.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>

#include <cstdint>
#include <fstream>
#include <optional>
#include <random>
#include <sstream>
#include <string_view>
#include <system_error>
#include <vector>

namespace vellum::app_host {
namespace {

namespace json = authoring::application_json;

constexpr std::size_t kMaximumStateBytes = 16U * 1024U * 1024U;

/// Standard base64 with its padding and nothing else in it.
std::optional<std::vector<std::uint8_t>> decode_base64(std::string_view text) {
    if (text.size() % 4U != 0U) return std::nullopt;
    std::size_t padding = 0;
    while (padding < 2U && padding < text.size() && text[text.size() - 1U - padding] == '=') ++padding;
    std::vector<std::uint8_t> output;
    output.reserve(text.size() / 4U * 3U);
    std::uint32_t group = 0;
    for (std::size_t index = 0; index < text.size(); ++index) {
        const char c = text[index];
        std::uint32_t digit = 0;
        if (c >= 'A' && c <= 'Z') digit = static_cast<std::uint32_t>(c - 'A');
        else if (c >= 'a' && c <= 'z') digit = static_cast<std::uint32_t>(c - 'a') + 26U;
        else if (c >= '0' && c <= '9') digit = static_cast<std::uint32_t>(c - '0') + 52U;
        else if (c == '+') digit = 62U;
        else if (c == '/') digit = 63U;
        else if (index < text.size() - padding) return std::nullopt;
        group = group << 6U | digit;
        if (index % 4U != 3U) continue;
        output.push_back(static_cast<std::uint8_t>(group >> 16U));
        output.push_back(static_cast<std::uint8_t>(group >> 8U));
        output.push_back(static_cast<std::uint8_t>(group));
        group = 0;
    }
    output.resize(output.size() - padding);
    return output;
}

/// Writes beside `path` first and then takes its place.
bool replace_file(const std::filesystem::path& path, std::string_view contents) {
    std::error_code failure;
    auto temporary = path;
    temporary += "." + std::to_string(std::random_device{}()) + ".tmp";
    {
        std::ofstream file(temporary, std::ios::binary | std::ios::trunc);
        // Before the contents arrive, so they are never more visible than they were.
        const auto existing = std::filesystem::status(path, failure);
        if (!failure && std::filesystem::is_regular_file(existing)) {
            std::filesystem::permissions(temporary, existing.permissions(), failure);
        }
        file.write(contents.data(), static_cast<std::streamsize>(contents.size()));
        file.close();
        if (file) {
            std::filesystem::rename(temporary, path, failure);
            if (!failure) return true;
        }
    }
    std::filesystem::remove(temporary, failure);
    return false;
}

bool read_state_file(const std::filesystem::path& path, std::string& output, std::string* error) {
    if (path.empty() || !std::filesystem::exists(path)) return true;
    std::error_code failure;
    if (!std::filesystem::is_regular_file(path, failure) || failure ||
        std::filesystem::file_size(path, failure) > kMaximumStateBytes || failure) {
        if (error) *error = "persisted state is not a regular file within 16 MiB";
        return false;
    }
    if (read_file(path, output)) return true;
    if (error) *error = "could not read persisted state";
    return false;
}

}  // namespace

bool read_file(const std::filesystem::path& path, std::string& output) {
    std::ifstream input(path, std::ios::binary);
    std::ostringstream contents;
    contents << input.rdbuf();
    if (!input || contents.str().empty()) return false;
    output = contents.str();
    return true;
}

bool load_bundle_images(const std::filesystem::path& bundle,
                        authoring::JsApplicationOptions& options, std::string& error) {
    auto sidecar = bundle;
    sidecar += ".images.json";
    std::error_code failure;
    const auto size = std::filesystem::file_size(sidecar, failure);
    if (failure == std::errc::no_such_file_or_directory) return true;
    if (failure || size > 96U * 1024U * 1024U) {
        error = "could not read native bundle images within the encoded size limit";
        return false;
    }
    std::string text;
    json::Value images;
    if (!read_file(sidecar, text) || !json::parse(text, images) || !images.is_object()) {
        error = "native bundle image catalog must be a JSON object";
        return false;
    }
    std::size_t decoded_bytes = 0;
    for (const auto name : json::sorted_keys(images)) {
        const json::Value& encoded = images[name];
        const auto bytes = encoded.is_string() ? decode_base64(encoded.string()) : std::nullopt;
        if (!bytes) {
            error = "native bundle image is not base64";
            return false;
        }
        const auto dimensions = graphics::png_header_dimensions(*bytes);
        if (!dimensions ||
            !graphics::image_dimensions_fit(dimensions->width, dimensions->height) ||
            (decoded_bytes += std::size_t{dimensions->width} * dimensions->height * 4U) >
                graphics::kMaxImageBytes) {
            error = "native bundle image exceeds the decoded size limit or has an invalid header";
            return false;
        }
        if (!graphics::normalize_content_hash(name)) {
            error = "native bundle image key must be a SHA-256 content hash";
            return false;
        }
        auto asset = graphics::SkiaDawnSurface::decode_image_asset(*bytes, name, &error);
        if (!asset) return false;
        options.images.push_back(std::move(asset));
    }
    return true;
}

bool persist_state(authoring::JsApplication& application, const std::filesystem::path& path,
                   std::string* error) {
    if (path.empty()) return true;
    std::string snapshot;
    if (!application.snapshot_state(snapshot, error) || snapshot.size() > kMaximumStateBytes) {
        if (error && error->empty()) *error = "state snapshot exceeds 16 MiB";
        return false;
    }
    std::error_code failure;
    if (!path.parent_path().empty()) {
        std::filesystem::create_directories(path.parent_path(), failure);
    }
    if (failure) {
        if (error) *error = "could not create persisted state directory";
        return false;
    }
    if (replace_file(path, snapshot)) return true;
    if (error) *error = "could not atomically write persisted state";
    return false;
}

bool restore_persisted_state(authoring::JsApplication& application,
                             authoring::RenderedApplication& rendered,
                             const std::filesystem::path& path, std::string* error) {
    std::string snapshot;
    if (!read_state_file(path, snapshot, error)) return false;
    return snapshot.empty() || application.restore_state(snapshot, rendered, error);
}

}  // namespace vellum::app_host
