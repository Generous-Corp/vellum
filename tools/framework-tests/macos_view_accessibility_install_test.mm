// The accessibility methods CPU and Metal hosts share are added to their common
// view class when the first view is created, not when the image loads: loading
// a plug-in must not initialize AppKit classes or build block trampolines. This
// runs in its own process, so no view exists before the first check.

#include "framework_test.hpp"

#include <vellum/view/view.hpp>
#include <vellum/view/window_host.hpp>

#import <AppKit/AppKit.h>
#include <objc/runtime.h>

#include <cstdlib>
#include <cstring>
#include <memory>

namespace {

// The common view class, found by name without sending it a message (a message
// would initialize it). Shipped binaries suffix the name with their identity.
Class common_view_class() {
    int count = objc_getClassList(nullptr, 0);
    Class* classes = static_cast<Class*>(std::calloc(static_cast<size_t>(count), sizeof(Class)));
    count = objc_getClassList(classes, count);
    Class found = nil;
    const char* prefix = "VellumMirrorView";
    const size_t prefix_len = std::strlen(prefix);
    for (int i = 0; i < count && found == nil; ++i) {
        const char* name = class_getName(classes[i]);
        if (std::strncmp(name, prefix, prefix_len) != 0)
            continue;
        if (name[prefix_len] == '\0' || name[prefix_len] == '_')
            found = classes[i];
    }
    std::free(classes);
    return found;
}

// Whether `cls` itself defines `selector`, as opposed to inheriting it.
bool defines(Class cls, SEL selector) {
    unsigned int count = 0;
    Method* methods = class_copyMethodList(cls, &count);
    bool found = false;
    for (unsigned int i = 0; i < count && !found; ++i)
        found = method_getName(methods[i]) == selector;
    std::free(methods);
    return found;
}

FRAMEWORK_TEST(view_accessibility_is_installed_by_the_first_view_not_at_load) {
    Class cls = common_view_class();
    CHECK(cls != nil);
    if (cls == nil)
        return;
    CHECK(!defines(cls, @selector(accessibilityChildren)));
    CHECK(!defines(cls, @selector(isAccessibilityElement)));
    @autoreleasepool {
        [NSApplication sharedApplication];
        vellum::view::View root;
        vellum::view::WindowOptions options;
        options.title = "install";
        options.width = 120;
        options.height = 80;
        options.use_gpu = false;
        options.initially_hidden = true;
        auto host = vellum::view::WindowHost::create(root, options);
        CHECK(host != nullptr);
        if (!host)
            return;
        NSView* view = (__bridge NSView*)host->native_content_view_handle();
        CHECK([view isKindOfClass:cls]);
        CHECK(defines(cls, @selector(accessibilityChildren)));
        CHECK(defines(cls, @selector(isAccessibilityElement)));
        CHECK([view isAccessibilityElement]);
    }
}

} // namespace

int main() { return framework_test::run_all(); }
