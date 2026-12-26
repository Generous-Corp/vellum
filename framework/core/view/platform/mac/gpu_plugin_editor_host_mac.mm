#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/input_events.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/overlay_dismissal.hpp>
#include <vellum/view/modal.hpp>
#include <vellum/view/plugin_key_routing.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view_lifecycle.hpp>
#include <vellum/view/script_event_dispatch.hpp>
#include <vellum/view/accessibility.hpp>
#include <vellum/view/text_accessibility.hpp>
#include <vellum/view/window_host.hpp>
#include <vellum/view/continuous_frames.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/host_frame_pump.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/runtime/log.hpp>
#include <vellum/render/skia_surface.hpp>
#include <vellum/render/headless_surface.hpp>
// bundled_fonts.hpp holds sk_sp<SkTypeface> by value, so its destructor needs
// the complete type.
#include "include/core/SkTypeface.h"
#include <vellum/canvas/bundled_fonts.hpp>
#include <vellum/canvas/canvas.hpp>
#include <vellum/canvas/resource_counters.hpp>
#include <vellum/platform/main_thread.hpp>
#include <vellum/canvas/skia_canvas.hpp>
#include <vellum/view/widgets.hpp>
#include <vellum/render/frame_trace_adapter.hpp>
#include <vellum/runtime/trace.hpp>
#include "mac_gpu_host_config.h"
#include "window_host_mac_internal.hpp"
#include "window_host_mac_metal_view.h"

#import <Cocoa/Cocoa.h>
#import <QuartzCore/QuartzCore.h>
#include "include/core/SkCanvas.h"
#include "include/core/SkMilestone.h"
#include "include/core/SkColorSpace.h"
#include "include/core/SkImageInfo.h"
#include "include/core/SkSurface.h"
#include <set>
#include <utility>
#include <objc/runtime.h>
#include <objc/message.h>
#include <algorithm>
#include <cassert>
#include <mutex>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <string>
#include <system_error>
#include <thread>
#include <vector>

// The macOS device layer is gpu-runtime's. Declared in its private
// detail/editor_dawn_procs.hpp.
namespace gpu_runtime {
bool ensure_editor_dawn_procs(std::string* error);
}

// Provided by the accessibility units compiled into this image: the window-host
// element tree and the painted-text element lookup.
namespace vellum::view {
NSArray* build_accessibility_elements(View& root, NSView* host);
}
extern "C" NSArray* vellum_text_accessibility_elements_for_host_macos(const void* host);

