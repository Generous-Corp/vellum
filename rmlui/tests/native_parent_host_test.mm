#import <Cocoa/Cocoa.h>

#include <vellum/rmlui/native_parent_host.hpp>
#include "test_support.hpp"

#include <cstdint>
#include <memory>
#include <string>

#include <RmlUi/Core/Input.h>

using namespace vellum::rmlui;

// Stands in for the host application's container view: it records the keys
// that reach it.
@interface KeyRecordingParent : NSView
@property(nonatomic) int downs;
@property(nonatomic) int ups;
@end

@implementation KeyRecordingParent
- (BOOL)acceptsFirstResponder { return YES; }
- (void)keyDown:(NSEvent*)event { ++_downs; }
- (void)keyUp:(NSEvent*)event { ++_ups; }
@end

namespace {

class Assets final : public AssetProvider {
  public:
    Status load(std::string_view path, Asset& out) override {
        if (path != "editor.rml") return Status::missing_asset;
        out.path = "editor.rml";
        // One 20x20 box bound to the model's `on` field: red when off, blue
        // when on. A click toggles the field through the data model.
        out.bytes = "<rml><head><style>"
                    "#box { display:block; width:20dp; height:20dp; background-color:#ff0000; }"
                    "#box.on { background-color:#0000ff; }"
                    "</style></head><body data-model='part' "
                    "data-event-keydown='key = ev.key_identifier; shift = ev.shift_key' "
                    "data-event-mouseover='hover = true' data-event-mouseout='hover = false' "
                    "data-event-textinput='text = ev.text'>"
                    "<div id='box' data-class-on='on' data-event-click='on = !on'/>"
                    "<input id='field' type='text' style='display:block; width:10dp; height:10dp' "
                    "data-event-keydown='key = ev.key_identifier; shift = ev.shift_key' "
                    "data-event-textinput='text = ev.text'/>"
                    "</body></rml>";
        return Status::ok;
    }
};

struct Toggle final : ModelHost {
    Status read(std::string_view field, ModelValue& out) override {
        if (field == "on") out = ModelValue::boolean_value(on);
        else if (field == "shift") out = ModelValue::number_value(shift);
        else if (field == "key") out = ModelValue::number_value(key);
        else if (field == "text") out = ModelValue::string_value(text);
        else if (field == "hover") out = ModelValue::boolean_value(hover);
        else return Status::rejected;
        return Status::ok;
    }
    Status write(std::string_view field, const ModelValue& value) override {
        if (field == "on" && value.kind == ModelValue::Kind::boolean) on = value.boolean;
        // RmlUi reports modifier flags as 0 or 1.
        else if (field == "shift" && value.kind == ModelValue::Kind::number) shift = value.number;
        else if (field == "key" && value.kind == ModelValue::Kind::number) key = value.number;
        else if (field == "text" && value.kind == ModelValue::Kind::string) text = value.string;
        else if (field == "hover" && value.kind == ModelValue::Kind::boolean) hover = value.boolean;
        else return Status::rejected;
        ++writes;
        return Status::ok;
    }
    bool on = false;
    double shift = 0;
    double key = 0;
    std::string text;
    bool hover = false;
    int writes = 0;
};

// A mouse event at a top-left context point of a view whose window is nil,
// so window coordinates are the view's own (bottom-left) coordinates.
NSEvent* mouse(NSEventType type, NSView* view, double x, double y) {
    return [NSEvent mouseEventWithType:type
                              location:NSMakePoint(x, view.bounds.size.height - y)
                         modifierFlags:0
                             timestamp:0
                          windowNumber:0
                               context:nil
                           eventNumber:0
                            clickCount:1
                              pressure:1];
}

NSEvent* key(NSEventType type, unsigned short code, NSString* text, NSEventModifierFlags flags) {
    return [NSEvent keyEventWithType:type
                            location:NSZeroPoint
                       modifierFlags:flags
                           timestamp:0
                        windowNumber:0
                             context:nil
                          characters:text
         charactersIgnoringModifiers:text
                           isARepeat:NO
                             keyCode:code];
}

// The RGB of one pixel of the default renderer's premultiplied RGBA frame.
std::uint32_t rgb_at(const NativeParentHost& host, std::uint32_t x, std::uint32_t y) {
    const auto* soft = host.default_renderer();
    const auto& px = soft->pixels();
    const std::size_t i = (static_cast<std::size_t>(y) * soft->width() + x) * 4;
    return (std::uint32_t(px[i]) << 16) | (std::uint32_t(px[i + 1]) << 8) | px[i + 2];
}

std::size_t count_rgb(const NativeParentHost& host, std::uint32_t rgb) {
    const auto* soft = host.default_renderer();
    std::size_t count = 0;
    for (std::uint32_t y = 0; y < soft->height(); ++y)
        for (std::uint32_t x = 0; x < soft->width(); ++x)
            count += rgb_at(host, x, y) == rgb;
    return count;
}

} // namespace

