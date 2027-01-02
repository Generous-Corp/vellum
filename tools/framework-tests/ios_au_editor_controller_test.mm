// timing-stress-exempt: the clock is a 1 s deadline for the editor to open; the
// checks are about the calls the controller made.

#import <vellum/view/platform/ios_au_editor_controller.h>
#import <integrations/vellum-auv3-ios/ios_au_editor_controller.h>
#import <UIKit/UIKit.h>

#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/widgets.hpp>

#include <cstdio>
#include <cstdlib>
#include <cmath>
#include <memory>
#include <string>

// Only UIKit messages cross the installed editor boundary. The two mapping
// blocks let the CPU fixture emulate the viewport used by the GPU host.
@protocol EditorProbe <NSObject>
@property(nonatomic, copy) vellum::view::Point (^pointTransform)(vellum::view::Point);
@property(nonatomic, copy) vellum::view::Point (^rootToViewTransform)(vellum::view::Point);
- (BOOL)refreshVellumAccessibilityElements;
@end

namespace {
using vellum::view::PluginViewHost;
using vellum::view::View;

class AdjustableProofView : public View {
public:
    void on_accessibility_adjust(float delta) override {
        adjustments += delta > 0 ? 1 : -1;
        set_access_value(std::to_string(adjustments));
    }

    int adjustments = 0;
};

class ReplacingAdjustableView final : public AdjustableProofView {
public:
    void on_accessibility_adjust(float delta) override {
        auto* parent_view = parent();
        if (!parent_view) return;
        auto old = parent_view->remove_child(this);
        auto replacement = std::make_unique<AdjustableProofView>();
        replacement->set_access_role(View::AccessRole::slider);
        replacement->set_access_label("Gain");
        replacement->set_access_value(delta > 0 ? "1" : "-1");
        replacement->set_bounds(bounds());
        parent_view->add_child(std::move(replacement));
        parent_view->retire(std::move(old));
    }
};

void check(bool condition, const char *expression, int line) {
    if (!condition) {
        std::fprintf(stderr, "line %d: %s\n", line, expression);
        std::abort();
    }
}

#define CHECK(...) check((__VA_ARGS__), #__VA_ARGS__, __LINE__)

struct Calls {
    unsigned opened = 0;
    unsigned detached = 0;
    CGSize size = CGSizeZero;
    UIView *parent = nil;
    VellumAUv3ResizeRequest resize = nil;
    unsigned live_units = 0;
};
}

@interface IOSAUProofUnit : AUAudioUnit
@end

@implementation IOSAUProofUnit {
    Calls *_calls;
}

- (instancetype)initWithCalls:(Calls *)calls {
    AudioComponentDescription desc{};
    desc.componentType = kAudioUnitType_Effect;
    desc.componentSubType = 'TstE';
    desc.componentManufacturer = 'Vlum';
    if ((self = [super initWithComponentDescription:desc options:0 error:nil])) {
        _calls = calls;
        ++calls->live_units;
    }
    return self;
}

- (void)dealloc {
    --_calls->live_units;
    [super dealloc];
}
@end

@interface IOSAUProofSession : NSObject <VellumAUv3EditorSession>
- (instancetype)initWithCalls:(Calls *)calls resize:(VellumAUv3ResizeRequest)resize;
@end

@implementation IOSAUProofSession {
    Calls *_calls;
    std::unique_ptr<View> _root;
    std::unique_ptr<PluginViewHost> _host;
}

- (instancetype)initWithCalls:(Calls *)calls resize:(VellumAUv3ResizeRequest)resize {
    if ((self = [super init])) {
        _calls = calls;
        _calls->resize = [resize copy];
        _root = std::make_unique<View>();
        auto knob = std::make_unique<AdjustableProofView>();
        knob->set_access_role(View::AccessRole::slider);
        knob->set_access_label("Gain");
        knob->set_access_value("0");
        knob->set_bounds({10, 10, 100, 40});
        _root->add_child(std::move(knob));
        _host = PluginViewHost::create(*_root, PluginViewHost::Size{400, 300});
    }
    return self;
}

- (CGSize)editorSize { return CGSizeMake(400, 300); }

- (BOOL)attachToEditorView:(UIView *)view {
    if (!_host || !_host->try_attach_to_parent((__bridge void *)view))
        return NO;
    CHECK([NSThread isMainThread]);
    UIView* editor = (__bridge UIView*)_host->native_handle();
    CHECK(editor.superview == view);
    CHECK(editor.accessibilityElements.count == 1);
    UIAccessibilityElement* gain = editor.accessibilityElements[0];
    CHECK([gain.accessibilityLabel isEqual:@"Gain"]);
    CHECK([gain.accessibilityValue isEqual:@"0"]);
    [gain accessibilityIncrement];
    CHECK([gain.accessibilityValue isEqual:@"1"]);
    std::printf("AUv3 attached Gain=%s\n", gain.accessibilityValue.UTF8String);
    _calls->parent = view;
    ++_calls->opened;
    return YES;
}

