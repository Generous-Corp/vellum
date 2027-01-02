// The app under test in ui_tests.m. It includes only headers from the installed SDK, with
// one exception that is explained below.
// The first launch argument picks what fills the window:
//   window        a Vellum View tree in the GPU window host
//   wrong-colour  the same with a cyan top-left corner, which the test must reject
//   viewport      the same, letterboxed by a design viewport
//   cancel        the same, with a UIKit recognizer that takes over touches held for a second
//   dropdown      the same, with a dropdown whose open list covers the button
//   popover       the same, with an open popover that covers the button
//   close         the same, closed and destroyed by a drag, which leaves plain UIViews
//   still         the same without a frame loop; the slider changes colour in the background
//   editor        the same page in the plug-in editor host, as an AUv3 shows it
//   input-editor  adjustable Gain in the plug-in editor
//   viewport-input-editor  Gain's screen frame through a scaled editor, clearing and teardown
//   still-editor  that editor without a frame loop, told that its extension became active
//   lost, lost-editor  the window or editor, which loses its GPU at every tap on the button and
//                 gets a mark in another colour for each new one
//   losing, losing-editor  the same, but every GPU is lost after a few frames
//   clock-editor  the editor without an idle callback; the page moves with the frame clock
//   deferred-editor  an editor that may not present until a tap, on a background of its own
//   fit-editor, stuck-editor  only UIKit resizes the editor's view, or nothing does
//   freed, freed-editor  a tap closes the window or editor; a mark tells whether UIKit freed it
//   kept, kept-editor  the same, but the app itself keeps the view
//   clock-closed, clock-closed-editor  a frame clock callback closes the window or editor
//   layout-closed, layout-closed-editor  a view's layout closes the window or editor
//   held-closed   a gesture recognizer closes the window during a held touch
//   scene         a graphics scene on SkiaDawnSurface, without the window host
//   uikit         plain UIViews, to show that the test reads a screenshot correctly
// A second argument, "cpu", draws a window or editor without the GPU.
// APP_KEEPS_GPU in the environment disconnects the taps from the GPU, which the test must notice.
// APP_GPU_STARTS_FAIL=N in the environment makes the first N GPU starts fail.
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#import <UIKit/UIKit.h>
#include <objc/runtime.h>
#include <malloc/malloc.h>
#include <sys/mman.h>

#include <vellum/graphics/dawn_native_bootstrap.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>
#include <vellum/view/gesture.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/widgets.hpp>
#include <vellum/view/window_host.hpp>

#include <webgpu/webgpu_cpp.h>

// The SDK keeps this header to itself. Only lose_gpu() needs it, and the shipped
// library must not offer a way to lose the GPU.
#include "../../../../framework/core/render/include/vellum/render/gpu_surface.hpp"

#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <memory>
#include <new>
#include <string>
#include <utility>

// Observe block lifetime without installing a transform or importing the host's private header.
@protocol ViewportTransformProbe
@property(nonatomic, readonly) vellum::view::Point (^rootToViewTransform)(vellum::view::Point);
@property(nonatomic, readonly) vellum::view::Point (^pointTransform)(vellum::view::Point);
@end

// From the close of a host on, deleted objects are overwritten and never reused, so a host
// that goes on after its own close is likely to crash. MallocScribble does not do this for
// small blocks.
static std::atomic<bool> keep_deleted{false};
void operator delete(void* memory) noexcept {
    if (memory && keep_deleted)
        std::memset(memory, 0x55, malloc_size(memory));
    else
        std::free(memory);
}