namespace vellum::view::detail {
namespace {
class MacPluginViewHost;
Class host_class(bool shares_keyboard);
PluginEditorDisplayResolver g_display_resolver = nullptr;
PluginEditorDisplayInterval g_display_interval = nullptr;

// Mirrors the order build_accessibility_elements() walks: every descendant of
// the root, parents before children, keeping the views that pass the shared
// exposure gate. Each entry records whether the view and all its ancestors are
// visible and accessibility-exposed, so hidden subtrees stay out of the tree.
void collect_exposure_flags(const View& parent, bool parent_visible, std::vector<bool>& out) {
    for (std::size_t i = 0; i < parent.child_count(); ++i) {
        const View* child = parent.child_at(i);
        const bool visible = parent_visible && child->visible() && child->access_hidden() != "true";
        if (is_accessibility_element(*child)) out.push_back(visible);
        collect_exposure_flags(*child, visible, out);
    }
}

NSArray* editor_accessibility_children(VellumMirrorView* host) {
    NSMutableArray* children = [NSMutableArray array];
    if (host.isHiddenOrHasHiddenAncestor ||
        (host.rootView && (!host.rootView->visible() || host.rootView->access_hidden() == "true")))
        return children;

    // Start at the class that supplied the inherited implementation, not at the
    // runtime subclass (Metal hosts inherit this override too).
    objc_super parent{host, class_getSuperclass([VellumMirrorView class])};
    auto inherited_children = reinterpret_cast<NSArray* (*)(objc_super*, SEL)>(objc_msgSendSuper);
    for (id child in inherited_children(&parent, @selector(accessibilityChildren))) {
        if ([child isKindOfClass:[NSView class]] && [(NSView*)child isHiddenOrHasHiddenAncestor])
            continue;
        [children addObject:child];
    }
    if (View* root = host.rootView) {
        NSArray* elements = build_accessibility_elements(*root, host);
        std::vector<bool> shown;
        collect_exposure_flags(*root, root->visible() && root->access_hidden() != "true", shown);
        const bool aligned = shown.size() == elements.count;
        for (NSUInteger i = 0; i < elements.count; ++i) {
            if (!aligned || !shown[i]) continue;
            [elements[i] setAccessibilityParent:host];
            [children addObject:elements[i]];
        }
    }
    // Painted text is registered apart from the view tree; without this merge a
    // screen reader never reaches it.
    if (!host.rootView || !host.rootView->visible() || host.rootView->access_hidden() == "true")
        return children;
    for (NSAccessibilityElement* element in vellum_text_accessibility_elements_for_host_macos((__bridge const void*)host)) {
        [element setAccessibilityParent:host];
        [children addObject:element];
    }
    return children;
}

// CPU and Metal hosts share the accessibility methods installed on their
// common view class on the main thread.
void add_method(Class cls, SEL selector, const char* return_type, id block) {
    char types[8];
    std::snprintf(types, sizeof types, "%s@:", return_type);
    class_addMethod(cls, selector, imp_implementationWithBlock(block), types);
}

// Same, for a method that takes arguments: `types` is the full encoding.
// Keeps an Objective-C receiver alive until the end of the enclosing scope. An
// input method calls into plug-in code, which may close the editor and so
// release the view's last owner; the method then returns through a view that
// must still exist. The script and the views are kept as long (`EditorCallScope`).
namespace {
std::atomic<std::uint64_t> text_warms{0};
std::atomic<std::uint64_t> host_classes{0};
std::atomic<std::uint64_t> accessibility_installs{0};
std::atomic<std::uint64_t> cpu_layer_stores{0};

struct ScopedKeepAlive {
#if __has_feature(objc_arc)
    explicit ScopedKeepAlive(id object) : object_(object) {}
    __strong id object_;
#else
    explicit ScopedKeepAlive(id object) : object_([object retain]) {}
    ~ScopedKeepAlive() { [object_ release]; }
    id object_;
#endif
    vellum::view::EditorCallScope call_;
    ScopedKeepAlive(const ScopedKeepAlive&) = delete;
    ScopedKeepAlive& operator=(const ScopedKeepAlive&) = delete;
};

// The retained layers of every CPU-painted editor in this image, for the CPU
// raster path only (a GPU editor's layers live in its SkiaSurface's own
// store): the cached pixels of View::set_raster_cached() views and of
// cacheable Canvas::begin_layer() layers. One store for the image's lifetime,
// so a cached layer is reused on later frames and by an editor opened later,
// which finds its handle still valid instead of rasterizing the content again.
// Its LRU budget, a count of layers, bounds what it keeps. The store is not
// synchronized: it is used on the main thread only, like every paint.
const std::shared_ptr<canvas::SkiaCanvas::RetainedLayerStore>& cpu_retained_layers() {
    assert([NSThread isMainThread]);
    static const auto store = [] {
        auto layers = canvas::SkiaCanvas::create_retained_layer_store();
        cpu_layer_stores.fetch_add(1, std::memory_order_relaxed);
        return layers;
    }();
    return store;
}
} // namespace

void add_typed_method(Class cls, SEL selector, const std::string& types, id block) {
    class_addMethod(cls, selector, imp_implementationWithBlock(block), types.c_str());
}

void install_view_accessibility() {
    Class cls = [VellumMirrorView class];
    add_method(cls, @selector(isAccessibilityElement), @encode(BOOL), ^BOOL(id) { return YES; });
    add_method(cls, @selector(accessibilityRole), @encode(id), ^NSAccessibilityRole(id) {
        return NSAccessibilityGroupRole;
    });
    add_method(cls, @selector(accessibilityLabel), @encode(id), ^NSString*(NSView* host) {
        NSString* title = host.window.title;
        return title.length > 0 ? title : @"UI";
    });
    add_method(cls, @selector(accessibilityChildren), @encode(id), ^NSArray*(VellumMirrorView* host) {
        return editor_accessibility_children(host);
    });
}



// ── Keyboard ownership ───────────────────────────────────────────────────────
//
// An embedded editor shares the keyboard with its DAW. It takes first responder
// only while a text field, a navigation interaction or an overlay that owns
// Escape needs it; with nothing of that kind it stays out of the responder
// chain, so the host's own handling (transport, Musical Typing, accelerators)
// sees every key. Merely having a focused knob or button never qualifies.

View* focused_under(View* root) { return root ? focused_input_under_root(*root) : nullptr; }

bool text_input_focused(View* root) {
    View* focus = focused_under(root);
    return focus != nullptr && focus->accepts_text_input();
}

bool editor_should_hold_keyboard(View* root) {
    View* focus = focused_under(root);
    if (focus != nullptr && (focus->accepts_text_input() || focus->accepts_navigation_input()))
        return true;
    return root != nullptr && root_overlay_owns_keyboard(*root);
}

constexpr char kPriorResponderKey = 0;
// Set on a host's view while a frame waits for the view to be in a window.
constexpr char kPaintWaitsForWindowKey = 0;

// The editor view that is briefly handing first responder to the host's view in
// forward_key_to_host, or nil. That handoff is transient: that view's resign
// must not release its focused field. Scoped to the one view and restored on
// exit, so a nested handoff never clears an outer one's marker.
NSView* g_key_handoff_view = nil;

// The editor view whose key is being forwarded to the DAW right now, or nil.
// While the DAW handles the key the editor must not take the keyboard back on
// its own (a reentrant sync from a frame or a callback would); forward_key_to_host
// decides what happens to the keyboard once the DAW returns.
NSView* g_key_forwarding_view = nil;

// (editor view, key code) pairs whose press went to the DAW and whose release
// is still owed to it. The view is an identity only and is never dereferenced.
// A release follows its press, wherever the focus is by then: a Musical Typing
// key-down forwarded while a dialog held the keyboard must not meet an
// editor-owned key-up because a field was focused before the key came up.
std::set<std::pair<const void*, unsigned short>>& forwarded_presses() {
    static std::set<std::pair<const void*, unsigned short>> codes;
    return codes;
}

// The DAW has taken the keyboard from this editor view: every press it was
// forwarded is the DAW's now, release included, and none may route a later
// press of the same key past the editor.
void forget_forwarded_presses(NSView* host) {
    auto& presses = forwarded_presses();
    const void* id = (__bridge const void*)host;
    for (auto it = presses.begin(); it != presses.end();) {
        if (it->first == id) it = presses.erase(it);
        else ++it;
    }
}

struct KeyHandoff {
    explicit KeyHandoff(NSView* view) : prior(g_key_handoff_view) { g_key_handoff_view = view; }
    ~KeyHandoff() { g_key_handoff_view = prior; }
    NSView* prior;
};

// The host took the keyboard: end the input of a focused text field or
// navigation view so it does not take the keyboard straight back. The focus
// callback may close the editor, so the view is kept alive across it and the
// editor is checked again before the view is touched.
void end_editor_key_input(NSView* host) {
    CFAutorelease(CFRetain((__bridge CFTypeRef)host));
    objc_setAssociatedObject(host, &kPriorResponderKey, nil, OBJC_ASSOCIATION_RETAIN);
    forget_forwarded_presses(host);
    View* root = ((VellumMirrorView*)host).rootView;
    if (root == nullptr) return;
    View* focus = focused_under(root);
    if (focus == nullptr || (!focus->accepts_text_input() && !focus->accepts_navigation_input()))
        return;
    focus->release_input_focus();
    focus->on_focus_changed(false);
    if (((VellumMirrorView*)host).rootView != root) return;  // the callback closed the editor
    [host setNeedsDisplay:YES];
}

// The responder to restore is kept as an address only and never dereferenced:
// it is looked up again in the window's live view tree before use.
NSResponder* live_prior_responder(NSNumber* saved, NSWindow* win) {
    if (win.contentView == nil) return nil;
    const auto address = static_cast<uintptr_t>(saved.unsignedLongLongValue);
    // Handing the keyboard to nil makes the window the first responder, and a
    // window is the end of the responder chain: the host never sees the key.
    // Put it back inside the host's own chain instead.
    if (address == 0 || address == reinterpret_cast<uintptr_t>(win)) return win.contentView;
    NSMutableArray<NSView*>* stack = [NSMutableArray arrayWithObject:win.contentView];
    while (stack.count > 0) {
        NSView* v = stack.lastObject;
        [stack removeLastObject];
        if (reinterpret_cast<uintptr_t>(v) == address) return v;
        [stack addObjectsFromArray:v.subviews];
    }
    return win.contentView;
}

// Take the keyboard when the editor needs it and give it back when it does not.
// A frame (`from_frame`) only takes the keyboard for a focused text or
// navigation view. An open overlay alone never pulls it back from a host that
// moved it elsewhere (the overlay stays open after the resign); an input event
// inside the editor does.
void sync_key_focus(NSView* host, bool from_frame = false) {
    NSWindow* win = host.window;
    View* root = ((VellumMirrorView*)host).rootView;
    if (win == nil) return;
    View* focus = focused_under(root);
    const bool focus_needs_keys =
        focus != nullptr && (focus->accepts_text_input() || focus->accepts_navigation_input());
    if (g_key_forwarding_view == host) return;
    const bool wants = editor_should_hold_keyboard(root);
    if (from_frame && wants && !focus_needs_keys && win.firstResponder != host) return;
    if (wants && win.firstResponder != host) {
        objc_setAssociatedObject(host, &kPriorResponderKey,
            @(reinterpret_cast<uintptr_t>(win.firstResponder)), OBJC_ASSOCIATION_RETAIN);
        [win makeFirstResponder:host];
    } else if (!wants && win.firstResponder == host) {
        NSNumber* saved = objc_getAssociatedObject(host, &kPriorResponderKey);
        objc_setAssociatedObject(host, &kPriorResponderKey, nil, OBJC_ASSOCIATION_RETAIN);
        [win makeFirstResponder:live_prior_responder(saved, win)];
    }
}

// Hand a key this editor does not consume to the host. While the editor holds
// first responder the host's view must briefly hold it to see the key.
// Returns true when the host moved the keyboard to one of its own controls: the
// editor must then leave the keyboard there, even while an overlay is open.
bool forward_key_to_host(NSView* self, NSEvent* event, bool is_down) {
    static NSTimeInterval forwarding_timestamp = -1.0;
    NSView* host_view = self.superview;
    NSWindow* win = self.window;
    if (is_down) forwarded_presses().insert({(__bridge const void*)self, event.keyCode});
    else forwarded_presses().erase({(__bridge const void*)self, event.keyCode});
    if (win != nil && win.firstResponder == self && host_view != nil &&
        event.timestamp != forwarding_timestamp) {
        // Restored on every exit, including a DAW callback that unwinds.
        struct Scope {
            NSTimeInterval& slot;
            NSTimeInterval previous;
            NSView*& forwarding;
            NSView* previous_forwarding;
            ~Scope() { slot = previous; forwarding = previous_forwarding; }
        } scope{forwarding_timestamp, forwarding_timestamp, g_key_forwarding_view,
                g_key_forwarding_view};
        forwarding_timestamp = event.timestamp;
        g_key_forwarding_view = self;
        {
            const KeyHandoff handoff(self);
            [win makeFirstResponder:host_view];
        }
        if (is_down) [host_view keyDown:event]; else [host_view keyUp:event];
        // Take the keyboard back only if the host left it where the handoff put
        // it. A host that moved it to one of its own controls while handling the
        // key has taken the keyboard, as a click on a host control does.
        bool moved_away = false;
        if (self.superview != nil && self.window != nil) {
            if (self.window.firstResponder == host_view) {
                [self.window makeFirstResponder:self];
            } else if (self.window.firstResponder != self) {
                end_editor_key_input(self);
                moved_away = true;
            }
        }
        return moved_away;
    }
    NSResponder* next = self.nextResponder;
    if (next == nil) return false;
    if (is_down) [next keyDown:event]; else [next keyUp:event];
    return false;
}

bool is_command_or_control(NSEvent* event) {
    return (event.modifierFlags & (NSEventModifierFlagCommand | NSEventModifierFlagControl)) != 0;
}

// The topmost ModalOverlay on screen under `view`, or nullptr. Topmost = last
// child wins, depth first, as it is painted; a hidden subtree is not on screen.
ModalOverlay* topmost_modal_overlay(View* view) {
    if (view == nullptr || !view->visible()) return nullptr;
    for (std::size_t i = view->child_count(); i > 0; --i)
        if (ModalOverlay* modal = topmost_modal_overlay(view->child_at(i - 1))) return modal;
    return dynamic_cast<ModalOverlay*>(view);
}

// The modal dialog on screen under `root`, or nullptr. A dialog is what the
// framework already treats as modal for pointer input: a ModalOverlay, or the
// active claimed overlay whose accessible role is dialog (role="dialog" or
// role="alertdialog" in a scripted UI). A claimed popover with any other role
// is a menu for keyboard purposes.
View* open_modal_dialog(View* root) {
    if (root == nullptr) return nullptr;
    if (ModalOverlay* modal = topmost_modal_overlay(root)) return modal;
    auto* state = root->existing_interaction();
    View* overlay = state != nullptr ? state->active_overlay : nullptr;
    if (overlay == nullptr || overlay->access_role() != View::AccessRole::dialog) return nullptr;
    View* top = overlay;
    for (View* v = overlay; v != nullptr; v = v->parent()) {
        if (!v->visible()) return nullptr;
        top = v;
    }
    return top == root ? overlay : nullptr;
}

// The keys a modal dialog keeps: the user is working in it, so Tab and
// Shift-Tab move between its controls, Space and Enter press the focused one,
// Escape dismisses it and the arrows adjust or move. No chord is kept.
bool is_modal_dialog_key(KeyCode key, std::uint16_t modifiers) {
    constexpr std::uint16_t kChordModifiers = kModCtrl | kModAlt | kModMeta | kModCmd;
    if ((modifiers & kChordModifiers) != 0) return false;
    return key == KeyCode::tab || key == KeyCode::space || key == KeyCode::enter ||
           key == KeyCode::escape || key == KeyCode::left || key == KeyCode::right ||
           key == KeyCode::up || key == KeyCode::down;
}

// While the editor holds the keyboard, does it keep this key or hand it on?
//
// - A focused text field keeps every key except a Command or Control chord,
//   because any printable character is its content.
// - An open menu, list box or combo popup, or a scripted navigation claim,
//   keeps only the arrows, Home, End, Enter and Escape. It is a transient
//   choice, so Musical Typing, its octave and velocity keys, Tab and Space for
//   transport all go to the DAW while it is open. A navigation-set key belongs
//   to the open interaction even when it does not act on that key.
// - A modal dialog keeps Tab, Shift-Tab, Space, Enter, Escape and the arrows,
//   so keyboard users can move through and operate its controls. Every other
//   key, Musical Typing included, goes to the DAW. A menu opened inside the
//   dialog takes the menu rule while it is open.
// The modal dialog whose key rule applies now, or nullptr when a text field,
// an open menu or a navigation claim has the keyboard instead.
// The open dialog that governs the keyboard, or nullptr when an open menu or a
// focused navigation view has it instead. A text field inside the dialog still
// takes its own keys; only Tab is shared with the dialog (see handle_modal_key).
bool is_inside(View* view, View* ancestor) {
    for (View* v = view; v != nullptr; v = v->parent())
        if (v == ancestor) return true;
    return false;
}

View* dialog_holding_keys(View* root) {
    View* dialog = open_modal_dialog(root);
    if (dialog == nullptr) return nullptr;
    // A menu or navigation view inside the dialog takes the menu rule while
    // it is open. One behind the dialog is inert and never takes the keys.
    View* focus = focused_under(root);
    // active_popup_in answers for the whole tree, so check containment here.
    if (is_inside(ComboBox::active_popup_in(*root), dialog) ||
        (focus != nullptr && !focus->accepts_text_input() &&
         focus->accepts_navigation_input() && is_inside(focus, dialog)))
        return nullptr;
    return dialog;
}

// A focused text field owns the keys only when no dialog is open, or when the
// field is inside the dialog. A field left focused behind a dialog is inert,
// like the rest of the content behind it.
bool text_field_owns_keys(View* root) {
    if (!text_input_focused(root)) return false;
    View* dialog = open_modal_dialog(root);
    return dialog == nullptr || is_inside(focused_under(root), dialog);
}

View* modal_owning_keys(View* root) {
    if (root == nullptr || text_field_owns_keys(root)) return nullptr;
    return dialog_holding_keys(root);
}

bool editor_keeps_key(View* root, NSEvent* event) {
    if (text_field_owns_keys(root)) return !is_command_or_control(event);
    const KeyCode key = mac_geometry::key_code_from_ns(event.keyCode);
    const std::uint16_t mods = mac_geometry::modifiers_from_ns_flags(event.modifierFlags);
    if (modal_owning_keys(root) != nullptr) return is_modal_dialog_key(key, mods);
    return is_plugin_navigation_key(key, mods);
}

// A key the editor keeps while a dialog is open.
//
// - Tab and Shift-Tab: the focused control inside the dialog (a text field
//   included) is offered the key first; if it declines, focus moves to the
//   dialog's next or previous control and wraps inside the dialog. A control
//   or text field focused behind the dialog is never offered the key: focus
//   moves into the dialog instead.
// - Any other dialog key while the focus is behind the dialog: the content
//   behind a dialog is inert, so the key goes nowhere. Escape still reaches the
//   dialog through the window view's own handling.
//
// Returns false when the window view's own key handling should run.
bool handle_modal_key(VellumMirrorView* host, NSEvent* event) {
    View* root = host.rootView;
    View* dialog = dialog_holding_keys(root);
    if (dialog == nullptr) return false;
    KeyEvent key;
    key.key = mac_geometry::key_code_from_ns(event.keyCode);
    key.modifiers = mac_geometry::modifiers_from_ns_flags(event.modifierFlags);
    key.is_down = true;
    key.is_repeat = event.isARepeat;
    const bool is_tab = key.key == KeyCode::tab && !is_command_or_control(event) &&
                        (key.modifiers & kModAlt) == 0;
    View* current = focused_under(root);
    const bool in_dialog = is_inside(current, dialog);
    if (!is_tab) {
        if (in_dialog || key.key == KeyCode::escape) return false;
        [host setNeedsDisplay:YES];
        return true;
    }
    View* from = nullptr;
    if (in_dialog) {
        ViewCapture offered;
        offered.set(current);
        // The control's handler can run script or host code that tears the
        // editor down. Keep the native view alive across the call, and use
        // neither it nor the root afterwards unless the editor still owns that
        // same root.
        CFTypeRef keep = CFRetain((__bridge CFTypeRef)host);
        struct Release { CFTypeRef ref; ~Release() { CFRelease(ref); } } release{keep};
        const bool handled = deliver_key_event(*current, key);
        if (host.rootView != root || host.window == nil) return true;
        if (handled) {
            [host setNeedsDisplay:YES];
            return true;
        }
        // The control's handler may have moved the focus itself, or removed
        // the control (another view may now live at its address). Compare by
        // identity, not address: an explicit move stands, and a removed
        // control is never touched again.
        View* still = offered.live_in(*root);
        View* after = focused_under(root);
        if (after != nullptr && after != still) {
            [host setNeedsDisplay:YES];
            return true;
        }
        dialog = dialog_holding_keys(root);
        if (dialog == nullptr) {
            [host setNeedsDisplay:YES];
            return true;
        }
        from = after != nullptr && is_inside(after, dialog) ? after : nullptr;
    }
    View* next = (key.modifiers & kModShift) != 0 ? View::focus_prev(*dialog, from)
                                                  : View::focus_next(*dialog, from);
    if (next != nullptr) transfer_input_focus(*root, next, FocusCause::keyboard);
    [host setNeedsDisplay:YES];
    return true;
}

void super_event(id self, SEL selector, NSEvent* event) {
    objc_super sup{self, [VellumMirrorMetalView class]};
    reinterpret_cast<void (*)(objc_super*, SEL, NSEvent*)>(objc_msgSendSuper)(&sup, selector, event);
}

BOOL super_bool(id self, SEL selector) {
    objc_super sup{self, [VellumMirrorMetalView class]};
    return reinterpret_cast<BOOL (*)(objc_super*, SEL)>(objc_msgSendSuper)(&sup, selector);
}

BOOL super_bool_event(id self, SEL selector, NSEvent* event) {
    objc_super sup{self, [VellumMirrorMetalView class]};
    return reinterpret_cast<BOOL (*)(objc_super*, SEL, NSEvent*)>(objc_msgSendSuper)(&sup, selector, event);
}

id super_id(id self, SEL selector) {
    objc_super sup{self, [VellumMirrorMetalView class]};
    return reinterpret_cast<id (*)(objc_super*, SEL)>(objc_msgSendSuper)(&sup, selector);
}

void install_key_ownership(Class cls) {
    // AppKit asks a text-input client view for its input context when the
    // view joins or leaves a window, and the first such request initializes
    // NSTextInputContext, which soft-links hundreds of system frameworks into
    // a host that may never type. The editor offers one only while a text
    // field is focused, which is also the only time it takes typed text.
    add_typed_method(cls, @selector(inputContext), std::string(@encode(id)) + "@:", ^id(VellumMirrorView* host) {
        if (!text_input_focused(host.rootView)) return nil;
        return super_id(host, @selector(inputContext));
    });
    add_typed_method(cls, @selector(acceptsFirstResponder), std::string(@encode(BOOL)) + "@:", ^BOOL(VellumMirrorView* host) {
        return editor_should_hold_keyboard(host.rootView);
    });
    add_typed_method(cls, @selector(syncKeyFocus), "v@:", ^(NSView* host) { sync_key_focus(host); });
    // The host moved the keyboard elsewhere: a text field left open would
    // otherwise take it straight back.
    add_typed_method(cls, @selector(resignFirstResponder), std::string(@encode(BOOL)) + "@:", ^BOOL(VellumMirrorView* host) {
        if (g_key_handoff_view != host) end_editor_key_input(host);
        return super_bool(host, @selector(resignFirstResponder));
    });
    add_typed_method(cls, @selector(keyDown:), "v@:@", ^(VellumMirrorView* host, NSEvent* event) {
        const ScopedKeepAlive keep_alive(host);
        View* root = host.rootView;
        if (!editor_should_hold_keyboard(root)) {
            if (NSResponder* next = host.nextResponder) [next keyDown:event];
            return;
        }
        bool host_took_keyboard = false;
        // A press the DAW already owns keeps going to it through every repeat,
        // until its release, whatever has focus now.
        const bool owed = forwarded_presses().count({(__bridge const void*)host, event.keyCode}) != 0;
        if (owed || !editor_keeps_key(root, event)) {
            host_took_keyboard = forward_key_to_host(host, event, true);
        } else {
            if (!handle_modal_key(host, event))
                super_event(host, @selector(keyDown:), event);
        }
        if (!host_took_keyboard) sync_key_focus(host);
    });
    add_typed_method(cls, @selector(keyUp:), "v@:@", ^(VellumMirrorView* host, NSEvent* event) {
        const ScopedKeepAlive keep_alive(host);
        View* root = host.rootView;
        // A release goes where its press went, whatever has focus now. The
        // record ends with the release, on every path.
        const bool owed = forwarded_presses().erase({(__bridge const void*)host, event.keyCode}) != 0;
        if (!editor_should_hold_keyboard(root)) {
            if (NSResponder* next = host.nextResponder) [next keyUp:event];
            return;
        }
        bool host_took_keyboard = false;
        if (owed || !editor_keeps_key(root, event))
            host_took_keyboard = forward_key_to_host(host, event, false);
        else
            super_event(host, @selector(keyUp:), event);
        if (!host_took_keyboard) sync_key_focus(host);
    });
    // AppKit offers a key to every view in the key window's hierarchy here
    // before keyDown:, first responder or not. Only a focused text field may
    // claim a plain key; a Command chord reaches the root's global hook.
    add_typed_method(cls, @selector(performKeyEquivalent:), std::string(@encode(BOOL)) + "@:@", ^BOOL(VellumMirrorView* host, NSEvent* event) {
        const ScopedKeepAlive keep_alive(host);
        View* root = host.rootView;
        // A DAW can claim Space or Return here, before keyDown:, for its
        // transport. While a dialog holds the editor's keyboard, its keys are
        // the dialog's: take them now and route them as keyDown: would. This
        // must run before the text-field fast path, because a field inside a
        // dialog owns plain keys but the dialog still owns its key equivalents.
        if (!is_command_or_control(event) && host.window.firstResponder == host &&
            root != nullptr && dialog_holding_keys(root) != nullptr &&
            is_modal_dialog_key(mac_geometry::key_code_from_ns(event.keyCode),
                                mac_geometry::modifiers_from_ns_flags(event.modifierFlags))) {
            [host keyDown:event];
            return YES;
        }
        if (root == nullptr || text_field_owns_keys(root))
            return super_bool_event(host, @selector(performKeyEquivalent:), event);
        if ((event.modifierFlags & NSEventModifierFlagCommand) == 0) return NO;
        KeyEvent key;
        key.key = mac_geometry::key_code_from_ns(event.keyCode);
        key.modifiers = mac_geometry::modifiers_from_ns_flags(event.modifierFlags);
        key.is_down = true;
        key.is_repeat = event.isARepeat;
        if (root->on_global_key && root->on_global_key(key)) {
            // The handler may have closed the editor; then there is nothing
            // left to repaint.
            if (host.rootView != nullptr) [host setNeedsDisplay:YES];
            return YES;
        }
        script_events::dispatch_global_key(static_cast<int>(key.key), key.modifiers, true);
        return NO;
    });
    // A press or release may have focused a text field or ended one.
    for (SEL selector : {@selector(mouseDown:), @selector(mouseUp:)}) {
        add_typed_method(cls, selector, "v@:@", ^(VellumMirrorView* host, NSEvent* event) {
            const ScopedKeepAlive keep_alive(host);
            super_event(host, selector, event);
            sync_key_focus(host);
        });
    }
}

// Work the host queues for later runs from the main run loop, in its common
// modes, rather than from the main dispatch queue. The main queue is serial:
// while one of its blocks runs (an embedding that drives its event loop from
// inside a dispatched block, pumping the run loop by hand), nothing else
// queued there runs, but run-loop blocks and timers still do. Common modes
// keep the work running through live resize and menu tracking, as the main
// queue would.
void run_on_main_loop(dispatch_block_t block) {
    CFRunLoopRef loop = CFRunLoopGetMain();
    CFRunLoopPerformBlock(loop, kCFRunLoopCommonModes, block);
    CFRunLoopWakeUp(loop);
}

// Same, `seconds` from now. A strict timer on a background queue keeps the
// wait to the frame length (a main run-loop timer arrived several
// milliseconds late, and an unstrict one is coalesced); its handler only
// hands `block` to the main run loop.
void run_on_main_loop_after(dispatch_block_t block, double seconds) {
    dispatch_source_t timer = dispatch_source_create(
        DISPATCH_SOURCE_TYPE_TIMER, 0, DISPATCH_TIMER_STRICT,
        dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE, 0));
    dispatch_source_set_timer(
        timer, dispatch_time(DISPATCH_TIME_NOW, static_cast<int64_t>(seconds * 1e9)),
        DISPATCH_TIME_FOREVER, 0);
    dispatch_source_set_event_handler(timer, ^{
        dispatch_source_cancel(timer);
        run_on_main_loop(block);
    });
    dispatch_resume(timer);
#if !__has_feature(objc_arc)
    // The event handler holds the timer until the cancel above completes.
    dispatch_release(timer);
#endif
}

class MacPluginViewHost final : public PluginViewHost {
public:
    MacPluginViewHost(View& root, const Options& o)
        : root_(root), size_(o.size), background_rgb_(o.background_rgb),
          shares_keyboard_(o.keyboard == Options::Keyboard::shared_with_host),
          offscreen_(o.offscreen), caller_presents_first_frame_(o.caller_presents_first_frame) {
        mark_gpu_surface_pending();
        // An editor that asks for no GPU paints on the CPU: no Metal device,
        // no Dawn device, no Graphite context, no pipelines. Offscreen or not,
        // the same choice holds, so a capture shows the path the editor uses.
        const bool wants_gpu = o.use_gpu;
        view_ = [[host_class(shares_keyboard_) alloc]
            initWithFrame:NSMakeRect(0, 0, size_.width, size_.height)
            createsDevice:wants_gpu ? YES : NO];
        // CAMetalLayer can start with backing contents even without a device.
        // A capture-only host never publishes native contents.
        if (offscreen_) view_.metalLayer.contents = nil;
        view_.rootView = &root_;
        install_frame_clock();
        view_.backgroundRGB = background_rgb_;
        view_.hostOwnsRootLayout = YES;
        view_.pointTransform = ^(Point pt) { return this->window_to_root_point(pt); };
        // A repaint request never paints where it is made: it queues one
        // frame on the main run loop (see queue_paint()).
        view_.repaintBlock = ^{ this->queue_paint(); };
        view_.backingChangedBlock = ^{ this->handle_backing_change(); };
        // The step that failed when no GPU comes up, for the log line below.
        const char* failed_step = "test_fault";
        if (wants_gpu && gpu_init_failure_for_testing() != GpuInitFailure::create) {
            std::string proc_error;
            failed_step = "create_dawn_null";
            if (gpu_runtime::ensure_editor_dawn_procs(&proc_error)) {
                gpu_ = render::GpuSurface::create_dawn();
            } else {
                failed_step = "dawn_procs";
                runtime::log_error("Plug-in editor: no GPU painting, Dawn is not available: {}",
                                   proc_error);
            }
        }
        if (gpu_) {
            render::GpuSurface::Config c;
            const CGFloat scale = view_.metalLayer.contentsScale;
            c.width = static_cast<uint32_t>(size_.width * scale);
            c.height = static_cast<uint32_t>(size_.height * scale);
            // Offscreen keeps the layer for its backing scale but gives Dawn
            // no surface to present to.
            c.native_surface_handle =
                o.offscreen ? nullptr : (__bridge void*)view_.metalLayer;
            const bool initialized = gpu_->initialize(c);
            failed_step = initialized ? "test_fault" : "initialize";
            const bool fail_after_surface =
                initialized && gpu_init_failure_for_testing() == GpuInitFailure::after_surface;
            if (fail_after_surface)
                runtime::log_info("[plugin-gpu-host] test fault reached=after-surface");
            if (initialized && !fail_after_surface) {
                render::SkiaSurface::Config sc;
                sc.width = size_.width; sc.height = size_.height;
                sc.scale_factor = static_cast<float>(scale);
                const auto graphite_start = std::chrono::steady_clock::now();
                skia_ = render::SkiaSurface::create(*gpu_, sc);
                graphite_surface_creation_ms_ = std::chrono::duration<double, std::milli>(
                    std::chrono::steady_clock::now() - graphite_start).count();
                failed_step = skia_ ? "skia_unavailable" : "skia_create_null";
            }
        }
        if (gpu_ && skia_ && skia_->is_available()) {
            publish_gpu_surface(gpu_.get(), GpuSurfaceState::ready);
            gpu_ready_ = true;
        } else {
            invalidate_gpu_surface();
            skia_.reset();
            gpu_.reset();
            cpu_paint_ = true;
            // A GPU editor whose device could not be made still opens,
            // painted on the CPU, rather than staying blank. Said once per
            // process: every later editor would fail the same way.
            static std::atomic<bool> fallback_logged{false};
            if (wants_gpu && !fallback_logged.exchange(true))
                runtime::log_warn("[plugin-gpu-host] gpu init failed reason={} falling_back=cpu-paint",
                                  failed_step);
            // However it got here, a root that needs the GPU says it has none.
            if (root_.requires_gpu_host()) show_gpu_unavailable_notice();
        }
    }
    // VELLUM_TEST_PLUGIN_GPU_INIT_FAILS makes GPU initialization fail, so a
    // test can drive the CPU fallback on a machine that has a GPU: `1` before
    // the device is created, `after-surface` once Dawn has configured the
    // layer's surface (Graphite then fails).
    enum class GpuInitFailure { none, create, after_surface };
    static GpuInitFailure gpu_init_failure_for_testing() {
        const char* v = std::getenv("VELLUM_TEST_PLUGIN_GPU_INIT_FAILS");
        if (!v) return GpuInitFailure::none;
        if (std::string(v) == "1") return GpuInitFailure::create;
        if (std::string(v) == "after-surface") return GpuInitFailure::after_surface;
        return GpuInitFailure::none;
    }
    // A view that needs the GPU says so in its own tree when it does not get
    // one: a label, which accessibility reads like any other.
    void show_gpu_unavailable_notice() {
        auto label = std::make_unique<Label>(
            "GPU unavailable: this editor needs the GPU and is shown without it.");
        label->set_position(View::Position::absolute);
        label->set_top(8);
        label->set_left(8);
        gpu_notice_ = label.get();
        // add_child() returns nullptr when it attached the child and hands the
        // child back when it refused it. Keep gpu_notice_ only on attach, so
        // the destructor removes the label; drop it when the child was refused
        // (the returned unique_ptr then frees it).
        const bool refused = root_.add_child(std::move(label)) != nullptr;
        if (refused) gpu_notice_ = nullptr;
    }
    ~MacPluginViewHost() override {
        alive_->store(false, std::memory_order_release);
        // Stopping waits for a callback in flight, so none runs past here.
        // alive_ is already false: nothing is delivered to the editor.
        stop_frame_link();
        remove_frame_clock();
        view_.repaintBlock = nil;
        view_.backingChangedBlock = nil;
        view_.pointTransform = nil;
        [view_ prepareForTeardown];
        view_.rootView = nullptr;
        invalidate_gpu_surface();
        skia_.reset();
        gpu_.reset();
        // Core Animation can keep a layer that has presented alive from a
        // worker thread's transaction after the view lets go of it; give up
        // its drawables now so a held layer pins no editor-sized surfaces.
        if (CAMetalLayer* layer = view_.metalLayer) {
            [CATransaction begin];
            [CATransaction setDisableActions:YES];
            layer.contents = nil;
            layer.drawableSize = CGSizeMake(1, 1);
            [CATransaction commit];
        }
        if (gpu_notice_) root_.remove_child(gpu_notice_);
        [view_ removeFromSuperview];
#if !__has_feature(objc_arc)
        // The constructor's alloc is this host's reference; without the
        // release the view and its CAMetalLayer outlive the editor. An input
        // method that closes the editor keeps the view alive itself until it
        // returns (ScopedKeepAlive).
        [view_ release];
#endif
        view_ = nil;
    }
    NativeViewHandle native_handle() override { return (__bridge void*)view_; }
    void attach_to_parent(NativeViewHandle parent) override {
        NSView* p = (__bridge NSView*)parent;
        if (!install_frame_clock()) return;
        if (p && view_ && view_.superview != p) {
            // The link is bound to the old window's screen; the paint below
            // starts it again for the new one when the editor needs it. Held
            // drag motion is delivered by the stop, and the editor it reaches
            // may destroy this host: nothing below runs then.
            if (!stop_frame_link()) return;
            if (!end_drag_session()) return;
            [view_ removeFromSuperview];
            // A new parent composites this layer from scratch: its first
            // frame goes out with the transaction that inserts it.
            live_frame_presented_ = false;
            parented_at_ = std::chrono::steady_clock::now();
            const Settling settling(*this);
            {
                // Moving into a window redraws the view several times (backing
                // scale, frame, display) before it settles. One frame, painted
                // once the move is done, is the one that is presented.
                const PaintHold hold(*this);
                [p addSubview:view_];
            }
            // A caller that presents the open frame itself does so right
            // after this returns, once the editor has opened. Should it not,
            // the frame still comes from the run loop.
            if (caller_presents_first_frame_) {
                queue_open_frame_fallback();
                return;
            }
            // Painted here, inside the settling scope, rather than through
            // setNeedsDisplay: a display AppKit runs later would present
            // outside it, without the transaction.
            paint();
            return;
        }
        repaint();
    }
    // Attaching can destroy this host (a clock-change hook, or held drag
    // motion delivered when the link stops), so the base class's
    // attach-then-ask would ask a freed host.
    bool try_attach_to_parent(NativeViewHandle parent) override {
        const std::shared_ptr<std::atomic<bool>> alive = alive_;
        attach_to_parent(parent);
        return alive->load(std::memory_order_acquire) && is_attached();
    }
    bool is_attached() const noexcept override { return view_ && view_.superview != nil; }
    void detach() override {
        // Held drag motion is delivered by the stop; the editor may destroy
        // this host from it.
        if (!stop_frame_link()) return;
        if (!remove_frame_clock()) return;
        if (!end_drag_session()) return;
        [view_ removeFromSuperview];
    }
    // A repaint never goes through AppKit's invalidation: the view draws
    // nothing itself, so only the host's own frame scheduling is involved.
    void repaint() override { queue_paint(); }
    void set_size(uint32_t w, uint32_t h) override {
        // The size it already has, at a backing scale it has already
        // presented: nothing to paint now. An AU host's container calls this
        // when its backing changes as the editor joins the window, right
        // after the editor painted for that window.
        if (w == size_.width && h == size_.height && presented_current()) return;
        size_ = {w,h};
        // A view with no parent yet (a plug-in host that sizes the editor
        // before it parents it) is composited nowhere: the new size is laid
        // out for the frame the open presents, and nothing is painted now.
        if (!offscreen_ && view_.superview == nil) {
            {
                const PaintHold hold(*this);
                [view_ setFrameSize:NSMakeSize(w,h)];
            }
            surfaces_stale_ = true;
            return;
        }
        // Once an ordinary frame is out, a running display link paints the
        // new size at the next refresh, and that paint resizes the surfaces
        // first. A live resize then costs at most one frame per refresh and no
        // GPU work inside the resize call. The frames that open the editor are
        // still painted here, with the transaction.
        if (frame_link_.is_open() && live_frame_presented_) {
            {
                const PaintHold hold(*this);
                [view_ setFrameSize:NSMakeSize(w,h)];
            }
            surfaces_stale_ = true;
            queue_paint();
            return;
        }
        const Settling settling(*this);
        {
            // AppKit asks the view to redraw while its frame changes, before
            // the surfaces have the new size; that frame would be presented
            // at the old size. The repaint below paints the new one.
            const PaintHold hold(*this);
            [view_ setFrameSize:NSMakeSize(w,h)];
            resize_surfaces();
        }
        paint();
    }
    Size get_size() const override { return size_; }
    void set_fixed_aspect_ratio(float ratio) override {
        // The plug-in format negotiates the editor size with the DAW.
        fixed_aspect_ratio_ = ratio > 0.0f ? ratio : 0.0f;
    }
    void set_design_viewport(float width, float height) override {
        design_width_ = width;
        design_height_ = height;
        root_.set_bounds(has_design_viewport()
            ? Rect{0, 0, design_width_, design_height_}
            : Rect{0, 0, static_cast<float>(size_.width), static_cast<float>(size_.height)});
        root_.layout_children_if_needed();
        repaint();
    }
    void set_design_viewport_top_align(bool top_align) override {
        design_top_align_ = top_align;
        repaint();
    }
    Point window_to_root_point(Point pt) const override {
        return WindowHost::design_viewport_window_to_root(
            pt, size_.width, size_.height, design_width_, design_height_, design_top_align_);
    }
    bool design_viewport_transform(float& sx, float& sy, float& tx, float& ty) const override {
        return WindowHost::compute_design_viewport_transform(
            size_.width, size_.height, design_width_, design_height_, sx, sy, tx, ty,
            design_top_align_);
    }
    // Native children (a WKWebView from WebViewPanel, any platform control)
    // are subviews of the host's own view, so AppKit hit-tests them ahead of
    // the Metal view and the window server composites them over the frame.
    bool attach_native_child_view(NativeViewHandle child, float x, float y, float width,
                                  float height) override {
        return mac_geometry::attach_child_view_to_host(view_, child, x, y, width, height);
    }
    bool set_native_child_view_bounds(NativeViewHandle child, float x, float y, float width,
                                      float height) override {
        return mac_geometry::set_child_view_bounds_in_host(view_, child, x, y, width, height);
    }
    void detach_native_child_view(NativeViewHandle child) override {
        mac_geometry::detach_child_view_from_host(view_, child);
    }
    bool set_native_child_view_clip(NativeViewHandle child, bool has_clip, float x, float y,
                                    float width, float height) override {
        return mac_geometry::clip_child_view_in_host(view_, child, has_clip, x, y, width, height);
    }
    bool is_gpu_backed() const override { return gpu_ready_; }
    GpuStartupSnapshot gpu_startup_snapshot() const override {
        GpuStartupSnapshot snapshot;
        if (!gpu_ready_) return snapshot;
        const auto timings = gpu_->startup_timings();
        snapshot.instance_ms = timings.instance_ms;
        snapshot.adapter_ms = timings.adapter_ms;
        snapshot.device_ms = timings.device_ms;
        snapshot.surface_ms = timings.surface_ms;
        snapshot.graphite_surface_creation_ms = graphite_surface_creation_ms_;
        snapshot.first_gpu_paint_to_present_ms = first_gpu_paint_to_present_ms_;
        return snapshot;
    }
    // Whether this host has a way to present frames: a GPU device. A frame
    // that missed its output on such a host is run again (see
    // run_queued_paint()); on one without, no later attempt can succeed.
    bool can_present() const { return gpu_ready_; }
    render::GpuSurface* gpu_surface() const override { return gpu_.get(); }
    // The frame goes out with the Core Animation transaction, so the first
    // image composited for this view is that frame. Outside the open's
    // settle window (see paint()) this is an ordinary paint.
    bool present_first_frame() override {
        const Settling settling(*this);
        return paint();
    }
    std::size_t presented_frame_count() const override { return presented_frame_count_; }
    std::vector<uint8_t> capture_back_buffer_png() override {
        if (cpu_paint_) {
            const auto alive = alive_;
            layout_scene();
            if (!alive->load(std::memory_order_acquire)) return {};
            render::HeadlessSurface::Rgba rgba;
            if (!rasterize_scene(kRGBA_8888_SkColorType, rgba.pixels, rgba.width, rgba.height))
                return {};
            return render::HeadlessSurface::encode_png(rgba);
        }
        if (!gpu_ready_) return {};
        // A resize requested while the view had no parent is still pending:
        // apply it, so the capture is at the editor's current size. Nothing
        // is presented.
        if (surfaces_stale_) resize_surfaces();
        if (!gpu_->begin_frame()) return {};
        auto* c = skia_->begin_frame();
        // No drawable to wrap: settle the frame through the surface, so the
        // acquired drawable is not presented as ready and a retry is queued.
        const auto submitted = c ? (paint_scene(*c), skia_->end_frame())
                                 : skia_->last_frame_outcome();
        std::vector<uint8_t> px;
        uint32_t w = 0, h = 0;
        const bool ok = skia_->read_current_rgba(px, w, h);
        // Present through the surface, so a failed native present is
        // reported and recovered like any other frame.
        const auto presented = skia_->present_frame(*gpu_, submitted);
        if (render::settle_frame(presented).request_repaint) queue_paint();
        if (!ok) return {};
        render::HeadlessSurface::Rgba rgba{std::move(px),w,h};
        return render::HeadlessSurface::encode_png(rgba);
    }
    bool paint() {
        // Layout runs widget callbacks, and one may destroy this host: keep the
        // view alive across them and touch nothing of the host once its token
        // says it is gone.
        const std::shared_ptr<std::atomic<bool>> alive = alive_;
#if !__has_feature(objc_arc)
        [[view_ retain] autorelease];
#endif
        // A paint never runs inside another. A view that resizes the host or
        // presents from its own paint() gets the next queued frame instead.
        if (painting_) {
            queue_paint();
            return false;
        }
        const PaintScope scope(*this, alive);
        paint_started_ = std::chrono::steady_clock::now();
        // Focus can change without an input event (a script focuses or blurs a
        // field); a frame is where that is noticed.
        if (shares_keyboard_) sync_key_focus(view_, true);
        if (!root_presentation_allowed()) {
            // Nothing is presented while the open is deferred, but the editor's
            // frame callbacks run: the link starts for a subscriber or an
            // animation, and ticks until they are done. A request made now is
            // answered by the paint that resume_presentation() asks for, so it
            // must not keep the link dispatching in the meantime.
            needs_repaint_.store(false, std::memory_order_relaxed);
            update_frame_link();
            return false;
        }
        if (paint_held_) return false;
        // A view parented into a container that is in no window is composited
        // nowhere, and its layer takes the main screen's backing scale, which
        // need not be the window's. An AU view factory attaches, opens and
        // presents its editor before the host puts the container in a window:
        // the frame waits for the window. AppKit reports a backing change as
        // the view joins one, at any scale, and that paints the frame (see
        // handle_backing_change()) before the move returns, at the window's
        // own scale. A view with no parent at all still paints, so a caller
        // can render an editor it never shows.
        if (!offscreen_ && view_.superview != nil && view_.window == nil) {
            mark_waiting_for_window(view_);
            return false;
        }
        // This frame answers every repaint requested before it: a frame still
        // queued is dropped rather than presented as a second one. An editor
        // that lays out for a new size (asking for a repaint) and then calls
        // set_size() paints that size once. A frame that does not reach
        // output answers nothing: the queued frame is restored, so it still
        // runs from the run loop.
        const bool answered_queued = paint_queued_;
        const bool answered_starts_chain = queued_paint_starts_chain_;
        const std::uint64_t answered_generation = queued_paint_generation_;
        if (paint_queued_) {
            paint_queued_ = false;
            queued_paint_starts_chain_ = false;
        }
        const auto restore_queued_paint = [&] {
            if (answered_queued && !paint_queued_ &&
                queued_paint_generation_ == answered_generation) {
                paint_queued_ = true;
                queued_paint_starts_chain_ = answered_starts_chain;
                // Only a host that can present gets a drawable later; one
                // that cannot never paints, so its frame is not run again.
                queued_paint_missed_ = can_present();
            }
        };
        // An ordinary present lands when the GPU finishes, asynchronously,
        // while this view's insertion or resize reaches the window server with
        // the next Core Animation commit. When the commit wins, the window
        // server shows the layer's backing colour for a vsync. Until an
        // ordinary frame has gone out since the view was parented, the frames
        // the host paints itself (attach, resize, backing change,
        // present_first_frame) are presented with the transaction instead:
        // the GPU work finishes first and one flush commits the layer's
        // geometry and its contents together. The window closes at the first
        // ordinary frame or kOpenSettleWindow after the view was parented,
        // whichever comes first, so a later live resize of an editor that
        // never repaints on its own does not wait on the GPU each step.
        // Only a window on screen is composited by that commit. An AU host
        // puts the editor in its window before showing the window, and a
        // present made with the transaction into a window not yet shown can be
        // lost: the window then appears blank, or with whatever the layer held
        // before. Outside a visible window the frame is an ordinary present,
        // which lands before the window is first composited.
        const bool with_transaction =
            settling_depth_ > 0 && !live_frame_presented_ &&
            std::chrono::steady_clock::now() - parented_at_ < kOpenSettleWindow &&
            view_.window.isVisible;
        CAMetalLayer* layer = view_.metalLayer;
        // This frame answers every request made before it. A request made
        // while it lays out or paints stays set for the next refresh.
        needs_repaint_.store(false, std::memory_order_relaxed);
        layout_scene();
        if (!alive->load(std::memory_order_acquire)) return false;
        queue_stationary_hover_settle();
        if (cpu_paint_) {
            VELLUM_TRACE_SPAN_ARGS("render", "plugin_editor_frame",
                                        "frame", static_cast<int64_t>(presented_frame_count_),
                                        "root_children", static_cast<int64_t>(root_.child_count()),
                                        "width", static_cast<int64_t>(size_.width),
                                        "height", static_cast<int64_t>(size_.height));
            const bool reached = present_cpu_frame();
            if (!alive->load(std::memory_order_acquire)) return false;
            if (reached) {
                ++presented_frame_count_;
                last_present_at_ = paint_started_;
                // As on the GPU path: the open ends at the first frame that
                // can be seen, inside a parent view or an offscreen host.
                if (!first_present_marked_ && (offscreen_ || view_.superview != nil)) {
                    first_present_marked_ = true;
                    vellum_native_trace_instant("editor_first_present", "");
                }
                if (settling_depth_ == 0 && view_.superview != nil)
                    live_frame_presented_ = true;
                // As on the GPU path: record what reached output, so a
                // set_size() or backing change for the size and scale already
                // shown (an AU container joining its window) paints nothing.
                presented_size_ = size_;
                presented_scale_ = view_.metalLayer.contentsScale;
                missed_frames_ = 0;
            } else {
                // A frame that does not reach output answers nothing, as on
                // the GPU path: the queued frame still runs.
                restore_queued_paint();
            }
            if (reached) clear_pending_dirty();
            // As on the GPU path: keep the display link running for FrameClock
            // subscribers and continuous animation, or start it.
            update_frame_link();
            return reached;
        }
        if (surfaces_stale_) resize_surfaces();
        decltype(skia_->begin_frame()) c = nullptr;
        {
            VELLUM_TRACE_SPAN("render", "drawable_acquire");
            if (!gpu_ready_ || !gpu_->begin_frame()) {
                restore_queued_paint();
                return false;
            }
            c = skia_->begin_frame();
            if (!c) {
                // Settle through the surface so the unwrapped drawable is
                // discarded and recovered, not presented as ready.
                skia_->present_frame(*gpu_, skia_->last_frame_outcome());
                restore_queued_paint();
                return false;
            }
        }
        // One span per painted editor frame. `frame` counts frames that
        // reached output, so an editor's first presented frame is frame 0;
        // `root_children` is what the root holds, and `width`/`height` are the
        // logical size the frame is laid out at.
        VELLUM_TRACE_SPAN_ARGS("render", "plugin_editor_frame",
                                    "frame", static_cast<int64_t>(presented_frame_count_),
                                    "root_children", static_cast<int64_t>(root_.child_count()),
                                    "width", static_cast<int64_t>(size_.width),
                                    "height", static_cast<int64_t>(size_.height));
        paint_scene(*c);
        auto outcome = skia_->end_frame();
        if (with_transaction) {
            skia_->wait_for_submitted_work();
#if SK_MILESTONE >= 160
            outcome = skia_->last_frame_outcome();
#endif
            layer.presentsWithTransaction = YES;
        }
        outcome = skia_->present_frame(*gpu_, outcome);
        if (with_transaction) {
            [CATransaction flush];
            layer.presentsWithTransaction = NO;
        }
        const bool reached = render::frame_reached_output(outcome);
        if (reached) {
            ++presented_frame_count_;
            last_present_at_ = paint_started_;
            if (first_gpu_paint_to_present_ms_ < 0.0 &&
                outcome == render::FrameOutcome::presented && view_.superview != nil) {
                first_gpu_paint_to_present_ms_ = std::chrono::duration<double, std::milli>(
                    std::chrono::steady_clock::now() - paint_started_).count();
            }
            presented_size_ = size_;
            presented_scale_ = layer.contentsScale;
            // The end of an editor open, for a trace that compares editor
            // stacks: the first frame this host presents where it can be
            // seen, inside a parent view or into an offscreen host's surface.
            // A host may size the editor before parenting it, and that frame
            // is composited nowhere, so it does not count. A plug-in editor
            // marks the start with `editor_attach_begin` when it attaches.
            if (!first_present_marked_ && (offscreen_ || view_.superview != nil)) {
                first_present_marked_ = true;
                vellum_native_trace_instant("editor_first_present", "");
            }
            // A frame painted before the view has a parent is composited
            // nowhere; the attach that parents it presents again.
            if (settling_depth_ == 0 && view_.superview != nil)
                live_frame_presented_ = true;
            missed_frames_ = 0;
        } else {
            restore_queued_paint();
        }
        // A frame that did not reach output keeps its damage for the retry.
        if (render::settle_frame(outcome).retire_damage) clear_pending_dirty();
        update_frame_link();
        return reached;
    }
    // Without a running display link, queue one frame on the main run loop.
    // Requests coalesce: while a frame is queued, more requests only join it. A request from outside a paint (an
    // input handler, a timer, a script) runs on the next run-loop pass. A
    // request made while a paint runs (a view animating by asking for a
    // repaint from paint()) waits for one display refresh after that paint
    // began, so painting never recurses and an animation advances one frame
    // per refresh whether or not presents block. Requests AppKit makes while
    // the host holds paints (attach, resize) are dropped; the host paints once
    // afterwards.
    void queue_paint() {
        if (paint_held_) return;
        // A frame a stationary-hover settle asked for continues that settle's
        // chain; any other request starts a new one (see
        // queue_stationary_hover_settle()).
        if (!in_hover_settle_frame_ || painting_) queued_paint_starts_chain_ = true;
        // While the display link runs it paints: the request waits for the
        // next refresh, so every source of requests shares one frame per
        // refresh.
        if (frame_link_.is_open()) {
            needs_repaint_.store(true, std::memory_order_relaxed);
            return;
        }
        if (paint_queued_) return;
        paint_queued_ = true;
        const std::uint64_t generation = ++queued_paint_generation_;
        const std::shared_ptr<std::atomic<bool>> alive = alive_;
        MacPluginViewHost* host = this;
        dispatch_block_t run = ^{
            // The host may be gone by the time the run loop gets here.
            if (!alive->load(std::memory_order_acquire)) return;
            host->run_queued_paint(alive, generation);
        };
        // A frame went out less than half a refresh ago (an open's frame, a
        // state change painted at once): this one waits for the next refresh
        // rather than replacing that frame before it is seen. A running display
        // link already paints once per refresh.
        if (!painting_ && presented_within_half_refresh()) {
            const auto wait = std::chrono::duration_cast<std::chrono::duration<double>>(
                last_present_at_ + refresh_interval() - std::chrono::steady_clock::now());
            run_on_main_loop_after(run, std::max(0.0, wait.count()));
            return;
        }
        if (!painting_) {
            run_on_main_loop(run);
            return;
        }
        const auto due = paint_started_ + refresh_interval();
        const auto wait = std::chrono::duration_cast<std::chrono::duration<double>>(
            due - std::chrono::steady_clock::now());
        run_on_main_loop_after(run, std::max(0.0, wait.count()));
    }
    // The refresh interval of the screen the editor is on, or of the main
    // screen while it has no window.
    std::chrono::nanoseconds refresh_interval() const {
        std::uint32_t display = 0;
        float interval = 0.0f;
        if (g_display_resolver != nullptr && g_display_interval != nullptr &&
            g_display_resolver((__bridge void*)view_.window, display) &&
            g_display_interval(display, interval) && interval > 0.0f) {
            return std::chrono::nanoseconds(static_cast<long long>(interval * 1e9));
        }
        NSScreen* screen = view_.window.screen ?: [NSScreen mainScreen];
        NSInteger fps = screen ? screen.maximumFramesPerSecond : 0;
        if (fps <= 0) fps = 60;
        return std::chrono::nanoseconds(1'000'000'000LL / fps);
    }
    // Runs from the main run loop. A frame for a view outside any window paints
    // nothing: it would be composited nowhere. An AU host closes an editor by
    // taking the editor's container out of its window, so the view keeps its
    // superview. The frame is painted once the view is in a window again. A
    // frame that a paint since it was queued already answered paints nothing.
    // The frame stays queued while it paints: paint() answers it, and restores
    // it when the frame does not reach output (no drawable came back, or the
    // present was dropped). A restored frame runs again a refresh later, so an
    // editor that animates by asking for the next frame from paint() is not
    // stopped by one missed drawable: its paint() never ran, so it never asked.
    // Repeated misses back off to at most 2^kMaxMissedFrameShift refreshes.
    // Paint callbacks may throw or destroy this host: a throw is logged rather
    // than let out of a block the run loop runs, and nothing of the host is
    // touched once its token says it is gone.
    void run_queued_paint(const std::shared_ptr<std::atomic<bool>>& alive,
                          std::uint64_t generation) {
        // A paint since this frame was queued answered it, or a later request
        // queued a frame of its own.
        if (!paint_queued_ || generation != queued_paint_generation_) return;
        const bool from_settle = !queued_paint_starts_chain_;
#if __has_feature(objc_arc)
        VellumMirrorMetalView* view = view_;
#else
        VellumMirrorMetalView* view = [[view_ retain] autorelease];
#endif
        // An offscreen host's output is its own surface, so it paints wherever
        // its view is parented; any other host waits for a window. A view
        // with no parent paints nothing from the queue, as before.
        const bool waits_for_window = view != nil && !offscreen_ && view.window == nil;
        if (view == nil || view.superview == nil || waits_for_window) {
            paint_queued_ = false;
            queued_paint_starts_chain_ = false;
            // A dropped frame ends any run of missed frames, so the first miss
            // after the view rejoins a window waits one refresh, not a backoff.
            missed_frames_ = 0;
            if (view != nil && !offscreen_) mark_waiting_for_window(view);
            return;
        }
        queued_paint_missed_ = false;
        in_hover_settle_frame_ = from_settle;
        try {
            paint();
        } catch (const std::exception& e) {
            if (!alive->load(std::memory_order_acquire)) return;
            runtime::log_warn("plug-in editor frame failed: {}", e.what());
        } catch (...) {
            if (!alive->load(std::memory_order_acquire)) return;
            runtime::log_warn("plug-in editor frame failed: unknown exception");
        }
        if (!alive->load(std::memory_order_acquire)) return;
        in_hover_settle_frame_ = false;
        if (!paint_queued_ || generation != queued_paint_generation_) return;
        if (!queued_paint_missed_) {
            // paint() returned before answering the frame (paints are held,
            // or presentation is deferred): drop it, as whatever releases
            // them paints once.
            paint_queued_ = false;
            queued_paint_starts_chain_ = false;
            return;
        }
        retry_missed_frame(alive, generation);
    }
    // Runs a restored frame again after one refresh, doubling the wait for
    // each further miss up to 2^kMaxMissedFrameShift refreshes.
    void retry_missed_frame(const std::shared_ptr<std::atomic<bool>>& alive,
                            std::uint64_t generation) {
        missed_frames_ = std::min(missed_frames_ + 1, kMaxMissedFrameShift + 1);
        const auto wait = refresh_interval() * (1 << (missed_frames_ - 1));
        MacPluginViewHost* host = this;
        const std::shared_ptr<std::atomic<bool>> token = alive;
        run_on_main_loop_after(^{
            if (!token->load(std::memory_order_acquire)) return;
            host->run_queued_paint(token, generation);
        }, std::chrono::duration_cast<std::chrono::duration<double>>(wait).count());
    }
    // ── Display-link frame driver ───────────────────────────────────────────
    //
    // While the editor's FrameClock has a subscriber or an activity probe, or
    // the tree animates,
    // a display link bound to the editor's screen drives the editor: each
    // refresh ticks the clock and the animations once, then paints at most
    // once, only when something is dirty. Repaint requests made while the link
    // runs only mark the editor dirty (see queue_paint()). When a refresh finds
    // nothing subscribed, animating or dirty, the link stops and requests go
    // back to queuing their own run-loop frame. Without a window, or where
    // CoreVideo offers no link, the run-loop frames are all there is.
    // Installing or removing the clock runs every view's clock-change hook,
    // and a hook may destroy this host: each returns false then, and the
    // caller must not touch the host again.
    bool install_frame_clock() {
        const std::shared_ptr<std::atomic<bool>> alive = alive_;
        if (root_.frame_clock() == nullptr) root_.set_frame_clock(&frame_clock_);
        return alive->load(std::memory_order_acquire);
    }
    bool remove_frame_clock() {
        const std::shared_ptr<std::atomic<bool>> alive = alive_;
        if (root_.frame_clock() == &frame_clock_) root_.set_frame_clock(nullptr);
        return alive->load(std::memory_order_acquire);
    }
    // Whether the clock has anyone to tick each refresh: a render subscriber,
    // or an activity probe that looks each refresh and wakes the editor when it
    // has something to show.
    bool clock_wants_ticks() const {
        return frame_clock_.has_active_subscribers() || frame_clock_.has_activity_subscribers();
    }
    // After each paint: keep the link running while the editor needs
    // per-refresh ticks, and start it if it is not running.
    void update_frame_link() {
        const bool continuous = clock_wants_ticks() || needs_continuous_frames(&root_);
        continuous_frames_.store(continuous, std::memory_order_relaxed);
        if (continuous) start_frame_link();
    }
    void start_frame_link() {
        if (frame_link_.is_open() || frame_link_unavailable_) return;
        NSWindow* window = view_.window;
        if (window == nil || view_.superview == nil) return;
        if (!frame_link_.open(&MacPluginViewHost::frame_link_callback, this)) {
            // No display to pace by: the run-loop frames carry on alone.
            frame_link_unavailable_ = true;
            runtime::log_warn("plug-in editor: no display link; frames follow the run loop");
            return;
        }
        bind_frame_link_to_screen();
        const std::shared_ptr<std::atomic<bool>> alive = alive_;
        MacPluginViewHost* host = this;
        screen_observer_ = [[NSNotificationCenter defaultCenter]
            addObserverForName:NSWindowDidChangeScreenNotification
                        object:window
                         queue:nil
                    usingBlock:^(NSNotification*) {
                        if (alive->load(std::memory_order_acquire))
                            host->bind_frame_link_to_screen();
                    }];
#if !__has_feature(objc_arc)
        [screen_observer_ retain];
#endif
        // Drag motion is held until the next refresh, which delivers it (see
        // run_frame_tick()), so several samples within a refresh reach the
        // editor once.
        view_.coalescePointerInput = YES;
        // Time spent stopped is not animation time.
        frame_pump_.suspend();
        // A block an earlier link queued may still be waiting on the run loop;
        // the new generation makes it drop itself.
        frame_link_generation_.fetch_add(1, std::memory_order_acq_rel);
        frame_link_.resume();
        if (!frame_link_logged_) {
            frame_link_logged_ = true;
            runtime::log_info("plug-in editor: display link on display {} at {:.1f} Hz",
                              bound_display_,
                              frame_pump_.nominal_dt() > 0.0f ? 1.0f / frame_pump_.nominal_dt()
                                                              : 0.0f);
        }
    }
    // Pace by the screen the editor is on (the main screen while its window is
    // on none), and seed the first and wake frames' interval from it.
    void bind_frame_link_to_screen() {
        if (!frame_link_.is_open()) return;
        std::uint32_t resolved = 0;
        if (g_display_resolver != nullptr &&
            g_display_resolver((__bridge void*)view_.window, resolved)) {
            bound_display_ = resolved;
        } else {
            NSScreen* screen = view_.window.screen ?: [NSScreen mainScreen];
            NSNumber* number = screen.deviceDescription[@"NSScreenNumber"];
            bound_display_ = number ? static_cast<CGDirectDisplayID>(number.unsignedIntValue)
                                    : CGMainDisplayID();
        }
        frame_link_.bind_to_display(bound_display_);
        // The interval is the one of the display the link is now bound to.
        float nominal = 0.0f;
        if (g_display_interval == nullptr || !g_display_interval(frame_link_.display(), nominal))
            nominal = frame_link_.nominal_dt();
        if (nominal > 0.0f) frame_pump_.set_nominal_dt(nominal);
    }
    std::uint64_t frame_link_refreshes() const {
        return frame_link_refreshes_.load(std::memory_order_acquire);
    }
    std::uint64_t stale_ticks_dropped() const { return stale_ticks_dropped_; }
    bool frame_link_binding(std::uint32_t& display, float& nominal_dt) const {
        if (!frame_link_.is_open()) return false;
        display = frame_link_.display();
        nominal_dt = frame_pump_.nominal_dt();
        return true;
    }
    // Stops the link. Held drag motion is delivered on the way out, and the
    // editor it reaches may destroy this host: returns false then, and the
    // caller must not touch the host again.
    bool stop_frame_link() {
        if (!frame_link_.is_open()) return true;
        view_.coalescePointerInput = NO;
        frame_link_.stop();
        if (screen_observer_) {
            [[NSNotificationCenter defaultCenter] removeObserver:screen_observer_];
#if !__has_feature(objc_arc)
            [screen_observer_ release];
#endif
            screen_observer_ = nil;
        }
        frame_pump_.suspend();
        frame_tick_queued_.store(false, std::memory_order_release);
        frame_link_stop_queued_.store(false, std::memory_order_release);
        // Nothing releases held motion once the link is stopped: deliver it
        // now, unless the host is being destroyed. A repaint it asks for takes
        // the run-loop path.
        const std::shared_ptr<std::atomic<bool>> alive = alive_;
        if (!alive->load(std::memory_order_acquire)) return false;
#if __has_feature(objc_arc)
        VellumMirrorMetalView* view = view_;
#else
        VellumMirrorMetalView* view = [[view_ retain] autorelease];
#endif
        [view flushCoalescedPointerInput];
        return alive->load(std::memory_order_acquire);
    }
    // Runs on the display link's thread and reads only atomics. A refresh with
    // nothing to do is recorded as skipped and asks the main thread to stop the
    // link; any other hands one tick to the main run loop, at most one queued
    // at a time. The run loop, not the main dispatch queue, so an embedding
    // that runs its loop inside a main-queue block still gets frames. Each
    // block carries the link generation it was queued under and does nothing
    // once a later link has started: its timestamp and queue flag belong to a
    // link that is gone.
    static CVReturn frame_link_callback(CVDisplayLinkRef, const CVTimeStamp*,
                                        const CVTimeStamp* output_time, CVOptionFlags,
                                        CVOptionFlags*, void* context) {
        auto* host = static_cast<MacPluginViewHost*>(context);
        const std::shared_ptr<std::atomic<bool>> alive = host->alive_;
        if (!alive->load(std::memory_order_acquire)) return kCVReturnSuccess;
        const std::uint64_t generation =
            host->frame_link_generation_.load(std::memory_order_acquire);
        host->frame_link_refreshes_.fetch_add(1, std::memory_order_acq_rel);
        const bool dispatch = should_dispatch_host_frame(
            host->frame_pump_, host->needs_repaint_.load(std::memory_order_relaxed),
            host->continuous_frames_.load(std::memory_order_relaxed),
            /*has_idle_callback=*/false);
        std::atomic<bool>& queued =
            dispatch ? host->frame_tick_queued_ : host->frame_link_stop_queued_;
        bool expected = false;
        if (!queued.compare_exchange_strong(expected, true, std::memory_order_acq_rel,
                                            std::memory_order_relaxed))
            return kCVReturnSuccess;
        if (!dispatch) {
            run_on_main_loop(^{
                if (alive->load(std::memory_order_acquire) &&
                    host->is_current_frame_link(generation))
                    host->stop_frame_link_if_idle();
            });
            return kCVReturnSuccess;
        }
        const double frame_time = mac_frame_timing::display_link_seconds(output_time);
        run_on_main_loop(^{
            if (!alive->load(std::memory_order_acquire)) return;
            if (!host->is_current_frame_link(generation)) {
                ++host->stale_ticks_dropped_;
                return;
            }
            host->run_frame_tick(alive, generation, frame_time);
        });
        return kCVReturnSuccess;
    }
    bool presented_within_half_refresh() const {
        if (presented_frame_count_ == 0) return false;
        return std::chrono::steady_clock::now() - last_present_at_ < refresh_interval() / 2;
    }
    bool is_current_frame_link(std::uint64_t generation) const {
        return frame_link_.is_open() &&
               frame_link_generation_.load(std::memory_order_acquire) == generation;
    }
    void stop_frame_link_if_idle() {
        frame_link_stop_queued_.store(false, std::memory_order_release);
        if (!needs_repaint_.load(std::memory_order_relaxed) &&
            !continuous_frames_.load(std::memory_order_relaxed))
            stop_frame_link();
    }
    // One refresh on the main run loop: tick the clock, its subscribers and
    // the animations, then paint when that or a request dirtied the editor.
    // Callbacks may throw or destroy this host, as in run_queued_paint().
    void run_frame_tick(const std::shared_ptr<std::atomic<bool>>& alive, std::uint64_t generation,
                        double frame_time) {
        const EditorCallScope call;
        frame_tick_queued_.store(false, std::memory_order_release);
        if (!frame_link_.is_open()) return;
#if __has_feature(objc_arc)
        VellumMirrorMetalView* view = view_;
#else
        VellumMirrorMetalView* view = [[view_ retain] autorelease];
#endif
        // Out of every window (a detach, or an AU container taken out of the
        // host's window): the link stops, and the editor paints again once
        // the view is back in a window.
        if (view == nil || view.window == nil) {
            if (view != nil &&
                (needs_repaint_.load(std::memory_order_relaxed) ||
                 continuous_frames_.load(std::memory_order_relaxed)))
                mark_waiting_for_window(view);
            stop_frame_link();
            return;
        }
        // A callback may also detach or reparent the editor, which stops this
        // link and may start another: the rest of the tick belongs to a link
        // that is gone, and its timestamp must not reach the new one.
        const auto tick_still_current = [&] {
            return alive->load(std::memory_order_acquire) &&
                   is_current_frame_link(generation) && view.superview != nil;
        };
        try {
            // Drag motion held since the last refresh, before the frame
            // decision: a refresh that paints nothing still delivers input.
            [view flushCoalescedPointerInput];
            if (!tick_still_current()) return;
            const auto tick = begin_host_frame(&root_, frame_clock_, frame_pump_, frame_time,
                                               needs_repaint_.load(std::memory_order_relaxed));
            if (!tick_still_current()) return;
            if (tick.should_render) {
                advance_host_frame(&root_, frame_clock_, tick.dt);
                if (!tick_still_current()) return;
            }
            if (tick.animating) {
                // Animations change what is drawn without asking for it.
                needs_repaint_.store(true, std::memory_order_relaxed);
                queued_paint_starts_chain_ = true;
            }
            if (!host_frame_composites(tick, needs_repaint_.load(std::memory_order_relaxed))) {
                continuous_frames_.store(clock_wants_ticks() || tick.animating,
                                         std::memory_order_relaxed);
                return;
            }
            // A refresh that ran late (main-thread work held it past its
            // time) has just presented, and this one comes less than half a
            // refresh after it: a frame that close is replaced before the
            // window server shows it. Keep the request; the next refresh
            // paints it.
            if (presented_within_half_refresh()) {
                needs_repaint_.store(true, std::memory_order_relaxed);
                return;
            }
            const bool from_settle = !queued_paint_starts_chain_;
            queued_paint_starts_chain_ = false;
            in_hover_settle_frame_ = from_settle;
            paint();
        } catch (const std::exception& e) {
            if (!alive->load(std::memory_order_acquire)) return;
            runtime::log_warn("plug-in editor frame tick failed: {}", e.what());
        } catch (...) {
            if (!alive->load(std::memory_order_acquire)) return;
            runtime::log_warn("plug-in editor frame tick failed: unknown exception");
        }
        if (alive->load(std::memory_order_acquire)) in_hover_settle_frame_ = false;
    }
    void handle_backing_change() {
        // Already painted at this scale: the backing change AppKit reports as
        // the view joins its window comes after that window's frame.
        if (presented_current()) return;
        // As in set_size(): once an ordinary frame is out, a running display
        // link paints the new backing at the next refresh.
        if (frame_link_.is_open() && live_frame_presented_) {
            surfaces_stale_ = true;
            queue_paint();
            return;
        }
        const Settling settling(*this);
        resize_surfaces();
        paint();
    }
    void resize_surfaces() {
        surfaces_stale_ = false;
        if (!gpu_) return;
        const CGFloat scale = view_.metalLayer.contentsScale;
        gpu_->resize(static_cast<uint32_t>(size_.width * scale),
                     static_cast<uint32_t>(size_.height * scale));
        if (skia_)
            skia_->resize(size_.width, size_.height, static_cast<float>(scale));
    }
private:
    // Whether the last presented frame is at the current size and backing
    // scale, in a window, with no surface resize pending.
    bool presented_current() const {
        return presented_frame_count_ > 0 && !surfaces_stale_ && view_ != nil &&
               view_.window != nil && presented_size_.width == size_.width &&
               presented_size_.height == size_.height &&
               presented_scale_ == view_.metalLayer.contentsScale;
    }
    // The open frame for a caller that presents it itself, should it not: on
    // the next run-loop pass, painted only when nothing has been presented
    // since the attach.
    void queue_open_frame_fallback() {
        const std::shared_ptr<std::atomic<bool>> alive = alive_;
        const std::size_t presented = presented_frame_count_;
        MacPluginViewHost* host = this;
        run_on_main_loop(^{
            if (!alive->load(std::memory_order_acquire)) return;
            if (host->presented_frame_count_ == presented) host->queue_paint();
        });
    }
    void mark_waiting_for_window(NSView* view) {
        objc_setAssociatedObject(view, &kPaintWaitsForWindowKey, @YES, OBJC_ASSOCIATION_RETAIN);
    }
    // Before the view leaves its superview. A hovered drop receiver is left
    // here, and it may destroy this host: false then, and the caller returns.
    bool end_drag_session() {
        const std::shared_ptr<std::atomic<bool>> alive = alive_;
        [view_ pulpEndDragSession];
        return alive->load(std::memory_order_acquire);
    }
    bool has_design_viewport() const {
        return design_width_ > 0.0f && design_height_ > 0.0f;
    }
    // Complete the layout this frame paints. Under a design viewport the host
    // owns the root's size and layout; otherwise the embedding lays the root
    // out and this does nothing.
    void layout_scene() {
        float sx, sy, tx, ty;
        if (!design_viewport_transform(sx, sy, tx, ty)) return;
        root_.set_bounds({0, 0, design_width_, design_height_});
        root_.layout_children_if_needed();
    }
    // Content may have moved under a pointer that did not, and no pointer
    // event will say so. The host paints its own frames (attach, resize,
    // backing change, first frame) inside whatever call asked for them, so a
    // frame can run inside a handler's stack. Settling hover there would run
    // hover callbacks inside that stack. The frame therefore queues the settle
    // on the main run loop, at most one at a time, and the queued block
    // repaints when hover changed.
    void queue_stationary_hover_settle() {
        // A frame something else asked for (input, a script, an animation)
        // starts a new chain; a frame a settle painted continues one, and the
        // chain ends at its bound until the next such outside frame.
        if (!in_hover_settle_frame_)
            chained_hover_settles_ = 0;
        else if (chained_hover_settles_ >= kMaxChainedHoverSettles)
            return;
        if (settle_queued_) return;
        settle_queued_ = true;
        const std::shared_ptr<std::atomic<bool>> alive = alive_;
        MacPluginViewHost* host = this;
        run_on_main_loop(^{
            // The host may be gone by the time the run loop gets here.
            if (!alive->load(std::memory_order_acquire)) return;
            host->settle_stationary_hover(alive);
        });
    }
    // Runs from the main run loop. Layout, hover and paint callbacks all run in
    // here, and any of them may throw or destroy this host: a throw is logged
    // rather than let out of a block the run loop runs, and nothing of the
    // host is touched once its token says it is gone.
    void settle_stationary_hover(const std::shared_ptr<std::atomic<bool>>& alive) {
        settle_queued_ = false;
#if __has_feature(objc_arc)
        VellumMirrorMetalView* view = view_;
#else
        VellumMirrorMetalView* view = [[view_ retain] autorelease];
#endif
        // Every frame requested during the settle, by its own repaint or by a
        // callback asking for one, is caused by it; those requests queue one
        // frame that continues the chain.
        in_hover_settle_frame_ = true;
        try {
            layout_scene();
            if (!alive->load(std::memory_order_acquire)) return;
            const bool changed = [view reconcileStationaryHover];
            if (!alive->load(std::memory_order_acquire)) return;
            // AppKit re-asks which cursor to show on pointer motion only, so the
            // content now under the still pointer publishes its cursor here.
            [view refreshHoverCursor];
            if (!alive->load(std::memory_order_acquire)) return;
            if (!changed) {
                chained_hover_settles_ = 0;
            } else {
                // When layout depends on hover (a hovered cell resizes and the
                // pointer lands on its neighbour) each frame a settle paints
                // could change hover again, forever; paint() stops queuing
                // after a bounded chain.
                ++chained_hover_settles_;
                repaint();
            }
        } catch (const std::exception& e) {
            runtime::log_warn("plug-in editor hover settle failed: {}", e.what());
        } catch (...) {
            runtime::log_warn("plug-in editor hover settle failed: unknown exception");
        }
        if (alive->load(std::memory_order_acquire)) in_hover_settle_frame_ = false;
    }
    // The scene drawn with Skia's raster backend at the layer's backing
    // scale, into `pixels` (tightly packed rows of `color_type`).
    bool rasterize_scene(SkColorType color_type, std::vector<uint8_t>& pixels,
                         uint32_t& width, uint32_t& height) {
        const auto alive = alive_;
        const CGFloat scale = view_.metalLayer.contentsScale > 0 ? view_.metalLayer.contentsScale : 1.0;
        const auto w = static_cast<int>(std::lround(size_.width * scale));
        const auto h = static_cast<int>(std::lround(size_.height * scale));
        if (w <= 0 || h <= 0) return false;
        const SkImageInfo info = SkImageInfo::Make(w, h, color_type, kPremul_SkAlphaType,
                                                   SkColorSpace::MakeSRGB());
        // Not cleared: paint_scene() fills the whole frame first.
        pixels.resize(info.computeMinByteSize());
        auto surface = SkSurfaces::WrapPixels(info, pixels.data(), info.minRowBytes());
        if (!surface) return false;
        SkCanvas* sk = surface->getCanvas();
        sk->scale(static_cast<float>(scale), static_cast<float>(scale));
        {
            canvas::SkiaCanvas c(sk, nullptr, cpu_retained_layers());
            paint_scene(c);
            // A layer that was not cacheable has been drawn by now; drop it.
            c.prune_abandoned_retained_layers();
        }
        if (!alive->load(std::memory_order_acquire)) return false;
        width = static_cast<uint32_t>(w);
        height = static_cast<uint32_t>(h);
        return true;
    }
    // A CPU frame: the scene rasterized into an image the layer shows. Core
    // Animation commits it with the transaction this paint runs in, so the
    // view's insertion and its first contents reach the window server
    // together without any wait.
    bool present_cpu_frame() {
        // VELLUM_TEST_CPU_FRAME_FAILS=1 makes a CPU frame miss output, for tests.
        if (const char* v = std::getenv("VELLUM_TEST_CPU_FRAME_FAILS"); v && v[0] == '1')
            return false;
        auto pixels = std::make_unique<std::vector<uint8_t>>();
        uint32_t w = 0, h = 0;
        if (!rasterize_scene(kBGRA_8888_SkColorType, *pixels, w, h)) return false;
        // Offscreen output is available through capture, never the native layer.
        if (offscreen_) return true;
        const size_t row_bytes = static_cast<size_t>(w) * 4;
        auto* owned = pixels.release();
        CGDataProviderRef provider = CGDataProviderCreateWithData(
            owned, owned->data(), owned->size(),
            [](void* info, const void*, size_t) { delete static_cast<std::vector<uint8_t>*>(info); });
        if (!provider) { delete owned; return false; }
        CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
        CGImageRef image = CGImageCreate(w, h, 8, 32, row_bytes, cs,
            kCGBitmapByteOrder32Little | kCGImageAlphaPremultipliedFirst, provider, nullptr,
            false, kCGRenderingIntentDefault);
        CGColorSpaceRelease(cs);
        CGDataProviderRelease(provider);
        if (!image) return false;
        view_.metalLayer.contents = (__bridge id)image;
        CGImageRelease(image);
        return true;
    }
    void paint_scene(canvas::Canvas& canvas) {
        const auto alive = alive_;
        canvas.set_fill_color(canvas::Color::hex(background_rgb_));
        canvas.fill_rect(0, 0, size_.width, size_.height);

        if (!root_presentation_allowed()) return;

        float sx, sy, tx, ty;
        if (!design_viewport_transform(sx, sy, tx, ty)) {
            // The editor owns the root's bounds here; anything its document
            // added since the last frame still has to be laid out.
            root_.layout_children_if_needed();
            if (!alive->load(std::memory_order_acquire)) return;
            root_.paint_all(canvas);
            return;
        }

        root_.set_bounds({0, 0, design_width_, design_height_});
        root_.layout_children_if_needed();
        if (!alive->load(std::memory_order_acquire)) return;
        const int saved = canvas.save_count();
        canvas.save();
        canvas.translate(tx, ty);
        canvas.scale(sx, sy);
        root_.paint_all(canvas);
        canvas.restore_to_count(saved);
    }

    View& root_; VellumMirrorMetalView* view_ = nil; Size size_{};
    uint32_t background_rgb_ = kEditorHostClearRgb; bool shares_keyboard_ = true;
    // An offscreen host presents into its own surface, with no parent view.
    bool offscreen_ = false;
    // Whether `editor_first_present` has been marked (see paint()).
    bool first_present_marked_ = false;
    // See Options::caller_presents_first_frame.
    bool caller_presents_first_frame_ = false;
    // The size and backing scale of the last frame that reached output.
    Size presented_size_{};
    CGFloat presented_scale_ = 0;
    bool gpu_ready_ = false;
    // Paints with Skia's raster backend into the layer's contents (see
    // present_cpu_frame()): an editor that asked for no GPU, or one whose GPU
    // could not be initialized.
    bool cpu_paint_ = false;
    View* gpu_notice_ = nullptr;
    float fixed_aspect_ratio_ = 0.0f;
    float design_width_ = 0.0f;
    float design_height_ = 0.0f;
    bool design_top_align_ = false;
    std::unique_ptr<render::GpuSurface> gpu_; std::unique_ptr<render::SkiaSurface> skia_;
    std::size_t presented_frame_count_ = 0;
    double graphite_surface_creation_ms_ = -1.0;
    double first_gpu_paint_to_present_ms_ = -1.0;
    // When the paint of the last frame that reached output started: a frame's
    // start, not its end.
    std::chrono::steady_clock::time_point last_present_at_{};
    std::shared_ptr<std::atomic<bool>> alive_ = std::make_shared<std::atomic<bool>>(true);
    bool settle_queued_ = false;
    // One queued frame at a time (see queue_paint()); whether a request that
    // did not come from a hover settle joined it; and whether a paint runs.
    bool paint_queued_ = false;
    std::uint64_t queued_paint_generation_ = 0;
    // Set when paint() restored the queued frame because it did not reach
    // output; consecutive frames that missed, for the retry's backoff.
    bool queued_paint_missed_ = false;
    int missed_frames_ = 0;
    // The retry waits at most 2^kMaxMissedFrameShift refreshes.
    static constexpr int kMaxMissedFrameShift = 4;
    bool queued_paint_starts_chain_ = false;
    bool painting_ = false;
    std::chrono::steady_clock::time_point paint_started_{};
    // The display-link frame driver (see start_frame_link()). The link thread
    // reads the flags and the generation below; everything else is
    // main-thread state.
    FrameClock frame_clock_;
    HostFramePump frame_pump_;
    mac_frame_timing::MacDisplayLinkDriver frame_link_;
    std::atomic<bool> needs_repaint_{false};
    std::atomic<bool> continuous_frames_{false};
    std::atomic<bool> frame_tick_queued_{false};
    std::atomic<bool> frame_link_stop_queued_{false};
    // Bumped each time a link starts; see frame_link_callback().
    std::atomic<std::uint64_t> frame_link_generation_{0};
    // Counted for the framework tests: every refresh the link thread sees, and
    // every queued tick dropped because its link had been replaced.
    std::atomic<std::uint64_t> frame_link_refreshes_{0};
    std::uint64_t stale_ticks_dropped_ = 0;
    CGDirectDisplayID bound_display_ = 0;
    id screen_observer_ = nil;
    bool frame_link_unavailable_ = false;
    // A resize or backing change the next paint applies to the surfaces.
    bool surfaces_stale_ = false;
    bool frame_link_logged_ = false;
    // Marks a paint in progress. A paint callback may destroy the host, so the
    // mark is cleared only while the host's token says it lives.
    struct PaintScope {
        PaintScope(MacPluginViewHost& host, std::shared_ptr<std::atomic<bool>> alive)
            : host_(host), alive_(std::move(alive)) { host_.painting_ = true; }
        ~PaintScope() {
            if (alive_->load(std::memory_order_acquire)) host_.painting_ = false;
        }
        PaintScope(const PaintScope&) = delete;
        PaintScope& operator=(const PaintScope&) = delete;
        MacPluginViewHost& host_;
        std::shared_ptr<std::atomic<bool>> alive_;
    };
    // Consecutive settles that changed hover, each settling a frame the
    // previous one painted; bounded so hover-dependent layout cannot repaint
    // forever.
    static constexpr int kMaxChainedHoverSettles = 2;
    int chained_hover_settles_ = 0;
    bool in_hover_settle_frame_ = false;
    // See paint(): which frames are presented with the transaction.
    struct Settling {
        explicit Settling(MacPluginViewHost& host) : host_(host), alive_(host.alive_) {
            ++host_.settling_depth_;
        }
        ~Settling() {
            if (alive_->load(std::memory_order_acquire)) --host_.settling_depth_;
        }
        Settling(const Settling&) = delete;
        Settling& operator=(const Settling&) = delete;
        MacPluginViewHost& host_;
        std::shared_ptr<std::atomic<bool>> alive_;
    };
    // Drops the paints AppKit requests while the host moves or resizes the
    // view; the host paints once afterwards.
    struct PaintHold {
        explicit PaintHold(MacPluginViewHost& host) : host_(host), was_(host.paint_held_) {
            host_.paint_held_ = true;
        }
        ~PaintHold() { host_.paint_held_ = was_; }
        PaintHold(const PaintHold&) = delete;
        PaintHold& operator=(const PaintHold&) = delete;
        MacPluginViewHost& host_;
        bool was_;
    };
    static constexpr std::chrono::milliseconds kOpenSettleWindow{1000};
    int settling_depth_ = 0;
    std::chrono::steady_clock::time_point parented_at_{};
    bool live_frame_presented_ = false;
    bool paint_held_ = false;
};

// One class per keyboard policy. Only the plug-in class shares the keyboard
// with its host; the owned class keeps the window view's full key delivery.
Class make_host_class(const char* name, bool shares_keyboard) {
    char n[128];
    std::snprintf(n, sizeof n, "%s_%p", name, reinterpret_cast<void*>(&make_host_class));
    if (Class old = objc_getClass(n)) return old;
    Class x = objc_allocateClassPair([VellumMirrorMetalView class], n, 0);
    add_method(x, @selector(accessibilityLabel), @encode(id), ^NSString*(id) { return @"Plugin UI"; });
    // A frame dropped while the view had no window is requested again when
    // it is back in one.
    add_typed_method(x, @selector(viewDidMoveToWindow), "v@:", ^(VellumMirrorMetalView* host) {
        objc_super sup{host, [VellumMirrorMetalView class]};
        reinterpret_cast<void (*)(objc_super*, SEL)>(objc_msgSendSuper)(
            &sup, @selector(viewDidMoveToWindow));
        if (host.window == nil || objc_getAssociatedObject(host, &kPaintWaitsForWindowKey) == nil)
            return;
        objc_setAssociatedObject(host, &kPaintWaitsForWindowKey, nil, OBJC_ASSOCIATION_RETAIN);
        if (host.repaintBlock) host.repaintBlock();
    });
    // An editor is an instrument surface: a press on a control while its
    // window is not key acts on the control instead of only bringing the
    // window forward. The window host's own view keeps AppKit's default.
    add_typed_method(x, @selector(acceptsFirstMouse:), std::string(@encode(BOOL)) + "@:@",
                     ^BOOL(id, NSEvent*) { return YES; });
    // The host schedules every frame itself and the view draws nothing through
    // AppKit, so a repaint request only goes to the host: marking the view for
    // AppKit's display pass would be work on every pointer move that draws
    // nothing.
    add_typed_method(x, @selector(setNeedsDisplay:), std::string("v@:") + @encode(BOOL),
                     ^(VellumMirrorMetalView* view, BOOL needs) {
                         if (needs && view.repaintBlock) view.repaintBlock();
                     });
    if (shares_keyboard) install_key_ownership(x);
    objc_registerClassPair(x);
    host_classes.fetch_add(1, std::memory_order_relaxed);
    return x;
}

Class host_class(bool shares_keyboard) {
    static Class shared = make_host_class("VellumPluginViewHost", true);
    static Class owned = make_host_class("VellumOwnedKeyboardViewHost", false);
    return shares_keyboard ? shared : owned;
}

void warm_editor_text() {
    @autoreleasepool {
        // The raster draw exercises paragraph shaping and glyph rasterization
        // without a window, a GPU device or access to the editor's view tree.
        if (canvas::bundled_typefaces_snapshot().empty()) return;
        auto surface = SkSurfaces::Raster(SkImageInfo::MakeN32Premul(160, 24));
        if (!surface) return;
        canvas::SkiaCanvas context(surface->getCanvas());
        context.set_font("JetBrains Mono", 12);
        context.fill_text("Level 0123456789", 1, 17);
        text_warms.fetch_add(1, std::memory_order_relaxed);
    }
}

struct EditorPrewarm {
    std::mutex mutex;
    std::thread worker;
    bool sealed = false;
    bool main_posted = false;

