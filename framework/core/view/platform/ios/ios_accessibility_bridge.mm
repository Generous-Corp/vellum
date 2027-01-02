// iOS VoiceOver accessibility provider
// Maps Vellum View accessibility properties to UIAccessibility protocol.
//
// Each View with an AccessRole is exposed as a UIAccessibilityElement.
// The hosting UIView implements UIAccessibilityContainer to provide
// a flat list of accessible elements to VoiceOver.

#include <TargetConditionals.h>
#if TARGET_OS_IOS

#include "ios_touch_view.hpp"
#include <vellum/view/view.hpp>
#include <vellum/view/accessibility.hpp>
#include <vellum/view/view_lifecycle.hpp>
#import <UIKit/UIKit.h>

#include <vector>

// ── Role mapping ────────────────────────────────────────────────────────
//
// `@interface` / `@implementation` declarations may only appear at file
// scope (clang error: "Objective-C declarations may only appear in
// global scope"). Keep the C++ helpers and the Obj-C bridge class at
// the top level here and re-enter `namespace vellum::view` further down
// for the C++ entry point that the rest of vellum-view calls.

namespace {

// UIKit exposes no role string — a VoiceOver element is described by its
// TRAITS. The trait vocabulary is much narrower than NSAccessibility's role
// list, so several Vellum roles collapse onto Button (checkbox, radio, combo
// box, menu item, tab) — VoiceOver then announces "button" and the element's
// accessibilityValue carries the state. That is the correct UIKit idiom, not a
// gap: UIKit's own UISwitch/UISegmentedControl do the same. Structural roles
// (list / table / row / cell / group / dialog) carry no trait; the element is
// still reachable, it just isn't announced as a control.
//
// No `default:` — adding an AccessRole must be a compile error here, not a
// silent fall through to TraitNone.
UIAccessibilityTraits access_role_to_traits(vellum::view::View::AccessRole role) {
    using AccessRole = vellum::view::View::AccessRole;
    switch (role) {
        case AccessRole::slider:
        case AccessRole::scroll_bar:
            return UIAccessibilityTraitAdjustable;
        case AccessRole::toggle:
        case AccessRole::button:
        case AccessRole::checkbox:
        case AccessRole::radio:
        case AccessRole::combo_box:
        case AccessRole::menu_item:
        case AccessRole::tab:
            return UIAccessibilityTraitButton;
        case AccessRole::link:
            return UIAccessibilityTraitLink;
        case AccessRole::label:
            return UIAccessibilityTraitStaticText;
        case AccessRole::heading:
            return UIAccessibilityTraitHeader;
        case AccessRole::image:
            return UIAccessibilityTraitImage;
        case AccessRole::meter:
        case AccessRole::progress_bar:
            return UIAccessibilityTraitUpdatesFrequently;
        // Text entry: UIKit has no public "text field" trait; VoiceOver derives
        // it from the element responding to UITextInput. Vellum's element is a
        // plain UIAccessibilityElement, so it announces as untyped text-entry.
        // Tracked as a known iOS gap (see the ios skill).
        case AccessRole::text_field:
        case AccessRole::group:
        case AccessRole::list:
        case AccessRole::list_item:
        case AccessRole::table:
        case AccessRole::row:
        case AccessRole::cell:
        case AccessRole::tab_list:
        case AccessRole::menu:
        case AccessRole::dialog:
        case AccessRole::none:
            return UIAccessibilityTraitNone;
    }
    return UIAccessibilityTraitNone;
}

}  // namespace

// ── VellumAccessibilityElement ────────────────────────────────────────────

/// Bridges a Vellum View to UIAccessibility.
@interface VellumAccessibilityElement : UIAccessibilityElement {
@private
    vellum::view::ViewCapture _viewCapture;
    vellum::view::View* _rootView;
    std::weak_ptr<const std::uint64_t> _rootLifetime;
}
- (void)captureView:(vellum::view::View*)view root:(vellum::view::View*)root;
- (vellum::view::View*)liveView;
@end

@implementation VellumAccessibilityElement

- (void)captureView:(vellum::view::View*)view root:(vellum::view::View*)root {
    _viewCapture.set(view);
    _rootView = root;
    _rootLifetime = root ? root->import_binding_lifetime_token()
                         : std::weak_ptr<const std::uint64_t>{};
}

- (vellum::view::View*)liveView {
    if (!_rootView || _rootLifetime.expired()) return nullptr;
    return _viewCapture.live_in(*_rootView);
}

- (NSString *)accessibilityLabel {
    auto* view = [self liveView];
    if (!view) return nil;
    auto label = view->access_label();
    return label.empty() ? nil : [NSString stringWithUTF8String:label.c_str()];
}

