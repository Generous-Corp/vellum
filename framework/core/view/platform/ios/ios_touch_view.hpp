#pragma once

// A UIView that turns UIKit touches into Vellum pointer events. The window and
// editor views, drawn by the GPU or the CPU, derive from it. Include it from Objective-C++ only.

#import <UIKit/UIKit.h>
#include <vellum/view/view.hpp>

namespace vellum::view {
// Shared by the standalone window host and embedded plug-in editor surfaces.
// The returned elements retain a live ViewCapture and must be queried on the
// main thread, like the UIKit accessibility container callbacks themselves.
NSArray<UIAccessibilityElement *>* create_accessibility_elements(
    View& root, UIView* container);

/// Return whether two accessibility snapshots contain the same Views and native child views.
/// Values and frames are live on each element and do not change the traversal list.
bool accessibility_elements_have_same_views(NSArray* first, NSArray* second);
}

@interface VellumTouchView : UIView
// The tree that receives touches. The host clears it before the tree is destroyed.
@property (nonatomic, assign) vellum::view::View* rootView;
// Maps a point in this view to the tree's root, undoing a design viewport's
// letterbox. nil means the two are the same.
@property (nonatomic, copy) vellum::view::Point (^pointTransform)(vellum::view::Point);
// Maps a point in the tree's root back to this view, applying the design
// viewport's letterbox. nil means the two are the same.
@property (nonatomic, copy) vellum::view::Point (^rootToViewTransform)(vellum::view::Point);
// Called when the view's scene, or the app that hosts its extension, becomes active.
@property (nonatomic, copy) void (^onActive)(void);
/// Refresh the cached VoiceOver list and report whether its View membership changed.
- (BOOL)refreshVellumAccessibilityElements;
@end

// For the views drawn by the CPU, which have no frame loop: draws after every touch, and
// at every refresh while a gesture recognizer needs time to pass.
@interface VellumCpuTouchView : VellumTouchView
@end
