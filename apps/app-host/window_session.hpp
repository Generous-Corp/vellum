#pragma once

#include "component_registry.hpp"

#include <vellum/authoring/js_application.hpp>
#include <vellum/graphics/pointer_router.hpp>

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <map>
#include <memory>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace vellum::authoring::application_json {
class Value;
}

namespace vellum::app_host {

/// A key as the window reports it. `name` is "Enter", "Backspace" and the
/// like, or the one printable ASCII character the key types without its
/// modifiers. `code` tells keys apart while they are held.
struct KeyPress final {
    std::uint32_t code = 0;
    std::string name;
    graphics::PointerModifiers modifiers;
    bool repeat = false;
};

/// A running application behind a window: what a click, a key or typed text
/// does, and when its timers run. The window itself only forwards its events
/// and draws `scene()`, so all of this runs in a test without one.
///
/// Every call that can run the application's code returns false and sets
/// `error` when that code fails. The session stays usable.
class WindowSession final {
public:
    /// Starts `bundle` with its components and the state `state_file` holds.
    [[nodiscard]] static std::unique_ptr<WindowSession> create(
        std::string_view bundle, const authoring::JsApplicationOptions& options,
        const std::vector<ComponentModuleSpec>& components,
        const std::filesystem::path& state_file, std::string* error);

    WindowSession(const WindowSession&) = delete;
    WindowSession& operator=(const WindowSession&) = delete;

    /// What to draw. The frame driver advances its clock.
    [[nodiscard]] graphics::Scene& scene() noexcept { return rendered_.scene; }
    [[nodiscard]] const authoring::RenderedApplication& rendered() const noexcept {
        return rendered_;
    }
    /// Whether the scene changed since the last call.
    [[nodiscard]] bool take_changed() noexcept { return std::exchange(changed_, false); }

    /// The main button. Presses what is topmost at `at`. A text field there takes the focus;
    /// anything else, or nothing, clears it.
    [[nodiscard]] bool pointer_down(graphics::Point at, graphics::PointerModifiers modifiers,
                                    std::string* error);
    [[nodiscard]] bool pointer_move(graphics::Point at, graphics::PointerModifiers modifiers,
                                    std::string* error);
    [[nodiscard]] bool pointer_up(graphics::Point at, graphics::PointerModifiers modifiers,
                                  std::string* error);
    [[nodiscard]] bool pointer_wheel(graphics::Point at, graphics::Point delta,
                                     graphics::PointerModifiers modifiers, std::string* error);
    /// The pointer left the window. A held button keeps its target.
    [[nodiscard]] bool pointer_leave(std::string* error);

    /// Edits the focused field, or sends a printable key to the application.
    [[nodiscard]] bool key_down(const KeyPress& key, std::string* error);
    [[nodiscard]] bool key_up(std::uint32_t code, std::string* error);
    /// Replaces the composition, or else the selection, of the focused field.
    [[nodiscard]] bool insert_text(std::string_view text, std::string* error);
    /// Shows `text` as an unfinished composition with the cursor after its
    /// first `cursor` characters. An input method clears the composition
    /// before it types the result, so an empty one ends at the next `advance`.
    [[nodiscard]] bool compose(std::string_view text, std::size_t cursor, std::string* error);
    /// The window lost the keyboard: held keys and buttons are let go.
    [[nodiscard]] bool focus_lost(std::string* error);

    /// Runs the timers and replies that are due after `milliseconds` more.
    [[nodiscard]] bool advance(std::uint64_t milliseconds, std::string* error);

    /// The field that receives text, or null.
    [[nodiscard]] const authoring::TextInputControl* focused_input() const;
    /// Its selection, in UTF-16 units.
    [[nodiscard]] std::size_t selection_start() const noexcept { return start_; }
    [[nodiscard]] std::size_t selection_end() const noexcept { return end_; }
    [[nodiscard]] bool composing() const noexcept { return composing_; }

private:
    WindowSession();
    bool deliver(const std::vector<graphics::PointerEvent>& events, std::string* error);
    bool finish(std::string* error);
    bool send(const std::string& action, const authoring::application_json::Value& payload,
              std::string* error);
    bool replace(std::size_t start, std::size_t end, const std::string& text, std::string* error);
    bool publish_selection(std::string* error);
    void follow_changed_text(const std::string& typed);
    void follow_application(const authoring::TextInputControl& input);
    bool edit(const std::string& key, std::string* error);
    bool end_composition(std::string* error);
    bool release_keys(std::string* error);
    bool send_key(const std::string& action, const std::string& name, std::string* error);

    std::unique_ptr<authoring::JsApplication> application_;
    ComponentRegistry components_;
    authoring::RenderedApplication rendered_;
    std::filesystem::path state_file_;
    graphics::PointerRouter pointer_;
    std::string focused_;
    std::size_t start_ = 0;
    std::size_t end_ = 0;
    /// The composition's range, inside `composing_`.
    std::size_t mark_start_ = 0;
    std::size_t mark_end_ = 0;
    bool composing_ = false;
    bool changed_ = true;
    /// Held keys: their name and the action their release sends.
    std::map<std::uint32_t, std::pair<std::string, std::string>> held_;
};

}  // namespace vellum::app_host
