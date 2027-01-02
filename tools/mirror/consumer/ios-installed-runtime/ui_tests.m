// Drives app.mm with real touches and rotation, and checks screenshots and accessibility values.
#import <UIKit/UIKit.h>
#import <XCTest/XCTest.h>

typedef struct { int red, green, blue; } Pixel;

static const Pixel kRed = {255, 0, 0}, kGreen = {0, 255, 0}, kBlue = {0, 0, 255}, kYellow = {255, 255, 0};
static const Pixel kGrey = {128, 128, 128}, kMagenta = {255, 0, 255}, kCyan = {0, 255, 255};
static const Pixel kBlack = {0, 0, 0}, kOrange = {255, 128, 0};
static const int kTolerance = 8;

// Page coordinates from the centre of the window: x and y of each item on the card.
static const CGPoint kButton = {0, 5}, kSlider = {0, 55}, kStrip = {0, 95}, kGpuMark = {0, 115};
static const CGPoint kEmoji = {-55, -65}, kUnassigned = {55, -65};

@interface Shot : NSObject
@property(nonatomic) NSData *bytes;
@property(nonatomic) NSInteger width, height;
@property(nonatomic) CGFloat scale;
@end

@implementation Shot
- (Pixel)atX:(CGFloat)x y:(CGFloat)y {
    const NSInteger column = MIN(MAX((NSInteger)x, 0), self.width - 1), row = MIN(MAX((NSInteger)y, 0), self.height - 1);
    const uint8_t *p = (const uint8_t *)self.bytes.bytes + (row * self.width + column) * 4;
    return (Pixel){p[0], p[1], p[2]};
}
@end

@interface RuntimeTests : XCTestCase
@property(nonatomic) XCUIApplication *app;
@end

@implementation RuntimeTests

// Set by scripts/ios_installed_runtime.py for a second run, in which the app draws a wrong corner
// or keeps its GPU, and each of these tests must fail.
static BOOL appIsBroken(void) { return NSProcessInfo.processInfo.environment[@"RUNTIME_BREAK_APP"] != nil; }

+ (XCTestSuite *)defaultTestSuite {
    if (!appIsBroken()) return [super defaultTestSuite];
    XCTestSuite *suite = [XCTestSuite testSuiteWithName:@"RuntimeTests"];
    for (NSString *name in @[ @"testWindowDrawsAndAnimates", @"testWindowReplacesALostGpu", @"testEditorReplacesALostGpu" ])
        [suite addTest:[self testCaseWithSelector:NSSelectorFromString(name)]];
    return suite;
}

- (void)setUp {
    self.continueAfterFailure = NO;
    XCUIDevice.sharedDevice.orientation = UIDeviceOrientationPortrait;
}

- (void)launch:(NSString *)mode failedGpuStarts:(NSString *)count {
    self.app = [[XCUIApplication alloc] initWithBundleIdentifier:@"org.vellum.installed-ios-runtime"];
    const BOOL wrongColour = appIsBroken() && [mode isEqualToString:@"window"];
    self.app.launchArguments = [(wrongColour ? @"wrong-colour" : mode) componentsSeparatedByString:@" "];
    // MallocScribble overwrites large freed blocks. The app itself overwrites what a closed host deletes.
    NSMutableDictionary *environment = [@{@"APP_GPU_STARTS_FAIL" : count, @"MallocScribble" : @"1"} mutableCopy];
    if (appIsBroken()) environment[@"APP_KEEPS_GPU"] = @"1";
    self.app.launchEnvironment = environment;
    [self.app launch];
}

- (void)launch:(NSString *)mode { [self launch:mode failedGpuStarts:@"0"]; }

