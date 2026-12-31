// The files of an application host, on whichever script engine and platform it
// uses. CMake builds this file against each of them.
#include "application_files.hpp"

#include <algorithm>
#include <fstream>
#include <iostream>
#include <memory>
#include <random>
#include <string>
#include <string_view>

namespace {

namespace files = vellum::app_host;
namespace fs = std::filesystem;
using vellum::authoring::JsApplication;
using vellum::authoring::JsApplicationOptions;
using vellum::authoring::RenderedApplication;

bool ok = true;

bool expect(bool condition, std::string_view message, std::string_view detail = {}) {
    if (!condition) {
        std::cerr << "FAILED: " << message << (detail.empty() ? "" : ": ") << detail << '\n';
        ok = false;
    }
    return condition;
}

// An application whose state is one text, shown as its only node.
constexpr std::string_view kBundle = R"JS(
let state = "start";
const tree = () => JSON.stringify({ protocol: "vellum.authoring-host.v1", tree: {
  type: "text", id: "state", style: { width: 100, height: 20 }, children: [
    { type: "text-run", id: "state/run", text: state.slice(0, 40), children: [] }] } });
globalThis.__vellum = {
  protocol: "vellum.authoring-host.v1", renderJSON: tree, pumpJSON: tree, isDirty: () => false,
  dispatchJSON(request) { state = JSON.parse(request).payload; return tree(); },
  snapshotStateJSON: () => JSON.stringify({ state }),
  restoreStateJSON(text) { state = JSON.parse(text).state; return tree(); },
};
)JS";

struct App final {
    std::unique_ptr<JsApplication> application;
    RenderedApplication rendered;
    std::string error;

    App() {
        application = JsApplication::create(kBundle, &error);
        expect(application != nullptr && application->render(rendered, &error), "the application starts", error);
    }
    void set(std::string_view state) {
        expect(application->dispatch("set", "\"" + std::string(state) + "\"", rendered, &error),
               "the state changes", error);
    }
    bool persist(const fs::path& path) { return files::persist_state(*application, path, &error); }
    bool restore(const fs::path& path) {
        return files::restore_persisted_state(*application, rendered, path, &error);
    }
    [[nodiscard]] std::string shown() const {
        const auto* node = vellum::graphics::find_node(rendered.scene, "state");
        return node == nullptr ? std::string() : node->text;
    }
    void refused(bool done, std::string_view reason, std::string_view message) const {
        expect(!done && error.find(reason) != std::string::npos, message, error);
    }
};

void write(const fs::path& path, std::string_view contents) {
    std::ofstream(path, std::ios::binary) << contents;
}

std::string read(const fs::path& path) {
    std::string contents;
    return files::read_file(path, contents) ? contents : std::string("unreadable");
}

std::ptrdiff_t entries(const fs::path& directory) {
    return std::distance(fs::directory_iterator(directory), fs::directory_iterator());
}

void state(const fs::path& root) {
    App app;
    expect(app.persist({}) && app.restore({}) && app.shown() == "start", "no path means no file", app.error);
    // Two missing directories, one with a name outside ASCII.
    const auto path = root / "new" / fs::path(u8"\u00e4\u65e5") / "state.json";
    expect(app.restore(path) && app.shown() == "start", "a missing file changes nothing", app.error);
    app.set("one");
    expect(app.persist(path) && read(path) == R"({"state":"one"})", "the state is written", app.error);
    fs::permissions(path, fs::perms::owner_read | fs::perms::owner_write);
    const auto permissions = fs::status(path).permissions();
    app.set("two");
    expect(app.persist(path) && read(path) == R"({"state":"two"})", "and replaced", app.error);
    expect(fs::status(path).permissions() == permissions, "with the permissions it had");
    expect(entries(path.parent_path()) == 1, "and nothing is left beside it");

    App next;
    expect(next.restore(path) && next.shown() == "two", "another run restores it", next.error);
    write(path, "{");
    expect(!next.restore(path) && !next.error.empty(), "a damaged file is refused");
    write(path, "");
    next.refused(next.restore(path), "could not read persisted state", "and so is an empty one");
    write(path, std::string(16U * 1024U * 1024U + 1U, ' '));
    next.refused(next.restore(path), "not a regular file within 16 MiB", "and one that is too large");

    const auto directory = root / "directory";
    fs::create_directories(directory / "content");
    next.refused(next.restore(directory), "not a regular file", "a directory holds no state");
    next.refused(next.persist(directory), "could not atomically write", "and is not replaced");
    expect(fs::exists(directory / "content"), "nor emptied");
    expect(entries(root) == 2, "and nothing is left beside it either");
    write(root / "file", "x");
    next.refused(next.persist(root / "file" / "state.json"), "could not create", "a file is no directory");
}

