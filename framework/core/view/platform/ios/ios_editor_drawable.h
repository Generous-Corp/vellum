#pragma once

#import <QuartzCore/CAMetalLayer.h>
#import <UIKit/UIKit.h>

@interface VellumIOSEditorDrawable : UIView
@property (nonatomic, copy) void (^onWindowChange)(void);
@property (nonatomic, copy) void (^onLayout)(void);
@property (nonatomic, readonly) CAMetalLayer* metalLayer;
@end