// The screen as upright sRGB pixels. A named shot is also kept in Documents.
- (Shot *)shot:(NSString *)name {
    XCUIScreenshot *screenshot = XCUIScreen.mainScreen.screenshot;
    UIImage *image = screenshot.image;
    if (name)
        [UIImagePNGRepresentation(image) writeToFile:[NSHomeDirectory() stringByAppendingFormat:@"/Documents/%@.png", name]
                                          atomically:YES];
    Shot *shot = [[Shot alloc] init];
    shot.scale = image.scale;
    shot.width = (NSInteger)round(image.size.width * image.scale);
    shot.height = (NSInteger)round(image.size.height * image.scale);
    NSMutableData *bytes = [NSMutableData dataWithLength:(NSUInteger)(shot.width * shot.height * 4)];
    CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGContextRef context = CGBitmapContextCreate(bytes.mutableBytes, (size_t)shot.width, (size_t)shot.height, 8,
                                                 (size_t)shot.width * 4, space, (CGBitmapInfo)kCGImageAlphaPremultipliedLast);
    CGColorSpaceRelease(space);
    CGContextTranslateCTM(context, 0, shot.height);
    CGContextScaleCTM(context, 1, -1);
    UIGraphicsPushContext(context);
    [image drawInRect:CGRectMake(0, 0, shot.width, shot.height)];
    UIGraphicsPopContext();
    CGContextRelease(context);
    shot.bytes = bytes;
    return shot;
}

static BOOL matches(Pixel pixel, Pixel wanted) {
    return abs(pixel.red - wanted.red) <= kTolerance && abs(pixel.green - wanted.green) <= kTolerance &&
           abs(pixel.blue - wanted.blue) <= kTolerance;
}

// What is wrong with the four corners inside `area`, or nil.
static NSString *cornersFault(Shot *shot, CGRect area) {
    const Pixel wanted[] = {kRed, kGreen, kBlue, kYellow};
    for (int i = 0; i < 4; ++i) {
        const CGFloat x = CGRectGetMinX(area) + CGRectGetWidth(area) * (i % 2 ? 0.9 : 0.1);
        const CGFloat y = CGRectGetMinY(area) + CGRectGetHeight(area) * (i / 2 ? 0.9 : 0.1);
        const Pixel pixel = [shot atX:x y:y];
        if (!matches(pixel, wanted[i]))
            return [NSString stringWithFormat:@"corner %d of %ldx%ld is %d,%d,%d", i, (long)shot.width,
                                              (long)shot.height, pixel.red, pixel.green, pixel.blue];
    }
    return nil;
}

static CGRect whole(Shot *shot) { return CGRectMake(0, 0, shot.width, shot.height); }

- (Pixel)pixel:(CGPoint)item in:(Shot *)shot zoom:(CGFloat)zoom {
    return [shot atX:shot.width / 2.0 + item.x * shot.scale * zoom y:shot.height / 2.0 + item.y * shot.scale * zoom];
}

- (void)waitForCorners:(NSString *)name {
    NSString *fault = nil;
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:10];
    do {
        Shot *shot = [self shot:name];
        fault = cornersFault(shot, whole(shot));
    } while (fault && deadline.timeIntervalSinceNow > 0);
    XCTAssertNil(fault, @"%@: %@", name, fault);
}

- (void)waitFor:(Pixel)wanted at:(CGPoint)item zoom:(CGFloat)zoom name:(NSString *)name {
    Pixel pixel = {0, 0, 0};
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:10];
    do {
        pixel = [self pixel:item in:[self shot:name] zoom:zoom];
        if (matches(pixel, wanted)) return;
    } while (deadline.timeIntervalSinceNow > 0);
    XCTFail(@"%@ is %d,%d,%d", name, pixel.red, pixel.green, pixel.blue);
}

- (void)waitUntilCovered:(CGPoint)item name:(NSString *)name {
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:10];
    do {
        const Pixel pixel = [self pixel:item in:[self shot:name] zoom:1];
        if (!matches(pixel, kGrey) && !matches(pixel, kMagenta)) return;
    } while (deadline.timeIntervalSinceNow > 0);
    XCTFail(@"%@: nothing covers the button", name);
}

- (XCUICoordinate *)coordinate:(CGPoint)item zoom:(CGFloat)zoom {
    XCUICoordinate *centre = [self.app coordinateWithNormalizedOffset:CGVectorMake(0.5, 0.5)];
    return [centre coordinateWithOffset:CGVectorMake(item.x * zoom, item.y * zoom)];
}

- (void)dragSlider {
    [[self coordinate:CGPointMake(-80, kSlider.y) zoom:1] pressForDuration:0.1
                                               thenDragToCoordinate:[self coordinate:CGPointMake(80, kSlider.y) zoom:1]];
}

