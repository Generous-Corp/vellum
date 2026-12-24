#pragma once

// Import the editor contract, vellum/view/platform/ios_au_editor_controller.h,
// before this header. This one cannot: the SDK installs it outside the mirror,
// where headers do not reach into the mirrored view unit, and the contract's own
// place inside the mirror allows no audio framework.
#import <CoreAudioKit/CoreAudioKit.h>

#if TARGET_OS_IOS
// AUv3 extension controller supplied by the Vellum integration.
@interface VellumAUv3EditorController : AUViewController <AUAudioUnitFactory, VellumAUv3EditorControllerContract>
@property(nonatomic, strong) AUAudioUnit *boundUnit;
- (AUAudioUnit *)makeAudioUnitWithComponentDescription:(AudioComponentDescription)description
                                                error:(NSError **)error;
- (BOOL)editorLaunchAllowed;
@end
#endif