- (void)editorHostResized:(CGSize)size {
    _calls->size = size;
    _host->set_size(static_cast<unsigned>(size.width), static_cast<unsigned>(size.height));
}

- (void)editorScaleChanged:(CGFloat)scale {}
- (void)editorVisibilityChanged:(BOOL)visible {}

- (void)detachEditor {
    CHECK([NSThread isMainThread]);
    CHECK(_calls->live_units > 0);
    [_calls->resize release];
    _calls->resize = nil;
    _host->detach();
    _host.reset();
    _calls->parent = nil;
    ++_calls->detached;
}
@end

@interface IOSAUProofController : VellumAUv3EditorController
@property(nonatomic) Calls *calls;
@property(nonatomic) BOOL hasEditor;
@end

@implementation IOSAUProofController

- (AUAudioUnit *)makeAudioUnitWithComponentDescription:(AudioComponentDescription)desc
                                                error:(NSError **)error {
    return [[[IOSAUProofUnit alloc] initWithCalls:self.calls] autorelease];
}

- (id<VellumAUv3EditorSession>)editorSessionForAudioUnit:(AUAudioUnit *)unit
                                         resizeRequest:(VellumAUv3ResizeRequest)resizeRequest {
    if (!self.hasEditor)
        return nil;
    return [[[IOSAUProofSession alloc] initWithCalls:self.calls resize:resizeRequest] autorelease];
}

@end