- (NSString *)accessibilityValue {
    auto* view = [self liveView];
    if (!view) return nil;
    // Shared resolver (accessibility.hpp): value interface → text interface →
    // access_value slot → check/press state ("checked" / "unchecked" /
    // "mixed"). Reading only the slot left every slider / meter / text field
    // with an empty VoiceOver value; and because UIKit collapses checkbox /
    // toggle onto TraitButton, the state slot is the ONLY thing that makes a
    // checkbox announce more than "button" here (macOS has a native @YES/@NO
    // accessibilityValue for that; UIKit does not).
    const std::string value = vellum::view::accessibility_value_string(*view);
    return value.empty() ? nil : [NSString stringWithUTF8String:value.c_str()];
}

- (UIAccessibilityTraits)accessibilityTraits {
    auto* view = [self liveView];
    if (!view) return UIAccessibilityTraitNone;
    return access_role_to_traits(view->access_role());
}

- (CGRect)accessibilityFrameInContainerSpace {
    auto* view = [self liveView];
    if (!view) return CGRectZero;
    const auto painted = view->painted_bounds_in_root();
    id container = self.accessibilityContainer;
    if ([container isKindOfClass:[VellumTouchView class]]) {
        auto transform = [(VellumTouchView*)container rootToViewTransform];
        if (transform) {
            const auto a = transform({painted.x, painted.y});
            const auto b = transform({painted.x + painted.width, painted.y + painted.height});
            return CGRectMake(a.x, a.y, b.x - a.x, b.y - a.y);
        }
    }
    return CGRectMake(painted.x, painted.y, painted.width, painted.height);
}

- (CGRect)accessibilityFrame {
    CGRect frame = self.accessibilityFrameInContainerSpace;
    UIView* container = (UIView*)self.accessibilityContainer;
    if (!container || CGRectIsEmpty(frame)) return frame;
    return UIAccessibilityConvertFrameToScreenCoordinates(frame, container);
}

- (BOOL)isAccessibilityElement {
    auto* view = [self liveView];
    return view && vellum::view::is_accessibility_element(*view);
}

// ── Adjustable support (sliders, knobs) ─────────────────────────────────

- (void)adjustBy:(float)delta {
    const vellum::view::EditorCallScope call;
    auto* view = [self liveView];
    if (!view) return;
    [[self retain] autorelease];
    const vellum::view::DispatchLease lease(*view);
    view->on_accessibility_adjust(delta);
    if (auto* live = [self liveView]) live->request_repaint();
}

- (void)accessibilityIncrement { [self adjustBy:0.05f]; }
- (void)accessibilityDecrement { [self adjustBy:-0.05f]; }

@end

namespace vellum::view {

bool accessibility_elements_have_same_views(NSArray* first, NSArray* second) {
    if (first.count != second.count)
        return false;
    for (NSUInteger index = 0; index < first.count; ++index) {
        id firstElement = first[index];
        id secondElement = second[index];
        // A native child view stands for itself.
        if (firstElement == secondElement) continue;
        if (![firstElement isKindOfClass:[VellumAccessibilityElement class]] ||
            ![secondElement isKindOfClass:[VellumAccessibilityElement class]])
            return false;
        auto* firstView = [(VellumAccessibilityElement*)firstElement liveView];
        auto* secondView = [(VellumAccessibilityElement*)secondElement liveView];
        if (firstView != secondView)
            return false;
    }
    return true;
}

// ── Helper: collect accessible views ────────────────────────────────────

namespace {

void collect_accessible_views(View& root, std::vector<View*>& out) {
    for (size_t i = 0; i < root.child_count(); ++i) {
        auto* child = root.child_at(i);
        if (is_accessibility_element(*child))
            out.push_back(const_cast<View*>(child));
        collect_accessible_views(*const_cast<View*>(child), out);
    }
}

}  // namespace

/// Create accessibility elements for all accessible views in the tree.
/// Called by the hosting UIView to populate its accessibility container.
NSArray<UIAccessibilityElement *>* create_accessibility_elements(
    View& root, UIView* container) {

    std::vector<View*> accessible;
    collect_accessible_views(root, accessible);

    NSMutableArray* elements = [NSMutableArray arrayWithCapacity:accessible.size()];
    for (auto* view : accessible) {
        VellumAccessibilityElement* element =
            [[VellumAccessibilityElement alloc] initWithAccessibilityContainer:container];
        [element captureView:view root:&root];
        [elements addObject:element];
        [element release];
    }
    return elements;
}

}  // namespace vellum::view

#endif  // TARGET_OS_IOS
