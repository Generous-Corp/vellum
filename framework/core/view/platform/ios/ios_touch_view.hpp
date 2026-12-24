#pragma once

// A UIView that turns UIKit touches into Vellum pointer events. The GPU editor and
// window views derive from it. Include it from Objective-C++ only.

#import <UIKit/UIKit.h>
#include <vellum/view/view.hpp>

@interface VellumTouchView : UIView
// The tree that receives touches. The host clears it before the tree is destroyed.
@property (nonatomic, assign) vellum::view::View* rootView;
// Maps a point in this view to the tree's root, undoing a design viewport's
// letterbox. nil means the two are the same.
@property (nonatomic, copy) vellum::view::Point (^pointTransform)(vellum::view::Point);
@end