// A PNG of two by one pixels and its SHA-256.
constexpr std::string_view kPng =
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAABCAYAAAD0In+KAAAADklEQVR42mNQaPj/H4QBFHsFPaCR9roAAAAASUVORK5CYII=";
constexpr std::string_view kHash = "2857c9301052f39260ca1e40284bac4cd0df8f3d24b826d0a4fc1c994c80abb5";
// The headers of one with 16384 by 16384 pixels and one with 8193 by 1.
constexpr std::string_view kHuge = "iVBORw0KGgoAAAANSUhEUgAAQAAAAEAACAYAAACpyBCE";
constexpr std::string_view kWide = "iVBORw0KGgoAAAANSUhEUgAAIAEAAAABCAYAAACZiUte";

std::string catalog(std::string_view hash, std::string_view png) {
    return "{\"" + std::string(hash) + "\":\"" + std::string(png) + "\"}";
}

void images(const fs::path& root) {
    const auto bundle = root / "app.js";
    const auto sidecar = root / "app.js.images.json";
    JsApplicationOptions options;
    std::string error;
    expect(files::load_bundle_images(bundle, options, error) && options.images.empty(),
           "a bundle needs no images", error);
    write(sidecar, "{}");
    expect(files::load_bundle_images(bundle, options, error) && options.images.empty(),
           "and may name none", error);
    write(sidecar, catalog(kHash, kPng));
    expect(files::load_bundle_images(bundle, options, error) && options.images.size() == 1U &&
               options.images[0] != nullptr,
           "an image is loaded", error);

    const std::string png(kPng);
    const struct { std::string text; std::string_view reason; } refused[] = {
        {"[]", "must be a JSON object"},
        {"{", "must be a JSON object"},
        {"", "must be a JSON object"},
        {"{\"" + std::string(kHash) + "\":1}", "is not base64"},
        {catalog(kHash, png.substr(0, png.size() - 1U)), "is not base64"},
        {catalog(kHash, "\\n" + png.substr(1)), "is not base64"},
        {catalog(kHash, "=" + png.substr(1)), "is not base64"},
        {catalog(kHash, "-" + png.substr(1)), "is not base64"},
        {catalog(kHash, ""), "invalid header"},
        {catalog(kHash, "QUJD"), "invalid header"},
        {catalog(kHash, kHuge), "exceeds the decoded size limit"},
        {catalog(kHash, kWide), "exceeds the decoded size limit"},
        {catalog("name", kPng), "must be a SHA-256 content hash"},
        {catalog(std::string(64, '0'), kPng), "hash to"},
    };
    for (const auto& [text, reason] : refused) {
        options.images.clear();
        write(sidecar, text);
        expect(!files::load_bundle_images(bundle, options, error) && error.find(reason) != std::string::npos,
               reason, error + " for " + text.substr(0, 90));
        expect(options.images.empty(), "a refused image is not kept");
    }
}

}  // namespace

int main() {
    const auto root = fs::temp_directory_path() /
        ("vellum-application-files-" + std::to_string(std::random_device{}()));
    fs::create_directories(root);
    state(root);
    images(root);
    std::error_code ignored;
    fs::remove_all(root, ignored);
    return ok ? 0 : 1;
}