// Saturated pixels in the label's box: how many of twelve hue ranges have at least 20.
- (int)hues:(CGPoint)item in:(Shot *)shot {
    int counts[12] = {0};
    const CGFloat half = 40 * shot.scale, x0 = shot.width / 2.0 + item.x * shot.scale, y0 = shot.height / 2.0 + item.y * shot.scale;
    for (CGFloat y = y0 - half; y < y0 + half; ++y)
        for (CGFloat x = x0 - half; x < x0 + half; ++x) {
            const Pixel p = [shot atX:x y:y];
            CGFloat hue, saturation, brightness, alpha;
            UIColor *colour = [UIColor colorWithRed:p.red / 255.0 green:p.green / 255.0 blue:p.blue / 255.0 alpha:1];
            [colour getHue:&hue saturation:&saturation brightness:&brightness alpha:&alpha];
            if (saturation > 0.4 && brightness > 0.3) ++counts[(int)(hue * 11.999)];
        }
    int filled = 0;
    for (int i = 0; i < 12; ++i) filled += counts[i] >= 20;
    return filled;
}

- (void)requireMovingStrip:(NSString *)name {
    [self waitFor:kOrange at:kStrip zoom:1 name:name];
    [self waitFor:kBlack at:kStrip zoom:1 name:name];
}

- (void)testScreenshotOfUIKitCorners {
    [self launch:@"uikit"];
    [self waitForCorners:@"uikit-portrait"];
    XCUIDevice.sharedDevice.orientation = UIDeviceOrientationLandscapeLeft;
    [self waitForCorners:@"uikit-landscape"];
}

- (void)testWrongColourIsRejected {
    [self launch:@"wrong-colour"];
    [self waitFor:kGrey at:kButton zoom:1 name:@"wrong-colour"];
    Shot *shot = [self shot:nil];
    XCTAssertTrue(matches([shot atX:shot.width * 0.1 y:shot.height * 0.1], kCyan));
    XCTAssertNotNil(cornersFault(shot, whole(shot)));
}

- (void)testWindowDrawsAndAnimates {
    [self launch:@"window"];
    [self waitForCorners:@"window-portrait"];
    [self requireMovingStrip:@"window-strip"];
    Shot *shot = [self shot:nil];
    XCTAssertGreaterThanOrEqual([self hues:kEmoji in:shot], 4, @"the emoji has no colours");
    XCTAssertEqual([self hues:kUnassigned in:shot], 0);
}

- (void)checkTouches:(NSString *)mode {
    [self launch:mode];
    [self waitFor:kGrey at:kButton zoom:1 name:@"touch-before"];
    [[self coordinate:kButton zoom:1] tap];
    [self waitFor:kMagenta at:kButton zoom:1 name:@"touch-tapped"];
    XCTAssertTrue(matches([self pixel:kSlider in:[self shot:nil] zoom:1], kGrey), @"the tap also reached the slider");
    [self dragSlider];
    [self waitFor:kCyan at:kSlider zoom:1 name:@"touch-dragged"];
}

- (void)testTouchReachesTheViewUnderTheFinger { [self checkTouches:@"window"]; }
- (void)testCpuWindowTouches { [self checkTouches:@"window cpu"]; }
- (void)testCpuEditorTouches { [self checkTouches:@"editor cpu"]; }

- (void)testHostedEditorVoiceOverQueries {
    [self launch:@"input-editor"];
    XCUIElementQuery *all = [self.app descendantsMatchingType:XCUIElementTypeAny];
    XCUIElement *gain = all[@"Gain"];
    XCTAssertTrue([gain waitForExistenceWithTimeout:10]);
    XCTAssertEqualObjects(gain.label, @"Gain");
    XCTAssertEqualObjects(gain.value, @"0");
    NSLog(@"VoiceOver hosted label=%@ value=%@", gain.label, gain.value);
    [all[@"Adjust"] tap];
    XCTAssertEqualObjects(gain.value, @"1");
    NSLog(@"VoiceOver hosted increment=%@", gain.value);
    [all[@"Adjust"] tap];
    XCTAssertEqualObjects(gain.value, @"0");
    NSLog(@"VoiceOver hosted decrement=%@", gain.value);
}

