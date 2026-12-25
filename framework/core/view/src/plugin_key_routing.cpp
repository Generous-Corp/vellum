#include <vellum/view/plugin_key_routing.hpp>

#include <vellum/view/modal.hpp>
#include <vellum/view/overlay_dismissal.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/script_event_dispatch.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#include <cstddef>

namespace vellum::view {
namespace {

constexpr std::uint16_t kCommandOrControl = kModCtrl | kModMeta | kModCmd;

// The topmost ModalOverlay on screen under `view`, or nullptr. Topmost = last
// child wins, depth first, as it is painted; a hidden subtree is not on screen.
ModalOverlay* topmost_modal_overlay(View* view) {
    if (view == nullptr || !view->visible()) return nullptr;
    for (std::size_t i = view->child_count(); i > 0; --i)
        if (ModalOverlay* modal = topmost_modal_overlay(view->child_at(i - 1))) return modal;
    return dynamic_cast<ModalOverlay*>(view);
}

// The dialog on screen under `root`, or nullptr. A dialog is what the framework
// already treats as modal for pointer input: a ModalOverlay, or the active
// claimed overlay whose accessible role is dialog (role="dialog" or
// role="alertdialog" in a scripted UI). A claimed popover with any other role
// is a menu for keyboard purposes.
View* open_modal_dialog(View& root) {
    if (ModalOverlay* modal = topmost_modal_overlay(&root)) return modal;
    auto* state = root.existing_interaction();
    View* overlay = state != nullptr ? state->active_overlay : nullptr;
    if (overlay == nullptr || overlay->access_role() != View::AccessRole::dialog) return nullptr;
    View* top = overlay;
    for (View* v = overlay; v != nullptr; v = v->parent()) {
        if (!v->visible()) return nullptr;
        top = v;
    }
    return top == &root ? overlay : nullptr;
}

bool is_inside(View* view, View* ancestor) {
    for (View* v = view; v != nullptr; v = v->parent())
        if (v == ancestor) return true;
    return false;
}

// A focused view that takes typed text or navigation keys, or nullptr.
View* key_input_focus(View& root) {
    View* focus = focused_input_under_root(root);
    if (focus == nullptr) return nullptr;
    return focus->accepts_text_input() || focus->accepts_navigation_input() ? focus : nullptr;
}

void move_focus(View& root, View& scope, View* from, std::uint16_t modifiers) {
    View* next = (modifiers & kModShift) != 0 ? View::focus_prev(scope, from)
                                              : View::focus_next(scope, from);
    if (next != nullptr) transfer_input_focus(root, next, FocusCause::keyboard);
}

} // namespace

View* plugin_key_focus(View& root) {
    View* fv = View::focused_input_;
    for (View* v = fv; v != nullptr; v = v->parent())
        if (v == &root)
            return fv;
    return nullptr;
}

bool is_plugin_navigation_key(KeyCode key, std::uint16_t modifiers) {
    constexpr std::uint16_t kChordModifiers = kModCtrl | kModAlt | kModMeta | kModCmd;
    if ((modifiers & kChordModifiers) != 0)
        return false;
    return key == KeyCode::left || key == KeyCode::right || key == KeyCode::up ||
           key == KeyCode::down || key == KeyCode::home || key == KeyCode::end_ ||
           key == KeyCode::enter || key == KeyCode::escape;
}

PluginKeyDisposition route_plugin_key(View& root, const PluginKeyOffer& offer) {
    if (root.drop_stopped_input()) return PluginKeyDisposition::forward_to_host;
    const KeyEvent& ke = offer.key;

    // 1. An open overlay owns Escape, focus or no focus.
    if (ke.key == KeyCode::escape && ke.is_down) {
        if (route_escape_to_active_overlay(root, ke.modifiers, ke.is_repeat) !=
            OverlayEscapeResult::none) {
            return PluginKeyDisposition::consumed;
        }
    }

    // 2. The focused view — asked, never assumed.
    if (View* fv = plugin_key_focus(root); fv != nullptr) {
        const bool takes_text = fv->accepts_text_input();
        if (!takes_text && fv->accepts_navigation_input()) {
            // Outside the bounded set the widget is not even offered the key,
            // so it cannot consume transport by accident.
            if (!is_plugin_navigation_key(ke.key, ke.modifiers))
                return PluginKeyDisposition::forward_to_host;
            // The widget answers; a scripted document that claimed navigation
            // focus is offered the key by the seam afterwards (it needs the
            // seam's own per-press de-duplication, so it is not policy).
            return vellum::view::deliver_key_event(*fv, ke) ? PluginKeyDisposition::consumed
                                                          : PluginKeyDisposition::forward_to_host;
        } else if (takes_text) {
            // A text field sees every key, because any printable character is
            // its content. Command handling (arrows, ⌘Z, ⌘A, Backspace) runs
            // first and its RETURN VALUE is the answer — a key it handled as a
            // command must not also be inserted as text.
            if (vellum::view::deliver_key_event(*fv, ke))
                return PluginKeyDisposition::consumed;
            // It declined. A chord or a function key is not text, so there is
            // nothing left for the FIELD to do with it — but the editor's own
            // shortcut layer has not been asked yet, so fall through to it
            // rather than deciding here. Anything that could still be text is
            // the field's, and goes to the platform's insertion path.
            constexpr std::uint16_t kChordModifiers = kModCtrl | kModMeta | kModCmd;
            if ((ke.modifiers & kChordModifiers) == 0 && !offer.is_function_key)
                return PluginKeyDisposition::insert_as_text;
        }
        // Focused, but neither text nor navigation: it holds the slot without
        // claiming the keyboard. Offer the key and honor the answer.
        else if (vellum::view::deliver_key_event(*fv, ke))
            return PluginKeyDisposition::consumed;
    }

    // 3. The framework-level hook sees only what the focused view declined,
    //    and only when the seam owns that offer for this press.
    if (offer.offer_global_hook && root.on_global_key && root.on_global_key(ke))
        return PluginKeyDisposition::consumed;

    // 4. Nobody claimed it. The host owns the keyboard by default.
    return PluginKeyDisposition::forward_to_host;
}

bool editor_needs_keyboard(View& root) {
    if (root.drop_stopped_input()) return false;
    return key_input_focus(root) != nullptr || root_overlay_owns_keyboard(root);
}

bool text_field_owns_keys(View& root) {
    View* focus = focused_input_under_root(root);
    if (focus == nullptr || !focus->accepts_text_input()) return false;
    View* dialog = open_modal_dialog(root);
    return dialog == nullptr || is_inside(focus, dialog);
}

View* dialog_holding_keys(View& root) {
    View* dialog = open_modal_dialog(root);
    if (dialog == nullptr) return nullptr;
    // A menu or navigation view inside the dialog takes the menu rule while it
    // is open. One behind the dialog is inert and never takes the keys.
    // active_popup_in answers for the whole tree, so check containment here.
    View* focus = focused_input_under_root(root);
    if (is_inside(ComboBox::active_popup_in(root), dialog) ||
        (focus != nullptr && !focus->accepts_text_input() && focus->accepts_navigation_input() &&
         is_inside(focus, dialog)))
        return nullptr;
    return dialog;
}

bool is_modal_dialog_key(KeyCode key, std::uint16_t modifiers) {
    if ((modifiers & (kCommandOrControl | kModAlt)) != 0) return false;
    return key == KeyCode::tab || key == KeyCode::space || key == KeyCode::enter ||
           key == KeyCode::escape || key == KeyCode::left || key == KeyCode::right ||
           key == KeyCode::up || key == KeyCode::down;
}

bool editor_keeps_key(View& root, KeyCode key, std::uint16_t modifiers) {
    if (text_field_owns_keys(root)) return (modifiers & kCommandOrControl) == 0;
    if (dialog_holding_keys(root) != nullptr) return is_modal_dialog_key(key, modifiers);
    return is_plugin_navigation_key(key, modifiers);
}

bool route_modal_key(View& root, const KeyEvent& key, const std::function<bool()>& editor_open) {
    View* dialog = dialog_holding_keys(root);
    if (dialog == nullptr) return false;
    const bool is_tab =
        key.key == KeyCode::tab && (key.modifiers & (kCommandOrControl | kModAlt)) == 0;
    View* current = focused_input_under_root(root);
    const bool in_dialog = is_inside(current, dialog);
    if (!is_tab) return !in_dialog && key.key != KeyCode::escape;
    View* from = nullptr;
    if (in_dialog) {
        ViewCapture offered;
        offered.set(current);
        const bool handled = deliver_key_event(*current, key);
        if (!editor_open() || handled) return true;
        // The control's handler may have moved the focus itself, or removed the
        // control (another view may now live at its address). Compare by
        // identity, not address: an explicit move stands, and a removed control
        // is never touched again.
        View* still = offered.live_in(root);
        View* after = focused_input_under_root(root);
        if (after != nullptr && after != still) return true;
        dialog = dialog_holding_keys(root);
        if (dialog == nullptr) return true;
        from = after != nullptr && is_inside(after, dialog) ? after : nullptr;
    }
    move_focus(root, *dialog, from, key.modifiers);
    return true;
}

PluginKeyDisposition route_editor_key(View& root, const PluginKeyOffer& offer,
                                      const std::function<bool()>& editor_open,
                                      bool shares_keyboard) {
    if (root.drop_stopped_input()) return PluginKeyDisposition::forward_to_host;
    const KeyEvent& key = offer.key;
    if (!key.is_down) {
        if (root.on_global_key) root.on_global_key(key);
        if (editor_open())
            if (View* focus = focused_input_under_root(root)) deliver_key_event(*focus, key);
        return PluginKeyDisposition::consumed;
    }

    PluginKeyOffer with_hook = offer;
    with_hook.offer_global_hook = true;
    const bool text = text_field_owns_keys(root);
    const bool kept = editor_keeps_key(root, key.key, key.modifiers);
    if (!kept && (shares_keyboard || (key.modifiers & kCommandOrControl) != 0)) {
        if ((key.modifiers & kCommandOrControl) == 0) return PluginKeyDisposition::forward_to_host;
        // A chord: the text field's own commands, then the editor's shortcuts,
        // then the scripts, which only listen.
        const bool taken = text ? route_plugin_key(root, with_hook) == PluginKeyDisposition::consumed
                                : root.on_global_key && root.on_global_key(key);
        if (taken || !editor_open()) return PluginKeyDisposition::consumed;
        script_events::dispatch_global_key(static_cast<int>(key.key), key.modifiers, true);
        return PluginKeyDisposition::forward_to_host;
    }

    if ((kept && route_modal_key(root, key, editor_open)) || !editor_open())
        return PluginKeyDisposition::consumed;
    // A scripted document that claimed navigation answers for its own root
    // before any other script hears the key.
    if (root.accepts_navigation_input() && root.on_navigation_key && root.on_navigation_key(key))
        return PluginKeyDisposition::consumed;
    if (!editor_open()) return PluginKeyDisposition::consumed;
    script_events::dispatch_global_key(static_cast<int>(key.key), key.modifiers, true);
    if (!editor_open()) return PluginKeyDisposition::consumed;

    const PluginKeyDisposition answer = route_plugin_key(root, with_hook);
    if (!editor_open()) return PluginKeyDisposition::consumed;
    if (key.key == KeyCode::tab && answer != PluginKeyDisposition::consumed) {
        move_focus(root, root, focused_input_under_root(root), key.modifiers);
        return PluginKeyDisposition::consumed;
    }
    return text ? answer : PluginKeyDisposition::consumed;
}

bool end_editor_key_input(View& root) {
    if (root.drop_stopped_input()) return false;
    View* focus = key_input_focus(root);
    if (focus == nullptr) return false;
    focus->release_input_focus();
    focus->on_focus_changed(false);
    return true;
}

} // namespace vellum::view