namespace {
void exercise_controller(bool view_first, bool clear_unit) {
    Calls calls;
    @autoreleasepool {
        IOSAUProofController *controller = [[IOSAUProofController alloc] init];
        controller.calls = &calls;
        controller.hasEditor = YES;
        if (view_first)
            [controller loadViewIfNeeded];

        AudioComponentDescription desc{};
        CHECK([controller createAudioUnitWithComponentDescription:desc error:nullptr] != nil);
        CHECK(calls.opened == (view_first ? 1u : 0u));
        [controller loadViewIfNeeded];
        CHECK(calls.opened == 1);
        CHECK(calls.parent.superview == controller.view);
        CHECK(calls.parent.subviews.count == 1);
        CHECK(CGSizeEqualToSize(controller.preferredContentSize, CGSizeMake(400, 300)));

        controller.view.frame = CGRectMake(0, 0, 640, 480);
        [calls.parent layoutIfNeeded];
        CHECK(CGSizeEqualToSize(calls.size, CGSizeMake(640, 480)));
        CHECK(calls.resize(CGSizeMake(720, 540)));
        CHECK(CGSizeEqualToSize(controller.preferredContentSize, CGSizeMake(720, 540)));
        CHECK(CGSizeEqualToSize(calls.parent.frame.size, CGSizeMake(640, 480)));
        controller.view.frame = CGRectMake(0, 0, 720, 540);
        [calls.parent layoutIfNeeded];
        CHECK(CGSizeEqualToSize(calls.size, CGSizeMake(720, 540)));

        if (clear_unit) {
            controller.boundUnit = nil;
            CHECK(calls.detached == 1);
            CHECK(controller.view.subviews.count == 0);

            controller.hasEditor = NO;
            CHECK([controller createAudioUnitWithComponentDescription:desc error:nullptr] != nil);
            CHECK(calls.opened == 1);
            CHECK(controller.view.subviews.count == 0);
        }
        [controller release];
    }
    CHECK(calls.detached == 1);
    CHECK(calls.resize == nil);
    CHECK(calls.live_units == 0);
}

void exercise_plugin_editor_voiceover() {
    @autoreleasepool {
        View root;
        auto knob = std::make_unique<AdjustableProofView>();
        knob->set_access_role(View::AccessRole::slider);
        knob->set_access_label("Gain");
        knob->set_access_value("0");
        knob->set_bounds({0, 0, 120, 40});
        root.add_child(std::move(knob));
        auto pan = std::make_unique<View>();
        pan->set_access_role(View::AccessRole::slider);
        pan->set_access_label("Pan");
        pan->set_access_value("center");
        pan->set_bounds({0, 40, 120, 40});
        root.add_child(std::move(pan));

        auto host = PluginViewHost::create(root, PluginViewHost::Size{400, 300});
        CHECK(host != nullptr);
        UIView *editor = (__bridge UIView *)host->native_handle();
        CHECK(editor != nil);

        ((UIView<EditorProbe>*)editor).rootToViewTransform = ^vellum::view::Point(vellum::view::Point p) {
            return {p.x * 2 + 7, p.y * 2 + 11};
        };
        NSArray *elements = editor.accessibilityElements;
        CHECK(elements.count == 2U);
        UIAccessibilityElement *element = elements[0];
        UIAccessibilityElement *second = elements[1];
        std::printf("VoiceOver elements=%lu order=%s,%s\n",
                    static_cast<unsigned long>(elements.count),
                    element.accessibilityLabel.UTF8String,
                    second.accessibilityLabel.UTF8String);
        CHECK(CGRectEqualToRect(element.accessibilityFrameInContainerSpace, CGRectMake(7, 11, 240, 80)));
        CHECK([element.accessibilityLabel isEqualToString:@"Gain"]);
        CHECK([second.accessibilityLabel isEqualToString:@"Pan"]);
        CHECK([element.accessibilityValue isEqualToString:@"0"]);
        CHECK((element.accessibilityTraits & UIAccessibilityTraitAdjustable) != 0);
        [element accessibilityIncrement];
        std::printf("VoiceOver increment value=%s\n", element.accessibilityValue.UTF8String);
        CHECK([element.accessibilityValue isEqualToString:@"1"]);
        [element accessibilityDecrement];
        std::printf("VoiceOver decrement value=%s\n", element.accessibilityValue.UTF8String);
        CHECK([element.accessibilityValue isEqualToString:@"0"]);
    }
}

void exercise_accessibility_list_change_guard() {
    @autoreleasepool {
        View root;
        auto knob = std::make_unique<AdjustableProofView>();
        knob->set_access_role(View::AccessRole::slider);
        knob->set_access_label("Gain");
        knob->set_access_value("0");
        knob->set_bounds({0, 0, 120, 40});
        root.add_child(std::move(knob));
        auto host = PluginViewHost::create(root, PluginViewHost::Size{400, 300});
        CHECK(host != nullptr);
        UIView<EditorProbe> *editor = (__bridge UIView<EditorProbe> *)host->native_handle();
        CHECK(editor != nil);
        CHECK(editor.accessibilityElements.count == 1U);
        NSHashTable* live = [NSHashTable weakObjectsHashTable];
        for (int query = 0; query < 100; ++query) {
            @autoreleasepool {
                auto extra = std::make_unique<View>();
                extra->set_access_role(View::AccessRole::button);
                extra->set_access_label("Temporary");
                auto* raw = extra.get();
                root.add_child(std::move(extra));
                CHECK(editor.accessibilityElements.count == 2U);
                [live addObject:editor.accessibilityElements[1]];
                root.remove_child(raw);
                CHECK(editor.accessibilityElements.count == 1U);
            }
        }
        CHECK(live.allObjects.count == 0);
        std::printf("VoiceOver queries=100 elements=%lu retired-live=%lu\n",
            (unsigned long)editor.accessibilityElements.count, (unsigned long)live.allObjects.count);
        // Rebuilding the same list must not be treated as a layout change.
        CHECK(![editor refreshVellumAccessibilityElements]);
        UIAccessibilityElement *element = editor.accessibilityElements[0];
        [element accessibilityIncrement];
        CHECK(![editor refreshVellumAccessibilityElements]);

        auto second = std::make_unique<View>();
        second->set_access_role(View::AccessRole::button);
        second->set_access_label("Reset");
        second->set_bounds({0, 40, 120, 40});
        root.add_child(std::move(second));
        CHECK([editor refreshVellumAccessibilityElements]);
        CHECK(![editor refreshVellumAccessibilityElements]);
        std::printf("VoiceOver list stable=1 changed-on-append=1\n");
    }
}

void exercise_native_child_accessibility() {
    @autoreleasepool {
        View root;
        auto knob = std::make_unique<AdjustableProofView>();
        knob->set_access_role(View::AccessRole::slider);
        knob->set_access_label("Gain");
        knob->set_bounds({0, 0, 120, 40});
        root.add_child(std::move(knob));
        auto host = PluginViewHost::create(root, PluginViewHost::Size{400, 300});
        CHECK(host != nullptr);
        UIView<EditorProbe> *editor = (__bridge UIView<EditorProbe> *)host->native_handle();
        CHECK(editor.accessibilityElements.count == 1U);

        NSHashTable* live = [NSHashTable weakObjectsHashTable];
        @autoreleasepool {
            UIView* label = [[[UIView alloc] init] autorelease];
            label.isAccessibilityElement = YES;
            label.accessibilityLabel = @"Licence";
            [live addObject:label];
            CHECK(host->attach_native_child_view((__bridge void *)label, 0, 50, 120, 40));
            CHECK([editor refreshVellumAccessibilityElements]);
            NSArray* elements = editor.accessibilityElements;
            CHECK(elements.count == 2U);
            CHECK([[elements[0] accessibilityLabel] isEqual:@"Gain"]);
            CHECK(elements[1] == label);
            CHECK([editor accessibilityElementCount] == 2);
            CHECK([editor accessibilityElementAtIndex:1] == label);
            CHECK([editor indexOfAccessibilityElement:label] == 1);
            // Nothing changed, so nothing may be reported.
            CHECK(![editor refreshVellumAccessibilityElements]);
            label.hidden = YES;
            CHECK([editor refreshVellumAccessibilityElements]);
            CHECK(editor.accessibilityElements.count == 1U);
            label.hidden = NO;
            CHECK([editor refreshVellumAccessibilityElements]);
            host->detach_native_child_view((__bridge void *)label);
        }
        // Checked before the next query: the list itself must not keep the view.
        CHECK(live.allObjects.count == 0);
        CHECK(![editor refreshVellumAccessibilityElements]);
        CHECK(editor.accessibilityElements.count == 1U);

        // A host that goes away with a child still attached.
        UIView* last = [[[UIView alloc] init] autorelease];
        CHECK(host->attach_native_child_view((__bridge void *)last, 0, 50, 120, 40));
        CHECK(editor.accessibilityElements.count == 2U);
        host.reset();
        std::printf("VoiceOver native child attached=1 detached=1\n");
    }
}

void exercise_accessibility_adjustment_replacement() {
    @autoreleasepool {
        View root;
        auto knob = std::make_unique<ReplacingAdjustableView>();
        knob->set_access_role(View::AccessRole::slider);
        knob->set_access_label("Gain");
        knob->set_access_value("0");
        knob->set_bounds({0, 0, 120, 40});
        root.add_child(std::move(knob));
        auto host = PluginViewHost::create(root, PluginViewHost::Size{400, 300});
        CHECK(host != nullptr);
        UIView *editor = (__bridge UIView *)host->native_handle();
        UIAccessibilityElement *element = editor.accessibilityElements[0];
        [[element retain] autorelease];
        [element accessibilityIncrement];
        CHECK(editor.accessibilityElements.count == 1U);
        CHECK(element.accessibilityLabel == nil);
        CHECK([[editor.accessibilityElements[0] accessibilityValue] isEqual:@"1"]);
        std::printf("VoiceOver adjustment replacement=1\n");
    }
}

}