- (void)waitForFrame:(CGRect)expected of:(XCUIElement *)element stage:(NSString *)stage {
    NSPredicate *matchesFrame = [NSPredicate predicateWithBlock:^BOOL(id object, NSDictionary *bindings) {
        CGRect actual = ((XCUIElement *)object).frame;
        return fabs(actual.origin.x - expected.origin.x) <= 1 && fabs(actual.origin.y - expected.origin.y) <= 1 &&
               fabs(actual.size.width - expected.size.width) <= 1 && fabs(actual.size.height - expected.size.height) <= 1;
    }];
    XCTNSPredicateExpectation *ready = [[XCTNSPredicateExpectation alloc] initWithPredicate:matchesFrame object:element];
    XCTAssertEqual([XCTWaiter waitForExpectations:@[ready] timeout:10], XCTWaiterResultCompleted,
                   @"%@: Gain frame %@, expected %@", stage, NSStringFromCGRect(element.frame), NSStringFromCGRect(expected));
    NSLog(@"VoiceOver hosted %@ frame=%@ expected=%@", stage, NSStringFromCGRect(element.frame), NSStringFromCGRect(expected));
}

- (void)waitForViewportState:(NSString *)state {
    XCUIElement *probe = [self.app descendantsMatchingType:XCUIElementTypeAny][@"Viewport lifecycle"];
    NSPredicate *matchesState = [NSPredicate predicateWithFormat:@"value == %@", state];
    XCTNSPredicateExpectation *ready = [[XCTNSPredicateExpectation alloc] initWithPredicate:matchesState object:probe];
    XCTAssertEqual([XCTWaiter waitForExpectations:@[ready] timeout:10], XCTWaiterResultCompleted,
                   @"viewport lifecycle %@, expected %@", probe.value, state);
}

- (void)testGpuEditorGainFrameTracksViewportAndClear {
    [self launch:@"viewport-input-editor"];
    XCUIElementQuery *all = [self.app descendantsMatchingType:XCUIElementTypeAny];
    XCUIElement *gain = all[@"Gain"];
    XCTAssertTrue([gain waitForExistenceWithTimeout:10]);
    [self waitForViewportState:@"scaled"];
    const CGRect window = self.app.frame;
    const CGFloat side = MIN(window.size.width, window.size.height), scale = side / 320.0;
    XCTAssertGreaterThan(fabs(scale - 1), 0.1, @"the fixture must scale the design");
    XCTAssertGreaterThan(fabs(window.size.height - window.size.width) / 2, 10, @"the fixture must letterbox");
    // The card is centred and Gain lies at (-100, 35, 200, 40) relative to its centre.
    const CGFloat x = CGRectGetMidX(window), y = CGRectGetMidY(window);
    [self waitForFrame:CGRectMake(x - 100 * scale, y + 35 * scale, 200 * scale, 40 * scale) of:gain stage:@"scaled"];
    [all[@"Adjust"] tap];
    [self waitForViewportState:@"cleared"];
    [self waitForFrame:CGRectMake(x - 100, y + 35, 200, 40) of:gain stage:@"cleared"];
    [all[@"Adjust"] tap];
    [self waitForViewportState:@"destroyed"];
    XCTAssertFalse(gain.exists, @"the destroyed host must no longer expose Gain");
}

// The strip changes at every 30th call of the editor's idle callback.
- (void)testCpuEditorRunsItsIdleCallback {
    [self launch:@"editor cpu"];
    [self waitForCorners:@"cpu-editor-portrait"];
    [self requireMovingStrip:@"cpu-editor-strip"];
}

// The page draws no frames of its own. What changed while the app was away must show.
- (void)testStillWindowRedrawsWhenActive {
    [self launch:@"still"];
    [self waitFor:kGrey at:kSlider zoom:1 name:@"still-before"];
    [XCUIDevice.sharedDevice pressButton:XCUIDeviceButtonHome];
    XCTAssertTrue([self.app waitForState:XCUIApplicationStateRunningBackground timeout:20] ||
                  self.app.state == XCUIApplicationStateRunningBackgroundSuspended);
    [NSThread sleepForTimeInterval:3];
    [self.app activate];
    [self waitFor:kCyan at:kSlider zoom:1 name:@"still-after"];
}