int main() {
    @autoreleasepool {
        Assets assets;
        auto model = std::make_shared<Toggle>();
        NativeParentHost host(assets);
        VELLUM_RMLUI_CHECK(host.open(32, 32) == Status::ok);
        VELLUM_RMLUI_CHECK(host.bind_model("part", model, {"on", "shift", "key", "text", "hover"}) == Status::ok);
        VELLUM_RMLUI_CHECK(host.load_document("editor.rml") == Status::ok);

        // A parent view that belongs to no window: nothing is ordered on screen.
        NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 32, 32)
                                                       styleMask:NSWindowStyleMaskBorderless
                                                         backing:NSBackingStoreBuffered
                                                           defer:YES];
        KeyRecordingParent* parent = [[KeyRecordingParent alloc] initWithFrame:NSMakeRect(0, 0, 32, 32)];
        window.contentView = parent;
        [window makeFirstResponder:parent];
        VELLUM_RMLUI_CHECK(host.attach({NativeParentKind::cocoa_view, (__bridge void*)parent}));
        NSView* child = (__bridge NSView*)host.native_view();
        VELLUM_RMLUI_CHECK(child != nil);
        VELLUM_RMLUI_CHECK(child.superview == parent);

        host.idle();
        VELLUM_RMLUI_CHECK(host.default_renderer() != nullptr);
        VELLUM_RMLUI_CHECK(host.default_renderer()->pixels().size() == 32u * 32u * 4u);
        VELLUM_RMLUI_CHECK(child.layer.contents != nil);
        VELLUM_RMLUI_CHECK(rgb_at(host, 5, 5) == 0xff0000u);
        id initial_contents = child.layer.contents;
        host.idle();
        VELLUM_RMLUI_CHECK(child.layer.contents == initial_contents);

        // A model change repaints the bound element.
        model->on = true;
        VELLUM_RMLUI_CHECK(host.dirty_model("part", "on") == Status::ok);
        host.idle();
        id changed_contents = child.layer.contents;
        VELLUM_RMLUI_CHECK(changed_contents != initial_contents);
        VELLUM_RMLUI_CHECK(rgb_at(host, 5, 5) == 0x0000ffu);
        host.idle();
        VELLUM_RMLUI_CHECK(child.layer.contents == changed_contents);

        // A click reaches the document and writes the model back.
        VELLUM_RMLUI_CHECK(host.process_mouse_move(5, 5) == Status::ok);
        VELLUM_RMLUI_CHECK(host.process_mouse_button_down(0) == Status::ok);
        VELLUM_RMLUI_CHECK(host.process_mouse_button_up(0) == Status::ok);
        host.idle();
        VELLUM_RMLUI_CHECK(model->writes >= 1);
        VELLUM_RMLUI_CHECK(!model->on);
        VELLUM_RMLUI_CHECK(host.process_mouse_move(30, 30) == Status::ok);
        host.idle();
        VELLUM_RMLUI_CHECK(rgb_at(host, 5, 5) == 0xff0000u);

        // The same input through the view's own AppKit handlers. The pointer
        // is first moved away, so a click must carry its own position.
        VELLUM_RMLUI_CHECK(host.process_mouse_move(30, 30) == Status::ok);
        [child mouseDown:mouse(NSEventTypeLeftMouseDown, child, 5, 5)];
        [child mouseUp:mouse(NSEventTypeLeftMouseUp, child, 5, 5)];
        host.idle();
        VELLUM_RMLUI_CHECK(model->on);
        VELLUM_RMLUI_CHECK(rgb_at(host, 5, 5) == 0x0000ffu);

        // With no text field focused the editor takes no key: it is not first
        // responder, and keys, releases and key equivalents belong to the host.
        VELLUM_RMLUI_CHECK(!host.text_input_focused());
        VELLUM_RMLUI_CHECK(![child acceptsFirstResponder]);
        VELLUM_RMLUI_CHECK(window.firstResponder == parent);
        [child keyDown:key(NSEventTypeKeyDown, 0x00, @"a", 0)];
        [child keyUp:key(NSEventTypeKeyUp, 0x00, @"a", 0)];
        VELLUM_RMLUI_CHECK(parent.downs == 1 && parent.ups == 1);
        VELLUM_RMLUI_CHECK(model->key == 0);
        VELLUM_RMLUI_CHECK(![child performKeyEquivalent:key(NSEventTypeKeyDown, 0x01, @"s", NSEventModifierFlagCommand)]);

        // Focusing the text field takes the keyboard.
        [child mouseDown:mouse(NSEventTypeLeftMouseDown, child, 5, 25)];
        [child mouseUp:mouse(NSEventTypeLeftMouseUp, child, 5, 25)];
        host.idle();
        VELLUM_RMLUI_CHECK(host.text_input_focused());
        VELLUM_RMLUI_CHECK([child acceptsFirstResponder]);
        VELLUM_RMLUI_CHECK(window.firstResponder == child);
        // A key equivalent such as Command-S is still the host's.
        VELLUM_RMLUI_CHECK(![child performKeyEquivalent:key(NSEventTypeKeyDown, 0x01, @"s", NSEventModifierFlagCommand)]);

        // A shifted key reaches RmlUi as its key identifier and modifier, and
        // its text through the input system.
        [child keyDown:key(NSEventTypeKeyDown, 0x00, @"A", NSEventModifierFlagShift)];
        [child keyUp:key(NSEventTypeKeyUp, 0x00, @"A", NSEventModifierFlagShift)];
        host.idle();
        VELLUM_RMLUI_CHECK(static_cast<int>(model->key) == Rml::Input::KI_A);
        VELLUM_RMLUI_CHECK(model->shift == 1.0);
        VELLUM_RMLUI_CHECK(model->text == "A");

        [child keyDown:key(NSEventTypeKeyDown, 0x7A, @"", 0)];
        VELLUM_RMLUI_CHECK(static_cast<int>(model->key) == Rml::Input::KI_F1);
        [child keyDown:key(NSEventTypeKeyDown, 0x59, @"7", 0)];
        VELLUM_RMLUI_CHECK(static_cast<int>(model->key) == Rml::Input::KI_NUMPAD7);

        // The typed keys stayed in the editor; leaving the field returns the
        // keyboard to the host's own view, never to the window.
        VELLUM_RMLUI_CHECK(parent.downs == 1);
        [child mouseDown:mouse(NSEventTypeLeftMouseDown, child, 5, 5)];
        [child mouseUp:mouse(NSEventTypeLeftMouseUp, child, 5, 5)];
        host.idle();
        VELLUM_RMLUI_CHECK(!host.text_input_focused());
        VELLUM_RMLUI_CHECK(window.firstResponder == parent);
        [child keyDown:key(NSEventTypeKeyDown, 0x0B, @"b", 0)];
        VELLUM_RMLUI_CHECK(parent.downs == 2);
        // That click toggled the box; undo it so later steps start as before.
        [child mouseDown:mouse(NSEventTypeLeftMouseDown, child, 5, 5)];
        [child mouseUp:mouse(NSEventTypeLeftMouseUp, child, 5, 5)];
        host.idle();

        // AppKit's tracking-area exit clears RmlUi's hover state.
        VELLUM_RMLUI_CHECK(host.process_mouse_move(5, 5) == Status::ok);
        host.idle();
        VELLUM_RMLUI_CHECK(model->hover);
        [child mouseExited:mouse(NSEventTypeMouseMoved, child, 30, 30)];
        host.idle();
        VELLUM_RMLUI_CHECK(!model->hover);

        // The presented layer owns its frame and carries the host's scale.
        VELLUM_RMLUI_CHECK(host.set_size({32, 32, 2.0}));
        host.idle();
        VELLUM_RMLUI_CHECK(host.default_renderer()->width() == 64);
        VELLUM_RMLUI_CHECK(host.default_renderer()->height() == 64);
        VELLUM_RMLUI_CHECK(count_rgb(host, 0x0000ffu) == 40u * 40u);
        VELLUM_RMLUI_CHECK(child.layer.contentsScale == 2.0);

        // At scale 2 a view point is half a context pixel: (25,25) lies outside
        // the 20pt box, though as an unscaled pixel it would fall inside the
        // 40px one. Only the click at (5,5) toggles the model.
        const bool before = model->on;
        [child mouseDown:mouse(NSEventTypeLeftMouseDown, child, 25, 25)];
        [child mouseUp:mouse(NSEventTypeLeftMouseUp, child, 25, 25)];
        host.idle();
        VELLUM_RMLUI_CHECK(model->on == before);
        [child mouseDown:mouse(NSEventTypeLeftMouseDown, child, 5, 5)];
        [child mouseUp:mouse(NSEventTypeLeftMouseUp, child, 5, 5)];
        host.idle();
        VELLUM_RMLUI_CHECK(model->on != before);

        host.detach();
        VELLUM_RMLUI_CHECK(child.superview == nil);
        host.invalidate();
    }
    return 0;
}
