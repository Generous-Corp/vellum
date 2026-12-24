// Clipboard for the browser.
//
// A page cannot read the system clipboard synchronously. Writes go to it
// through navigator.clipboard. Reads return the text last written here or last
// delivered by a paste event, which is when the browser hands over the system
// clipboard. The listener is installed when the module starts: installed by the
// first call here, it would miss the paste that led to that call.
//
// Binary data has no synchronous browser equivalent, so those calls report
// failure.

#include <vellum/platform/clipboard.hpp>

#include <emscripten/em_js.h>

#include <cstddef>
#include <optional>
#include <string>
#include <vector>

// clang-format off
EM_JS(void, vellum_clipboard_install, (), {
    if (Module.__vellumClipboardInstalled) return;
    Module.__vellumClipboardInstalled = true;
    Module.__vellumClipboardText = "";
    if (typeof document === "undefined") return;
    // Capture phase: the text must be current before any paste handler runs.
    document.addEventListener("paste", function(event) {
        var text = event.clipboardData ? event.clipboardData.getData("text") : null;
        if (text != null) Module.__vellumClipboardText = text;
    }, true);
});

EM_JS(void, vellum_clipboard_write, (const char* text), {
    var value = UTF8ToString(text);
    Module.__vellumClipboardText = value;
    // The browser may refuse the write; paste inside the page still works.
    if (navigator.clipboard && navigator.clipboard.writeText)
        navigator.clipboard.writeText(value).catch(function() {});
});

// The text's length in UTF-8, without a terminator.
EM_JS(int, vellum_clipboard_size, (), {
    return lengthBytesUTF8(Module.__vellumClipboardText);
});

EM_JS(void, vellum_clipboard_read, (char* buffer, int capacity), {
    stringToUTF8(Module.__vellumClipboardText, buffer, capacity);
});
// clang-format on

EM_JS_DEPS(vellum_clipboard, "$UTF8ToString,$lengthBytesUTF8,$stringToUTF8");

namespace vellum::platform {

namespace {
[[maybe_unused]] const bool installed_at_start = (vellum_clipboard_install(), true);
} // namespace

bool Clipboard::set_text(const std::string& text) {
    vellum_clipboard_install();
    vellum_clipboard_write(text.c_str());
    return true;
}

std::optional<std::string> Clipboard::get_text() {
    vellum_clipboard_install();
    const int size = vellum_clipboard_size();
    if (size == 0)
        return std::nullopt;
    std::string text(static_cast<std::size_t>(size), '\0');
    // The terminator lands on the string's own.
    vellum_clipboard_read(text.data(), size + 1);
    return text;
}

bool Clipboard::has_text() { return get_text().has_value(); }

bool Clipboard::set_data(const std::string&, const std::vector<uint8_t>&) { return false; }

std::optional<std::vector<uint8_t>> Clipboard::get_data(const std::string&) {
    return std::nullopt;
}

} // namespace vellum::platform