// The factory can run before the main queue applies the binding.
void exercise_factory_queue() {
    Calls calls;
    @autoreleasepool {
        IOSAUProofController *controller = [[IOSAUProofController alloc] init];
        controller.calls = &calls;
        controller.hasEditor = YES;
        [controller loadViewIfNeeded];

        auto group = dispatch_group_create();
        dispatch_group_async(group, dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{
            @autoreleasepool {
                AudioComponentDescription desc{};
                CHECK([controller createAudioUnitWithComponentDescription:desc error:nullptr] != nil);
            }
        });
        CHECK(dispatch_group_wait(group, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC)) == 0);
        dispatch_release(group);

        CHECK(calls.opened == 0);
        NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:1];
        while (calls.opened == 0 && deadline.timeIntervalSinceNow > 0)
            [NSRunLoop.mainRunLoop runMode:NSDefaultRunLoopMode beforeDate:deadline];
        CHECK(calls.opened == 1);
        CHECK(controller.boundUnit != nil);
        [controller release];
    }
    CHECK(calls.detached == 1);
    CHECK(calls.live_units == 0);
}

int main(int argc, char** argv) {
    // Each contract can run independently against a parent SDK.
    if (argc == 2) {
        const std::string name(argv[1]);
        if (name == "voiceover") exercise_plugin_editor_voiceover();
        else if (name == "ownership") exercise_accessibility_list_change_guard();
        else if (name == "native-child") exercise_native_child_accessibility();
        else return 2;
        return 0;
    }
    exercise_plugin_editor_voiceover();
    exercise_accessibility_list_change_guard();
    exercise_native_child_accessibility();
    exercise_accessibility_adjustment_replacement();
    exercise_controller(true, true);
    exercise_controller(false, false);
    exercise_factory_queue();
    std::puts("AUv3 attach, resize and teardown: ok");
}
