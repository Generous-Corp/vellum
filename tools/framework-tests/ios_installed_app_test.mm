// An installed-SDK app: a GPU window on a Vellum view, and text drawn by the GPU library.
#import <UIKit/UIKit.h>

#include <vellum/graphics/dawn_native_bootstrap.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>
#include <vellum/view/window_host.hpp>

#include <cstdio>
#include <memory>
#include <string>

@interface InstalledAppDelegate : UIResponder <UIApplicationDelegate>
@end

@implementation InstalledAppDelegate {
    std::unique_ptr<vellum::view::View> _root;
    std::unique_ptr<vellum::view::WindowHost> _window;
}

- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)options {
    std::string error;
    if (!vellum::app_host::register_native_dawn_bootstrap(&error) ||
        !vellum::graphics::SkiaDawnSurface::create({.width = 64, .height = 64, .scale = 1.0F}, &error)) {
        std::fprintf(stderr, "no GPU surface: %s\n", error.c_str());
        return NO;
    }
    _root = std::make_unique<vellum::view::View>();
    vellum::view::WindowOptions window;
    window.use_gpu = true;
    _window = vellum::view::WindowHost::create(*_root, window);
    return _window != nullptr;
}

@end

int main(int argc, char *argv[]) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass([InstalledAppDelegate class]));
    }
}
