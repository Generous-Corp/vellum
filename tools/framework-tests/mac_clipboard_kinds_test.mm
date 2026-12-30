// Opening a text box's menu asks whether there is text to paste. That must not
// read the text: macOS may ask the person about a read that they did not
// choose. The text here is handed over only when something reads it, and the
// reads are counted.
//
// The process has a pasteboard of its own, so the person's is never touched.

#include "framework_test.hpp"

#include <vellum/platform/clipboard.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>
#import <objc/runtime.h>

#include <cstdio>
#include <memory>

namespace {
int g_reads = 0;
}

@interface PromisedText : NSObject <NSPasteboardItemDataProvider>
@end
@implementation PromisedText
- (void)pasteboard:(NSPasteboard*)board item:(NSPasteboardItem*)item provideDataForType:(NSPasteboardType)type {
    ++g_reads;
    [item setString:@"later" forType:type];
}
@end

namespace {

using vellum::platform::Clipboard;
using namespace vellum::view;

NSPasteboard* g_board = nil;
PromisedText* g_promise = nil;

bool use_a_private_pasteboard() {
    g_board = [NSPasteboard pasteboardWithUniqueName];
    g_promise = [PromisedText new];
    const Method general = class_getClassMethod(NSPasteboard.class, @selector(generalPasteboard));
    if (g_board == nil || general == nullptr) return false;
    method_setImplementation(general, imp_implementationWithBlock(^NSPasteboard*(id) { return g_board; }));
    return NSPasteboard.generalPasteboard == g_board;
}

void promise_text() {
    NSPasteboardItem* item = [NSPasteboardItem new];
    [item setDataProvider:g_promise forTypes:@[ NSPasteboardTypeString ]];
    [g_board clearContents];
    [g_board writeObjects:@[ item ]];
    g_reads = 0;
}

FRAMEWORK_TEST(asking_for_text_does_not_read_it) {
    promise_text();
    CHECK(Clipboard::has_text());
    CHECK(g_reads == 0);
    CHECK(Clipboard::get_text() == "later");
    CHECK(g_reads == 1);
}

FRAMEWORK_TEST(what_is_not_text_is_not_offered) {
    [g_board clearContents];
    CHECK(!Clipboard::has_text());
    const char byte = 0;
    [g_board setData:[NSData dataWithBytes:&byte length:1] forType:NSPasteboardTypePNG];
    CHECK(!Clipboard::has_text());
    CHECK(Clipboard::set_text("now"));
    CHECK(Clipboard::has_text());
    CHECK(Clipboard::get_text() == "now");
}

FRAMEWORK_TEST(a_text_box_reads_it_only_to_paste) {
    View root;
    root.set_bounds({0, 0, 400, 300});
    auto owned = std::make_unique<TextEditor>();
    auto* box = owned.get();
    box->set_bounds({10, 10, 200, 24});
    root.add_child(std::move(owned));
    promise_text();
    CHECK(root.simulate_context_click({20, 20}));
    CHECK(root.child_count() == 2);  // the menu is open
    CHECK(g_reads == 0);
    CHECK(box->paste_from_clipboard());
    CHECK(g_reads == 1);
    CHECK(box->get_text() == "later");

    // With no text there, Paste changes nothing.
    [g_board clearContents];
    CHECK(!box->paste_from_clipboard());
    CHECK(box->get_text() == "later");
}

}  // namespace

int main() {
    @autoreleasepool {
        if (!use_a_private_pasteboard()) {
            std::fputs("No private pasteboard: this test would touch the person's own.\n", stderr);
            return 1;
        }
        const int result = framework_test::run_all();
        [g_board releaseGlobally];
        return result;
    }
}
