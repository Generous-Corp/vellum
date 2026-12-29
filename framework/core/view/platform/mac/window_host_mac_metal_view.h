#pragma once

#include <TargetConditionals.h>
#if TARGET_OS_OSX && defined(__OBJC__) && defined(PULP_HAS_SKIA)

#include "window_host_mac_view.h"

#import <QuartzCore/CAMetalLayer.h>

// Private CAMetalLayer-backed view used only by MacGpuWindowHost. Its
// implementation is separate because it owns no host state or VellumMirrorView ivars.
@interface VellumMirrorMetalView : VellumMirrorView
@property(nonatomic, readonly) CAMetalLayer* metalLayer;
@property(nonatomic, copy) dispatch_block_t repaintBlock;
@property(nonatomic, copy) dispatch_block_t backingChangedBlock;
@property(nonatomic, copy) dispatch_block_t frameChangedBlock;
@property(nonatomic) BOOL pulpLiveResizeActive;
@property(nonatomic) NSUInteger resizeCoverGeneration;
- (void)releaseResizeCoverAfterPresent;
// `createsDevice` NO leaves the layer without a Metal device: a host that
// paints on the CPU sets images as the layer's contents and never asks Metal
// for one. -initWithFrame: creates it.
- (instancetype)initWithFrame:(NSRect)frame createsDevice:(BOOL)createsDevice;
@end

#endif // TARGET_OS_OSX && defined(__OBJC__) && defined(PULP_HAS_SKIA)