namespace {

namespace vg = vellum::graphics;
namespace vv = vellum::view;

constexpr float kDesign = 320.0F;  // the side of the square design viewport

vellum::canvas::Color colour(std::uint32_t rgb) {
    return vellum::canvas::Color::rgba8((rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF);
}

// Setting a colour alone does not ask the host for a frame.
void recolour(vv::View& view, std::uint32_t rgb) {
    view.set_background_color(colour(rgb));
    view.request_repaint();
}

struct Slider : vv::View {
    float start = 0.0F;
    void on_mouse_down(vv::Point point) override { start = point.x; }
    void on_mouse_drag(vv::Point point) override {
        if (point.x - start > 60.0F) recolour(*this, 0x00FFFF);
    }
    // The press ends with a release once a recognizer has claimed the touch.
    void on_mouse_up(vv::Point) override {
        if (held) recolour(*this, 0xFF8000);
    }
    bool held = false;
    int accessibility_value = 0;
    void on_accessibility_adjust(float delta) override {
        accessibility_value += delta > 0 ? 1 : -1;
        set_access_value(std::to_string(accessibility_value));
        std::fprintf(stderr, "VoiceOver hosted adjusted value=%d\n", accessibility_value);
    }
};

struct Popover : vv::View {
    std::function<void()> pressed;
    void on_mouse_down(vv::Point) override { pressed(); }
};

NSString* argument(NSUInteger index) {
    NSArray<NSString*>* all = NSProcessInfo.processInfo.arguments;
    return index < all.count ? all[index] : @"";
}

bool uses_gpu() { return ![argument(2) isEqualToString:@"cpu"]; }

// Four different corners, so a flip, a rotation or swapped channels all show. The
// white card holds an emoji, a code point no font has, a button, a slider and a
// strip that changes colour for as long as frames are drawn.
struct Page {
    // The hosts lay the tree out before every frame. These views keep the bounds they get here.
    struct Fixed : vv::View {
        std::function<void()> place;
        void layout_children() override { if (place) place(); }
    };
    Fixed root;
    vv::View* corners[4] = {};
    vv::View* card = nullptr;
    vv::View* strip = nullptr;
    Slider* slider = nullptr;
    vv::View* button = nullptr;
    bool pressed = false;
    bool ended = false;
    int ticks = 0;
    std::function<void()> on_press;
    std::function<void()> on_tick;
    std::function<void()> on_hold;

    explicit Page(const std::string& mode) {
        const std::uint32_t colours[] = {mode == "wrong-colour" ? 0x00FFFFU : 0xFF0000U, 0x00FF00U,
                                         0x0000FFU, 0xFFFF00U};
        for (int i = 0; i < 4; ++i) corners[i] = add(root, std::make_unique<vv::View>(), colours[i]);
        card = add(root, std::make_unique<Fixed>(), 0xFFFFFF);
        root.place = [this] { place(root.bounds().width / 2, root.bounds().height / 2); };
        label("\xF0\x9F\x8C\x88", 20);  // U+1F308 rainbow
        label("\xCD\xB8", 130);         // U+0378, unassigned
        // Behind the button in the tree, so only overlay routing puts them in front.
        Popover* popover = nullptr;
        if (mode == "dropdown") {
            auto child = std::make_unique<vv::ComboBox>();
            child->set_items({"One", "Two", "Three"});
            child->on_change = [this](int index) { recolour(*slider, index == 1 ? 0x00FFFF : 0xFF8000); };
            child->set_bounds({20, 60, 200, 40});
            card->add_child(std::move(child));
        } else if (mode == "popover") {
            auto child = std::make_unique<Popover>();
            popover = child.get();
            add(*card, std::move(child), 0xFF8000);
            popover->set_bounds({15, 105, 210, 50});
            popover->pressed = [this] { recolour(*slider, 0x00FFFF); };
            popover->on_overlay_dismissed = [this, popover] {
                popover->set_visible(false);
                root.request_repaint();
            };
        }
        button = add(*card, std::make_unique<vv::View>(), 0x808080);
        button->set_bounds({20, 110, 200, 40});
        button->on_click = [this] {
            pressed = !pressed;
            std::fprintf(stderr, "%.2f click\n", CACurrentMediaTime());
            if (on_press) on_press();
            recolour(*button, pressed ? 0xFF00FF : 0x808080);
        };
        // Under the popover, so it must not hear touches there.
        if (popover)
            button->add_gesture_recognizer(std::make_unique<vv::LongPressRecognizer>())
                .on_began = [this](vv::GestureRecognizer&) { recolour(*slider, 0xFF8000); };
        // A recognizer that has not claimed the touch must not stop the drag.
        auto child = std::make_unique<Slider>();
        slider = child.get();
        add(*card, std::move(child), 0x808080);
        slider->set_bounds({20, 160, 200, 40});
        slider->add_gesture_recognizer(std::make_unique<vv::LongPressRecognizer>())
            .on_began = [this](vv::GestureRecognizer&) {
                slider->held = true;
                if (on_hold) on_hold();
            };
        strip = add(*card, std::make_unique<vv::View>(), 0x000000);
        strip->set_bounds({20, 210, 200, 20});
        if (mode == "input-editor" || mode == "viewport-input-editor") {
            slider->set_access_role(vv::View::AccessRole::slider);
            slider->set_access_label("Gain");
            slider->set_access_value("0");
            button->set_bounds({20, 60, 200, 40});
            button->set_access_role(vv::View::AccessRole::button);
            button->set_access_label("Adjust");
        }
        if (popover) popover->claim_overlay();
    }

    static vv::View* add(vv::View& parent, std::unique_ptr<vv::View> child, std::uint32_t rgb) {
        auto* raw = child.get();
        raw->set_background_color(colour(rgb));
        parent.add_child(std::move(child));
        return raw;
    }

    void label(const char* text, float x) {
        auto child = std::make_unique<vv::Label>(text);
        child->set_font_size(64);
        child->set_text_color(colour(0x000000));
        child->set_bounds({x, 15, 90, 90});
        card->add_child(std::move(child));
    }

    void place(float w, float h) {
        for (int i = 0; i < 4; ++i)
            corners[i]->set_bounds({static_cast<float>(i % 2) * w, static_cast<float>(i / 2) * h, w, h});
        card->set_bounds({w - 120, h - 125, 240, 250});
    }

    void tick() {
        if (++ticks % 30 == 0) std::fprintf(stderr, "%.2f tick %d\n", CACurrentMediaTime(), ticks);
        if (ticks % 30 == 0)
            recolour(*strip, ticks % 60 == 0 ? 0x000000 : 0xFF8000);
        // Once the finger is up, no press may remain, even one a recognizer took.
        if (slider->held && !ended && root.tree_interaction().pressed_targets.empty()) {
            ended = true;
            recolour(*button, 0x00FFFF);
        }
        if (on_tick) on_tick();
    }
};

unsigned long gpu_starts_to_fail() {
    const char* count = std::getenv("APP_GPU_STARTS_FAIL");
    return count ? std::strtoul(count, nullptr, 10) : 0;
}

// Dawn cannot start without a Metal command queue, so the first ones are refused here. The
// SDK itself has no setting for this.
void fail_gpu_starts(unsigned long starts) {
    if (starts == 0) return;
    id<MTLDevice> device = [MTLCreateSystemDefaultDevice() autorelease];
    Method method = class_getInstanceMethod([device class], @selector(newCommandQueue));
    using NewQueue = id (*)(id, SEL);
    static NewQueue original = nullptr;
    original = reinterpret_cast<NewQueue>(method_getImplementation(method));
    method_setImplementation(method, imp_implementationWithBlock(^id(id receiver) {
        static unsigned long refused = 0;
        if (refused >= starts) return original(receiver, @selector(newCommandQueue));
        std::fprintf(stderr, "%.2f refused Metal queue %lu\n", CACurrentMediaTime(), ++refused);
        return nil;
    }));
}

// As when iOS takes the GPU away. Returns whether there was one to lose.
template <class Host> bool lose_gpu(Host& host) {
    auto* gpu = host.gpu_surface();
    std::fprintf(stderr, "%.2f %s\n", CACurrentMediaTime(), gpu ? "lose the GPU" : "no GPU to lose");
    if (gpu)
        static_cast<wgpu::Device*>(gpu->dawn_device_handle())
            ->ForceLoss(wgpu::DeviceLostReason::Unknown, "a test lost it");
    return gpu != nullptr;
}

// A UIKit view `y` points under the centre of the window.
void add_mark(UIWindow* window, CGFloat y, UIColor* fill) {
    UIView* mark = [[[UIView alloc] initWithFrame:CGRectMake(0, 0, 60, 20)] autorelease];
    mark.center = CGPointMake(window.bounds.size.width / 2, window.bounds.size.height / 2 + y);
    mark.backgroundColor = fill;
    [window addSubview:mark];
}

UIWindow* first_window() {
    return ((UIWindowScene*)UIApplication.sharedApplication.connectedScenes.anyObject).windows.firstObject;
}

// Loses the GPU at each press. UIKit marks the card once the host has another device than the
// lost one: cyan for the first loss, orange for the second, magenta for the third.
template <class Host> void lose_gpu_at_each_press(Page& page, Host& host) {
    auto losses = std::make_shared<int>(0);
    if (!std::getenv("APP_KEEPS_GPU"))
        page.on_press = [&host, losses] { *losses += lose_gpu(host); };
    // Holding the last device keeps its address from being used for the next one.
    page.on_tick = [&host, losses, device = wgpu::Device(), replaced = 0]() mutable {
        auto* gpu = host.gpu_surface();
        if (!gpu) return;
        const wgpu::Device now = *static_cast<wgpu::Device*>(gpu->dawn_device_handle());
        if (device && now.Get() != device.Get() && ++replaced == *losses) {
            std::fprintf(stderr, "%.2f new GPU after loss %d\n", CACurrentMediaTime(), replaced);
            UIColor* colours[] = {UIColor.cyanColor, UIColor.orangeColor, UIColor.magentaColor};
            add_mark(first_window(), 115, colours[(replaced - 1) % 3]);
        }
        device = now;
    };
}

// What a closed host must free. Weak references, so they do not keep it.
id watched_window = nil, watched_view = nil;

void watch(UIWindow* window, UIView* view) {
    objc_storeWeak(&watched_window, window);
    objc_storeWeak(&watched_view, view);
    keep_deleted = true;
    if ([argument(1) hasPrefix:@"kept"]) [view retain];
}

// Marks the button's place cyan once both are gone, or orange when that takes too long.
void report_freed(UIWindow* shown) {
    __block int checks = 0;
    [NSTimer scheduledTimerWithTimeInterval:0.5 repeats:YES block:^(NSTimer* timer) {
        @autoreleasepool {
            const bool window = objc_loadWeak(&watched_window), view = objc_loadWeak(&watched_view);
            if ((window || view) && ++checks < 10) return;
            std::fprintf(stderr, "%.2f closed: window %s, view %s\n", CACurrentMediaTime(),
                         window ? "kept" : "freed", view ? "kept" : "freed");
            add_mark(shown, 5, window || view ? UIColor.orangeColor : UIColor.cyanColor);
            [timer invalidate];
        }
    }];
}

// Calls `close` from the page's 30th frame clock callback. That destroys the page and its clock.
void close_from_frame_clock(Page& page, std::function<void()> close) {
    auto* clock = page.root.frame_clock();
    if (!clock) {
        std::fprintf(stderr, "error: no frame clock\n");
        return;
    }
    clock->subscribe([close = std::move(close), frames = std::make_shared<int>(0)](float) {
        if (++*frames == 30) close();
        return true;
    });
}

// Calls `close` from the page's layout, a second after the start.
void close_from_layout(Page& page, std::function<void()> close) {
    auto due = std::make_shared<bool>(false);
    page.root.place = [due, place = page.root.place, close = std::move(close)] {
        place();
        if (std::exchange(*due, false)) close();
    };
    [NSTimer scheduledTimerWithTimeInterval:1 repeats:NO block:^(NSTimer*) {
        *due = true;
        page.root.request_repaint();
    }];
}

// The framework does not allow a view to be destroyed by its own layout or recognizer, so
// there the page goes after the host.
template <class Pointer> void destroy(Pointer page) {
    if (![argument(1) hasPrefix:@"layout"] && ![argument(1) hasPrefix:@"held"]) return;
    auto* later = page.release();
    dispatch_async(dispatch_get_main_queue(), ^{ Pointer{later}; });
}

// Loses every GPU after five ticks, too soon for the host to trust it, until the host stops
// replacing it. Then the button changes colour, which nothing can draw any more. A cyan UIKit
// mark over the strip follows once the host has had time to draw. Ticks are counted instead of
// seconds, so a slow simulator changes nothing.
template <class Host> void keep_losing_gpu(Page& page, Host& host) {
    page.on_tick = [&page, &host, without = 0]() mutable {
        if (host.gpu_surface()) {
            without = 0;
            if (page.ticks > 30 && page.ticks % 5 == 0) lose_gpu(host);
        } else if (++without == 40) {
            recolour(*page.button, 0xFF00FF);
        } else if (without == 60) {
            add_mark(first_window(), 95, UIColor.cyanColor);
        }
    };
}

// Keeps a page in memory of its own that becomes unreadable once the page is destroyed,
// so any later use of its tree is a crash and not a silent read of old memory.
struct GuardedPage {
    static constexpr std::size_t kSize = 1 << 16;
    static_assert(sizeof(Page) <= kSize);
    void operator()(Page* page) const {
        page->~Page();
        mprotect(page, kSize, PROT_NONE);
    }
    static std::unique_ptr<Page, GuardedPage> create(const std::string& mode) {
        void* memory = mmap(nullptr, kSize, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        if (memory == MAP_FAILED) std::abort();
        return std::unique_ptr<Page, GuardedPage>(new (memory) Page(mode));
    }
};

}  // namespace

@interface SceneSurfaceView : UIView {
    std::unique_ptr<vg::SkiaDawnSurface> _surface;
}
@end

@implementation SceneSurfaceView
+ (Class)layerClass { return [CAMetalLayer class]; }
- (void)layoutSubviews {
    [super layoutSubviews];
    const float w = static_cast<float>(self.bounds.size.width) / 2;
    const float h = static_cast<float>(self.bounds.size.height) / 2;
    const float scale = static_cast<float>(self.window.screen.scale);
    const auto width = static_cast<std::uint32_t>(w * 2), height = static_cast<std::uint32_t>(h * 2);
    std::string error;
    if (!_surface) {
        vg::SkiaDawnSurface::Config config{.width = width, .height = height, .scale = scale};
        config.native_surface_handle = self.layer;
        _surface = vg::SkiaDawnSurface::create(config, &error);
        if (_surface)
            std::fprintf(stderr, "scene surface: %s %s\n", _surface->evidence().backend.c_str(),
                         _surface->evidence().texture_format.c_str());
    } else {
        _surface->resize(width, height, scale, &error);
    }
    vg::Scene scene;
    scene.width = w * 2;
    scene.height = h * 2;
    scene.root.id = "root";
    scene.root.bounds = {0, 0, w * 2, h * 2};
    const std::uint32_t colours[] = {0xFF0000, 0x00FF00, 0x0000FF, 0xFFFF00};
    for (int i = 0; i < 4; ++i) {
        vg::SceneNode node;
        node.id = "corner-" + std::to_string(i);
        node.kind = vg::SceneNode::Kind::rectangle;
        node.bounds = {static_cast<float>(i % 2) * w, static_cast<float>(i / 2) * h, w, h};
        node.fill = vg::Color::hex(colours[i]);
        scene.root.children.push_back(std::move(node));
    }
    if (!_surface || !_surface->render(scene, &error))
        std::fprintf(stderr, "error scene surface: %s\n", error.c_str());
}
@end

@interface EditorView : UIView {
    std::unique_ptr<Page> _page;
    std::unique_ptr<vv::PluginViewHost> _host;
    UILabel* _viewportState;
    bool _viewportFinished;
}
@end

@implementation EditorView
- (void)layoutSubviews {
    [super layoutSubviews];
    if (_viewportFinished) return;
    const auto width = static_cast<std::uint32_t>(self.bounds.size.width);
    const auto height = static_cast<std::uint32_t>(self.bounds.size.height);
    if (!_host) {
        _page = std::make_unique<Page>(argument(1).UTF8String);
        vv::PluginViewHost::Options options;
        options.size = {width, height};
        options.use_gpu = uses_gpu();
        NSString* mode = argument(1);
        if ([mode isEqualToString:@"deferred-editor"]) {
            options.defer_presentation = true;
            options.background_rgb = 0x00FFFF;
            [self addGestureRecognizer:[[[UITapGestureRecognizer alloc] initWithTarget:self action:@selector(present)] autorelease]];
        }
        _host = vv::PluginViewHost::create(_page->root, options);
        auto* page = _page.get();
        if ([argument(1) isEqualToString:@"still-editor"])
            [NSTimer scheduledTimerWithTimeInterval:6 repeats:NO block:^(NSTimer*) {
                page->slider->set_background_color(colour(0x00FFFF));
                [NSNotificationCenter.defaultCenter postNotificationName:NSExtensionHostDidBecomeActiveNotification object:nil];
            }];
        else if ([mode isEqualToString:@"clock-closed-editor"])
            close_from_frame_clock(*page, [self] { [self closeEditor]; });
        else if (![mode isEqualToString:@"clock-editor"])
            _host->set_idle_callback([page] { page->tick(); });
        else if (auto* clock = page->root.frame_clock())
            clock->subscribe([page](float) { page->tick(); return true; });
        else
            std::fprintf(stderr, "error: the editor has no frame clock\n");
        // The slider tells whether the host knows the size UIKit gave its view.
        if ([mode isEqualToString:@"fit-editor"])
            _page->on_tick = [self, page, host = _host.get()] {
                const auto size = host->get_size();
                const bool same = size.width == static_cast<std::uint32_t>(self.bounds.size.width) &&
                                  size.height == static_cast<std::uint32_t>(self.bounds.size.height);
                if (page->ticks % 30 == 0) recolour(*page->slider, same ? 0x00FFFF : 0xFF8000);
            };
        if ([mode hasPrefix:@"freed"] || [mode hasPrefix:@"kept"])
            _page->on_press = [self] { dispatch_async(dispatch_get_main_queue(), ^{ [self closeEditor]; }); };
        if ([mode isEqualToString:@"layout-closed-editor"])
            close_from_layout(*page, [self] { [self closeEditor]; });
        if ([argument(1) isEqualToString:@"lost-editor"]) lose_gpu_at_each_press(*_page, *_host);
        if ([argument(1) isEqualToString:@"losing-editor"]) keep_losing_gpu(*_page, *_host);
        _host->attach_to_parent(self);
        if ([mode isEqualToString:@"viewport-input-editor"]) {
            _viewportState = [[[UILabel alloc] initWithFrame:CGRectMake(10, 30, 220, 30)] autorelease];
            _viewportState.isAccessibilityElement = YES;
            _viewportState.accessibilityLabel = @"Viewport lifecycle";
            _viewportState.text = @"Viewport lifecycle";
            [self addSubview:_viewportState];
            UIView<ViewportTransformProbe>* editor = (UIView<ViewportTransformProbe>*)_host->native_handle();
            _host->set_design_viewport(kDesign, kDesign);
            _viewportState.accessibilityValue = _host->gpu_surface() && editor.rootToViewTransform && editor.pointTransform
                ? @"scaled" : @"error: GPU or viewport transform missing";
            page->on_press = [self] {
                UIView<ViewportTransformProbe>* editor = (UIView<ViewportTransformProbe>*)_host->native_handle();
                if ([_viewportState.accessibilityValue isEqual:@"scaled"]) {
                    _host->set_design_viewport(0, 0);
                    _viewportState.accessibilityValue = !editor.rootToViewTransform && !editor.pointTransform
                        ? @"cleared" : @"error: transform retained after clear";
                } else if ([_viewportState.accessibilityValue isEqual:@"cleared"]) {
                    // Let the touch and its callback finish before destroying their page and host.
                    dispatch_async(dispatch_get_main_queue(), ^{ [self finishViewport]; });
                }
            };
        }
        if ([mode isEqualToString:@"input-editor"]) {
            UIView* editor = (__bridge UIView*)_host->native_handle();
            // XCUI slider drags can change a value without exercising the
            // accessibility action. Dispatch that action on the queried element.
            page->on_press = [editor, page] {
                for (UIAccessibilityElement* element in editor.accessibilityElements) {
                    if (![element.accessibilityLabel isEqual:@"Gain"] ||
                        !(element.accessibilityTraits & UIAccessibilityTraitAdjustable)) continue;
                    if (page->pressed) [element accessibilityIncrement];
                    else [element accessibilityDecrement];
                }
            };
        }
        if ([mode isEqualToString:@"stuck-editor"]) ((UIView*)_host->native_handle()).autoresizingMask = 0;
    } else if (![argument(1) isEqualToString:@"fit-editor"] && ![argument(1) isEqualToString:@"stuck-editor"]) {
        _host->set_size(width, height);
    }
}
- (void)finishViewport {
    _host->set_design_viewport(kDesign, kDesign);
    UIView<ViewportTransformProbe>* editor = [(UIView<ViewportTransformProbe>*)_host->native_handle() retain];
    const bool reinstalled = editor.rootToViewTransform && editor.pointTransform;
    _viewportFinished = true;
    _host.reset();
    const bool cleared = !editor.rootToViewTransform && !editor.pointTransform;
    [editor release];
    _page.reset();
    _viewportState.accessibilityValue = reinstalled && cleared
        ? @"destroyed" : @"error: transform reinstall or teardown failed";
}
- (void)present {
    if (_host) _host->resume_presentation();
}
- (void)closeEditor {
    if (!_host) return;
    @autoreleasepool {
        watch(nil, (UIView*)_host->native_handle());
        _host.reset();
        destroy(std::move(_page));
    }
    report_freed(self.window);
}
@end

// Four corners from UIKit alone.
@interface UIKitCornersView : UIView
@end

@implementation UIKitCornersView
- (instancetype)initWithFrame:(CGRect)frame {
    if ((self = [super initWithFrame:frame]))
        for (UIColor* fill in @[ UIColor.redColor, UIColor.greenColor, UIColor.blueColor, UIColor.yellowColor ]) {
            UIView* corner = [[[UIView alloc] init] autorelease];
            corner.backgroundColor = fill;
            [self addSubview:corner];
        }
    return self;
}
- (void)layoutSubviews {
    [super layoutSubviews];
    const CGFloat w = self.bounds.size.width / 2, h = self.bounds.size.height / 2;
    for (NSUInteger i = 0; i < 4; ++i)
        self.subviews[i].frame = CGRectMake((i % 2) * w, (i / 2) * h, w, h);
}
@end

@interface RuntimeSceneDelegate : UIResponder <UIWindowSceneDelegate> {
    std::unique_ptr<Page, GuardedPage> _page;
    std::unique_ptr<vv::WindowHost> _host;
}
@property (nonatomic, retain) UIWindow* window;
@end

@implementation RuntimeSceneDelegate
- (void)show:(Class)view in:(UIWindowScene*)scene {
    self.window = [[[UIWindow alloc] initWithWindowScene:scene] autorelease];
    UIViewController* controller = [[[UIViewController alloc] init] autorelease];
    controller.view = [[[view alloc] init] autorelease];
    self.window.rootViewController = controller;
    [self.window makeKeyAndVisible];
}
- (void)closeWindowIn:(UIWindowScene*)scene {
    if (!_host) return;
    @autoreleasepool {
        UIWindow* window = scene.windows.firstObject;
        UIView* view = window.rootViewController.view;
        watch(window, uses_gpu() ? view : view.subviews.firstObject);
        _host.reset();
        destroy(std::move(_page));
        [self show:[UIKitCornersView class] in:scene];
    }
    report_freed(self.window);
}
// Nothing asks for a frame, so only the host's own repaint can show the new colour.
- (void)sceneDidEnterBackground:(UIScene*)scene {
    if (_page && [argument(1) isEqualToString:@"still"]) _page->slider->set_background_color(colour(0x00FFFF));
}
- (void)scene:(UIScene*)scene willConnectToSession:(UISceneSession*)session options:(UISceneConnectionOptions*)options {
    NSString* mode = argument(1);
    std::string error;
    // The editor registers Dawn itself, because a plug-in has no app code that could.
    if (![mode hasSuffix:@"editor"] && !vellum::app_host::register_native_dawn_bootstrap(&error))
        std::fprintf(stderr, "error bootstrap: %s\n", error.c_str());
    NSDictionary<NSString*, Class>* views =
        @{@"uikit" : [UIKitCornersView class], @"scene" : [SceneSurfaceView class]};
    Class view = [mode hasSuffix:@"editor"] ? [EditorView class] : views[mode];
    if (view) {
        [self show:view in:(UIWindowScene*)scene];
        return;
    }
    _page = GuardedPage::create(mode.UTF8String);
    vv::WindowOptions window;
    window.use_gpu = uses_gpu();
    _host = vv::WindowHost::create(_page->root, window);
    if (gpu_starts_to_fail() > 0 && _host->gpu_surface()) {
        std::fprintf(stderr, "error: the first GPU start did not fail\n");
        std::abort();
    }
    if ([mode isEqualToString:@"viewport"]) _host->set_design_viewport(kDesign, kDesign);
    auto* page = _page.get();
    if ([mode isEqualToString:@"clock-closed"])
        close_from_frame_clock(*page, [self, scene] { [self closeWindowIn:(UIWindowScene*)scene]; });
    else if (![mode isEqualToString:@"still"]) _host->set_idle_callback([page] { page->tick(); });
    if ([mode isEqualToString:@"layout-closed"])
        close_from_layout(*page, [self, scene] { [self closeWindowIn:(UIWindowScene*)scene]; });
    if ([mode isEqualToString:@"held-closed"])
        page->on_hold = [self, scene] { [self closeWindowIn:(UIWindowScene*)scene]; };
    if ([mode isEqualToString:@"lost"]) lose_gpu_at_each_press(*_page, *_host);
    if ([mode isEqualToString:@"losing"]) keep_losing_gpu(*_page, *_host);
    _host->run_event_loop();
    if ([mode isEqualToString:@"close"]) {
        // The root hears a drag last, after the slider and the card.
        page->root.on_drag = [self, scene](vv::Point) {
            keep_deleted = true;
            _host.reset();
            _page.reset();
            [self show:[UIKitCornersView class] in:(UIWindowScene*)scene];
        };
    }
    if ([mode isEqualToString:@"freed"] || [mode isEqualToString:@"kept"])
        page->on_press = [self, scene] {
            dispatch_async(dispatch_get_main_queue(), ^{ [self closeWindowIn:(UIWindowScene*)scene]; });
        };
    if ([mode isEqualToString:@"cancel"]) {
        auto* hold = [[[UILongPressGestureRecognizer alloc] init] autorelease];
        hold.minimumPressDuration = 1;
        [((UIWindowScene*)scene).windows.firstObject addGestureRecognizer:hold];
    }
}
@end

// Logs each touch iOS delivers, so a missing click can be told from a tap that never arrived.
@interface RuntimeApplication : UIApplication
@end

@implementation RuntimeApplication
- (void)sendEvent:(UIEvent*)event {
    for (UITouch* touch in event.allTouches)
        if (touch.phase == UITouchPhaseBegan || touch.phase == UITouchPhaseEnded ||
            touch.phase == UITouchPhaseCancelled) {
            const CGPoint at = [touch locationInView:nil];
            std::fprintf(stderr, "%.2f touch phase %ld at %.0f,%.0f\n", CACurrentMediaTime(),
                         static_cast<long>(touch.phase), at.x, at.y);
        }
    [super sendEvent:event];
}
@end

@interface RuntimeAppDelegate : UIResponder <UIApplicationDelegate>
@end

@implementation RuntimeAppDelegate
@end

int main(int argc, char* argv[]) {
    @autoreleasepool {
        const std::string log = std::string(NSHomeDirectory().UTF8String) + "/Documents/app.log";
        std::freopen(log.c_str(), "a", stderr);
        std::setvbuf(stderr, nullptr, _IOLBF, 0);
        std::fprintf(stderr, "== %s\n", argc > 1 ? argv[1] : "window");
        fail_gpu_starts(gpu_starts_to_fail());
        return UIApplicationMain(argc, argv, NSStringFromClass([RuntimeApplication class]),
                                 NSStringFromClass([RuntimeAppDelegate class]));
    }
}