    ~EditorPrewarm() {
        if (worker.joinable()) worker.join();
    }
};

EditorPrewarm& editor_prewarm() {
    static EditorPrewarm state;
    return state;
}

void warm_editor_main_thread() {
    (void)host_class(true);
    install_view_accessibility_once();
    (void)cpu_retained_layers();
}
}

void set_plugin_editor_display_seam(PluginEditorDisplayResolver resolver,
                                    PluginEditorDisplayInterval interval) {
    g_display_resolver = resolver;
    g_display_interval = interval;
}

std::uint64_t plugin_editor_frame_link_refreshes(PluginViewHost& host) {
    auto* mac = dynamic_cast<MacPluginViewHost*>(&host);
    return mac != nullptr ? mac->frame_link_refreshes() : 0;
}

std::uint64_t plugin_editor_stale_ticks_dropped(PluginViewHost& host) {
    auto* mac = dynamic_cast<MacPluginViewHost*>(&host);
    return mac != nullptr ? mac->stale_ticks_dropped() : 0;
}

bool plugin_editor_frame_link_binding(PluginViewHost& host, std::uint32_t& display,
                                      float& nominal_dt) {
    auto* mac = dynamic_cast<MacPluginViewHost*>(&host);
    return mac != nullptr && mac->frame_link_binding(display, nominal_dt);
}

void install_view_accessibility_once() {
    static std::once_flag once;
    std::call_once(once, [] {
        install_view_accessibility();
        accessibility_installs.fetch_add(1, std::memory_order_relaxed);
    });
}

std::unique_ptr<PluginViewHost> make_platform_plugin_view_host(View& root, const PluginViewHost::Options& o) {
    return std::make_unique<MacPluginViewHost>(root,o);
}

PluginEditorPrewarmCounters plugin_editor_prewarm_counters() noexcept {
    constexpr auto relaxed = std::memory_order_relaxed;
    const auto canvas_counts = canvas::resource_counters();
    return {text_warms.load(relaxed), host_classes.load(relaxed),
            accessibility_installs.load(relaxed), cpu_layer_stores.load(relaxed),
            canvas_counts.platform_font_managers, canvas_counts.bundled_typeface_caches,
            canvas_counts.text_unicode_initializations, canvas_counts.paragraph_builds};
}
} // namespace vellum::view::detail

namespace vellum::view {
void prewarm_plugin_editor(platform::MainThreadScope* main_scope) {
    auto& state = detail::editor_prewarm();
    std::lock_guard lock(state.mutex);
    if (state.sealed) return;
    if (!state.worker.joinable()) {
        try {
            state.worker = std::thread([] {
                try {
                    detail::warm_editor_text();
                } catch (...) {
                    // The ordinary text paths still initialize on demand.
                }
            });
        } catch (const std::system_error&) {
            // Opening an editor still works when a worker could not start.
        }
    }
    if (main_scope && !state.main_posted)
        state.main_posted = main_scope->post(detail::warm_editor_main_thread);
}

void wait_for_plugin_editor_prewarm() {
    auto& state = detail::editor_prewarm();
    std::lock_guard lock(state.mutex);
    state.sealed = true;
    if (state.worker.joinable()) state.worker.join();
}
} // namespace vellum::view