// An extension hears from the app that hosts it instead of from a scene.
- (void)testStillEditorRedrawsWhenItsHostIsActive {
    [self launch:@"still-editor"];
    [self waitFor:kGrey at:kSlider zoom:1 name:@"still-editor-before"];
    [self waitFor:kCyan at:kSlider zoom:1 name:@"still-editor-after"];
}

// The slider has a long-press recognizer. When it claims the touch, the slider's press must end.
- (void)testRecognizerTakesOverAHeldTouch {
    [self launch:@"window"];
    [self waitFor:kGrey at:kSlider zoom:1 name:@"held-before"];
    [[self coordinate:kSlider zoom:1] pressForDuration:1.5];
    [self waitFor:kOrange at:kSlider zoom:1 name:@"held-after"];
    [self waitFor:kCyan at:kButton zoom:1 name:@"held-press-ended"];
}

// The app makes its first GPU starts fail, see app.mm. One failure must not
// leave it blank. With more failures than tries it stays blank, so the setting does work.
- (void)testWindowDrawsAfterAFailedGpuStart {
    [self launch:@"window" failedGpuStarts:@"99"];
    [NSThread sleepForTimeInterval:4];
    Shot *blank = [self shot:@"never-started"];
    XCTAssertNotNil(cornersFault(blank, whole(blank)), @"the GPU started although every start should fail");
    [self launch:@"window" failedGpuStarts:@"1"];
    [self waitForCorners:@"started-late"];
    [self requireMovingStrip:@"started-late"];
}

// UIKit cancels the touch while the finger is still down. That is not a click.
- (void)testCancelledTouch {
    [self launch:@"window"];
    [self waitFor:kGrey at:kButton zoom:1 name:@"cancel-control"];
    [[self coordinate:kButton zoom:1] pressForDuration:2];
    [self waitFor:kMagenta at:kButton zoom:1 name:@"cancel-control"];

    [self launch:@"cancel"];
    [self waitFor:kGrey at:kButton zoom:1 name:@"cancel-before"];
    [[self coordinate:kButton zoom:1] pressForDuration:2];
    [NSThread sleepForTimeInterval:1];
    XCTAssertTrue(matches([self pixel:kButton in:[self shot:@"cancel-button"] zoom:1], kGrey), @"a cancelled touch clicked");
    [[self coordinate:kButton zoom:1] tap];
    [self waitFor:kMagenta at:kButton zoom:1 name:@"cancel-then-tapped"];
}

// A tap on the button loses the GPU and changes the button's colour, which only a new GPU can show.
// The app marks each new GPU, because a tap that lost nothing would change the colour as well.
- (void)testWindowReplacesALostGpu { [self checkLostGpu:@"lost" always:@"losing"]; }
- (void)testEditorReplacesALostGpu { [self checkLostGpu:@"lost-editor" always:@"losing-editor"]; }
- (void)checkLostGpu:(NSString *)mode always:(NSString *)losing {
    [self launch:mode];
    [self waitFor:kGrey at:kButton zoom:1 name:[mode stringByAppendingString:@"-before"]];
    for (int loss = 1; loss <= 3; ++loss) {
        [[self coordinate:kButton zoom:1] tap];
        [self waitFor:loss == 1 ? kCyan : loss == 2 ? kOrange : kMagenta at:kGpuMark zoom:1
                 name:[NSString stringWithFormat:@"%@-replaced-%d", mode, loss]];
        [self waitFor:loss % 2 ? kMagenta : kGrey at:kButton zoom:1 name:[NSString stringWithFormat:@"%@-%d", mode, loss]];
    }
    [self waitForCorners:[mode stringByAppendingString:@"-corners"]];
    [self requireMovingStrip:[mode stringByAppendingString:@"-strip"]];
    // When every new GPU is lost too, the host gives up. The app then changes the button, which
    // must not show, and puts a cyan mark on the strip.
    [self launch:losing];
    [self waitFor:kCyan at:kStrip zoom:1 name:[losing stringByAppendingString:@"-given-up"]];
    XCTAssertTrue(matches([self pixel:kButton in:[self shot:losing] zoom:1], kGrey), @"a GPU was started again after the host gave up");
}

