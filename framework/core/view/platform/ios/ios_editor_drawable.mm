#include <TargetConditionals.h>

#if TARGET_OS_IOS && defined(VELLUM_HAS_SKIA)
#import "ios_editor_drawable.h"

@implementation VellumIOSEditorDrawable

+ (Class)layerClass {
    return [CAMetalLayer class];
}

- (CAMetalLayer*)metalLayer {
    return (CAMetalLayer*)self.layer;
}

- (void)didMoveToWindow {
    [super didMoveToWindow];
    if (self.onWindowChange) self.onWindowChange();
}

- (void)layoutSubviews {
    [super layoutSubviews];
    if (self.onLayout) self.onLayout();
}

- (void)dealloc {
    [_onWindowChange release];
    [_onLayout release];
    [super dealloc];
}

@end
#endif
