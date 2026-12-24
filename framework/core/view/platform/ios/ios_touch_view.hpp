#pragma once

// A UIView that turns UIKit touches into Vellum pointer events. The window and
// editor views, drawn by the GPU or the CPU, derive from it. Include it from Objective-C++ only.

#import <UIKit/UIKit.h>
#include <vellum/view/view.hpp>

@interface VellumTouchView : UIView
// The tree that receives touches. The host clears it before the tree is destroyed.
@property (nonatomic, assign) vellum::view::View* rootView;
// Maps a point in this view to the tree's root, undoing a design viewport's
// letterbox. nil means the two are the same.
@property (nonatomic, copy) vellum::view::Point (^pointTransform)(vellum::view::Point);
// Called when the view's scene, or the app that hosts its extension, becomes active.
@property (nonatomic, copy) void (^onActive)(void);
@end

// For the views drawn by the CPU, which have no frame loop: draws after every touch, and
// at every refresh while a gesture recognizer needs time to pass.
@interface VellumCpuTouchView : VellumTouchView
@end
