#import <integrations/vellum-auv3-ios/ios_au_editor_controller.h>

#if TARGET_OS_IOS

@implementation VellumAUv3EditorController {
    VellumAUv3EditorContainer *_editorView;
}

@synthesize boundUnit = _boundUnit;

- (void)viewDidLoad {
    [super viewDidLoad];
    self.view.backgroundColor = [UIColor blackColor];
    self.preferredContentSize = CGSizeMake(400, 300);
    [self rebuildEditorIfReady];
}

- (void)setBoundUnit:(AUAudioUnit *)unit {
    if (![NSThread isMainThread]) {
        dispatch_async(dispatch_get_main_queue(), ^{ self.boundUnit = unit; });
        return;
    }
    if (_boundUnit == unit)
        return;
    // Detach while the old unit still owns the session's audio state.
    [self closeEditor];
    [_boundUnit release];
    _boundUnit = [unit retain];
    [self rebuildEditorIfReady];
}

- (AUAudioUnit *)createAudioUnitWithComponentDescription:(AudioComponentDescription)description
                                                  error:(NSError **)error {
    AUAudioUnit *unit = [self makeAudioUnitWithComponentDescription:description error:error];
    if (unit)
        self.boundUnit = unit;
    return unit;
}

- (AUAudioUnit *)makeAudioUnitWithComponentDescription:(AudioComponentDescription)description
                                                error:(NSError **)error {
    return nil;
}

- (BOOL)editorLaunchAllowed {
    return YES;
}

- (id<VellumAUv3EditorSession>)editorSessionForAudioUnit:(AUAudioUnit *)unit
                                         resizeRequest:(VellumAUv3ResizeRequest)resizeRequest {
    return nil;
}

- (void)rebuildEditorIfReady {
    if (!_boundUnit || !self.isViewLoaded || ![self editorLaunchAllowed])
        return;

    VellumAUv3EditorContainer *view = [[VellumAUv3EditorContainer alloc] initWithFrame:CGRectZero];
    if (![view openEditorForController:self]) {
        [view release];
        return;
    }
    _editorView = view;
    self.preferredContentSize = view.frame.size;
    view.frame = self.view.bounds;
    view.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [self.view addSubview:view];
}

- (void)closeEditor {
    VellumAUv3EditorContainer *view = _editorView;
    _editorView = nil;
    [view closeEditor];
    [view removeFromSuperview];
    [view release];
}

- (void)dealloc {
    // The session and its display callbacks share the main queue. A release
    // from another thread hands the editor view and the bound unit to the main
    // queue instead of waiting for it: the releasing thread may be the one the
    // main queue is waiting on. The unit outlives the session's detach.
    VellumAUv3EditorContainer *view = _editorView;
    AUAudioUnit *unit = _boundUnit;
    _editorView = nil;
    _boundUnit = nil;
    // Cut the session's pointer back to this controller before it is freed;
    // only the detach itself waits for the main queue.
    [view detachFromController];
    void (^teardown)(void) = ^{
        [view closeEditor];
        [view removeFromSuperview];
        [view release];
        [unit release];
    };
    if ([NSThread isMainThread])
        teardown();
    else
        dispatch_async(dispatch_get_main_queue(), teardown);
    [super dealloc];
}

@end
#endif