- (void)testRotation {
    [self launch:@"window"];
    [self waitForCorners:@"rotation-portrait"];
    Shot *portrait = [self shot:nil];
    XCUIDevice.sharedDevice.orientation = UIDeviceOrientationLandscapeLeft;
    [self waitForCorners:@"rotation-landscape"];
    Shot *landscape = [self shot:nil];
    XCTAssertGreaterThan(landscape.width, landscape.height);
    XCTAssertEqual(landscape.width, portrait.height);
    [[self coordinate:kButton zoom:1] tap];
    [self waitFor:kMagenta at:kButton zoom:1 name:@"rotation-tapped"];
    XCUIDevice.sharedDevice.orientation = UIDeviceOrientationPortrait;
    [self waitForCorners:@"rotation-back"];
    [self requireMovingStrip:@"rotation-strip"];
}

// The first screenshot after a return can be the picture iOS saved, so the app must
// show a state it never had before it left.
- (void)testBackgroundAndForeground {
    [self launch:@"window"];
    [self waitForCorners:@"background-before"];
    for (int round = 0; round < 3; ++round) {
        [XCUIDevice.sharedDevice pressButton:XCUIDeviceButtonHome];
        XCTAssertTrue([self.app waitForState:XCUIApplicationStateRunningBackground timeout:20] ||
                      self.app.state == XCUIApplicationStateRunningBackgroundSuspended);
        [NSThread sleepForTimeInterval:3];
        Shot *home = [self shot:@"background-home"];
        XCTAssertNotNil(cornersFault(home, whole(home)), @"the app is still on screen");
        [self.app activate];
        XCTAssertTrue([self.app waitForState:XCUIApplicationStateRunningForeground timeout:20]);
        [self waitForCorners:@"background-after"];
        [[self coordinate:kButton zoom:1] tap];
        [self waitFor:round % 2 ? kGrey : kMagenta at:kButton zoom:1 name:@"background-tapped"];
        [self requireMovingStrip:@"background-strip"];
    }
}

// The open list covers the button. A tap on a row must choose it and not press the button.
- (void)testDropdownCoversTheViewUnderIt { [self checkDropdown:@"dropdown"]; }
- (void)testCpuDropdownCoversTheViewUnderIt { [self checkDropdown:@"dropdown cpu"]; }
- (void)checkDropdown:(NSString *)mode {
    [self launch:mode];
    const CGPoint field = {0, -45}, second = {60, 11}, third = {60, 35};
    [self waitFor:kGrey at:kButton zoom:1 name:@"dropdown-before"];
    [[self coordinate:field zoom:1] tap];
    [self waitUntilCovered:kButton name:@"dropdown-open"];
    [[self coordinate:second zoom:1] tap];
    [self waitFor:kCyan at:kSlider zoom:1 name:@"dropdown-second"];
    [self waitFor:kGrey at:kButton zoom:1 name:@"dropdown-closed"];

    // A tap outside only closes the list.
    [[self coordinate:field zoom:1] tap];
    [self waitUntilCovered:kButton name:@"dropdown-open"];
    [[self coordinate:kStrip zoom:1] tap];
    [self waitFor:kGrey at:kButton zoom:1 name:@"dropdown-closed"];
    XCTAssertTrue(matches([self pixel:kSlider in:[self shot:nil] zoom:1], kCyan), @"the tap outside chose a row");

    [[self coordinate:field zoom:1] tap];
    [self waitUntilCovered:kButton name:@"dropdown-open"];
    [[self coordinate:third zoom:1] tap];
    [self waitFor:kOrange at:kSlider zoom:1 name:@"dropdown-third"];
}

// The popover must get the press. The button behind it and that button's long-press
// recognizer must not.
- (void)testPopoverCoversTheViewUnderIt {
    [self launch:@"popover"];
    [self waitFor:kOrange at:kButton zoom:1 name:@"popover-open"];
    [[self coordinate:kButton zoom:1] pressForDuration:1.5];
    [self waitFor:kCyan at:kSlider zoom:1 name:@"popover-held"];
    [[self coordinate:kStrip zoom:1] tap];
    [self waitFor:kGrey at:kButton zoom:1 name:@"popover-dismissed"];
    [[self coordinate:kButton zoom:1] pressForDuration:1.5];
    [self waitFor:kOrange at:kSlider zoom:1 name:@"popover-closed-held"];
}

