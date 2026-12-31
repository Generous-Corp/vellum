#include "window_session.hpp"

#include "application_files.hpp"
#include "grapheme.hpp"
#include "headless.hpp"
#include "pointer_events.hpp"
#include "text_payload.hpp"
#include "text_semantics.hpp"

#include <algorithm>

namespace vellum::app_host {

using namespace text_payload;
using graphics::Point;
using graphics::PointerButton;
using graphics::PointerModifiers;

namespace {

constexpr std::size_t kMaximumTasks = 1024U;

/// The bytes of a range given in UTF-16 units. A range the text does not have
/// is its end, where typed text goes.
struct Range final {
    std::size_t from;
    std::size_t to;
    Range(const std::string& value, std::size_t start, std::size_t end)
        : from(value.size()), to(value.size()) {
        const auto first = byte_offset(value, start);
        const auto last = byte_offset(value, end);
        if (first && last && *first <= *last) from = *first, to = *last;
    }
};

std::size_t units(const std::string& value, std::size_t bytes) {
    return json::utf16_length(std::string_view(value).substr(0, bytes));
}

/// The bytes the first `count` characters of valid UTF-8 `value` take.
std::size_t character_bytes(std::string_view value, std::size_t count) {
    std::size_t index = 0;
    while (index < value.size()) {
        const bool starts = (static_cast<unsigned char>(value[index]) & 0xC0U) != 0x80U;
        if (starts && count-- == 0U) break;
        ++index;
    }
    return index;
}

}  // namespace

WindowSession::WindowSession()
    : pointer_([this](Point at, graphics::PointerTarget target) {
          return pick_pointer_target(rendered_, at, target);
      }) {}

std::unique_ptr<WindowSession> WindowSession::create(
    std::string_view bundle, const authoring::JsApplicationOptions& options,
    const std::vector<ComponentModuleSpec>& components, const std::filesystem::path& state_file,
    std::string* error) {
    std::unique_ptr<WindowSession> session(new WindowSession());
    session->state_file_ = state_file;
    session->application_ = authoring::JsApplication::create(bundle, options, error);
    if (!session->application_ || !load_components(components, session->components_, error) ||
        !session->application_->render(session->rendered_, error) ||
        !restore_persisted_state(*session->application_, session->rendered_, state_file, error) ||
        !session->components_.expand(session->rendered_.scene, error)) {
        return nullptr;
    }
    return session;
}

const authoring::TextInputControl* WindowSession::focused_input() const {
    return focused_.empty() ? nullptr : text_semantics::find_text_input(rendered_, focused_);
}

bool WindowSession::finish(std::string* error) {
    changed_ = true;
    return components_.expand(rendered_.scene, error) &&
           persist_state(*application_, state_file_, error);
}

bool WindowSession::send(const std::string& action, const json::Value& payload,
                         std::string* error) {
    return action.empty() ||
           (dispatch(*application_, rendered_, action, payload, error) && finish(error));
}

bool WindowSession::deliver(const std::vector<graphics::PointerEvent>& events,
                            std::string* error) {
    for (const auto& event : events) {
        const auto action = bound_action(rendered_, event.node_id, pointer_event_name(event.kind));
        if (action.empty()) continue;
        if (!application_->dispatch(action, pointer_payload(event), rendered_, error) ||
            !finish(error)) return false;
    }
    return true;
}

bool WindowSession::pointer_down(Point at, PointerModifiers modifiers, std::string* error) {
    if (!end_composition(error)) return false;
    if (const auto field = pick_text_input(rendered_, at)) {
        // Releasing a key runs the application, which can remove the field.
        if (!release_keys(error)) return false;
        const auto* input = text_semantics::find_text_input(rendered_, *field);
        if (input != nullptr && focused_ != *field) follow_application(*input);
        focused_ = input == nullptr ? std::string() : *field;
        return true;
    }
    focused_.clear();
    return deliver(pointer_.down(at, PointerButton::primary, modifiers), error);
}

bool WindowSession::pointer_move(Point at, PointerModifiers modifiers, std::string* error) {
    return deliver(pointer_.move(at, modifiers), error);
}

bool WindowSession::pointer_up(Point at, PointerModifiers modifiers, std::string* error) {
    return deliver(pointer_.up(at, PointerButton::primary, modifiers), error);
}

bool WindowSession::pointer_wheel(Point at, Point delta, PointerModifiers modifiers,
                                  std::string* error) {
    return deliver(pointer_.wheel(at, delta, modifiers), error);
}

bool WindowSession::pointer_leave(std::string* error) {
    return pointer_.captured() || deliver(pointer_.leave(), error);
}

bool WindowSession::focus_lost(std::string* error) {
    return end_composition(error) &&
           (!pointer_.captured() || deliver(pointer_.cancel(), error)) && release_keys(error);
}

bool WindowSession::send_key(const std::string& action, const std::string& name,
                             std::string* error) {
    return send(action, object({{"key", text(name)}, {"repeat", json::Value(false)},
                                {"source", text("keyboard")}}), error);
}

bool WindowSession::release_keys(std::string* error) {
    const auto held = std::exchange(held_, {});
    for (const auto& [code, key] : held) {
        if (!send_key(key.second, key.first, error)) return false;
    }
    return true;
}

bool WindowSession::key_down(const KeyPress& key, std::string* error) {
    if (focused_input() != nullptr) return end_composition(error) && edit(key.name, error);
    if (key.repeat || held_.contains(key.code)) return true;
    const auto& root = rendered_.scene.root.id;
    const auto down = bound_action(rendered_, root, "keyDown");
    const auto up = bound_action(rendered_, root, "keyUp");
    const auto& held = key.modifiers;
    if ((down.empty() && up.empty()) || key.name.size() != 1U || key.name.front() < ' ' ||
        key.name.front() > '~' || held.control || held.alt || held.meta) return true;
    held_.emplace(key.code, std::pair(key.name, up));
    return send_key(down, key.name, error);
}

bool WindowSession::key_up(std::uint32_t code, std::string* error) {
    const auto found = held_.find(code);
    if (found == held_.end()) return true;
    const auto [name, action] = found->second;
    held_.erase(found);
    return send_key(action, name, error);
}

bool WindowSession::publish_selection(std::string* error) {
    const auto* input = focused_input();
    return input == nullptr ||
           send(input->selection_change_action, object({{"selection", selection(start_, end_)}}),
                error);
}

/// The cursor stays where typing put it, unless the application changed the
/// text itself: then the application says where it is.
void WindowSession::follow_changed_text(const std::string& typed) {
    const auto* input = focused_input();
    if (input != nullptr && input->value != typed) follow_application(*input);
}

void WindowSession::follow_application(const authoring::TextInputControl& input) {
    start_ = input.selection_start;
    end_ = input.selection_end;
    composing_ = false;
}

bool WindowSession::replace(std::size_t start, std::size_t end, const std::string& inserted,
                            std::string* error) {
    const bool ending = std::exchange(composing_, false);
    const auto* input = focused_input();
    if (input == nullptr || input->change_action.empty()) return true;
    const Range range(input->value, start, end);
    const std::string next =
        input->value.substr(0, range.from) + inserted + input->value.substr(range.to);
    const std::size_t caret = units(next, range.from + inserted.size());
    const auto cursor = selection(caret, caret);
    if (!send(input->change_action,
              object({{"value", text(next)},
                      {"inputType", text(ending ? "insertCompositionText" : "insertText")},
                      {"selection", cursor}}), error)) return false;
    start_ = end_ = caret;
    input = focused_input();
    if (ending && input != nullptr &&
        !send(input->composition_end_action,
              object({{"text", text(inserted)}, {"value", text(next)}, {"selection", cursor}}),
              error)) return false;
    follow_changed_text(next);
    return publish_selection(error);
}

bool WindowSession::insert_text(std::string_view typed, std::string* error) {
    if (typed.empty() || !json::valid_utf8(typed)) return true;
    return composing_ ? replace(mark_start_, mark_end_, std::string(typed), error)
                      : replace(start_, end_, std::string(typed), error);
}

bool WindowSession::end_composition(std::string* error) {
    const auto* input = focused_input();
    if (!composing_ || input == nullptr) {
        composing_ = false;
        return true;
    }
    const Range mark(input->value, mark_start_, mark_end_);
    return replace(mark_start_, mark_end_, input->value.substr(mark.from, mark.to - mark.from),
                   error);
}

bool WindowSession::compose(std::string_view typed, std::size_t cursor, std::string* error) {
    const auto* input = focused_input();
    if (input == nullptr || input->change_action.empty() || !json::valid_utf8(typed) ||
        (typed.empty() && !composing_)) return true;
    const bool starting = !composing_;
    const std::string before = input->value;
    const Range range(before, starting ? start_ : mark_start_, starting ? end_ : mark_end_);
    const std::string next = before.substr(0, range.from) + std::string(typed) + before.substr(range.to);
    if (starting &&
        !send(input->composition_start_action,
              object({{"text", text("")}, {"value", text(before)},
                      {"selection", selection(units(before, range.from), units(before, range.to))}}),
              error)) return false;
    input = focused_input();
    if (input == nullptr) return true;
    const std::size_t caret = units(next, range.from + character_bytes(typed, cursor));
    if (!send(input->change_action,
              object({{"value", text(next)}, {"inputType", text("insertCompositionText")},
                      {"selection", selection(caret, caret)}}), error)) return false;
    composing_ = true;
    mark_start_ = units(next, range.from);
    mark_end_ = units(next, range.from + typed.size());
    start_ = end_ = caret;
    input = focused_input();
    if (input != nullptr &&
        !send(input->composition_update_action,
              object({{"text", text(typed)}, {"value", text(next)},
                      {"selection", selection(caret, caret)}}), error)) return false;
    follow_changed_text(next);
    return true;
}

bool WindowSession::edit(const std::string& key, std::string* error) {
    const auto* input = focused_input();
    if (input == nullptr) return true;
    const std::string value = input->value;
    Range range(value, start_, end_);
    const bool caret = range.from == range.to;
    const auto before = [&] { return range.from == 0U ? 0U : grapheme_step(value, range.from, false); };
    const auto after = [&] {
        return range.to == value.size() ? range.to : grapheme_step(value, range.to, true);
    };
    if (key == "Backspace" || key == "Delete") {
        if (caret && key == "Backspace") range.from = before();
        if (caret && key == "Delete") range.to = after();
        return range.from == range.to ||
               replace(units(value, range.from), units(value, range.to), {}, error);
    }
    std::size_t target = 0;
    if (key == "ArrowLeft") {
        target = caret ? before() : range.from;
    } else if (key == "ArrowRight") {
        target = caret ? after() : range.to;
    } else if (key == "End") {
        target = value.size();
    } else if (key == "Enter" || key == "Escape" || key == "ArrowUp" || key == "ArrowDown") {
        if (key == "Enter" && input->key_down_action.empty() && input->submit_action.empty())
            return true;
        if (!text_semantics::key_node(*application_, rendered_, std::string(focused_), key,
                                      "keyboard", error) ||
            !finish(error)) return false;
        if ((input = focused_input()) != nullptr) follow_application(*input);
        return true;
    } else if (key != "Home") {
        return true;
    }
    start_ = end_ = units(value, target);
    return publish_selection(error);
}

bool WindowSession::advance(std::uint64_t milliseconds, std::string* error) {
    if (composing_ && mark_start_ == mark_end_ && !end_composition(error)) return false;
    authoring::PumpResult result;
    return application_->pump(milliseconds, kMaximumTasks, rendered_, result, error) &&
           (!result.rendered || finish(error));
}

}  // namespace vellum::app_host