// A drag handler closes the window and destroys its views while the finger is still down.
- (void)testDragHandlerClosesTheWindow {
    const CGPoint item = {-55, kSlider.y};
    [self launch:@"close"];
    [self waitFor:kGrey at:item zoom:1 name:@"close-before"];
    [self dragSlider];
    [self waitFor:kBlue at:item zoom:1 name:@"close-after"];
    XCTAssertEqual(self.app.state, XCUIApplicationStateRunningForeground);
}

- (void)testDesignViewportMapsTouches {
    [self launch:@"viewport"];
    const CGSize window = self.app.frame.size;
    const CGFloat side = MIN(window.width, window.height), zoom = side / 320;
    [self waitFor:kGrey at:kButton zoom:zoom name:@"viewport-before"];
    Shot *shot = [self shot:nil];
    const CGRect area = CGRectMake((window.width - side) / 2 * shot.scale, (window.height - side) / 2 * shot.scale,
                                   side * shot.scale, side * shot.scale);
    NSString *fault = cornersFault(shot, area);
    XCTAssertNil(fault, @"%@", fault);
    [[self coordinate:CGPointMake(kButton.x, kButton.y + 15) zoom:zoom] tap];
    [self waitFor:kMagenta at:kButton zoom:zoom name:@"viewport-tapped"];
}

- (void)testEditorDrawsAndTakesTouches {
    [self launch:@"editor"];
    [self waitForCorners:@"editor-portrait"];
    [self requireMovingStrip:@"editor-strip"];
    [[self coordinate:kButton zoom:1] tap];
    [self waitFor:kMagenta at:kButton zoom:1 name:@"editor-tapped"];
    [self dragSlider];
    [self waitFor:kCyan at:kSlider zoom:1 name:@"editor-dragged"];
    XCUIDevice.sharedDevice.orientation = UIDeviceOrientationLandscapeLeft;
    [self waitForCorners:@"editor-landscape"];
}

// The page of "clock-editor" changes only through the frame clock.
- (void)testEditorAnimatesWithoutAnIdleCallback { [self checkClock:@""]; }
- (void)testCpuEditorAnimatesWithoutAnIdleCallback { [self checkClock:@" cpu"]; }
- (void)checkClock:(NSString *)drawing {
    [self launch:[@"clock-editor" stringByAppendingString:drawing]];
    [self waitForCorners:@"clock-corners"];
    [self requireMovingStrip:@"clock-strip"];
    // Control: without a subscriber the strip keeps its first colour.
    [self launch:[@"still-editor" stringByAppendingString:drawing]];
    [self waitForCorners:@"clock-control"];
    for (int i = 0; i < 8; ++i, [NSThread sleepForTimeInterval:0.3])
        XCTAssertTrue(matches([self pixel:kStrip in:[self shot:@"clock-control"] zoom:1], kBlack), @"the strip moved by itself");
}

// Until the app allows it, only the editor's own background shows. A tap allows it.
- (void)testEditorDefersItsPresentation { [self checkDeferred:@"deferred-editor"]; }
- (void)testCpuEditorDefersItsPresentation { [self checkDeferred:@"deferred-editor cpu"]; }
- (void)checkDeferred:(NSString *)mode {
    [self launch:mode];
    [self waitFor:kCyan at:kButton zoom:1 name:@"deferred-before"];
    for (int i = 0; i < 5; ++i, [NSThread sleepForTimeInterval:0.5]) {
        Shot *shot = [self shot:@"deferred-before"];
        XCTAssertTrue(matches([self pixel:kButton in:shot zoom:1], kCyan), @"the editor was presented too early");
        XCTAssertTrue(matches([shot atX:shot.width * 0.1 y:shot.height * 0.9], kCyan), @"the background does not fill the editor");
    }
    [[self coordinate:kButton zoom:1] tap];
    [self waitForCorners:@"deferred-after"];
    [self requireMovingStrip:@"deferred-strip"];
}

// The app never tells the host about the new size; UIKit resizes the view.
- (void)testEditorFollowsAResizeFromOutside { [self checkOutsideResize:@""]; }
- (void)testCpuEditorFollowsAResizeFromOutside { [self checkOutsideResize:@" cpu"]; }
- (void)checkOutsideResize:(NSString *)drawing {
    [self launch:[@"fit-editor" stringByAppendingString:drawing]];
    [self waitForCorners:@"fit-portrait"];
    XCUIDevice.sharedDevice.orientation = UIDeviceOrientationLandscapeLeft;
    [self waitForCorners:@"fit-landscape"];
    [self waitFor:kCyan at:kSlider zoom:1 name:@"fit-size"];
    [[self coordinate:kButton zoom:1] tap];
    [self waitFor:kMagenta at:kButton zoom:1 name:@"fit-tapped"];
    // Control: a view that is not resized has its corners in the wrong places.
    XCUIDevice.sharedDevice.orientation = UIDeviceOrientationPortrait;
    [self launch:[@"stuck-editor" stringByAppendingString:drawing]];
    [self waitForCorners:@"stuck-portrait"];
    XCUIDevice.sharedDevice.orientation = UIDeviceOrientationLandscapeLeft;
    [NSThread sleepForTimeInterval:3];
    Shot *stuck = [self shot:@"stuck-landscape"];
    XCTAssertGreaterThan(stuck.width, stuck.height);
    XCTAssertNotNil(cornersFault(stuck, whole(stuck)), @"the control was resized");
}

// Control: a view the app keeps must be reported as kept.
- (void)testClosingFreesTheWindow { [self checkFreed:@"freed" kept:@"kept"]; }
- (void)testClosingFreesTheCpuWindow { [self checkFreed:@"freed cpu" kept:@"kept cpu"]; }
- (void)testClosingFreesTheEditor { [self checkFreed:@"freed-editor" kept:@"kept-editor"]; }
- (void)testClosingFreesTheCpuEditor { [self checkFreed:@"freed-editor cpu" kept:@"kept-editor cpu"]; }
- (void)checkFreed:(NSString *)freed kept:(NSString *)kept {
    for (NSString *mode in @[ kept, freed ]) {
        [self launch:mode];
        [self waitFor:kGrey at:kButton zoom:1 name:@"freed-before"];
        [[self coordinate:kButton zoom:1] tap];
        [self waitFor:mode == kept ? kOrange : kCyan at:kButton zoom:1 name:@"freed-after"];
    }
}

// The app closes the window or editor on the 30th frame, without a touch. The mark shows that
// the app went on afterwards.
- (void)testFrameCallbackClosesTheWindow { [self checkClosedByItself:@"clock-closed"]; }
- (void)testFrameCallbackClosesTheEditor { [self checkClosedByItself:@"clock-closed-editor"]; }
- (void)testFrameCallbackClosesTheCpuEditor { [self checkClosedByItself:@"clock-closed-editor cpu"]; }
- (void)checkClosedByItself:(NSString *)mode {
    [self launch:mode];
    [self waitFor:kCyan at:kButton zoom:1 name:@"closed-by-itself"];
    XCTAssertEqual(self.app.state, XCUIApplicationStateRunningForeground);
}

// The same from a view's layout, which the hosts run while they draw.
- (void)testLayoutClosesTheWindow { [self checkClosedByItself:@"layout-closed"]; }
- (void)testLayoutClosesTheCpuWindow { [self checkClosedByItself:@"layout-closed cpu"]; }
- (void)testLayoutClosesTheEditor { [self checkClosedByItself:@"layout-closed-editor"]; }
- (void)testLayoutClosesTheCpuEditor { [self checkClosedByItself:@"layout-closed-editor cpu"]; }

- (void)testHeldTouchClosesTheCpuWindow {
    [self launch:@"held-closed cpu"];
    [self waitFor:kGrey at:kSlider zoom:1 name:@"held-before"];
    [[self coordinate:kSlider zoom:1] pressForDuration:1.5];
    [self waitFor:kCyan at:kButton zoom:1 name:@"held-closed"];
    XCTAssertEqual(self.app.state, XCUIApplicationStateRunningForeground);
}

- (void)testSceneSurface {
    [self launch:@"scene"];
    [self waitForCorners:@"scene-portrait"];
    XCUIDevice.sharedDevice.orientation = UIDeviceOrientationLandscapeLeft;
    [self waitForCorners:@"scene-landscape"];
}

@end
